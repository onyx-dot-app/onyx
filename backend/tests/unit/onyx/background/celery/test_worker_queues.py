"""A worker started without -Q consumes exactly its CELERY_WORKER_QUEUES entry,
a send to another queue does not widen that, and an explicit -Q still wins. A
-Q that leaves out a configured queue logs one error when the worker is ready."""

import importlib.util
import logging
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from celery import Celery
from celery.app import trace as celery_trace
from celery.apps import worker as celery_worker
from celery.signals import celeryd_init, worker_init

from onyx.background.celery.apps import app_base
from onyx.configs.constants import (
    CELERY_WORKER_QUEUES,
    OnyxCeleryQueues,
    OnyxCeleryWorker,
)


@pytest.fixture
def startup(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Runs the shared celeryd_init handler without its process-wide effects."""

    def _noop(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr(app_base.multiprocessing, "set_start_method", _noop)
    monkeypatch.setattr(app_base, "validate_encryption_configuration_or_exit", _noop)
    monkeypatch.setattr(app_base, "setup_tracing", _noop)
    # The worker would make this app the process default for every later test.
    monkeypatch.setattr(celery_trace, "setup_worker_optimizations", _noop)
    # It configures process-wide logging and sets CELERY_LOG_* variables.
    monkeypatch.setattr(celery_worker.Worker, "setup_logging", _noop)
    # Imported worker apps connect worker_init handlers that wait for Redis and
    # the database.
    monkeypatch.setattr(worker_init, "send", _noop)
    celeryd_init.connect(app_base.on_celeryd_init)
    yield
    celeryd_init.disconnect(app_base.on_celeryd_init)


def _start_worker(worker: OnyxCeleryWorker, queues: list[str]) -> Celery:
    app = Celery(set_as_current=False)
    app.config_from_object(f"onyx.background.celery.configs.{worker}")
    celery_worker.Worker(
        app=app, hostname=f"{worker}@test", queues=queues, pool_cls="threads"
    )
    return app


@pytest.mark.usefixtures("startup")
@pytest.mark.parametrize("worker", list(CELERY_WORKER_QUEUES))
def test_a_worker_without_q_consumes_its_map_entry(worker: OnyxCeleryWorker) -> None:
    app = _start_worker(worker, [])
    # A send resolves its queue through this table and adds a missing one.
    app.amqp.queues["queue_that_no_worker_declares"]

    assert set(app.amqp.queues.consume_from) == set(CELERY_WORKER_QUEUES[worker])


@pytest.mark.parametrize("worker", list(CELERY_WORKER_QUEUES))
def test_each_queue_binds_the_exchange_named_after_it(worker: OnyxCeleryWorker) -> None:
    # Producers without these declarations create the same shape on send, and
    # the broker delivers through the exchange binding.
    app = Celery(set_as_current=False)
    app.config_from_object(f"onyx.background.celery.configs.{worker}")

    assert [
        (queue.name, queue.exchange.name, queue.exchange.type, queue.routing_key)
        for queue in app.conf.task_queues
    ] == [(name, name, "direct", name) for name in CELERY_WORKER_QUEUES[worker]]


@pytest.mark.usefixtures("startup")
def test_an_explicit_q_wins() -> None:
    app = _start_worker(OnyxCeleryWorker.LIGHT, [OnyxCeleryQueues.VESPA_METADATA_SYNC])

    assert set(app.amqp.queues.consume_from) == {OnyxCeleryQueues.VESPA_METADATA_SYNC}


def _ready(
    worker: OnyxCeleryWorker,
    queues: list[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    monkeypatch.setattr(app_base, "start_telemetry", lambda _: None)
    monkeypatch.setattr(app_base, "make_probe_path", lambda probe, _: tmp_path / probe)
    app = Celery(set_as_current=False)
    app.config_from_object(f"onyx.background.celery.configs.{worker}")
    app.amqp.queues.select(queues)
    app_base.on_worker_ready(SimpleNamespace(app=app, hostname=f"{worker}@test"))


def test_ready_is_silent_when_the_worker_consumes_its_map_entry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        _ready(
            OnyxCeleryWorker.LIGHT,
            list(CELERY_WORKER_QUEUES[OnyxCeleryWorker.LIGHT]),
            monkeypatch,
            tmp_path,
        )

    assert caplog.records == []


def test_ready_logs_one_error_for_a_partial_q(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        _ready(
            OnyxCeleryWorker.PRIMARY,
            ["celery", "periodic_tasks"],
            monkeypatch,
            tmp_path,
        )
        _ready(
            OnyxCeleryWorker.LIGHT,
            [OnyxCeleryQueues.VESPA_METADATA_SYNC, OnyxCeleryQueues.CONNECTOR_DELETION],
            monkeypatch,
            tmp_path,
        )

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    missing = sorted(
        set(CELERY_WORKER_QUEUES[OnyxCeleryWorker.LIGHT])
        - {OnyxCeleryQueues.VESPA_METADATA_SYNC, OnyxCeleryQueues.CONNECTOR_DELETION}
    )
    assert [r.getMessage() for r in errors] == [
        f"Worker light@test does not consume {','.join(missing)}. Tasks sent there "
        "stay in the broker. Make -Q equal "
        f"{','.join(CELERY_WORKER_QUEUES[OnyxCeleryWorker.LIGHT])}, or remove -Q."
    ]
    assert [r.getMessage() for r in warnings] == [
        "Worker primary@test consumes periodic_tasks, which CELERY_WORKER_QUEUES "
        "does not give it."
    ]


@pytest.mark.parametrize("worker", list(OnyxCeleryWorker))
def test_each_worker_has_queues_an_app_and_a_config(worker: OnyxCeleryWorker) -> None:
    assert CELERY_WORKER_QUEUES[worker]
    # find_spec does not run the app module, which connects worker signal handlers.
    assert importlib.util.find_spec(f"onyx.background.celery.versioned_apps.{worker}")
    assert importlib.util.find_spec(f"onyx.background.celery.configs.{worker}")


def test_every_map_key_is_a_worker() -> None:
    assert all(isinstance(worker, OnyxCeleryWorker) for worker in CELERY_WORKER_QUEUES)
