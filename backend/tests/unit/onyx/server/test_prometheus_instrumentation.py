"""Unit tests for Prometheus instrumentation module."""

import asyncio
import threading
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI, Request, Response
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry, Counter, Gauge
from prometheus_fastapi_instrumentator import Instrumentator

from onyx.server.metrics import per_tenant, prometheus_setup
from onyx.server.metrics.metrics_auth import verify_metrics_token
from onyx.server.metrics.per_tenant import per_tenant_request_callback
from onyx.server.metrics.prometheus_setup import setup_prometheus_metrics
from onyx.server.metrics.slow_requests import slow_request_callback
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR


def _make_info(
    duration: float,
    method: str = "GET",
    handler: str = "/api/test",
    status: str = "200",
) -> Any:
    """Build a fake metrics Info object matching the instrumentator's Info shape."""
    return MagicMock(
        modified_duration=duration,
        method=method,
        modified_handler=handler,
        modified_status=status,
    )


def test_slow_request_callback_increments_above_threshold() -> None:
    with patch("onyx.server.metrics.slow_requests._slow_requests") as mock_counter:
        mock_labels = MagicMock()
        mock_counter.labels.return_value = mock_labels

        info = _make_info(
            duration=2.0, method="POST", handler="/api/chat", status="200"
        )
        slow_request_callback(info)

        mock_counter.labels.assert_called_once_with(
            method="POST", handler="/api/chat", status="200"
        )
        mock_labels.inc.assert_called_once()


def test_slow_request_callback_skips_below_threshold() -> None:
    with patch("onyx.server.metrics.slow_requests._slow_requests") as mock_counter:
        info = _make_info(duration=0.5)
        slow_request_callback(info)

        mock_counter.labels.assert_not_called()


def test_slow_request_callback_skips_at_exact_threshold() -> None:
    with (
        patch("onyx.server.metrics.slow_requests.SLOW_REQUEST_THRESHOLD_SECONDS", 1.0),
        patch("onyx.server.metrics.slow_requests._slow_requests") as mock_counter,
    ):
        info = _make_info(duration=1.0)
        slow_request_callback(info)

        mock_counter.labels.assert_not_called()


def test_setup_attaches_instrumentator_to_app() -> None:
    with (
        patch("onyx.server.metrics.prometheus_setup.Instrumentator") as mock_cls,
        patch(
            "onyx.server.metrics.prometheus_setup.default_metrics",
            return_value=MagicMock(),
        ),
    ):
        mock_instance = MagicMock()
        mock_instance.instrument.return_value = mock_instance
        mock_cls.return_value = mock_instance

        app = FastAPI()
        setup_prometheus_metrics(app)

        mock_cls.assert_called_once_with(
            should_group_status_codes=False,
            should_ignore_untemplated=False,
            should_group_untemplated=True,
            should_instrument_requests_inprogress=True,
            inprogress_labels=True,
            excluded_handlers=["/health", "/metrics", "/openapi.json"],
        )
        assert mock_instance.add.call_count == 3
        mock_instance.instrument.assert_called_once_with(
            app,
            latency_lowr_buckets=(
                0.01,
                0.025,
                0.05,
                0.1,
                0.25,
                0.5,
                1.0,
                2.5,
                5.0,
                10.0,
            ),
        )
        metrics_routes = [
            route
            for route in app.routes
            if isinstance(route, APIRoute) and route.path == "/metrics"
        ]
        assert len(metrics_routes) == 1
        assert len(metrics_routes[0].dependencies) == 1


@pytest.mark.asyncio
async def test_per_tenant_callback_increments_with_tenant_id() -> None:
    """Verify per-tenant callback reads tenant from contextvar and increments."""
    with (
        patch(
            "onyx.server.metrics.per_tenant.CURRENT_TENANT_ID_CONTEXTVAR"
        ) as mock_ctx,
        patch("onyx.server.metrics.per_tenant._requests_by_tenant") as mock_counter,
    ):
        mock_labels = MagicMock()
        mock_counter.labels.return_value = mock_labels
        mock_ctx.get.return_value = "tenant_abc"

        info = _make_info(
            duration=0.1, method="POST", handler="/api/chat", status="200"
        )
        await per_tenant_request_callback(info)

        mock_counter.labels.assert_called_once_with(
            tenant_id="tenant_abc",
            method="POST",
            handler="/api/chat",
            status="200",
        )
        mock_labels.inc.assert_called_once()


@pytest.mark.asyncio
async def test_per_tenant_callback_falls_back_to_unknown() -> None:
    """Verify per-tenant callback uses 'unknown' when contextvar is None."""
    with (
        patch(
            "onyx.server.metrics.per_tenant.CURRENT_TENANT_ID_CONTEXTVAR"
        ) as mock_ctx,
        patch("onyx.server.metrics.per_tenant._requests_by_tenant") as mock_counter,
    ):
        mock_labels = MagicMock()
        mock_counter.labels.return_value = mock_labels
        mock_ctx.get.return_value = None

        info = _make_info(duration=0.1)
        await per_tenant_request_callback(info)

        mock_counter.labels.assert_called_once_with(
            tenant_id="unknown",
            method="GET",
            handler="/api/test",
            status="200",
        )
        mock_labels.inc.assert_called_once()


