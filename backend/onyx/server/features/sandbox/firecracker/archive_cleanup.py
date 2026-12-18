"""Durable deletes of session archives and sandbox purges.

Each archive delete writes a `sandbox_archive_cleanup` row first and removes
it when the delete succeeds. A save writes a row for its upload, and for the
archive that it replaces, before it commits. A chat delete writes a
`sandbox_session_cleanup` row for each chat, and a user delete writes a
`sandbox_purge_request` row for each of the user's sandboxes, in the delete
transaction and without the cache. The cleanup task
(`clean_up_sandbox_archives`) marks these sessions purged, reads the save
records of these sessions and sandboxes from the cache, writes archive rows
for them, deletes the due archives and retries the due purges, so a failed
delete, a lost background purge or a cache outage cannot leave a deleted
user's archives behind.

The task acts on a session's rows only while it holds the session's save
lock, and a save publishes only while it still holds that lock and the save
record is still the one it read. Before the task removes the row of an
archive that the save record names, it changes the record's fence. So no
save can upload or publish an archive after the task has decided about its
row, even a save that stalled after its lock check.
"""

import datetime
import time
from collections.abc import Callable
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.sandbox import (
    add_sandbox_purge_requests__no_commit,
    add_session_cleanups__no_commit,
    get_due_archive_cleanups,
    get_due_sandbox_purge_requests,
    get_due_session_cleanups,
    postpone_archive_cleanup__no_commit,
    postpone_sandbox_purge_request__no_commit,
    postpone_session_cleanup__no_commit,
    remove_archive_cleanup__no_commit,
    remove_session_cleanup__no_commit,
    schedule_archive_deletes__no_commit,
)
from onyx.file_store.file_store import PresignableFileStore, get_default_file_store
from onyx.microvm.configs import HARNESS_SANDBOX_CONFIGURED
from onyx.server.features.sandbox.firecracker.harness_state import (
    SAVED_SESSIONS_PREFIX,
    SESSION_INSTANCES_PREFIX,
    fence_session_save,
    get_ids,
    get_session_save,
    mark_purged,
)
from onyx.server.features.sandbox.firecracker.models import SessionInstanceTable
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

_DUE_BATCH_SIZE = 1000
# A row that the task cannot finish waits this long, so rows that keep
# failing do not fill every batch.
_RETRY_SECONDS = 60 * 60
# The purge after the user delete's commit runs first; the task retries it
# only when it did not succeed by then.
_PURGE_RETRY_DELAY_SECONDS = 15 * 60


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def schedule_archive_deletes(
    file_ids: list[str], delay_seconds: float = 0.0, session_id: UUID | None = None
) -> None:
    with get_session_with_current_tenant() as db_session:
        schedule_archive_deletes__no_commit(
            db_session,
            file_ids,
            _now() + datetime.timedelta(seconds=delay_seconds),
            session_id,
        )
        db_session.commit()


def forget_archive(file_id: str, session_id: UUID | None = None) -> None:
    with get_session_with_current_tenant() as db_session:
        remove_archive_cleanup__no_commit(db_session, file_id, session_id)
        db_session.commit()


def delete_archive(delete: Callable[[str], None], file_id: str) -> None:
    """Record the archive for the cleanup task, then delete it with
    `delete`. A failed delete raises and keeps the row."""
    schedule_archive_deletes([file_id])
    delete(file_id)
    forget_archive(file_id)


def request_session_archive_deletes__no_commit(
    db_session: Session, session_ids: list[UUID]
) -> None:
    """For a delete of these chat sessions: the cleanup task deletes the
    archives that their save records name, even if the purge after the
    commit is lost. It reads the records after the longest save, so it also
    finds a save that commits after the delete."""
    from onyx.server.features.sandbox.firecracker.session_saves import (
        SESSION_SAVE_MAX_SECONDS,
    )

    if not HARNESS_SANDBOX_CONFIGURED or not session_ids:
        return
    add_session_cleanups__no_commit(
        db_session,
        session_ids,
        _now() + datetime.timedelta(seconds=SESSION_SAVE_MAX_SECONDS),
    )


def request_sandbox_purges__no_commit(
    db_session: Session, sandbox_ids: list[UUID]
) -> None:
    """For a delete of the sandboxes' rows: the cleanup task deletes the
    archives that their save records name and retries their purge until it
    succeeds."""
    if not HARNESS_SANDBOX_CONFIGURED or not sandbox_ids:
        return
    add_sandbox_purge_requests__no_commit(
        db_session,
        sandbox_ids,
        _now() + datetime.timedelta(seconds=_PURGE_RETRY_DELAY_SECONDS),
    )


def _schedule_saved_archive_deletes(
    cache: CacheBackend, session_ids: list[UUID]
) -> None:
    file_ids = []
    for session_id in session_ids:
        save = get_session_save(cache, session_id)
        if save is not None and save.file_id is not None:
            file_ids.append(save.file_id)
    schedule_archive_deletes(file_ids)


def _schedule_sandbox_archive_deletes(cache: CacheBackend, sandbox_id: UUID) -> None:
    """The archives of every saved or running session of the sandbox, the
    browser profile included, so they go even while the purge fails."""
    instances = SessionInstanceTable.model_validate_json(
        cache.get(SESSION_INSTANCES_PREFIX + str(sandbox_id)) or b"{}"
    )
    session_ids = {
        UUID(s)
        for s in [
            *get_ids(cache, SAVED_SESSIONS_PREFIX, sandbox_id),
            *instances.sessions,
        ]
    }
    session_ids.add(sandbox_id)
    _schedule_saved_archive_deletes(cache, sorted(session_ids))


