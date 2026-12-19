from collections import Counter
from datetime import datetime, timezone
from typing import Any

from celery import Celery

# no-direct-redis: allow type of the Celery broker client
from redis import Redis

from ee.onyx.server.service_status.models import (
    CeleryQueue,
    CeleryStatus,
    CeleryWorker,
    RunningTask,
    WaitingTaskCount,
)
from onyx.background.celery.celery_redis import celery_peek_queue
from onyx.configs.constants import OnyxCeleryQueues

# A broadcast waits this long for replies. The calls after the first stop
# when every worker that answered the first one has replied.
INSPECT_TIMEOUT_SECONDS = 1.0
# The most messages of one queue that the task breakdown reads.
QUEUE_READ_LIMIT = 200


def _known_queues() -> set[str]:
    return {
        value
        for key, value in vars(OnyxCeleryQueues).items()
        if not key.startswith("_") and isinstance(value, str)
    }


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, (int, float)):
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc)


def _read_workers(app: Celery) -> list[CeleryWorker]:
    stats = app.control.inspect(timeout=INSPECT_TIMEOUT_SECONDS).stats() or {}
    if not stats:
        return []

    # Only the workers that answered get these calls, so a worker that missed
    # the first deadline cannot take the place of one that answered it.
    inspect = app.control.inspect(
        timeout=INSPECT_TIMEOUT_SECONDS,
        destination=list(stats),
        limit=len(stats),
    )
    active_queues = inspect.active_queues() or {}
    active = inspect.active() or {}
    reserved = inspect.reserved() or {}

    workers: list[CeleryWorker] = []
    for name in sorted(set(stats) | set(active_queues)):
        pool = stats.get(name, {}).get("pool", {})
        concurrency = pool.get("max-concurrency")
        workers.append(
            CeleryWorker(
                name=name,
                concurrency=concurrency if isinstance(concurrency, int) else None,
                queues_known=name in active_queues,
                queues=sorted(queue["name"] for queue in active_queues.get(name, [])),
                running=[
                    RunningTask(
                        task_name=task.get("name") or "",
                        started_at=_timestamp(task.get("time_start")),
                    )
                    for task in active.get(name, [])
                ],
                reserved_count=len(reserved.get(name, [])),
            )
        )
    return workers


def _is_expired(headers: dict[str, Any], now: datetime) -> bool:
    expires = headers.get("expires")
    if not isinstance(expires, str):
        return False
    try:
        return datetime.fromisoformat(expires) < now
    except ValueError:
        return False


def _read_queue(
    name: str, worker_names: list[str], r: Redis, now: datetime
) -> CeleryQueue:
    peek = celery_peek_queue(name, r, QUEUE_READ_LIMIT)

    counts: Counter[str] = Counter()
    expired: Counter[str] = Counter()
    for message in peek.messages:
        headers = message.get("headers") or {}
        task_name = headers.get("task") or ""
        counts[task_name] += 1
        if _is_expired(headers, now):
            expired[task_name] += 1

    enqueued = [
        at
        for message in peek.oldest_messages
        if (at := _timestamp((message.get("headers") or {}).get("enqueued_at")))
        is not None
    ]

    return CeleryQueue(
        name=name,
        waiting_count=peek.waiting_count,
        oldest_enqueued_at=min(enqueued) if enqueued else None,
        waiting_tasks=[
            WaitingTaskCount(
                task_name=task_name, count=count, expired_count=expired[task_name]
            )
            for task_name, count in counts.most_common()
        ],
        read_count=len(peek.messages),
        worker_names=worker_names,
    )


def collect_celery_status(app: Celery, r: Redis) -> CeleryStatus:
    """The live workers, the queues each one reads, and the tasks that wait
    in each queue. A worker that does not answer in time is left out."""
    workers = _read_workers(app)
    readers: dict[str, list[str]] = {}
    for worker in workers:
        for queue in worker.queues:
            readers.setdefault(queue, []).append(worker.name)

    now = datetime.now(timezone.utc)
    queues = [
        _read_queue(name, readers.get(name, []), r, now)
        for name in _known_queues() | set(readers)
    ]
    queues.sort(key=lambda queue: (-queue.waiting_count, queue.name))
    return CeleryStatus(checked_at=now, workers=workers, queues=queues)
