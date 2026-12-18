"""Durable deletes of session archives and sandbox purges.

Each archive delete writes a `sandbox_archive_cleanup` row first and removes
it when the delete succeeds. A save writes a row for its upload, and for the
archive that it replaces, before it commits. A user or chat delete writes
rows for the archives that the save records name, in its own transaction,
and a user delete also writes a `sandbox_purge_request` row for each of the
user's sandboxes. The cleanup task (`clean_up_sandbox_archives`) deletes
the due archives and retries the due purges, so a failed delete or a lost
background purge cannot leave a deleted user's archives behind.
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
    get_due_archive_cleanups,
    get_due_sandbox_purge_requests,
    postpone_archive_cleanup__no_commit,
    postpone_sandbox_purge_request__no_commit,
    remove_archive_cleanup__no_commit,
    schedule_archive_deletes__no_commit,
)
from onyx.file_store.file_store import PresignableFileStore, get_default_file_store
from onyx.microvm.configs import HARNESS_SANDBOX_CONFIGURED
from onyx.server.features.sandbox.firecracker.harness_state import (
    SAVED_SESSIONS_PREFIX,
    SESSION_INSTANCES_PREFIX,
    get_ids,
    get_session_save,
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


def schedule_saved_archive_deletes__no_commit(
    db_session: Session, cache: CacheBackend, session_ids: list[UUID]
) -> None:
    """For a delete of these sessions: the archives that their save records
    name are deleted even if the purge after the commit is lost. A cache
    that does not answer must not block the delete: the purge after the
    commit still runs."""
    file_ids = []
    try:
        for session_id in session_ids:
            save = get_session_save(cache, session_id)
            if save is not None and save.file_id is not None:
                file_ids.append(save.file_id)
    except Exception:
        logger.exception("sandbox_archive_cleanup_read_saves_failed")
        return
    schedule_archive_deletes__no_commit(db_session, file_ids, _now())


def request_sandbox_purges__no_commit(
    db_session: Session, sandbox_ids: list[UUID]
) -> None:
    """For a delete of the sandboxes' rows: the cleanup task retries their
    purge until it succeeds, and deletes the archives that their save
    records name now, the browser profile included."""
    if not HARNESS_SANDBOX_CONFIGURED or not sandbox_ids:
        return
    cache = get_cache_backend(tenant_id=get_current_tenant_id())
    session_ids: set[UUID] = set()
    try:
        for sandbox_id in sandbox_ids:
            instances = SessionInstanceTable.model_validate_json(
                cache.get(SESSION_INSTANCES_PREFIX + str(sandbox_id)) or b"{}"
            )
            session_ids |= {
                UUID(s)
                for s in [
                    *get_ids(cache, SAVED_SESSIONS_PREFIX, sandbox_id),
                    *instances.sessions,
                ]
            }
            session_ids.add(sandbox_id)
    except Exception:
        # The purge requests below still retry the purge, which deletes
        # the archives.
        logger.exception("sandbox_archive_cleanup_read_sessions_failed")
    else:
        schedule_saved_archive_deletes__no_commit(
            db_session, cache, sorted(session_ids)
        )
    add_sandbox_purge_requests__no_commit(
        db_session,
        sandbox_ids,
        _now() + datetime.timedelta(seconds=_PURGE_RETRY_DELAY_SECONDS),
    )


def _delete_stored_archive(file_id: str) -> None:
    store = get_default_file_store()
    store.delete_file(file_id, error_on_missing=False)
    # An upload that was never finalized has an object and no file record.
    if isinstance(store, PresignableFileStore):
        store.delete_presigned_upload_object(file_id)


def _postpone(file_id: str) -> None:
    with get_session_with_current_tenant() as db_session:
        postpone_archive_cleanup__no_commit(
            db_session, file_id, _now() + datetime.timedelta(seconds=_RETRY_SECONDS)
        )
        db_session.commit()


def delete_due_archives(deadline: float) -> None:
    """Delete the archives whose rows are due, until `deadline` (monotonic).
    A failed delete, and an archive that its session's save names, keep the
    row and wait `_RETRY_SECONDS`."""
    with get_session_with_current_tenant() as db_session:
        due = get_due_archive_cleanups(db_session, _now(), _DUE_BATCH_SIZE)
    cache = get_cache_backend(tenant_id=get_current_tenant_id())
    for file_id, session_id in due:
        if time.monotonic() >= deadline:
            return
        try:
            if session_id is not None:
                save = get_session_save(cache, session_id)
                if save is not None and save.file_id == file_id:
                    _postpone(file_id)
                    continue
            _delete_stored_archive(file_id)
            forget_archive(file_id)
        except Exception:
            logger.exception("sandbox_archive_cleanup_failed file=%s", file_id)
            try:
                _postpone(file_id)
            except Exception:
                logger.exception("sandbox_archive_postpone_failed file=%s", file_id)


def purge_requested_sandboxes(deadline: float) -> None:
    """Retry the due sandbox purges, until `deadline` (monotonic). A purge
    that succeeds removes its request; one that fails waits _RETRY_SECONDS,
    so it does not take the time of the others and the archive deletes."""
    from onyx.server.features.sandbox.firecracker.purge import (
        purge_harness_sandboxes,
    )

    with get_session_with_current_tenant() as db_session:
        due = get_due_sandbox_purge_requests(db_session, _now())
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
        purge_harness_sandboxes([sandbox_id])
