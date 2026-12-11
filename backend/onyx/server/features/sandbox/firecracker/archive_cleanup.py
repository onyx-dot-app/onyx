"""Durable deletes of session archives (table `sandbox_archive_cleanup`).

An archive gets a cleanup row before an upload makes it and before each
delete of it. The row goes when its save commits or the delete succeeds, so
`delete_due_archives` later deletes what a failed delete, a lost purge or a
failed save left. An upload's row names its session: while that session's
save names the archive, the task keeps the archive and checks the row again
later. The save and the task lock the row before they act on it, so the task
cannot delete an archive while a save makes its session name it. A purge
marks the session or sandbox, then turns the rows of its sessions into
delete requests: that waits for a save that publishes, and a save that
locks the row later finds the mark and does not publish.
"""

import datetime
import time
from collections.abc import Callable
from uuid import UUID, uuid4

from sqlalchemy import event
from sqlalchemy.orm import Session, SessionTransaction

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.sandbox import (
    get_due_archive_cleanups,
    lock_archive_cleanup__no_commit,
    postpone_archive_cleanup__no_commit,
    remove_archive_cleanup__no_commit,
    schedule_archive_deletes__no_commit,
    schedule_session_archive_deletes__no_commit,
)
from onyx.file_store.file_store import PresignableFileStore, get_default_file_store
from onyx.server.features.sandbox.firecracker.harness_state import (
    SAVED_SESSIONS_PREFIX,
    SESSION_INSTANCES_PREFIX,
    clear_sandbox_purge_mark,
    get_ids,
    get_session_save,
    mark_purged,
)
from onyx.server.features.sandbox.firecracker.models import SessionInstanceTable
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

