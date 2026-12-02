"""SQLAlchemy connection pool Prometheus metrics.

Provides production-grade visibility into database connection pool state:

- Pool state gauges (checked-out, idle, overflow, configured size)
- Pool lifecycle counters (checkouts, checkins, creates, invalidations, timeouts)
- Per-endpoint connection attribution (which endpoints hold connections, for how long)

Metrics are collected via two mechanisms:
1. Custom Prometheus Collectors that read pool state and held connections on
   each /metrics scrape
2. SQLAlchemy pool event listeners (checkout, checkin, connect, invalidate) for
   counters, histograms, and attribution
"""

import json
import os
import threading
import time
import uuid
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse
from prometheus_client import Counter, Histogram
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import REGISTRY, Collector
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import ConnectionPoolEntry, PoolProxiedConnection, QueuePool

from onyx.configs.app_configs import PROMETHEUS_MULTIPROC_DIR
from onyx.db.engine.async_sql_engine import async_engine_hooks
from onyx.db.engine.shard_registry import is_default_shard, shard_engine_hooks
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import (
    CURRENT_ENDPOINT_CONTEXTVAR,
    CURRENT_TENANT_ID_CONTEXTVAR,
)

logger = setup_logger()

# --- Pool lifecycle counters (event-driven) ---

_checkout_total = Counter(
    "onyx_db_pool_checkout_total",
    "Total connection checkouts from the pool",
    ["engine"],
)

_checkin_total = Counter(
    "onyx_db_pool_checkin_total",
    "Total connection checkins to the pool",
    ["engine"],
)

_connections_created_total = Counter(
    "onyx_db_pool_connections_created_total",
    "Total new database connections created",
    ["engine"],
)

_invalidations_total = Counter(
    "onyx_db_pool_invalidations_total",
    "Total connection invalidations",
    ["engine"],
)

_checkout_timeout_total = Counter(
    "onyx_db_pool_checkout_timeout_total",
    "Total connection checkout timeouts",
    ["engine"],
)
# The timeout handler cannot tell which engine timed out. Export its only
# series at 0 so the first timeout is an increase that rate() can see.
_TIMEOUT_ENGINE_LABEL = "unknown"
_checkout_timeout_total.labels(engine=_TIMEOUT_ENGINE_LABEL)

# --- Per-endpoint attribution (event-driven) ---

# (handler, engine, tenant_id)
_HeldKey = tuple[str, str, str]

# Under multiprocess mode each worker process writes the connections it holds
# to a file in this subdirectory of PROMETHEUS_MULTIPROC_DIR.
HELD_SNAPSHOT_SUBDIR = "db_connections_held"
_HELD_SNAPSHOT_INTERVAL_SECONDS = 5.0
# A worker whose file is older than this has ended; its connections no longer
# count.
_HELD_SNAPSHOT_STALE_SECONDS = 30.0


class HeldConnectionsCollector(Collector):
    """Exports onyx_db_connections_held_by_endpoint: connections checked out
    now, by handler, engine and tenant.

    Only keys with held connections are kept, so a handler or tenant whose
    connections return to the pool leaves no series. With a snapshot
    directory (multiprocess mode), the scrape adds the snapshots of the other
    worker processes to this process's live counts.
    """

    def __init__(self, snapshot_dir: Path | None) -> None:
        self._held: dict[_HeldKey, int] = {}
        self._lock = threading.Lock()
        self._snapshot_dir = snapshot_dir
        # The id keeps a new process with a reused PID apart from an old file.
        self._snapshot_path = (
            snapshot_dir / f"{os.getpid()}-{uuid.uuid4().hex}.json"
            if snapshot_dir is not None
            else None
        )

    def add(self, key: _HeldKey, delta: int) -> None:
        with self._lock:
            count = self._held.get(key, 0) + delta
            if count > 0:
                self._held[key] = count
            else:
                self._held.pop(key, None)

    def write_snapshots_forever(self) -> None:
        """Writes this process's held connections at an interval, so the
        worker that serves a scrape can add them."""
        if self._snapshot_dir is None or self._snapshot_path is None:
            raise RuntimeError("Bug: snapshots need a snapshot directory")
        temporary = self._snapshot_path.with_suffix(".tmp")
        while True:
            with self._lock:
                rows = [[*key, count] for key, count in self._held.items()]
            try:
                self._snapshot_dir.mkdir(parents=True, exist_ok=True)
                temporary.write_text(json.dumps(rows))
                os.replace(temporary, self._snapshot_path)
            except OSError:
                # Other workers drop this worker's connections until a write
                # succeeds.
                logger.warning("Could not write the held connections", exc_info=True)
            time.sleep(_HELD_SNAPSHOT_INTERVAL_SECONDS)

    def collect(self) -> list[GaugeMetricFamily]:
        with self._lock:
            totals = dict(self._held)
        if self._snapshot_dir is not None:
            now = time.time()
            for path in self._snapshot_dir.glob("*.json"):
                if path == self._snapshot_path:
                    continue
                try:
                    if now - path.stat().st_mtime > _HELD_SNAPSHOT_STALE_SECONDS:
                        path.unlink(missing_ok=True)
                        continue
                    rows: list[tuple[str, str, str, int]] = json.loads(path.read_text())
                except (OSError, ValueError):
                    continue
                for handler, engine, tenant_id, count in rows:
                    key = (handler, engine, tenant_id)
                    totals[key] = totals.get(key, 0) + count

        held = GaugeMetricFamily(
            "onyx_db_connections_held_by_endpoint",
            "Number of DB connections currently held, by endpoint and engine",
            labels=["handler", "engine", "tenant_id"],
        )
        for key, count in totals.items():
            held.add_metric(list(key), count)
        return [held]

    def describe(self) -> list[GaugeMetricFamily]:
        # Unchecked collector: the series depend on runtime state.
        return []


