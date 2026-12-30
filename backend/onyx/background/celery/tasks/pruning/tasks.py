import hashlib
import time
from datetime import datetime, timedelta, timezone
from typing import Any, cast
from uuid import uuid4

from celery import Celery, Task, shared_task
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import ValidationError
from redis import Redis
from redis.lock import Lock as RedisLock
from sqlalchemy.orm import Session

from onyx.background.celery.apps.app_base import task_logger
from onyx.background.celery.celery_redis import (
    celery_find_task,
    celery_get_broker_client,
    celery_get_queue_length,
    celery_get_queued_task_ids,
    celery_get_unacked_task_ids,
)
from onyx.background.celery.celery_utils import (
    SlimConnectorExtractionResult,
    extract_ids_from_runnable_connector,
)
from onyx.background.celery.tasks.beat_schedule import CLOUD_BEAT_MULTIPLIER_DEFAULT
from onyx.background.celery.tasks.pruning.hierarchy_claims import (
    prune_hierarchy_claims,
)
from onyx.background.celery.tasks.shared.indexing_callback import IndexingCallbackBase
from onyx.background.celery.tasks.shared.prune_records import (
    reset_prune_and_cancel_sync_record,
)
from onyx.background.indexing.listing_only import listing_only_content_pair
from onyx.configs.app_configs import (
    ALLOW_SIMULTANEOUS_PRUNING,
    JOB_TIMEOUT,
    USER_PAIR_PRUNE_CONCURRENCY,
)
from onyx.configs.constants import (
    CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    CELERY_PRUNING_LOCK_TIMEOUT,
    DANSWER_REDIS_FUNCTION_LOCK_PREFIX,
    PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S,
    PRUNING_GENERATOR_TASK_EXPIRES,
    DocumentSource,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
    OnyxRedisConstants,
    OnyxRedisLocks,
    OnyxRedisSignals,
)
from onyx.connectors.factory import (
    instantiate_connector,
    source_new_parent_backfill,
)
from onyx.connectors.interfaces import BaseConnector
from onyx.connectors.models import InputType
from onyx.db.backfill_models import NewParentBackfill
from onyx.db.connector import mark_ccpair_as_pruned
from onyx.db.connector_credential_pair import (
    get_connector_credential_pair_from_id,
    get_connector_credential_pairs,
    get_user_pair_ids,
    lock_connector_credential_pair_row,
)
from onyx.db.connector_edit_requests import clear_exhausted_prune_request__no_commit
from onyx.db.document import (
    backfill_docs_created_at__no_commit,
    get_document_ids_for_connector_credential_pair,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    AccessType,
    CCPairRole,
    ConnectorCredentialPairStatus,
    SyncStatus,
    SyncType,
)
from onyx.db.hierarchy import (
    get_hierarchy_node_ids_with_ancestors,
    persist_hierarchy_nodes_for_cc_pair,
    source_has_document_hierarchy_nodes,
    update_document_parent_hierarchy_nodes,
)
from onyx.db.models import ConnectorCredentialPair
from onyx.db.models import HierarchyNode as DBHierarchyNode
from onyx.db.permission_sync_attempt import get_open_doc_permission_sync_attempt
from onyx.db.sync_record import (
    delete_in_progress_sync_records__no_commit,
    delete_sync_record,
    fail_in_progress_sync_records,
    insert_sync_record,
    record_sync_record_error,
    update_sync_record_status,
)
from onyx.db.tag import delete_orphan_tags_batched
from onyx.redis.redis_connector import RedisConnector
from onyx.redis.redis_connector_prune import (
    RedisConnectorPrune,
    RedisConnectorPrunePayload,
)
from onyx.redis.redis_hierarchy import (
    HierarchyNodeCacheEntry,
    cache_hierarchy_nodes_batch,
    ensure_source_node_exists,
    get_node_id_from_raw_id,
    get_source_node_id_from_cache,
)
from onyx.redis.redis_pool import get_redis_client, get_redis_replica_client
from onyx.redis.redis_tenant_work_gating import maybe_mark_tenant_active
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.server.metrics.pruning_metrics import (
    inc_pruning_failure,
    observe_pruning_diff_duration,
)
from onyx.server.runtime.onyx_runtime import OnyxRuntime
from onyx.server.utils import make_short_id
from onyx.utils.logger import (
    LoggerContextVars,
    format_error_for_logging,
    pruning_ctx,
    setup_logger,
)
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()


PRUNE_LOST_TASK_MSG = (
    "Prune stopped without finishing: its worker task was lost "
    "(the worker crashed or restarted)"
)
PRUNE_LOST_STALE_FENCE_MSG = (
    "Prune stopped without finishing: its fence had an outdated format and was reset"
)
PRUNE_LOST_ON_RESTART_MSG = (
    "Prune stopped without finishing: the primary worker restarted and reset its fence"
)
# Hosts' clocks differ a little; a generator this far past its expiry is one
# Celery will not run.
PRUNE_GENERATOR_EXPIRY_GRACE = timedelta(minutes=2)
# Serializes prune dispatch (beat or API) with the startup reset of every
# fence, so a prune never starts half inside that reset
PRUNE_DISPATCH_LOCK_NAME = (
    DANSWER_REDIS_FUNCTION_LOCK_PREFIX + "try_creating_prune_generator_task"
)
PRUNE_DISPATCH_LOCK_TIMEOUT = 30  # seconds
# The startup reset updates every running record and scans every prune key,
# which can outlast a dispatch's hold, so it holds the lock longer and renews it
PRUNE_STARTUP_RESET_LOCK_TIMEOUT = 10 * 60  # seconds


class PruneListingIncompleteError(RuntimeError):
    """The source listing cannot show which indexed documents are gone."""


def _incomplete_listing_reason(
    extraction_result: SlimConnectorExtractionResult,
) -> str | None:
    """Why the listing cannot drive deletions, or None when it can. Only a
    reported failure counts: a short or empty listing can be a real deletion."""
    failed_entity_ids = extraction_result.failed_entity_ids
    if failed_entity_ids:
        return (
            f"the connector could not list {len(failed_entity_ids)} "
            f"entities (first: {failed_entity_ids[0]})"
        )
    return None


def _get_pruning_block_expiration() -> int:
    """
    Compute the expiration time for the pruning block signal.
    Base expiration is 60 seconds (1 minute), multiplied by the beat multiplier only in MULTI_TENANT mode.
    """
    base_expiration = 60  # seconds

    if not MULTI_TENANT:
        return base_expiration

    try:
        beat_multiplier = OnyxRuntime.get_beat_multiplier()
    except Exception:
        beat_multiplier = CLOUD_BEAT_MULTIPLIER_DEFAULT

    return int(base_expiration * beat_multiplier)


