"""The archive cleanup task deletes the session archives that no save
keeps: orphaned uploads, archives whose delete failed, and the archives of a
deleted user or chat whose purge was lost, also when the cache failed during
the delete."""

from __future__ import annotations

import datetime
import hashlib
import io
from collections.abc import Callable, Generator
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
import requests
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.sandbox import tasks as sandbox_tasks
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend, CacheLock
from onyx.configs.constants import FileOrigin
from onyx.db import users as users_module
from onyx.db.chat import create_chat_session, delete_chat_session
from onyx.db.enums import SandboxStatus
from onyx.db.models import (
    SandboxArchiveCleanup,
    SandboxPurgeRequest,
    SandboxSessionCleanup,
)
from onyx.db.sandbox import add_sandbox_purge_requests__no_commit
from onyx.db.users import delete_user_from_db
from onyx.file_store.file_store import (
    PresignableFileStore,
    S3BackedFileStore,
    get_default_file_store,
)
from onyx.microvm.models import FileType
from onyx.server.features.sandbox import harness_factory
from onyx.server.features.sandbox.container.transfer import FileStoreArchives
from onyx.server.features.sandbox.firecracker import archive_cleanup, session_saves
from onyx.server.features.sandbox.firecracker import purge as purge_module
from onyx.server.features.sandbox.firecracker.archive_cleanup import (
    schedule_archive_deletes,
)
from onyx.server.features.sandbox.firecracker.harness_state import (
    PURGED_SESSION_PREFIX,
    SAVED_SESSIONS_PREFIX,
    SESSION_SAVE_PREFIX,
    add_id,
    get_ids,
    get_session_save,
    mark_purged,
    set_session_save,
)
from onyx.server.features.sandbox.firecracker.models import (
    CapturedArchive,
    SessionSave,
)
from onyx.server.features.sandbox.firecracker.session_saves import (
    ARCHIVE_FILE_TYPE,
    SAVE_CLEANUP_DELAY_SECONDS,
    SESSION_SAVE_MAX_SECONDS,
    FileStoreArchiveStore,
    SessionSaveError,
    delete_session_archives,
    save_session,
    session_save_lock,
)
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.craft.db_helpers import make_sandbox, make_user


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
def harness_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archive_cleanup, "HARNESS_SANDBOX_CONFIGURED", True)
    monkeypatch.setattr(purge_module, "HARNESS_SANDBOX_CONFIGURED", True)
    monkeypatch.setattr("onyx.microvm.configs.HARNESS_SANDBOX_CONFIGURED", True)


@pytest.fixture
def save_keys(
    tenant_context: None,  # noqa: ARG001
) -> Generator[list[str], None, None]:
    keys: list[str] = []
    yield keys
    cache = get_cache_backend(tenant_id=get_current_tenant_id())
    for key in keys:
        cache.delete(key)


def _put_save(
    keys: list[str], session_id: UUID, file_id: str, sandbox_id: UUID | None = None
) -> None:
    cache = get_cache_backend(tenant_id=get_current_tenant_id())
    save = SessionSave(
        file_id=file_id, size_bytes=7, sha256="0" * 64, roots=["work"], saved_at=0.0
    )
    set_session_save(cache, session_id, save)
    keys.append(SESSION_SAVE_PREFIX + str(session_id))
    if sandbox_id is not None:
        add_id(cache, SAVED_SESSIONS_PREFIX, sandbox_id, str(session_id))
        keys.append(SAVED_SESSIONS_PREFIX + str(sandbox_id))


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


def _make_due(
    db_session: Session,
    session_ids: list[UUID] | None = None,
    sandbox_ids: list[UUID] | None = None,
    file_ids: list[str] | None = None,
) -> None:
    """Make this test's session cleanups, purge requests and archive rows
    due now. Rows that other tests left keep their times."""
    now = datetime.datetime.now(datetime.timezone.utc)
    db_session.execute(
        update(SandboxSessionCleanup)
        .where(SandboxSessionCleanup.session_id.in_(session_ids or []))
        .values(resolve_after=now)
    )
    db_session.execute(
        update(SandboxPurgeRequest)
        .where(SandboxPurgeRequest.sandbox_id.in_(sandbox_ids or []))
        .values(purge_after=now)
    )
    db_session.execute(
        update(SandboxArchiveCleanup)
        .where(SandboxArchiveCleanup.file_id.in_(file_ids or []))
        .values(delete_after=now)
    )
    db_session.commit()


