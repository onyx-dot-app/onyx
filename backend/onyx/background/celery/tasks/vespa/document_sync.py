import time
from itertools import islice
from typing import cast

from celery import Celery
from redis import Redis
from redis.lock import Lock as RedisLock
from sqlalchemy.orm import Session

from onyx.background.celery.celery_redis import celery_get_queue_length
from onyx.configs.constants import (
    CELERY_DOCUMENT_SYNC_TASK_EXPIRES,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxRedisConstants,
)
from onyx.db.document import (
    construct_document_id_select_by_needs_sync_or_secondary_pending,
    count_documents_by_needs_sync_or_secondary_pending,
    count_secondary_only_sync_pending_documents,
    stream_document_ids_with_secondary_pending,
)
from onyx.db.port_attempt import any_future_port_in_progress
from onyx.redis.redis_document_set import RedisDocumentSet
from onyx.redis.redis_metadata_sync import (
    has_running_metadata_sync_task,
    metadata_sync_progress_key,
    send_metadata_sync_tasks,
)
from onyx.redis.redis_object_helper import delete_fence_and_taskset
from onyx.redis.redis_tenant_work_gating import maybe_mark_tenant_active
from onyx.redis.redis_usergroup import RedisUserGroup
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.utils.logger import setup_logger

DOCUMENT_SYNC_PREFIX = "documentsync"
DOCUMENT_SYNC_FENCE_KEY = f"{DOCUMENT_SYNC_PREFIX}_fence"
DOCUMENT_SYNC_TASKSET_KEY = f"{DOCUMENT_SYNC_PREFIX}_taskset"
FENCE_TTL = 7 * 24 * 60 * 60  # 7 days - defensive TTL to prevent memory leaks
TASKSET_TTL = FENCE_TTL
# Longer than the longest wait between two tries of a task (64 s), because a task
# that waits does not count as running. Short, because lost tasks of the check for
# stale documents hold back each access change of the tenant.
METADATA_SYNC_STALL_SECONDS = 90
_PROGRESS_TTL = 24 * 60 * 60

logger = setup_logger()


def is_document_sync_fenced(r: TenantRedisClient) -> bool:
    """Check if document sync tasks are currently in progress."""
    return bool(r.exists(DOCUMENT_SYNC_FENCE_KEY))


def get_document_sync_payload(r: TenantRedisClient) -> int | None:
    """Get the initial number of documents that were queued."""
    bytes_result = r.get(DOCUMENT_SYNC_FENCE_KEY)
    if bytes_result is None:
        return None
    return int(cast(int, bytes_result))


def get_document_sync_remaining(r: TenantRedisClient) -> int:
    """Get the number of tasks still pending completion."""
    return r.scard(DOCUMENT_SYNC_TASKSET_KEY)


def set_document_sync_fence(r: TenantRedisClient, payload: int | None) -> None:
    """Set up the fence and register with active fences."""
    if payload is None:
        r.srem(OnyxRedisConstants.ACTIVE_FENCES, DOCUMENT_SYNC_FENCE_KEY)
        r.delete(DOCUMENT_SYNC_FENCE_KEY)
        return

    r.set(DOCUMENT_SYNC_FENCE_KEY, payload, ex=FENCE_TTL)
    r.sadd(OnyxRedisConstants.ACTIVE_FENCES, DOCUMENT_SYNC_FENCE_KEY)


def reset_document_sync(r: TenantRedisClient) -> None:
    """Reset all document sync tracking data."""
    delete_fence_and_taskset(r, DOCUMENT_SYNC_FENCE_KEY, DOCUMENT_SYNC_TASKSET_KEY)


def get_metadata_sync_taskset_key(fence_key: str) -> str | None:
    """The taskset of a metadata sync fence. None for the fence of other work."""
    for fence_prefix, taskset_prefix in (
        (DOCUMENT_SYNC_FENCE_KEY, DOCUMENT_SYNC_TASKSET_KEY),
        (RedisDocumentSet.FENCE_PREFIX, RedisDocumentSet.TASKSET_PREFIX),
        (RedisUserGroup.FENCE_PREFIX, RedisUserGroup.TASKSET_PREFIX),
    ):
        if fence_key.startswith(fence_prefix):
            return taskset_prefix + fence_key.removeprefix(fence_prefix)
    return None


def get_taskset_key_of_metadata_sync_task(task_id: str) -> str | None:
    """The taskset that the prefix of the task id names. None for other tasks."""
    if task_id.startswith(f"{DOCUMENT_SYNC_PREFIX}_"):
        return DOCUMENT_SYNC_TASKSET_KEY
    for sync in (RedisDocumentSet, RedisUserGroup):
        if task_id.startswith(f"{sync.PREFIX}_"):
            object_id = sync.get_id_from_task_id(task_id)
            return f"{sync.TASKSET_PREFIX}_{object_id}" if object_id else None
    return None


def is_dropped_metadata_sync_task(r: TenantRedisClient, task_id: str) -> bool:
    """Whether the taskset of the task does not hold it any more. The producer adds
    a task before it sends it. So the sync was reset or sent again since, and a newer
    copy does the work. If this task started before and was killed, the check already
    marked its documents (iterate_killed_metadata_sync_tasks).

    A dropped task must not run. A worker can hold many of them ahead of their newer
    copies, and those would then look lost too and be reset again."""
    taskset_key = get_taskset_key_of_metadata_sync_task(task_id)
    return taskset_key is not None and not r.sismember(taskset_key, task_id)