def _get_fence_validation_block_expiration() -> int:
    """
    Compute the expiration time for the fence validation block signal.
    Base expiration is 300 seconds, multiplied by the beat multiplier only in MULTI_TENANT mode.
    """
    base_expiration = 300  # seconds

    if not MULTI_TENANT:
        return base_expiration

    try:
        beat_multiplier = OnyxRuntime.get_beat_multiplier()
    except Exception:
        beat_multiplier = CLOUD_BEAT_MULTIPLIER_DEFAULT

    return int(base_expiration * beat_multiplier)


class PruneCallback(IndexingCallbackBase):
    def progress(self, tag: str, amount: int) -> None:
        self.redis_connector.prune.set_active()
        super().progress(tag, amount)


def _resolve_and_update_document_parents(
    db_session: Session,
    redis_client: TenantRedisClient,
    source: DocumentSource,
    raw_id_to_parent: dict[str, str | None],
) -> None:
    """Resolve parent_hierarchy_raw_node_id → parent_hierarchy_node_id for
    each document and bulk-update the DB. Mirrors the resolution logic in
    run_docfetching.py."""
    source_node_id = get_source_node_id_from_cache(redis_client, db_session, source)

    resolved: dict[str, int | None] = {}
    for doc_id, raw_parent_id in raw_id_to_parent.items():
        if raw_parent_id is None:
            continue
        node_id, found = get_node_id_from_raw_id(redis_client, source, raw_parent_id)
        resolved[doc_id] = node_id if found else source_node_id

    if not resolved:
        return

    update_document_parent_hierarchy_nodes(
        db_session=db_session,
        doc_parent_map=resolved,
        commit=True,
    )
    task_logger.info(
        f"Pruning: resolved and updated parent hierarchy for {len(resolved)} documents (source={source.value})"
    )


def _get_live_hierarchy_node_ids(
    db_session: Session,
    source: DocumentSource,
    extraction_result: SlimConnectorExtractionResult,
    yielded_node_ids: set[int],
) -> set[int]:
    """Hierarchy nodes the pair keeps after the prune. A full listing yields
    every live node. A listing from a start omits unchanged folders, so the
    nodes above a kept document count as live too: the document still lies
    under them at the source. So does the node of a kept document that is
    also a node (e.g. a Confluence page). A deleted or revoked folder holds
    no kept document, so it is not live."""
    if extraction_result.listed_from is None:
        return yielded_node_ids
    parent_raw_ids = {
        raw_parent_id
        for raw_parent_id in extraction_result.raw_id_to_parent.values()
        if raw_parent_id is not None
    }
    return get_hierarchy_node_ids_with_ancestors(
        db_session=db_session,
        source=source,
        raw_node_ids=parent_raw_ids,
        node_ids=yielded_node_ids,
        # One cheap check per prune saves a walk per batch of documents for a
        # source whose documents are never nodes.
        document_ids=(
            set(extraction_result.raw_id_to_parent)
            if source_has_document_hierarchy_nodes(db_session, source)
            else set()
        ),
    )


"""Jobs / utils for kicking off pruning tasks."""

# A prune dispatched for a pair in one of these states exits without running.
CC_PAIR_STATUSES_BLOCKING_PRUNE = {
    ConnectorCredentialPairStatus.PAUSED,
    ConnectorCredentialPairStatus.DELETING,
}


def prune_offset(cc_pair_id: int, prune_freq: int) -> timedelta:
    """A stable offset in [0, prune_freq) from a hash of the pair id. Python's
    hash() of a str is salted per process, so it is not used."""
    if prune_freq <= 0:
        return timedelta(0)
    digest = hashlib.sha256(str(cc_pair_id).encode()).digest()
    return timedelta(seconds=int.from_bytes(digest[:8], "big") % prune_freq)


def scheduled_prune_freq(cc_pair: ConnectorCredentialPair) -> int | None:
    """A personal index user pair always has a scheduled prune: it is the
    safety net for documents nobody retrieves and for revoke tasks that
    expired. A template without a prune_freq gets the default."""
    if cc_pair.role == CCPairRole.USER:
        return cc_pair.connector.prune_freq or PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S
    return cc_pair.connector.prune_freq


def has_scheduled_prune(db_session: Session, cc_pair: ConnectorCredentialPair) -> bool:
    """The pair gets scheduled prunes. A listing-only user pair (its template
    has a content pair) gets none: each of its complete listings removes the
    rows it did not list, as a prune does."""
    if not scheduled_prune_freq(cc_pair):
        return False
    return listing_only_content_pair(db_session, cc_pair) is None


def _is_pruning_due(cc_pair: ConnectorCredentialPair) -> bool:
    """Returns boolean indicating if pruning is due.

    Next pruning time is calculated as a delta from the last successful prune. If
    pruning has never succeeded, the delta starts at the connector's creation time,
    or for a personal index USER pair at its credential's creation time. A pending
    prune request is due at once, without a prune frequency.

    TODO(rkuo): consider whether we should allow pruning to be immediately rescheduled
    if pruning fails (which is what it does now). A backoff could be reasonable.
    """
    return _prune_due_at(cc_pair) is not None


def _prune_due_at(cc_pair: ConnectorCredentialPair) -> datetime | None:
    """When the pair's prune came due, or None when it is not due
    (``_is_pruning_due``)."""
    # skip pruning if not active; a pending request waits, e.g. until resume
    if cc_pair.status != ConnectorCredentialPairStatus.ACTIVE:
        return None

    if cc_pair.prune_requested_at is not None:
        return cc_pair.prune_requested_at

    # skip pruning if no prune frequency is set
    # pruning can still be forced via the API which will run a pruning task directly
    prune_freq = scheduled_prune_freq(cc_pair)
    if not prune_freq:
        return None

    # skip pruning if the next scheduled prune time hasn't been reached yet
    last_pruned = cc_pair.last_pruned
    if not last_pruned:
        if not cc_pair.last_successful_index_time:
            # if we've never indexed, we can't prune
            return None

        # if never pruned, use the connector creation time. We could also
        # compute the completion time of the first successful index attempt, but
        # that is a reasonably heavy operation. This is a reasonable approximation —
        # in the worst case, we'll prune a little bit earlier than we should.
        last_pruned = cc_pair.connector.time_created
        if cc_pair.role == CCPairRole.USER:
            # A template can be much older than the pair, and the pair's first
            # index listed everything: a prune right after it lists again for
            # nothing. The credential is created in the connect transaction,
            # right before the first index, and nothing moves its time (old
            # index attempts are cleaned up, so they cannot be the anchor).
            last_pruned = cc_pair.credential.time_created

    next_prune = last_pruned + timedelta(seconds=prune_freq)
    if cc_pair.role == CCPairRole.USER:
        # User pairs that connect together would otherwise come due together.
        next_prune += prune_offset(cc_pair.id, prune_freq)
    return next_prune if datetime.now(timezone.utc) >= next_prune else None


