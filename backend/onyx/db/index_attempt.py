import hashlib
import struct
from collections.abc import Collection, Sequence
from datetime import datetime, timedelta, timezone
from typing import NamedTuple, TypeVarTuple

from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    case,
    delete,
    desc,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.orm import Session, aliased, joinedload

from onyx.connectors.config_hash import compute_connector_config_hash
from onyx.connectors.models import ConnectorFailure
from onyx.db.backfill_models import BackfillSpec
from onyx.db.cc_pair_run_resolution import (
    index_attempt_error_closure,
    index_attempt_error_is_open,
    run_is_resolved,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    CCPairRunKind,
    ConnectorCredentialPairStatus,
    IndexAttemptErrorOrder,
    IndexAttemptErrorResolvedReason,
    IndexingMode,
    IndexingStatus,
    IndexModelStatus,
)
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Document,
    IndexAttempt,
    IndexAttemptError,
    SearchSettings,
)
from onyx.redis.redis_docprocessing import RedisDocprocessing
from onyx.server.documents.models import ConnectorCredentialPairIdentifier
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# Bounds stored failure text; a raw upstream error body can run to megabytes.
MAX_INDEX_ATTEMPT_ERROR_MESSAGE_CHARS = 10_000

# After this many runs in a row that did not finish, a lost worker fails the run.
_MAX_UNFINISHED_RUNS_IN_A_ROW = 3

_DOCUMENT_ERROR_LOCK_NAMESPACE = "index_attempt_error"


def get_last_attempt_for_cc_pair(
    cc_pair_id: int,
    search_settings_id: int,
    db_session: Session,
    ignore_targeted_reindex: bool = True,
) -> IndexAttempt | None:
    query = db_session.query(IndexAttempt).filter(
        IndexAttempt.connector_credential_pair_id == cc_pair_id,
        IndexAttempt.search_settings_id == search_settings_id,
    )
    if ignore_targeted_reindex:
        query = query.filter(IndexAttempt.targeted_reindex_job_id.is_(None))
    query = query.filter(IndexAttempt.is_backfill.is_(False))
    return query.order_by(IndexAttempt.time_created.desc()).first()


def get_recent_completed_attempts_for_cc_pair(
    cc_pair_id: int,
    search_settings_id: int,
    limit: int,
    db_session: Session,
    ignore_targeted_reindex: bool = True,
) -> list[IndexAttempt]:
    """Most recent to least recent. Backfills are left out: their window and
    checkpoint never carry over to or from a normal attempt.

    Attempts that ended before docfetching set their window (e.g. cancelled by
    a pause right after being scheduled) are left out too. They have no window,
    checkpoint or batches, so a resuming attempt must look past them."""
    query = db_session.query(IndexAttempt).filter(
        IndexAttempt.connector_credential_pair_id == cc_pair_id,
        IndexAttempt.search_settings_id == search_settings_id,
        IndexAttempt.status.notin_(
            [IndexingStatus.NOT_STARTED, IndexingStatus.IN_PROGRESS]
        ),
        IndexAttempt.is_backfill.is_(False),
        IndexAttempt.poll_range_end.is_not(None),
    )
    if ignore_targeted_reindex:
        query = query.filter(IndexAttempt.targeted_reindex_job_id.is_(None))
    return query.order_by(IndexAttempt.time_created.desc()).limit(limit).all()


def get_recent_attempts_for_cc_pair(
    cc_pair_id: int,
    search_settings_id: int,
    limit: int,
    db_session: Session,
    ignore_targeted_reindex: bool = True,
    ignore_backfill: bool = True,
) -> list[IndexAttempt]:
    """Most recent to least recent."""
    query = db_session.query(IndexAttempt).filter(
        IndexAttempt.connector_credential_pair_id == cc_pair_id,
        IndexAttempt.search_settings_id == search_settings_id,
    )
    if ignore_targeted_reindex:
        query = query.filter(IndexAttempt.targeted_reindex_job_id.is_(None))
    if ignore_backfill:
        query = query.filter(IndexAttempt.is_backfill.is_(False))
    return query.order_by(IndexAttempt.time_created.desc()).limit(limit).all()


def get_index_attempt(
    db_session: Session,
    index_attempt_id: int,
    eager_load_cc_pair: bool = False,
    eager_load_search_settings: bool = False,
) -> IndexAttempt | None:
    stmt = select(IndexAttempt).where(IndexAttempt.id == index_attempt_id)
    if eager_load_cc_pair:
        stmt = stmt.options(
            joinedload(IndexAttempt.connector_credential_pair).joinedload(
                ConnectorCredentialPair.connector
            )
        )
        stmt = stmt.options(
            joinedload(IndexAttempt.connector_credential_pair).joinedload(
                ConnectorCredentialPair.credential
            )
        )
    if eager_load_search_settings:
        stmt = stmt.options(joinedload(IndexAttempt.search_settings))
    return db_session.scalars(stmt).first()


def get_stale_not_started_index_attempts(
    db_session: Session,
    cutoff: datetime,
) -> list[IndexAttempt]:
    """Returns NOT_STARTED attempts with a task ID that were created before cutoff."""
    return list(
        db_session.execute(
            select(IndexAttempt).where(
                IndexAttempt.status == IndexingStatus.NOT_STARTED,
                IndexAttempt.celery_task_id.isnot(None),
                IndexAttempt.time_created < cutoff,
            )
        )
        .scalars()
        .all()
    )


def count_error_rows_for_index_attempt(
    index_attempt_id: int,
    db_session: Session,
) -> int:
    return (
        db_session.query(IndexAttemptError)
        .filter(IndexAttemptError.index_attempt_id == index_attempt_id)
        .count()
    )


def index_attempt_has_errors_without_document(
    index_attempt_id: int, db_session: Session
) -> bool:
    """Whether the attempt recorded a failure that names no document: a
    listing, a partition or a batch that failed as a whole."""
    return (
        db_session.query(
            db_session.query(IndexAttemptError)
            .filter(
                IndexAttemptError.index_attempt_id == index_attempt_id,
                IndexAttemptError.document_id.is_(None),
            )
            .exists()
        ).scalar()
        is True
    )


def get_connector_config_hash_for_cc_pair(
    db_session: Session, cc_pair_id: int
) -> str | None:
    """Returns the hash of the current config of the cc_pair's connector."""
    connector_specific_config = db_session.execute(
        select(Connector.connector_specific_config)
        .join(
            ConnectorCredentialPair,
            ConnectorCredentialPair.connector_id == Connector.id,
        )
        .where(ConnectorCredentialPair.id == cc_pair_id)
    ).scalar_one()
    return compute_connector_config_hash(connector_specific_config)


def _get_served_reindex_requests(
    db_session: Session, cc_pair_id: int, search_settings_id: int
) -> tuple[datetime | None, datetime | None]:
    """The pair's pending prune-after-reindex and full re-index requests,
    which a full re-index serves when the search settings are current. A
    re-index of another index serves neither."""
    row = db_session.execute(
        select(
            ConnectorCredentialPair.prune_after_reindex_requested_at,
            ConnectorCredentialPair.full_reindex_requested_at,
        ).where(
            ConnectorCredentialPair.id == cc_pair_id,
            exists().where(
                SearchSettings.id == search_settings_id,
                SearchSettings.status == IndexModelStatus.PRESENT,
            ),
        )
    ).one_or_none()
    if row is None:
        return None, None
    return row.prune_after_reindex_requested_at, row.full_reindex_requested_at


def create_index_attempt__no_commit(
    connector_credential_pair_id: int,
    search_settings_id: int,
    db_session: Session,
    from_beginning: bool = False,
    celery_task_id: str | None = None,
    backfill: BackfillSpec | None = None,
) -> IndexAttempt:
    """Adds and flushes the attempt, so it has its id."""
    if backfill is not None and from_beginning:
        raise ValueError("A backfill attempt cannot run from the beginning.")
    config_override = backfill.connector_config_override if backfill else None
    served_prune_after_reindex, served_full_reindex = (
        _get_served_reindex_requests(
            db_session, connector_credential_pair_id, search_settings_id
        )
        if from_beginning
        else (None, None)
    )
    new_attempt = IndexAttempt(
        connector_credential_pair_id=connector_credential_pair_id,
        search_settings_id=search_settings_id,
        from_beginning=from_beginning,
        status=IndexingStatus.NOT_STARTED,
        celery_task_id=celery_task_id,
        connector_config_hash=(
            compute_connector_config_hash(config_override)
            if config_override is not None
            else get_connector_config_hash_for_cc_pair(
                db_session, connector_credential_pair_id
            )
        ),
        is_backfill=backfill is not None,
        connector_config_override=config_override,
        backfill_parent_raw_node_ids=(
            backfill.parent_raw_node_ids if backfill else None
        ),
        poll_range_start=backfill.window_start if backfill else None,
        poll_range_end=backfill.window_end if backfill else None,
        prune_after_reindex_requested_at=served_prune_after_reindex,
        full_reindex_requested_at=served_full_reindex,
    )
    db_session.add(new_attempt)
    db_session.flush()
    return new_attempt


