import time
from typing import cast
from uuid import uuid4

from celery import Celery
from redis.lock import Lock as RedisLock
from sqlalchemy.orm import Session

from onyx.configs.constants import (
    CELERY_DOCUMENT_SYNC_BEAT_LOCK_TIMEOUT,
    CELERY_DOCUMENT_SYNC_TASK_EXPIRES,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
    OnyxRedisConstants,
)
from onyx.db.document import (
    construct_document_id_select_by_needs_sync_or_secondary_pending,
    count_documents_by_needs_sync_or_secondary_pending,
    count_secondary_only_sync_pending_documents,
    stream_document_ids_with_secondary_pending,
)
from onyx.db.port_attempt import any_future_port_in_progress
from onyx.redis.redis_tenant_work_gating import maybe_mark_tenant_active
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.utils.logger import setup_logger

DOCUMENT_SYNC_PREFIX = "documentsync"
DOCUMENT_SYNC_FENCE_KEY = f"{DOCUMENT_SYNC_PREFIX}_fence"
DOCUMENT_SYNC_TASKSET_KEY = f"{DOCUMENT_SYNC_PREFIX}_taskset"
FENCE_TTL = 7 * 24 * 60 * 60
TASKSET_TTL = FENCE_TTL

logger = setup_logger()


def is_document_sync_fenced(r: TenantRedisClient) -> bool:
    """Check if document sync tasks are currently in progress."""
    return bool(r.exists(DOCUMENT_SYNC_FENCE_KEY))


def get_document_sync_payload(r: TenantRedisClient) -> int | None:
    """Get the initial number of tasks that were created."""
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


def delete_document_sync_taskset(r: TenantRedisClient) -> None:
    """Clear the document sync taskset."""
    r.delete(DOCUMENT_SYNC_TASKSET_KEY)


def reset_document_sync(r: TenantRedisClient) -> None:
    """Reset all document sync tracking data."""
    r.srem(OnyxRedisConstants.ACTIVE_FENCES, DOCUMENT_SYNC_FENCE_KEY)
    r.delete(DOCUMENT_SYNC_TASKSET_KEY)
    r.delete(DOCUMENT_SYNC_FENCE_KEY)


def generate_document_sync_tasks(
    r: TenantRedisClient,
    max_tasks: int,
    celery_app: Celery,
    db_session: Session,
    lock: RedisLock,
    tenant_id: str,
) -> tuple[int, int]:
    """Generate sync tasks for all documents that need syncing.

    Args:
        r: Redis client
        max_tasks: Maximum number of tasks to generate
        celery_app: Celery application instance
        db_session: Database session
        lock: Redis lock for coordination
        tenant_id: Tenant identifier

    Returns:
        tuple[int, int]: (tasks_generated, total_docs_found)
    """
    last_lock_time = time.monotonic()
    num_tasks_sent = 0
    num_docs = 0

    stmt = construct_document_id_select_by_needs_sync_or_secondary_pending()
    port_running = any_future_port_in_progress(db_session)
    draining_for_flip = (
        not port_running and count_secondary_only_sync_pending_documents(db_session) > 0
    )

    for doc_id, is_secondary_pending in stream_document_ids_with_secondary_pending(
        db_session, stmt
    ):
        doc_id = cast(str, doc_id)
        current_time = time.monotonic()

        if current_time - last_lock_time >= (
            CELERY_DOCUMENT_SYNC_BEAT_LOCK_TIMEOUT / 4
        ):
            lock.reacquire()
            last_lock_time = current_time

        num_docs += 1

        custom_task_id = f"{DOCUMENT_SYNC_PREFIX}_{uuid4()}"

        r.sadd(DOCUMENT_SYNC_TASKSET_KEY, custom_task_id)
        r.expire(DOCUMENT_SYNC_TASKSET_KEY, TASKSET_TTL)

        if is_secondary_pending:
            priority = (
                OnyxCeleryPriority.LOW if port_running else OnyxCeleryPriority.HIGH
            )
        elif draining_for_flip:
            priority = OnyxCeleryPriority.LOW
        else:
            priority = OnyxCeleryPriority.MEDIUM

        celery_app.send_task(
            OnyxCeleryTask.DOCUMENT_INDEX_METADATA_SYNC_TASK,
            kwargs={"document_id": doc_id, "tenant_id": tenant_id},
            queue=OnyxCeleryQueues.VESPA_METADATA_SYNC,
            task_id=custom_task_id,
            priority=priority,
            expires=CELERY_DOCUMENT_SYNC_TASK_EXPIRES,
            ignore_result=True,
        )

        num_tasks_sent += 1

        if num_tasks_sent >= max_tasks:
            break

    return num_tasks_sent, num_docs


def try_generate_stale_document_sync_tasks(
    celery_app: Celery,
    max_tasks: int,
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

    maybe_mark_tenant_active(tenant_id, caller="vespa_sync")

    logger.info(
        "Stale documents found (at least %s). Generating sync tasks in one batch.",
        stale_doc_count,
    )

    logger.info("generate_document_sync_tasks starting for all documents.")

    result = generate_document_sync_tasks(
        r, max_tasks, celery_app, db_session, lock_beat, tenant_id
    )

    if result is None:
        return None

    tasks_generated, total_docs = result

    if tasks_generated >= max_tasks:
        logger.info(
            "generate_document_sync_tasks reached the task generation limit: tasks_generated=%s max_tasks=%s",
            tasks_generated,
            max_tasks,
        )
    else:
        logger.info(
            "generate_document_sync_tasks finished for all documents. tasks_generated=%s total_docs_found=%s",
            tasks_generated,
            total_docs,
        )

    set_document_sync_fence(r, tasks_generated)
    return tasks_generated