def _dispatch_due_prunes(
    celery_app: Celery,
    r: TenantRedisClient,
    tenant_id: str,
    lock_beat: RedisLock,
    cc_pair_ids: list[int],
) -> bool:
    """Starts the due prunes. Returns whether one started."""
    prune_dispatched = False
    # Personal index user pairs that are due, as (due time, id). They
    # dispatch after the other pairs, the most overdue first, into
    # their own slots.
    due_user_pairs: list[tuple[datetime, int]] = []
    for cc_pair_id in cc_pair_ids:
        lock_beat.reacquire()
        with get_session_with_current_tenant() as db_session:
            cc_pair = get_connector_credential_pair_from_id(
                db_session=db_session,
                cc_pair_id=cc_pair_id,
            )
            if not cc_pair:
                logger.error("CC pair not found: %s", cc_pair_id)
                continue

            due_at = _prune_due_at(cc_pair)
            if due_at is None:
                logger.info("CC pair not due for pruning: %s", cc_pair_id)
                continue

            # Skip auto-scheduling during a prune failure backoff; a manual
            # prune (API) bypasses this path and can still force a run.
            if RedisConnector(tenant_id, cc_pair_id).prune.in_failure_backoff:
                logger.info("CC pair in pruning failure backoff: %s", cc_pair_id)
                continue

            if cc_pair.role == CCPairRole.USER:
                if cc_pair.prune_requested_at is None and not has_scheduled_prune(
                    db_session, cc_pair
                ):
                    continue
                due_user_pairs.append((due_at, cc_pair_id))
                continue

            if _dispatch_scheduled_prune(celery_app, cc_pair, db_session, r, tenant_id):
                prune_dispatched = True

    for _, cc_pair_id in sorted(due_user_pairs):
        lock_beat.reacquire()
        with get_session_with_current_tenant() as db_session:
            cc_pair = get_connector_credential_pair_from_id(
                db_session=db_session,
                cc_pair_id=cc_pair_id,
            )
            if not cc_pair:
                continue
            if not _prune_slot_free(
                db_session, RedisConnector(tenant_id, cc_pair_id), cc_pair
            ):
                # The most overdue pairs dispatch first, so the rest wait.
                break
            if _dispatch_scheduled_prune(celery_app, cc_pair, db_session, r, tenant_id):
                prune_dispatched = True
    return prune_dispatched


def _dispatch_scheduled_prune(
    celery_app: Celery,
    cc_pair: ConnectorCredentialPair,
    db_session: Session,
    r: TenantRedisClient,
    tenant_id: str,
) -> bool:
    """Starts the pair's due prune. Returns whether it started."""
    payload_id = try_creating_prune_generator_task(
        celery_app, cc_pair, db_session, r, tenant_id
    )
    if not payload_id:
        logger.info("Pruning not created: %s", cc_pair.id)
        return False
    task_logger.info(f"Pruning queued: cc_pair={cc_pair.id} id={payload_id}")
    return True


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_PRUNING,
    ignore_result=True,
    soft_time_limit=JOB_TIMEOUT,
    bind=True,
)
def check_for_pruning(self: Task, *, tenant_id: str) -> bool | None:
    r = get_redis_client()
    r_replica = get_redis_replica_client()

    lock_beat: RedisLock = r.lock(
        OnyxRedisLocks.CHECK_PRUNE_BEAT_LOCK,
        timeout=CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    )

    # these tasks should never overlap
    if not lock_beat.acquire(blocking=False):
        return None

    try:
        # the entire task needs to run frequently in order to finalize pruning

        # but pruning only kicks off once per min
        if not r.exists(OnyxRedisSignals.BLOCK_PRUNING):
            task_logger.info("Checking for pruning due")

            cc_pair_ids: list[int] = []
            with get_session_with_current_tenant() as db_session:
                cc_pairs = get_connector_credential_pairs(db_session)
                cc_pair_ids.extend(cc_pair_entry.id for cc_pair_entry in cc_pairs)

            prune_dispatched = _dispatch_due_prunes(
                self.app, r, tenant_id, lock_beat, cc_pair_ids
            )

            # Tenant-work-gating hook: mark only when at least one cc_pair
            # was actually due for pruning AND a prune task was dispatched.
            # Marking on bare cc_pair existence over-counts the population
            # since most tenants have cc_pairs but almost none are due on
            # any given cycle.
            if prune_dispatched:
                maybe_mark_tenant_active(tenant_id, caller="check_for_pruning")
            r.set(OnyxRedisSignals.BLOCK_PRUNING, 1, ex=_get_pruning_block_expiration())

        # we want to run this less frequently than the overall task
        lock_beat.reacquire()
        if not r.exists(OnyxRedisSignals.BLOCK_VALIDATE_PRUNING_FENCES):
            # clear any permission fences that don't have associated celery tasks in progress
            # tasks can be in the queue in redis, in reserved tasks (prefetched by the worker),
            # or be currently executing
            try:
                r_celery = celery_get_broker_client(self.app)
                validate_pruning_fences(tenant_id, r, r_replica, r_celery, lock_beat)
            except Exception:
                task_logger.exception("Exception while validating pruning fences")

            r.set(
                OnyxRedisSignals.BLOCK_VALIDATE_PRUNING_FENCES,
                1,
                ex=_get_fence_validation_block_expiration(),
            )

        # use a lookup table to find active fences. We still have to verify the fence
        # exists since it is an optimization and not the source of truth.
        lock_beat.reacquire()
        keys = cast(set[Any], r_replica.smembers(OnyxRedisConstants.ACTIVE_FENCES))
        for key in keys:
            key_bytes = cast(bytes, key)

            if not r.exists(key_bytes):
                r.srem(OnyxRedisConstants.ACTIVE_FENCES, key_bytes)
                continue

            key_str = key_bytes.decode("utf-8")
            if key_str.startswith(RedisConnectorPrune.FENCE_PREFIX):
                with get_session_with_current_tenant() as db_session:
                    monitor_ccpair_pruning_taskset(tenant_id, key_bytes, r, db_session)
    except SoftTimeLimitExceeded:
        task_logger.info(
            "Soft time limit exceeded, task is being terminated gracefully."
        )
    except Exception as e:
        error_msg = format_error_for_logging(e)
        task_logger.warning(f"Unexpected pruning check exception: {error_msg}")
        task_logger.exception("Unexpected exception during pruning check")
    finally:
        if lock_beat.owned():
            lock_beat.release()
    task_logger.info(f"check_for_pruning finished: tenant={tenant_id}")
    return True


