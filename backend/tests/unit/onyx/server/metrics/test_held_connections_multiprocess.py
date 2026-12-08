"""onyx_db_connections_held_by_endpoint under Prometheus multiprocess mode.

Each uvicorn worker is a separate process that holds its own connections. The
scrape is served by one worker, so the exported value must sum every worker
and must drop a series once its connections return to the pool. Real worker
processes are needed: the state crosses a process boundary.
"""

import multiprocessing as mp
import threading
import time
from multiprocessing.process import BaseProcess
from multiprocessing.synchronize import Event
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from prometheus_client.parser import text_string_to_metric_families
from prometheus_fastapi_instrumentator import Instrumentator
from sqlalchemy import create_engine
from sqlalchemy.engine import Connection
from sqlalchemy.pool import QueuePool

import onyx.server.metrics.postgres_connection_pool as pool_metrics
from onyx.server.metrics import prometheus_setup
from onyx.server.metrics.metrics_auth import verify_metrics_token
from shared_configs.contextvars import (
    CURRENT_ENDPOINT_CONTEXTVAR,
    CURRENT_TENANT_ID_CONTEXTVAR,
)

_HELD = "onyx_db_connections_held_by_endpoint"
_WAIT_SECONDS = 60.0


def _hold_connections(
    holds: list[tuple[str, int]], held: Event, release: Event, stop: Event
) -> None:
    """Worker process: check out connections per tenant, then return them on
    `release`. PROMETHEUS_MULTIPROC_DIR comes from the parent."""
    pool_metrics._HELD_SNAPSHOT_INTERVAL_SECONDS = 0.1
    engine = create_engine("sqlite://", poolclass=QueuePool, pool_size=10)
    pool_metrics.setup_postgres_connection_pool_metrics({"sync": engine})
    CURRENT_ENDPOINT_CONTEXTVAR.set("/api/chat")
    connections: list[Connection] = []
    for tenant_id, count in holds:
        CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
        connections.extend(engine.connect() for _ in range(count))
    held.set()
    release.wait()
    for connection in connections:
        connection.close()
    stop.wait()


def _scrape(client: TestClient) -> dict[tuple[tuple[str, str], ...], float]:
    response = client.get("/metrics")
    assert response.status_code == 200
    return {
        tuple(sorted(sample.labels.items())): sample.value
        for family in text_string_to_metric_families(response.text)
        if family.name == _HELD
        for sample in family.samples
    }


def _wait_for_scrape(
    client: TestClient, expected: dict[str, float]
) -> dict[tuple[tuple[str, str], ...], float]:
    """Scrape until the series equal `expected` (tenant_id -> value) or time out."""
    expected_series = {
        (("engine", "sync"), ("handler", "/api/chat"), ("tenant_id", tenant_id)): value
        for tenant_id, value in expected.items()
    }
    deadline = time.monotonic() + _WAIT_SECONDS
    poll = threading.Event()
    scraped = _scrape(client)
    while scraped != expected_series and time.monotonic() < deadline:
        # Worker snapshots land on their own interval; poll until they do.
        poll.wait(0.1)
        scraped = _scrape(client)
    return scraped


def test_held_connections_sum_across_worker_processes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    multiproc_dir = tmp_path / "multiproc"
    multiproc_dir.mkdir()
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(multiproc_dir))
    monkeypatch.setattr(
        prometheus_setup, "PROMETHEUS_MULTIPROC_DIR", str(multiproc_dir)
    )
    monkeypatch.setattr(pool_metrics, "_HELD_SNAPSHOT_STALE_SECONDS", 2.0)

    # This process serves the scrape and holds no connections, like a worker
    # that is idle while the others work.
    scraping_worker = pool_metrics.HeldConnectionsCollector(
        multiproc_dir / pool_metrics.HELD_SNAPSHOT_SUBDIR
    )
    app = FastAPI()
    prometheus_setup.expose_prometheus_metrics(
        app,
        Instrumentator(registry=CollectorRegistry()),
        process_spanning_collectors=(scraping_worker,),
    )
    app.dependency_overrides[verify_metrics_token] = lambda: None

    context = mp.get_context("spawn")
    stop = context.Event()
    workers: list[BaseProcess] = []
    releases: list[Event] = []
    try:
        for holds in ([("tenant_x", 2)], [("tenant_x", 3), ("tenant_y", 1)]):
            held = context.Event()
            release = context.Event()
            worker = context.Process(
                target=_hold_connections,
                args=(holds, held, release, stop),
                daemon=True,
            )
            worker.start()
            workers.append(worker)
            releases.append(release)
            assert held.wait(_WAIT_SECONDS), "worker never checked out connections"

        with TestClient(app) as client:
            # One series per handler, engine and tenant: no pid label, and
            # the value is the sum over both workers.
            assert _wait_for_scrape(client, {"tenant_x": 5, "tenant_y": 1}) == {
                (
                    ("engine", "sync"),
                    ("handler", "/api/chat"),
                    ("tenant_id", "tenant_x"),
                ): 5,
                (
                    ("engine", "sync"),
                    ("handler", "/api/chat"),
                    ("tenant_id", "tenant_y"),
                ): 1,
            }

            # Worker a returns its connections: its share leaves the sum.
            releases[0].set()
            assert _wait_for_scrape(client, {"tenant_x": 3, "tenant_y": 1}) == {
                (
                    ("engine", "sync"),
                    ("handler", "/api/chat"),
                    ("tenant_id", "tenant_x"),
                ): 3,
                (
                    ("engine", "sync"),
                    ("handler", "/api/chat"),
                    ("tenant_id", "tenant_y"),
                ): 1,
            }

            # Worker b ends while it holds connections: its series expire.
            workers[1].kill()
            workers[1].join(timeout=10)
            assert _wait_for_scrape(client, {}) == {}
    finally:
        stop.set()
        for worker in workers:
            worker.kill()
            worker.join(timeout=10)


def test_scrape_skips_a_metric_file_that_a_worker_has_not_sized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # prometheus_client creates a worker's file empty, then sizes it. A scrape
    # can see the file between the two steps.
    multiproc_dir = tmp_path / "multiproc"
    multiproc_dir.mkdir()
    (multiproc_dir / "histogram_4242.db").touch()
    monkeypatch.setattr(
        prometheus_setup, "PROMETHEUS_MULTIPROC_DIR", str(multiproc_dir)
    )
    app = FastAPI()
    prometheus_setup.expose_prometheus_metrics(
        app, Instrumentator(registry=CollectorRegistry())
    )
    app.dependency_overrides[verify_metrics_token] = lambda: None

    with TestClient(app) as client:
        assert _scrape(client) == {}