HELD_CONNECTIONS = HeldConnectionsCollector(
    Path(PROMETHEUS_MULTIPROC_DIR) / HELD_SNAPSHOT_SUBDIR
    if PROMETHEUS_MULTIPROC_DIR
    else None
)
REGISTRY.register(HELD_CONNECTIONS)

_hold_seconds = Histogram(
    "onyx_db_connection_hold_seconds",
    "Duration a DB connection is held by an endpoint",
    ["handler", "engine"],
)


def pool_timeout_handler(
    request: Request,  # noqa: ARG001
    exc: Exception,
) -> JSONResponse:
    """Increment the checkout timeout counter and return 503."""
    _checkout_timeout_total.labels(engine=_TIMEOUT_ENGINE_LABEL).inc()
    return JSONResponse(
        status_code=503,
        content={
            "detail": "Database connection pool timeout",
            "error": str(exc),
        },
    )


class PoolStateCollector(Collector):
    """Custom Prometheus collector that reads QueuePool state on each scrape.

    Uses pool.checkedout(), pool.checkedin(), pool.overflow(), and pool.size()
    for an atomic snapshot of pool state. Registered engines are stored as
    (label, pool) tuples to avoid holding references to the full Engine.
    """

    def __init__(self) -> None:
        self._pools: list[tuple[str, QueuePool]] = []
        self._lock = threading.Lock()

    def add_pool(self, label: str, pool: QueuePool) -> None:
        # Shard engines register from request threads while scrapes iterate.
        # Upsert by label: a rebuilt engine replaces its disposed pool.
        with self._lock:
            self._pools = [(lb, pl) for lb, pl in self._pools if lb != label]
            self._pools.append((label, pool))

    def collect(self) -> list[GaugeMetricFamily]:
        checked_out = GaugeMetricFamily(
            "onyx_db_pool_checked_out",
            "Currently checked-out connections",
            labels=["engine"],
        )
        checked_in = GaugeMetricFamily(
            "onyx_db_pool_checked_in",
            "Idle connections available in the pool",
            labels=["engine"],
        )
        overflow = GaugeMetricFamily(
            "onyx_db_pool_overflow",
            "Current overflow connections beyond pool_size",
            labels=["engine"],
        )
        size = GaugeMetricFamily(
            "onyx_db_pool_size",
            "Configured pool size",
            labels=["engine"],
        )

        with self._lock:
            pools = list(self._pools)
        for label, pool in pools:
            checked_out.add_metric([label], pool.checkedout())
            checked_in.add_metric([label], pool.checkedin())
            overflow.add_metric([label], pool.overflow())
            size.add_metric([label], pool.size())

        return [checked_out, checked_in, overflow, size]

    def describe(self) -> list[GaugeMetricFamily]:
        # Return empty to mark this as an "unchecked" collector. Prometheus
        # skips upfront descriptor validation and just calls collect() at
        # scrape time. Required because our metrics are dynamic (engine
        # labels depend on which engines are registered at runtime).
        return []


