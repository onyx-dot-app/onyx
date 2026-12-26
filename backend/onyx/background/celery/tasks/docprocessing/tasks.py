import gc
import os
import threading
import time
import traceback
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from celery import Celery, Task, current_app, shared_task
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import BaseModel, ConfigDict
from redis.lock import Lock as RedisLock
from sqlalchemy.orm import Session

from onyx.background.celery.apps.app_base import task_logger
from onyx.background.celery.celery_redis import (
    celery_get_broker_client,
    celery_get_queued_task_ids,
    celery_get_unacked_task_ids,
)
from onyx.background.celery.memory_monitoring import emit_process_memory
from onyx.background.celery.tasks.beat_schedule import CLOUD_BEAT_MULTIPLIER_DEFAULT
from onyx.background.celery.tasks.docfetching.task_creation_utils import (
    try_creating_docfetching_task,
    try_creating_pending_backfill_attempt,
    try_dispatching_waiting_attempt,
)
from onyx.background.celery.tasks.docprocessing.heartbeat import (
    start_heartbeat,
    stop_heartbeat,
)
from onyx.background.celery.tasks.docprocessing.targeted_reindex_task import (  # noqa: F401  # registers @shared_task with celery
    targeted_reindex_task,
)
from onyx.background.celery.tasks.docprocessing.utils import (
    NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE,
    IndexingCallback,
    failures_before_repeated_error_state,
    is_in_repeated_error_state,
    repeated_error_alert,
    should_index,
)
from onyx.background.celery.tasks.models import DocProcessingContext
from onyx.background.indexing.checkpointing_utils import (
    cleanup_checkpoint,
    get_index_attempts_with_old_checkpoints,
)
from onyx.background.indexing.conversion_recovery import (
    ConversionChainState,
    check_conversion_chain,
)
from onyx.background.indexing.index_attempt_utils import (
    cleanup_index_attempts,
    get_old_index_attempt_ids,
)
from onyx.configs.app_configs import (
    DISABLE_INDEX_UPDATE_ON_SWAP,
    PERSISTENT_INDEXING,
    SKIP_SPREADSHEET_CONTENT,
)
from onyx.configs.constants import (
    CELERY_CHECKPOINT_CLEANUP_TASK_EXPIRES,
    CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    CELERY_INDEX_ATTEMPT_CLEANUP_TASK_EXPIRES,
    DocumentSource,
    MilestoneRecordType,
    NotificationType,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
    OnyxRedisConstants,
    OnyxRedisLocks,
    OnyxRedisSignals,
)
from onyx.connectors.capability_checks.indexing_hold import get_first_indexing_hold
from onyx.connectors.models import (
    ConnectorFailure,
    Document,
    DocumentFailure,
    IndexAttemptMetadata,
)
from onyx.db.backfill_models import PendingBackfill
from onyx.db.cc_pair_run_resolution import (
    clear_resolved_repeated_error_states__no_commit,
)
from onyx.db.connector import mark_ccpair_with_indexing_trigger
from onyx.db.connector_alerts import (
    clear_connector_alerts__no_commit,
    notify_admins_of_connector_alert,
)
from onyx.db.connector_credential_pair import (
    fetch_indexable_standard_connector_credential_pair_ids,
    get_cc_pairs_in_repeated_error_state,
    get_connector_credential_pair_from_id,
    get_connector_credential_pairs,
    set_cc_pair_repeated_error_state,
    update_connector_credential_pair_from_id,
)
from onyx.db.connector_edit_requests import (
    clear_full_reindex_request__no_commit,
    promote_prune_after_reindex_request__no_commit,
    resolve_backfill_attempts__no_commit,
    track_backfills_covered_by_attempt__no_commit,
)
from onyx.db.document import get_document_ids_claimed_by_other_sources
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.engine.time_utils import get_db_current_time
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    IndexingMode,
    IndexingStatus,
    SwitchoverType,
)
from onyx.db.hierarchy import remove_unfilled_stub_hierarchy_nodes_for_cc_pair
from onyx.db.index_attempt import (
    cc_pair_has_dispatched_index_attempts,
    create_index_attempt_error,
    get_active_index_attempts,
    get_active_index_attempts_without_task,
    get_cc_pair_ids_with_active_index_attempt,
    get_in_progress_index_attempts_with_task,
    get_index_attempt,
    get_recent_attempts_by_cc_pair,
    get_recent_attempts_for_cc_pair,
    get_stale_not_started_index_attempts,
    get_waiting_index_attempt,
    has_active_index_attempt,
    index_attempt_has_errors_without_document,
    mark_attempt_canceled,
    mark_attempt_failed,
    mark_attempt_partially_succeeded,
    mark_attempt_succeeded,
    resolve_index_attempt_entity_errors__no_commit,
    resolve_index_attempt_errors_for_documents,
)
from onyx.db.index_attempt_metrics import (
    IndexAttemptStage,
    safe_record_single_event,
    time_stage,
)
from onyx.db.indexing_coordination import CoordinationStatus, IndexingCoordination
from onyx.db.models import ConnectorCredentialPair, IndexAttempt, SearchSettings
from onyx.db.search_settings import (
    get_current_search_settings,
    get_secondary_search_settings,
    port_reindex_in_progress,
)
from onyx.db.swap_index import check_and_perform_index_swap
from onyx.db.targeted_reindex import fail_stale_targeted_reindex_jobs
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.document_batch_storage import (
    DocumentBatchStorage,
    get_document_batch_storage,
)
from onyx.file_store.staging import cleanup_staged_files_for_attempt
from onyx.redis.redis_connector import RedisConnector
from onyx.redis.redis_docprocessing import (
    RedisDocprocessing,
    incr_conversion_recovery_misses,
    reset_conversion_recovery_misses,
)
from onyx.redis.redis_hierarchy import invalidate_hierarchy_cache_for_source
from onyx.redis.redis_pool import (
    SCAN_ITER_COUNT_DEFAULT,
    get_redis_client,
    get_redis_replica_client,
    redis_lock_dump,
)
from onyx.redis.redis_tenant_work_gating import maybe_mark_tenant_active
from onyx.redis.redis_utils import is_fence
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.server.features.suggested_questions.scheduling import (
    request_refresh_for_new_documents,
)
from onyx.server.metrics.connector_health_metrics import (
    on_connector_error_state_change,
    on_connector_indexing_success,
    on_index_attempt_status_change,
)
from onyx.server.runtime.onyx_runtime import OnyxRuntime
from onyx.utils.logger import setup_logger
from onyx.utils.middleware import make_randomized_onyx_request_id
from onyx.utils.telemetry import mt_cloud_telemetry
from shared_configs.configs import (
    INDEXING_MODEL_SERVER_HOST,
    INDEXING_MODEL_SERVER_PORT,
    MULTI_TENANT,
    USAGE_LIMITS_ENABLED,
)
from shared_configs.contextvars import (
    CURRENT_TENANT_ID_CONTEXTVAR,
    INDEX_ATTEMPT_INFO_CONTEXTVAR,
    get_current_tenant_id,
)

logger = setup_logger()

# A collection scans every tracked object, and most of them are the modules and
# mappers a worker loads once. Those stay frozen between full collections, so
# the collection after each batch scans only what the batches made.
FULL_GC_INTERVAL_SECONDS = 300.0

# How often the indexing check looks at each pair without the bulk filters. A
# mistake in a filter then delays a connector, and does not stop it.
FULL_INDEXING_CHECK_INTERVAL_SECONDS = 60 * 60

_BulkFilter = Callable[[Session, list[int]], list[int]]
_ReportNeeded = Callable[[int, str], None]


def _ignore_needed(cc_pair_id: int, reason: str) -> None:
    pass


_last_full_gc_at: float | None = None
_full_gc_lock = threading.Lock()


def _collect_batch_garbage() -> None:
    global _last_full_gc_at
    now = time.monotonic()
    with _full_gc_lock:
        full = (
            _last_full_gc_at is None
            or now - _last_full_gc_at >= FULL_GC_INTERVAL_SECONDS
        )
        if full:
            _last_full_gc_at = now
    if not full:
        gc.collect()
        return
    # Objects of a batch that runs in another thread are frozen too. The next
    # full collection takes them back, so no cycle outlives one interval.
    gc.unfreeze()
    gc.collect()
    gc.freeze()


# Heartbeat timeout: if no heartbeat received for 30 minutes, consider it dead.
# This should be much longer than INDEXING_WORKER_HEARTBEAT_INTERVAL (30s).
HEARTBEAT_TIMEOUT_SECONDS = 30 * 60  # 30 minutes
# The watchdog fails an attempt with a stuck conversion chain after this many
# runs in a row in which a restart sent nothing.
CONVERSION_RECOVERY_MAX_MISSES = 2
# How long a NOT_STARTED attempt must sit before we scan the broker.
# After this window we check Redis directly — if the task is still there we
# leave it alone, so this threshold does not cause false positives for
# legitimately queued tasks under heavy load.
NOT_STARTED_SCAN_THRESHOLD_HOURS = 12
INDEX_ATTEMPT_BATCH_SIZE = 500


def _get_fence_validation_block_expiration() -> int:
    """
    Compute the expiration time for the fence validation block signal.
    Base expiration is 60 seconds, multiplied by the beat multiplier only in MULTI_TENANT mode.
    """
    base_expiration = 60  # seconds

    if not MULTI_TENANT:
        return base_expiration

    try:
        beat_multiplier = OnyxRuntime.get_beat_multiplier()
    except Exception:
        beat_multiplier = CLOUD_BEAT_MULTIPLIER_DEFAULT

    return int(base_expiration * beat_multiplier)


