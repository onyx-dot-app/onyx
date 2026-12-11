"""The archive cleanup task deletes session archives that no save keeps:
orphaned uploads, archives whose delete failed, the archives of a deleted
user, and browser profiles past their TTL."""

from __future__ import annotations

import contextlib
import contextvars
import datetime
import hashlib
import io
import threading
import time
from collections.abc import Callable, Generator
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
import requests
from sqlalchemy import delete as delete_rows
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.sandbox import tasks as sandbox_tasks
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import FileOrigin
from onyx.db import users as users_module
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import SandboxStatus
from onyx.db.models import SandboxArchiveCleanup, User
from onyx.db.sandbox import postpone_archive_cleanup__no_commit
from onyx.db.users import delete_user_from_db, delete_user_from_db__no_commit
from onyx.file_store import file_store as file_store_module
from onyx.file_store.file_store import PresignableFileStore, get_default_file_store
from onyx.microvm.models import FileType
from onyx.server.features.sandbox.firecracker import archive_cleanup, session_saves
from onyx.server.features.sandbox.firecracker import purge as purge_module
from onyx.server.features.sandbox.firecracker.archive_cleanup import (
    schedule_archive_deletes,
)
from onyx.server.features.sandbox.firecracker.harness_state import (
    LEGACY_PURGED_SANDBOX_PREFIX,
    PURGED_SANDBOX_PREFIX,
    PURGED_SESSION_PREFIX,
    SAVED_SESSIONS_PREFIX,
    SESSION_SAVE_PREFIX,
    add_id,
    get_session_save,
    is_purged,
    mark_purged,
    set_session_save,
)
from onyx.server.features.sandbox.firecracker.models import (
    CapturedArchive,
    SessionSave,
)
from onyx.server.features.sandbox.firecracker.session_saves import (
    ARCHIVE_FILE_TYPE,
    SESSION_SAVE_MAX_SECONDS,
    UPLOAD_CLEANUP_DELAY_SECONDS,
    FileStoreArchiveStore,
    SessionPurgedError,
    SessionSaveError,
    delete_session_archives,
    save_session,
    session_save_lock,
)
from onyx.server.features.sandbox.models import HarnessSandboxRef
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.craft.db_helpers import make_sandbox, make_user

PutSave = Callable[..., None]


@pytest.fixture
def store(
    tenant_context: None,  # noqa: ARG001
) -> PresignableFileStore:
    file_store = get_default_file_store()
    file_store.initialize()
    if not isinstance(file_store, PresignableFileStore):
        pytest.skip("the file store cannot sign URLs")
    return file_store


@pytest.fixture
def put_save(
    tenant_context: None,  # noqa: ARG001
) -> Generator[PutSave, None, None]:
    """Writes a save record, and indexes it under `sandbox_id` if given."""
    cache = get_cache_backend(tenant_id=get_current_tenant_id())
    keys: list[str] = []

    def put(
        session_id: UUID,
        file_id: str,
        saved_at: float = 0.0,
        sandbox_id: UUID | None = None,
    ) -> None:
        save = SessionSave(
            file_id=file_id,
            size_bytes=7,
            sha256="0" * 64,
            roots=["work"],
            saved_at=saved_at,
        )
        set_session_save(cache, session_id, save)
        keys.append(SESSION_SAVE_PREFIX + str(session_id))
        if sandbox_id is not None:
            add_id(cache, SAVED_SESSIONS_PREFIX, sandbox_id, str(session_id))
            keys.append(SAVED_SESSIONS_PREFIX + str(sandbox_id))

    yield put
    for key in keys:
        cache.delete(key)


def _save_archive(store: PresignableFileStore) -> str:
    return store.save_file(
        content=io.BytesIO(b"archive"),
        display_name="test-archive",
        file_origin=FileOrigin.SANDBOX_SNAPSHOT,
        file_type=ARCHIVE_FILE_TYPE,
        file_id=str(uuid4()),
    )


def _has_file(store: PresignableFileStore, file_id: str) -> bool:
    return store.has_file(file_id, FileOrigin.SANDBOX_SNAPSHOT, ARCHIVE_FILE_TYPE)


def _cleanup_row(db_session: Session, file_id: str) -> SandboxArchiveCleanup | None:
    db_session.expire_all()
    return db_session.get(SandboxArchiveCleanup, file_id)


