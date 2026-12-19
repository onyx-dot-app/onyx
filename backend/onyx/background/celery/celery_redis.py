# These are helper objects for tracking the keys we need to write in redis
import base64
import json
import threading
from typing import Any, cast

from celery import Celery
from pydantic import BaseModel
from redis import Redis

from onyx.background.celery.configs.base import CELERY_SEPARATOR
from onyx.configs.app_configs import (
    REDIS_DB_NUMBER_CELERY,
    REDIS_HEALTH_CHECK_INTERVAL,
    REDIS_POOL_MAX_CONNECTIONS,
    REDIS_SENTINEL_HOSTS,
    REDIS_SOCKET_TIMEOUT_KWARGS,
)
from onyx.configs.constants import REDIS_SOCKET_KEEPALIVE_OPTIONS, OnyxCeleryPriority
from onyx.redis.redis_pool import RedisPool

_broker_client: Redis | None = None
_broker_url: str | None = None
_broker_client_lock = threading.Lock()


def celery_get_broker_client(app: Celery) -> Redis:
    """Return a shared Redis client connected to the Celery broker DB.

    Uses a module-level singleton so all tasks on a worker share one
    connection instead of creating a new one per call. The client
    connects directly to the broker Redis DB (parsed from the broker URL).

    Thread-safe via lock — safe for use in Celery thread-pool workers.

    Usage:
        r_celery = celery_get_broker_client(self.app)
        length = celery_get_queue_length(queue, r_celery)
    """
    global _broker_client, _broker_url
    with _broker_client_lock:
        url = app.conf.broker_url
        if _broker_client is not None and _broker_url == url:
            try:
                _broker_client.ping()
                return _broker_client
            except Exception:
                try:
                    _broker_client.close()
                except Exception:
                    pass
                _broker_client = None
        elif _broker_client is not None:
            try:
                _broker_client.close()
            except Exception:
                pass
            _broker_client = None

        _broker_url = url
        # redis-py can't parse kombu's `sentinel://` URLs, so resolve the master
        # through the same Sentinel config the app Redis pool uses.
        if REDIS_SENTINEL_HOSTS and url.startswith("sentinel://"):
            _broker_client = Redis(
                connection_pool=RedisPool.create_pool(
                    db=REDIS_DB_NUMBER_CELERY,
                    max_connections=REDIS_POOL_MAX_CONNECTIONS,
                    replica=False,
                )
            )
            return _broker_client

        _broker_client = Redis.from_url(
            url,
            decode_responses=False,
            health_check_interval=REDIS_HEALTH_CHECK_INTERVAL,
            socket_keepalive=True,
            socket_keepalive_options=REDIS_SOCKET_KEEPALIVE_OPTIONS,
            retry_on_timeout=True,
            **REDIS_SOCKET_TIMEOUT_KWARGS,
        )
        return _broker_client


def celery_get_unacked_length(r: Redis) -> int:
    """Checking the unacked queue is useful because a non-zero length tells us there
    may be prefetched tasks.

    There can be other tasks in here besides indexing tasks, so this is mostly useful
    just to see if the task count is non zero.

    ref: https://blog.hikaru.run/2022/08/29/get-waiting-tasks-count-in-celery.html
    """
    length = cast(int, r.hlen("unacked"))
    return length


def celery_get_unacked_task_ids(queue: str, r: Redis) -> set[str]:
    """Gets the set of task id's matching the given queue in the unacked hash.

    Unacked entries belonging to the indexing queues are "prefetched", so this gives
    us crucial visibility as to what tasks are in that state.

    Uses a bytes-substring pre-filter to skip the json.loads call for entries
    whose serialized message doesn't even contain the queue name. With a large
    unacked backlog (10k+ entries) this avoids parsing tens of megabytes of
    JSON per call — the dominant memory cost on the monitoring worker.
    """
    tasks: set[str] = set()
    queue_marker = f'"{queue}"'.encode("utf-8")

    for _, v in r.hscan_iter("unacked"):
        v_bytes = cast(bytes, v)
        if queue_marker not in v_bytes:
            continue

        task = json.loads(v_bytes)
        task_description = task[0]
        task_queue = task[2]

        if task_queue != queue:
            continue

        task_id = task_description.get("headers", {}).get("id")
        if not task_id:
            continue

        # if the queue matches and we see the task_id, add it
        tasks.add(task_id)
    return tasks


