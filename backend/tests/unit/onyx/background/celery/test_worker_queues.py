"""A worker started without -Q consumes exactly its CELERY_WORKER_QUEUES entry,
a send to another queue does not widen that, and an explicit -Q still wins. A
-Q that leaves out a configured queue logs one error when the worker is ready."""

import logging
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from celery import Celery
from celery.app import trace as celery_trace
from celery.apps import worker as celery_worker
from celery.signals import celeryd_init

from onyx.background.celery.apps import app_base
from onyx.configs.constants import CELERY_WORKER_QUEUES, OnyxCeleryQueues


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
    celeryd_init.connect(app_base.on_celeryd_init)
    yield
    celeryd_init.disconnect(app_base.on_celeryd_init)


def _start_worker(worker: str, queues: list[str]) -> Celery:
    app = Celery(set_as_current=False)
    app.config_from_object(f"onyx.background.celery.configs.{worker}")
    celery_worker.Worker(
        app=app, hostname=f"{worker}@test", queues=queues, pool_cls="threads"
    )
    return app


@pytest.mark.usefixtures("startup")
@pytest.mark.parametrize("worker", list(CELERY_WORKER_QUEUES))
def test_a_worker_without_q_consumes_its_map_entry(worker: str) -> None:
    app = _start_worker(worker, [])
    # A send resolves its queue through this table and adds a missing one.
    app.amqp.queues["queue_that_no_worker_declares"]

    assert set(app.amqp.queues.consume_from) == set(CELERY_WORKER_QUEUES[worker])


@pytest.mark.parametrize("worker", list(CELERY_WORKER_QUEUES))
def test_each_queue_binds_the_exchange_named_after_it(worker: str) -> None:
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
    app = _start_worker("light", [OnyxCeleryQueues.VESPA_METADATA_SYNC])

    assert set(app.amqp.queues.consume_from) == {OnyxCeleryQueues.VESPA_METADATA_SYNC}


def _ready(
    worker: str, queues: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Any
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
        _ready("light", list(CELERY_WORKER_QUEUES["light"]), monkeypatch, tmp_path)

    assert caplog.records == []


def test_ready_logs_one_error_for_a_partial_q(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        _ready("primary", ["celery", "periodic_tasks"], monkeypatch, tmp_path)
        _ready(
            "light",
            [OnyxCeleryQueues.VESPA_METADATA_SYNC, OnyxCeleryQueues.CONNECTOR_DELETION],
            monkeypatch,
            tmp_path,
        )

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    missing = sorted(
        set(CELERY_WORKER_QUEUES["light"])
        - {OnyxCeleryQueues.VESPA_METADATA_SYNC, OnyxCeleryQueues.CONNECTOR_DELETION}
    )
    assert [r.getMessage() for r in errors] == [
        f"Worker light@test does not consume {','.join(missing)}. Tasks sent there "
        "stay in the broker. Make -Q equal "
        f"{','.join(CELERY_WORKER_QUEUES['light'])}, or remove -Q."
    ]
    assert [r.getMessage() for r in warnings] == [
        "Worker primary@test consumes periodic_tasks, which CELERY_WORKER_QUEUES "
        "does not give it."
    ]