class _FailingCache:
    def __getattr__(self, _name: str) -> Callable[..., object]:
        def fail(*_args: object, **_kwargs: object) -> object:
            raise ConnectionError("cache down")

        return fail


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

    row.delete_after = now
    db_session.commit()
    _run_cleanup_task()

    assert store._stat_object(bucket, key) is None
    assert _cleanup_row(db_session, file_id) is None


def test_an_archive_that_its_session_save_names_stays_and_its_row_goes(
    db_session: Session, store: PresignableFileStore, save_keys: list[str]
) -> None:
    """An upload whose save committed but did not drop its row. The archive
    stays. The row goes, so the drain before a downgrade ends, and the task
    changes the record's fence, so a save that stalled past its lock cannot
    publish a replacement."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    session_id = uuid4()
    kept, orphaned = _save_archive(store), _save_archive(store)
    schedule_archive_deletes([kept, orphaned], delay_seconds=-1, session_id=session_id)
    _put_save(save_keys, session_id, kept)
    read_before = get_session_save(tenant_cache, session_id)

    _run_cleanup_task()

    assert _has_file(store, kept)
    assert _cleanup_row(db_session, kept) is None
    save = get_session_save(tenant_cache, session_id)
    assert save is not None and save.file_id == kept
    assert read_before is not None and save != read_before
    assert not _has_file(store, orphaned)
    assert _cleanup_row(db_session, orphaned) is None


def test_a_row_that_a_save_writes_again_during_the_cleanup_stays(
    db_session: Session,
    store: PresignableFileStore,
    save_keys: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cleanup reads that the save names the archive. Then another save
    that replaces the archive writes its row again, before it publishes its
    own archive. That row must stay, or nothing deletes the archive if the
    save stops after it publishes."""
    session_id = uuid4()
    current = _save_archive(store)
    schedule_archive_deletes([current], delay_seconds=-1, session_id=session_id)
    _put_save(save_keys, session_id, current)
    read_save = archive_cleanup.get_session_save

    def save_writes_the_row_again(
        cache: CacheBackend, read_session_id: UUID
    ) -> SessionSave | None:
        save = read_save(cache, read_session_id)
        if read_session_id != session_id:
            return save
        schedule_archive_deletes(
            [current],
            delay_seconds=SAVE_CLEANUP_DELAY_SECONDS,
            session_id=session_id,
        )
        return save

    monkeypatch.setattr(archive_cleanup, "get_session_save", save_writes_the_row_again)
    _run_cleanup_task()

    row = _cleanup_row(db_session, current)
    assert row is not None
    assert row.session_id == session_id
    assert row.delete_after > datetime.datetime.now(datetime.timezone.utc)
    assert _has_file(store, current)
    db_session.delete(row)
    db_session.commit()


