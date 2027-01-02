"""A broker reconnect clears the worker's timer. The worker must still renew the
primary worker lock and the liveness file after it: no other worker can start
without the lock. The worker has its own Redis database, so the test drops only
its connections."""

import threading
from types import ModuleType, SimpleNamespace
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import pytest
from celery import Celery, signals
from celery.contrib.testing.worker import start_worker
from kombu.asynchronous import set_event_loop

# no-direct-redis: allow client for a test broker database
from redis import Redis

from onyx.background.celery.apps.app_base import LivenessProbe
from onyx.background.celery.configs.base import broker_transport_options, broker_url
from onyx.configs.app_configs import (
    REDIS_DB_NUMBER,
    REDIS_DB_NUMBER_CELERY,
    REDIS_DB_NUMBER_CELERY_RESULT_BACKEND,
)
from onyx.redis.redis_pool import get_redis_client
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA

TEST_BROKER_DB = 13


def _test_broker_url() -> str:
    parts = urlsplit(broker_url)
    if parts.scheme not in ("redis", "rediss"):
        pytest.skip("The test needs a direct Redis broker URL")
    if TEST_BROKER_DB in (
        REDIS_DB_NUMBER,
        REDIS_DB_NUMBER_CELERY,
        REDIS_DB_NUMBER_CELERY_RESULT_BACKEND,
    ):
        pytest.skip("The test flushes a Redis database that this stack uses")
    return urlunsplit(parts._replace(path=f"/{TEST_BROKER_DB}"))


@pytest.fixture
def primary() -> ModuleType:
    """The primary worker's module without its worker signals. They would make each
    worker in this process start as the primary and reset the Redis of a live stack.
    They stay disconnected, as they were before this import, for the later tests."""
    from onyx.background.celery.apps import primary as module

    signals.celeryd_init.disconnect(module.on_celeryd_init)
    signals.worker_init.disconnect(module.on_worker_init)
    signals.worker_ready.disconnect(module.on_worker_ready)
    signals.worker_shutdown.disconnect(module.on_worker_shutdown)
    return module


def test_primary_renews_its_lock_and_liveness_file_after_a_reconnect(
    primary: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_name = f"test_primary_worker_lock_{uuid4().hex}"
    monkeypatch.setattr(
        primary, "OnyxRedisLocks", SimpleNamespace(PRIMARY_WORKER=lock_name)
    )
    # The worker renews the lock each eighth of this time.
    monkeypatch.setattr(primary, "CELERY_PRIMARY_WORKER_LOCK_TIMEOUT", 4)
    r = get_redis_client(tenant_id=POSTGRES_DEFAULT_SCHEMA)

    url = _test_broker_url()
    app = Celery("test_worker_timers", broker=url, set_as_current=False)
    app.conf.broker_transport_options = broker_transport_options
    renewed = threading.Event()

    class RenewalStep(primary.HubPeriodicTask):
        def run_periodic_task(self, worker: Any) -> None:
            super().run_periodic_task(worker)
            renewed.set()

    app.steps["worker"].update({RenewalStep, LivenessProbe})
    ran = threading.Event()
    app.task(name="test_worker_timers_ran")(ran.set)
    # A worker takes the event loop, and its timer, that an earlier worker of this
    # process left.
    set_event_loop(None)

    with Redis.from_url(url) as admin:
        admin.flushdb()
        try:
            with start_worker(
                app,
                pool="threads",
                perform_ping_check=False,
                hostname=f"primary_{uuid4().hex}@localhost",
            ) as started:
                worker = cast(Any, started)
                worker.primary_worker_lock = r.lock(
                    lock_name, timeout=4, thread_local=False
                )
                own_id = str(admin.client_id())
                for client in cast(list[dict[str, str]], admin.client_list()):
                    if client["db"] == str(TEST_BROKER_DB) and client["id"] != own_id:
                        admin.client_kill_filter(_id=client["id"])

                app.send_task("test_worker_timers_ran")
                assert ran.wait(30), "the worker runs no task after the reconnect"
                assert worker.consumer.restart_count == 1

                probe = next(
                    step
                    for step in worker.blueprint.steps.values()
                    if isinstance(step, LivenessProbe)
                )
                scheduled = [item.entry for item in worker.timer.queue]
                assert scheduled.count(probe.task_tref) == 1

                r.delete(lock_name)
                # The first renewal can have started before the delete.
                for _ in range(2):
                    renewed.clear()
                    assert renewed.wait(10), "the primary does not renew its lock"
                assert r.exists(lock_name)
        finally:
            set_event_loop(None)
            admin.flushdb()
            r.delete(lock_name)
