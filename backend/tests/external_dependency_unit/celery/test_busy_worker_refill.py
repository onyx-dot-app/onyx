"""A worker whose threads are all busy takes its next task soon after one ends.
Without the timer of BrokerPollTick the worker takes at most one task per thread
each second, because nothing wakes its event loop."""

import socket
import time
from collections.abc import Iterator
from queue import Empty, Queue
from typing import Any

import pytest
from celery import Celery
from celery.contrib.testing.worker import start_worker

from onyx.background.celery.apps.app_base import register_bootsteps
from tests.external_dependency_unit.celery.broker_helpers import private_broker

QUEUE = "test_busy_worker_refill"
TASK_NAME = "test_busy_worker_refill_task"
TASK_COUNT = 15
# With the timer the tasks need about 1 second. Without it they need about 14.
MAX_SECONDS = 7


@pytest.fixture
def app() -> Iterator[Celery]:
    with private_broker("test_busy_worker_refill") as broker:
        broker.app.conf.worker_prefetch_multiplier = 1
        broker.app.conf.task_acks_late = True
        register_bootsteps(broker.app)
        yield broker.app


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


def _drop_consumer_connection(worker: Any) -> None:
    """Closes the socket that this worker waits on, as a broker restart does."""
    connection = worker.consumer.task_consumer.channel.client.connection
    connection._sock.shutdown(socket.SHUT_RDWR)


def test_busy_worker_takes_the_next_task_when_one_ends(app: Celery) -> None:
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
    ) as started_worker:
        worker: Any = started_worker
        assert _run_backlog(app, done) == TASK_COUNT

        # A reconnect clears the worker's timer. The refill must survive it.
        _drop_consumer_connection(worker)
        assert _run_backlog(app, done) == TASK_COUNT
        assert worker.consumer.restart_count == 1
