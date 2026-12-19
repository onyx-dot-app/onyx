"""The worker status reads live workers by broadcast and waiting tasks from the
broker lists. It runs on its own Redis database, so the workers of a local
stack neither answer the broadcast nor take the test's messages."""

import threading
import time
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit

import pytest
from celery import Celery
from celery.contrib.testing.worker import start_worker
from celery.signals import before_task_publish

# no-direct-redis: allow client for a test broker database
from redis import Redis

from ee.onyx.server.service_status import celery_status
from ee.onyx.server.service_status.celery_status import collect_celery_status
from onyx.background.celery.apps.app_base import on_before_task_publish
from onyx.background.celery.configs.base import broker_transport_options, broker_url
from onyx.configs.constants import OnyxCeleryPriority, OnyxCeleryQueues

TEST_BROKER_DB = 12
READ_QUEUE = OnyxCeleryQueues.CONNECTOR_PRUNING
UNREAD_QUEUE = OnyxCeleryQueues.CONNECTOR_DOC_PERMISSIONS_SYNC
BLOCKING_TASK = "test_worker_status_blocking"
WORKER_NAME = "worker_status_test@localhost"


def _test_broker_url() -> str:
    parts = urlsplit(broker_url)
    if parts.scheme not in ("redis", "rediss"):
        pytest.skip("The test needs a direct Redis broker URL")
    return urlunsplit(parts._replace(path=f"/{TEST_BROKER_DB}"))


@pytest.fixture
def broker() -> Iterator[tuple[Celery, Redis]]:
    url = _test_broker_url()
    app = Celery("test_worker_status", broker=url)
    app.conf.broker_transport_options = broker_transport_options
    r = Redis.from_url(url)
    r.flushdb()
    # The hook stamps the publish time, so the test could not set the ages.
    before_task_publish.disconnect(on_before_task_publish)
    try:
        yield app, r
    finally:
        before_task_publish.connect(on_before_task_publish)
        r.flushdb()
        r.close()


def _send(
    app: Celery,
    name: str,
    queue: str,
    priority: OnyxCeleryPriority,
    enqueued_at: float,
    expires: datetime | None = None,
) -> None:
    app.send_task(
        name,
        queue=queue,
        priority=priority,
        expires=expires,
        headers={"enqueued_at": enqueued_at},
    )


def test_shows_workers_their_queues_and_tasks_that_no_worker_reads(
    broker: tuple[Celery, Redis],
) -> None:
    app, r = broker
    started = threading.Event()
    release = threading.Event()

    @app.task(name=BLOCKING_TASK)
    def blocking() -> None:
        started.set()
        release.wait(30)

    now = time.time()
    _send(app, "task_a", UNREAD_QUEUE, OnyxCeleryPriority.MEDIUM, now - 600)
    _send(app, "task_a", UNREAD_QUEUE, OnyxCeleryPriority.LOW, now - 60)
    _send(
        app,
        "task_b",
        UNREAD_QUEUE,
        OnyxCeleryPriority.MEDIUM,
        now - 30,
        expires=datetime.now(timezone.utc) - timedelta(minutes=1),
    )

    with start_worker(
        app,
        pool="threads",
        concurrency=2,
        perform_ping_check=False,
        queues=[READ_QUEUE],
        hostname=WORKER_NAME,
    ):
        try:
            blocking.apply_async(queue=READ_QUEUE)
            assert started.wait(30)
            status = collect_celery_status(app, r)
        finally:
            release.set()

    assert [w.name for w in status.workers] == [WORKER_NAME]
    found = status.workers[0]
    assert found.queues_known
    assert found.queues == [READ_QUEUE]
    assert found.concurrency == 2
    assert [task.task_name for task in found.running] == [BLOCKING_TASK]
    assert found.running[0].started_at is not None

    queues = {queue.name: queue for queue in status.queues}
    assert queues[READ_QUEUE].worker_names == [WORKER_NAME]
    assert queues[READ_QUEUE].waiting_count == 0

    unread = queues[UNREAD_QUEUE]
    assert unread.worker_names == []
    assert unread.waiting_count == 3
    assert unread.read_count == 3
    assert [(t.task_name, t.count, t.expired_count) for t in unread.waiting_tasks] == [
        ("task_a", 2, 0),
        ("task_b", 1, 1),
    ]
    assert unread.oldest_enqueued_at == datetime.fromtimestamp(
        now - 600, tz=timezone.utc
    )
    # The queue with waiting tasks comes first.
    assert status.queues[0].name == UNREAD_QUEUE


def test_breakdown_reads_the_oldest_messages_in_worker_order(
    broker: tuple[Celery, Redis],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, r = broker
    monkeypatch.setattr(celery_status, "QUEUE_READ_LIMIT", 2)
    now = time.time()
    _send(app, "low_old", UNREAD_QUEUE, OnyxCeleryPriority.LOW, now - 900)
    _send(app, "high_old", UNREAD_QUEUE, OnyxCeleryPriority.HIGH, now - 300)
    _send(app, "high_new", UNREAD_QUEUE, OnyxCeleryPriority.HIGH, now - 10)

    status = collect_celery_status(app, r)

    assert status.workers == []
    unread = next(q for q in status.queues if q.name == UNREAD_QUEUE)
    assert unread.waiting_count == 3
    assert unread.read_count == 2
    # A worker takes the high priority messages first, oldest first.
    assert {t.task_name for t in unread.waiting_tasks} == {"high_old", "high_new"}
    # The oldest message of any priority sets the age.
    assert unread.oldest_enqueued_at == datetime.fromtimestamp(
        now - 900, tz=timezone.utc
    )