def validate_active_indexing_attempts(
    lock_beat: RedisLock,
) -> None:
    """
    Validates that active indexing attempts are still alive by checking heartbeat.
    If no heartbeat has been received for a certain amount of time, mark the attempt as failed.

    This uses the heartbeat_counter field which is incremented by active worker threads
    every INDEXING_WORKER_HEARTBEAT_INTERVAL seconds.
    """
    logger.info("Validating active indexing attempts")

    with get_session_with_current_tenant() as db_session:
        fail_stale_targeted_reindex_jobs(db_session)
        active_attempts = get_in_progress_index_attempts_with_task(db_session)

        for attempt in active_attempts:
            lock_beat.reacquire()

            # Initialize timeout for each attempt to prevent state pollution
            heartbeat_timeout_seconds = HEARTBEAT_TIMEOUT_SECONDS

            fresh_attempt = get_index_attempt(db_session, attempt.id)
            if not fresh_attempt or fresh_attempt.status.is_terminal():
                continue

            chain_state = ConversionChainState.IDLE
            if fresh_attempt.uses_conversion_stage:
                try:
                    chain_state = check_conversion_chain(
                        current_app,
                        celery_get_broker_client(current_app),
                        index_attempt_id=fresh_attempt.id,
                        tenant_id=get_current_tenant_id(),
                    )
                    if chain_state != ConversionChainState.STUCK:
                        reset_conversion_recovery_misses(
                            get_redis_client(), fresh_attempt.id
                        )
                except Exception:
                    task_logger.exception(
                        f"Failed to check the conversion chain of attempt {fresh_attempt.id}"
                    )
                db_session.refresh(fresh_attempt)

            if fresh_attempt.last_heartbeat_time is None:
                # First time seeing this attempt - initialize heartbeat tracking
                fresh_attempt.last_heartbeat_value = fresh_attempt.heartbeat_counter
                fresh_attempt.last_heartbeat_time = datetime.now(timezone.utc)
                db_session.commit()

                task_logger.info(
                    f"Initialized heartbeat tracking for attempt {fresh_attempt.id}: counter={fresh_attempt.heartbeat_counter}"
                )
                continue

            # Check if the heartbeat counter has advanced since last check
            current_counter = fresh_attempt.heartbeat_counter
            last_known_counter = fresh_attempt.last_heartbeat_value
            last_check_time = fresh_attempt.last_heartbeat_time

            task_logger.debug(
                f"Checking heartbeat for attempt {fresh_attempt.id}: "
                f"current_counter={current_counter} "
                f"last_known_counter={last_known_counter} "
                f"last_check_time={last_check_time}"
            )

            if current_counter > last_known_counter:
                fresh_attempt.last_heartbeat_value = current_counter
                fresh_attempt.last_heartbeat_time = datetime.now(timezone.utc)
                db_session.commit()

                task_logger.debug(
                    f"Heartbeat advanced for attempt {fresh_attempt.id}: new_counter={current_counter}"
                )
                continue

            cutoff_time = datetime.now(timezone.utc) - timedelta(
                seconds=heartbeat_timeout_seconds
            )

            if last_check_time >= cutoff_time:
                task_logger.debug(
                    f"Heartbeat hasn't advanced for attempt {fresh_attempt.id} but still within timeout window"
                )
                continue

            if chain_state in (
                ConversionChainState.HEALTHY,
                ConversionChainState.BUSY,
            ):
                continue
            if chain_state == ConversionChainState.STUCK:
                # Stub batches wait and a restart sent nothing. Fail only
                # when that repeats, so one bad read does not end the attempt.
                misses = incr_conversion_recovery_misses(
                    get_redis_client(), fresh_attempt.id
                )
                if misses < CONVERSION_RECOVERY_MAX_MISSES:
                    task_logger.warning(
                        f"Conversion chain of attempt {fresh_attempt.id} is stuck: "
                        f"miss {misses} of {CONVERSION_RECOVERY_MAX_MISSES}"
                    )
                    continue

            # Heartbeat is stale. If docfetching has finished (total_batches is
            # set), use the Redis counters to decide whether to invalidate:
            #
            #   in_flight > 0               → workers crashed holding batches → invalidate
            #   in_flight = 0, pending > 0  → batches in queue, no crash → wait
            #   in_flight = 0, pending = 0  → no work anywhere, stuck → invalidate
            #
            # If total_batches is not set yet, docfetching is still running;
            # fall through to immediate invalidation (base timeout elapsed).
            #
            # The conversion chain check above judges the conversion stage
            # by its live entries and queued tasks. Its counters can be left
            # by killed workers or expired tasks, so they do not count here.
            if chain_state == ConversionChainState.STUCK:
                # The restarts sent nothing in each try. A pending count that
                # an expired task left must not keep the attempt waiting.
                failure_reason = (
                    f"Heartbeat stale for {heartbeat_timeout_seconds}s and the "
                    f"conversion chain could not be restarted"
                )
            elif fresh_attempt.total_batches is not None:
                in_flight = 0
                pending = 0
                try:
                    rd = RedisDocprocessing(fresh_attempt.id, get_redis_client())
                    in_flight = rd.in_flight()
                    pending = rd.pending()
                except Exception:
                    task_logger.exception(
                        f"Failed to read batch counters for attempt {fresh_attempt.id}, "
                        f"falling back to invalidation"
                    )

                task_logger.warning(
                    f"Stale heartbeat for attempt {fresh_attempt.id}: "
                    f"in_flight={in_flight} pending={pending} "
                    f"completed={fresh_attempt.completed_batches}/{fresh_attempt.total_batches}"
                )

                if in_flight == 0 and pending > 0:
                    # Batches are sitting in the queue waiting for workers —
                    # no crash, just backlog. Do not invalidate.
                    task_logger.info(
                        f"Attempt {fresh_attempt.id} has {pending} batches in queue, "
                        f"no workers crashed — waiting for workers to free up"
                    )
                    continue

                if in_flight > 0:
                    failure_reason = (
                        f"Heartbeat stale for {heartbeat_timeout_seconds}s with "
                        f"{in_flight} in-flight batches — workers crashed holding batches"
                    )
                else:
                    # in_flight == 0, pending == 0: no work anywhere, no forward
                    # progress possible — all batches either failed or were lost.
                    failure_reason = (
                        f"Heartbeat stale for {heartbeat_timeout_seconds}s with "
                        f"no pending or in-flight batches — all batches failed or lost"
                    )
            else:
                # total_batches is None: docfetching is still running but the
                # worker process died. The heartbeat thread runs independently
                # of rate limiting, so a stale heartbeat here means a real crash.
                failure_reason = (
                    f"No heartbeat received for {heartbeat_timeout_seconds} seconds"
                )

            task_logger.warning(
                f"Invalidating attempt {fresh_attempt.id}: "
                f"last_heartbeat_time={last_check_time} "
                f"cutoff_time={cutoff_time} "
                f"counter={current_counter}"
            )

            try:
                mark_attempt_failed(
                    fresh_attempt.id,
                    db_session,
                    failure_reason=failure_reason,
                )

                task_logger.error(
                    f"Marked attempt {fresh_attempt.id} as failed due to heartbeat timeout"
                )

            except Exception:
                task_logger.exception(
                    f"Failed to mark attempt {fresh_attempt.id} as failed due to heartbeat timeout"
                )

        # Separately handle NOT_STARTED attempts. Their heartbeat_counter never
        # advances (the task hasn't started), so the heartbeat loop above cannot
        # be used. Docfetching tasks have no expires= so a task can legitimately
        # sit in the queue for hours under heavy load — we gate on
        # NOT_STARTED_SCAN_THRESHOLD_HOURS before scanning Redis, then confirm
        # the Celery task is truly gone before marking failed.
        cutoff = datetime.now(timezone.utc) - timedelta(
            hours=NOT_STARTED_SCAN_THRESHOLD_HOURS
        )
        stale_not_started = get_stale_not_started_index_attempts(db_session, cutoff)
        if stale_not_started:
            redis_celery = celery_get_broker_client(current_app)
            queued_ids = celery_get_queued_task_ids(
                OnyxCeleryQueues.CONNECTOR_DOC_FETCHING, redis_celery
            )
            unacked_ids = celery_get_unacked_task_ids(
                OnyxCeleryQueues.CONNECTOR_DOC_FETCHING, redis_celery
            )
            live_ids = queued_ids | unacked_ids
            for attempt in stale_not_started:
                lock_beat.reacquire()
                if not attempt.celery_task_id or attempt.celery_task_id in live_ids:
                    continue
                # Brief sleep to rule out the race where the task was just
                # dequeued but the status flip to IN_PROGRESS hasn't committed.
                time.sleep(1)
                fresh = get_index_attempt(db_session, attempt.id)
                if not fresh or fresh.status != IndexingStatus.NOT_STARTED:
                    continue
                task_logger.error(
                    f"Attempt {attempt.id} has been NOT_STARTED for over "
                    f"{NOT_STARTED_SCAN_THRESHOLD_HOURS}h and its Celery task "
                    f"{attempt.celery_task_id} no longer exists — marking failed."
                )
                try:
                    mark_attempt_failed(
                        attempt.id,
                        db_session,
                        failure_reason="Task never started — Celery task lost before pickup",
                    )
                except Exception:
                    task_logger.exception(
                        f"Failed to mark lost NOT_STARTED attempt {attempt.id} as failed"
                    )


class ConnectorIndexingLogBuilder:
    def __init__(self, ctx: DocProcessingContext):
        self.ctx = ctx

    def build(self, msg: str, **kwargs: Any) -> str:
        msg_final = (
            f"{msg}: "
            f"tenant_id={self.ctx.tenant_id} "
            f"attempt={self.ctx.index_attempt_id} "
            f"cc_pair={self.ctx.cc_pair_id} "
            f"search_settings={self.ctx.search_settings_id}"
        )

        if kwargs:
            extra_logfmt = " ".join(f"{key}={value}" for key, value in kwargs.items())
            msg_final = f"{msg_final} {extra_logfmt}"

        return msg_final


def monitor_indexing_attempt_progress(
    attempt: IndexAttempt, tenant_id: str, db_session: Session
) -> None:
    """
    TODO: rewrite this docstring
    Monitor the progress of an indexing attempt using database coordination.
    This replaces the Redis fence-based monitoring.

    Race condition handling:
    - Uses database coordination status to track progress
    - Only updates CC pair status based on confirmed database state
    - Handles concurrent completion gracefully
    """
    if not attempt.celery_task_id:
        return

    cc_pair = get_connector_credential_pair_from_id(
        db_session, attempt.connector_credential_pair_id
    )
    if not cc_pair:
        task_logger.warning(f"CC pair not found for attempt {attempt.id}")
        return

    if (
        cc_pair.status == ConnectorCredentialPairStatus.SCHEDULED
        and not attempt.is_backfill
    ):
        cc_pair.status = ConnectorCredentialPairStatus.INITIAL_INDEXING
        db_session.commit()

    coordination_status = IndexingCoordination.get_coordination_status(
        db_session, attempt.id
    )

    current_db_time = get_db_current_time(db_session)
    total_batches: int | str = (
        coordination_status.total_batches
        if coordination_status.total_batches is not None
        else "?"
    )
    if coordination_status.found:
        task_logger.info(
            f"Indexing attempt progress: "
            f"attempt={attempt.id} "
            f"cc_pair={attempt.connector_credential_pair_id} "
            f"search_settings={attempt.search_settings_id} "
            f"completed_batches={coordination_status.completed_batches} "
            f"total_batches={total_batches} "
            f"total_docs={coordination_status.total_docs} "
            f"total_failures={coordination_status.total_failures}"
            f"elapsed={(current_db_time - attempt.time_created).seconds}"
        )

    if coordination_status.cancellation_requested:
        task_logger.info(f"Indexing attempt {attempt.id} has been cancelled")
        mark_attempt_canceled(attempt.id, db_session)
        return

    storage = get_document_batch_storage(
        attempt.connector_credential_pair_id,
        attempt.id,
        is_backfill=attempt.is_backfill,
    )

    try:
        check_indexing_completion(attempt.id, coordination_status, storage, tenant_id)
    except Exception as e:
        logger.exception(
            "Failed to monitor document processing completion: attempt=%s error=%s",
            attempt.id,
            str(e),
        )

        try:
            with get_session_with_current_tenant() as db_session:
                mark_attempt_failed(
                    attempt.id,
                    db_session,
                    failure_reason=f"Processing monitoring failed: {str(e)}",
                    full_exception_trace=traceback.format_exc(),
                )

        except Exception:
            logger.exception("Failed to mark attempt as failed")

        try:
            logger.info("Cleaning up storage after monitoring failure: %s", storage)
            storage.cleanup_all_batches()
        except Exception:
            logger.exception("Failed to cleanup storage after monitoring failure")


