"""Permission sync attempt CRUD operations and utilities.

This module contains all CRUD operations for both DocPermissionSyncAttempt
and ExternalGroupPermissionSyncAttempt models, along with shared utilities.
"""

from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict
from sqlalchemy import ColumnElement, delete, func, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine.cursor import CursorResult
from sqlalchemy.orm import Session, joinedload

from onyx.configs.constants import DocumentSource
from onyx.db.connector_edit_requests import request_retry_delay
from onyx.db.enums import ConnectorCredentialPairStatus, PermissionSyncStatus
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    DocPermissionSyncAttempt,
    ExternalGroupPermissionSyncAttempt,
)
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop

logger = setup_logger()

# Enough consecutive failures to reach the longest retry delay.
_SYNC_BACKOFF_LOOKBACK = 8
# Consecutive FAILED sync attempts before escalating to repeated failure.
REPEATED_SYNC_FAILURE_THRESHOLD = 3

SyncHealthState = Literal["syncing", "failed_transient", "failed_repeated"]

_FAILURE_STATUSES = (PermissionSyncStatus.FAILED, PermissionSyncStatus.CANCELED)
_OPEN_STATUSES = (PermissionSyncStatus.NOT_STARTED, PermissionSyncStatus.IN_PROGRESS)
_RUNNING_STATUSES: tuple[PermissionSyncStatus, ...] = (
    PermissionSyncStatus.IN_PROGRESS,
)
# The terminal statuses the retry backoff reads; see _get_sync_retry_after.
_SYNC_OUTCOME_STATUSES = (
    PermissionSyncStatus.SUCCESS,
    PermissionSyncStatus.COMPLETED_WITH_ERRORS,
    PermissionSyncStatus.FAILED,
)

_AttemptModel = (
    type[DocPermissionSyncAttempt] | type[ExternalGroupPermissionSyncAttempt]
)


class SyncNotQueued(Enum):
    """Why a sync dispatch queued nothing."""

    ALREADY_RUNNING = "already_running"
    PAUSED = "paused"
    # The cc_pair is being deleted or pruned.
    CONNECTOR_BUSY = "connector_busy"
    DISPATCH_FAILED = "dispatch_failed"


class DocPermissionSyncProgress(BaseModel):
    """Running counts the worker updates in memory. The lease heartbeat writes
    them, so the attempt row shows progress while the sync runs."""

    model_config = ConfigDict(strict=True)

    total_docs_synced: int = 0
    docs_with_permission_errors: int = 0
    last_progress_at: datetime | None = None


class ExternalGroupSyncProgress(BaseModel):
    """Running counts the worker updates in memory. The lease heartbeat writes
    them, so the attempt row shows progress while the sync runs."""

    model_config = ConfigDict(strict=True)

    total_users_processed: int = 0
    total_groups_processed: int = 0
    total_group_memberships_synced: int = 0
    last_progress_at: datetime | None = None


class PermissionSyncAttemptLostError(RuntimeError):
    """The attempt is no longer IN_PROGRESS, e.g. the reaper failed it after its
    lease expired. The worker that ran it must stop."""


def create_doc_permission_sync_attempt(
    connector_credential_pair_id: int,
    db_session: Session,
) -> int:
    """Create a new doc permission sync attempt.

    Args:
        connector_credential_pair_id: The ID of the connector credential pair
        db_session: The database session

    Returns:
        The ID of the created attempt
    """
    attempt = DocPermissionSyncAttempt(
        connector_credential_pair_id=connector_credential_pair_id,
        status=PermissionSyncStatus.NOT_STARTED,
    )
    db_session.add(attempt)
    db_session.commit()

    return attempt.id


def _get_not_started_attempts_older_than(
    model: _AttemptModel,
    db_session: Session,
    older_than: timedelta,
) -> dict[int, str | None]:
    return dict(
        db_session.execute(
            select(model.id, model.celery_task_id)
            .where(model.status == PermissionSyncStatus.NOT_STARTED)
            .where(model.time_created < func.now() - older_than)
        )
        .tuples()
        .all()
    )


def _fail_not_started_attempts(
    model: _AttemptModel, db_session: Session, attempt_ids: list[int], reason: str
) -> list[int]:
    failed_ids = list(
        db_session.execute(
            update(model)
            .where(model.id.in_(attempt_ids))
            # A task that started meanwhile keeps its attempt
            .where(model.status == PermissionSyncStatus.NOT_STARTED)
            .values(
                status=PermissionSyncStatus.FAILED,
                time_started=func.now(),
                time_finished=func.now(),
                error_message=reason,
            )
            .returning(model.id)
        ).scalars()
    )
    db_session.commit()
    return failed_ids


def get_not_started_doc_permission_sync_attempts_older_than(
    db_session: Session, older_than: timedelta
) -> dict[int, str | None]:
    """celery_task_id by attempt ID, for NOT_STARTED attempts older than this."""
    return _get_not_started_attempts_older_than(
        DocPermissionSyncAttempt, db_session, older_than
    )


def fail_not_started_doc_permission_sync_attempts(
    db_session: Session, attempt_ids: list[int], reason: str
) -> list[int]:
    """Fails those of these attempts that are still NOT_STARTED. Returns their IDs."""
    return _fail_not_started_attempts(
        DocPermissionSyncAttempt, db_session, attempt_ids, reason
    )


def _try_create_attempt(
    model: _AttemptModel,
    connector_credential_pair_id: int,
    celery_task_id: str,
    db_session: Session,
) -> int | None:
    attempt_id = db_session.execute(
        pg_insert(model)
        .values(
            connector_credential_pair_id=connector_credential_pair_id,
            status=PermissionSyncStatus.NOT_STARTED,
            celery_task_id=celery_task_id,
        )
        # The only other unique constraint is the primary key
        .on_conflict_do_nothing()
        .returning(model.id)
    ).scalar_one_or_none()
    db_session.commit()
    return attempt_id