def _prune_slot_free(
    db_session: Session,
    redis_connector: RedisConnector,
    cc_pair: ConnectorCredentialPair,
) -> bool:
    """Personal index user pairs prune up to USER_PAIR_PRUNE_CONCURRENCY at
    one time. The other pairs keep one prune at a time, unless
    ALLOW_SIMULTANEOUS_PRUNING, and a user pair prune does not take their
    slot. A fence whose pair is gone counts as one of the other pairs."""
    if ALLOW_SIMULTANEOUS_PRUNING:
        return True
    active_ids = redis_connector.prune.get_active_cc_pair_ids()
    if not active_ids:
        return True
    active_user_ids = get_user_pair_ids(db_session, active_ids)
    if cc_pair.role == CCPairRole.USER:
        return len(active_user_ids) < USER_PAIR_PRUNE_CONCURRENCY
    return all(cc_pair_id in active_user_ids for cc_pair_id in active_ids)


def try_creating_prune_generator_task(
    celery_app: Celery,
    cc_pair: ConnectorCredentialPair,
    db_session: Session,
    r: TenantRedisClient,
    tenant_id: str,
) -> str | None:
    """Checks for any conditions that should block the pruning generator task from being
    created, then creates the task.

    Does not check for scheduling related conditions as this function
    is used to trigger prunes immediately, e.g. via the web ui.
    """

    logger.info("try_creating_prune_generator_task: cc_pair=%s", cc_pair.id)

    redis_connector = RedisConnector(tenant_id, cc_pair.id)

    if not _prune_slot_free(db_session, redis_connector, cc_pair):
        logger.info(
            "try_creating_prune_generator_task: cc_pair=%s no prune slot free",
            cc_pair.id,
        )
        return None

    # we need to serialize starting pruning since it can be triggered either via
    # celery beat or manually (API call)
    lock: RedisLock = r.lock(
        PRUNE_DISPATCH_LOCK_NAME,
        timeout=PRUNE_DISPATCH_LOCK_TIMEOUT,
    )

    acquired = lock.acquire(blocking_timeout=PRUNE_DISPATCH_LOCK_TIMEOUT / 2)
    if not acquired:
        logger.info(
            "try_creating_prune_generator_task: cc_pair=%s lock not acquired",
            cc_pair.id,
        )
        return None

    try:
        # skip pruning if already pruning
        if redis_connector.prune.fenced:
            logger.info(
                "try_creating_prune_generator_task: cc_pair=%s already pruning",
                cc_pair.id,
            )
            return None

        # skip pruning if the cc_pair is deleting
        if redis_connector.delete.fenced:
            logger.info(
                "try_creating_prune_generator_task: cc_pair=%s deleting", cc_pair.id
            )
            return None

        # skip pruning if doc permissions sync is running
        if get_open_doc_permission_sync_attempt(cc_pair.id, db_session) is not None:
            logger.info(
                "try_creating_prune_generator_task: cc_pair=%s permissions sync running",
                cc_pair.id,
            )
            return None

        db_session.refresh(cc_pair)
        if cc_pair.status in CC_PAIR_STATUSES_BLOCKING_PRUNE:
            logger.info(
                "try_creating_prune_generator_task: cc_pair=%s status=%s",
                cc_pair.id,
                cc_pair.status,
            )
            return None

        if clear_exhausted_prune_request__no_commit(db_session, cc_pair.id):
            db_session.commit()
            logger.warning(
                "Prune request exhausted three attempts: cc_pair=%s", cc_pair.id
            )
            return None

        # add a long running generator task to the queue
        redis_connector.prune.generator_clear()
        redis_connector.prune.taskset_clear()

        custom_task_id = f"{redis_connector.prune.generator_task_key}_{uuid4()}"

        # create before setting fence to avoid race condition where the monitoring
        # task updates the sync record before it is created
        sync_record_id = insert_sync_record(
            db_session=db_session,
            entity_id=cc_pair.id,
            sync_type=SyncType.PRUNING,
        ).id

        try:
            # signal active before the fence is set
            redis_connector.prune.set_active()

            # The task id is in the first fence write, so the validator can
            # find a lost task even if no later write succeeds.
            payload = RedisConnectorPrunePayload(
                id=make_short_id(),
                submitted=datetime.now(timezone.utc),
                started=None,
                celery_task_id=custom_task_id,
                # read after the refresh above, so a prune serves only requests
                # committed before it was dispatched
                prune_requested_at=cc_pair.prune_requested_at,
            )
            redis_connector.prune.set_fence(payload)

            celery_app.send_task(
                OnyxCeleryTask.CONNECTOR_PRUNING_GENERATOR_TASK,
                expires=PRUNING_GENERATOR_TASK_EXPIRES,
                kwargs={
                    "cc_pair_id": cc_pair.id,
                    "connector_id": cc_pair.connector_id,
                    "credential_id": cc_pair.credential_id,
                    "tenant_id": tenant_id,
                },
                queue=OnyxCeleryQueues.CONNECTOR_PRUNING,
                task_id=custom_task_id,
                # A heavy worker takes every message of a higher priority, from
                # all of its queues, before a lower one. At LOW, the generator
                # waited behind doc permission and external group syncs
                # (MEDIUM) for hours, and its fence held off every other prune.
                # At MEDIUM it takes turns with them (round_robin queue order).
                # Above MEDIUM, the prunes of many tenants could hold off the
                # syncs.
                priority=OnyxCeleryPriority.MEDIUM,
                headers={"enqueued_at": time.time()},
            )
        except Exception:
            # An unsent dispatch is not an attempt on the prune request.
            delete_sync_record(db_session, sync_record_id)
            redis_connector.prune.reset()
            raise

        payload_id = payload.id
    except Exception as e:
        error_msg = format_error_for_logging(e)
        task_logger.warning(
            f"Unexpected try_creating_prune_generator_task exception: cc_pair={cc_pair.id} {error_msg}"
        )
        task_logger.exception(f"Unexpected exception: cc_pair={cc_pair.id}")
        return None
    finally:
        if lock.owned():
            lock.release()
    task_logger.info(
        f"try_creating_prune_generator_task finished: cc_pair={cc_pair.id} payload_id={payload_id}"
    )
    return payload_id


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CONNECTOR_PRUNING_GENERATOR_TASK,
    acks_late=False,
    soft_time_limit=JOB_TIMEOUT,
    track_started=True,
    trail=False,
    bind=True,
)
def connector_pruning_generator_task(
    self: Task,
    cc_pair_id: int,
    connector_id: int,
    credential_id: int,
    tenant_id: str,
) -> None:
    """connector pruning task. For a cc pair, this task pulls all document IDs from the source
    and compares those IDs to locally stored documents and deletes all locally stored IDs missing
    from the most recently pulled document ID list"""

    payload_id: str | None = None

    LoggerContextVars.reset()

    pruning_ctx_dict = dict(pruning_ctx.get())
    pruning_ctx_dict["cc_pair_id"] = cc_pair_id
    pruning_ctx_dict["request_id"] = self.request.id
    pruning_ctx.set(pruning_ctx_dict)

    task_logger.info(f"Pruning generator starting: cc_pair={cc_pair_id}")

    redis_connector = RedisConnector(tenant_id, cc_pair_id)

    r = get_redis_client()

    if not redis_connector.prune.fenced:  # The fence must exist
        raise ValueError(
            f"connector_prune_generator_task - fence not found: fence={redis_connector.prune.fence_key}"
        )

    payload = redis_connector.prune.payload  # The payload must exist
    if not payload:
        raise ValueError("connector_prune_generator_task: payload invalid or not found")

    # A stale dispatch must not run under a newer prune's fence.
    if payload.celery_task_id != self.request.id:
        task_logger.info(
            f"Pruning canceled, the fence belongs to another task: "
            f"cc_pair={cc_pair_id} fence_task_id={payload.celery_task_id}"
        )
        return None

    payload_id = payload.id

    logger.info(
        "connector_prune_generator_task - Fence found, continuing...: fence=%s payload_id=%s",
        redis_connector.prune.fence_key,
        payload.id,
    )

    # set thread_local=False since we don't control what thread the indexing/pruning
    # might run our callback with
    lock: RedisLock = r.lock(
        OnyxRedisLocks.PRUNING_LOCK_PREFIX + f"_{redis_connector.cc_pair_id}",
        timeout=CELERY_PRUNING_LOCK_TIMEOUT,
        thread_local=False,
    )

    acquired = lock.acquire(blocking=False)
    if not acquired:
        task_logger.warning(
            f"Pruning task already running, exiting...: cc_pair={cc_pair_id}"
        )
        return None

    connector_type: str = ""
    try:
        # Session 1: pre-enumeration — load cc_pair and instantiate the connector.
        # The session is closed before enumeration so the DB connection is not held
        # open during the 10–30+ minute connector crawl.
        connector_source: DocumentSource | None = None
        is_connector_public: bool = False
        indexing_start: float | None = None
        new_parent_backfill: NewParentBackfill | None = None
        runnable_connector: BaseConnector | None = None
        all_indexed_document_ids: set[str] = set()

        with get_session_with_current_tenant() as db_session:
            # Held until the start is marked. A pause drops a queued prune under
            # the same lock, so the two never interleave.
            cc_pair = lock_connector_credential_pair_row(db_session, cc_pair_id)

            # A newer prune's fence is not this run's to reset.
            payload = redis_connector.prune.payload
            if not payload or payload.id != payload_id:
                task_logger.info(
                    f"Pruning canceled, prune was dropped: cc_pair={cc_pair_id} "
                    f"payload_id={payload_id}"
                )
                return

            if not cc_pair or cc_pair.status in CC_PAIR_STATUSES_BLOCKING_PRUNE:
                task_logger.info(
                    f"Pruning canceled, cc_pair is gone, paused or deleting: "
                    f"cc_pair={cc_pair_id} status={cc_pair.status if cc_pair else None}"
                )
                reset_prune_and_cancel_sync_record(redis_connector, db_session)
                return

            new_payload = RedisConnectorPrunePayload(
                id=payload.id,
                submitted=payload.submitted,
                started=datetime.now(timezone.utc),
                celery_task_id=payload.celery_task_id,
                prune_requested_at=payload.prune_requested_at,
            )
            redis_connector.prune.set_fence(new_payload)
            db_session.commit()

            connector_source = cc_pair.connector.source
            connector_type = connector_source.value
            is_connector_public = cc_pair.access_type == AccessType.PUBLIC
            # A user's listing sees only part of the tree: it adds claims and
            # never moves a stored node or document.
            claim_only = cc_pair.role == CCPairRole.USER
            # A scheduled prune also removes documents older than the indexing
            # start, where the listing can filter by it. Same conversion as
            # the indexing run.
            indexing_start = (
                cc_pair.connector.indexing_start.timestamp()
                if cc_pair.connector.indexing_start
                else None
            )
            # A prune can link a parent before an update run does. That
            # update run finds the link and asks for nothing, and it reads
            # the parent only over its window.
            new_parent_backfill = source_new_parent_backfill(
                cc_pair.connector.source, covered_from=None
            )

            task_logger.info(
                f"Pruning generator running connector: cc_pair={cc_pair_id} connector_source={connector_source}"
            )

            # Made before the connector, so that a wait for the source's API
            # budget ends on a stop or the job timeout.
            callback = PruneCallback(
                0,
                redis_connector,
                lock,
                r,
                timeout_seconds=JOB_TIMEOUT,
            )
            runnable_connector = instantiate_connector(
                db_session,
                connector_source,
                InputType.SLIM_RETRIEVAL,
                cc_pair.connector.connector_specific_config,
                cc_pair.credential,
                should_stop=callback.should_stop,
                cc_pair_id=cc_pair.id,
            )

            # Read the indexed ids before the crawl, not after it. Indexing runs
            # alongside pruning, so a document the source created during the
            # crawl is missing from the crawl's answer, and a read taken after
            # the crawl would name it for deletion as soon as indexing commits
            # it. Anything indexed from here on is left for the next prune.
            # Ids only: full Document rows for a 1M-doc connector take gigabytes.
            all_indexed_document_ids = set(
                get_document_ids_for_connector_credential_pair(
                    db_session=db_session,
                    connector_id=connector_id,
                    credential_id=credential_id,
                )
            )
        # Session 1 closed here — connection released before enumeration.

        # Extract docs and hierarchy nodes from the source (no DB session held).
        extraction_result = extract_ids_from_runnable_connector(
            runnable_connector,
            callback,
            connector_type=connector_type,
            start=indexing_start,
        )
        all_connector_doc_ids = extraction_result.raw_id_to_parent

        incomplete_reason = _incomplete_listing_reason(extraction_result)
        if incomplete_reason:
            task_logger.error(
                f"Pruning skipped, nothing deleted: cc_pair={cc_pair_id} "
                f"connector_source={connector_source} reason={incomplete_reason}"
            )
            raise PruneListingIncompleteError(
                f"Pruning skipped, nothing deleted: {incomplete_reason}"
            )

        # Session 2: post-enumeration — hierarchy upserts, diff computation, task dispatch.
        with get_session_with_current_tenant() as db_session:
            source = connector_source
            redis_client = get_redis_client(tenant_id=tenant_id)

            ensure_source_node_exists(redis_client, db_session, source)

            upserted_nodes: list[DBHierarchyNode] = []
            if extraction_result.hierarchy_nodes:
                upserted_nodes = persist_hierarchy_nodes_for_cc_pair(
                    db_session=db_session,
                    nodes=extraction_result.hierarchy_nodes,
                    source=source,
                    connector_id=connector_id,
                    credential_id=credential_id,
                    is_connector_public=is_connector_public,
                    claim_only=claim_only,
                    commit=False,
                    new_parent_backfill=new_parent_backfill,
                )
                db_session.commit()

                cache_entries = [
                    HierarchyNodeCacheEntry.from_db_model(node)
                    for node in upserted_nodes
                ]
                cache_hierarchy_nodes_batch(
                    redis_client=redis_client,
                    source=source,
                    entries=cache_entries,
                )

                task_logger.info(
                    f"Pruning: persisted and cached {len(extraction_result.hierarchy_nodes)} "
                    f"hierarchy nodes for cc_pair={cc_pair_id}"
                )

            # Resolve parent_hierarchy_raw_node_id → parent_hierarchy_node_id
            # and bulk-update documents, mirroring the docfetching resolution
            if not claim_only:
                _resolve_and_update_document_parents(
                    db_session=db_session,
                    redis_client=redis_client,
                    source=source,
                    raw_id_to_parent=all_connector_doc_ids,
                )

            # Backfill source creation time collected during enumeration.
            backfill_docs_created_at__no_commit(
                ids_to_created_at=extraction_result.id_to_created_at,
                db_session=db_session,
            )
            db_session.commit()

            diff_start = time.monotonic()
            try:
                # generate list of docs to remove (no longer in the source)
                doc_ids_to_remove = list(
                    all_indexed_document_ids - all_connector_doc_ids.keys()
                )

                task_logger.info(
                    "Pruning set collected: "
                    f"cc_pair={cc_pair_id} "
                    f"connector_source={connector_source} "
                    f"docs_to_remove={len(doc_ids_to_remove)}"
                )

                task_logger.info(
                    f"RedisConnector.prune.generate_tasks starting. cc_pair={cc_pair_id}"
                )
                docs_queued = redis_connector.prune.generate_tasks(
                    set(doc_ids_to_remove), self.app, db_session, None
                )
                if docs_queued is None:
                    return None

                task_logger.info(
                    f"RedisConnector.prune.generate_tasks finished. cc_pair={cc_pair_id} docs_queued={docs_queued}"
                )
            finally:
                observe_pruning_diff_duration(
                    time.monotonic() - diff_start, connector_type
                )

            redis_connector.prune.generator_complete = docs_queued

            # --- Hierarchy node pruning ---
            live_node_ids = _get_live_hierarchy_node_ids(
                db_session=db_session,
                source=source,
                extraction_result=extraction_result,
                yielded_node_ids={n.id for n in upserted_nodes},
            )
            prune_hierarchy_claims(
                db_session,
                redis_client,
                source=source,
                cc_pair_id=cc_pair_id,
                connector_id=connector_id,
                credential_id=credential_id,
                live_node_ids=live_node_ids,
            )
    except Exception as e:
        task_logger.exception(
            f"Pruning exceptioned: cc_pair={cc_pair_id} connector={connector_id} payload_id={payload_id}"
        )

        inc_pruning_failure(tenant_id, connector_type)

        # Back off so a failing prune isn't re-dispatched on the next beat.
        redis_connector.prune.set_failure_backoff()

        # Only reset (clears the fence + taskset) if cleanup tasks were never
        # fanned out. If they were, reset would orphan them (it doesn't revoke
        # them) and the next beat would re-enumerate and re-queue the whole set;
        # keeping the fence lets the monitor finalize the in-flight taskset, and
        # generator_failed makes it record a FAILED prune instead of a false success.
        fanned_out = redis_connector.prune.generator_complete is not None
        if fanned_out:
            # Marked first, so the monitor cannot finalize the taskset as a success meanwhile.
            redis_connector.prune.set_generator_failed()
        # The error lands while the fence still holds, so a prune queued
        # meanwhile cannot become the latest record and take it. A failed write
        # must not keep the fence up.
        try:
            with get_session_with_current_tenant() as db_session:
                record_sync_record_error(
                    db_session,
                    entity_id=cc_pair_id,
                    sync_type=SyncType.PRUNING,
                    error_message=format_error_for_logging(e),
                    finish=not fanned_out,
                )
        except Exception:
            task_logger.exception(
                f"Pruning error not recorded: cc_pair={cc_pair_id} payload_id={payload_id}"
            )
        if not fanned_out:
            # Nothing finalizes a prune that never fanned out, so it ends here.
            redis_connector.prune.reset()

        raise e
    finally:
        if lock.owned():
            lock.release()

    task_logger.info(
        f"Pruning generator finished: cc_pair={cc_pair_id} payload_id={payload_id}"
    )