def test_a_superseded_archive_whose_save_did_not_commit_stays(
    db_session: Session,
    store: PresignableFileStore,
    save_keys: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The row for the replaced archive is due only after the save has
    ended. The save did not commit, so its record still names the archive:
    the archive stays and the row goes."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    sandbox_id, session_id = uuid4(), uuid4()
    previous, new = _save_archive(store), _save_archive(store)
    _put_save(save_keys, session_id, previous)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise ConnectionError("cache down")

    with monkeypatch.context() as down, pytest.raises(ConnectionError):
        down.setattr(session_saves, "replace_session_save_if", fail)
        _save_new_archive_during(store, sandbox_id, session_id, new, lambda: None)

    row = _cleanup_row(db_session, previous)
    assert row is not None
    assert row.session_id == session_id
    now = datetime.datetime.now(datetime.timezone.utc)
    assert row.delete_after > now + datetime.timedelta(seconds=SESSION_SAVE_MAX_SECONDS)
    save = get_session_save(tenant_cache, session_id)
    assert save is not None and save.file_id == previous

    row.delete_after = now
    db_session.commit()
    _run_cleanup_task()

    assert _has_file(store, previous)
    assert _cleanup_row(db_session, previous) is None


def test_two_rows_of_a_session_keep_the_later_time(
    db_session: Session,
    store: PresignableFileStore,  # noqa: ARG001
) -> None:
    session_id, file_id = uuid4(), str(uuid4())
    schedule_archive_deletes([file_id], delay_seconds=60, session_id=session_id)
    schedule_archive_deletes([file_id], delay_seconds=3600, session_id=session_id)

    row = _cleanup_row(db_session, file_id)
    assert row is not None
    now = datetime.datetime.now(datetime.timezone.utc)
    assert row.delete_after > now + datetime.timedelta(seconds=1800)

    # A delete request wins and keeps the earlier time.
    schedule_archive_deletes([file_id], delay_seconds=0)
    row = _cleanup_row(db_session, file_id)
    assert row is not None
    assert row.session_id is None
    assert row.delete_after <= datetime.datetime.now(datetime.timezone.utc)
    db_session.delete(row)
    db_session.commit()


def test_a_failed_mirror_delete_keeps_the_row(
    db_session: Session,
    store: PresignableFileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a legacy MinIO mirror, a mirror copy that fails to delete keeps
    the file record and the row, and the task tries again later."""
    if not isinstance(store, S3BackedFileStore):
        pytest.skip("only the S3 store has a legacy MinIO mirror")
    file_id = _save_archive(store)
    mirror_deletes: list[str] = []

    def fail(**kwargs: str) -> None:
        mirror_deletes.append(kwargs["Key"])
        raise ConnectionError("MinIO down")

    mirror = SimpleNamespace(delete_object=fail)
    with monkeypatch.context() as down:
        down.setattr(S3BackedFileStore, "_get_legacy_write_client", lambda _s: mirror)
        schedule_archive_deletes([file_id])
        _run_cleanup_task()

    assert mirror_deletes
    assert _has_file(store, file_id)
    row = _cleanup_row(db_session, file_id)
    assert row is not None
    assert row.delete_after > datetime.datetime.now(datetime.timezone.utc)

    row.delete_after = datetime.datetime.now(datetime.timezone.utc)
    db_session.commit()
    _run_cleanup_task()

    assert not _has_file(store, file_id)
    assert _cleanup_row(db_session, file_id) is None


def test_a_failed_archive_delete_is_retried_by_the_cleanup_task(
    db_session: Session,
    store: PresignableFileStore,
    save_keys: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    sandbox_id = uuid4()
    file_id = _save_archive(store)
    _put_save(save_keys, sandbox_id, file_id)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("file store down")

    with monkeypatch.context() as patched:
        patched.setattr(store, "delete_file", fail)
        with pytest.raises(RuntimeError):
            delete_session_archives(
                tenant_cache, FileStoreArchiveStore(store), sandbox_id, sandbox_id
            )
    assert get_session_save(tenant_cache, sandbox_id) is None
    assert _has_file(store, file_id)

    _run_cleanup_task()

    assert not _has_file(store, file_id)
    assert _cleanup_row(db_session, file_id) is None


def _save_new_archive_during(
    store: PresignableFileStore,
    sandbox_id: UUID,
    session_id: UUID,
    file_id: str,
    during_capture: Callable[[], object],
    held_locks: list[CacheLock] | None = None,
) -> None:
    """Run `save_session` under the session's save lock, with a stub daemon
    and a capture that returns `file_id` after `during_capture()`. The held
    lock goes into `held_locks`, so a test can release it to make the save
    lose ownership."""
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
        if held_locks is not None:
            held_locks.append(held)
        save_session(
            tenant_cache,
            daemon,  # ty: ignore[invalid-argument-type]
            SimpleNamespace(capture=capture),  # ty: ignore[invalid-argument-type]
            FileStoreArchiveStore(store),
            sandbox_id,
            session_id,
            lock=held,
        )


def test_a_save_that_commits_during_a_user_delete_leaves_no_archive(
    db_session: Session,
    store: PresignableFileStore,
    save_keys: list[str],
    harness_on: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The user delete commits while a save of the user's sandbox runs, and
    the background purge after the commit is lost. The cleanup task retries
    the purge until it succeeds."""
    monkeypatch.setattr(
        users_module, "purge_harness_sandboxes_in_background", lambda _ids: None
    )
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    archives = FileStoreArchiveStore(store)
    purges: list[UUID] = []
    mine: list[UUID] = []

    def purge_sandbox(*, tenant_id: str, sandbox_id: UUID) -> None:  # noqa: ARG001
        """The archive part of the real purge. The first try fails. Due
        requests of other tests stay due."""
        if sandbox_id not in mine:
            raise RuntimeError("not this test's sandbox")
        purges.append(sandbox_id)
        if len(purges) == 1:
            raise RuntimeError("host agent down")
        mark_purged(tenant_cache, sandbox_id=sandbox_id)
        for s in get_ids(tenant_cache, SAVED_SESSIONS_PREFIX, sandbox_id):
            delete_session_archives(tenant_cache, archives, sandbox_id, UUID(s))

    monkeypatch.setattr(
        harness_factory,
        "get_harness_sandbox",
        lambda: SimpleNamespace(purge_sandbox=purge_sandbox),
    )
    user = make_user(db_session, standard_account=True)
    sandbox_id = make_sandbox(db_session, user, status=SandboxStatus.RUNNING).id
    mine.append(sandbox_id)
    db_session.commit()
    session_id, old, new = uuid4(), _save_archive(store), _save_archive(store)
    _put_save(save_keys, session_id, old, sandbox_id=sandbox_id)
    save_keys.append("sandbox_fc:purged_sandbox:" + str(sandbox_id))

    _save_new_archive_during(
        store,
        sandbox_id,
        session_id,
        new,
        lambda: delete_user_from_db(user, db_session),
    )
    _run_cleanup_task()
    assert not _has_file(store, old)
    # The purge request is not due yet.
    assert _has_file(store, new)

    db_session.execute(
        update(SandboxPurgeRequest)
        .where(SandboxPurgeRequest.sandbox_id == sandbox_id)
        .values(purge_after=datetime.datetime.now(datetime.timezone.utc))
    )
    db_session.commit()
    _run_cleanup_task()
    assert purges == [sandbox_id]
    # The task read the save that committed after the delete, so its archive
    # goes although the purge failed.
    assert not _has_file(store, new)
    # The failed purge waits, so it does not take the time of the others.
    db_session.expire_all()
    request = db_session.get(SandboxPurgeRequest, sandbox_id)
    assert request is not None
    assert request.purge_after > datetime.datetime.now(datetime.timezone.utc)
    _run_cleanup_task()
    assert purges == [sandbox_id]

    db_session.execute(
        update(SandboxPurgeRequest)
        .where(SandboxPurgeRequest.sandbox_id == sandbox_id)
        .values(purge_after=datetime.datetime.now(datetime.timezone.utc))
    )
    db_session.commit()
    _run_cleanup_task()
    assert purges == [sandbox_id, sandbox_id]
    db_session.expire_all()
    assert db_session.get(SandboxPurgeRequest, sandbox_id) is None


def test_a_chat_delete_whose_purge_is_lost_leaves_no_archive(
    db_session: Session,
    store: PresignableFileStore,
    save_keys: list[str],
    harness_on: None,  # noqa: ARG001
) -> None:
    user = make_user(db_session, standard_account=True)
    chat_id = create_chat_session(db_session, None, user.id, None).id
    file_id = _save_archive(store)
    _put_save(save_keys, chat_id, file_id)

    # No purge runs after the delete.
    delete_chat_session(user.id, chat_id, db_session, hard_delete=True)
    _run_cleanup_task()
    # The task reads the save record only after the longest save.
    assert _has_file(store, file_id)

    _make_due(db_session, session_ids=[chat_id])
    _run_cleanup_task()

    assert not _has_file(store, file_id)
    assert _cleanup_row(db_session, file_id) is None


class _SaveStopped(Exception):
    """The saving process stops."""


def test_a_chat_cleanup_waits_for_a_save_that_stops_after_it_publishes(
    db_session: Session,
    store: PresignableFileStore,
    save_keys: list[str],
    harness_on: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The purge after the chat delete is lost. A save of the chat runs when
    the task resolves the chat, publishes, and stops before its purge check.
    The task leaves the chat while the save holds its lock, so it reads the
    new save afterwards and deletes both archives."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    user = make_user(db_session, standard_account=True)
    chat_id = create_chat_session(db_session, None, user.id, None).id
    old, new = _save_archive(store), _save_archive(store)
    _put_save(save_keys, chat_id, old)
    save_keys.append(PURGED_SESSION_PREFIX + str(chat_id))
    delete_chat_session(user.id, chat_id, db_session, hard_delete=True)
    _make_due(db_session, session_ids=[chat_id])
    real_is_purged = session_saves.is_purged
    checks: list[int] = []

    def stop_at_the_purge_check(*args: object) -> bool:
        checks.append(1)
        if len(checks) == 2:
            raise _SaveStopped()
        return real_is_purged(*args)  # ty: ignore[invalid-argument-type]

    def upload_then_clean_up() -> None:
        # The row that the presign of the upload writes.
        schedule_archive_deletes(
            [new], delay_seconds=SAVE_CLEANUP_DELAY_SECONDS, session_id=chat_id
        )
        _run_cleanup_task()

    monkeypatch.setattr(session_saves, "is_purged", stop_at_the_purge_check)
    with pytest.raises(_SaveStopped):
        _save_new_archive_during(store, uuid4(), chat_id, new, upload_then_clean_up)
    save = get_session_save(tenant_cache, chat_id)
    assert save is not None and save.file_id == new

    _make_due(db_session, session_ids=[chat_id], file_ids=[old, new])
    _run_cleanup_task()

    assert not _has_file(store, old)
    assert not _has_file(store, new)


def test_a_save_that_loses_its_lock_before_it_publishes_keeps_no_orphan(
    db_session: Session,
    store: PresignableFileStore,
    save_keys: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The save writes the row for the archive that it replaces, then stalls
    until its lock expires and the row is due. The task keeps the row,
    because the save record still names the archive. The save must then not
    publish: if it did and stopped before its own delete, nothing would
    delete the old archive."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    sandbox_id, session_id = uuid4(), uuid4()
    old, new = _save_archive(store), _save_archive(store)
    _put_save(save_keys, session_id, old)
    real_schedule = session_saves.schedule_archive_deletes
    held_locks: list[CacheLock] = []

    def stall_past_the_lock(
        file_ids: list[str], delay_seconds: float = 0.0, session_id: UUID | None = None
    ) -> None:
        real_schedule(file_ids, delay_seconds, session_id)
        if file_ids == [old]:
            held_locks[0].release()
            _make_due(db_session, file_ids=[old])
            _run_cleanup_task()

    def stop(*_args: object, **_kwargs: object) -> None:
        raise _SaveStopped()

    monkeypatch.setattr(session_saves, "schedule_archive_deletes", stall_past_the_lock)
    # A save that publishes stops before it deletes the old archive.
    monkeypatch.setattr(session_saves, "forget_archive", stop)
    with pytest.raises((SessionSaveError, _SaveStopped)):
        _save_new_archive_during(
            store, sandbox_id, session_id, new, lambda: None, held_locks
        )
    _run_cleanup_task()

    save = get_session_save(tenant_cache, session_id)
    assert save is not None
    for file_id in (old, new):
        assert (
            file_id == save.file_id
            or not _has_file(store, file_id)
            or _cleanup_row(db_session, file_id) is not None
        )


def test_a_save_that_stalls_after_its_lock_check_keeps_the_superseded_row(
    db_session: Session,
    store: PresignableFileStore,
    save_keys: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The save passes its lock check, then stalls until its lock expires
    and the row of the replaced archive is due. The task runs while the
    record still names that archive, so it removes the row. The save then
    tries to publish and stops before it deletes its own archive. No
    archive may stay without a record that names it or a row."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    sandbox_id, session_id = uuid4(), uuid4()
    old, new = _save_archive(store), _save_archive(store)
    _put_save(save_keys, session_id, old)
    # The upload's row, as `presign_upload` writes it.
    schedule_archive_deletes(
        [new], delay_seconds=SAVE_CLEANUP_DELAY_SECONDS, session_id=session_id
    )
    real_replace = session_saves.replace_session_save_if
    held_locks: list[CacheLock] = []

    def stall_then_publish(
        cache: CacheBackend,
        save_session_id: UUID,
        expected: SessionSave | None,
        save: SessionSave,
    ) -> bool:
        held_locks[0].release()
        _make_due(db_session, file_ids=[old])
        _run_cleanup_task()
        assert _cleanup_row(db_session, old) is None
        return real_replace(cache, save_session_id, expected, save)

    def stop(*_args: object, **_kwargs: object) -> None:
        raise _SaveStopped()

    monkeypatch.setattr(session_saves, "replace_session_save_if", stall_then_publish)
    monkeypatch.setattr(session_saves, "_delete_archive", stop)
    with pytest.raises(_SaveStopped):
        _save_new_archive_during(
            store, sandbox_id, session_id, new, lambda: None, held_locks
        )
    save = get_session_save(tenant_cache, session_id)
    assert save is not None and save.file_id == old

    _make_due(db_session, file_ids=[new])
    _run_cleanup_task()

    assert _has_file(store, old)
    assert _cleanup_row(db_session, old) is None
    assert not _has_file(store, new)
    assert _cleanup_row(db_session, new) is None


def test_a_failed_delete_after_a_lost_lock_is_retried_by_the_task(
    db_session: Session,
    store: PresignableFileStore,
    save_keys: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The save loses its lock during the upload, after the task finished
    the upload's row. Its delete of the new archive fails. The delete must
    leave a row, so the task deletes the archive later."""
    sandbox_id, session_id = uuid4(), uuid4()
    old, new = _save_archive(store), _save_archive(store)
    _put_save(save_keys, session_id, old)
    held_locks: list[CacheLock] = []
    real_delete_file = store.delete_file

    def fail_for_new(file_id: str, **kwargs: Any) -> None:
        if file_id == new:
            raise ConnectionError("object store down")
        real_delete_file(file_id, **kwargs)

    with monkeypatch.context() as down, pytest.raises(SessionSaveError):
        down.setattr(store, "delete_file", fail_for_new)
        _save_new_archive_during(
            store,
            sandbox_id,
            session_id,
            new,
            lambda: held_locks[0].release(),
            held_locks,
        )

    assert _has_file(store, new)
    assert _cleanup_row(db_session, new) is not None
    _make_due(db_session, file_ids=[new])
    _run_cleanup_task()

    assert not _has_file(store, new)
    assert _cleanup_row(db_session, new) is None
    assert _has_file(store, old)


def test_the_task_leaves_the_row_of_a_container_upload_in_progress(
    db_session: Session,
    store: PresignableFileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A container save writes the row for its archive, then uploads it. The
    row is due while the upload runs. The task leaves the row while the save
    holds the lock, so the archive goes when the save stops before it
    publishes."""
    tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
    session_id = uuid4()
    real_save_file = store.save_file

    def clean_up_then_upload(**kwargs: Any) -> str:
        _make_due(db_session, file_ids=[kwargs["file_id"]])
        _run_cleanup_task()
        return real_save_file(**kwargs)

    monkeypatch.setattr(store, "save_file", clean_up_then_upload)
    with session_save_lock(tenant_cache, session_id) as held:
        assert held
        file_id = FileStoreArchives(store).save(io.BytesIO(b"archive"), session_id)
    # The save stops before it publishes.
    assert _cleanup_row(db_session, file_id) is not None

    _make_due(db_session, file_ids=[file_id])
    _run_cleanup_task()

    assert not _has_file(store, file_id)
    assert _cleanup_row(db_session, file_id) is None


def test_a_failed_delete_keeps_the_time_of_a_row_written_again(
    db_session: Session,
    store: PresignableFileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """While the task deletes a session's due archive, a delete request
    replaces the row. The delete fails. The task postpones only the row that
    it read, so the request stays due."""
    session_id, file_id = uuid4(), _save_archive(store)
    schedule_archive_deletes([file_id], delay_seconds=-1, session_id=session_id)
    real_delete = archive_cleanup._delete_stored_archive

    def request_then_fail(deleted: str) -> None:
        if deleted != file_id:
            return real_delete(deleted)
        schedule_archive_deletes([file_id])
        raise RuntimeError("file store down")

    with monkeypatch.context() as down:
        down.setattr(archive_cleanup, "_delete_stored_archive", request_then_fail)
        _run_cleanup_task()

    row = _cleanup_row(db_session, file_id)
    assert row is not None
    assert row.session_id is None
    assert row.delete_after <= datetime.datetime.now(datetime.timezone.utc)
    _run_cleanup_task()
    assert not _has_file(store, file_id)
    assert _cleanup_row(db_session, file_id) is None


def test_slow_purges_leave_time_for_the_archive_deletes(
    db_session: Session,
    store: PresignableFileStore,
    harness_on: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox_ids = [uuid4(), uuid4()]
    add_sandbox_purge_requests__no_commit(
        db_session, sandbox_ids, datetime.datetime.now(datetime.timezone.utc)
    )
    db_session.commit()
    file_id = _save_archive(store)
    schedule_archive_deletes([file_id])
    purged: list[UUID] = []
    # Each purge takes 400 of the 600 seconds.
    now = [0.0]
    clock = SimpleNamespace(monotonic=lambda: now[0])

    def slow_purge(ids: list[UUID]) -> None:
        purged.extend(ids)
        now[0] += 400

    monkeypatch.setattr(sandbox_tasks, "time", clock)
    monkeypatch.setattr(archive_cleanup, "time", clock)
    monkeypatch.setattr(purge_module, "purge_harness_sandboxes", slow_purge)
    try:
        _run_cleanup_task()
    finally:
        db_session.execute(
            delete(SandboxPurgeRequest).where(
                SandboxPurgeRequest.sandbox_id.in_(sandbox_ids)
            )
        )
        db_session.commit()

    assert purged
    assert not _has_file(store, file_id)
    assert _cleanup_row(db_session, file_id) is None


def test_deletes_commit_while_the_cache_fails_and_the_task_finishes_them(
    db_session: Session,
    store: PresignableFileStore,
    save_keys: list[str],
    harness_on: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A chat delete and a user delete commit while the cache raises. The
    task deletes their archives once the cache answers, while the sandbox
    purge still fails."""
    monkeypatch.setattr(
        users_module, "purge_harness_sandboxes_in_background", lambda _ids: None
    )

    def purge_sandbox(*, tenant_id: str, sandbox_id: UUID) -> None:  # noqa: ARG001
        raise RuntimeError("host agent down")

    monkeypatch.setattr(
        harness_factory,
        "get_harness_sandbox",
        lambda: SimpleNamespace(purge_sandbox=purge_sandbox),
    )
    chat_user = make_user(db_session, standard_account=True)
    chat_id = create_chat_session(db_session, None, chat_user.id, None).id
    sandbox_user = make_user(db_session, standard_account=True)
    sandbox_id = make_sandbox(db_session, sandbox_user, status=SandboxStatus.RUNNING).id
    db_session.commit()
    session_id = uuid4()
    chat_archive, session_archive, profile_archive = (
        _save_archive(store),
        _save_archive(store),
        _save_archive(store),
    )
    _put_save(save_keys, chat_id, chat_archive)
    _put_save(save_keys, session_id, session_archive, sandbox_id=sandbox_id)
    _put_save(save_keys, sandbox_id, profile_archive)

    with monkeypatch.context() as down:
        down.setattr(
            "onyx.cache.factory.get_cache_backend", lambda **_kw: _FailingCache()
        )
        down.setattr(
            archive_cleanup, "get_cache_backend", lambda **_kw: _FailingCache()
        )
        delete_chat_session(chat_user.id, chat_id, db_session, hard_delete=True)
        delete_user_from_db(sandbox_user, db_session)
        _make_due(db_session, session_ids=[chat_id], sandbox_ids=[sandbox_id])
        _run_cleanup_task()

    archives = [chat_archive, session_archive, profile_archive]
    assert all(_has_file(store, f) for f in archives)
    db_session.expire_all()
    row = db_session.get(SandboxSessionCleanup, chat_id)
    assert row is not None
    assert row.resolve_after > datetime.datetime.now(datetime.timezone.utc)
    assert db_session.get(SandboxPurgeRequest, sandbox_id) is not None

    _make_due(db_session, session_ids=[chat_id], sandbox_ids=[sandbox_id])
    _run_cleanup_task()

    assert not any(_has_file(store, f) for f in archives)
    db_session.expire_all()
    assert db_session.get(SandboxSessionCleanup, chat_id) is None
    # The purge still fails, so its request stays.
    assert db_session.get(SandboxPurgeRequest, sandbox_id) is not None