def _cc_pair_ids_with_attempt_in(
    model: _AttemptModel,
    db_session: Session,
    statuses: tuple[PermissionSyncStatus, ...],
) -> set[int]:
    return {
        cc_pair_id
        for cc_pair_id in db_session.scalars(
            select(model.connector_credential_pair_id).where(model.status.in_(statuses))
        )
        if cc_pair_id is not None
    }


def _cancel_open_attempt_where__no_commit(
    model: _AttemptModel,
    connector_credential_pair_id: int,
    db_session: Session,
    condition: ColumnElement[bool],
    reason: str,
) -> int | None:
    return db_session.execute(
        update(model)
        .where(model.connector_credential_pair_id == connector_credential_pair_id)
        .where(model.status.in_(_OPEN_STATUSES))
        .where(condition)
        .values(
            status=PermissionSyncStatus.CANCELED,
            time_finished=func.now(),
            error_message=reason,
        )
        .returning(model.id)
    ).scalar_one_or_none()


def _cancel_open_attempt(
    model: _AttemptModel,
    connector_credential_pair_id: int,
    db_session: Session,
    reason: str,
) -> int | None:
    attempt_id = _cancel_open_attempt_where__no_commit(
        model, connector_credential_pair_id, db_session, true(), reason
    )
    db_session.commit()
    return attempt_id


def try_create_doc_permission_sync_attempt(
    connector_credential_pair_id: int,
    celery_task_id: str,
    db_session: Session,
) -> int | None:
    """Creates a NOT_STARTED attempt for a doc permission sync about to be
    dispatched. Returns None when the cc_pair already has an open attempt (the
    partial unique index on open attempts is the per-cc_pair sync lock) or is
    paused. The status read waits for a pause that holds the pair's row lock,
    so a pause either cancels this attempt or is seen here."""
    status = db_session.scalar(
        select(ConnectorCredentialPair.status)
        .where(ConnectorCredentialPair.id == connector_credential_pair_id)
        .with_for_update(read=True, key_share=True)
    )
    if status == ConnectorCredentialPairStatus.PAUSED:
        db_session.commit()
        return None
    return _try_create_attempt(
        DocPermissionSyncAttempt,
        connector_credential_pair_id,
        celery_task_id,
        db_session,
    )


def get_open_doc_permission_sync_attempt(
    connector_credential_pair_id: int,
    db_session: Session,
) -> DocPermissionSyncAttempt | None:
    """The NOT_STARTED or IN_PROGRESS attempt of a cc_pair, if any."""
    return db_session.scalars(
        select(DocPermissionSyncAttempt)
        .where(
            DocPermissionSyncAttempt.connector_credential_pair_id
            == connector_credential_pair_id
        )
        .where(DocPermissionSyncAttempt.status.in_(_OPEN_STATUSES))
    ).one_or_none()


def get_cc_pair_ids_with_open_doc_permission_sync_attempt(
    db_session: Session,
) -> set[int]:
    return _cc_pair_ids_with_attempt_in(
        DocPermissionSyncAttempt, db_session, _OPEN_STATUSES
    )


def cancel_open_doc_permission_sync_attempt(
    connector_credential_pair_id: int,
    db_session: Session,
    reason: str,
) -> int | None:
    """Marks the open attempt of a cc_pair CANCELED, so another job can proceed.
    A worker still running it loses its lease and stops. Returns its ID."""
    return _cancel_open_attempt(
        DocPermissionSyncAttempt, connector_credential_pair_id, db_session, reason
    )


def lock_open_doc_permission_sync_attempt__no_commit(
    connector_credential_pair_id: int,
    db_session: Session,
) -> int | None:
    """Row-locks the cc_pair's open attempt, if any, until the caller commits,
    and returns its ID. Waits for the sync's writes in flight, which hold a
    share lock on it. The row stays unchanged, so a dispatch that meets it
    still sees an open attempt and creates none, without waiting."""
    return db_session.execute(
        select(DocPermissionSyncAttempt.id)
        .where(
            DocPermissionSyncAttempt.connector_credential_pair_id
            == connector_credential_pair_id
        )
        .where(DocPermissionSyncAttempt.status.in_(_OPEN_STATUSES))
        .with_for_update(key_share=True)
    ).scalar_one_or_none()


def cancel_locked_or_queued_doc_permission_sync_attempt__no_commit(
    connector_credential_pair_id: int,
    locked_attempt_id: int | None,
    db_session: Session,
    reason: str,
) -> int | None:
    """Marks CANCELED the attempt the caller locked with
    lock_open_doc_permission_sync_attempt__no_commit, or the cc_pair's queued
    attempt. A running attempt the caller did not lock is left alone, so this
    never waits on a sync's writes. Until the caller commits the row stays
    locked, so a worker that writes a failure waits and then keeps the cancel.
    Returns its ID."""
    target = DocPermissionSyncAttempt.status == PermissionSyncStatus.NOT_STARTED
    if locked_attempt_id is not None:
        target = or_(target, DocPermissionSyncAttempt.id == locked_attempt_id)
    return _cancel_open_attempt_where__no_commit(
        DocPermissionSyncAttempt,
        connector_credential_pair_id,
        db_session,
        target,
        reason,
    )