"""Monitoring pruning utils"""


def monitor_ccpair_pruning_taskset(
    tenant_id: str,
    key_bytes: bytes,
    r: TenantRedisClient,
    db_session: Session,
) -> None:
    fence_key = key_bytes.decode("utf-8")
    cc_pair_id_str = RedisConnector.get_id_from_fence_key(fence_key)
    if cc_pair_id_str is None:
        task_logger.warning(
            f"monitor_ccpair_pruning_taskset: could not parse cc_pair_id from {fence_key}"
        )
        return

    cc_pair_id = int(cc_pair_id_str)

    redis_connector = RedisConnector(tenant_id, cc_pair_id)
    if not redis_connector.prune.fenced:
        return

    initial = redis_connector.prune.generator_complete
    if initial is None:
        return

    # Check if the taskset still exists in Redis without reading its size.
    # redis.exists() is O(1) and very cheap, whereas scard() on a large taskset
    # (1M+ items during a big pruning fan-out) was OOMKilling the monitoring
    # pod. Mirrors the deletion-side fix in #11155.
    if r.exists(redis_connector.prune.taskset_key):
        task_logger.info(
            f"Connector pruning progress: cc_pair={cc_pair_id} initial={initial}"
        )
        return

    # A generator that threw after fan-out still drains its tasks; record FAILED
    # so the prune retries after the backoff instead of advancing last_pruned.
    failed = redis_connector.prune.generator_failed
    # Read before any commit, so a Redis error here leaves nothing half done.
    failed_docs = redis_connector.prune.failed_docs
    if failed:
        task_logger.warning(
            f"Connector pruning failed after fan-out: cc_pair={cc_pair_id} num_pruned={initial}"
        )
    else:
        payload = redis_connector.prune.payload
        mark_ccpair_as_pruned(
            cc_pair_id,
            db_session,
            served_prune_request_at=payload.prune_requested_at if payload else None,
        )
        redis_connector.prune.clear_failure_backoff()
        task_logger.info(
            f"Connector pruning finished: cc_pair={cc_pair_id} num_pruned={initial}"
        )

    update_sync_record_status(
        db_session=db_session,
        entity_id=cc_pair_id,
        sync_type=SyncType.PRUNING,
        sync_status=SyncStatus.FAILED if failed else SyncStatus.SUCCESS,
        num_docs_synced=initial,
        num_docs_failed=failed_docs,
    )

    redis_connector.prune.taskset_clear()
    redis_connector.prune.generator_clear()
    redis_connector.prune.set_fence(None)

    # Orphan tags can only appear when the prune actually removed documents.
    # All prior DB writes in this session are already committed
    # (mark_ccpair_as_pruned / update_sync_record_status commit internally),
    # so the per-batch commits of the drain are safe here.
    if initial > 0:
        sweep_orphan_tags(r, db_session)