def _remove_unfilled_stub_nodes(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    """After an attempt whose listing completed, a STUB parent that is still
    not filled will not be filled: its folder is not in the source, or the
    connector cannot see it. Move what is under it to the source root and
    remove it, so nothing stays hidden from the tree. A failed or canceled
    attempt, or one with a listing failure, keeps its STUBs, because the
    next attempt can still fill them. A STUB that a failed cleanup keeps is
    removed by the next attempt that completes its listing. So is a STUB that
    the cleanup keeps because another attempt of the pair is not finished."""
    source = cc_pair.connector.source
    # The attempt is complete. A cleanup error must not undo that.
    try:
        removed = remove_unfilled_stub_hierarchy_nodes_for_cc_pair(
            db_session, source, cc_pair.connector_id, cc_pair.credential_id
        )
        failed = False
    except Exception:
        db_session.rollback()
        logger.exception(
            "Could not remove the unfilled STUB hierarchy nodes of cc_pair %s",
            cc_pair.id,
        )
        removed = []
        failed = True
    if removed:
        logger.info(
            "Removed %s unfilled STUB hierarchy nodes of cc_pair %s",
            len(removed),
            cc_pair.id,
        )
    if not removed and not failed:
        return
    try:
        # Cached parent chains can go through a removed STUB. Batches commit
        # one at a time, so a failed cleanup can also have removed some.
        invalidate_hierarchy_cache_for_source(get_redis_client(), source)
    except Exception:
        logger.exception(
            "Could not invalidate the hierarchy cache of source %s", source
        )


def _attempt_listed_every_parent(db_session: Session, attempt: IndexAttempt) -> bool:
    """Whether the attempt's listing completed, so a STUB that is still not
    filled will not be filled. Failures of single documents do not change
    that. A failure that names no document (a listing, a partition or a
    batch) can mean a parent was not seen."""
    if attempt.status == IndexingStatus.SUCCESS:
        return True
    if attempt.status != IndexingStatus.COMPLETED_WITH_ERRORS:
        return False
    return not index_attempt_has_errors_without_document(attempt.id, db_session)


def check_indexing_completion(
    index_attempt_id: int,
    coordination_status: CoordinationStatus,
    storage: DocumentBatchStorage,
    tenant_id: str,
) -> None:
    logger.info(
        "Checking for indexing completion: attempt=%s tenant=%s",
        index_attempt_id,
        tenant_id,
    )

    batches_total = coordination_status.total_batches
    batches_processed = coordination_status.completed_batches
    indexing_completed = (
        batches_total is not None and batches_processed >= batches_total
    )

    logger.info(
        "Indexing status: indexing_completed=%s batches_processed=%s/%s total_docs=%s total_chunks=%s total_failures=%s",
        indexing_completed,
        batches_processed,
        batches_total if batches_total is not None else "?",
        coordination_status.total_docs,
        coordination_status.total_chunks,
        coordination_status.total_failures,
    )

    if not indexing_completed:
        return

    logger.info("Connector indexing finished for index attempt %s.", index_attempt_id)

    total_failures = coordination_status.total_failures

    with get_session_with_current_tenant() as db_session:
        if total_failures == 0:
            attempt = mark_attempt_succeeded(index_attempt_id, db_session)
            logger.info("Index attempt %s completed successfully", index_attempt_id)
        else:
            attempt = mark_attempt_partially_succeeded(index_attempt_id, db_session)
            logger.info(
                "Index attempt %s completed with %s failures",
                index_attempt_id,
                total_failures,
            )

        cc_pair = get_connector_credential_pair_from_id(
            db_session,
            attempt.connector_credential_pair_id,
            eager_load_connector=True,
        )
        if cc_pair is None:
            raise RuntimeError(
                f"CC pair {attempt.connector_credential_pair_id} not found in database"
            )

        # A backfill can run with a partial config, so it does not list
        # every parent.
        if not attempt.is_backfill and _attempt_listed_every_parent(
            db_session, attempt
        ):
            _remove_unfilled_stub_nodes(db_session, cc_pair)

        source = cc_pair.connector.source.value
        connector_name = cc_pair.connector.name or f"cc_pair_{cc_pair.id}"
        on_index_attempt_status_change(
            tenant_id=tenant_id,
            source=source,
            cc_pair_id=cc_pair.id,
            connector_name=connector_name,
            status=attempt.status.value,
        )

        if attempt.status.is_successful() and not attempt.is_backfill:
            cc_pair.last_successful_index_time = attempt.time_updated
            if cc_pair.status in [
                ConnectorCredentialPairStatus.SCHEDULED,
                ConnectorCredentialPairStatus.INITIAL_INDEXING,
            ]:
                # User file connectors must be paused on success
                # NOTE: _run_indexing doesn't update connectors if the index attempt is the future embedding model
                cc_pair.status = ConnectorCredentialPairStatus.ACTIVE
                db_session.commit()

            mt_cloud_telemetry(
                tenant_id=tenant_id,
                distinct_id=tenant_id,
                event=MilestoneRecordType.CONNECTOR_SUCCEEDED,
            )

            on_connector_indexing_success(
                tenant_id=tenant_id,
                source=source,
                cc_pair_id=cc_pair.id,
                connector_name=connector_name,
                docs_indexed=attempt.new_docs_indexed or 0,
                success_timestamp=attempt.time_updated.timestamp(),
            )
            if attempt.new_docs_indexed:
                # A safety net for the per-batch request above.
                request_refresh_for_new_documents(tenant_id)

            if cc_pair.in_repeated_error_state:
                cc_pair.in_repeated_error_state = False

                # Clear every admin's alert so the next incident creates a
                # fresh one.
                clear_connector_alerts__no_commit(
                    db_session=db_session,
                    cc_pair_id=cc_pair.id,
                    notif_type=NotificationType.CONNECTOR_REPEATED_ERRORS,
                )

                db_session.commit()
                on_connector_error_state_change(
                    tenant_id=tenant_id,
                    source=source,
                    cc_pair_id=cc_pair.id,
                    connector_name=connector_name,
                    in_error=False,
                )

            if attempt.full_reindex_requested_at is not None:
                clear_full_reindex_request__no_commit(
                    db_session,
                    cc_pair.id,
                    served_request_at=attempt.full_reindex_requested_at,
                )
                db_session.commit()

            if attempt.prune_after_reindex_requested_at is not None:
                promote_prune_after_reindex_request__no_commit(
                    db_session,
                    cc_pair.id,
                    served_request_at=attempt.prune_after_reindex_requested_at,
                )
                db_session.commit()
                logger.info(
                    "Full re-index succeeded, prune requested: cc_pair=%s attempt=%s",
                    cc_pair.id,
                    index_attempt_id,
                )

            if attempt.status == IndexingStatus.SUCCESS:
                logger.info(
                    "Resolving indexing entity errors for attempt %s", index_attempt_id
                )
                resolve_index_attempt_entity_errors__no_commit(
                    db_session=db_session,
                    cc_pair_id=attempt.connector_credential_pair_id,
                    resolved_by_index_attempt_id=index_attempt_id,
                )
                db_session.commit()

    try:
        logger.info("Cleaning up storage after indexing completion: %s", storage)
        storage.cleanup_all_batches()
    except Exception:
        logger.exception("Failed to clean up document batches - continuing")

    # Reap any STAGING files this attempt staged but never promoted.
    # Safe to run here: indexing_completed guarantees every docprocessing
    # batch has finished, so anything still STAGING for this attempt is a
    # genuine drop (connector emitted no Document, or the Document was
    # filtered as stale by `index_doc_batch_prepare`).
    try:
        with get_session_with_current_tenant() as cleanup_session:
            cleanup_staged_files_for_attempt(
                index_attempt_id=index_attempt_id,
                db_session=cleanup_session,
            )
    except Exception:
        logger.exception(
            "Failed to run attempt-end staging cleanup; orphans will be "
            "caught by the next attempt's start-of-run sweep."
        )

    logger.info("Database coordination completed for attempt %s", index_attempt_id)


def active_indexing_attempt(
    cc_pair_id: int,
    search_settings_id: int,
    db_session: Session,
) -> bool:
    """
    Check if there's already an active indexing attempt for this CC pair + search settings.
    This prevents race conditions where multiple indexing attempts could be created.
    We check for any non-terminal status (NOT_STARTED, IN_PROGRESS).

    Returns True if there's an active indexing attempt, False otherwise.
    """
    active_indexing_attempt = has_active_index_attempt(
        db_session=db_session,
        cc_pair_id=cc_pair_id,
        search_settings_id=search_settings_id,
    )

    if active_indexing_attempt:
        task_logger.debug(
            f"active_indexing_attempt - Skipping due to active indexing attempt: "
            f"cc_pair={cc_pair_id} search_settings={search_settings_id}"
        )

    return active_indexing_attempt


class _KickoffResult(BaseModel):
    """Tracks diagnostic counts from a _kickoff_indexing_tasks run."""

    model_config = ConfigDict(strict=True)

    created: int = 0
    skipped_active: int = 0
    skipped_not_found: int = 0
    skipped_not_indexable: int = 0
    skipped_waiting_for_swap: int = 0
    failed_to_create: int = 0

    @property
    def evaluated(self) -> int:
        return (
            self.created
            + self.skipped_active
            + self.skipped_not_found
            + self.skipped_not_indexable
            + self.skipped_waiting_for_swap
            + self.failed_to_create
        )


def _dispatch_pair_waiting_attempt(
    celery_app: Celery,
    db_session: Session,
    *,
    cc_pair_id: int,
    search_settings: SearchSettings,
    redis_client: TenantRedisClient,
    tenant_id: str,
) -> bool:
    """Sends the task of the pair's attempt that waits for the capability
    checks, when they pass. False when no attempt waits or it still waits."""
    waiting = get_waiting_index_attempt(db_session, cc_pair_id, search_settings.id)
    if waiting is None:
        return False
    cc_pair = get_connector_credential_pair_from_id(
        db_session=db_session, cc_pair_id=cc_pair_id
    )
    if cc_pair is None:
        task_logger.debug(
            f"Waiting index attempt has no cc_pair: index_attempt={waiting.id} "
            f"cc_pair={cc_pair_id}"
        )
        return False
    # Most beats find the hold still in place; check it before taking the
    # creation lock. The dispatch checks it again under the lock.
    if get_first_indexing_hold(db_session, cc_pair) is not None:
        return False
    dispatched = try_dispatching_waiting_attempt(
        celery_app,
        cc_pair,
        search_settings,
        waiting.id,
        db_session,
        redis_client,
        tenant_id,
    )
    if dispatched:
        task_logger.info(
            f"Waiting index attempt dispatched: index_attempt={waiting.id} "
            f"cc_pair={cc_pair_id} search_settings={search_settings.id}"
        )
    return dispatched


def _next_ready_backfill(
    pending_backfills: list[PendingBackfill], now: datetime
) -> PendingBackfill | None:
    """The oldest request that is not in a failure backoff. A request in
    backoff does not hold back the ones after it: each backfill writes the
    same documents in any order."""
    return next(
        (
            pending
            for pending in pending_backfills
            if pending.retry_after is None or pending.retry_after <= now
        ),
        None,
    )


def _update_run_goes_first(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    search_settings: SearchSettings,
    secondary_index_building: bool,
) -> bool:
    """For a backfill of new parents: True when the pair's newest attempt is a
    backfill and an update run is due. Many new parents are backfilled as a
    series of attempts, which can take days. A due update run goes between
    two of them, so the series does not hold back the pair's new documents."""
    newest = get_recent_attempts_for_cc_pair(
        cc_pair_id=cc_pair.id,
        search_settings_id=search_settings.id,
        limit=1,
        db_session=db_session,
        ignore_backfill=False,
    )
    return bool(newest and newest[0].is_backfill) and should_index(
        cc_pair=cc_pair,
        search_settings_instance=search_settings,
        secondary_index_building=secondary_index_building,
        db_session=db_session,
    )


def _try_creating_pending_backfill(
    celery_app: Celery,
    db_session: Session,
    *,
    cc_pair: ConnectorCredentialPair,
    search_settings: SearchSettings,
    secondary_index_building: bool,
    redis_client: TenantRedisClient,
    tenant_id: str,
) -> bool:
    """Settles the pair's ended backfill attempts, then creates the attempt of
    its oldest ready backfill on the current index. The caller checked that no
    attempt is active there. A backfill of new parents waits for a due update
    run when the newest attempt is a backfill too (see
    _update_run_goes_first). A backfill also waits while the pair is not ACTIVE,
    while an indexing trigger, a prune-after-reindex or a full re-index
    request is pending (that run goes first, and a full re-index covers the
    backfill), and while a port-flow reindex builds FUTURE (see
    port_reindex_in_progress). The creation checks these again under the
    pair's row lock."""
    if not search_settings.status.is_current() or not cc_pair.pending_backfills:
        return False
    if (
        cc_pair.status != ConnectorCredentialPairStatus.ACTIVE
        or cc_pair.indexing_trigger is not None
        or cc_pair.prune_after_reindex_requested_at is not None
        or cc_pair.full_reindex_requested_at is not None
        or port_reindex_in_progress(db_session)
        or (DISABLE_INDEX_UPDATE_ON_SWAP and secondary_index_building)
    ):
        return False

    now = get_db_current_time(db_session)
    resolution = resolve_backfill_attempts__no_commit(db_session, cc_pair.id, now)
    db_session.commit()
    for pending in resolution.succeeded:
        task_logger.info(
            f"Pending backfill succeeded: index_attempt={pending.attempt_id} "
            f"cc_pair={cc_pair.id} request_id={pending.request_id}"
        )
    for released in resolution.interrupted:
        task_logger.info(
            f"Pending backfill attempt was interrupted, released: "
            f"cc_pair={cc_pair.id} request_id={released.request_id}"
        )
    for failed in resolution.failed:
        task_logger.warning(
            f"Pending backfill attempt did not succeed: cc_pair={cc_pair.id} "
            f"request_id={failed.pending.request_id} status={failed.status} "
            f"failure_count={failed.pending.failure_count} "
            f"retry_after={failed.pending.retry_after}"
        )
    if resolution.attempt_active:
        return False

    pending = _next_ready_backfill(cc_pair.pending_backfills, now)
    if pending is None:
        return False
    if pending.backfill.parent_raw_node_ids is not None and _update_run_goes_first(
        db_session, cc_pair, search_settings, secondary_index_building
    ):
        return False
    attempt_id = try_creating_pending_backfill_attempt(
        celery_app,
        cc_pair,
        search_settings,
        pending.request_id,
        db_session,
        redis_client,
        tenant_id,
    )
    if attempt_id is None:
        return False
    task_logger.info(
        f"Pending backfill queued: index_attempt={attempt_id} cc_pair={cc_pair.id} "
        f"request_id={pending.request_id} failure_count={pending.failure_count}"
    )
    return True


def _cc_pair_ids_entering_error_state(
    db_session: Session, search_settings_id: int, cc_pair_ids: list[int]
) -> list[int]:
    if not cc_pair_ids:
        return []
    recent_attempts = get_recent_attempts_by_cc_pair(
        db_session,
        cc_pair_ids,
        search_settings_id,
        limit=NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE,
    )
    return [
        cc_pair.id
        for cc_pair in get_connector_credential_pairs(
            db_session, cc_pair_ids, eager_load_connector=True
        )
        if not cc_pair.in_repeated_error_state
        and is_in_repeated_error_state(
            cc_pair=cc_pair,
            search_settings_id=search_settings_id,
            db_session=db_session,
            recent_attempts=recent_attempts.get(cc_pair.id, []),
        )
    ]


def _without_idle_cc_pairs(
    db_session: Session,
    search_settings: SearchSettings,
    cc_pair_ids: list[int],
    secondary_index_building: bool,
) -> list[int]:
    """Leaves out the pairs that ``_kickoff_indexing_tasks`` would skip as not
    due, decided on one bulk read. It reads each pair that is left again, so use
    another session here: a shared one would give it these rows back."""
    if not cc_pair_ids:
        return []
    active_ids = get_cc_pair_ids_with_active_index_attempt(
        db_session, cc_pair_ids, search_settings.id
    )
    recent_attempts = get_recent_attempts_by_cc_pair(
        db_session,
        cc_pair_ids,
        search_settings.id,
        limit=NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE,
    )
    now = get_db_current_time(db_session)
    idle_ids = {
        cc_pair.id
        for cc_pair in get_connector_credential_pairs(
            db_session, cc_pair_ids, eager_load_connector=True
        )
        if cc_pair.id not in active_ids
        and not cc_pair.pending_backfills
        and not should_index(
            cc_pair=cc_pair,
            search_settings_instance=search_settings,
            secondary_index_building=secondary_index_building,
            db_session=db_session,
            recent_attempts=recent_attempts.get(cc_pair.id, []),
            now=now,
        )
    }
    return [cc_pair_id for cc_pair_id in cc_pair_ids if cc_pair_id not in idle_ids]


def _filter_or_keep_all(bulk_filter: _BulkFilter, cc_pair_ids: list[int]) -> list[int]:
    """Runs a bulk filter in its own session. The filters only save statements:
    when one fails, the per-pair loop gets every pair, so one bad pair does not
    hold back the pairs before it."""
    try:
        with get_session_with_current_tenant() as db_session:
            return bulk_filter(db_session, cc_pair_ids)
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        task_logger.exception("Bulk filter failed, checking every pair")
        return cc_pair_ids


def _select_cc_pairs(
    bulk_filter: _BulkFilter, cc_pair_ids: list[int], full_check: bool
) -> tuple[list[int], _ReportNeeded]:
    """The pairs for the per-pair loop: the ones that the filter keeps, or all of
    them in a full check. The loop calls the returned function for each pair that
    needs it. That logs an error when the filter had left the pair out."""
    kept_ids = _filter_or_keep_all(bulk_filter, cc_pair_ids)
    if not full_check:
        return kept_ids, _ignore_needed
    left_out_ids = set(cc_pair_ids) - set(kept_ids)

    def report_needed(cc_pair_id: int, reason: str) -> None:
        # Asked again, because the pair can need the loop only since the first read.
        if cc_pair_id in left_out_ids and not _filter_or_keep_all(
            bulk_filter, [cc_pair_id]
        ):
            task_logger.error(
                f"Bulk filter left out a pair that needs work: cc_pair={cc_pair_id} "
                f"reason={reason}"
            )

    return cc_pair_ids, report_needed


def _kickoff_indexing_tasks(
    celery_app: Celery,
    db_session: Session,
    search_settings: SearchSettings,
    cc_pair_ids: list[int],
    secondary_index_building: bool,
    redis_client: TenantRedisClient,
    lock_beat: RedisLock,
    tenant_id: str,
    report_needed: _ReportNeeded = _ignore_needed,
) -> _KickoffResult:
    """Kick off indexing tasks for the given cc_pair_ids and search_settings.

    The beat first drops pairs with ``_without_idle_cc_pairs``, so a new reason
    to start a pair belongs in ``should_index``, or there too.

    Returns a _KickoffResult with diagnostic counts.
    """
    result = _KickoffResult()

    for cc_pair_id in cc_pair_ids:
        lock_beat.reacquire()

        if active_indexing_attempt(
            cc_pair_id=cc_pair_id,
            search_settings_id=search_settings.id,
            db_session=db_session,
        ):
            report_needed(cc_pair_id, "active attempt")
            # A first attempt that waits for the capability checks starts here
            # once they pass.
            if _dispatch_pair_waiting_attempt(
                celery_app,
                db_session,
                cc_pair_id=cc_pair_id,
                search_settings=search_settings,
                redis_client=redis_client,
                tenant_id=tenant_id,
            ):
                result.created += 1
            else:
                result.skipped_active += 1
            continue

        cc_pair = get_connector_credential_pair_from_id(
            db_session=db_session,
            cc_pair_id=cc_pair_id,
        )
        if not cc_pair:
            task_logger.warning(
                f"_kickoff_indexing_tasks - CC pair not found: cc_pair={cc_pair_id}"
            )
            result.skipped_not_found += 1
            continue

        if cc_pair.pending_backfills:
            report_needed(cc_pair_id, "pending backfill")

        # Before should_index: a backfill does not wait for the refresh
        # schedule, and runs on a pair with no refresh_freq.
        if _try_creating_pending_backfill(
            celery_app,
            db_session,
            cc_pair=cc_pair,
            search_settings=search_settings,
            secondary_index_building=secondary_index_building,
            redis_client=redis_client,
            tenant_id=tenant_id,
        ):
            result.created += 1
            continue

        # Heavyweight check after fetching cc pair
        if not should_index(
            cc_pair=cc_pair,
            search_settings_instance=search_settings,
            secondary_index_building=secondary_index_building,
            db_session=db_session,
        ):
            task_logger.debug(
                f"_kickoff_indexing_tasks - Not indexing cc_pair_id: {cc_pair_id} "
                f"search_settings={search_settings.id}, "
                f"secondary_index_building={secondary_index_building}"
            )
            result.skipped_not_indexable += 1
            continue

        report_needed(cc_pair_id, "due")
        task_logger.debug(
            f"_kickoff_indexing_tasks - Will index cc_pair_id: {cc_pair_id} "
            f"search_settings={search_settings.id}, "
            f"secondary_index_building={secondary_index_building}"
        )

        # A full run during a port-flow reindex adds documents FUTURE never
        # fetches. Leave the request as it is; it runs after the swap, on the
        # new index (see raise_if_port_reindex_in_progress).
        if (
            search_settings.status.is_current()
            and (
                cc_pair.indexing_trigger == IndexingMode.REINDEX
                or cc_pair.full_reindex_requested_at is not None
                or cc_pair.prune_after_reindex_requested_at is not None
            )
            and port_reindex_in_progress(db_session)
        ):
            task_logger.debug(
                f"_kickoff_indexing_tasks - Full run waits for the reindex swap: "
                f"cc_pair={cc_pair.id}"
            )
            result.skipped_waiting_for_swap += 1
            continue

        reindex = False
        # the indexing trigger is only checked and cleared with the current search settings
        if search_settings.status.is_current() and cc_pair.indexing_trigger is not None:
            if cc_pair.indexing_trigger == IndexingMode.REINDEX:
                reindex = True

            task_logger.info(
                f"_kickoff_indexing_tasks - Connector indexing manual trigger detected: "
                f"cc_pair={cc_pair.id} "
                f"search_settings={search_settings.id} "
                f"indexing_mode={cc_pair.indexing_trigger}"
            )

            mark_ccpair_with_indexing_trigger(cc_pair.id, None, db_session)

        # Until a full re-index succeeds, each run serves the pending request
        # for one, or to prune after one.
        if search_settings.status.is_current() and (
            cc_pair.prune_after_reindex_requested_at is not None
            or cc_pair.full_reindex_requested_at is not None
        ):
            reindex = True

        # using a task queue and only allowing one task per cc_pair/search_setting
        # prevents us from starving out certain attempts
        attempt_id = try_creating_docfetching_task(
            celery_app,
            cc_pair,
            search_settings,
            reindex,
            db_session,
            redis_client,
            tenant_id,
        )

        if attempt_id is not None:
            task_logger.info(
                f"Connector indexing queued: index_attempt={attempt_id} cc_pair={cc_pair.id} search_settings={search_settings.id}"
            )
            result.created += 1
            if (
                reindex
                and search_settings.status.is_current()
                and cc_pair.pending_backfills
            ):
                covered = track_backfills_covered_by_attempt__no_commit(
                    db_session, cc_pair.id, attempt_id
                )
                db_session.commit()
                task_logger.info(
                    f"Full re-index covers pending backfills: index_attempt={attempt_id} "
                    f"cc_pair={cc_pair.id} covered={covered}"
                )
        else:
            task_logger.error(
                f"Failed to create indexing task: cc_pair={cc_pair.id} search_settings={search_settings.id}"
            )
            result.failed_to_create += 1

    return result


def fail_inconsistent_index_attempts(db_session: Session, lock_beat: RedisLock) -> None:
    """Fails active attempts without a Celery task. A first attempt that waits
    for the capability checks has no task by design, so it is left alone."""
    for attempt in get_active_index_attempts_without_task(db_session):
        lock_beat.reacquire()

        fresh_attempt = get_index_attempt(db_session, attempt.id)
        if (
            not fresh_attempt
            or fresh_attempt.celery_task_id
            or fresh_attempt.status.is_terminal()
        ):
            continue
        # A backfill is always created with its task, so it never waits.
        if (
            fresh_attempt.status == IndexingStatus.NOT_STARTED
            and not fresh_attempt.is_backfill
            and not cc_pair_has_dispatched_index_attempts(
                db_session, fresh_attempt.connector_credential_pair_id
            )
        ):
            continue

        failure_reason = (
            f"Inconsistent index attempt found - active status without Celery task: "
            f"index_attempt={attempt.id} "
            f"cc_pair={attempt.connector_credential_pair_id} "
            f"search_settings={attempt.search_settings_id}"
        )
        task_logger.error(failure_reason)
        mark_attempt_failed(attempt.id, db_session, failure_reason=failure_reason)


def _report_error_state(cc_pair: ConnectorCredentialPair, tenant_id: str) -> None:
    on_connector_error_state_change(
        tenant_id=tenant_id,
        source=cc_pair.connector.source.value,
        cc_pair_id=cc_pair.id,
        connector_name=cc_pair.connector.name or f"cc_pair_{cc_pair.id}",
        in_error=cc_pair.in_repeated_error_state,
    )


def heal_resolved_repeated_error_states(db_session: Session, tenant_id: str) -> None:
    """Clears the flag and alert of every flagged pair, paused ones included, whose
    latest failure is resolved."""
    flagged_pairs = {
        cc_pair.id: cc_pair
        for cc_pair in get_cc_pairs_in_repeated_error_state(db_session)
    }
    for cc_pair_id in clear_resolved_repeated_error_states__no_commit(
        db_session, set(flagged_pairs)
    ):
        cc_pair = flagged_pairs[cc_pair_id]
        on_connector_error_state_change(
            tenant_id=tenant_id,
            source=cc_pair.connector.source.value,
            cc_pair_id=cc_pair_id,
            connector_name=cc_pair.connector.name or f"cc_pair_{cc_pair_id}",
            in_error=False,
        )
    db_session.commit()


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_INDEXING,
    soft_time_limit=300,
    bind=True,
)
def check_for_indexing(self: Task, *, tenant_id: str) -> int | None:
    """a lightweight task used to kick off the pipeline of indexing tasks.
    Occcasionally does some validation of existing state to clear up error conditions.

    This task is the entrypoint for the full "indexing pipeline", which is composed
    of two tasks: "docfetching" and "docprocessing". More details in
    the docfetching task (OnyxCeleryTask.CONNECTOR_DOC_FETCHING_TASK).

    For cc pairs that should be indexed (see should_index()), this task
    calls try_creating_docfetching_task, which creates a docfetching task.
    All the logic for determining what state the indexing pipeline is in
    w.r.t previous failed attempt, checkpointing, etc is handled in the docfetching task.
    """

    from onyx.natural_language_processing.search_nlp_models import (
        EmbeddingModel,
        warm_up_bi_encoder,
    )

    time_start = time.monotonic()
    task_logger.warning("check_for_indexing - Starting")

    tasks_created = 0
    primary_result = _KickoffResult()
    secondary_result: _KickoffResult | None = None
    locked = False
    redis_client = get_redis_client()
    redis_client_replica = get_redis_replica_client()

    # we need to use celery's redis client to access its redis data
    # (which lives on a different db number)
    # redis_client_celery: Redis = self.app.broker_connection().channel().client

    lock_beat: RedisLock = redis_client.lock(
        OnyxRedisLocks.CHECK_INDEXING_BEAT_LOCK,
        timeout=CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    )

    # these tasks should never overlap
    if not lock_beat.acquire(blocking=False):
        return None

    try:
        locked = True

        if not redis_client.exists(OnyxRedisSignals.BLOCK_BUILD_FENCE_LOOKUP_TABLE):
            for key_bytes in redis_client_replica.scan_iter(
                count=SCAN_ITER_COUNT_DEFAULT
            ):
                if is_fence(key_bytes) and not redis_client.sismember(
                    OnyxRedisConstants.ACTIVE_FENCES, key_bytes
                ):
                    logger.warning("Adding %s to the lookup table.", key_bytes)
                    redis_client.sadd(OnyxRedisConstants.ACTIVE_FENCES, key_bytes)

            redis_client.set(
                OnyxRedisSignals.BLOCK_BUILD_FENCE_LOOKUP_TABLE,
                1,
                ex=OnyxRuntime.get_build_fence_lookup_table_interval(),
            )

        with get_session_with_current_tenant() as db_session:
            old_search_settings = check_and_perform_index_swap(db_session=db_session)
            current_search_settings = get_current_search_settings(db_session)
            # So that the first time users aren't surprised by really slow speed of first
            # batch of documents indexed
            if current_search_settings.provider_type is None and not MULTI_TENANT:
                if old_search_settings:
                    embedding_model = EmbeddingModel.from_db_model(
                        search_settings=current_search_settings,
                        server_host=INDEXING_MODEL_SERVER_HOST,
                        server_port=INDEXING_MODEL_SERVER_PORT,
                    )

                    # only warm up if search settings were changed
                    warm_up_bi_encoder(
                        embedding_model=embedding_model,
                    )

        # gather search settings and indexable cc_pair_ids
        # indexable CC pairs include everything for future model and only active cc pairs for current model
        lock_beat.reacquire()
        with get_session_with_current_tenant() as db_session:
            standard_cc_pair_ids = (
                fetch_indexable_standard_connector_credential_pair_ids(
                    db_session, active_cc_pairs_only=True
                )
            )

            primary_cc_pair_ids = standard_cc_pair_ids

            secondary_cc_pair_ids: list[int] = []
            secondary_search_settings = get_secondary_search_settings(db_session)
            if secondary_search_settings:
                include_paused = (
                    secondary_search_settings.switchover_type
                    != SwitchoverType.ACTIVE_ONLY
                )
                standard_cc_pair_ids = (
                    fetch_indexable_standard_connector_credential_pair_ids(
                        db_session, active_cc_pairs_only=not include_paused
                    )
                )

                secondary_cc_pair_ids = standard_cc_pair_ids

        full_check = not redis_client.exists(OnyxRedisSignals.BLOCK_FULL_INDEXING_CHECK)

        lock_beat.reacquire()
        failing_cc_pair_ids, report_failing = _select_cc_pairs(
            lambda db_session, cc_pair_ids: _cc_pair_ids_entering_error_state(
                db_session, current_search_settings.id, cc_pair_ids
            ),
            primary_cc_pair_ids,
            full_check,
        )

        with get_session_with_current_tenant() as db_session:
            for cc_pair_id in failing_cc_pair_ids:
                lock_beat.reacquire()

                cc_pair = get_connector_credential_pair_from_id(
                    db_session=db_session,
                    cc_pair_id=cc_pair_id,
                )

                # if already in repeated error state, don't do anything
                # this is important so that we don't keep pausing the connector
                # immediately upon a user un-pausing it to manually re-trigger and
                # recover.
                if (
                    cc_pair
                    and not cc_pair.in_repeated_error_state
                    and is_in_repeated_error_state(
                        cc_pair=cc_pair,
                        search_settings_id=current_search_settings.id,
                        db_session=db_session,
                    )
                ):
                    report_failing(cc_pair_id, "repeated error state")
                    connector_name = (
                        cc_pair.name
                        or cc_pair.connector.name
                        or f"CC pair {cc_pair.id}"
                    )
                    source = cc_pair.connector.source.value
                    alert_title, alert_description = repeated_error_alert(
                        connector_name,
                        source,
                        failures_before_repeated_error_state(cc_pair.connector),
                    )
                    # The alert goes first, so a resolve racing this beat deletes it.
                    notify_admins_of_connector_alert(
                        db_session=db_session,
                        cc_pair_id=cc_pair.id,
                        notif_type=NotificationType.CONNECTOR_REPEATED_ERRORS,
                        title=alert_title,
                        description=alert_description,
                    )
                    set_cc_pair_repeated_error_state(
                        db_session=db_session,
                        cc_pair_id=cc_pair_id,
                        in_repeated_error_state=True,
                    )

                    task_logger.error(
                        f"Connector entered repeated error state: "
                        f"cc_pair={cc_pair.id} "
                        f"connector={cc_pair.connector.name} "
                        f"source={source}"
                    )
                    # When entering repeated error state, also pause the connector
                    # to prevent continued indexing retry attempts burning through embedding credits.
                    # NOTE: only for Cloud, since most self-hosted users use self-hosted embedding
                    # models. Also, they are more prone to repeated failures -> eventual success.
                    if MULTI_TENANT:
                        update_connector_credential_pair_from_id(
                            db_session=db_session,
                            cc_pair_id=cc_pair.id,
                            status=ConnectorCredentialPairStatus.PAUSED,
                        )

                if cc_pair is not None:
                    _report_error_state(cc_pair, tenant_id)

            # A resolve in the API also clears the flag, so the gauge follows the row.
            reported_ids = {
                *primary_cc_pair_ids,
                *fetch_indexable_standard_connector_credential_pair_ids(
                    db_session, active_cc_pairs_only=False
                ),
            }
            if reported_ids:
                for cc_pair in get_connector_credential_pairs(
                    db_session, list(reported_ids), eager_load_connector=True
                ):
                    _report_error_state(cc_pair, tenant_id)

            heal_resolved_repeated_error_states(db_session, tenant_id)

        lock_beat.reacquire()
        primary_due_ids, report_primary = _select_cc_pairs(
            lambda db_session, cc_pair_ids: _without_idle_cc_pairs(
                db_session,
                current_search_settings,
                cc_pair_ids,
                secondary_index_building=secondary_search_settings is not None,
            ),
            primary_cc_pair_ids,
            full_check,
        )

        with get_session_with_current_tenant() as db_session:
            # Primary first
            primary_result = _kickoff_indexing_tasks(
                celery_app=self.app,
                db_session=db_session,
                search_settings=current_search_settings,
                cc_pair_ids=primary_due_ids,
                secondary_index_building=secondary_search_settings is not None,
                redis_client=redis_client,
                lock_beat=lock_beat,
                tenant_id=tenant_id,
                report_needed=report_primary,
            )
            primary_result.skipped_not_indexable += len(primary_cc_pair_ids) - len(
                primary_due_ids
            )
            tasks_created += primary_result.created

        # Secondary indexing (only if secondary search settings exist and switchover_type is not INSTANT)
        if (
            secondary_search_settings
            and secondary_search_settings.switchover_type != SwitchoverType.INSTANT
            and secondary_cc_pair_ids
        ):
            # After the primary kickoff, so a failure here cannot hold it back.
            lock_beat.reacquire()
            secondary_due_ids, report_secondary = _select_cc_pairs(
                lambda db_session, cc_pair_ids: _without_idle_cc_pairs(
                    db_session,
                    secondary_search_settings,
                    cc_pair_ids,
                    secondary_index_building=True,
                ),
                secondary_cc_pair_ids,
                full_check,
            )
            with get_session_with_current_tenant() as db_session:
                secondary_result = _kickoff_indexing_tasks(
                    celery_app=self.app,
                    db_session=db_session,
                    search_settings=secondary_search_settings,
                    cc_pair_ids=secondary_due_ids,
                    secondary_index_building=True,
                    redis_client=redis_client,
                    lock_beat=lock_beat,
                    tenant_id=tenant_id,
                    report_needed=report_secondary,
                )
            secondary_result.skipped_not_indexable += len(secondary_cc_pair_ids) - len(
                secondary_due_ids
            )
            tasks_created += secondary_result.created
        elif (
            secondary_search_settings
            and secondary_search_settings.switchover_type == SwitchoverType.INSTANT
        ):
            task_logger.info(
                f"Skipping secondary indexing: switchover_type=INSTANT for search_settings={secondary_search_settings.id}"
            )

        if full_check:
            redis_client.set(
                OnyxRedisSignals.BLOCK_FULL_INDEXING_CHECK,
                1,
                ex=FULL_INDEXING_CHECK_INTERVAL_SECONDS,
            )

        # Tenant-work-gating hook: refresh membership only when indexing
        # actually dispatched at least one docfetching task. `_kickoff_indexing_tasks`
        # internally calls `should_index()` to decide per-cc_pair; using
        # `tasks_created > 0` here gives us a "real work was done" signal
        # rather than just "tenant has a cc_pair somewhere."
        if tasks_created > 0:
            maybe_mark_tenant_active(tenant_id, caller="check_for_indexing")

        # 2/3: VALIDATE
        # Check for inconsistent index attempts - active attempts without task IDs
        # This can happen if attempt creation fails partway through
        lock_beat.reacquire()
        with get_session_with_current_tenant() as db_session:
            fail_inconsistent_index_attempts(db_session, lock_beat)

        lock_beat.reacquire()
        if not redis_client.exists(OnyxRedisSignals.BLOCK_VALIDATE_INDEXING_FENCES):
            # Check for orphaned index attempts that have Celery task IDs but no actual running tasks
            # This can happen if workers crash or tasks are terminated unexpectedly
            # We reuse the same Redis signal name for backwards compatibility
            try:
                validate_active_indexing_attempts(lock_beat)
            except Exception:
                task_logger.exception(
                    "Exception while validating active indexing attempts"
                )

            redis_client.set(
                OnyxRedisSignals.BLOCK_VALIDATE_INDEXING_FENCES,
                1,
                ex=_get_fence_validation_block_expiration(),
            )

        lock_beat.reacquire()
        with get_session_with_current_tenant() as db_session:
            active_attempts = get_active_index_attempts(db_session)

            for attempt in active_attempts:
                try:
                    monitor_indexing_attempt_progress(attempt, tenant_id, db_session)
                except Exception:
                    task_logger.exception(f"Error monitoring attempt {attempt.id}")

                lock_beat.reacquire()

    except SoftTimeLimitExceeded:
        task_logger.info(
            "Soft time limit exceeded, task is being terminated gracefully."
        )
    except Exception:
        task_logger.exception("Unexpected exception during indexing check")
    finally:
        if locked:
            if lock_beat.owned():
                lock_beat.release()
            else:
                task_logger.error(
                    f"check_for_indexing - Lock not owned on completion: tenant={tenant_id}"
                )
                redis_lock_dump(lock_beat, redis_client)

    time_elapsed = time.monotonic() - time_start
    task_logger.info(
        f"check_for_indexing finished: "
        f"elapsed={time_elapsed:.2f}s "
        f"primary=[evaluated={primary_result.evaluated} "
        f"created={primary_result.created} "
        f"skipped_active={primary_result.skipped_active} "
        f"skipped_not_found={primary_result.skipped_not_found} "
        f"skipped_not_indexable={primary_result.skipped_not_indexable} "
        f"skipped_waiting_for_swap={primary_result.skipped_waiting_for_swap} "
        f"failed={primary_result.failed_to_create}]"
        + (
            f" secondary=[evaluated={secondary_result.evaluated} "
            f"created={secondary_result.created} "
            f"skipped_active={secondary_result.skipped_active} "
            f"skipped_not_found={secondary_result.skipped_not_found} "
            f"skipped_not_indexable={secondary_result.skipped_not_indexable} "
            f"failed={secondary_result.failed_to_create}]"
            if secondary_result
            else ""
        )
    )
    return tasks_created


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_CHECKPOINT_CLEANUP,
    soft_time_limit=300,
    bind=True,
)
def check_for_checkpoint_cleanup(self: Task, *, tenant_id: str) -> None:
    """Clean up old checkpoints that are older than 7 days."""
    locked = False
    redis_client = get_redis_client(tenant_id=tenant_id)
    lock: RedisLock = redis_client.lock(
        OnyxRedisLocks.CHECK_CHECKPOINT_CLEANUP_BEAT_LOCK,
        timeout=CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    )

    # these tasks should never overlap
    if not lock.acquire(blocking=False):
        return None

    try:
        locked = True
        with get_session_with_current_tenant() as db_session:
            old_attempts = get_index_attempts_with_old_checkpoints(db_session)
            for attempt in old_attempts:
                task_logger.info(
                    f"Cleaning up checkpoint for index attempt {attempt.id}"
                )
                self.app.send_task(
                    OnyxCeleryTask.CLEANUP_CHECKPOINT,
                    kwargs={
                        "index_attempt_id": attempt.id,
                        "tenant_id": tenant_id,
                    },
                    queue=OnyxCeleryQueues.CHECKPOINT_CLEANUP,
                    priority=OnyxCeleryPriority.MEDIUM,
                    expires=CELERY_CHECKPOINT_CLEANUP_TASK_EXPIRES,
                )
    except Exception:
        task_logger.exception("Unexpected exception during checkpoint cleanup")
        return None
    finally:
        if locked:
            if lock.owned():
                lock.release()
            else:
                task_logger.error(
                    f"check_for_checkpoint_cleanup - Lock not owned on completion: tenant={tenant_id}"
                )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CLEANUP_CHECKPOINT,
    bind=True,
)
def cleanup_checkpoint_task(
    self: Task,  # noqa: ARG001
    *,
    index_attempt_id: int,
    tenant_id: str | None,
) -> None:
    """Clean up a checkpoint for a given index attempt"""

    start = time.monotonic()

    try:
        with get_session_with_current_tenant() as db_session:
            cleanup_checkpoint(db_session, index_attempt_id)
    finally:
        elapsed = time.monotonic() - start

        task_logger.info(
            f"cleanup_checkpoint_task completed: tenant_id={tenant_id} index_attempt_id={index_attempt_id} elapsed={elapsed:.2f}"
        )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_INDEX_ATTEMPT_CLEANUP,
    soft_time_limit=300,
    bind=True,
)
def check_for_index_attempt_cleanup(self: Task, *, tenant_id: str) -> None:
    """Clean up old index attempts that are older than 7 days."""
    locked = False
    redis_client = get_redis_client(tenant_id=tenant_id)
    lock: RedisLock = redis_client.lock(
        OnyxRedisLocks.CHECK_INDEX_ATTEMPT_CLEANUP_BEAT_LOCK,
        timeout=CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    )

    # these tasks should never overlap
    if not lock.acquire(blocking=False):
        task_logger.info(
            f"check_for_index_attempt_cleanup - Lock not acquired: tenant={tenant_id}"
        )
        return None

    try:
        locked = True
        batch_size = INDEX_ATTEMPT_BATCH_SIZE
        with get_session_with_current_tenant() as db_session:
            old_attempt_ids = get_old_index_attempt_ids(db_session)
            # We need to batch this because during the initial run, the system might have a large number
            # of index attempts since they were never deleted. After that, the number will be
            # significantly lower.
            if len(old_attempt_ids) == 0:
                task_logger.info(
                    "check_for_index_attempt_cleanup - No index attempts to cleanup"
                )
                return

            for i in range(0, len(old_attempt_ids), batch_size):
                batch = old_attempt_ids[i : i + batch_size]
                task_logger.info(
                    f"check_for_index_attempt_cleanup - Cleaning up index attempts {len(batch)}"
                )
                self.app.send_task(
                    OnyxCeleryTask.CLEANUP_INDEX_ATTEMPT,
                    kwargs={
                        "index_attempt_ids": batch,
                        "tenant_id": tenant_id,
                    },
                    queue=OnyxCeleryQueues.INDEX_ATTEMPT_CLEANUP,
                    priority=OnyxCeleryPriority.MEDIUM,
                    expires=CELERY_INDEX_ATTEMPT_CLEANUP_TASK_EXPIRES,
                )
    except Exception:
        task_logger.exception("Unexpected exception during index attempt cleanup check")
        return None
    finally:
        if locked:
            if lock.owned():
                lock.release()
            else:
                task_logger.error(
                    f"check_for_index_attempt_cleanup - Lock not owned on completion: tenant={tenant_id}"
                )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CLEANUP_INDEX_ATTEMPT,
    bind=True,
)
def cleanup_index_attempt_task(
    self: Task,  # noqa: ARG001
    *,
    index_attempt_ids: list[int],
    tenant_id: str,
) -> None:
    """Clean up an index attempt"""
    start = time.monotonic()

    try:
        with get_session_with_current_tenant() as db_session:
            cleanup_index_attempts(db_session, index_attempt_ids)

    finally:
        elapsed = time.monotonic() - start

        task_logger.info(
            f"cleanup_index_attempt_task completed: tenant_id={tenant_id} "
            f"index_attempt_ids={index_attempt_ids} "
            f"elapsed={elapsed:.2f}"
        )