def get_doc_permission_sync_attempt(
    db_session: Session,
    attempt_id: int,
    eager_load_connector: bool = False,
) -> DocPermissionSyncAttempt | None:
    """Get a doc permission sync attempt by ID.

    Args:
        db_session: The database session
        attempt_id: The ID of the attempt
        eager_load_connector: If True, eagerly loads the connector and cc_pair relationships

    Returns:
        The attempt if found, None otherwise
    """
    stmt = select(DocPermissionSyncAttempt).where(
        DocPermissionSyncAttempt.id == attempt_id
    )

    if eager_load_connector:
        stmt = stmt.options(
            joinedload(DocPermissionSyncAttempt.connector_credential_pair).joinedload(
                ConnectorCredentialPair.connector
            )
        )

    return db_session.scalars(stmt).first()


def get_latest_doc_permission_sync_attempt_for_cc_pair(
    db_session: Session,
    connector_credential_pair_id: int,
) -> DocPermissionSyncAttempt | None:
    """Get the latest doc permission sync attempt for a connector credential pair."""
    return db_session.execute(
        select(DocPermissionSyncAttempt)
        .where(
            DocPermissionSyncAttempt.connector_credential_pair_id
            == connector_credential_pair_id
        )
        .order_by(DocPermissionSyncAttempt.time_created.desc())
        .limit(1)
    ).scalar_one_or_none()


def mark_doc_permission_sync_attempt_in_progress(
    attempt_id: int,
    db_session: Session,
) -> DocPermissionSyncAttempt:
    """Mark a doc permission sync attempt as IN_PROGRESS.
    Locks the row during update."""
    try:
        attempt = db_session.execute(
            select(DocPermissionSyncAttempt)
            .where(DocPermissionSyncAttempt.id == attempt_id)
            .with_for_update()
        ).scalar_one()

        if attempt.status != PermissionSyncStatus.NOT_STARTED:
            raise RuntimeError(
                f"Doc permission sync attempt with ID '{attempt_id}' is not in NOT_STARTED status. "
                f"Current status is '{attempt.status}'."
            )

        attempt.status = PermissionSyncStatus.IN_PROGRESS
        attempt.time_started = func.now()
        attempt.heartbeat_at = func.now()
        db_session.commit()
        return attempt
    except Exception:
        db_session.rollback()
        logger.exception("mark_doc_permission_sync_attempt_in_progress exceptioned.")
        raise


def mark_doc_permission_sync_attempt_failed(
    attempt_id: int,
    db_session: Session,
    error_message: str,
    full_exception_trace: str | None = None,
    total_docs_synced: int = 0,
    docs_with_permission_errors: int = 0,
) -> None:
    """Mark a doc permission sync attempt as failed.

    ``full_exception_trace`` is optional so call sites that fail with a
    synthesized error message (e.g. fence missing, payload invalid) and
    have no live exception in scope can omit it. When the failure
    originates from an ``except`` block, callers should pass
    ``traceback.format_exc()`` so the full stack is persisted alongside
    the short ``error_message``.

    A sync that fails partway through keeps the work it already committed, so
    callers pass the counts they reached. These assign rather than accumulate:
    a failure raised after ``complete_doc_permission_sync_attempt`` has already
    committed would otherwise count the same documents twice.
    """
    try:
        attempt = db_session.execute(
            select(DocPermissionSyncAttempt)
            .where(DocPermissionSyncAttempt.id == attempt_id)
            .with_for_update()
        ).scalar_one()

        if attempt.status in _FAILURE_STATUSES:
            # The reaper or a cancel already closed it; keep that reason.
            db_session.commit()
            return

        if not attempt.time_started:
            attempt.time_started = func.now()
        attempt.status = PermissionSyncStatus.FAILED
        attempt.time_finished = func.now()
        attempt.error_message = error_message
        attempt.full_exception_trace = full_exception_trace
        attempt.total_docs_synced = total_docs_synced
        attempt.docs_with_permission_errors = docs_with_permission_errors
        db_session.commit()
    except Exception:
        db_session.rollback()
        raise


def complete_doc_permission_sync_attempt(
    db_session: Session,
    attempt_id: int,
    total_docs_synced: int,
    docs_with_permission_errors: int,
) -> DocPermissionSyncAttempt:
    """Complete a doc permission sync attempt by updating progress and setting final status.

    This combines the progress update and final status marking into a single operation.
    If there were permission errors, the attempt is marked as COMPLETED_WITH_ERRORS,
    otherwise it's marked as SUCCESS.

    Args:
        db_session: The database session
        attempt_id: The ID of the attempt
        total_docs_synced: Total number of documents synced
        docs_with_permission_errors: Number of documents that had permission errors

    Returns:
        The completed attempt
    """
    try:
        attempt = db_session.execute(
            select(DocPermissionSyncAttempt)
            .where(DocPermissionSyncAttempt.id == attempt_id)
            .with_for_update()
        ).scalar_one()

        if attempt.status != PermissionSyncStatus.IN_PROGRESS:
            raise PermissionSyncAttemptLostError(
                f"Doc permission sync attempt {attempt_id} is {attempt.status}, not IN_PROGRESS"
            )

        attempt.total_docs_synced = total_docs_synced
        attempt.docs_with_permission_errors = docs_with_permission_errors

        if docs_with_permission_errors > 0:
            attempt.status = PermissionSyncStatus.COMPLETED_WITH_ERRORS
        else:
            attempt.status = PermissionSyncStatus.SUCCESS

        attempt.time_finished = func.now()
        db_session.commit()
        return attempt
    except Exception:
        db_session.rollback()
        logger.exception("complete_doc_permission_sync_attempt exceptioned.")
        raise