def create_index_attempt(
    connector_credential_pair_id: int,
    search_settings_id: int,
    db_session: Session,
    from_beginning: bool = False,
    celery_task_id: str | None = None,
    backfill: BackfillSpec | None = None,
) -> int:
    new_attempt = create_index_attempt__no_commit(
        connector_credential_pair_id,
        search_settings_id,
        db_session,
        from_beginning=from_beginning,
        celery_task_id=celery_task_id,
        backfill=backfill,
    )
    db_session.commit()

    return new_attempt.id


def create_synthetic_seed_attempt(
    connector_credential_pair_id: int,
    search_settings_id: int,
    db_session: Session,
    poll_range_end: float,
) -> int:
    """Insert a SUCCESS IndexAttempt with no connector run (the reindex port's
    resume marker). It carries PRESENT's poll cursor so the FUTURE
    connector-incremental resumes from there. time_started == time_created (both
    func.now() in one statement) so the swap criterion's "real attempt after the
    port" comparison is well-defined for the run that later supersedes the seed.
    Excluded from the latest/count helpers via ignore_synthetic_seed. Flushes to
    populate the returned id but does not commit; the caller commits."""
    db_now = func.now()
    seed = IndexAttempt(
        connector_credential_pair_id=connector_credential_pair_id,
        search_settings_id=search_settings_id,
        from_beginning=True,
        status=IndexingStatus.SUCCESS,
        is_synthetic_seed=True,
        time_started=db_now,
        time_updated=db_now,
        poll_range_end=datetime.fromtimestamp(poll_range_end, tz=timezone.utc),
        connector_config_hash=get_connector_config_hash_for_cc_pair(
            db_session, connector_credential_pair_id
        ),
    )
    db_session.add(seed)
    db_session.flush()
    return seed.id


def delete_index_attempt(db_session: Session, index_attempt_id: int) -> None:
    index_attempt = get_index_attempt(db_session, index_attempt_id)
    if index_attempt:
        db_session.delete(index_attempt)
        db_session.commit()


def mock_successful_index_attempt(
    connector_credential_pair_id: int,
    search_settings_id: int,
    docs_indexed: int,
    db_session: Session,
) -> int:
    """Should not be used in any user triggered flows"""
    db_time = func.now()
    new_attempt = IndexAttempt(
        connector_credential_pair_id=connector_credential_pair_id,
        search_settings_id=search_settings_id,
        from_beginning=True,
        status=IndexingStatus.SUCCESS,
        total_docs_indexed=docs_indexed,
        new_docs_indexed=docs_indexed,
        # Need this to be some convincing random looking value and it can't be 0
        # or the indexing rate would calculate out to infinity
        time_started=db_time - timedelta(seconds=1.92),
        time_updated=db_time,
        connector_config_hash=get_connector_config_hash_for_cc_pair(
            db_session, connector_credential_pair_id
        ),
    )
    db_session.add(new_attempt)
    db_session.commit()

    return new_attempt.id


def any_running_index_attempt_for_cc_pairs(
    db_session: Session,
    search_settings_id: int,
    cc_pair_ids: Collection[int],
) -> bool:
    """Returns True if any cc_pair has an IN_PROGRESS index attempt on these settings.

    Queued NOT_STARTED attempts do not count. They still run after the swap against
    the same settings, and the queue rarely empties during a port-flow reindex.
    """
    if not cc_pair_ids:
        return False
    return bool(
        db_session.scalar(
            select(
                exists().where(
                    IndexAttempt.search_settings_id == search_settings_id,
                    IndexAttempt.connector_credential_pair_id.in_(cc_pair_ids),
                    IndexAttempt.status == IndexingStatus.IN_PROGRESS,
                )
            )
        )
    )


class IndexAttemptAlreadyStartedError(RuntimeError):
    """Another delivery of the attempt's docfetching task started it first."""


def transition_attempt_to_in_progress(
    index_attempt_id: int,
    db_session: Session,
) -> IndexAttempt:
    """Locks the row when we try to update"""
    try:
        attempt = db_session.execute(
            select(IndexAttempt)
            .where(IndexAttempt.id == index_attempt_id)
            .with_for_update()
        ).scalar_one()

        if attempt is None:
            raise RuntimeError(
                f"Unable to find IndexAttempt for ID '{index_attempt_id}'"
            )

        if attempt.status != IndexingStatus.NOT_STARTED:
            raise IndexAttemptAlreadyStartedError(
                f"Indexing attempt with ID '{index_attempt_id}' is not in NOT_STARTED status. "
                f"Current status is '{attempt.status}'."
            )

        attempt.status = IndexingStatus.IN_PROGRESS
        attempt.time_started = attempt.time_started or func.now()
        db_session.commit()
        return attempt
    except Exception:
        db_session.rollback()
        logger.exception("transition_attempt_to_in_progress exceptioned.")
        raise


def mark_attempt_in_progress(
    index_attempt: IndexAttempt,
    db_session: Session,
) -> None:
    try:
        attempt = db_session.execute(
            select(IndexAttempt)
            .where(IndexAttempt.id == index_attempt.id)
            .with_for_update()
        ).scalar_one()

        attempt.status = IndexingStatus.IN_PROGRESS
        attempt.time_started = index_attempt.time_started or func.now()
        db_session.commit()
    except Exception:
        db_session.rollback()
        raise


def mark_attempt_succeeded(
    index_attempt_id: int,
    db_session: Session,
) -> IndexAttempt:
    try:
        attempt = db_session.execute(
            select(IndexAttempt)
            .where(IndexAttempt.id == index_attempt_id)
            .with_for_update()
        ).scalar_one()

        attempt.status = IndexingStatus.SUCCESS
        attempt.time_finished = datetime.now(timezone.utc)
        attempt.celery_task_id = None
        # In the commit of the status, so no reader sees a successful run next
        # to the entity errors that it closed. A backfill covers only part of
        # the pair, so it closes none.
        if not attempt.is_backfill:
            resolve_index_attempt_entity_errors__no_commit(
                db_session, attempt.connector_credential_pair_id, index_attempt_id
            )
        db_session.commit()

        # Stale counter keys left by a failed cleanup() are harmless: the monitor
        # skips attempts that are already in a terminal state before reading Redis.
        try:
            RedisDocprocessing(index_attempt_id).cleanup()
        except Exception:
            logger.debug(
                "Failed to clean up docprocessing counters for attempt %s",
                index_attempt_id,
                exc_info=True,
            )
        return attempt
    except Exception:
        db_session.rollback()
        raise


def mark_attempt_partially_succeeded(
    index_attempt_id: int,
    db_session: Session,
) -> IndexAttempt:
    try:
        attempt = db_session.execute(
            select(IndexAttempt)
            .where(IndexAttempt.id == index_attempt_id)
            .with_for_update()
        ).scalar_one()

        attempt.status = IndexingStatus.COMPLETED_WITH_ERRORS
        attempt.time_finished = datetime.now(timezone.utc)
        attempt.celery_task_id = None
        db_session.commit()

        # Stale counter keys left by a failed cleanup() are harmless: the monitor
        # skips attempts that are already in a terminal state before reading Redis.
        try:
            RedisDocprocessing(index_attempt_id).cleanup()
        except Exception:
            logger.debug(
                "Failed to clean up docprocessing counters for attempt %s",
                index_attempt_id,
                exc_info=True,
            )
        return attempt
    except Exception:
        db_session.rollback()
        raise