def celery_get_queue_length(queue: str, r: Redis) -> int:
    """This is a redis specific way to get the length of a celery queue.
    It is priority aware and knows how to count across the multiple redis lists
    used to implement task prioritization.
    This operation is not atomic."""
    total_length = 0
    for i in range(len(OnyxCeleryPriority)):
        queue_name = queue
        if i > 0:
            queue_name += CELERY_SEPARATOR
            queue_name += str(i)

        length = r.llen(queue_name)
        total_length += cast(int, length)

    return total_length


def _priority_list_names(queue: str) -> list[str]:
    return [
        f"{queue}{CELERY_SEPARATOR}{priority}" if priority > 0 else queue
        for priority in range(len(OnyxCeleryPriority))
    ]


class QueuePeek(BaseModel):
    waiting_count: int
    # The oldest message of each priority list that has one.
    oldest_messages: list[dict[str, Any]]
    # The oldest messages, in the order that a worker reads them.
    messages: list[dict[str, Any]]


def celery_peek_queue(queue: str, r: Redis, limit: int) -> QueuePeek:
    """Reads a queue without changing it. `messages` holds at most `limit`
    messages, highest priority first. A message that is not JSON is skipped."""
    names = _priority_list_names(queue)
    pipe = r.pipeline(transaction=False)
    for name in names:
        pipe.llen(name)
        pipe.lindex(name, -1)
    replies = pipe.execute()
    lengths = [cast(int, length) for length in replies[0::2]]

    def parse(raw: bytes | None) -> dict[str, Any] | None:
        if raw is None:
            return None
        try:
            message = json.loads(raw)
        except ValueError:
            return None
        return message if isinstance(message, dict) else None

    oldest = [m for raw in replies[1::2] if (m := parse(raw)) is not None]

    # kombu pushes on the left and workers pop from the right, so the oldest
    # messages are at the end of each list.
    read: list[dict[str, Any]] = []
    for name, length in zip(names, lengths, strict=True):
        if len(read) >= limit:
            break
        if length == 0:
            continue
        count = min(length, limit - len(read))
        raws = cast(list[bytes], r.lrange(name, -count, -1))
        read.extend(m for raw in reversed(raws) if (m := parse(raw)) is not None)

    return QueuePeek(waiting_count=sum(lengths), oldest_messages=oldest, messages=read)


def celery_find_task(task_id: str, queue: str, r: Redis) -> int:
    """This is a redis specific way to find a task for a particular queue in redis.
    It is priority aware and knows how to look through the multiple redis lists
    used to implement task prioritization.
    This operation is not atomic.

    This is a linear search O(n) ... so be careful using it when the task queues can be larger.

    Returns true if the id is in the queue, False if not.
    """
    for priority in range(len(OnyxCeleryPriority)):
        queue_name = f"{queue}{CELERY_SEPARATOR}{priority}" if priority > 0 else queue

        tasks = cast(list[bytes], r.lrange(queue_name, 0, -1))
        for task in tasks:
            task_dict: dict[str, Any] = json.loads(task.decode("utf-8"))
            if task_dict.get("headers", {}).get("id") == task_id:
                return True

    return False


def celery_get_queued_task_ids(queue: str, r: Redis) -> set[str]:
    """This is a redis specific way to build a list of tasks in a queue and return them
    as a set.

    This helps us read the queue once and then efficiently look for missing tasks
    in the queue.
    """

    task_set: set[str] = set()

    for priority in range(len(OnyxCeleryPriority)):
        queue_name = f"{queue}{CELERY_SEPARATOR}{priority}" if priority > 0 else queue

        tasks = cast(list[bytes], r.lrange(queue_name, 0, -1))
        for task in tasks:
            task_dict: dict[str, Any] = json.loads(task.decode("utf-8"))
            task_id = task_dict.get("headers", {}).get("id")
            if task_id:
                task_set.add(task_id)

    return task_set