def is_doc_permission_sync_attempt_resumable(
    db_session: Session,
    cc_pair_id: int,
    attempt_id: int,
    current_attempt_id: int,
) -> bool:
    """Whether the checkpoint a stopped attempt left may continue: the attempt
    failed or was canceled (both stop mid-crawl), it started after any
    requested full refresh (perm_sync_pending_since), and only failed or
    canceled attempts came after it. An attempt that dies before its first
    save leaves the older checkpoint resumable."""
    holder = db_session.execute(
        select(DocPermissionSyncAttempt)
        .join(
            ConnectorCredentialPair,
            ConnectorCredentialPair.id
            == DocPermissionSyncAttempt.connector_credential_pair_id,
        )
        .where(
            DocPermissionSyncAttempt.id == attempt_id,
            DocPermissionSyncAttempt.connector_credential_pair_id == cc_pair_id,
            DocPermissionSyncAttempt.status.in_(_FAILURE_STATUSES),
            or_(
                ConnectorCredentialPair.perm_sync_pending_since.is_(None),
                DocPermissionSyncAttempt.time_created
                >= ConnectorCredentialPair.perm_sync_pending_since,
            ),
        )
    ).scalar_one_or_none()
    if holder is None:
        return False

    later_non_failure = db_session.execute(
        select(DocPermissionSyncAttempt.id)
        .where(
            DocPermissionSyncAttempt.connector_credential_pair_id == cc_pair_id,
            DocPermissionSyncAttempt.id != current_attempt_id,
            DocPermissionSyncAttempt.time_created > holder.time_created,
            DocPermissionSyncAttempt.status.not_in(_FAILURE_STATUSES),
        )
        .limit(1)
    ).scalar_one_or_none()
    return later_non_failure is None


def create_external_group_sync_attempt(
    connector_credential_pair_id: int | None,
    db_session: Session,
) -> int:
    """Create a new external group sync attempt.

    Args:
        connector_credential_pair_id: The ID of the connector credential pair, or None for global syncs
        db_session: The database session

    Returns:
        The ID of the created attempt
    """
    attempt = ExternalGroupPermissionSyncAttempt(
        connector_credential_pair_id=connector_credential_pair_id,
        status=PermissionSyncStatus.NOT_STARTED,
    )
    db_session.add(attempt)
    db_session.commit()

    return attempt.id


def get_not_started_external_group_sync_attempts_older_than(
    db_session: Session, older_than: timedelta
) -> dict[int, str | None]:
    """celery_task_id by attempt ID, for NOT_STARTED attempts older than this."""
    return _get_not_started_attempts_older_than(
        ExternalGroupPermissionSyncAttempt, db_session, older_than
    )


def fail_not_started_external_group_sync_attempts(
    db_session: Session, attempt_ids: list[int], reason: str
) -> list[int]:
    """Fails those of these attempts that are still NOT_STARTED. Returns their IDs."""
    return _fail_not_started_attempts(
        ExternalGroupPermissionSyncAttempt, db_session, attempt_ids, reason
    )


def try_create_external_group_sync_attempt(
    connector_credential_pair_id: int,
    celery_task_id: str,
    db_session: Session,
) -> int | None:
    """Creates a NOT_STARTED attempt for a group sync about to be dispatched.
    Returns None when the cc_pair already has an open attempt: the partial
    unique index on open attempts is the per-cc_pair sync lock."""
    return _try_create_attempt(
        ExternalGroupPermissionSyncAttempt,
        connector_credential_pair_id,
        celery_task_id,
        db_session,
    )


def get_open_external_group_sync_attempt(
    connector_credential_pair_id: int,
    db_session: Session,
) -> ExternalGroupPermissionSyncAttempt | None:
    """The NOT_STARTED or IN_PROGRESS attempt of a cc_pair, if any."""
    return db_session.scalars(
        select(ExternalGroupPermissionSyncAttempt)
        .where(
            ExternalGroupPermissionSyncAttempt.connector_credential_pair_id
            == connector_credential_pair_id
        )
        .where(ExternalGroupPermissionSyncAttempt.status.in_(_OPEN_STATUSES))
    ).one_or_none()


def get_cc_pair_ids_with_open_external_group_sync_attempt(
    db_session: Session,
) -> set[int]:
    return _cc_pair_ids_with_attempt_in(
        ExternalGroupPermissionSyncAttempt, db_session, _OPEN_STATUSES
    )


def cancel_open_external_group_sync_attempt(
    connector_credential_pair_id: int,
    db_session: Session,
    reason: str,
) -> int | None:
    """Marks the open attempt of a cc_pair CANCELED, so another job can proceed.
    A worker still running it loses its lease and stops. Returns its ID."""
    return _cancel_open_attempt(
        ExternalGroupPermissionSyncAttempt,
        connector_credential_pair_id,
        db_session,
        reason,
    )


def cancel_queued_external_group_sync_attempt__no_commit(
    connector_credential_pair_id: int,
    db_session: Session,
    reason: str,
) -> int | None:
    """Marks the cc_pair's NOT_STARTED attempt CANCELED, so its task skips it,
    and leaves a running one alone. The caller commits. Returns its ID."""
    return _cancel_open_attempt_where__no_commit(
        ExternalGroupPermissionSyncAttempt,
        connector_credential_pair_id,
        db_session,
        ExternalGroupPermissionSyncAttempt.status == PermissionSyncStatus.NOT_STARTED,
        reason,
    )


def get_external_group_sync_attempt(
    db_session: Session,
    attempt_id: int,
    eager_load_connector: bool = False,
) -> ExternalGroupPermissionSyncAttempt | None:
    """Get an external group sync attempt by ID.

    Args:
        db_session: The database session
        attempt_id: The ID of the attempt
        eager_load_connector: If True, eagerly loads the connector and cc_pair relationships

    Returns:
        The attempt if found, None otherwise
    """
    stmt = select(ExternalGroupPermissionSyncAttempt).where(
        ExternalGroupPermissionSyncAttempt.id == attempt_id
    )

    if eager_load_connector:
        stmt = stmt.options(
            joinedload(
                ExternalGroupPermissionSyncAttempt.connector_credential_pair
            ).joinedload(ConnectorCredentialPair.connector)
        )

    return db_session.scalars(stmt).first()


