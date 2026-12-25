import time
from collections.abc import Iterable
from uuid import uuid4

from celery import Celery
from redis.lock import Lock as RedisLock

from onyx.configs.constants import (
    CELERY_DOCUMENT_SYNC_BEAT_LOCK_TIMEOUT,
    DOCUMENT_METADATA_SYNC_BATCH_SIZE,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.document import mark_document_ids_for_sync__no_commit
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.utils.batching import batch_generator


def send_metadata_sync_tasks(
    *,
    document_ids: Iterable[str],
    celery_app: Celery,
    redis_client: TenantRedisClient,
    lock: RedisLock,
    tenant_id: str,
    task_id_prefix: str,
    taskset_key: str,
    taskset_ttl: int,
    priority: OnyxCeleryPriority,
    expires: int | None,
    mark_modified: bool,
) -> int:
    """Queues the metadata sync of the documents, one task for each batch, and
    tracks the tasks in the taskset. Returns the number of documents queued.

    ``mark_modified``: for documents that are not stale yet. A taskset also drains
    when a task fails, so the row must say that the document still needs a sync.
    The check for stale documents then recovers what a task does not finish."""
    last_lock_time = time.monotonic()
    num_docs = 0

    for batch in batch_generator(document_ids, DOCUMENT_METADATA_SYNC_BATCH_SIZE):
        current_time = time.monotonic()
        if current_time - last_lock_time >= CELERY_DOCUMENT_SYNC_BEAT_LOCK_TIMEOUT / 4:
            lock.reacquire()
            last_lock_time = current_time

        if mark_modified:
            # Its own session: a commit would close the cursor that streams the ids.
            with get_session_with_current_tenant() as db_session:
                mark_document_ids_for_sync__no_commit(db_session, batch)
                db_session.commit()

        # The prefix of the task id names the taskset that the finished task
        # leaves, e.g. "documentset_1_6dd32ded3-00aa-4884-8b21-42f8332e7fac".
        custom_task_id = f"{task_id_prefix}_{uuid4()}"

        # add to the set BEFORE creating the task.
        redis_client.sadd(taskset_key, custom_task_id)
        redis_client.expire(taskset_key, taskset_ttl)

        celery_app.send_task(
            OnyxCeleryTask.DOCUMENT_INDEX_METADATA_SYNC_TASK,
            kwargs={"document_ids": batch, "tenant_id": tenant_id},
            queue=OnyxCeleryQueues.VESPA_METADATA_SYNC,
            task_id=custom_task_id,
            priority=priority,
            expires=expires,
            ignore_result=True,
        )
        num_docs += len(batch)

    return num_docs