def _register_pool_events(engine: Engine, label: str) -> None:
    """Attach pool event listeners for metrics collection.

    Listens to checkout, checkin, connect, and invalidate events.
    Stores per-connection metadata on connection_record.info for attribution.
    """

    @event.listens_for(engine, "checkout")
    def on_checkout(
        dbapi_conn: DBAPIConnection,  # noqa: ARG001
        conn_record: ConnectionPoolEntry,
        conn_proxy: PoolProxiedConnection,  # noqa: ARG001
    ) -> None:
        handler = CURRENT_ENDPOINT_CONTEXTVAR.get() or "unknown"
        tenant_id = CURRENT_TENANT_ID_CONTEXTVAR.get() or "unknown"
        conn_record.info["_metrics_endpoint"] = handler
        conn_record.info["_metrics_tenant_id"] = tenant_id
        conn_record.info["_metrics_checkout_time"] = time.monotonic()
        _checkout_total.labels(engine=label).inc()
        HELD_CONNECTIONS.add((handler, label, tenant_id), 1)

    @event.listens_for(engine, "checkin")
    def on_checkin(
        dbapi_conn: DBAPIConnection,  # noqa: ARG001
        conn_record: ConnectionPoolEntry,
    ) -> None:
        handler = conn_record.info.pop("_metrics_endpoint", None)
        tenant_id = conn_record.info.pop("_metrics_tenant_id", "unknown")
        start = conn_record.info.pop("_metrics_checkout_time", None)
        _checkin_total.labels(engine=label).inc()
        # A connection checked out before the listeners attached (engine built
        # while registration raced) carries no marker; decrementing would leave
        # the gauge negative forever.
        if handler is not None:
            HELD_CONNECTIONS.add((handler, label, tenant_id), -1)
        if start is not None:
            _hold_seconds.labels(handler=handler or "unknown", engine=label).observe(
                time.monotonic() - start
            )

    @event.listens_for(engine, "connect")
    def on_connect(
        dbapi_conn: DBAPIConnection,  # noqa: ARG001
        conn_record: ConnectionPoolEntry,  # noqa: ARG001
    ) -> None:
        _connections_created_total.labels(engine=label).inc()

    @event.listens_for(engine, "invalidate")
    def on_invalidate(
        dbapi_conn: DBAPIConnection,  # noqa: ARG001
        conn_record: ConnectionPoolEntry,
        exception: BaseException | None,  # noqa: ARG001
    ) -> None:
        _invalidations_total.labels(engine=label).inc()
        # Defensively clean up the held-connections gauge in case checkin
        # doesn't fire after invalidation (e.g. hard pool shutdown).
        handler = conn_record.info.pop("_metrics_endpoint", None)
        tenant_id = conn_record.info.pop("_metrics_tenant_id", "unknown")
        start = conn_record.info.pop("_metrics_checkout_time", None)
        if handler:
            HELD_CONNECTIONS.add((handler, label, tenant_id), -1)
        if start is not None:
            _hold_seconds.labels(handler=handler or "unknown", engine=label).observe(
                time.monotonic() - start
            )


_collector = PoolStateCollector()
# Label -> the engine registered under it. Holding the Engine (not just an id)
# makes the identity check safe against id reuse after garbage collection, and
# lets a rebuilt engine (reset flows) replace its predecessor's registration.
_registered_engines: dict[str, Engine] = {}
_registration_lock = threading.Lock()
_collector_registered = False


def _register_engine_pool(label: str, engine: Engine | AsyncEngine) -> None:
    """Register one engine's pool with the shared collector.

    Repeated calls for the same engine are no-ops (the hooks deliver
    at-least-once); a different engine under a known label replaces the stale
    registration. Engines using NullPool report lifecycle events only.
    For AsyncEngine, events are registered on the underlying sync_engine.
    """
    sync_engine_for_identity = (
        engine.sync_engine if isinstance(engine, AsyncEngine) else engine
    )
    with _registration_lock:
        if _registered_engines.get(label) is sync_engine_for_identity:
            return
        _registered_engines[label] = sync_engine_for_identity

    sync_engine = sync_engine_for_identity
    pool = sync_engine.pool

    # Lifecycle events fire for every pool class. Under NullPool (external
    # pooler deployments) they are the only app-side connection metrics.
    _register_pool_events(sync_engine, label)

    if isinstance(pool, QueuePool):
        _collector.add_pool(label, pool)
        logger.info("Registered pool metrics for engine '%s'", label)
    else:
        logger.info(
            "Registered pool lifecycle metrics for engine '%s' (%s has no pool state)",
            label,
            type(pool).__name__,
        )


def setup_postgres_connection_pool_metrics(
    engines: dict[str, Engine | AsyncEngine],
) -> None:
    """Register pool metrics for the provided engines and all shard engines.

    ``engines`` maps labels to the default shard's engines (e.g. ``sync``,
    ``async``, ``readonly``). Lazily-created shard engines register through the
    engine-creation hooks under ``sync_<shard>`` / ``async_<shard>``.
    """

    def register_async_shard(shard: str, engine: AsyncEngine) -> None:
        # The default async engine registers above under its historical label.
        if not is_default_shard(shard):
            _register_engine_pool(f"async_{shard}", engine)

    for label, engine in engines.items():
        _register_engine_pool(label, engine)

    shard_engine_hooks.subscribe(
        lambda shard, engine: _register_engine_pool(f"sync_{shard}", engine)
    )
    async_engine_hooks.subscribe(register_async_shard)

    global _collector_registered
    with _registration_lock:
        first_setup = not _collector_registered
        _collector_registered = True
    if first_setup:
        REGISTRY.register(_collector)
        if PROMETHEUS_MULTIPROC_DIR:
            threading.Thread(
                target=HELD_CONNECTIONS.write_snapshots_forever,
                daemon=True,
                name="held-connections-snapshots",
            ).start()