def _check_failure_threshold(
    total_failures: int,
    document_count: int,
    batch_num: int,
    last_failure: ConnectorFailure | None,
) -> None:
    """Check if we've hit the failure threshold and raise an appropriate exception if so.

    We consider the threshold hit if:
    1. We have more than 3 failures AND
    2. Failures account for more than 10% of processed documents
    """
    # Persistent indexing: never abort on failure volume.
    if PERSISTENT_INDEXING:
        return

    failure_ratio = total_failures / (document_count or 1)

    FAILURE_THRESHOLD = 3
    FAILURE_RATIO_THRESHOLD = 0.1
    if total_failures > FAILURE_THRESHOLD and failure_ratio > FAILURE_RATIO_THRESHOLD:
        logger.error(
            "Connector run failed with '%s' errors after '%s' batches.",
            total_failures,
            batch_num,
        )
        if last_failure and last_failure.exception:
            raise last_failure.exception from last_failure.exception

        raise RuntimeError(
            f"Connector run encountered too many errors, aborting. Last error: {last_failure}"
        )


# Acknowledged on receipt, like docfetching. With acks_late, the broker
# redelivers a batch that runs past visibility_timeout while the first worker is
# still processing it, and the duplicate completion can count one batch twice and
# end the attempt early. A batch lost to a worker crash keeps its file in batch
# storage: the heartbeat check fails the attempt and the next attempt re-issues it.
@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.DOCPROCESSING_TASK,
    bind=True,
    acks_late=False,
)
def docprocessing_task(
    self: Task,  # noqa: ARG001
    index_attempt_id: int,
    cc_pair_id: int,
    tenant_id: str,
    batch_num: int,
    enqueue_time_ms: int | None = None,
    is_backfill: bool = False,
) -> None:
    """Process a batch of documents through the indexing pipeline.

    This task retrieves documents from storage and processes them through
    the indexing pipeline (embedding + vector store indexing).

    ``enqueue_time_ms`` is the wall-clock millisecond timestamp at which
    docfetching enqueued this task. Used to compute the QUEUE_WAIT stage
    metric. Optional + defaults to None so in-flight tasks queued by an older
    docfetching deployment continue to work across rolling deploys.

    ``is_backfill`` selects the backfill batch storage. It defaults to False
    for the same reason.
    """
    heartbeat_thread, stop_event = start_heartbeat(index_attempt_id)
    try:
        # Cannot use the TaskSingleton approach here because the worker is multithreaded
        token = INDEX_ATTEMPT_INFO_CONTEXTVAR.set((cc_pair_id, index_attempt_id))
        _docprocessing_task(
            index_attempt_id,
            cc_pair_id,
            tenant_id,
            batch_num,
            enqueue_time_ms,
            is_backfill=is_backfill,
        )
    finally:
        stop_heartbeat(heartbeat_thread, stop_event)  # Stop heartbeat before exiting
        INDEX_ATTEMPT_INFO_CONTEXTVAR.reset(token)