def _message_kwargs(message: dict[str, Any]) -> dict[str, Any] | None:
    """The kwargs of a task message as kombu stores it in Redis: the body is
    the JSON of (args, kwargs, embed), base64 encoded. None when the body
    cannot be read."""
    body = message.get("body")
    if not isinstance(body, str):
        return None
    try:
        if message.get("properties", {}).get("body_encoding") == "base64":
            body = base64.b64decode(body).decode("utf-8")
        decoded = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None
    if isinstance(decoded, list) and len(decoded) >= 2 and isinstance(decoded[1], dict):
        return decoded[1]
    return None


def celery_get_task_kwargs(queue: str, r: Redis) -> list[dict[str, Any]]:
    """The kwargs of each task that waits in the queue or that a worker holds
    unacked from it. Priority aware. A message whose body cannot be read is
    skipped.

    This is a linear search over the queue and the unacked hash, so be careful
    using it when they can be large."""
    messages: list[dict[str, Any]] = []
    for priority in range(len(OnyxCeleryPriority)):
        queue_name = f"{queue}{CELERY_SEPARATOR}{priority}" if priority > 0 else queue
        messages.extend(
            json.loads(task.decode("utf-8"))
            for task in cast(list[bytes], r.lrange(queue_name, 0, -1))
        )

    queue_marker = f'"{queue}"'.encode("utf-8")
    for _, v in r.hscan_iter("unacked"):
        v_bytes = cast(bytes, v)
        if queue_marker not in v_bytes:
            continue
        entry = json.loads(v_bytes)
        if entry[2] == queue:
            messages.append(entry[0])

    return [
        kwargs
        for message in messages
        if (kwargs := _message_kwargs(message)) is not None
    ]


def celery_inspect_get_workers(name_filter: str | None, app: Celery) -> list[str]:
    """Returns a list of current workers containing name_filter, or all workers if
    name_filter is None.

    We've empirically discovered that the celery inspect API is potentially unstable
    and may hang or return empty results when celery is under load. Suggest using this
    more to debug and troubleshoot than in production code.
    """
    worker_names: list[str] = []

    inspect = app.control.inspect()
    workers: dict[str, Any] = inspect.ping()  # ty: ignore[invalid-assignment]
    if workers:
        for worker_name in list(workers.keys()):
            if not name_filter:
                worker_names.append(worker_name)
                continue

            # if the name filter is set, return only worker names that contain the name filter
            if name_filter not in worker_name:
                continue

            worker_names.append(worker_name)

    return worker_names


def celery_inspect_get_reserved(worker_names: list[str], app: Celery) -> set[str]:
    """Returns a list of reserved tasks on the specified workers.

    We've empirically discovered that the celery inspect API is potentially unstable
    and may hang or return empty results when celery is under load. Suggest using this
    more to debug and troubleshoot than in production code.
    """
    reserved_task_ids: set[str] = set()

    inspect = app.control.inspect(destination=worker_names)

    reserved_tasks: dict[str, list] | None = inspect.reserved()
    if reserved_tasks:
        for task_list in reserved_tasks.values():
            for task in task_list:
                reserved_task_ids.add(task["id"])

    return reserved_task_ids


def celery_inspect_get_active(worker_names: list[str], app: Celery) -> set[str]:
    """Returns a list of active tasks on the specified workers.

    We've empirically discovered that the celery inspect API is potentially unstable
    and may hang or return empty results when celery is under load. Suggest using this
    more to debug and troubleshoot than in production code.
    """
    active_task_ids: set[str] = set()

    inspect = app.control.inspect(destination=worker_names)

    active_tasks: dict[str, list] | None = inspect.active()
    if active_tasks:
        for task_list in active_tasks.values():
            for task in task_list:
                active_task_ids.add(task["id"])

    return active_task_ids