def source_group_sync_is_cc_pair_agnostic(source: DocumentSource) -> bool:
    """Whether the source's group sync covers all its pairs in one run."""
    is_agnostic: bool = fetch_ee_implementation_or_noop(
        "onyx.external_permissions.sync_params",
        "source_group_sync_is_cc_pair_agnostic",
        noop_return_value=False,
    )(source)
    return is_agnostic


def relevant_external_group_sync_attempts_filter(
    cc_pair_id: int, source: DocumentSource
) -> ColumnElement[bool]:
    """A pair's group sync attempts. A source whose group sync covers all its pairs
    logs each run against one pair, so this widens to every pair of that source.
    Two sites of one source therefore share one history."""
    if not source_group_sync_is_cc_pair_agnostic(source):
        return (
            ExternalGroupPermissionSyncAttempt.connector_credential_pair_id
            == cc_pair_id
        )
    sibling_cc_pair_ids_stmt = (
        select(ConnectorCredentialPair.id)
        .join(ConnectorCredentialPair.connector)
        .where(Connector.source == source)
    )
    return ExternalGroupPermissionSyncAttempt.connector_credential_pair_id.in_(
        sibling_cc_pair_ids_stmt
    )


def mark_external_group_sync_attempt_in_progress(
    attempt_id: int,
    db_session: Session,
) -> ExternalGroupPermissionSyncAttempt:
    """Mark an external group sync attempt as IN_PROGRESS.
    Locks the row during update."""
    try:
        attempt = db_session.execute(
            select(ExternalGroupPermissionSyncAttempt)
            .where(ExternalGroupPermissionSyncAttempt.id == attempt_id)
            .with_for_update()
        ).scalar_one()

        if attempt.status != PermissionSyncStatus.NOT_STARTED:
            raise RuntimeError(
                f"External group sync attempt with ID '{attempt_id}' is not in NOT_STARTED status. "
                f"Current status is '{attempt.status}'."
            )

        attempt.status = PermissionSyncStatus.IN_PROGRESS
        attempt.time_started = func.now()
        attempt.heartbeat_at = func.now()
        db_session.commit()
        return attempt
    except Exception:
        db_session.rollback()
        logger.exception("mark_external_group_sync_attempt_in_progress exceptioned.")
        raise


def mark_external_group_sync_attempt_failed(
    attempt_id: int,
    db_session: Session,
    error_message: str,
    full_exception_trace: str | None = None,
) -> None:
    """Mark an external group sync attempt as failed.

    ``full_exception_trace`` is optional so call sites that fail with a
    synthesized error message (e.g. missing sync config) and have no
    live exception in scope can omit it. When the failure originates
    from an ``except`` block, callers should pass
    ``traceback.format_exc()`` so the full stack is persisted alongside
    the short ``error_message``.
    """
    try:
        attempt = db_session.execute(
            select(ExternalGroupPermissionSyncAttempt)
            .where(ExternalGroupPermissionSyncAttempt.id == attempt_id)
            .with_for_update()
        ).scalar_one()

        if attempt.status in _FAILURE_STATUSES:
            # The reaper or a cancel already closed it; keep that reason.
            db_session.commit()
            return

        if not attempt.time_started:
            attempt.time_started = func.now()
        attempt.status = PermissionSyncStatus.FAILED
        attempt.time_finished = func.now()
        attempt.error_message = error_message
        attempt.full_exception_trace = full_exception_trace
        db_session.commit()
    except Exception:
        db_session.rollback()
        raise


def complete_external_group_sync_attempt(
    db_session: Session,
    attempt_id: int,
    total_users_processed: int,
    total_groups_processed: int,
    total_group_memberships_synced: int,
    errors_encountered: int = 0,
) -> ExternalGroupPermissionSyncAttempt:
    """Complete an external group sync attempt by updating progress and setting final status.

    This combines the progress update and final status marking into a single operation.
    If there were errors, the attempt is marked as COMPLETED_WITH_ERRORS,
    otherwise it's marked as SUCCESS.

    Args:
        db_session: The database session
        attempt_id: The ID of the attempt
        total_users_processed: Total users processed
        total_groups_processed: Total groups processed
        total_group_memberships_synced: Total group memberships synced
        errors_encountered: Number of errors encountered (determines if COMPLETED_WITH_ERRORS)

    Returns:
        The completed attempt
    """
    try:
        attempt = db_session.execute(
            select(ExternalGroupPermissionSyncAttempt)
            .where(ExternalGroupPermissionSyncAttempt.id == attempt_id)
            .with_for_update()
        ).scalar_one()

        if attempt.status != PermissionSyncStatus.IN_PROGRESS:
            raise PermissionSyncAttemptLostError(
                f"External group sync attempt {attempt_id} is {attempt.status}, not IN_PROGRESS"
            )

        attempt.total_users_processed = total_users_processed
        attempt.total_groups_processed = total_groups_processed
        attempt.total_group_memberships_synced = total_group_memberships_synced

        if errors_encountered > 0:
            attempt.status = PermissionSyncStatus.COMPLETED_WITH_ERRORS
        else:
            attempt.status = PermissionSyncStatus.SUCCESS

        attempt.time_finished = func.now()
        db_session.commit()
        return attempt
    except Exception:
        db_session.rollback()
        logger.exception("complete_external_group_sync_attempt exceptioned.")
        raise


# =============================================================================
# RETRY BACKOFF
# =============================================================================


