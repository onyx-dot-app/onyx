"""A worker whose threads are all busy takes its next task soon after one ends.
Without the timer of BrokerPollTick the worker takes at most one task per thread
each second, because nothing wakes its event loop. The test uses its own Redis
database, so the workers of a local stack do not take the messages."""

import time
from collections.abc import Iterator
from queue import Empty, Queue
from typing import cast

import pytest
from celery import Celery
from celery.contrib.testing.worker import start_worker

# no-direct-redis: allow client for a test broker database
from redis import Redis

from onyx.background.celery.apps.app_base import register_bootsteps
from tests.external_dependency_unit.celery.broker_helpers import broker_url_for_db

TEST_BROKER_DB = 11
QUEUE = "test_busy_worker_refill"
TASK_NAME = "test_busy_worker_refill_task"
TASK_COUNT = 15
# With the timer the tasks need about 1 second. Without it they need about 14.
MAX_SECONDS = 7


@pytest.fixture
def broker() -> Iterator[tuple[Celery, Redis]]:
    url = broker_url_for_db(TEST_BROKER_DB)
    app = Celery("test_busy_worker_refill", broker=url, set_as_current=False)
    app.conf.worker_prefetch_multiplier = 1
    app.conf.task_acks_late = True
    register_bootsteps(app)
    r = Redis.from_url(url)
    r.flushdb()
    try:
        yield app, r
    finally:
        r.flushdb()
        r.close()


def _run_backlog(app: Celery, done: Queue[None]) -> int:
    """Sends a backlog of short tasks. Returns how many end in MAX_SECONDS."""
    for _ in range(TASK_COUNT):
        app.send_task(TASK_NAME, queue=QUEUE, ignore_result=True)
    deadline = time.monotonic() + MAX_SECONDS
    for finished in range(TASK_COUNT):
        try:
            done.get(timeout=max(0, deadline - time.monotonic()))
        except Empty:
            return finished
    return TASK_COUNT


def _drop_consumer_connection(r: Redis) -> None:
    clients = cast(list[dict[str, str]], r.client_list())
    consumers = [
        client["id"]
        for client in clients
        if client["db"] == str(TEST_BROKER_DB) and client["cmd"] == "brpop"
    ]
    assert consumers
    for client_id in consumers:
        r.client_kill_filter(_id=client_id)


def test_busy_worker_takes_the_next_task_when_one_ends(
    broker: tuple[Celery, Redis],
) -> None:
    app, r = broker
    done: Queue[None] = Queue()

    @app.task(name=TASK_NAME, ignore_result=True)
    def _task() -> None:
        done.put(None)

    with start_worker(
        app,
        pool="threads",
        concurrency=1,
        perform_ping_check=False,
        queues=[QUEUE],
        hostname="busy_worker_refill_test@localhost",
    ):
        assert _run_backlog(app, done) == TASK_COUNT

        # A reconnect clears the worker's timer. The refill must survive it.
        _drop_consumer_connection(r)
        assert _run_backlog(app, done) == TASK_COUNT
