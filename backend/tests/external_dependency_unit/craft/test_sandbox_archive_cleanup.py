"""The archive cleanup task deletes session archives that no save keeps:
orphaned uploads, archives whose delete failed, the archives of a deleted
user, and browser profiles past their TTL."""

from __future__ import annotations

import datetime
import hashlib
import io
import time
from collections.abc import Generator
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
from onyx.db.enums import SandboxStatus
from onyx.db.models import SandboxArchiveCleanup, User
from onyx.db.users import delete_user_from_db
from onyx.file_store.file_store import PresignableFileStore, get_default_file_store
from onyx.file_store.models import PresignedUpload
from onyx.server.features.sandbox.firecracker import archive_cleanup
from onyx.server.features.sandbox.firecracker import purge as purge_module
from onyx.server.features.sandbox.firecracker.archive_cleanup import (
    schedule_archive_deletes,
)
from onyx.server.features.sandbox.firecracker.harness_state import (
    SAVED_SESSIONS_PREFIX,
    SESSION_SAVE_PREFIX,
    add_id,
    get_session_save,
    set_session_save,
)
from onyx.server.features.sandbox.firecracker.models import SessionSave
from onyx.server.features.sandbox.firecracker.session_saves import (
    ARCHIVE_FILE_TYPE,
    SESSION_SAVE_MAX_SECONDS,
    FileStoreArchiveStore,
    delete_session_archives,
)
from onyx.server.features.sandbox.models import HarnessSandboxRef
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.craft.db_helpers import make_sandbox, make_user

_DAY_SECONDS = 24 * 60 * 60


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
def users(db_session: Session) -> Generator[list[User], None, None]:
    made: list[User] = []
    yield made
    db_session.rollback()
    for user in made:
        if db_session.get(User, user.id) is not None:
            delete_user_from_db(user, db_session)


def _save_archive(store: PresignableFileStore, content: bytes = b"archive") -> str:
    return store.save_file(
        content=io.BytesIO(content),
        display_name="test-archive",
        file_origin=FileOrigin.SANDBOX_SNAPSHOT,
        file_type=ARCHIVE_FILE_TYPE,
        file_id=str(uuid4()),
    )


def _has_file(store: PresignableFileStore, file_id: str) -> bool:
    return store.has_file(file_id, FileOrigin.SANDBOX_SNAPSHOT, ARCHIVE_FILE_TYPE)


def _cleanup_row(db_session: Session, file_id: str) -> SandboxArchiveCleanup | None:
    db_session.expire_all()
    return db_session.scalar(
        select(SandboxArchiveCleanup).where(SandboxArchiveCleanup.file_id == file_id)
    )


def _run_cleanup_task() -> None:
    sandbox_tasks.clean_up_sandbox_archives_task.run(tenant_id=get_current_tenant_id())  # ty: ignore[invalid-argument-type]