def mark_attempt_canceled(
    index_attempt_id: int,
    db_session: Session,
    reason: str = "Unknown",
    unless_terminal: bool = False,
) -> None:
    """``unless_terminal`` keeps a status another writer set first, checked under the lock."""
    try:
        attempt = db_session.execute(
            select(IndexAttempt)
            .where(IndexAttempt.id == index_attempt_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()

        if unless_terminal and attempt.status.is_terminal():
            db_session.rollback()
            return

        if not attempt.time_started:
            attempt.time_started = datetime.now(timezone.utc)
        attempt.status = IndexingStatus.CANCELED
        attempt.time_finished = datetime.now(timezone.utc)
        attempt.error_msg = reason
        db_session.commit()

        # Stale counter keys left by a failed cleanup() are harmless: the monitor
        # skips attempts that are already in a terminal state before reading Redis.
        try:
            RedisDocprocessing(index_attempt_id).cleanup()
        except Exception:
            logger.debug(
                "Failed to clean up docprocessing counters for attempt %s",
                index_attempt_id,
                exc_info=True,
            )
    except Exception:
        db_session.rollback()
        raise


def mark_attempt_failed(
    index_attempt_id: int,
    db_session: Session,
    failure_reason: str = "Unknown",
    full_exception_trace: str | None = None,
    unless_terminal: bool = False,
) -> None:
    """``unless_terminal`` keeps a status another writer set first, checked under the lock."""
    try:
        attempt = db_session.execute(
            select(IndexAttempt)
            .where(IndexAttempt.id == index_attempt_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()

        if unless_terminal and attempt.status.is_terminal():
            db_session.rollback()
            return

        if not attempt.time_started:
            attempt.time_started = datetime.now(timezone.utc)
        attempt.status = IndexingStatus.FAILED
        attempt.time_finished = datetime.now(timezone.utc)
        attempt.error_msg = failure_reason
        attempt.full_exception_trace = full_exception_trace
        attempt.celery_task_id = None
        db_session.commit()

        # Stale counter keys left by a failed cleanup() are harmless: the monitor
        # skips attempts that are already in a terminal state before reading Redis.
        try:
            RedisDocprocessing(index_attempt_id).cleanup()
        except Exception:
            logger.debug(
                "Failed to clean up docprocessing counters for attempt %s",
                index_attempt_id,
                exc_info=True,
            )
    except Exception:
        db_session.rollback()
        raise


def mark_attempt_interrupted(
    index_attempt_id: int,
    db_session: Session,
    reason: str = "Unknown",
    *,
    resumable: bool = True,
    worker_lost: bool = False,
) -> None:
    """Terminal-but-resumable: worker stopped mid-run by infrastructure, not by an
    error. The indexing check starts the next run at once. Distinct from FAILED (so
    it doesn't trip the repeated-error auto-pause) and from CANCELED (so the UI
    doesn't imply a user did it). With ``resumable=False`` it is FAILED instead. A run
    that a person had asked to cancel becomes CANCELED in both cases.

    An interrupted run from the beginning gives the pair its spent REINDEX trigger
    back. The full run is then still owed after an index swap, and a run of the
    changes only cannot take its place.

    ``worker_lost`` keeps the id of the task that never reported back. A run that a
    clean stop ended has no task id, so mark_attempt_worker_lost can tell them apart."""
    try:
        # The pair's row first, as an edit locks them.
        full_run_pair = db_session.execute(
            select(ConnectorCredentialPair)
            .join(
                IndexAttempt,
                IndexAttempt.connector_credential_pair_id == ConnectorCredentialPair.id,
            )
            .join(SearchSettings, SearchSettings.id == IndexAttempt.search_settings_id)
            .where(
                IndexAttempt.id == index_attempt_id,
                IndexAttempt.from_beginning.is_(True),
                IndexAttempt.targeted_reindex_job_id.is_(None),
                # The trigger is for the current index.
                SearchSettings.status == IndexModelStatus.PRESENT,
            )
            .with_for_update(of=ConnectorCredentialPair)
            # A stale REINDEX in the session would hide the change below.
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        attempt = db_session.execute(
            select(IndexAttempt)
            .where(IndexAttempt.id == index_attempt_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()

        # Re-check under the lock: another writer (e.g. the subprocess finishing
        # SUCCESS) may have set a terminal status between the caller's pre-check
        # and this lock. Don't overwrite it.
        if attempt.status.is_terminal():
            db_session.rollback()
            return

        now = datetime.now(timezone.utc)
        if not attempt.time_started:
            attempt.time_started = now
        if attempt.cancellation_requested:
            # A run that a person cancelled must not resume.
            attempt.status = IndexingStatus.CANCELED
        else:
            attempt.status = (
                IndexingStatus.INTERRUPTED if resumable else IndexingStatus.FAILED
            )
        attempt.time_finished = now
        attempt.error_msg = reason
        if not worker_lost:
            attempt.celery_task_id = None
        if full_run_pair and attempt.status == IndexingStatus.INTERRUPTED:
            full_run_pair.indexing_trigger = IndexingMode.REINDEX
        db_session.commit()

        # Stale counter keys left by a failed cleanup() are harmless: the monitor
        # skips attempts that are already in a terminal state before reading Redis.
        try:
            RedisDocprocessing(index_attempt_id).cleanup()
        except Exception:
            logger.debug(
                "Failed to clean up docprocessing counters for attempt %s",
                index_attempt_id,
                exc_info=True,
            )
    except Exception:
        db_session.rollback()
        raise


def mark_attempt_worker_lost(
    index_attempt_id: int, db_session: Session, reason: str
) -> None:
    """End a run whose worker or task is gone. It is INTERRUPTED, so the next run
    resumes it, unless the runs just before it also lost their worker or failed. The
    run may then kill its worker each time (e.g. out of memory), so it is FAILED. A
    clean stop and a task that never started do not count."""
    attempt = get_index_attempt(db_session, index_attempt_id)
    if attempt is None:
        return
    if attempt.is_backfill or attempt.targeted_reindex_job_id is not None:
        # They have their own retries.
        resumable = False
    elif attempt.status == IndexingStatus.NOT_STARTED:
        resumable = True
    else:
        previous = db_session.scalars(
            select(IndexAttempt.status)
            .where(
                IndexAttempt.connector_credential_pair_id
                == attempt.connector_credential_pair_id,
                IndexAttempt.search_settings_id == attempt.search_settings_id,
                IndexAttempt.id != index_attempt_id,
                IndexAttempt.targeted_reindex_job_id.is_(None),
                IndexAttempt.is_backfill.is_(False),
                or_(
                    IndexAttempt.status != IndexingStatus.INTERRUPTED,
                    IndexAttempt.celery_task_id.is_not(None),
                ),
            )
            .order_by(IndexAttempt.time_created.desc())
            .limit(_MAX_UNFINISHED_RUNS_IN_A_ROW - 1)
        ).all()
        resumable = len(previous) < _MAX_UNFINISHED_RUNS_IN_A_ROW - 1 or any(
            status not in (IndexingStatus.INTERRUPTED, IndexingStatus.FAILED)
            for status in previous
        )
    if resumable:
        reason = f"{reason}. The next attempt resumes automatically."
    mark_attempt_interrupted(
        index_attempt_id,
        db_session,
        reason,
        resumable=resumable,
        worker_lost=attempt.status != IndexingStatus.NOT_STARTED,
    )


def replace_interrupted_full_run__no_commit(
    db_session: Session, cc_pair_id: int
) -> None:
    """For a new request for a full re-index, which starts from zero. The next run
    would resume an interrupted full run, so each one since the last success becomes
    CANCELED. Not only the latest: docfetching looks past a run without a window."""
    later = aliased(IndexAttempt)
    db_session.execute(
        update(IndexAttempt)
        .where(
            IndexAttempt.connector_credential_pair_id == cc_pair_id,
            IndexAttempt.from_beginning.is_(True),
            IndexAttempt.status == IndexingStatus.INTERRUPTED,
            IndexAttempt.search_settings_id.in_(
                select(SearchSettings.id).where(
                    SearchSettings.status == IndexModelStatus.PRESENT
                )
            ),
            ~exists().where(
                later.connector_credential_pair_id == cc_pair_id,
                later.search_settings_id == IndexAttempt.search_settings_id,
                later.targeted_reindex_job_id.is_(None),
                later.is_backfill.is_(False),
                later.status.in_(
                    [IndexingStatus.SUCCESS, IndexingStatus.COMPLETED_WITH_ERRORS]
                ),
                later.time_created > IndexAttempt.time_created,
            ),
        )
        .values(
            status=IndexingStatus.CANCELED,
            error_msg="A new full re-index request replaced this interrupted run.",
        )
        .execution_options(synchronize_session=False)
    )


def get_last_attempt(
    connector_id: int,
    credential_id: int,
    search_settings_id: int | None,
    db_session: Session,
    ignore_targeted_reindex: bool = True,
) -> IndexAttempt | None:
    stmt = (
        select(IndexAttempt)
        .join(ConnectorCredentialPair)
        .where(
            ConnectorCredentialPair.connector_id == connector_id,
            ConnectorCredentialPair.credential_id == credential_id,
            IndexAttempt.search_settings_id == search_settings_id,
        )
    )
    if ignore_targeted_reindex:
        stmt = stmt.where(IndexAttempt.targeted_reindex_job_id.is_(None))

    # Note, the below is using time_created instead of time_updated
    stmt = stmt.order_by(desc(IndexAttempt.time_created))

    return db_session.execute(stmt).scalars().first()


def get_latest_index_attempts_by_status(
    secondary_index: bool,
    db_session: Session,
    status: IndexingStatus,
    ignore_targeted_reindex: bool = True,
) -> Sequence[IndexAttempt]:
    """
    Retrieves the most recent index attempt with the specified status for each connector_credential_pair.
    Filters attempts based on the secondary_index flag to get either future or present index attempts.
    Returns a sequence of IndexAttempt objects, one for each unique connector_credential_pair.
    """
    latest_filter_stmt = (
        select(
            IndexAttempt.connector_credential_pair_id,
            func.max(IndexAttempt.id).label("max_failed_id"),
        )
        .join(SearchSettings, IndexAttempt.search_settings_id == SearchSettings.id)
        .where(
            SearchSettings.status
            == (
                IndexModelStatus.FUTURE if secondary_index else IndexModelStatus.PRESENT
            ),
            IndexAttempt.status == status,
        )
    )
    if ignore_targeted_reindex:
        latest_filter_stmt = latest_filter_stmt.where(
            IndexAttempt.targeted_reindex_job_id.is_(None)
        )
    latest_filter_stmt = latest_filter_stmt.where(IndexAttempt.is_backfill.is_(False))
    latest_failed_attempts = latest_filter_stmt.group_by(
        IndexAttempt.connector_credential_pair_id
    ).subquery()

    stmt = select(IndexAttempt).join(
        latest_failed_attempts,
        (
            IndexAttempt.connector_credential_pair_id
            == latest_failed_attempts.c.connector_credential_pair_id
        )
        & (IndexAttempt.id == latest_failed_attempts.c.max_failed_id),
    )

    return db_session.execute(stmt).scalars().all()


T = TypeVarTuple("T")


def _add_only_finished_clause(stmt: Select[tuple[*T]]) -> Select[tuple[*T]]:
    return stmt.where(
        IndexAttempt.status.not_in(
            [IndexingStatus.NOT_STARTED, IndexingStatus.IN_PROGRESS]
        ),
    )


def get_latest_index_attempts(
    secondary_index: bool,
    db_session: Session,
    eager_load_cc_pair: bool = False,
    only_finished: bool = False,
    ignore_targeted_reindex: bool = True,
    ignore_backfill: bool = True,
) -> Sequence[IndexAttempt]:
    ids_stmt = select(
        IndexAttempt.connector_credential_pair_id,
        func.max(IndexAttempt.id).label("max_id"),
    ).join(SearchSettings, IndexAttempt.search_settings_id == SearchSettings.id)

    status = IndexModelStatus.FUTURE if secondary_index else IndexModelStatus.PRESENT
    ids_stmt = ids_stmt.where(SearchSettings.status == status)
    if ignore_targeted_reindex:
        ids_stmt = ids_stmt.where(IndexAttempt.targeted_reindex_job_id.is_(None))
    if ignore_backfill:
        ids_stmt = ids_stmt.where(IndexAttempt.is_backfill.is_(False))

    if only_finished:
        ids_stmt = _add_only_finished_clause(ids_stmt)

    ids_stmt = ids_stmt.group_by(IndexAttempt.connector_credential_pair_id)
    ids_subquery = ids_stmt.subquery()

    stmt = (
        select(IndexAttempt)
        .join(
            ids_subquery,
            IndexAttempt.connector_credential_pair_id
            == ids_subquery.c.connector_credential_pair_id,
        )
        .where(IndexAttempt.id == ids_subquery.c.max_id)
    )

    if only_finished:
        stmt = _add_only_finished_clause(stmt)

    if eager_load_cc_pair:
        stmt = stmt.options(
            joinedload(IndexAttempt.connector_credential_pair),
            joinedload(IndexAttempt.error_rows),
        )

    return db_session.execute(stmt).scalars().unique().all()


# For use with our thread-level parallelism utils. Note that any relationships
# you wish to use MUST be eagerly loaded, as the session will not be available
# after this function to allow lazy loading.
def get_latest_index_attempts_parallel(
    secondary_index: bool,
    eager_load_cc_pair: bool = False,
    only_finished: bool = False,
    ignore_targeted_reindex: bool = True,
) -> Sequence[IndexAttempt]:
    # The session closes before returning, so only set eager_load_cc_pair=True if the
    # caller actually accesses those relationships — otherwise it loads data for nothing
    # and error_rows in particular can be very expensive on large deployments.
    with get_session_with_current_tenant() as db_session:
        return get_latest_index_attempts(
            secondary_index,
            db_session,
            eager_load_cc_pair,
            only_finished,
            ignore_targeted_reindex=ignore_targeted_reindex,
        )


def get_latest_index_attempt_for_cc_pair_id(
    db_session: Session,
    connector_credential_pair_id: int,
    secondary_index: bool,
    only_finished: bool = True,
    ignore_targeted_reindex: bool = True,
) -> IndexAttempt | None:
    stmt = select(IndexAttempt)
    stmt = stmt.where(
        IndexAttempt.connector_credential_pair_id == connector_credential_pair_id,
    )
    if ignore_targeted_reindex:
        stmt = stmt.where(IndexAttempt.targeted_reindex_job_id.is_(None))
    stmt = stmt.where(IndexAttempt.is_backfill.is_(False))
    if only_finished:
        stmt = _add_only_finished_clause(stmt)

    status = IndexModelStatus.FUTURE if secondary_index else IndexModelStatus.PRESENT
    stmt = stmt.join(SearchSettings).where(SearchSettings.status == status)
    stmt = stmt.order_by(desc(IndexAttempt.time_created))
    stmt = stmt.limit(1)
    return db_session.execute(stmt).scalar_one_or_none()


def get_latest_successful_index_attempt_for_cc_pair_id(
    db_session: Session,
    connector_credential_pair_id: int,
    secondary_index: bool = False,
    ignore_targeted_reindex: bool = True,
    ignore_synthetic_seed: bool = True,
) -> IndexAttempt | None:
    """Returns the most recent successful index attempt for the given cc pair,
    filtered to the current (or future) search settings.
    Uses MAX(id) semantics to match get_latest_index_attempts_by_status."""
    status = IndexModelStatus.FUTURE if secondary_index else IndexModelStatus.PRESENT
    stmt = select(IndexAttempt).where(
        IndexAttempt.connector_credential_pair_id == connector_credential_pair_id,
        IndexAttempt.status.in_(
            [IndexingStatus.SUCCESS, IndexingStatus.COMPLETED_WITH_ERRORS]
        ),
    )
    if ignore_targeted_reindex:
        stmt = stmt.where(IndexAttempt.targeted_reindex_job_id.is_(None))
    if ignore_synthetic_seed:
        stmt = stmt.where(IndexAttempt.is_synthetic_seed.is_(False))
    stmt = stmt.where(IndexAttempt.is_backfill.is_(False))
    stmt = (
        stmt.join(SearchSettings)
        .where(SearchSettings.status == status)
        .order_by(desc(IndexAttempt.id))
        .limit(1)
    )
    return db_session.execute(stmt).scalar_one_or_none()


def get_latest_successful_index_attempts_parallel(
    secondary_index: bool = False,
    ignore_targeted_reindex: bool = True,
    ignore_synthetic_seed: bool = True,
) -> Sequence[IndexAttempt]:
    """Batch version: returns the latest successful index attempt per cc pair.
    Covers both SUCCESS and COMPLETED_WITH_ERRORS (matching is_successful())."""
    model_status = (
        IndexModelStatus.FUTURE if secondary_index else IndexModelStatus.PRESENT
    )
    with get_session_with_current_tenant() as db_session:
        latest_ids = (
            select(
                IndexAttempt.connector_credential_pair_id,
                func.max(IndexAttempt.id).label("max_id"),
            )
            .join(SearchSettings, IndexAttempt.search_settings_id == SearchSettings.id)
            .where(
                SearchSettings.status == model_status,
                IndexAttempt.status.in_(
                    [IndexingStatus.SUCCESS, IndexingStatus.COMPLETED_WITH_ERRORS]
                ),
            )
        )
        if ignore_targeted_reindex:
            latest_ids = latest_ids.where(
                IndexAttempt.targeted_reindex_job_id.is_(None)
            )
        if ignore_synthetic_seed:
            latest_ids = latest_ids.where(IndexAttempt.is_synthetic_seed.is_(False))
        latest_ids = latest_ids.where(IndexAttempt.is_backfill.is_(False))
        latest_ids = latest_ids.group_by(
            IndexAttempt.connector_credential_pair_id
        ).subquery()

        stmt = select(IndexAttempt).join(
            latest_ids,
            (
                IndexAttempt.connector_credential_pair_id
                == latest_ids.c.connector_credential_pair_id
            )
            & (IndexAttempt.id == latest_ids.c.max_id),
        )
        return db_session.execute(stmt).scalars().all()


def count_index_attempts_for_cc_pair(
    db_session: Session,
    cc_pair_id: int,
    only_current: bool = True,
    disinclude_finished: bool = False,
    ignore_targeted_reindex: bool = True,
) -> int:
    stmt = select(IndexAttempt).where(
        IndexAttempt.connector_credential_pair_id == cc_pair_id,
    )
    if ignore_targeted_reindex:
        stmt = stmt.where(IndexAttempt.targeted_reindex_job_id.is_(None))
    if disinclude_finished:
        stmt = stmt.where(
            IndexAttempt.status.in_(
                [IndexingStatus.NOT_STARTED, IndexingStatus.IN_PROGRESS]
            )
        )
    if only_current:
        stmt = stmt.join(SearchSettings).where(
            SearchSettings.status == IndexModelStatus.PRESENT
        )
    count_stmt = stmt.with_only_columns(func.count()).order_by(None)
    total_count = db_session.execute(count_stmt).scalar_one()
    return total_count


def get_error_counts_for_index_attempts(
    db_session: Session,
    index_attempt_ids: list[int],
) -> dict[int, int]:
    """Per-attempt error-row counts via one grouped query; attempt ids with no
    errors are absent (callers treat missing as 0). Counts in SQL because
    ``error_rows`` is unbounded per attempt and must not be materialized here."""
    if not index_attempt_ids:
        return {}

    stmt = (
        select(IndexAttemptError.index_attempt_id, func.count())
        .where(IndexAttemptError.index_attempt_id.in_(index_attempt_ids))
        .group_by(IndexAttemptError.index_attempt_id)
    )
    return {attempt_id: count for attempt_id, count in db_session.execute(stmt).all()}  # noqa: C416  # unpacking types the SQLAlchemy Row


class OpenErrorCounts(NamedTuple):
    total: int = 0
    # Only these can be re-fetched by a targeted reindex.
    docs: int = 0


def get_open_error_counts_for_index_attempts(
    db_session: Session,
    index_attempt_ids: list[int],
) -> dict[int, OpenErrorCounts]:
    """Per-attempt counts of open errors. An error is open while nothing closed
    it, on an attempt no admin resolved. Attempt ids with none are absent."""
    if not index_attempt_ids:
        return {}

    stmt = (
        select(
            IndexAttemptError.index_attempt_id,
            func.count(),
            func.count().filter(IndexAttemptError.document_id.isnot(None)),
        )
        .where(
            IndexAttemptError.index_attempt_id.in_(index_attempt_ids),
            index_attempt_error_is_open(),
            ~run_is_resolved(
                CCPairRunKind.INDEXING, IndexAttemptError.index_attempt_id
            ),
        )
        .group_by(IndexAttemptError.index_attempt_id)
    )
    return {
        attempt_id: OpenErrorCounts(total=total, docs=docs)
        for attempt_id, total, docs in db_session.execute(stmt).all()
    }


def get_paginated_index_attempts_for_cc_pair_id(
    db_session: Session,
    cc_pair_id: int,
    page: int,
    page_size: int,
    only_current: bool = True,
    disinclude_finished: bool = False,
    ignore_targeted_reindex: bool = True,
) -> list[IndexAttempt]:
    stmt = select(IndexAttempt).where(
        IndexAttempt.connector_credential_pair_id == cc_pair_id,
    )
    if ignore_targeted_reindex:
        stmt = stmt.where(IndexAttempt.targeted_reindex_job_id.is_(None))
    if disinclude_finished:
        stmt = stmt.where(
            IndexAttempt.status.in_(
                [IndexingStatus.NOT_STARTED, IndexingStatus.IN_PROGRESS]
            )
        )
    if only_current:
        stmt = stmt.join(SearchSettings).where(
            SearchSettings.status == IndexModelStatus.PRESENT
        )

    stmt = stmt.order_by(IndexAttempt.time_started.desc())

    stmt = stmt.offset(page * page_size).limit(page_size)

    return list(db_session.execute(stmt).scalars().unique().all())


def get_index_attempts_for_cc_pair(
    db_session: Session,
    cc_pair_identifier: ConnectorCredentialPairIdentifier,
    only_current: bool = True,
    disinclude_finished: bool = False,
    ignore_targeted_reindex: bool = True,
) -> Sequence[IndexAttempt]:
    stmt = (
        select(IndexAttempt)
        .join(ConnectorCredentialPair)
        .where(
            and_(
                ConnectorCredentialPair.connector_id == cc_pair_identifier.connector_id,
                ConnectorCredentialPair.credential_id
                == cc_pair_identifier.credential_id,
            )
        )
    )
    if ignore_targeted_reindex:
        stmt = stmt.where(IndexAttempt.targeted_reindex_job_id.is_(None))
    if disinclude_finished:
        stmt = stmt.where(
            IndexAttempt.status.in_(
                [IndexingStatus.NOT_STARTED, IndexingStatus.IN_PROGRESS]
            )
        )
    if only_current:
        stmt = stmt.join(SearchSettings).where(
            SearchSettings.status == IndexModelStatus.PRESENT
        )

    stmt = stmt.order_by(IndexAttempt.time_created.desc())
    return db_session.execute(stmt).scalars().all()


def delete_index_attempts(
    cc_pair_id: int,
    db_session: Session,
) -> None:
    # First, delete related entries in IndexAttemptErrors
    stmt_errors = delete(IndexAttemptError).where(
        IndexAttemptError.index_attempt_id.in_(
            select(IndexAttempt.id).where(
                IndexAttempt.connector_credential_pair_id == cc_pair_id
            )
        )
    )
    db_session.execute(stmt_errors)

    stmt = delete(IndexAttempt).where(
        IndexAttempt.connector_credential_pair_id == cc_pair_id,
    )

    db_session.execute(stmt)


def expire_index_attempts(
    search_settings_id: int,
    db_session: Session,
    commit: bool = True,
) -> None:
    not_started_query = (
        update(IndexAttempt)
        .where(IndexAttempt.search_settings_id == search_settings_id)
        .where(IndexAttempt.status == IndexingStatus.NOT_STARTED)
        .values(
            status=IndexingStatus.CANCELED,
            error_msg="Canceled, likely due to model swap",
        )
    )
    db_session.execute(not_started_query)

    update_query = (
        update(IndexAttempt)
        .where(IndexAttempt.search_settings_id == search_settings_id)
        .where(IndexAttempt.status != IndexingStatus.SUCCESS)
        .values(
            status=IndexingStatus.FAILED,
            error_msg="Canceled due to embedding model swap",
        )
    )
    db_session.execute(update_query)

    if commit:
        db_session.commit()


def cancel_indexing_attempts_for_ccpair(
    cc_pair_id: int,
    db_session: Session,
    include_secondary_index: bool = False,
) -> None:
    stmt = (
        update(IndexAttempt)
        .where(IndexAttempt.connector_credential_pair_id == cc_pair_id)
        .where(IndexAttempt.status == IndexingStatus.NOT_STARTED)
        .values(
            status=IndexingStatus.CANCELED,
            error_msg="Canceled by user",
            time_started=datetime.now(timezone.utc),
        )
    )

    if not include_secondary_index:
        subquery = select(SearchSettings.id).where(
            SearchSettings.status != IndexModelStatus.FUTURE
        )
        stmt = stmt.where(IndexAttempt.search_settings_id.in_(subquery))

    db_session.execute(stmt)


def cancel_indexing_attempts_past_model(
    db_session: Session,
) -> None:
    """Stops all indexing attempts that are in progress or not started for
    any embedding model that not present/future"""

    db_session.execute(
        update(IndexAttempt)
        .where(
            IndexAttempt.status.in_(
                [IndexingStatus.IN_PROGRESS, IndexingStatus.NOT_STARTED]
            ),
            IndexAttempt.search_settings_id == SearchSettings.id,
            SearchSettings.status == IndexModelStatus.PAST,
        )
        .values(status=IndexingStatus.FAILED)
    )


def cancel_indexing_attempts_for_search_settings(
    search_settings_id: int,
    db_session: Session,
) -> None:
    """Stops all indexing attempts that are in progress or not started for
    the specified search settings."""

    db_session.execute(
        update(IndexAttempt)
        .where(
            IndexAttempt.status.in_(
                [IndexingStatus.IN_PROGRESS, IndexingStatus.NOT_STARTED]
            ),
            IndexAttempt.search_settings_id == search_settings_id,
        )
        .values(status=IndexingStatus.FAILED)
    )


def count_unique_cc_pairs_with_successful_index_attempts(
    search_settings_id: int | None,
    db_session: Session,
    ignore_targeted_reindex: bool = True,
    ignore_synthetic_seed: bool = True,
) -> int:
    """Collect all of the Index Attempts that are successful and for the specified embedding model
    Then do distinct by connector_id and credential_id which is equivalent to the cc-pair. Finally,
    do a count to get the total number of unique cc-pairs with successful attempts"""
    query = (
        db_session.query(IndexAttempt.connector_credential_pair_id)
        .join(ConnectorCredentialPair)
        .filter(
            IndexAttempt.search_settings_id == search_settings_id,
            IndexAttempt.status == IndexingStatus.SUCCESS,
        )
    )
    if ignore_targeted_reindex:
        query = query.filter(IndexAttempt.targeted_reindex_job_id.is_(None))
    if ignore_synthetic_seed:
        query = query.filter(IndexAttempt.is_synthetic_seed.is_(False))
    query = query.filter(IndexAttempt.is_backfill.is_(False))
    return query.distinct().count()


def count_unique_active_cc_pairs_with_successful_index_attempts(
    search_settings_id: int | None,
    db_session: Session,
    ignore_targeted_reindex: bool = True,
    ignore_synthetic_seed: bool = True,
) -> int:
    """Collect all of the Index Attempts that are successful and for the specified embedding model,
    but only for non-paused connector-credential pairs. Then do distinct by connector_id and credential_id
    which is equivalent to the cc-pair. Finally, do a count to get the total number of unique non-paused
    cc-pairs with successful attempts."""
    query = (
        db_session.query(IndexAttempt.connector_credential_pair_id)
        .join(ConnectorCredentialPair)
        .filter(
            IndexAttempt.search_settings_id == search_settings_id,
            IndexAttempt.status == IndexingStatus.SUCCESS,
            ConnectorCredentialPair.status != ConnectorCredentialPairStatus.PAUSED,
        )
    )
    if ignore_targeted_reindex:
        query = query.filter(IndexAttempt.targeted_reindex_job_id.is_(None))
    if ignore_synthetic_seed:
        query = query.filter(IndexAttempt.is_synthetic_seed.is_(False))
    query = query.filter(IndexAttempt.is_backfill.is_(False))
    return query.distinct().count()


def cap_failure_message(message: str) -> str:
    """Source error text is unbounded, and the rows are listed to admins."""
    if len(message) <= MAX_INDEX_ATTEMPT_ERROR_MESSAGE_CHARS:
        return message
    # Sized for the largest possible count, so the result never exceeds the cap.
    keep = MAX_INDEX_ATTEMPT_ERROR_MESSAGE_CHARS - len(
        f"... [{len(message)} chars truncated]"
    )
    return f"{message[:keep]}... [{len(message) - keep} chars truncated]"


def _index_attempt_error(
    index_attempt_id: int | None,
    connector_credential_pair_id: int,
    failure: ConnectorFailure,
) -> IndexAttemptError:
    exc = failure.exception
    return IndexAttemptError(
        index_attempt_id=index_attempt_id,
        connector_credential_pair_id=connector_credential_pair_id,
        document_id=(
            failure.failed_document.document_id if failure.failed_document else None
        ),
        document_link=(
            failure.failed_document.document_link if failure.failed_document else None
        ),
        entity_id=(failure.failed_entity.entity_id if failure.failed_entity else None),
        failed_time_range_start=(
            failure.failed_entity.missed_time_range[0]
            if failure.failed_entity and failure.failed_entity.missed_time_range
            else None
        ),
        failed_time_range_end=(
            failure.failed_entity.missed_time_range[1]
            if failure.failed_entity and failure.failed_entity.missed_time_range
            else None
        ),
        failure_message=cap_failure_message(failure.failure_message),
        is_resolved=False,
        error_type=type(exc).__name__ if exc else None,
        reader_hints=(
            failure.failed_document.reader_hints if failure.failed_document else None
        ),
    )


def _lock_document_errors(
    db_session: Session, cc_pair_id: int, document_id: str
) -> None:
    """Serializes close-and-insert for one document on one pair until the
    transaction ends. Primary and secondary runs of a model rebuild can fail the
    same document at once, and unserialized both close-older updates can run
    before either insert, leaving both new errors open."""
    key = f"{_DOCUMENT_ERROR_LOCK_NAMESPACE}:{get_current_tenant_id()}:{cc_pair_id}:{document_id}"
    lock_id = struct.unpack("q", hashlib.sha256(key.encode()).digest()[:8])[0]
    db_session.execute(select(func.pg_advisory_xact_lock(lock_id)))


def create_index_attempt_error(
    index_attempt_id: int,
    connector_credential_pair_id: int,
    failure: ConnectorFailure,
    db_session: Session,
) -> int:
    """Files the failure. The document's older unresolved errors on the pair,
    admin-resolved ones too, close with this run, since it failed the document
    again."""
    if failure.failed_document:
        _lock_document_errors(
            db_session,
            connector_credential_pair_id,
            failure.failed_document.document_id,
        )
        resolve_index_attempt_errors_for_documents__no_commit(
            db_session,
            connector_credential_pair_id,
            [failure.failed_document.document_id],
            index_attempt_id,
        )
    new_error = _index_attempt_error(
        index_attempt_id, connector_credential_pair_id, failure
    )
    db_session.add(new_error)
    db_session.commit()

    return new_error.id


def create_index_attempt_errors__no_commit(
    db_session: Session,
    index_attempt: IndexAttempt,
    failures: Sequence[ConnectorFailure],
) -> None:
    db_session.add_all(
        _index_attempt_error(
            index_attempt.id, index_attempt.connector_credential_pair_id, failure
        )
        for failure in failures
    )


def resolve_index_attempt_errors_for_documents(
    db_session: Session,
    cc_pair_id: int,
    document_ids: Collection[str],
    resolved_by_index_attempt_id: int,
) -> None:
    resolve_index_attempt_errors_for_documents__no_commit(
        db_session, cc_pair_id, document_ids, resolved_by_index_attempt_id
    )
    db_session.commit()


def resolve_index_attempt_errors_for_documents__no_commit(
    db_session: Session,
    cc_pair_id: int,
    document_ids: Collection[str],
    resolved_by_index_attempt_id: int,
    reason: IndexAttemptErrorResolvedReason = IndexAttemptErrorResolvedReason.LATER_RUN,
) -> None:
    """Close the pair's unresolved errors for ``document_ids``, admin-resolved
    ones too, with the run that indexed or failed them again, in one UPDATE, so
    the cost scales with the batch, not the pair's open-error backlog."""
    if not document_ids:
        return

    db_session.execute(
        update(IndexAttemptError)
        .where(
            IndexAttemptError.connector_credential_pair_id == cc_pair_id,
            IndexAttemptError.document_id.in_(document_ids),
            # Not index_attempt_error_is_open: admin-resolved rows close too,
            # since the document indexed or failed again.
            ~IndexAttemptError.is_resolved,
        )
        .values(**index_attempt_error_closure(reason, resolved_by_index_attempt_id))
        .execution_options(synchronize_session=False)
    )


def resolve_index_attempt_entity_errors__no_commit(
    db_session: Session, cc_pair_id: int, resolved_by_index_attempt_id: int
) -> None:
    """A clean run closes every unresolved entity error of its pair,
    admin-resolved ones too, with that run."""
    db_session.execute(
        update(IndexAttemptError)
        .where(
            IndexAttemptError.connector_credential_pair_id == cc_pair_id,
            ~IndexAttemptError.is_resolved,
            IndexAttemptError.entity_id != "",
        )
        .values(
            **index_attempt_error_closure(
                IndexAttemptErrorResolvedReason.LATER_RUN, resolved_by_index_attempt_id
            )
        )
        .execution_options(synchronize_session=False)
    )


def get_index_attempt_errors(
    index_attempt_id: int,
    db_session: Session,
) -> list[IndexAttemptError]:
    stmt = select(IndexAttemptError).where(
        IndexAttemptError.index_attempt_id == index_attempt_id
    )

    errors = db_session.scalars(stmt)
    return list(errors.all())


def _cc_pair_errors(
    stmt: Select,
    cc_pair_id: int,
    unresolved_only: bool,
    index_attempt_id: int | None,
    query: str | None,
) -> Select:
    """Narrows an ``IndexAttemptError`` select to one pair, and optionally to
    its open errors, one attempt, and messages, document ids or entity ids
    containing ``query``."""
    stmt = stmt.where(IndexAttemptError.connector_credential_pair_id == cc_pair_id)
    if unresolved_only:
        stmt = stmt.where(index_attempt_error_is_open())
    if index_attempt_id is not None:
        stmt = stmt.where(IndexAttemptError.index_attempt_id == index_attempt_id)
    if query:
        stmt = stmt.where(
            or_(
                IndexAttemptError.failure_message.icontains(query, autoescape=True),
                IndexAttemptError.document_id.icontains(query, autoescape=True),
                IndexAttemptError.entity_id.icontains(query, autoescape=True),
            )
        )
    return stmt


def count_index_attempt_errors_for_cc_pair(
    cc_pair_id: int,
    unresolved_only: bool,
    db_session: Session,
    index_attempt_id: int | None = None,
    query: str | None = None,
) -> int:
    stmt = _cc_pair_errors(
        select(func.count()).select_from(IndexAttemptError),
        cc_pair_id,
        unresolved_only,
        index_attempt_id,
        query,
    )
    result = db_session.scalar(stmt)
    return 0 if result is None else result


def get_index_attempt_errors_with_document_names_for_cc_pair(
    cc_pair_id: int,
    unresolved_only: bool,
    db_session: Session,
    page: int,
    page_size: int,
    index_attempt_id: int | None = None,
    query: str | None = None,
    order: IndexAttemptErrorOrder = IndexAttemptErrorOrder.TIME,
) -> list[tuple[IndexAttemptError, str | None]]:
    """One page of the pair's errors in ``order``, each with the title of its
    document. A document that never landed has no row, so its title is None."""
    stmt = _cc_pair_errors(
        select(IndexAttemptError, Document.semantic_id).outerjoin(
            Document, Document.id == IndexAttemptError.document_id
        ),
        cc_pair_id,
        unresolved_only,
        index_attempt_id,
        query,
    )
    if order is IndexAttemptErrorOrder.STATE:
        stmt = stmt.order_by(_error_state_rank())
    # The id breaks time ties, so a row never moves between pages.
    stmt = (
        stmt.order_by(desc(IndexAttemptError.time_created), desc(IndexAttemptError.id))
        .offset(page * page_size)
        .limit(page_size)
    )
    return list(db_session.execute(stmt).tuples())


def _error_state_rank() -> ColumnElement[int]:
    """The group of an error in ``IndexAttemptErrorOrder.STATE``."""
    return case(
        (index_attempt_error_is_open(), 0),
        (
            IndexAttemptError.resolved_reason
            == IndexAttemptErrorResolvedReason.WITHOUT_RETRY,
            1,
        ),
        else_=2,
    )


def get_index_attempt_errors_across_connectors(
    db_session: Session,
    cc_pair_id: int | None = None,
    error_type: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    unresolved_only: bool = True,
    page: int = 0,
    page_size: int = 25,
) -> tuple[list[IndexAttemptError], int]:
    """Query index attempt errors across all connectors with optional filters.

    Returns (errors, total_count) for pagination.
    """
    stmt = select(IndexAttemptError)
    count_stmt = select(func.count()).select_from(IndexAttemptError)

    if cc_pair_id is not None:
        stmt = stmt.where(IndexAttemptError.connector_credential_pair_id == cc_pair_id)
        count_stmt = count_stmt.where(
            IndexAttemptError.connector_credential_pair_id == cc_pair_id
        )

    if error_type is not None:
        stmt = stmt.where(IndexAttemptError.error_type == error_type)
        count_stmt = count_stmt.where(IndexAttemptError.error_type == error_type)

    if unresolved_only:
        stmt = stmt.where(index_attempt_error_is_open())
        count_stmt = count_stmt.where(index_attempt_error_is_open())

    if start_time is not None:
        stmt = stmt.where(IndexAttemptError.time_created >= start_time)
        count_stmt = count_stmt.where(IndexAttemptError.time_created >= start_time)

    if end_time is not None:
        stmt = stmt.where(IndexAttemptError.time_created <= end_time)
        count_stmt = count_stmt.where(IndexAttemptError.time_created <= end_time)

    stmt = stmt.order_by(desc(IndexAttemptError.time_created))
    stmt = stmt.offset(page * page_size).limit(page_size)

    total = db_session.scalar(count_stmt) or 0
    errors = list(db_session.scalars(stmt).all())
    return errors, total


def _is_waiting_attempt() -> ColumnElement[bool]:
    """An attempt that is created but whose docfetching task is not sent: a
    first attempt that waits for the pair's capability checks."""
    return and_(
        IndexAttempt.status == IndexingStatus.NOT_STARTED,
        IndexAttempt.celery_task_id.is_(None),
        IndexAttempt.targeted_reindex_job_id.is_(None),
        IndexAttempt.is_backfill.is_(False),
    )


def _is_never_dispatched_attempt() -> ColumnElement[bool]:
    """A waiting attempt, or one that a bulk cancel (e.g. an index swap) ended
    while it waited. ``mark_attempt_failed`` and ``mark_attempt_canceled`` set
    ``time_started``, so an attempt they end counts as dispatched."""
    return or_(
        _is_waiting_attempt(),
        and_(
            IndexAttempt.status.in_([IndexingStatus.FAILED, IndexingStatus.CANCELED]),
            IndexAttempt.celery_task_id.is_(None),
            IndexAttempt.time_started.is_(None),
            IndexAttempt.targeted_reindex_job_id.is_(None),
        ),
    )


def cc_pair_has_dispatched_index_attempts(db_session: Session, cc_pair_id: int) -> bool:
    """True when the pair has an index attempt, for any search settings, whose
    docfetching task was sent. A backfill does not count: it covers part of
    the pair's scope, so it never stands in for the first full run."""
    return bool(
        db_session.scalar(
            select(
                exists().where(
                    IndexAttempt.connector_credential_pair_id == cc_pair_id,
                    IndexAttempt.is_backfill.is_(False),
                    ~_is_never_dispatched_attempt(),
                )
            )
        )
    )


def cc_pair_ids_with_dispatched_index_attempts(
    db_session: Session, cc_pair_ids: list[int]
) -> set[int]:
    """The subset of ``cc_pair_ids`` with at least one dispatched non-backfill
    index attempt."""
    if not cc_pair_ids:
        return set()
    return set(
        db_session.scalars(
            select(IndexAttempt.connector_credential_pair_id)
            .where(
                IndexAttempt.connector_credential_pair_id.in_(cc_pair_ids),
                IndexAttempt.is_backfill.is_(False),
                ~_is_never_dispatched_attempt(),
            )
            .distinct()
        )
    )


def _is_queued_attempt() -> ColumnElement[bool]:
    """Handed to the docfetching queue and not started. An attempt held for
    capability checks has no task yet, and a targeted reindex runs on its own
    queue, so neither is in this line."""
    return and_(
        IndexAttempt.status == IndexingStatus.NOT_STARTED,
        IndexAttempt.celery_task_id.isnot(None),
        IndexAttempt.targeted_reindex_job_id.is_(None),
    )


def get_queued_index_attempts(db_session: Session) -> Sequence[IndexAttempt]:
    """Every queued index attempt, oldest first, whatever its search settings
    and backfills included."""
    return db_session.scalars(
        select(IndexAttempt)
        .where(_is_queued_attempt())
        .order_by(IndexAttempt.time_created, IndexAttempt.id)
    ).all()


def has_queued_index_attempt(db_session: Session, cc_pair_id: int) -> bool:
    """Whether the pair has an attempt in the queue, a backfill included."""
    return bool(
        db_session.scalar(
            select(
                exists().where(
                    IndexAttempt.connector_credential_pair_id == cc_pair_id,
                    _is_queued_attempt(),
                )
            )
        )
    )


def get_queue_positions(db_session: Session) -> dict[int, int]:
    """Each pair's first queued attempt's place in line, from 1. Every attempt
    handed to the queue counts, other pairs' and other search settings' too,
    since they share it. The queue also serves a pair's first run ahead of
    repeats, so the place is where the attempt stands by age."""
    positions: dict[int, int] = {}
    for position, attempt in enumerate(get_queued_index_attempts(db_session), 1):
        positions.setdefault(attempt.connector_credential_pair_id, position)
    return positions


def get_waiting_index_attempt(
    db_session: Session, cc_pair_id: int, search_settings_id: int
) -> IndexAttempt | None:
    """The pair's attempt for these search settings whose docfetching task is
    not sent yet."""
    return db_session.scalars(
        select(IndexAttempt).where(
            IndexAttempt.connector_credential_pair_id == cc_pair_id,
            IndexAttempt.search_settings_id == search_settings_id,
            _is_waiting_attempt(),
        )
    ).first()


def claim_waiting_index_attempt(
    db_session: Session, index_attempt_id: int, celery_task_id: str
) -> bool:
    """Stamps the docfetching task id on a waiting attempt and commits. False
    when the attempt is no longer waiting, so only one caller sends its task."""
    result = db_session.execute(
        update(IndexAttempt)
        .where(
            IndexAttempt.id == index_attempt_id,
            _is_waiting_attempt(),
        )
        .values(celery_task_id=celery_task_id)
    )
    db_session.commit()
    return int(result.rowcount) == 1  # ty: ignore[unresolved-attribute]


def cancel_waiting_index_attempt__no_commit(
    db_session: Session, index_attempt_id: int, reason: str
) -> bool:
    """Ends a waiting attempt as CANCELED, finished now. Leaves ``time_started``
    unset (unlike ``mark_attempt_canceled``), so the attempt still counts as
    never dispatched and the pair's next attempt still waits for the checks.
    False when the attempt is no longer waiting. The caller commits."""
    result = db_session.execute(
        update(IndexAttempt)
        .where(IndexAttempt.id == index_attempt_id, _is_waiting_attempt())
        .values(
            status=IndexingStatus.CANCELED,
            error_msg=reason,
            time_finished=func.now(),
        )
    )
    return int(result.rowcount) == 1  # ty: ignore[unresolved-attribute]


def get_active_index_attempts_without_task(db_session: Session) -> list[IndexAttempt]:
    """Active full-run attempts with no Celery task id."""
    return list(
        db_session.scalars(
            select(IndexAttempt).where(
                IndexAttempt.status.in_(
                    [IndexingStatus.NOT_STARTED, IndexingStatus.IN_PROGRESS]
                ),
                IndexAttempt.celery_task_id.is_(None),
                IndexAttempt.targeted_reindex_job_id.is_(None),
            )
        ).all()
    )


def cc_pair_has_successful_index_attempt(db_session: Session, cc_pair_id: int) -> bool:
    """True when a full index run of the pair succeeded, for any search
    settings. An embedding swap moves the earlier runs to past settings, but
    the documents stay. Backfills, targeted reindexes and the port's synthetic
    seed do not count."""
    return bool(
        db_session.scalar(
            select(
                exists().where(
                    IndexAttempt.connector_credential_pair_id == cc_pair_id,
                    IndexAttempt.status.in_(
                        [IndexingStatus.SUCCESS, IndexingStatus.COMPLETED_WITH_ERRORS]
                    ),
                    IndexAttempt.is_backfill.is_(False),
                    IndexAttempt.is_synthetic_seed.is_(False),
                    IndexAttempt.targeted_reindex_job_id.is_(None),
                )
            )
        )
    )


def increment_heartbeat_counter__no_commit(
    db_session: Session, index_attempt_id: int
) -> None:
    db_session.execute(
        update(IndexAttempt)
        .where(IndexAttempt.id == index_attempt_id)
        .values(heartbeat_counter=IndexAttempt.heartbeat_counter + 1)
    )


def get_unfinished_index_attempts_for_cc_pair(
    db_session: Session, cc_pair_id: int
) -> Sequence[IndexAttempt]:
    """The pair's attempts that are NOT_STARTED or IN_PROGRESS."""
    return (
        db_session.execute(
            select(IndexAttempt).where(
                IndexAttempt.connector_credential_pair_id == cc_pair_id,
                IndexAttempt.status.in_(
                    [IndexingStatus.NOT_STARTED, IndexingStatus.IN_PROGRESS]
                ),
            )
        )
        .scalars()
        .all()
    )


def get_in_progress_index_attempts_with_task(
    db_session: Session,
) -> Sequence[IndexAttempt]:
    """IN_PROGRESS full-run attempts that have a Celery task id."""
    return (
        db_session.execute(
            select(IndexAttempt).where(
                IndexAttempt.status.in_([IndexingStatus.IN_PROGRESS]),
                IndexAttempt.celery_task_id.isnot(None),
                # Synthetic attempts spawned by the targeted-reindex flow
                # have their own lifecycle owner and do not increment
                # the docprocessing heartbeat counter.
                IndexAttempt.targeted_reindex_job_id.is_(None),
            )
        )
        .scalars()
        .all()
    )


def get_active_index_attempts(db_session: Session) -> Sequence[IndexAttempt]:
    """Full-run attempts that are NOT_STARTED or IN_PROGRESS."""
    return (
        db_session.execute(
            select(IndexAttempt).where(
                IndexAttempt.status.in_(
                    [IndexingStatus.NOT_STARTED, IndexingStatus.IN_PROGRESS]
                ),
                IndexAttempt.targeted_reindex_job_id.is_(None),
            )
        )
        .scalars()
        .all()
    )


def has_running_index_attempt(db_session: Session, updated_since: datetime) -> bool:
    """True when an attempt is IN_PROGRESS or NOT_STARTED and was updated at or
    after `updated_since`. A running attempt's heartbeat moves `time_updated`."""
    return bool(
        db_session.execute(
            select(
                exists().where(
                    IndexAttempt.status.in_(
                        [IndexingStatus.NOT_STARTED, IndexingStatus.IN_PROGRESS]
                    ),
                    IndexAttempt.time_updated >= updated_since,
                )
            )
        ).scalar()
    )


def has_active_index_attempt(
    db_session: Session, cc_pair_id: int, search_settings_id: int
) -> bool:
    """True when the pair has a NOT_STARTED or IN_PROGRESS attempt for these
    search settings."""
    return bool(
        db_session.execute(
            select(
                exists().where(
                    IndexAttempt.connector_credential_pair_id == cc_pair_id,
                    IndexAttempt.search_settings_id == search_settings_id,
                    IndexAttempt.status.in_(
                        [
                            IndexingStatus.NOT_STARTED,
                            IndexingStatus.IN_PROGRESS,
                        ]
                    ),
                )
            )
        ).scalar()
    )


def get_oldest_index_attempt_time_created(db_session: Session) -> datetime | None:
    return db_session.query(func.min(IndexAttempt.time_created)).scalar()


def get_index_attempts_with_checkpoint_created_before(
    db_session: Session, cutoff_date: datetime
) -> list[IndexAttempt]:
    """Attempts that hold a checkpoint and were created before `cutoff_date`."""
    return (
        db_session.query(IndexAttempt)
        .filter(
            and_(
                IndexAttempt.checkpoint_pointer.isnot(None),
                IndexAttempt.time_created < cutoff_date,
            )
        )
        .all()
    )


def get_index_attempt_ids_past_retention(
    db_session: Session, cutoff_date: datetime, num_recent_to_keep: int
) -> list[int]:
    """Ids of attempts created before `cutoff_date`, except the latest
    `num_recent_to_keep` of each connector/search settings pair."""
    ranked_attempts = (
        db_session.query(
            IndexAttempt.id.label("attempt_id"),
            IndexAttempt.time_created.label("time_created"),
            func.row_number()
            .over(
                partition_by=(
                    IndexAttempt.connector_credential_pair_id,
                    IndexAttempt.search_settings_id,
                ),
                order_by=IndexAttempt.time_created.desc(),
            )
            .label("attempt_rank"),
        )
    ).subquery()

    rows = (
        db_session.query(IndexAttempt.id)
        .join(
            ranked_attempts,
            IndexAttempt.id == ranked_attempts.c.attempt_id,
        )
        .filter(
            ranked_attempts.c.time_created < cutoff_date,
            ranked_attempts.c.attempt_rank > num_recent_to_keep,
        )
        .all()
    )
    return [row[0] for row in rows]


def delete_index_attempts_by_ids__no_commit(
    db_session: Session, index_attempt_ids: list[int]
) -> None:
    """Deletes the attempts and their error rows."""
    db_session.query(IndexAttemptError).filter(
        IndexAttemptError.index_attempt_id.in_(index_attempt_ids)
    ).delete(synchronize_session=False)

    db_session.query(IndexAttempt).filter(
        IndexAttempt.id.in_(index_attempt_ids)
    ).delete(synchronize_session=False)


def add_index_attempt__no_commit(db_session: Session, row: IndexAttempt) -> None:
    db_session.add(row)


def get_document_ids_failed_by_indexing(
    db_session: Session,
    cc_pair_id: int,
    document_ids: Collection[str],
) -> set[str]:
    """Of `document_ids`, those that a normal indexing run of the cc-pair
    failed on at some time, resolved or not. A targeted reindex attempt does
    not count: it can be asked to fetch any document id, so its errors say
    nothing about the connector's scope."""
    if not document_ids:
        return set()
    stmt = (
        select(IndexAttemptError.document_id)
        .join(IndexAttempt, IndexAttempt.id == IndexAttemptError.index_attempt_id)
        .where(
            IndexAttemptError.connector_credential_pair_id == cc_pair_id,
            IndexAttemptError.document_id.in_(list(document_ids)),
            IndexAttempt.targeted_reindex_job_id.is_(None),
        )
        .distinct()
    )
    return {doc_id for doc_id in db_session.execute(stmt).scalars() if doc_id}