def sweep_orphan_tags(r: TenantRedisClient, db_session: Session) -> None:
    """Drains orphan tags unless a sweep for this tenant is already running.

    A slow sweep outlives check_for_pruning's beat lock, so the next completed
    prune would start a second one against the same rows. The running sweep
    drains everything, so the later caller skips. The lock expires after an
    hour, so a sweep past that may overlap once. The drain is idempotent."""
    lock: RedisLock = r.lock(
        OnyxRedisLocks.ORPHAN_TAG_SWEEP_LOCK,
        timeout=CELERY_PRUNING_LOCK_TIMEOUT,
    )
    pending: str = OnyxRedisSignals.ORPHAN_TAG_SWEEP_PENDING
    if not lock.acquire(blocking=False):
        # The running sweep drains again before it releases the lock, so
        # orphans created after its last query are not left for the next prune.
        r.set(pending, 1, ex=CELERY_PRUNING_LOCK_TIMEOUT)
        task_logger.info("Orphan tag sweep already running, skipping")
        return

    try:
        r.delete(pending)
        delete_orphan_tags_batched(db_session)
        while r.delete(pending):
            delete_orphan_tags_batched(db_session)
    finally:
        if lock.owned():
            lock.release()


def fail_orphaned_prune_records(reason: str, cc_pair_id: int | None = None) -> None:
    """Ends the running prune records (one pair's, or every pair's) whose fence
    is being reset. Otherwise a record stays IN_PROGRESS, with no reason, until
    the next prune cancels it. Call it before the reset: the fence still blocks
    a new prune, whose fresh record must not be the one failed."""
    with get_session_with_current_tenant() as db_session:
        failed_ids = fail_in_progress_sync_records(
            db_session, SyncType.PRUNING, reason, entity_id=cc_pair_id
        )
    if failed_ids:
        task_logger.warning(
            f"Failed prune records whose fence was reset: cc_pair={cc_pair_id} sync_records={failed_ids}"
        )


