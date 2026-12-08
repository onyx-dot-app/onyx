"""Prometheus metrics setup for the Onyx API server.

Orchestrates HTTP request instrumentation via ``prometheus-fastapi-instrumentator``:
- Request count, latency histograms, in-progress gauges
- Pool checkout timeout exception handler
- Custom metric callbacks (e.g. slow request counting)
- The /metrics endpoint, in single-process and multiprocess mode

SQLAlchemy connection pool metrics are registered separately via
``setup_postgres_connection_pool_metrics`` during application lifespan
(after engines are created).
"""

import glob
import os
from collections.abc import Iterable, Sequence

from fastapi import Depends, FastAPI, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    generate_latest,
)
from prometheus_client.metrics_core import Metric
from prometheus_client.multiprocess import MultiProcessCollector
from prometheus_client.registry import Collector
from prometheus_fastapi_instrumentator import Instrumentator
from prometheus_fastapi_instrumentator.metrics import default as default_metrics
from sqlalchemy.exc import TimeoutError as SATimeoutError

from onyx.configs.app_configs import PROMETHEUS_MULTIPROC_DIR
from onyx.server.metrics.metrics_auth import verify_metrics_token
from onyx.server.metrics.per_tenant import per_tenant_request_callback
from onyx.server.metrics.postgres_connection_pool import (
    HELD_CONNECTIONS,
    pool_timeout_handler,
)
from onyx.server.metrics.slow_requests import slow_request_callback

_EXCLUDED_HANDLERS = [
    "/health",
    "/metrics",
    "/openapi.json",
]

# Denser buckets for per-handler latency histograms. The instrumentator's
# default (0.1, 0.5, 1) is too coarse for meaningful P95/P99 computation.
_LATENCY_BUCKETS = (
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
)


class _SizedFilesMultiProcessCollector(MultiProcessCollector):
    """prometheus_client creates a worker's metric file empty and sizes it in a
    second step. A scrape between the two steps cannot read the file, so skip
    files that are still empty."""

    def collect(self) -> Iterable[Metric]:
        files = []
        for path in glob.glob(os.path.join(self._path, "*.db")):
            try:
                if os.path.getsize(path) > 0:
                    files.append(path)
            except FileNotFoundError:
                continue
        return self.merge(files, accumulate=True)


def create_prometheus_instrumentator() -> Instrumentator:
    instrumentator = Instrumentator(
        should_group_status_codes=False,
        should_ignore_untemplated=False,
        should_group_untemplated=True,
        should_instrument_requests_inprogress=True,
        inprogress_labels=True,
        excluded_handlers=_EXCLUDED_HANDLERS,
    )
    default_callback = default_metrics(latency_lowr_buckets=_LATENCY_BUCKETS)
    if default_callback:
        instrumentator.add(default_callback)
    return instrumentator


def expose_prometheus_metrics(
    app: FastAPI,
    instrumentator: Instrumentator,
    process_spanning_collectors: Sequence[Collector] = (),
) -> None:
    """Instruments ``app`` and serves GET /metrics.

    In multiprocess mode the scrape reads every worker's metric files, and
    collectors registered in this process's REGISTRY are not served.
    ``process_spanning_collectors`` are collectors that read every worker's
    state themselves, so they are served in multiprocess mode too.
    """
    instrumentator.instrument(app, latency_lowr_buckets=_LATENCY_BUCKETS)

    def metrics() -> Response:
        registry = instrumentator.registry
        if PROMETHEUS_MULTIPROC_DIR:
            registry = CollectorRegistry()
            _SizedFilesMultiProcessCollector(registry, path=PROMETHEUS_MULTIPROC_DIR)
            for collector in process_spanning_collectors:
                registry.register(collector)
        return Response(
            content=generate_latest(registry), media_type=CONTENT_TYPE_LATEST
        )

    app.get("/metrics", dependencies=[Depends(verify_metrics_token)])(metrics)


def setup_prometheus_metrics(app: FastAPI) -> None:
    """Initialize HTTP request metrics for the Onyx API server.

    Must be called in ``get_application()`` BEFORE the app starts, because
    the instrumentator adds middleware via ``app.add_middleware()``.

    Args:
        app: The FastAPI/Starlette application to instrument.
    """
    app.add_exception_handler(SATimeoutError, pool_timeout_handler)

    instrumentator = create_prometheus_instrumentator()
    instrumentator.add(slow_request_callback)
    instrumentator.add(per_tenant_request_callback)
    expose_prometheus_metrics(
        app, instrumentator, process_spanning_collectors=(HELD_CONNECTIONS,)
    )