def _requests_by_tenant_after(
    monkeypatch: pytest.MonkeyPatch,
    multi_tenant: bool,
    gated_tenants: set[str],
    request_tenants: list[str],
) -> tuple[dict[str, float], int]:
    """Send one request per tenant through the instrumented app. Returns the
    exported count per tenant_id label and the number of gated-set reads."""
    registry = CollectorRegistry()
    counter = Counter(
        "onyx_api_requests_by_tenant_total",
        "Total API requests by tenant",
        ["tenant_id", "method", "handler", "status"],
        registry=registry,
    )
    monkeypatch.setattr(per_tenant, "_requests_by_tenant", counter)
    monkeypatch.setattr(per_tenant, "MULTI_TENANT", multi_tenant)
    gated_reads: list[None] = []

    def get_gated_tenants() -> set[str]:
        gated_reads.append(None)
        return gated_tenants

    monkeypatch.setattr(
        per_tenant,
        "fetch_ee_implementation_or_noop",
        lambda *_args: get_gated_tenants,
    )
    monkeypatch.setattr(per_tenant, "_gated_tenants", frozenset())
    monkeypatch.setattr(per_tenant, "_gated_tenants_next_read", 0.0)

    app = FastAPI()

    @app.get("/api/ping")
    def ping() -> dict[str, str]:
        return {}

    instrumentator = Instrumentator(registry=CollectorRegistry())
    instrumentator.add(per_tenant_request_callback)
    instrumentator.instrument(app)

    @app.middleware("http")
    async def set_tenant(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        token = CURRENT_TENANT_ID_CONTEXTVAR.set(request.headers["x-tenant"])
        try:
            return await call_next(request)
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

    with TestClient(app) as client:
        for tenant_id in request_tenants:
            assert client.get("/api/ping", headers={"x-tenant": tenant_id}).is_success

    exported: dict[str, float] = {}
    for family in registry.collect():
        for sample in family.samples:
            if sample.name == "onyx_api_requests_by_tenant_total":
                tenant_label = sample.labels["tenant_id"]
                exported[tenant_label] = exported.get(tenant_label, 0) + sample.value
    return exported, len(gated_reads)


def test_per_tenant_counter_folds_gated_tenants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gated = {f"tenant_gated_{index}" for index in range(1000)}
    exported, gated_reads = _requests_by_tenant_after(
        monkeypatch,
        multi_tenant=True,
        gated_tenants=gated,
        request_tenants=[*sorted(gated), "tenant_active_a", "tenant_active_b"],
    )

    assert exported == {
        "gated": 1000,
        "tenant_active_a": 1,
        "tenant_active_b": 1,
    }
    # One read of the gated set serves every request in its refresh window.
    assert gated_reads == 1


def test_per_tenant_counter_keeps_tenant_ids_in_single_tenant_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exported, gated_reads = _requests_by_tenant_after(
        monkeypatch,
        multi_tenant=False,
        gated_tenants={"public"},
        request_tenants=["public", "public"],
    )

    assert exported == {"public": 2}
    assert gated_reads == 0


def _per_tenant_counter(monkeypatch: pytest.MonkeyPatch) -> Counter:
    registry = CollectorRegistry()
    counter = Counter(
        "onyx_api_requests_by_tenant_total",
        "Total API requests by tenant",
        ["tenant_id", "method", "handler", "status"],
        registry=registry,
    )
    monkeypatch.setattr(per_tenant, "_requests_by_tenant", counter)
    monkeypatch.setattr(per_tenant, "MULTI_TENANT", True)
    monkeypatch.setattr(per_tenant, "_gated_tenants", frozenset())
    monkeypatch.setattr(per_tenant, "_gated_tenants_next_read", 0.0)
    return counter


def _count_by_tenant(counter: Counter) -> dict[str, float]:
    return {
        sample.labels["tenant_id"]: sample.value
        for family in counter.collect()
        for sample in family.samples
        if sample.name == "onyx_api_requests_by_tenant_total"
    }


@pytest.mark.asyncio
async def test_concurrent_requests_share_one_gated_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counter = _per_tenant_counter(monkeypatch)
    read_started = threading.Event()
    release = threading.Event()
    gated_reads: list[None] = []

    def get_gated_tenants() -> set[str]:
        gated_reads.append(None)
        read_started.set()
        assert release.wait(10), "the read was never released"
        return {"tenant_gated"}

    monkeypatch.setattr(
        per_tenant,
        "fetch_ee_implementation_or_noop",
        lambda *_args: get_gated_tenants,
    )

    async def request(tenant_id: str) -> None:
        CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
        await per_tenant_request_callback(_make_info(duration=0.1))

    first = asyncio.create_task(request("tenant_gated"))
    try:
        # Ten more requests end while the first request's read runs.
        assert await asyncio.to_thread(read_started.wait, 10)
        await asyncio.gather(*(request("tenant_active") for _ in range(10)))
    finally:
        release.set()
        await first

    assert len(gated_reads) == 1
    assert _count_by_tenant(counter) == {"tenant_active": 10, "gated": 1}


@pytest.mark.asyncio
async def test_failed_gated_read_keeps_the_last_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counter = _per_tenant_counter(monkeypatch)
    reads: list[set[str] | Exception] = [{"tenant_gated"}, RuntimeError("down")]

    def get_gated_tenants() -> set[str]:
        result = reads.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(
        per_tenant,
        "fetch_ee_implementation_or_noop",
        lambda *_args: get_gated_tenants,
    )
    CURRENT_TENANT_ID_CONTEXTVAR.set("tenant_gated")
    await per_tenant_request_callback(_make_info(duration=0.1))
    # The refresh window ends and the next read fails.
    monkeypatch.setattr(per_tenant, "_gated_tenants_next_read", 0.0)
    await per_tenant_request_callback(_make_info(duration=0.1))

    assert reads == []
    assert _count_by_tenant(counter) == {"gated": 2}


@pytest.mark.asyncio
async def test_request_is_counted_when_the_gated_lookup_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counter = _per_tenant_counter(monkeypatch)

    def fail_lookup(*_args: object) -> None:
        raise ImportError("product_gating")

    monkeypatch.setattr(per_tenant, "fetch_ee_implementation_or_noop", fail_lookup)
    CURRENT_TENANT_ID_CONTEXTVAR.set("tenant_a")
    await per_tenant_request_callback(_make_info(duration=0.1))

    assert _count_by_tenant(counter) == {"tenant_a": 1}


def test_metrics_serves_the_instrumentator_registry_in_single_process_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(prometheus_setup, "PROMETHEUS_MULTIPROC_DIR", None)
    registry = CollectorRegistry()
    Counter("onyx_test_custom_registry_total", "Test", registry=registry).inc()
    app = FastAPI()
    prometheus_setup.expose_prometheus_metrics(app, Instrumentator(registry=registry))
    app.dependency_overrides[verify_metrics_token] = lambda: None

    with TestClient(app) as client:
        response = client.get("/metrics")

    assert response.status_code == 200
    assert "onyx_test_custom_registry_total 1.0" in response.text


def test_inprogress_gauge_increments_during_request() -> None:
    """Verify the in-progress gauge goes up while a request is in flight."""
    registry = CollectorRegistry()
    gauge = Gauge(
        "http_requests_inprogress_test",
        "In-progress requests",
        ["method", "handler"],
        registry=registry,
    )

    request_started = threading.Event()
    request_release = threading.Event()

    app = FastAPI()

    @app.get("/slow")
    def slow_endpoint() -> dict:
        gauge.labels(method="GET", handler="/slow").inc()
        request_started.set()
        request_release.wait(timeout=5)
        gauge.labels(method="GET", handler="/slow").dec()
        return {"status": "done"}

    client = TestClient(app, raise_server_exceptions=False)

    def make_request() -> None:
        client.get("/slow")

    thread = threading.Thread(target=make_request)
    thread.start()

    request_started.wait(timeout=5)
    assert gauge.labels(method="GET", handler="/slow")._value.get() == 1.0

    request_release.set()
    thread.join(timeout=5)
    assert gauge.labels(method="GET", handler="/slow")._value.get() == 0.0


def test_inprogress_gauge_tracks_concurrent_requests() -> None:
    """Verify the gauge correctly counts multiple concurrent in-flight requests."""
    registry = CollectorRegistry()
    gauge = Gauge(
        "http_requests_inprogress_concurrent_test",
        "In-progress requests",
        ["method", "handler"],
        registry=registry,
    )

    # 3 parties: 2 request threads + main thread
    barrier = threading.Barrier(3)
    release = threading.Event()

    app = FastAPI()

    @app.get("/concurrent")
    def concurrent_endpoint() -> dict:
        gauge.labels(method="GET", handler="/concurrent").inc()
        barrier.wait(timeout=5)
        release.wait(timeout=5)
        gauge.labels(method="GET", handler="/concurrent").dec()
        return {"status": "done"}

    client = TestClient(app, raise_server_exceptions=False)

    def make_request() -> None:
        client.get("/concurrent")

    t1 = threading.Thread(target=make_request)
    t2 = threading.Thread(target=make_request)
    t1.start()
    t2.start()

    # All 3 threads meet here — both requests are in-flight
    barrier.wait(timeout=5)
    assert gauge.labels(method="GET", handler="/concurrent")._value.get() == 2.0

    release.set()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert gauge.labels(method="GET", handler="/concurrent")._value.get() == 0.0