def drop_expired_prune(
    redis_connector: RedisConnector, r: TenantRedisClient, payload_id: str
) -> None:
    """Drops a prune whose generator expired before a worker took it. Its sync
    record is deleted, not failed: the prune never ran, so it is not one of the
    three attempts on the pair's prune request, and the beat dispatches again.
    Under the dispatch lock, a prune an API call starts meanwhile keeps its
    fence and record. Under the pair's row lock, which the generator holds
    while it marks the start, a generator that a worker took just before the
    expiry either has marked the start, and is kept, or finds the fence gone
    and stops. The row lock holds until the fence is reset. The delete runs
    first, so a failed write keeps the fence up."""
    lock: RedisLock = r.lock(
        PRUNE_DISPATCH_LOCK_NAME, timeout=PRUNE_DISPATCH_LOCK_TIMEOUT
    )
    if not lock.acquire(blocking_timeout=PRUNE_DISPATCH_LOCK_TIMEOUT / 2):
        return
    try:
        with get_session_with_current_tenant() as db_session:
            lock_connector_credential_pair_row(db_session, redis_connector.cc_pair_id)
            payload = redis_connector.prune.payload
            if not payload or payload.id != payload_id or payload.started:
                return
            deleted_ids = delete_in_progress_sync_records__no_commit(
                db_session, SyncType.PRUNING, redis_connector.cc_pair_id
            )
            redis_connector.prune.reset()
            db_session.commit()
    finally:
        if lock.owned():
            lock.release()
    task_logger.warning(
        f"Dropped a prune whose generator expired in the queue: "
        f"cc_pair={redis_connector.cc_pair_id} sync_records={deleted_ids}"
    )


def reset_prune_fences_on_startup(r: TenantRedisClient) -> None:
    """Fails every running prune record, then clears every prune fence. Holds
    the dispatch lock throughout, so a prune an API call starts meanwhile is
    neither failed before its fence exists nor left running without one."""
    lock: RedisLock = r.lock(
        PRUNE_DISPATCH_LOCK_NAME, timeout=PRUNE_STARTUP_RESET_LOCK_TIMEOUT
    )
    with lock:
        fail_orphaned_prune_records(PRUNE_LOST_ON_RESTART_MSG)
        lock.reacquire()
        RedisConnectorPrune.reset_all(r)