def reset_stalled_metadata_sync(
    r: TenantRedisClient,
    broker: Redis,
    fence_key: str,
    taskset_key: str,
    lock: RedisLock,
) -> bool:
    """Drops the fence of a sync whose tasks are lost, for example with a killed
    worker. The broker sends such a task again only after its visibility timeout,
    and until then the fence stops each new sync. The next check then sends the
    work again: the documents, set or group are still not synced.

    A sync is stalled when its taskset did not change for
    METADATA_SYNC_STALL_SECONDS, no task waits in the queue, and none of its tasks
    runs. Without the last two conditions, a slow worker or a slow index would get
    more copies on each reset, and the fence would never end. A task that still
    runs after a reset is harmless, because each task writes the current state. One
    that did not start yet does nothing (is_dropped_metadata_sync_task)."""
    remaining = r.scard(taskset_key)
    if remaining == 0:
        return False

    now = time.time()
    progress = r.get(metadata_sync_progress_key(taskset_key))
    last_remaining, _, since = (progress or b"").decode().partition(":")
    if last_remaining != str(remaining):
        r.set(
            metadata_sync_progress_key(taskset_key),
            f"{remaining}:{now}",
            ex=_PROGRESS_TTL,
        )
        return False
    if now - float(since) < METADATA_SYNC_STALL_SECONDS:
        return False
    if celery_get_queue_length(OnyxCeleryQueues.VESPA_METADATA_SYNC, broker):
        return False
    if has_running_metadata_sync_task(r, taskset_key):
        return False

    logger.warning(
        "Metadata sync stalled, resetting its fence: fence=%s remaining_tasks=%s",
        fence_key,
        remaining,
    )
    # Raises when another check took the lock. The keys can then belong to a new sync.
    lock.reacquire()
    delete_fence_and_taskset(r, fence_key, taskset_key)
    return True


def generate_document_sync_tasks(
    r: TenantRedisClient,
    max_docs: int,
    celery_app: Celery,
    db_session: Session,
    lock: RedisLock,
    tenant_id: str,
) -> int:
    """Queues sync tasks for up to max_docs documents that need syncing. Returns
    the number of documents queued."""
    stmt = construct_document_id_select_by_needs_sync_or_secondary_pending()
    port_running = any_future_port_in_progress(db_session)
    # The backlog>0 guard keeps "no active port" from also matching normal steady
    # state, which would wrongly demote every needs_sync to LOW.
    draining_for_flip = (
        not port_running and count_secondary_only_sync_pending_documents(db_session) > 0
    )

    needs_sync_ids: list[str] = []
    secondary_pending_ids: list[str] = []
    for doc_id, is_secondary_pending in islice(
        stream_document_ids_with_secondary_pending(db_session, stmt), max_docs
    ):
        (secondary_pending_ids if is_secondary_pending else needs_sync_ids).append(
            doc_id
        )

    # Deferred FUTURE sync: LOW mid-port (may not be in FUTURE yet; don't
    # starve needs_sync), HIGH post-port since that drain gates the flip —
    # which is also why needs_sync yields to LOW during it.
    batches = (
        (
            needs_sync_ids,
            OnyxCeleryPriority.LOW if draining_for_flip else OnyxCeleryPriority.MEDIUM,
        ),
        (
            secondary_pending_ids,
            OnyxCeleryPriority.LOW if port_running else OnyxCeleryPriority.HIGH,
        ),
    )
    return sum(
        send_metadata_sync_tasks(
            db_session=db_session,
            document_ids=document_ids,
            celery_app=celery_app,
            redis_client=r,
            lock=lock,
            tenant_id=tenant_id,
            task_id_prefix=DOCUMENT_SYNC_PREFIX,
            taskset_key=DOCUMENT_SYNC_TASKSET_KEY,
            taskset_ttl=TASKSET_TTL,
            priority=priority,
            expires=CELERY_DOCUMENT_SYNC_TASK_EXPIRES,
            mark_modified=False,
        )
        for document_ids, priority in batches
    )


def try_generate_stale_document_sync_tasks(
    celery_app: Celery,
    max_docs: int,
    db_session: Session,
    r: TenantRedisClient,
    lock_beat: RedisLock,
    tenant_id: str,
) -> int | None:
    if is_document_sync_fenced(r):
        return None

    stale_doc_count = count_documents_by_needs_sync_or_secondary_pending(db_session)
    if stale_doc_count == 0:
        logger.info("No stale documents found. Skipping sync tasks generation.")
        return None

    # Tenant-work-gating hook: refresh this tenant's active-set membership
    # whenever vespa sync actually has stale docs to dispatch.
    maybe_mark_tenant_active(tenant_id, caller="vespa_sync")

    logger.info(
        "Stale documents found (at least %s). Generating sync tasks in one batch.",
        stale_doc_count,
    )

    logger.info("generate_document_sync_tasks starting for all documents.")

    num_docs = generate_document_sync_tasks(
        r, max_docs, celery_app, db_session, lock_beat, tenant_id
    )

    logger.info(
        "generate_document_sync_tasks finished: docs_queued=%s max_docs=%s",
        num_docs,
        max_docs,
    )

    set_document_sync_fence(r, num_docs)
    return num_docs
