"""A broker reconnect keeps the LivenessProbe timer entry. Without it, the
liveness file stops updating and Kubernetes restarts a worker that still runs
tasks."""

import threading
from typing import Any, cast

import redis
from celery import Celery, bootsteps
from celery.contrib.testing.worker import start_worker

from onyx.background.celery.apps.app_base import LivenessProbe
from onyx.background.celery.configs.base import CELERY_PASSWORD_PART
from onyx.configs.app_configs import REDIS_HOST, REDIS_PASSWORD, REDIS_PORT

# No other test uses this db, so the kill drops only this worker's connections.
_BROKER_DB = 13


def test_liveness_probe_survives_broker_reconnect() -> None:
    connected = threading.Event()
    reconnected = threading.Event()

    class ConsumerConnected(bootsteps.StartStopStep):
        requires = {"celery.worker.consumer.connection:Connection"}

        def start(self, parent: Any) -> None:  # noqa: ARG002
            if connected.is_set():
                reconnected.set()
            connected.set()

    app = Celery(set_as_current=False)
    app.config_from_object("onyx.background.celery.configs.docprocessing")
    app.conf.update(
        broker_url=f"redis://{CELERY_PASSWORD_PART}{REDIS_HOST}:{REDIS_PORT}/{_BROKER_DB}"
    )
    app.steps["worker"].add(LivenessProbe)
    app.steps["consumer"].add(ConsumerConnected)
    admin = redis.Redis(
        host=REDIS_HOST, port=REDIS_PORT, password=REDIS_PASSWORD or None
    )

    with start_worker(
        app, pool="threads", perform_ping_check=False, hostname="liveness@test"
    ) as worker:
        assert worker.blueprint is not None and worker.timer is not None
        probe = next(
            step
            for step in worker.blueprint.steps.values()
            if isinstance(step, LivenessProbe)
        )
        clients = cast(list[dict[str, str]], admin.client_list())
        broker_clients = [c["id"] for c in clients if c["db"] == str(_BROKER_DB)]
        assert broker_clients
        for client_id in broker_clients:
            admin.client_kill_filter(_id=client_id)

        # The consumer closes the old connection before it connects again.
        assert reconnected.wait(timeout=30), "the consumer did not reconnect"
        assert any(entry.entry is probe.task_tref for entry in worker.timer.queue)  # ty: ignore[unresolved-attribute]