def validate_pruning_fences(
    tenant_id: str,
    r: TenantRedisClient,
    r_replica: TenantRedisClient,
    r_celery: Redis,
    lock_beat: RedisLock,
) -> None:
    # building lookup table can be expensive, so we won't bother
    # validating until the queue is small
    PERMISSION_SYNC_VALIDATION_MAX_QUEUE_LEN = 1024

    queue_len = celery_get_queue_length(OnyxCeleryQueues.CONNECTOR_DELETION, r_celery)
    if queue_len > PERMISSION_SYNC_VALIDATION_MAX_QUEUE_LEN:
        return

    # the queue for a single pruning generator task
    reserved_generator_tasks = celery_get_unacked_task_ids(
        OnyxCeleryQueues.CONNECTOR_PRUNING, r_celery
    )

    # the queue for a reasonably large set of lightweight deletion tasks
    queued_upsert_tasks = celery_get_queued_task_ids(
        OnyxCeleryQueues.CONNECTOR_DELETION, r_celery
    )

    # Use replica for this because the worst thing that happens
    # is that we don't run the validation on this pass
    keys = cast(set[Any], r_replica.smembers(OnyxRedisConstants.ACTIVE_FENCES))
    for key in keys:
        key_bytes = cast(bytes, key)
        key_str = key_bytes.decode("utf-8")
        if not key_str.startswith(RedisConnectorPrune.FENCE_PREFIX):
            continue

        validate_pruning_fence(
            tenant_id,
            key_bytes,
            reserved_generator_tasks,
            queued_upsert_tasks,
            r,
            r_celery,
        )

        lock_beat.reacquire()

    return


def validate_pruning_fence(
    tenant_id: str,
    key_bytes: bytes,
    reserved_tasks: set[str],
    queued_tasks: set[str],
    r: TenantRedisClient,
    r_celery: Redis,
) -> None:
    """See validate_indexing_fence for an overall idea of validation flows.

    queued_tasks: the celery queue of lightweight permission sync tasks
    reserved_tasks: prefetched tasks for sync task generator
    """
    # if the fence doesn't exist, there's nothing to do
    fence_key = key_bytes.decode("utf-8")
    cc_pair_id_str = RedisConnector.get_id_from_fence_key(fence_key)
    if cc_pair_id_str is None:
        task_logger.warning(
            f"validate_pruning_fence - could not parse id from {fence_key}"
        )
        return

    cc_pair_id = int(cc_pair_id_str)
    # parse out metadata and initialize the helper class with it
    redis_connector = RedisConnector(tenant_id, int(cc_pair_id))

    # check to see if the fence/payload exists
    if not redis_connector.prune.fenced:
        return

    # in the cloud, the payload format may have changed ...
    # it's a little sloppy, but just reset the fence for now if that happens
    # TODO: add intentional cleanup/abort logic
    try:
        payload = redis_connector.prune.payload
    except ValidationError:
        task_logger.exception(
            "validate_pruning_fence - "
            "Resetting fence because fence schema is out of date: "
            f"cc_pair={cc_pair_id} "
            f"fence={fence_key}"
        )

        fail_orphaned_prune_records(PRUNE_LOST_STALE_FENCE_MSG, cc_pair_id)
        redis_connector.prune.reset()
        return

    if not payload:
        return

    if not payload.celery_task_id:
        return

    # Celery drops an expired message only when a worker takes it. Until then
    # the generator stays in the queue, and its fence holds off every other
    # prune.
    if payload.started is None and datetime.now(timezone.utc) > (
        payload.submitted
        + timedelta(seconds=PRUNING_GENERATOR_TASK_EXPIRES)
        + PRUNE_GENERATOR_EXPIRY_GRACE
    ):
        drop_expired_prune(redis_connector, r, payload.id)
        return

    # OK, there's actually something for us to validate

    # either the generator task must be in flight or its subtasks must be
    found = celery_find_task(
        payload.celery_task_id,
        OnyxCeleryQueues.CONNECTOR_PRUNING,
        r_celery,
    )
    if found:
        # the celery task exists in the redis queue
        redis_connector.prune.set_active()
        return

    if payload.celery_task_id in reserved_tasks:
        # the celery task was prefetched and is reserved within a worker
        redis_connector.prune.set_active()
        return

    # look up every task in the current taskset in the celery queue
    # every entry in the taskset should have an associated entry in the celery task queue
    # because we get the celery tasks first, the entries in our own pruning taskset
    # should be roughly a subset of the tasks in celery

    # this check isn't very exact, but should be sufficient over a period of time
    # A single successful check over some number of attempts is sufficient.

    # TODO: if the number of tasks in celery is much lower than than the taskset length
    # we might be able to shortcut the lookup since by definition some of the tasks
    # must not exist in celery.

    tasks_scanned = 0
    tasks_not_in_celery = 0  # a non-zero number after completing our check is bad

    for member in r.sscan_iter(redis_connector.prune.taskset_key):
        tasks_scanned += 1

        member_str = member.decode("utf-8")
        if member_str in queued_tasks:
            continue

        if member_str in reserved_tasks:
            continue

        tasks_not_in_celery += 1

    task_logger.info(
        f"validate_pruning_fence task check: tasks_scanned={tasks_scanned} tasks_not_in_celery={tasks_not_in_celery}"
    )

    # we're active if there are still tasks to run and those tasks all exist in celery
    if tasks_scanned > 0 and tasks_not_in_celery == 0:
        redis_connector.prune.set_active()
        return

    # we may want to enable this check if using the active task list somehow isn't good enough
    # if redis_connector_index.generator_locked():
    #     logger.info(f"{payload.celery_task_id} is currently executing.")

    # if we get here, we didn't find any direct indication that the associated celery tasks exist,
    # but they still might be there due to gaps in our ability to check states during transitions
    # Checking the active signal safeguards us against these transition periods
    # (which has a duration that allows us to bridge those gaps)
    if redis_connector.prune.active():
        return

    # celery tasks don't exist and the active signal has expired, possibly due to a crash. Clean it up.
    task_logger.warning(
        "validate_pruning_fence - "
        "Resetting fence because no associated celery tasks were found: "
        f"cc_pair={cc_pair_id} "
        f"fence={fence_key} "
        f"payload_id={payload.id}"
    )

    fail_orphaned_prune_records(PRUNE_LOST_TASK_MSG, cc_pair_id)
    redis_connector.prune.reset()
    return