def test_an_orphaned_upload_is_deleted_after_its_time(
    db_session: Session,
    store: PresignableFileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploads: list[PresignedUpload] = []
    presign = store.presign_upload

    def record(**kwargs: Any) -> PresignedUpload:
        uploads.append(presign(**kwargs))
        return uploads[-1]

    monkeypatch.setattr(store, "presign_upload", record)
    content = b"orphaned archive"
    _, request = FileStoreArchiveStore(store).presign_upload(
        size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        session_id=uuid4(),
    )
    requests.request(
        request.method,
        request.url.get_secret_value(),
        headers=request.headers,
        data=content,
        timeout=30,
    ).raise_for_status()
    # The finalize never runs: no file record and no save names the object.
    file_id = uploads[0].file_id
    bucket = store._presign_bucket_name()
    key = store._presign_object_key(file_id)
    assert store._stat_object(bucket, key) is not None
    row = _cleanup_row(db_session, file_id)
    assert row is not None
    assert row.delete_after > datetime.datetime.now(
        datetime.timezone.utc
    ) + datetime.timedelta(seconds=SESSION_SAVE_MAX_SECONDS)

    # A save that still runs keeps its upload.
    _run_cleanup_task()
    assert store._stat_object(bucket, key) is not None

    db_session.execute(
        update(SandboxArchiveCleanup)
        .where(SandboxArchiveCleanup.file_id == file_id)
        .values(
            delete_after=datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(seconds=1)
        )
    )
    db_session.commit()
    _run_cleanup_task()

    assert store._stat_object(bucket, key) is None
    assert _cleanup_row(db_session, file_id) is None


def test_an_upload_that_its_session_save_names_stays(
    db_session: Session,
    store: PresignableFileStore,
) -> None:
    """A save that committed but stopped before it dropped its upload's row,
    or whose commit reply was lost."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    session_id = uuid4()
    kept, orphaned = _save_archive(store), _save_archive(store)
    schedule_archive_deletes([kept, orphaned], delay_seconds=-1, session_id=session_id)
    set_session_save(
        tenant_cache,
        session_id,
        SessionSave(
            file_id=kept, size_bytes=7, sha256="0" * 64, roots=["work"], saved_at=0.0
        ),
    )
    try:
        _run_cleanup_task()

        assert _has_file(store, kept)
        assert _cleanup_row(db_session, kept) is None
        assert not _has_file(store, orphaned)
        assert _cleanup_row(db_session, orphaned) is None
    finally:
        tenant_cache.delete(SESSION_SAVE_PREFIX + str(session_id))


def test_a_delete_request_written_after_an_upload_row_is_kept(
    db_session: Session,
    store: PresignableFileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A user delete turns a committed upload's row into a plain delete while
    the task checks the save: the task must not drop that request."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    session_id = uuid4()
    file_id = _save_archive(store)
    schedule_archive_deletes([file_id], delay_seconds=-1, session_id=session_id)
    set_session_save(
        tenant_cache,
        session_id,
        SessionSave(
            file_id=file_id, size_bytes=7, sha256="0" * 64, roots=["work"], saved_at=0.0
        ),
    )
    real_get = archive_cleanup.get_session_save

    def user_deletes_meanwhile(cache: Any, sid: UUID) -> SessionSave | None:
        save = real_get(cache, sid)
        schedule_archive_deletes([file_id])
        return save

    monkeypatch.setattr(archive_cleanup, "get_session_save", user_deletes_meanwhile)
    try:
        _run_cleanup_task()
        row = _cleanup_row(db_session, file_id)
        assert row is not None and row.session_id is None
    finally:
        tenant_cache.delete(SESSION_SAVE_PREFIX + str(session_id))


def test_a_save_does_not_turn_a_user_delete_back_into_an_upload_row(
    db_session: Session,
    store: PresignableFileStore,
) -> None:
    file_id = _save_archive(store)
    schedule_archive_deletes([file_id])
    schedule_archive_deletes([file_id], session_id=uuid4())
    row = _cleanup_row(db_session, file_id)
    assert row is not None and row.session_id is None
    schedule_archive_deletes([file_id])
    _run_cleanup_task()
    assert not _has_file(store, file_id)


def test_a_clear_whose_delete_fails_leaves_no_save_that_names_the_archive(
    db_session: Session,
    store: PresignableFileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    sandbox_id = uuid4()
    file_id = _save_archive(store)
    set_session_save(
        tenant_cache,
        sandbox_id,
        SessionSave(
            file_id=file_id,
            size_bytes=7,
            sha256="0" * 64,
            roots=["chrome"],
            saved_at=0.0,
        ),
    )

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("file store down")

    try:
        with monkeypatch.context() as patched:
            patched.setattr(store, "delete_file", fail)
            with pytest.raises(RuntimeError):
                delete_session_archives(
                    tenant_cache, FileStoreArchiveStore(store), sandbox_id, sandbox_id
                )
        assert get_session_save(tenant_cache, sandbox_id) is None
        assert _cleanup_row(db_session, file_id) is not None

        _run_cleanup_task()

        assert not _has_file(store, file_id)
    finally:
        tenant_cache.delete(SESSION_SAVE_PREFIX + str(sandbox_id))


def test_a_failed_delete_keeps_its_row_and_the_task_deletes_the_file(
    db_session: Session,
    store: PresignableFileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_id = _save_archive(store)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("file store down")

    with monkeypatch.context() as patched:
        patched.setattr(store, "delete_file", fail)
        with pytest.raises(RuntimeError):
            FileStoreArchiveStore(store).delete(file_id)

    assert _has_file(store, file_id)
    assert _cleanup_row(db_session, file_id) is not None

    _run_cleanup_task()

    assert not _has_file(store, file_id)
    assert _cleanup_row(db_session, file_id) is None


def test_a_user_delete_records_every_archive_of_the_users_sandbox(
    db_session: Session,
    store: PresignableFileStore,
    users: list[User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The background purge after the commit is lost.
    monkeypatch.setattr(
        users_module, "purge_harness_sandboxes_in_background", lambda _ids: None
    )
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    user = make_user(db_session, standard_account=True)
    users.append(user)
    sandbox_id = make_sandbox(db_session, user, status=SandboxStatus.SLEEPING).id
    db_session.commit()
    chat_id = uuid4()
    chat_archive = _save_archive(store)
    profile_archive = _save_archive(store)
    for session_id, file_id in ((chat_id, chat_archive), (sandbox_id, profile_archive)):
        set_session_save(
            tenant_cache,
            session_id,
            SessionSave(
                file_id=file_id,
                size_bytes=7,
                sha256="0" * 64,
                roots=["work"],
                saved_at=time.time(),
            ),
        )
    add_id(tenant_cache, SAVED_SESSIONS_PREFIX, sandbox_id, str(chat_id))
    try:
        delete_user_from_db(user, db_session)
        users.remove(user)

        now = datetime.datetime.now(datetime.timezone.utc)
        for file_id in (chat_archive, profile_archive):
            row = _cleanup_row(db_session, file_id)
            assert row is not None
            assert row.delete_after <= now

        _run_cleanup_task()

        assert not _has_file(store, chat_archive)
        assert not _has_file(store, profile_archive)
    finally:
        for session_id in (chat_id, sandbox_id):
            tenant_cache.delete(SESSION_SAVE_PREFIX + str(session_id))
        tenant_cache.delete(SAVED_SESSIONS_PREFIX + str(sandbox_id))


class _ClearingSandbox:
    """Clears a browser profile as the daemon harness does, without a VM."""

    def __init__(self, store: PresignableFileStore) -> None:
        self.cleared: list[UUID] = []
        self._archives = FileStoreArchiveStore(store)

    def clear_browser_data(
        self,
        ref: HarnessSandboxRef,
        older_than: float | None = None,  # noqa: ARG002
    ) -> bool:
        self.cleared.append(ref.sandbox_id)
        delete_session_archives(
            get_cache_backend(tenant_id=ref.tenant_id),
            self._archives,
            ref.sandbox_id,
            ref.sandbox_id,
        )
        return True


def test_a_browser_profile_past_its_ttl_is_purged(
    db_session: Session,
    store: PresignableFileStore,
    users: list[User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox = _ClearingSandbox(store)
    monkeypatch.setattr(purge_module, "HARNESS_SANDBOX_CONFIGURED", True)
    monkeypatch.setattr(
        "onyx.server.features.sandbox.harness_factory.get_harness_sandbox",
        lambda: sandbox,
    )
    monkeypatch.setattr(sandbox_tasks, "SANDBOX_BROWSER_PROFILE_TTL_DAYS", 30)
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    profiles: dict[UUID, str] = {}
    for age_days in (31, 29):
        user = make_user(db_session, standard_account=True)
        users.append(user)
        sandbox_id = make_sandbox(db_session, user, status=SandboxStatus.SLEEPING).id
        db_session.commit()
        file_id = _save_archive(store)
        set_session_save(
            tenant_cache,
            sandbox_id,
            SessionSave(
                file_id=file_id,
                size_bytes=7,
                sha256="0" * 64,
                roots=["chrome"],
                saved_at=time.time() - age_days * _DAY_SECONDS,
            ),
        )
        add_id(tenant_cache, SAVED_SESSIONS_PREFIX, sandbox_id, str(sandbox_id))
        profiles[sandbox_id] = file_id
    expired, fresh = list(profiles)
    try:
        _run_cleanup_task()

        assert expired in sandbox.cleared
        assert fresh not in sandbox.cleared
        assert not _has_file(store, profiles[expired])
        assert get_session_save(tenant_cache, expired) is None
        assert _has_file(store, profiles[fresh])
        assert get_session_save(tenant_cache, fresh) is not None
    finally:
        for sandbox_id in profiles:
            tenant_cache.delete(SESSION_SAVE_PREFIX + str(sandbox_id))
            tenant_cache.delete(SAVED_SESSIONS_PREFIX + str(sandbox_id))


def test_a_delete_that_keeps_failing_does_not_block_later_rows(
    db_session: Session,
    store: PresignableFileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stuck, later = _save_archive(store), _save_archive(store)
    schedule_archive_deletes([stuck], delay_seconds=-120)
    schedule_archive_deletes([later], delay_seconds=-60)
    monkeypatch.setattr(archive_cleanup, "_DUE_BATCH_SIZE", 1)
    delete = store.delete_file

    def fail_on_stuck(file_id: str, *args: Any, **kwargs: Any) -> None:
        if file_id == stuck:
            raise RuntimeError("permanent failure")
        delete(file_id, *args, **kwargs)

    monkeypatch.setattr(store, "delete_file", fail_on_stuck)
    try:
        _run_cleanup_task()
        row = _cleanup_row(db_session, stuck)
        assert row is not None
        assert row.delete_after > datetime.datetime.now(datetime.timezone.utc)

        _run_cleanup_task()

        assert not _has_file(store, later)
        assert _cleanup_row(db_session, later) is None
    finally:
        monkeypatch.undo()
        db_session.execute(
            delete_rows(SandboxArchiveCleanup).where(
                SandboxArchiveCleanup.file_id.in_([stuck, later])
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