def _check_chunk_usage_limit(tenant_id: str) -> None:
    """Check if chunk indexing usage limit has been exceeded.

    Raises OnyxError (RATE_LIMITED) if the limit is exceeded. Its detail is the
    sentence the admin reads on the failed run.
    """
    if not USAGE_LIMITS_ENABLED:
        return

    from onyx.db.usage import UsageType
    from onyx.server.usage_limits import check_usage_and_raise

    with get_session_with_current_tenant() as db_session:
        check_usage_and_raise(
            db_session=db_session,
            usage_type=UsageType.CHUNKS_INDEXED,
            tenant_id=tenant_id,
            pending_amount=0,  # Just check current usage
        )


def _record_docprocessing_failure_persistent(
    *,
    exc: BaseException,
    index_attempt_id: int,
    cc_pair_id: int,
    tenant_id: str,
    batch_num: int,
    documents: list[Document] | None,
) -> None:
    """Catch-all recovery for `_docprocessing_task` under PERSISTENT_INDEXING.

    Records per-doc `DocumentFailure`s (when `documents` was loaded) or a single
    `EntityFailure` (when the batch never made it past load), then marks the
    batch complete with zero counts so `check_indexing_completion` can resolve
    the attempt as `COMPLETED_WITH_ERRORS`.

    Every step is wrapped so a follow-on error here does not re-raise out of
    the Celery task — we have already swallowed the original exception."""
    from onyx.indexing.persistent_indexing import (
        build_generic_connector_failure,
        record_generic_failure,
    )

    task_logger.info(
        "PERSISTENT_INDEXING enabled; recording docprocessing failure for "
        "attempt=%s batch=%s",
        index_attempt_id,
        batch_num,
    )

    # Source lookup is best-effort; only used for Sentry tagging.
    source: DocumentSource = DocumentSource.NOT_APPLICABLE
    try:
        with get_session_with_current_tenant() as db_session:
            cc_pair = get_connector_credential_pair_from_id(
                db_session, cc_pair_id, eager_load_connector=True
            )
            if cc_pair is not None:
                source = cc_pair.connector.source
    except Exception:
        task_logger.exception(
            "Failed to look up source for cc_pair %s during persistent indexing "
            "recovery; falling back to NOT_APPLICABLE",
            cc_pair_id,
        )

    if documents:
        for doc in documents:
            record_generic_failure(
                index_attempt_id=index_attempt_id,
                cc_pair_id=cc_pair_id,
                source=source,
                tenant_id=tenant_id,
                failure=build_generic_connector_failure(exc=exc, document=doc),
            )
    else:
        record_generic_failure(
            index_attempt_id=index_attempt_id,
            cc_pair_id=cc_pair_id,
            source=source,
            tenant_id=tenant_id,
            failure=build_generic_connector_failure(
                exc=exc,
                entity_id=(
                    f"docprocessing:attempt_{index_attempt_id}:batch_{batch_num}"
                ),
            ),
        )

    # Mark the batch complete with zero counts so check_indexing_completion
    # doesn't wait forever for this batch. Best-effort: if the DB write fails
    # we still return cleanly.
    try:
        with get_session_with_current_tenant() as db_session:
            IndexingCoordination.update_batch_completion_and_docs(
                db_session=db_session,
                index_attempt_id=index_attempt_id,
                total_docs_indexed=0,
                new_docs_indexed=0,
                total_chunks=0,
            )
    except Exception:
        task_logger.exception(
            "Failed to mark batch %s complete during persistent indexing "
            "recovery for attempt %s",
            batch_num,
            index_attempt_id,
        )