def _get_sync_retry_after(
    model: _AttemptModel, cc_pair_id: int, db_session: Session
) -> datetime | None:
    """The time before which the beat must not start the pair's sync again:
    request_retry_delay(N) after the last of its N consecutive FAILED
    attempts. None when the newest attempt that counts did not fail. A manual
    sync ignores this, and its success clears it.

    A CANCELED attempt neither adds a failure nor ends a run of them: a
    cancel comes from outside the sync, so it says nothing about the source.
    A FAILED attempt counts whatever ended it, including a lost task, an
    expired lease, or the stop signal. Attempts created before the pair began
    to wait for its first permission sync (perm_sync_pending_since) are
    ignored, so failures from before the access change do not delay that
    sync."""
    outcomes = (
        db_session.execute(
            select(model.status, model.time_finished, model.time_created)
            .join(
                ConnectorCredentialPair,
                ConnectorCredentialPair.id == model.connector_credential_pair_id,
            )
            .where(
                model.connector_credential_pair_id == cc_pair_id,
                model.status.in_(_SYNC_OUTCOME_STATUSES),
                or_(
                    ConnectorCredentialPair.perm_sync_pending_since.is_(None),
                    model.time_created
                    >= ConnectorCredentialPair.perm_sync_pending_since,
                ),
            )
            .order_by(model.time_created.desc(), model.id.desc())
            .limit(_SYNC_BACKOFF_LOOKBACK)
        )
        .tuples()
        .all()
    )

    failure_count = 0
    last_failed_at: datetime | None = None
    for status, time_finished, time_created in outcomes:
        if status != PermissionSyncStatus.FAILED:
            break
        failure_count += 1
        if last_failed_at is None:
            last_failed_at = time_finished or time_created

    if last_failed_at is None:
        return None
    return last_failed_at + request_retry_delay(failure_count)


def get_doc_permission_sync_retry_after(
    cc_pair_id: int,
    db_session: Session,
) -> datetime | None:
    """The time before which the beat must not start the pair's doc
    permission sync again. See _get_sync_retry_after."""
    return _get_sync_retry_after(DocPermissionSyncAttempt, cc_pair_id, db_session)


def get_external_group_sync_retry_after(
    cc_pair_id: int,
    db_session: Session,
) -> datetime | None:
    """The time before which the beat must not start the pair's group sync
    again. See _get_sync_retry_after."""
    return _get_sync_retry_after(
        ExternalGroupPermissionSyncAttempt, cc_pair_id, db_session
    )


def _consecutive_failure_counts_by_pair(
    model: _AttemptModel,
    cc_pair_ids: list[int],
    db_session: Session,
) -> dict[int, int]:
    """Per pair id, how many consecutive FAILED terminal attempts sit at the head
    of its outcome history (ignoring CANCELED and attempts predating perm_sync_pending_since)."""
    if not cc_pair_ids:
        return {}
    ranked = (
        select(
            model.connector_credential_pair_id.label("cc_pair_id"),
            model.status.label("status"),
            func.row_number()
            .over(
                partition_by=model.connector_credential_pair_id,
                order_by=(model.time_created.desc(), model.id.desc()),
            )
            .label("rn"),
        )
        .join(
            ConnectorCredentialPair,
            ConnectorCredentialPair.id == model.connector_credential_pair_id,
        )
        .where(
            model.connector_credential_pair_id.in_(cc_pair_ids),
            model.status.in_(_SYNC_OUTCOME_STATUSES),
            or_(
                ConnectorCredentialPair.perm_sync_pending_since.is_(None),
                model.time_created >= ConnectorCredentialPair.perm_sync_pending_since,
            ),
        )
        .subquery()
    )
    rows = db_session.execute(
        select(ranked.c.cc_pair_id, ranked.c.status)
        .where(ranked.c.rn <= REPEATED_SYNC_FAILURE_THRESHOLD)
        .order_by(ranked.c.cc_pair_id, ranked.c.rn)
    ).all()

    streaks: dict[int, int] = {}
    stopped: set[int] = set()
    for pair_id, status in rows:
        if pair_id is None or pair_id in stopped:
            continue
        if status == PermissionSyncStatus.FAILED:
            streaks[pair_id] = streaks.get(pair_id, 0) + 1
        else:
            stopped.add(pair_id)
    return streaks


def _classify_sync_failure(
    streak: int, last_synced_at: datetime | None
) -> SyncHealthState | None:
    if streak <= 0:
        return None
    if last_synced_at is None or streak >= REPEATED_SYNC_FAILURE_THRESHOLD:
        return "failed_repeated"
    return "failed_transient"


def _consecutive_group_failure_counts_by_source(
    sources: set[DocumentSource],
    db_session: Session,
) -> dict[DocumentSource, int]:
    """Per shared group-sync source, how many consecutive FAILED terminal
    attempts sit at the head of the source's combined attempt history across all
    its pairs, so a newer SUCCESS on any sibling clears an older recorder's
    failure streak."""
    if not sources:
        return {}
    ranked = (
        select(
            Connector.source.label("source"),
            ExternalGroupPermissionSyncAttempt.status.label("status"),
            func.row_number()
            .over(
                partition_by=Connector.source,
                order_by=(
                    ExternalGroupPermissionSyncAttempt.time_created.desc(),
                    ExternalGroupPermissionSyncAttempt.id.desc(),
                ),
            )
            .label("rn"),
        )
        .join(
            ConnectorCredentialPair,
            ConnectorCredentialPair.id
            == ExternalGroupPermissionSyncAttempt.connector_credential_pair_id,
        )
        .join(ConnectorCredentialPair.connector)
        .where(
            Connector.source.in_(sources),
            ExternalGroupPermissionSyncAttempt.status.in_(_SYNC_OUTCOME_STATUSES),
            or_(
                ConnectorCredentialPair.perm_sync_pending_since.is_(None),
                ExternalGroupPermissionSyncAttempt.time_created
                >= ConnectorCredentialPair.perm_sync_pending_since,
            ),
        )
        .subquery()
    )
    rows = db_session.execute(
        select(ranked.c.source, ranked.c.status)
        .where(ranked.c.rn <= REPEATED_SYNC_FAILURE_THRESHOLD)
        .order_by(ranked.c.source, ranked.c.rn)
    ).all()

    streaks: dict[DocumentSource, int] = {}
    stopped: set[DocumentSource] = set()
    for source, status in rows:
        if source is None or source in stopped:
            continue
        if status == PermissionSyncStatus.FAILED:
            streaks[source] = streaks.get(source, 0) + 1
        else:
            stopped.add(source)
    return streaks