def _fail(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("file store down")


def _run_cleanup_task() -> None:
    sandbox_tasks.clean_up_sandbox_archives_task.run(tenant_id=get_current_tenant_id())  # ty: ignore[invalid-argument-type]


def test_an_orphaned_upload_is_deleted_after_its_time(
    db_session: Session, store: PresignableFileStore
) -> None:
    content, session_id = b"orphaned archive", uuid4()
    _, request = FileStoreArchiveStore(store).presign_upload(
        size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        session_id=session_id,
    )
    requests.request(
        request.method,
        request.url.get_secret_value(),
        headers=request.headers,
        data=content,
        timeout=30,
    ).raise_for_status()
    # The finalize never runs: no file record and no save names the object.
    row = db_session.scalar(
        select(SandboxArchiveCleanup).where(
            SandboxArchiveCleanup.session_id == session_id
        )
    )
    assert row is not None
    now = datetime.datetime.now(datetime.timezone.utc)
    assert row.delete_after > now + datetime.timedelta(seconds=SESSION_SAVE_MAX_SECONDS)
    file_id = row.file_id
    bucket, key = store._presign_bucket_name(), store._presign_object_key(file_id)
    assert store._stat_object(bucket, key) is not None

    db_session.execute(
        update(SandboxArchiveCleanup)
        .where(SandboxArchiveCleanup.file_id == file_id)
        .values(delete_after=now - datetime.timedelta(seconds=1))
    )
    db_session.commit()
    _run_cleanup_task()

    assert store._stat_object(bucket, key) is None
    assert _cleanup_row(db_session, file_id) is None


def test_an_upload_that_its_session_save_names_stays(
    db_session: Session, store: PresignableFileStore, put_save: PutSave
) -> None:
    """A save that committed but stopped before it dropped its upload's row,
    or whose commit reply was lost. The same row is also the row of a
    superseded archive before its save writes the replacement: the row stays,
    so a save that stops before its own delete leaves the old archive to the
    task."""
    session_id = uuid4()
    kept, orphaned = _save_archive(store), _save_archive(store)
    schedule_archive_deletes([kept, orphaned], delay_seconds=-1, session_id=session_id)
    put_save(session_id, kept)

    _run_cleanup_task()

    assert _has_file(store, kept)
    row = _cleanup_row(db_session, kept)
    assert row is not None
    assert row.delete_after > datetime.datetime.now(datetime.timezone.utc)
    assert not _has_file(store, orphaned)
    assert _cleanup_row(db_session, orphaned) is None

    put_save(session_id, _save_archive(store))
    db_session.execute(
        update(SandboxArchiveCleanup)
        .where(SandboxArchiveCleanup.file_id == kept)
        .values(delete_after=datetime.datetime.now(datetime.timezone.utc))
    )
    db_session.commit()
    _run_cleanup_task()

    assert not _has_file(store, kept)
    assert _cleanup_row(db_session, kept) is None


def test_a_delete_request_is_not_turned_back_into_an_upload_row(
    db_session: Session,
    store: PresignableFileStore,
    put_save: PutSave,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A user delete turns a committed upload's row into a plain delete while
    the task checks the save, and a later save of the session cannot undo it."""
    session_id = uuid4()
    file_id = _save_archive(store)
    schedule_archive_deletes([file_id], delay_seconds=-1, session_id=session_id)
    put_save(session_id, file_id)
    real_get = archive_cleanup.get_session_save
    user_delete = threading.Thread(
        target=contextvars.copy_context().run,
        args=(schedule_archive_deletes, [file_id]),
    )

    def user_deletes_meanwhile(cache: Any, sid: UUID) -> SessionSave | None:
        user_delete.start()
        return real_get(cache, sid)

    monkeypatch.setattr(archive_cleanup, "get_session_save", user_deletes_meanwhile)
    _run_cleanup_task()
    user_delete.join(timeout=30)
    row = _cleanup_row(db_session, file_id)
    assert row is not None and row.session_id is None

    schedule_archive_deletes([file_id], session_id=session_id)
    row = _cleanup_row(db_session, file_id)
    assert row is not None and row.session_id is None
    _run_cleanup_task()
    assert not _has_file(store, file_id)


def test_a_clear_whose_delete_fails_leaves_no_save_that_names_the_archive(
    db_session: Session,
    store: PresignableFileStore,
    put_save: PutSave,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    sandbox_id = uuid4()
    file_id = _save_archive(store)
    put_save(sandbox_id, file_id)

    with monkeypatch.context() as patched:
        patched.setattr(store, "delete_file", _fail)
        with pytest.raises(RuntimeError):
            delete_session_archives(
                tenant_cache, FileStoreArchiveStore(store), sandbox_id, sandbox_id
            )
    assert get_session_save(tenant_cache, sandbox_id) is None
    assert _has_file(store, file_id)
    assert _cleanup_row(db_session, file_id) is not None

    _run_cleanup_task()

    assert not _has_file(store, file_id)
    assert _cleanup_row(db_session, file_id) is None


def test_a_session_purge_turns_its_uploads_into_delete_requests(
    db_session: Session, store: PresignableFileStore
) -> None:
    """The purge waits for a save that publishes an upload, and a save that
    did not publish yet cannot publish after it. The row keeps its time, so
    the task does not delete the upload while its URL can still write."""
    session_id, upload = uuid4(), _save_archive(store)
    schedule_archive_deletes(
        [upload], delay_seconds=UPLOAD_CLEANUP_DELAY_SECONDS, session_id=session_id
    )

    delete_session_archives(
        get_cache_backend(tenant_id=get_current_tenant_id()),
        FileStoreArchiveStore(store),
        uuid4(),
        session_id,
    )

    row = _cleanup_row(db_session, upload)
    assert row is not None and row.session_id is None
    _run_cleanup_task()
    assert _has_file(store, upload)

    row.delete_after = datetime.datetime.now(datetime.timezone.utc)
    db_session.commit()
    _run_cleanup_task()
    assert not _has_file(store, upload)


def test_a_user_delete_records_every_archive_of_the_users_sandbox(
    db_session: Session,
    store: PresignableFileStore,
    put_save: PutSave,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The background purge after the commit is lost.
    monkeypatch.setattr(
        users_module, "purge_harness_sandboxes_in_background", lambda _ids: None
    )
    user = make_user(db_session, standard_account=True)
    sandbox_id = make_sandbox(db_session, user, status=SandboxStatus.SLEEPING).id
    db_session.commit()
    chat_archive, profile_archive = _save_archive(store), _save_archive(store)
    put_save(uuid4(), chat_archive, sandbox_id=sandbox_id)
    put_save(sandbox_id, profile_archive)

    delete_user_from_db(user, db_session)

    now = datetime.datetime.now(datetime.timezone.utc)
    for file_id in (chat_archive, profile_archive):
        row = _cleanup_row(db_session, file_id)
        assert row is not None and row.delete_after <= now
    _run_cleanup_task()
    assert not _has_file(store, chat_archive)
    assert not _has_file(store, profile_archive)


def _save_with_new_archive(
    store: PresignableFileStore,
    sandbox_id: UUID,
    session_id: UUID,
    file_id: str,
    during_capture: Callable[[], object] = lambda: None,
) -> None:
    """Run `save_session` with a stub daemon and a capture that returns
    `file_id` after `during_capture`."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())

    def capture(**_kwargs: object) -> CapturedArchive:
        during_capture()
        return CapturedArchive(file_id=file_id, size_bytes=7, sha256="0" * 64, roots=[])

    daemon = SimpleNamespace(
        list_files=lambda **_kwargs: SimpleNamespace(
            truncated=False,
            entries=[SimpleNamespace(name="a.txt", type=FileType.REGULAR)],
        )
    )
    with session_save_lock(tenant_cache, session_id) as held:
        assert held
        save_session(
            tenant_cache,
            daemon,  # ty: ignore[invalid-argument-type]
            SimpleNamespace(capture=capture),  # ty: ignore[invalid-argument-type]
            FileStoreArchiveStore(store),
            sandbox_id,
            session_id,
        )


def test_the_cleanup_task_keeps_an_upload_that_a_save_publishes(
    db_session: Session,
    store: PresignableFileStore,
    put_save: PutSave,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The upload's row is due, as after a save that ran past its lock, and
    the task runs while the save writes the record that names the upload."""
    session_id, old, new = uuid4(), _save_archive(store), _save_archive(store)
    put_save(session_id, old)
    schedule_archive_deletes([new], delay_seconds=-1, session_id=session_id)
    real_set = session_saves.set_session_save

    def set_during_cleanup(*args: Any) -> None:
        _run_cleanup_task()
        real_set(*args)

    monkeypatch.setattr(session_saves, "set_session_save", set_during_cleanup)
    _save_with_new_archive(store, uuid4(), session_id, new)

    save = get_session_save(
        get_cache_backend(tenant_id=get_current_tenant_id()), session_id
    )
    assert save is not None and save.file_id == new
    assert _has_file(store, new)
    assert _cleanup_row(db_session, new) is None


def test_a_save_does_not_publish_an_upload_that_the_cleanup_task_deleted(
    store: PresignableFileStore, put_save: PutSave
) -> None:
    session_id, old, new = uuid4(), _save_archive(store), _save_archive(store)
    put_save(session_id, old)
    schedule_archive_deletes([new], delay_seconds=-1, session_id=session_id)

    with pytest.raises(SessionSaveError):
        _save_with_new_archive(store, uuid4(), session_id, new, _run_cleanup_task)

    save = get_session_save(
        get_cache_backend(tenant_id=get_current_tenant_id()), session_id
    )
    assert save is not None and save.file_id == old
    assert not _has_file(store, new)


def test_a_finalize_that_the_cleanup_task_overtakes_leaves_no_file_record(
    db_session: Session,
    store: PresignableFileStore,
    put_save: PutSave,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The finalize checks the uploaded object, and the task deletes the
    object and its row before the finalize writes the file record."""
    content, session_id = b"late archive", uuid4()
    put_save(session_id, _save_archive(store))
    archives = FileStoreArchiveStore(store)
    pending_id, request = archives.presign_upload(
        size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        session_id=session_id,
    )
    requests.request(
        request.method,
        request.url.get_secret_value(),
        headers=request.headers,
        data=content,
        timeout=30,
    ).raise_for_status()
    new = db_session.scalars(
        update(SandboxArchiveCleanup)
        .where(SandboxArchiveCleanup.session_id == session_id)
        .values(delete_after=datetime.datetime.now(datetime.timezone.utc))
        .returning(SandboxArchiveCleanup.file_id)
    ).one()
    db_session.commit()
    real_upsert = file_store_module.upsert_filerecord

    def upsert_after_cleanup(**kwargs: Any) -> Any:
        _run_cleanup_task()
        return real_upsert(**kwargs)

    monkeypatch.setattr(file_store_module, "upsert_filerecord", upsert_after_cleanup)

    with pytest.raises(SessionSaveError):
        _save_with_new_archive(
            store, uuid4(), session_id, new, lambda: archives.finalize(pending_id)
        )

    assert not _has_file(store, new)
    assert _cleanup_row(db_session, new) is None


def test_a_save_that_commits_during_a_user_delete_leaves_no_archive(
    db_session: Session,
    store: PresignableFileStore,
    put_save: PutSave,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The user delete reads the save records while a save of the user's
    sandbox runs, and the background purge after the commit is lost."""
    monkeypatch.setattr(
        users_module, "purge_harness_sandboxes_in_background", lambda _ids: None
    )
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    user = make_user(db_session, standard_account=True)
    sandbox_id = make_sandbox(db_session, user, status=SandboxStatus.RUNNING).id
    db_session.commit()
    session_id, old, new = uuid4(), _save_archive(store), _save_archive(store)
    put_save(session_id, old, sandbox_id=sandbox_id)
    schedule_archive_deletes(
        [new], delay_seconds=UPLOAD_CLEANUP_DELAY_SECONDS, session_id=session_id
    )
    try:
        with pytest.raises(SessionSaveError):
            _save_with_new_archive(
                store,
                sandbox_id,
                session_id,
                new,
                lambda: delete_user_from_db(user, db_session),
            )
        _run_cleanup_task()

        assert not _has_file(store, old)
        assert not _has_file(store, new)
        assert _cleanup_row(db_session, new) is None
    finally:
        tenant_cache.delete(PURGED_SANDBOX_PREFIX + str(sandbox_id))


def test_a_user_delete_that_rolls_back_keeps_the_users_saves(
    db_session: Session,
    store: PresignableFileStore,
    put_save: PutSave,
) -> None:
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    user = make_user(db_session, standard_account=True)
    sandbox_id = make_sandbox(db_session, user, status=SandboxStatus.RUNNING).id
    db_session.commit()
    session_id, old, new = uuid4(), _save_archive(store), _save_archive(store)
    put_save(session_id, old, sandbox_id=sandbox_id)
    schedule_archive_deletes(
        [new], delay_seconds=UPLOAD_CLEANUP_DELAY_SECONDS, session_id=session_id
    )
    try:
        delete_user_from_db__no_commit(user, db_session)
        db_session.rollback()

        _save_with_new_archive(store, sandbox_id, session_id, new)

        save = get_session_save(tenant_cache, session_id)
        assert save is not None and save.file_id == new
        assert _has_file(store, new)
    finally:
        tenant_cache.delete(PURGED_SANDBOX_PREFIX + str(sandbox_id))


def test_a_user_delete_that_rolls_back_keeps_a_purges_mark(
    db_session: Session,
    store: PresignableFileStore,
    put_save: PutSave,
) -> None:
    """A purge marks the sandbox while a user delete of its owner is staged,
    and the user delete rolls back."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    user = make_user(db_session, standard_account=True)
    sandbox_id = make_sandbox(db_session, user, status=SandboxStatus.RUNNING).id
    db_session.commit()
    session_id, old, new = uuid4(), _save_archive(store), _save_archive(store)
    put_save(session_id, old, sandbox_id=sandbox_id)
    try:
        delete_user_from_db__no_commit(user, db_session)
        mark_purged(tenant_cache, sandbox_id=sandbox_id)
        db_session.rollback()

        assert is_purged(tenant_cache, sandbox_id, session_id)
        with pytest.raises(SessionPurgedError):
            _save_with_new_archive(store, sandbox_id, session_id, new)
        save = get_session_save(tenant_cache, session_id)
        assert save is not None and save.file_id == old
    finally:
        tenant_cache.delete(PURGED_SANDBOX_PREFIX + str(sandbox_id))


def _end(db_session: Session, commit: bool) -> None:
    if commit:
        db_session.commit()
    else:
        db_session.rollback()


@pytest.mark.parametrize("commit", [False, True])
def test_a_save_during_a_staged_user_delete_does_not_publish(
    db_session: Session, store: PresignableFileStore, commit: bool
) -> None:
    """The user delete is staged while the session's first save captures,
    and commits or rolls back after the save. The purge after a commit is
    lost."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    user = make_user(db_session, standard_account=True)
    sandbox_id = make_sandbox(db_session, user, status=SandboxStatus.RUNNING).id
    db_session.commit()
    session_id, new = uuid4(), _save_archive(store)

    def stage_user_delete() -> None:
        delete_user_from_db__no_commit(user, db_session)
        schedule_archive_deletes(
            [new], delay_seconds=UPLOAD_CLEANUP_DELAY_SECONDS, session_id=session_id
        )

    try:
        with pytest.raises(SessionPurgedError):
            _save_with_new_archive(
                store, sandbox_id, session_id, new, stage_user_delete
            )
        _end(db_session, commit)

        assert get_session_save(tenant_cache, session_id) is None
        assert _has_file(store, new)
        row = _cleanup_row(db_session, new)
        assert row is not None and row.session_id == session_id
        if commit:
            row.delete_after = datetime.datetime.now(datetime.timezone.utc)
            db_session.commit()
            _run_cleanup_task()
            assert not _has_file(store, new)
    finally:
        tenant_cache.delete(PURGED_SANDBOX_PREFIX + str(sandbox_id))


@pytest.mark.parametrize("commit", [False, True])
def test_a_user_delete_that_marks_as_a_save_publishes(
    db_session: Session,
    store: PresignableFileStore,
    put_save: PutSave,
    monkeypatch: pytest.MonkeyPatch,
    commit: bool,
) -> None:
    """Another process stages the user delete. It marks the sandbox right
    after the save writes its record, and commits or rolls back after the
    save publishes. The save published first, so it keeps the new archive
    and deletes the archive it replaced. The purge after a commit is lost."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    user = make_user(db_session, standard_account=True)
    sandbox_id = make_sandbox(db_session, user, status=SandboxStatus.RUNNING).id
    db_session.commit()
    session_id, old, new = uuid4(), _save_archive(store), _save_archive(store)
    put_save(session_id, old, sandbox_id=sandbox_id)
    schedule_archive_deletes(
        [new], delay_seconds=UPLOAD_CLEANUP_DELAY_SECONDS, session_id=session_id
    )
    marked = threading.Event()
    published: list[bool] = []
    real_mark = archive_cleanup.mark_purged

    def mark(*args: Any, **kwargs: Any) -> None:
        real_mark(*args, **kwargs)
        marked.set()

    def stage_user_delete() -> None:
        with get_session_with_current_tenant() as other_session:
            other_user = other_session.get(User, user.id)
            assert other_user is not None
            # The delete waits for the upload's row, which the save holds
            # until it publishes.
            delete_user_from_db__no_commit(other_user, other_session)
            save = get_session_save(tenant_cache, session_id)
            published.append(save is not None and save.file_id == new)
            _end(other_session, commit)

    user_delete = threading.Thread(
        target=contextvars.copy_context().run, args=(stage_user_delete,)
    )
    real_set = session_saves.set_session_save

    def set_then_mark(*args: Any) -> None:
        real_set(*args)
        user_delete.start()
        assert marked.wait(timeout=30)

    monkeypatch.setattr(archive_cleanup, "mark_purged", mark)
    monkeypatch.setattr(session_saves, "set_session_save", set_then_mark)
    try:
        with contextlib.suppress(SessionPurgedError):
            _save_with_new_archive(store, sandbox_id, session_id, new)
        if not commit:
            assert _has_file(store, new)
        user_delete.join(timeout=30)
        assert not user_delete.is_alive()
        assert published == [True]
        monkeypatch.undo()

        if not commit:
            save = get_session_save(tenant_cache, session_id)
            assert save is not None and save.file_id == new
        _run_cleanup_task()
        assert not _has_file(store, old)
        assert _has_file(store, new) is not commit
    finally:
        tenant_cache.delete(PURGED_SANDBOX_PREFIX + str(sandbox_id))


def test_a_browser_profile_past_its_ttl_is_purged(
    store: PresignableFileStore,
    put_save: PutSave,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    archives = FileStoreArchiveStore(store)

    class ClearingSandbox:
        """Clears a browser profile as the daemon harness does, without a VM."""

        def clear_browser_data(
            self,
            ref: HarnessSandboxRef,
            older_than: float | None = None,
        ) -> bool:
            assert older_than is not None
            delete_session_archives(
                tenant_cache, archives, ref.sandbox_id, ref.sandbox_id
            )
            return True

    expired, fresh = uuid4(), uuid4()
    monkeypatch.setattr(purge_module, "HARNESS_SANDBOX_CONFIGURED", True)
    monkeypatch.setattr(
        "onyx.server.features.sandbox.harness_factory.get_harness_sandbox",
        ClearingSandbox,
    )
    monkeypatch.setattr(
        "onyx.db.sandbox.get_all_sandbox_ids", lambda _db: [expired, fresh]
    )
    monkeypatch.setattr(sandbox_tasks, "SANDBOX_BROWSER_PROFILE_TTL_DAYS", 30)
    profiles = {expired: _save_archive(store), fresh: _save_archive(store)}
    for sandbox_id, age_days in ((expired, 31), (fresh, 29)):
        put_save(sandbox_id, profiles[sandbox_id], time.time() - age_days * 86400)

    _run_cleanup_task()

    assert not _has_file(store, profiles[expired])
    assert get_session_save(tenant_cache, expired) is None
    assert _has_file(store, profiles[fresh])
    assert get_session_save(tenant_cache, fresh) is not None


def test_a_delete_that_keeps_failing_does_not_block_later_rows(
    db_session: Session,
    store: PresignableFileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stuck, later = _save_archive(store), _save_archive(store)
    schedule_archive_deletes([stuck], delay_seconds=-120)
    schedule_archive_deletes([later], delay_seconds=-60)
    monkeypatch.setattr(archive_cleanup, "_DUE_BATCH_SIZE", 1)
    real_due = archive_cleanup.get_due_archive_cleanups

    def only_these(
        db_session: Session, now: datetime.datetime, limit: int
    ) -> list[tuple[str, UUID | None]]:
        # Rows that other tests left are not part of this test.
        rows = real_due(db_session, now, 1_000_000)
        return [row for row in rows if row[0] in (stuck, later)][:limit]

    monkeypatch.setattr(archive_cleanup, "get_due_archive_cleanups", only_these)
    delete = store.delete_file

    def fail_on_stuck(file_id: str, *args: Any, **kwargs: Any) -> None:
        if file_id == stuck:
            _fail()
        delete(file_id, *args, **kwargs)

    monkeypatch.setattr(store, "delete_file", fail_on_stuck)
    try:
        _run_cleanup_task()
        row = _cleanup_row(db_session, stuck)
        assert row is not None
        assert row.delete_after > datetime.datetime.now(datetime.timezone.utc)

        _run_cleanup_task()

        assert not _has_file(store, later)
    finally:
        monkeypatch.undo()
        db_session.execute(
            delete_rows(SandboxArchiveCleanup).where(
                SandboxArchiveCleanup.file_id == stuck
            )
        )
        db_session.commit()
        store.delete_file(stuck, error_on_missing=False)


def test_archive_deletes_leave_time_for_the_profile_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [0.0]
    purge_budgets: list[float] = []

    def delete_until(deadline: float) -> None:
        # Many due rows: the deletes use their whole budget.
        clock[0] = deadline

    def purge(_ttl_days: int, deadline: float) -> None:
        purge_budgets.append(deadline - clock[0])

    monkeypatch.setattr(
        sandbox_tasks, "time", SimpleNamespace(monotonic=lambda: clock[0])
    )
    monkeypatch.setattr(sandbox_tasks, "delete_due_archives", delete_until)
    monkeypatch.setattr(sandbox_tasks, "purge_expired_browser_profiles", purge)

    _run_cleanup_task()

    assert purge_budgets and purge_budgets[0] > 0


def test_a_row_that_another_run_postponed_after_the_read_stays(
    db_session: Session,
    store: PresignableFileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two runs read the same due row. The first postpones it after a failed
    delete before the second locks it."""
    file_id = _save_archive(store)
    schedule_archive_deletes([file_id], delay_seconds=-1)
    real_due = archive_cleanup.get_due_archive_cleanups

    def due_then_postponed(*args: Any) -> list[tuple[str, UUID | None]]:
        rows = real_due(*args)
        with get_session_with_current_tenant() as other_session:
            postpone_archive_cleanup__no_commit(
                other_session,
                file_id,
                datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(hours=1),
            )
            other_session.commit()
        return rows

    monkeypatch.setattr(archive_cleanup, "get_due_archive_cleanups", due_then_postponed)
    try:
        _run_cleanup_task()
        assert _has_file(store, file_id)
        assert _cleanup_row(db_session, file_id) is not None
    finally:
        db_session.execute(
            delete_rows(SandboxArchiveCleanup).where(
                SandboxArchiveCleanup.file_id == file_id
            )
        )
        db_session.commit()


def test_purge_marks_fence_saves(tenant_context: None) -> None:  # noqa: ARG001
    """A sandbox mark that a release before the owner set wrote still counts,
    a purge also writes that mark for older workers and a user delete does
    not, and a purge with the same owner as a mark renews its TTL."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    sandbox_id = uuid4()
    legacy_key = LEGACY_PURGED_SANDBOX_PREFIX + str(sandbox_id)
    key = PURGED_SANDBOX_PREFIX + str(sandbox_id)
    try:
        tenant_cache.set(legacy_key, "1", ex=60)
        assert is_purged(tenant_cache, sandbox_id, uuid4())
        tenant_cache.delete(legacy_key)

        mark_purged(tenant_cache, sandbox_id=sandbox_id, owner=str(uuid4()))
        assert tenant_cache.get(legacy_key) is None
        mark_purged(tenant_cache, sandbox_id=sandbox_id)
        assert tenant_cache.get(legacy_key) is not None
        raw = tenant_cache.get(key)
        assert raw is not None
        assert tenant_cache.replace_if_value(key, raw, raw, ex=5)
        mark_purged(tenant_cache, sandbox_id=sandbox_id)
        assert tenant_cache.ttl(key) > 60
    finally:
        tenant_cache.delete(legacy_key)
        tenant_cache.delete(key)


def test_an_empty_save_of_a_session_purged_during_the_listing_is_not_written(
    tenant_context: None,  # noqa: ARG001
) -> None:
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    session_id = uuid4()

    def list_files(**_kwargs: object) -> SimpleNamespace:
        mark_purged(tenant_cache, session_id=session_id)
        return SimpleNamespace(truncated=False, entries=[])

    try:
        with session_save_lock(tenant_cache, session_id) as held:
            assert held
            with pytest.raises(SessionPurgedError):
                save_session(
                    tenant_cache,
                    SimpleNamespace(list_files=list_files),  # ty: ignore[invalid-argument-type]
                    SimpleNamespace(),  # ty: ignore[invalid-argument-type]
                    SimpleNamespace(),  # ty: ignore[invalid-argument-type]
                    uuid4(),
                    session_id,
                )
        assert get_session_save(tenant_cache, session_id) is None
    finally:
        tenant_cache.delete(PURGED_SESSION_PREFIX + str(session_id))