def _docprocessing_task(
    index_attempt_id: int,
    cc_pair_id: int,
    tenant_id: str,
    batch_num: int,
    enqueue_time_ms: int | None = None,
    *,
    is_backfill: bool = False,
) -> None:
    start_time = time.monotonic()

    if tenant_id:
        CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)

    # Record queue wait latency before any other instrumented work. Tenant
    # context must be set first so the metric write lands in the correct
    # schema. If ``enqueue_time_ms`` is missing (older docfetching
    # deployment during a rolling deploy), skip silently.
    if enqueue_time_ms is not None:
        queue_wait_ms = max(0, int(time.time() * 1000) - enqueue_time_ms)
        safe_record_single_event(
            IndexAttemptStage.QUEUE_WAIT, index_attempt_id, queue_wait_ms
        )

    # ``setup_start`` anchors DOCPROCESSING_SETUP. ``batch_load_ms`` is
    # subtracted at the end of setup so DOCPROCESSING_SETUP only reflects
    # genuine setup overhead (and not the document-load cost, which is
    # captured separately as BATCH_LOAD).
    setup_start = time.monotonic()

    # Check if chunk indexing usage limit has been exceeded before processing.
    # check_usage_and_raise raises OnyxError; hitting a trial/paid usage limit
    # is an expected user-facing condition (not an actionable error), so we
    # mark the attempt failed and return cleanly instead of raising (which
    # would ship ONYX-BACKEND-H6ED to Sentry on every queued batch of an
    # over-limit tenant).
    if USAGE_LIMITS_ENABLED:
        try:
            _check_chunk_usage_limit(tenant_id)
        except OnyxError as e:
            task_logger.warning(
                f"Chunk indexing usage limit exceeded for tenant {tenant_id}: {e.detail}"
            )
            with get_session_with_current_tenant() as db_session:
                from onyx.db.index_attempt import mark_attempt_failed

                mark_attempt_failed(
                    index_attempt_id=index_attempt_id,
                    db_session=db_session,
                    failure_reason=e.detail,
                )
            return

    task_logger.info(
        f"Processing document batch: attempt={index_attempt_id} batch_num={batch_num} "
    )

    redis_connector = RedisConnector(tenant_id, cc_pair_id)

    per_batch_lock: RedisLock | None = None

    # Hoisted so the except block can safely reference it under
    # PERSISTENT_INDEXING when the failure happens mid-try.
    documents: list[Document] | None = None

    try:
        # Inside the try so a failed first-use import still marks the attempt failed.
        from onyx.document_index.factory import get_default_document_index
        from onyx.indexing.adapters.document_indexing_adapter import (
            DocumentIndexingBatchAdapter,
        )
        from onyx.indexing.embedder import DefaultIndexingEmbedder
        from onyx.indexing.indexing_pipeline import run_indexing_pipeline

        # FIX: Monitor memory before loading documents to track problematic batches
        emit_process_memory(
            os.getpid(),
            "docprocessing",
            {
                "phase": "before_load",
                "tenant_id": tenant_id,
                "cc_pair_id": cc_pair_id,
                "index_attempt_id": index_attempt_id,
                "batch_num": batch_num,
            },
        )

        storage = get_document_batch_storage(
            cc_pair_id, index_attempt_id, is_backfill=is_backfill
        )

        # Retrieve documents from storage. Time recorded as BATCH_LOAD; we
        # also keep the millisecond delta so DOCPROCESSING_SETUP can subtract
        # it to avoid double-counting.
        batch_load_start = time.monotonic()
        documents = storage.get_batch(batch_num)
        batch_load_ms = max(0, int((time.monotonic() - batch_load_start) * 1000))
        safe_record_single_event(
            IndexAttemptStage.BATCH_LOAD, index_attempt_id, batch_load_ms
        )
        if documents is not None and not documents:
            # The conversion stage stores a batch that gave no document, so a
            # stopped worker loses no batch. Count it complete. The count
            # comes first, as for a batch with documents: the stored batch is
            # the durable record until the count commits, so a stop before
            # the count leaves it to be sent again. A delete error after the
            # count must not count the batch again, so it is only logged; the
            # attempt's cleanup removes the batch.
            with get_session_with_current_tenant() as db_session:
                IndexingCoordination.update_batch_completion_and_docs(
                    db_session=db_session,
                    index_attempt_id=index_attempt_id,
                    total_docs_indexed=0,
                    new_docs_indexed=0,
                    total_chunks=0,
                )
            try:
                storage.delete_batch_by_num(batch_num)
            except Exception:
                task_logger.warning(
                    "Could not delete the empty batch %s of attempt %s",
                    batch_num,
                    index_attempt_id,
                    exc_info=True,
                )
            return
        if not documents:
            task_logger.error(f"No documents found for batch {batch_num}")
            return

        # FIX: Monitor memory after loading documents
        emit_process_memory(
            os.getpid(),
            "docprocessing",
            {
                "phase": "after_load",
                "tenant_id": tenant_id,
                "cc_pair_id": cc_pair_id,
                "index_attempt_id": index_attempt_id,
                "batch_num": batch_num,
                "doc_count": len(documents),
            },
        )

        # Phase 1: fast DB reads to set up the pipeline. Session closes before
        # the slow embedding + document index work begins, returning the connection
        # to the pool.
        with get_session_with_current_tenant() as db_session:
            # matches parts of _run_indexing
            index_attempt = get_index_attempt(
                db_session,
                index_attempt_id,
                eager_load_cc_pair=True,
                eager_load_search_settings=True,
            )
            if not index_attempt:
                raise RuntimeError(f"Index attempt {index_attempt_id} not found")

            if index_attempt.search_settings is None:
                raise ValueError("Search settings must be set for indexing")

            if (
                index_attempt.celery_task_id is None
                or index_attempt.status.is_terminal()
            ):
                raise RuntimeError(
                    f"Index attempt {index_attempt_id} is not running, status {index_attempt.status}"
                )

            callback = IndexingCallback(
                redis_connector,
            )
            # TODO: right now this is the only thing the callback is used for,
            # probably there is a simpler way to handle pausing
            if callback.should_stop():
                raise RuntimeError("Docprocessing cancelled by connector pausing")

            embedding_model = DefaultIndexingEmbedder.from_db_search_settings(
                search_settings=index_attempt.search_settings,
                callback=callback,
            )

            document_index = get_default_document_index(
                index_attempt.search_settings,
                None,
            )

            index_attempt_metadata = IndexAttemptMetadata(
                attempt_id=index_attempt_id,
                connector_id=index_attempt.connector_credential_pair.connector.id,
                credential_id=index_attempt.connector_credential_pair.credential.id,
                request_id=make_randomized_onyx_request_id("DIP"),
                structured_id=f"{tenant_id}:{cc_pair_id}:{index_attempt_id}:{batch_num}",
                batch_num=batch_num,
            )

            # Capture primitives needed after session close
            connector_source: str = (
                index_attempt.connector_credential_pair.connector.source.value
            )
            claimed_doc_ids = get_document_ids_claimed_by_other_sources(
                db_session=db_session,
                document_ids=[document.id for document in documents],
                connector_id=index_attempt_metadata.connector_id,
                credential_id=index_attempt_metadata.credential_id,
                source=index_attempt.connector_credential_pair.connector.source,
            )
            search_settings_id: int = index_attempt.search_settings.id
            from_beginning: bool = index_attempt.from_beginning
            # FUTURE build: skip the PRESENT-only content_hash dedup so the two
            # indices don't suppress each other's writes.
            index_to_secondary: bool = index_attempt.search_settings.status.is_future()

        # Session is now closed; no connection held during embedding.

        task_logger.info(
            f"Processing {len(documents)} documents through indexing pipeline: "
            f"cc_pair_id={cc_pair_id}, source={connector_source}, "
            f"batch_num={batch_num}"
        )

        adapter = DocumentIndexingBatchAdapter(
            connector_id=index_attempt_metadata.connector_id,
            credential_id=index_attempt_metadata.credential_id,
            tenant_id=tenant_id,
            index_attempt_metadata=index_attempt_metadata,
        )

        # Setup is complete. Record DOCPROCESSING_SETUP (everything from the
        # top of the task minus BATCH_LOAD, which is tracked separately).
        # BATCH_TOTAL starts immediately after; it spans run_indexing_pipeline
        # plus all post-indexing bookkeeping in this try block.
        setup_total_ms = max(0, int((time.monotonic() - setup_start) * 1000))
        docprocessing_setup_ms = max(0, setup_total_ms - batch_load_ms)
        safe_record_single_event(
            IndexAttemptStage.DOCPROCESSING_SETUP,
            index_attempt_id,
            docprocessing_setup_ms,
        )
        batch_total_start = time.monotonic()

        index_pipeline_result = run_indexing_pipeline(
            embedder=embedding_model,
            document_index=document_index,
            ignore_time_skip=True,  # Documents are already filtered during extraction
            index_to_secondary=index_to_secondary,
            tenant_id=tenant_id,
            document_batch=[
                document for document in documents if document.id not in claimed_doc_ids
            ],
            adapter=adapter,
            from_beginning=from_beginning,
            skip_spreadsheet_content=SKIP_SPREADSHEET_CONTENT,
            written_search_settings_id=search_settings_id,
        )
        # Indexing these would rewrite another source's document and widen its ACL.
        index_pipeline_result.failures.extend(
            ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=document.id,
                    document_link=(
                        document.sections[0].link if document.sections else None
                    ),
                ),
                failure_message=(
                    f"Document id {document.id!r} is already indexed by a "
                    "connector of another source"
                ),
            )
            for document in documents
            if document.id in claimed_doc_ids
        )

        # Track chunk indexing usage for cloud usage limits
        if USAGE_LIMITS_ENABLED and index_pipeline_result.total_chunks > 0:
            try:
                from onyx.db.usage import UsageType
                from onyx.server.usage_limits import record_usage

                with get_session_with_current_tenant() as usage_db_session:
                    record_usage(
                        db_session=usage_db_session,
                        usage_type=UsageType.CHUNKS_INDEXED,
                        amount=index_pipeline_result.total_chunks,
                        tenant_id=tenant_id,
                    )
                    usage_db_session.commit()
            except Exception as e:
                # Log but don't fail indexing if usage tracking fails
                task_logger.warning(f"Failed to track chunk indexing usage: {e}")

        with get_session_with_current_tenant() as db_session:
            with time_stage(IndexAttemptStage.COORDINATION_UPDATE, index_attempt_id):
                IndexingCoordination.update_batch_completion_and_docs(
                    db_session=db_session,
                    index_attempt_id=index_attempt_id,
                    total_docs_indexed=index_pipeline_result.total_docs,
                    new_docs_indexed=index_pipeline_result.new_docs,
                    total_chunks=index_pipeline_result.total_chunks,
                )

            failed_document_ids = {
                failure.failed_document.document_id
                for failure in index_pipeline_result.failures
                if failure.failed_document
            }
            resolve_index_attempt_errors_for_documents(
                db_session=db_session,
                cc_pair_id=cc_pair_id,
                document_ids=[
                    document.id
                    for document in documents
                    if document.id not in failed_document_ids
                ],
                resolved_by_index_attempt_id=index_attempt_id,
            )

        # Post-coordination tail; whatever isn't timed falls into BATCH_UNACCOUNTED.
        _finalization_start = time.monotonic()
        if index_pipeline_result.failures:
            with get_session_with_current_tenant() as db_session:
                for failure in index_pipeline_result.failures:
                    create_index_attempt_error(
                        index_attempt_id,
                        cc_pair_id,
                        failure,
                        db_session,
                    )
            # Use database state instead of FileStore for failure checking
            with get_session_with_current_tenant() as db_session:
                coordination_status = IndexingCoordination.get_coordination_status(
                    db_session, index_attempt_id
                )
                _check_failure_threshold(
                    coordination_status.total_failures,
                    coordination_status.total_docs,
                    batch_num,
                    index_pipeline_result.failures[-1],
                )

        # Clean up this batch after successful processing
        storage.delete_batch_by_num(batch_num)
        if index_pipeline_result.new_docs:
            # Lets the first indexed batch start the first suggested questions.
            request_refresh_for_new_documents(tenant_id)
        safe_record_single_event(
            IndexAttemptStage.FINALIZATION,
            index_attempt_id,
            max(0, int((time.monotonic() - _finalization_start) * 1000)),
        )

        # FIX: Explicitly clear document batch from memory and force garbage collection
        # This helps prevent memory accumulation across multiple batches
        # NOTE: Thread-local event loops in embedding threads are cleaned up automatically
        # via the _cleanup_thread_local decorator in search_nlp_models.py
        # NOTE: We assign None rather than `del` so the variable stays bound;
        # the except block under PERSISTENT_INDEXING needs to safely inspect it.
        documents = None
        with time_stage(IndexAttemptStage.GC_COLLECT, index_attempt_id):
            _collect_batch_garbage()

        emit_process_memory(
            os.getpid(),
            "docprocessing",
            {
                "phase": "after_processing",
                "tenant_id": tenant_id,
                "cc_pair_id": cc_pair_id,
                "index_attempt_id": index_attempt_id,
                "batch_num": batch_num,
                "chunks_processed": index_pipeline_result.total_chunks,
            },
        )

        # Record BATCH_TOTAL on the successful path. We deliberately do not
        # record on the exception path -- a partially-completed batch's total
        # would skew the average. BATCH_TOTAL spans run_indexing_pipeline and
        # all post-indexing bookkeeping (coord update, failure records, cleanup).
        batch_total_ms = max(0, int((time.monotonic() - batch_total_start) * 1000))
        safe_record_single_event(
            IndexAttemptStage.BATCH_TOTAL, index_attempt_id, batch_total_ms
        )

        elapsed_time = time.monotonic() - start_time
        task_logger.info(
            f"Completed document batch processing: "
            f"index_attempt={index_attempt_id} "
            f"cc_pair={cc_pair_id} "
            f"search_settings={search_settings_id} "
            f"batch_num={batch_num} "
            f"docs={len(index_pipeline_result.failures) + index_pipeline_result.total_docs} "
            f"chunks={index_pipeline_result.total_chunks} "
            f"failures={len(index_pipeline_result.failures)} "
            f"elapsed={elapsed_time:.2f}s"
        )

    except Exception as e:
        task_logger.exception(
            f"Document batch processing failed: batch_num={batch_num} attempt={index_attempt_id} "
        )

        if not PERSISTENT_INDEXING:
            raise

        _record_docprocessing_failure_persistent(
            exc=e,
            index_attempt_id=index_attempt_id,
            cc_pair_id=cc_pair_id,
            tenant_id=tenant_id,
            batch_num=batch_num,
            documents=documents,
        )
        return
    finally:
        if per_batch_lock and per_batch_lock.owned():
            per_batch_lock.release()