def get_sync_health_by_pair(
    db_session: Session,
    cc_pairs: list[ConnectorCredentialPair],
    shared_group_sync_sources: set[DocumentSource],
) -> tuple[dict[int, SyncHealthState], dict[int, SyncHealthState]]:
    """Per perm-synced pair, its current doc permission sync state and external
    group sync state (`syncing`, `failed_transient`, or `failed_repeated`).
    Shared group-sync sources (Confluence, Jira) evaluate running and consecutive
    failure state across the source's combined history so recovery on a new
    recorder clears stale failures on previous recorders."""
    perm_pairs = [p for p in cc_pairs if p.access_type.is_perm_synced()]
    if not perm_pairs:
        return {}, {}

    perm_pair_ids = [p.id for p in perm_pairs]
    doc_running = _cc_pair_ids_with_attempt_in(
        DocPermissionSyncAttempt, db_session, _RUNNING_STATUSES
    )
    group_running = _cc_pair_ids_with_attempt_in(
        ExternalGroupPermissionSyncAttempt, db_session, _RUNNING_STATUSES
    )

    shared_sources_present = {
        p.connector.source
        for p in perm_pairs
        if p.connector.source in shared_group_sync_sources
    }
    shared_sources_running: set[DocumentSource] = set()
    if shared_sources_present and group_running:
        shared_sources_running = set(
            db_session.scalars(
                select(Connector.source)
                .join(ConnectorCredentialPair.connector)
                .where(
                    ConnectorCredentialPair.id.in_(group_running),
                    Connector.source.in_(shared_sources_present),
                )
            )
        )

    doc_streaks = _consecutive_failure_counts_by_pair(
        DocPermissionSyncAttempt, perm_pair_ids, db_session
    )
    per_pair_group_ids = [
        p.id for p in perm_pairs if p.connector.source not in shared_sources_present
    ]
    group_streaks = _consecutive_failure_counts_by_pair(
        ExternalGroupPermissionSyncAttempt, per_pair_group_ids, db_session
    )
    shared_group_streaks = _consecutive_group_failure_counts_by_source(
        shared_sources_present, db_session
    )

    doc_states: dict[int, SyncHealthState] = {}
    group_states: dict[int, SyncHealthState] = {}
    for cc_pair in perm_pairs:
        doc_state = (
            "syncing"
            if cc_pair.id in doc_running
            else _classify_sync_failure(
                doc_streaks.get(cc_pair.id, 0), cc_pair.last_time_perm_sync
            )
        )
        if doc_state is not None:
            doc_states[cc_pair.id] = doc_state

        source = cc_pair.connector.source
        if source in shared_sources_present:
            group_state: SyncHealthState | None = (
                "syncing"
                if source in shared_sources_running
                else _classify_sync_failure(
                    shared_group_streaks.get(source, 0),
                    cc_pair.last_time_external_group_sync,
                )
            )
        else:
            group_state = (
                "syncing"
                if cc_pair.id in group_running
                else _classify_sync_failure(
                    group_streaks.get(cc_pair.id, 0),
                    cc_pair.last_time_external_group_sync,
                )
            )
        if group_state is not None:
            group_states[cc_pair.id] = group_state

    return doc_states, group_states


def _renew_lease(
    model: _AttemptModel,
    attempt_id: int,
    db_session: Session,
    progress_values: dict[str, int | datetime | None],
) -> bool:
    renewed = db_session.execute(
        update(model)
        .where(model.id == attempt_id)
        .where(model.status == PermissionSyncStatus.IN_PROGRESS)
        .values(heartbeat_at=func.now(), **progress_values)
        .returning(model.id)
    ).first()
    db_session.commit()
    return renewed is not None


def _lock_if_owned(model: _AttemptModel, attempt_id: int, db_session: Session) -> None:
    owned = db_session.execute(
        select(model.id)
        .where(model.id == attempt_id)
        .where(model.status == PermissionSyncStatus.IN_PROGRESS)
        .with_for_update(read=True)
    ).first()
    if owned is None:
        raise PermissionSyncAttemptLostError(
            f"{model.__name__} {attempt_id} is no longer IN_PROGRESS"
        )


def lock_doc_permission_sync_attempt_if_owned(
    attempt_id: int, db_session: Session
) -> None:
    """Takes a share lock on a running attempt, or raises
    PermissionSyncAttemptLostError. Call it in the transaction of a sync write:
    the reaper cannot fail the attempt until that write commits, and a write
    after the reaper failed it is refused."""
    _lock_if_owned(DocPermissionSyncAttempt, attempt_id, db_session)


def lock_external_group_sync_attempt_if_owned(
    attempt_id: int, db_session: Session
) -> None:
    """Takes a share lock on a running attempt, or raises
    PermissionSyncAttemptLostError. Call it in the transaction of a sync write:
    the reaper cannot fail the attempt until that write commits, and a write
    after the reaper failed it is refused."""
    _lock_if_owned(ExternalGroupPermissionSyncAttempt, attempt_id, db_session)