def resolve_session_cleanups(deadline: float) -> None:
    """Mark each due deleted chat session purged, then write an archive row
    for its save, until `deadline` (monotonic). A cache that fails keeps the
    row, which waits `_RETRY_SECONDS`. A session whose save runs stays due
    for the next run: that save can still publish."""
    from onyx.server.features.sandbox.firecracker.session_saves import (
        session_save_lock,
    )

    with get_session_with_current_tenant() as db_session:
        due = get_due_session_cleanups(db_session, _now(), _DUE_BATCH_SIZE)
    cache = get_cache_backend(tenant_id=get_current_tenant_id())
    for session_id in due:
        if time.monotonic() >= deadline:
            return
        try:
            with session_save_lock(cache, session_id) as no_save_runs:
                if not no_save_runs:
                    continue
                # A later save finds the mark when it starts.
                mark_purged(cache, session_id=session_id)
                _schedule_saved_archive_deletes(cache, [session_id])
                with get_session_with_current_tenant() as db_session:
                    remove_session_cleanup__no_commit(db_session, session_id)
                    db_session.commit()
        except Exception:
            logger.exception("sandbox_session_cleanup_failed session=%s", session_id)
            try:
                with get_session_with_current_tenant() as db_session:
                    postpone_session_cleanup__no_commit(
                        db_session,
                        session_id,
                        _now() + datetime.timedelta(seconds=_RETRY_SECONDS),
                    )
                    db_session.commit()
            except Exception:
                logger.exception(
                    "sandbox_session_postpone_failed session=%s", session_id
                )


def _delete_stored_archive(file_id: str) -> None:
    store = get_default_file_store()
    store.delete_file(file_id, error_on_missing=False, strict=True)
    # An upload that was never finalized has an object and no file record.
    if isinstance(store, PresignableFileStore):
        store.delete_unrecorded_object(file_id)


def _postpone(
    file_id: str, session_id: UUID | None, delete_after: datetime.datetime
) -> None:
    with get_session_with_current_tenant() as db_session:
        postpone_archive_cleanup__no_commit(
            db_session,
            file_id,
            session_id,
            delete_after,
            _now() + datetime.timedelta(seconds=_RETRY_SECONDS),
        )
        db_session.commit()


def _delete_due_archive(
    cache: CacheBackend,
    file_id: str,
    session_id: UUID | None,
    delete_after: datetime.datetime,
) -> None:
    from onyx.server.features.sandbox.firecracker.session_saves import (
        session_save_lock,
    )

    if session_id is None:
        _delete_stored_archive(file_id)
        forget_archive(file_id)
        return
    with session_save_lock(cache, session_id) as no_save_runs:
        if not no_save_runs:
            # The save can still upload or publish this archive. The row
            # stays due for the next run.
            return
        save = get_session_save(cache, session_id)
        if save is not None and save.file_id == file_id:
            # The archive is in use. A save that stalled past its lock could
            # still publish a replacement and stop before it deletes this
            # archive; after the fence, that save cannot publish.
            if not fence_session_save(cache, session_id, save):
                _postpone(file_id, session_id, delete_after)
                return
            with get_session_with_current_tenant() as db_session:
                remove_archive_cleanup__no_commit(
                    db_session, file_id, session_id, delete_after
                )
                db_session.commit()
            return
        _delete_stored_archive(file_id)
        forget_archive(file_id)


def delete_due_archives(deadline: float) -> None:
    """Delete the archives whose rows are due, until `deadline` (monotonic).
    A failed delete keeps the row, which waits `_RETRY_SECONDS`. A session's
    row is due after its save has ended, so when the session's save record
    names the archive, the archive is in use: the task changes the record's
    fence, so no save that read the record earlier can publish, and then
    removes the row. The archive stays. A later save or a delete of the
    session writes a new row."""
    with get_session_with_current_tenant() as db_session:
        due = get_due_archive_cleanups(db_session, _now(), _DUE_BATCH_SIZE)
    cache = get_cache_backend(tenant_id=get_current_tenant_id())
    for file_id, session_id, delete_after in due:
        if time.monotonic() >= deadline:
            return
        try:
            _delete_due_archive(cache, file_id, session_id, delete_after)
        except Exception:
            logger.exception("sandbox_archive_cleanup_failed file=%s", file_id)
            try:
                _postpone(file_id, session_id, delete_after)
            except Exception:
                logger.exception("sandbox_archive_postpone_failed file=%s", file_id)


def purge_requested_sandboxes(deadline: float) -> None:
    """Retry the due sandbox purges, until `deadline` (monotonic). Each try
    first writes archive rows for the sandbox's save records. A purge that
    succeeds removes its request; one that fails waits _RETRY_SECONDS, so it
    does not take the time of the others and the archive deletes."""
    from onyx.server.features.sandbox.firecracker.purge import (
        purge_harness_sandboxes,
    )

    with get_session_with_current_tenant() as db_session:
        due = get_due_sandbox_purge_requests(db_session, _now())
    cache = get_cache_backend(tenant_id=get_current_tenant_id())
    for sandbox_id in due:
        if time.monotonic() >= deadline:
            return
        with get_session_with_current_tenant() as db_session:
            postpone_sandbox_purge_request__no_commit(
                db_session,
                sandbox_id,
                _now() + datetime.timedelta(seconds=_RETRY_SECONDS),
            )
            db_session.commit()
        try:
            _schedule_sandbox_archive_deletes(cache, sandbox_id)
        except Exception:
            logger.exception("sandbox_archive_resolve_failed sandbox=%s", sandbox_id)
        purge_harness_sandboxes([sandbox_id])