_DUE_BATCH_SIZE = 1000
# A failed delete waits this long, so rows that keep failing do not fill
# every batch and block the rows behind them.
_FAILED_DELETE_RETRY_SECONDS = 60 * 60


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def schedule_archive_deletes(
    file_ids: list[str],
    delay_seconds: float = 0.0,
    session_id: UUID | None = None,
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


def schedule_session_deletes(session_id: UUID) -> None:
    """After the purge mark of the session: its uploads and superseded
    archives become delete requests."""
    with get_session_with_current_tenant() as db_session:
        schedule_session_archive_deletes__no_commit(db_session, [session_id])
        db_session.commit()


def publish_upload(file_id: str, session_id: UUID, publish: Callable[[], None]) -> bool:
    """Run `publish`, which makes the session's save name the uploaded
    archive, then drop the upload's row, under a lock on that row. False,
    and `publish` does not run, when the cleanup task or a purge took the
    row. When `publish` raises, the row stays."""
    with get_session_with_current_tenant() as db_session:
        if not lock_archive_cleanup__no_commit(db_session, file_id, session_id):
            return False
        publish()
        try:
            remove_archive_cleanup__no_commit(db_session, file_id, session_id)
            db_session.commit()
        except Exception:
            # The task keeps an archive that the save names.
            logger.warning("sandbox_fc_upload_row_kept file=%s", file_id, exc_info=True)
    return True


def delete_archive(delete: Callable[[str], None], file_id: str) -> None:
    """Record the archive for the cleanup task, then delete it with
    `delete`. A failed delete raises and keeps the row."""
    schedule_archive_deletes([file_id])
    try:
        delete(file_id)
    except Exception:
        logger.warning("sandbox_archive_delete_failed file=%s", file_id, exc_info=True)
        raise
    forget_archive(file_id)


def _clear_purge_marks_on_rollback(
    db_session: Session, cache: CacheBackend, sandbox_ids: list[UUID], owner: str
) -> None:
    ended = committed = False

    def on_commit(_session: Session) -> None:
        nonlocal committed
        committed = True

    def on_end(_session: Session, transaction: SessionTransaction) -> None:
        nonlocal ended
        if ended or transaction.parent is not None:
            return
        ended = True
        if not committed:
            for sandbox_id in sandbox_ids:
                clear_sandbox_purge_mark(cache, sandbox_id, owner)

    event.listen(db_session, "after_commit", on_commit)
    event.listen(db_session, "after_transaction_end", on_end)


def schedule_sandbox_archive_deletes__no_commit(
    db_session: Session, cache: CacheBackend, sandbox_ids: list[UUID]
) -> None:
    """Before a delete of the sandboxes' rows: the archive of each save that
    their records name, the browser profile included, is deleted even when
    the purge that follows fails. Marks each sandbox purged before it takes
    the rows of its sessions and reads the records, as a purge does, so a
    save either publishes before the read or does not publish. A rollback
    of `db_session` clears only these marks."""
    owner = str(uuid4())
    _clear_purge_marks_on_rollback(db_session, cache, sandbox_ids, owner)
    file_ids: list[str] = []
    for sandbox_id in sandbox_ids:
        mark_purged(cache, sandbox_id=sandbox_id, owner=owner)
        instances = SessionInstanceTable.model_validate_json(
            cache.get(SESSION_INSTANCES_PREFIX + str(sandbox_id)) or b"{}"
        )
        session_ids = [
            UUID(s)
            for s in {
                *get_ids(cache, SAVED_SESSIONS_PREFIX, sandbox_id),
                *instances.sessions,
                str(sandbox_id),
            }
        ]
        schedule_session_archive_deletes__no_commit(db_session, session_ids)
        for session_id in session_ids:
            save = get_session_save(cache, session_id)
            if save is not None and save.file_id is not None:
                file_ids.append(save.file_id)
    schedule_archive_deletes__no_commit(db_session, file_ids, _now())


def _delete_stored_archive(file_id: str) -> None:
    store = get_default_file_store()
    store.delete_file(file_id, error_on_missing=False)
    # An upload that was never finalized has an object and no record.
    if isinstance(store, PresignableFileStore):
        store.delete_presigned_upload_object(file_id)


def _retry_time() -> datetime.datetime:
    return _now() + datetime.timedelta(seconds=_FAILED_DELETE_RETRY_SECONDS)


def _postpone(file_id: str) -> None:
    try:
        with get_session_with_current_tenant() as db_session:
            postpone_archive_cleanup__no_commit(db_session, file_id, _retry_time())
            db_session.commit()
    except Exception:
        logger.exception("sandbox_archive_cleanup_postpone_failed file=%s", file_id)


def delete_due_archives(deadline: float) -> None:
    """Delete the archives whose cleanup rows are due, until `deadline`
    (monotonic). A failed delete, and an archive that its session's save
    names, keep the row and try again after `_FAILED_DELETE_RETRY_SECONDS`."""
    with get_session_with_current_tenant() as db_session:
        due = get_due_archive_cleanups(db_session, _now(), _DUE_BATCH_SIZE)
    cache = get_cache_backend(tenant_id=get_current_tenant_id())
    for file_id, session_id in due:
        if time.monotonic() >= deadline:
            return
        try:
            with get_session_with_current_tenant() as db_session:
                # A locked row belongs to a save that publishes it now. A row
                # that another run postponed since the read is not due.
                if not lock_archive_cleanup__no_commit(
                    db_session, file_id, session_id, skip_locked=True, due_at=_now()
                ):
                    continue
                if session_id is not None:
                    save = get_session_save(cache, session_id)
                    if save is not None and save.file_id == file_id:
                        # A superseded archive's row is due before its save
                        # names the replacement, so the row waits.
                        postpone_archive_cleanup__no_commit(
                            db_session, file_id, _retry_time(), session_id
                        )
                        db_session.commit()
                        continue
                _delete_stored_archive(file_id)
                remove_archive_cleanup__no_commit(db_session, file_id)
                db_session.commit()
        except Exception:
            logger.exception("sandbox_archive_cleanup_failed file=%s", file_id)
            _postpone(file_id)
