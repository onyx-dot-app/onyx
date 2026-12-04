"""Unit tests for SQLAlchemy connection pool Prometheus metrics."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from prometheus_client import REGISTRY
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool, QueuePool

import onyx.server.metrics.postgres_connection_pool as pool_metrics
from onyx.server.metrics.postgres_connection_pool import (
    HeldConnectionsCollector,
    PoolStateCollector,
    _checkout_timeout_total,
    _register_pool_events,
    setup_postgres_connection_pool_metrics,
)
from onyx.utils.middleware import _build_route_map, _match_route
from shared_configs.contextvars import (
    CURRENT_ENDPOINT_CONTEXTVAR,
    CURRENT_TENANT_ID_CONTEXTVAR,
)

# --- Checkout timeout counter ---


def test_checkout_timeout_counter_is_exported_before_any_timeout() -> None:
    exported = {
        sample.labels["engine"]
        for metric in _checkout_timeout_total.collect()
        for sample in metric.samples
        if sample.name == "onyx_db_pool_checkout_timeout_total"
    }
    assert exported == {"unknown"}


# --- PoolStateCollector tests ---


def test_pool_state_collector_reports_pool_stats() -> None:
    """Verify the custom collector reads pool.checkedout/checkedin/overflow/size."""
    mock_pool = MagicMock()
    mock_pool.checkedout.return_value = 5
    mock_pool.checkedin.return_value = 35
    mock_pool.overflow.return_value = 2
    mock_pool.size.return_value = 40

    collector = PoolStateCollector()
    collector.add_pool("sync", mock_pool)

    families = collector.collect()
    # 4 GaugeMetricFamilies: checked_out, checked_in, overflow, size
    assert len(families) == 4

    # Convert to dict for easier assertions
    metrics: dict[str, float] = {}
    for family in families:
        for sample in family.samples:
            metrics[f"{sample.name}:{sample.labels['engine']}"] = sample.value

    assert metrics["onyx_db_pool_checked_out:sync"] == 5
    assert metrics["onyx_db_pool_checked_in:sync"] == 35
    assert metrics["onyx_db_pool_overflow:sync"] == 2
    assert metrics["onyx_db_pool_size:sync"] == 40


def test_pool_state_collector_handles_multiple_engines() -> None:
    """Verify the collector reports metrics for multiple engines."""
    sync_pool = MagicMock()
    sync_pool.checkedout.return_value = 10
    sync_pool.checkedin.return_value = 30
    sync_pool.overflow.return_value = 0
    sync_pool.size.return_value = 40

    readonly_pool = MagicMock()
    readonly_pool.checkedout.return_value = 3
    readonly_pool.checkedin.return_value = 7
    readonly_pool.overflow.return_value = 1
    readonly_pool.size.return_value = 10

    collector = PoolStateCollector()
    collector.add_pool("sync", sync_pool)
    collector.add_pool("readonly", readonly_pool)

    families = collector.collect()
    # Each family should have 2 samples (sync + readonly)
    for family in families:
        assert len(list(family.samples)) == 2


# --- Pool event listener tests ---


def _make_conn_record() -> MagicMock:
    """Create a mock connection record with an info dict."""
    record = MagicMock()
    record.info = {}
    return record


def test_checkout_event_stores_endpoint_and_increments_gauge() -> None:
    """Verify checkout event stores handler on conn_record and increments metrics."""
    engine = MagicMock()
    engine.pool = MagicMock()
    listeners: dict[str, Any] = {}

    # Capture event listeners
    with patch("onyx.server.metrics.postgres_connection_pool.event") as mock_event:

        def capture_listener(target: Any, event_name: str) -> Any:  # noqa: ARG001
            def decorator(fn: Any) -> Any:
                listeners[event_name] = fn
                return fn

            return decorator

        mock_event.listens_for.side_effect = capture_listener
        _register_pool_events(engine, "sync")

    conn_record = _make_conn_record()

    with (
        patch(
            "onyx.server.metrics.postgres_connection_pool.CURRENT_ENDPOINT_CONTEXTVAR"
        ) as mock_ctx,
        patch(
            "onyx.server.metrics.postgres_connection_pool.CURRENT_TENANT_ID_CONTEXTVAR"
        ) as mock_tenant_ctx,
        patch(
            "onyx.server.metrics.postgres_connection_pool.HELD_CONNECTIONS"
        ) as mock_held,
        patch("onyx.server.metrics.postgres_connection_pool._checkout_total"),
    ):
        mock_ctx.get.return_value = "/api/chat/send-message"
        mock_tenant_ctx.get.return_value = "tenant_xyz"
        listeners["checkout"](None, conn_record, None)

    assert conn_record.info["_metrics_endpoint"] == "/api/chat/send-message"
    assert conn_record.info["_metrics_tenant_id"] == "tenant_xyz"
    assert "_metrics_checkout_time" in conn_record.info
    mock_held.add.assert_called_once_with(
        ("/api/chat/send-message", "sync", "tenant_xyz"), 1
    )


def test_checkin_event_observes_hold_duration() -> None:
    """Verify checkin event reads endpoint from conn_record and observes hold time."""
    engine = MagicMock()
    engine.pool = MagicMock()
    listeners: dict[str, Any] = {}

    with patch("onyx.server.metrics.postgres_connection_pool.event") as mock_event:

        def capture_listener(target: Any, event_name: str) -> Any:  # noqa: ARG001
            def decorator(fn: Any) -> Any:
                listeners[event_name] = fn
                return fn

            return decorator

        mock_event.listens_for.side_effect = capture_listener
        _register_pool_events(engine, "sync")

    conn_record = _make_conn_record()
    conn_record.info["_metrics_endpoint"] = "/api/search"
    conn_record.info["_metrics_tenant_id"] = "tenant_abc"
    # Use a deterministic, mocked monotonic clock so the observed hold
    # duration is exact and not subject to wall-clock timing on slow CI.
    checkout_time = 1000.0
    checkin_time = checkout_time + 0.5
    conn_record.info["_metrics_checkout_time"] = checkout_time

    with (
        patch(
            "onyx.server.metrics.postgres_connection_pool.HELD_CONNECTIONS"
        ) as mock_held,
        patch(
            "onyx.server.metrics.postgres_connection_pool._hold_seconds"
        ) as mock_hist,
        patch("onyx.server.metrics.postgres_connection_pool._checkin_total"),
        patch(
            "onyx.server.metrics.postgres_connection_pool.time.monotonic",
            return_value=checkin_time,
        ),
    ):
        mock_hist_labels = MagicMock()
        mock_hist.labels.return_value = mock_hist_labels

        listeners["checkin"](None, conn_record)

        mock_held.add.assert_called_once_with(("/api/search", "sync", "tenant_abc"), -1)
        mock_hist.labels.assert_called_with(handler="/api/search", engine="sync")
        mock_hist_labels.observe.assert_called_once()
        # Observed duration is exactly checkin_time - checkout_time == 0.5s
        observed = mock_hist_labels.observe.call_args[0][0]
        assert observed == 0.5

    # conn_record.info should be cleaned up
    assert "_metrics_endpoint" not in conn_record.info
    assert "_metrics_tenant_id" not in conn_record.info
    assert "_metrics_checkout_time" not in conn_record.info


def test_checkin_with_missing_endpoint_skips_held_gauge() -> None:
    """A checkin without a checkout marker (connection checked out before the
    listeners attached) must not decrement the held gauge below zero."""
    engine = MagicMock()
    engine.pool = MagicMock()
    listeners: dict[str, Any] = {}

    with patch("onyx.server.metrics.postgres_connection_pool.event") as mock_event:

        def capture_listener(target: Any, event_name: str) -> Any:  # noqa: ARG001
            def decorator(fn: Any) -> Any:
                listeners[event_name] = fn
                return fn

            return decorator

        mock_event.listens_for.side_effect = capture_listener
        _register_pool_events(engine, "sync")

    conn_record = _make_conn_record()

    with (
        patch(
            "onyx.server.metrics.postgres_connection_pool.HELD_CONNECTIONS"
        ) as mock_held,
        patch("onyx.server.metrics.postgres_connection_pool._hold_seconds"),
        patch("onyx.server.metrics.postgres_connection_pool._checkin_total"),
    ):
        listeners["checkin"](None, conn_record)

        mock_held.add.assert_not_called()


# --- Held connections by endpoint ---


def _held_by_tenant(engine_label: str) -> dict[str, float]:
    return {
        sample.labels["tenant_id"]: sample.value
        for family in REGISTRY.collect()
        if family.name == "onyx_db_connections_held_by_endpoint"
        for sample in family.samples
        if sample.labels["engine"] == engine_label
    }


def test_held_connections_export_only_held_connections_as_tenants_churn() -> None:
    """Every tenant that checks a connection out and back in leaves no series."""
    engine = create_engine("sqlite://", poolclass=QueuePool, pool_size=5)
    _register_pool_events(engine, "held_churn")
    endpoint_token = CURRENT_ENDPOINT_CONTEXTVAR.set("/api/chat")
    try:
        for index in range(1000):
            tenant_id = f"tenant_churn_{index}"
            tenant_token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
            try:
                with engine.connect():
                    if index % 100 == 0:
                        assert _held_by_tenant("held_churn") == {tenant_id: 1}
            finally:
                CURRENT_TENANT_ID_CONTEXTVAR.reset(tenant_token)
        assert _held_by_tenant("held_churn") == {}

        tenant_token = CURRENT_TENANT_ID_CONTEXTVAR.set("tenant_busy")
        try:
            connections = [engine.connect() for _ in range(3)]
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(tenant_token)
        assert _held_by_tenant("held_churn") == {"tenant_busy": 3}
        for connection in connections:
            connection.close()
        assert _held_by_tenant("held_churn") == {}
    finally:
        CURRENT_ENDPOINT_CONTEXTVAR.reset(endpoint_token)
        engine.dispose()


# --- setup_postgres_connection_pool_metrics tests ---


class _StopWriting(Exception):
    pass


def test_snapshot_writer_retries_when_the_directory_cannot_be_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A file where the snapshot directory's parent should be makes mkdir fail.
    blocker = tmp_path / "multiproc"
    blocker.write_text("")
    collector = HeldConnectionsCollector(blocker / "held")
    collector.add(("/api/chat", "sync", "tenant_a"), 2)
    intervals: list[float] = []

    def end_interval(seconds: float) -> None:
        intervals.append(seconds)
        if len(intervals) == 1:
            blocker.unlink()
        else:
            raise _StopWriting

    monkeypatch.setattr(pool_metrics.time, "sleep", end_interval)
    with pytest.raises(_StopWriting):
        collector.write_snapshots_forever()

    [snapshot] = (blocker / "held").glob("*.json")
    assert json.loads(snapshot.read_text()) == [["/api/chat", "sync", "tenant_a", 2]]


def test_setup_registers_lifecycle_events_for_null_pool_engines() -> None:
    """NullPool engines get lifecycle listeners; only the state gauges need a
    QueuePool. External-pooler deployments rely on the lifecycle metrics."""
    import onyx.db.engine.async_sql_engine as async_sql_engine
    import onyx.db.engine.shard_registry as shard_registry
    import onyx.server.metrics.postgres_connection_pool as pool_metrics

    with (
        patch("onyx.server.metrics.postgres_connection_pool.REGISTRY"),
        patch(
            "onyx.server.metrics.postgres_connection_pool._register_pool_events"
        ) as mock_register,
        patch.object(pool_metrics._collector, "add_pool") as mock_add_pool,
        # setup() subscribes to the process-global hooks; keep this test's
        # subscriptions from leaking into later tests.
        patch.object(shard_registry.shard_engine_hooks, "_callbacks", []),
        patch.object(async_sql_engine.async_engine_hooks, "_callbacks", []),
        patch.object(pool_metrics, "_registered_engines", {}),
        patch.object(pool_metrics, "_collector_registered", False),
    ):
        null_engine = MagicMock()
        null_engine.pool = MagicMock(spec=NullPool)

        setup_postgres_connection_pool_metrics({"null": null_engine})
        mock_register.assert_called_once_with(null_engine, "null")
        mock_add_pool.assert_not_called()


# --- Route matching tests ---


def test_build_route_map_extracts_api_routes() -> None:
    """Verify _build_route_map extracts APIRoute path regexes."""
    app = FastAPI()

    @app.get("/api/test")
    def test_endpoint() -> dict:
        return {}

    @app.get("/api/items/{item_id}")
    def get_item(item_id: str) -> dict:  # noqa: ARG001
        return {}

    route_map = _build_route_map(app)
    # Should have at least the 2 routes we defined
    templates = [template for _, template in route_map]
    assert "/api/test" in templates
    assert "/api/items/{item_id}" in templates


def test_match_route_resolves_parameterized_paths() -> None:
    """Verify _match_route resolves /api/items/abc-123 to /api/items/{item_id}."""
    app = FastAPI()

    @app.get("/api/items/{item_id}")
    def get_item(item_id: str) -> dict:  # noqa: ARG001
        return {}

    route_map = _build_route_map(app)
    result = _match_route(route_map, "/api/items/abc-123")
    assert result == "/api/items/{item_id}"


def test_match_route_returns_none_for_unknown_paths() -> None:
    """Verify _match_route returns None for paths not in the route map."""
    app = FastAPI()

    @app.get("/api/test")
    def test_endpoint() -> dict:
        return {}

    route_map = _build_route_map(app)
    result = _match_route(route_map, "/api/nonexistent")
    assert result is None


def test_match_route_exact_paths() -> None:
    """Verify _match_route handles exact (non-parameterized) paths."""
    app = FastAPI()

    @app.get("/api/health")
    def health() -> dict:
        return {}

    route_map = _build_route_map(app)
    result = _match_route(route_map, "/api/health")
    assert result == "/api/health"
