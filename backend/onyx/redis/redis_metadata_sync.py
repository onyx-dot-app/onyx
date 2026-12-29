import contextlib
import time
from collections.abc import Generator, Sequence
from uuid import uuid4

from celery import Celery
from redis.lock import Lock as RedisLock
from sqlalchemy.orm import Session

from onyx.configs.constants import (
    CELERY_DOCUMENT_SYNC_BEAT_LOCK_TIMEOUT,
    DOCUMENT_METADATA_SYNC_BATCH_SIZE,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.document import mark_document_ids_for_sync__no_commit
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.utils.batching import batch_generator
from onyx.utils.lease_heartbeat import LeaseHeartbeat

_RUNNING_TASK_LEASE_S = 3 * 60
_RUNNING_TASK_RENEW_INTERVAL_S = 60
# A task whose thread hangs then stops to count as running.
_RUNNING_TASK_MAX_DURATION_S = 2 * 60 * 60


def metadata_sync_progress_key(taskset_key: str) -> str:
    """Where the monitor keeps the last change of the taskset."""
    return f"{taskset_key}_progress"


def _running_task_key(task_id: str) -> str:
    return f"metadata_sync_running:{task_id}"


@contextlib.contextmanager
def metadata_sync_task_running(
    redis_client: TenantRedisClient, task_id: str
) -> Generator[None, None, None]:
    """Shows that the task still works, for as long as the block runs. A batch has
    no upper time limit: it can need one index request for each document, and each
    one can take up to the client timeout."""

    def renew() -> bool:
        redis_client.set(_running_task_key(task_id), 1, ex=_RUNNING_TASK_LEASE_S)
        return True

    renew()
    with LeaseHeartbeat(
        name=f"metadata sync task {task_id}",
        renew=renew,
        interval=_RUNNING_TASK_RENEW_INTERVAL_S,
        max_silence=_RUNNING_TASK_LEASE_S,
        max_duration=_RUNNING_TASK_MAX_DURATION_S,
    ):
        yield


def has_running_metadata_sync_task(
    redis_client: TenantRedisClient, taskset_key: str
) -> bool:
    task_ids = redis_client.smembers(taskset_key)
    return bool(task_ids) and bool(
        redis_client.exists(
            *(_running_task_key(task_id.decode()) for task_id in task_ids)
        )
    )


def send_metadata_sync_tasks(
    *,
    db_session: Session,
    document_ids: Sequence[str],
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
    The check for stale documents then recovers what a task does not finish.

    Commits ``db_session`` before each send, so no transaction stays open while
    the tasks are sent. ``document_ids`` must not be a result that still streams
    on it."""
    # A former sync of the same set or group can have left one.
    redis_client.delete(metadata_sync_progress_key(taskset_key))
    last_lock_time: float | None = None
    num_docs = 0

    for batch in batch_generator(document_ids, DOCUMENT_METADATA_SYNC_BATCH_SIZE):
        if mark_modified:
            mark_document_ids_for_sync__no_commit(db_session, batch)
        db_session.commit()

        # After the mark, which can wait for row locks. The first batch always
        # renews, because the read of the ids can outlast the lease.
        current_time = time.monotonic()
        if (
            last_lock_time is None
            or current_time - last_lock_time
            >= CELERY_DOCUMENT_SYNC_BEAT_LOCK_TIMEOUT / 4
        ):
            lock.reacquire()
            last_lock_time = current_time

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