def renew_doc_permission_sync_attempt_lease(
    attempt_id: int,
    db_session: Session,
    progress: DocPermissionSyncProgress | None = None,
) -> bool:
    """Renews the lease of a running attempt and writes its progress. Returns
    False when the attempt is no longer IN_PROGRESS, which means the caller has
    lost it."""
    progress_values: dict[str, int | datetime | None] = {}
    if progress is not None:
        progress_values = {
            "total_docs_synced": progress.total_docs_synced,
            "docs_with_permission_errors": progress.docs_with_permission_errors,
            "last_progress_at": progress.last_progress_at,
        }
    return _renew_lease(
        DocPermissionSyncAttempt, attempt_id, db_session, progress_values
    )


def renew_external_group_sync_attempt_lease(
    attempt_id: int,
    db_session: Session,
    progress: ExternalGroupSyncProgress | None = None,
) -> bool:
    """Renews the lease of a running attempt and writes its progress. Returns
    False when the attempt is no longer IN_PROGRESS, which means the caller has
    lost it."""
    progress_values: dict[str, int | datetime | None] = {}
    if progress is not None:
        progress_values = {
            "total_users_processed": progress.total_users_processed,
            "total_groups_processed": progress.total_groups_processed,
            "total_group_memberships_synced": progress.total_group_memberships_synced,
            "last_progress_at": progress.last_progress_at,
        }
    return _renew_lease(
        ExternalGroupPermissionSyncAttempt, attempt_id, db_session, progress_values
    )


def _fail_attempts_where(
    model: _AttemptModel,
    db_session: Session,
    condition: ColumnElement[bool],
    error_message: str,
) -> list[int]:
    now = func.now()
    return list(
        db_session.execute(
            update(model)
            .where(condition)
            .values(
                status=PermissionSyncStatus.FAILED,
                time_started=func.coalesce(model.time_started, now),
                time_finished=now,
                error_message=error_message,
            )
            .returning(model.id)
        ).scalars()
    )


def _fail_expired_attempts(
    model: _AttemptModel,
    db_session: Session,
    lease_timeout: timedelta,
    not_started_timeout: timedelta,
    stall_timeout: timedelta | None = None,
) -> list[int]:
    """``stall_timeout`` also fails a running attempt with no recorded progress
    for that long, even while its lease is still renewed."""
    now = func.now()
    last_alive = func.coalesce(model.heartbeat_at, model.time_started)
    # Lease first, so a dead worker's attempt records the lease reason
    failed_ids = _fail_attempts_where(
        model,
        db_session,
        or_(
            (model.status == PermissionSyncStatus.IN_PROGRESS)
            & (last_alive < now - lease_timeout),
            (model.status == PermissionSyncStatus.NOT_STARTED)
            & (model.time_created < now - not_started_timeout),
        ),
        "The worker running this attempt stopped renewing its lease "
        "(it crashed, restarted, or lost its task)",
    )
    if stall_timeout is not None:
        last_progress = func.coalesce(model.last_progress_at, model.time_started)
        failed_ids.extend(
            _fail_attempts_where(
                model,
                db_session,
                (model.status == PermissionSyncStatus.IN_PROGRESS)
                & (last_progress < now - stall_timeout),
                "The sync made no progress for "
                f"{int(stall_timeout.total_seconds())}s and was stopped as stalled",
            )
        )
    db_session.commit()
    return failed_ids


def fail_expired_doc_permission_sync_attempts(
    db_session: Session,
    lease_timeout: timedelta,
    not_started_timeout: timedelta,
    stall_timeout: timedelta,
) -> list[int]:
    """Fails IN_PROGRESS attempts whose lease expired or whose progress
    stalled, and NOT_STARTED attempts that never started. Returns the IDs it
    failed."""
    return _fail_expired_attempts(
        DocPermissionSyncAttempt,
        db_session,
        lease_timeout,
        not_started_timeout,
        stall_timeout,
    )


def fail_expired_external_group_sync_attempts(
    db_session: Session,
    lease_timeout: timedelta,
    not_started_timeout: timedelta,
) -> list[int]:
    """Fails IN_PROGRESS attempts whose lease expired and NOT_STARTED attempts
    that never started. Returns the IDs it failed."""
    return _fail_expired_attempts(
        ExternalGroupPermissionSyncAttempt,
        db_session,
        lease_timeout,
        not_started_timeout,
    )


def delete_doc_permission_sync_attempts__no_commit(
    db_session: Session,
    cc_pair_id: int,
) -> int:
    """Delete all doc permission sync attempts for a connector credential pair.

    This does not commit the transaction. It should be used within an existing transaction.

    Args:
        db_session: The database session
        cc_pair_id: The connector credential pair ID

    Returns:
        The number of attempts deleted
    """
    stmt = delete(DocPermissionSyncAttempt).where(
        DocPermissionSyncAttempt.connector_credential_pair_id == cc_pair_id
    )
    result = cast(CursorResult[Any], db_session.execute(stmt))
    return result.rowcount or 0


def delete_external_group_permission_sync_attempts__no_commit(
    db_session: Session,
    cc_pair_id: int,
) -> int:
    """Delete all external group permission sync attempts for a connector credential pair.

    This does not commit the transaction. It should be used within an existing transaction.

    Args:
        db_session: The database session
        cc_pair_id: The connector credential pair ID

    Returns:
        The number of attempts deleted
    """
    stmt = delete(ExternalGroupPermissionSyncAttempt).where(
        ExternalGroupPermissionSyncAttempt.connector_credential_pair_id == cc_pair_id
    )
    result = cast(CursorResult[Any], db_session.execute(stmt))
    return result.rowcount or 0
