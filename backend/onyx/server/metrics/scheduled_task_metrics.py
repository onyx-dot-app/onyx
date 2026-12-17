"""Automation (scheduled task) run metrics and the run-end log line.

Labels hold only closed enums: no task, run or tenant id. The run-end log
line carries the ids.

The oldest QUEUED age is a gauge that the dispatcher samples once per tenant
tick. The process exports the largest age of the tenants it sampled in the
last ``_OLDEST_QUEUED_SAMPLE_TTL_SECONDS``. Take the max across pods.
"""

import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime

from prometheus_client import Counter, Histogram
from prometheus_client.core import REGISTRY, GaugeMetricFamily, Metric
from prometheus_client.registry import Collector

from onyx.db.enums import ScheduledTaskErrorClass, ScheduledTaskRunStatus
from onyx.db.models import ScheduledTaskRun
from onyx.utils.logger import setup_logger

logger = setup_logger()

_NO_ERROR_CLASS = "none"

SCHEDULED_TASK_RUNS = Counter(
    "onyx_scheduled_task_runs_total",
    "Automation runs that reached a terminal status",
    ["status", "error_class", "trigger_source"],
)

SCHEDULED_TASK_RUN_DURATION = Histogram(
    "onyx_scheduled_task_run_duration_seconds",
    "Time from the start of an automation run to its terminal status, "
    "including approval waits. Runs that never started are not observed.",
    ["status"],
    buckets=[5, 15, 30, 60, 120, 300, 600, 1800, 3600, 4 * 3600, 24 * 3600],
)

SCHEDULED_TASK_DISPATCH_LAG = Histogram(
    "onyx_scheduled_task_dispatch_lag_seconds",
    "Time from the fire time of an automation run (the schedule time, or the "
    "Run now request) to the start of its chat turn",
    ["trigger_source"],
    buckets=[1, 5, 15, 30, 60, 120, 300, 600, 1800, 3600],
)

# Longer than several dispatch ticks (30 s), so one slow tick keeps the sample.
_OLDEST_QUEUED_SAMPLE_TTL_SECONDS = 300.0


class _OldestQueuedCollector(Collector):
    def __init__(self) -> None:
        self._lock = threading.Lock()
        # tenant_id -> (started_at of its oldest QUEUED run or None, monotonic sample time)
        self._samples: dict[str, tuple[datetime | None, float]] = {}

    def record(self, tenant_id: str, oldest_started_at: datetime | None) -> None:
        with self._lock:
            self._samples[tenant_id] = (oldest_started_at, time.monotonic())

    def collect(self) -> Iterator[Metric]:
        now_monotonic = time.monotonic()
        with self._lock:
            for tenant_id, (_, sampled_at) in list(self._samples.items()):
                if now_monotonic - sampled_at > _OLDEST_QUEUED_SAMPLE_TTL_SECONDS:
                    del self._samples[tenant_id]
            oldest = [started for started, _ in self._samples.values()]
        # A process that sampled no tenant (an API server) exports nothing.
        if not oldest:
            return
        now = datetime.now(tz=UTC)
        age = max(
            ((now - started).total_seconds() for started in oldest if started),
            default=0.0,
        )
        family = GaugeMetricFamily(
            "onyx_scheduled_task_oldest_queued_age_seconds",
            "Age of the oldest QUEUED automation run in the tenants that this "
            "process dispatched recently (0 if none is queued)",
        )
        family.add_metric([], max(age, 0.0))
        yield family


_oldest_queued_collector = _OldestQueuedCollector()
REGISTRY.register(_oldest_queued_collector)


def record_oldest_queued(tenant_id: str, oldest_started_at: datetime | None) -> None:
    _oldest_queued_collector.record(tenant_id, oldest_started_at)


def observe_dispatch_lag(
    run: ScheduledTaskRun, fire_at: datetime, started_at: datetime
) -> None:
    try:
        SCHEDULED_TASK_DISPATCH_LAG.labels(
            trigger_source=run.trigger_source.value
        ).observe(max((started_at - fire_at).total_seconds(), 0.0))
    except Exception:
        logger.debug("Failed to record automation dispatch lag", exc_info=True)


def record_run_end(
    run: ScheduledTaskRun, prior_status: ScheduledTaskRunStatus | None, tenant_id: str
) -> None:
    """Count a run that reached a terminal status, and log it once.
    ``prior_status`` is None for a run inserted as terminal (SKIPPED)."""
    started = prior_status not in (None, ScheduledTaskRunStatus.QUEUED)
    duration = (
        (run.finished_at - run.started_at).total_seconds()
        if started and run.finished_at is not None
        else None
    )
    # The column is a string; a row written in this session still holds the enum.
    error_class = (
        run.error_class.value
        if isinstance(run.error_class, ScheduledTaskErrorClass)
        else run.error_class or _NO_ERROR_CLASS
    )
    try:
        SCHEDULED_TASK_RUNS.labels(
            status=run.status.value,
            error_class=error_class,
            trigger_source=run.trigger_source.value,
        ).inc()
        if duration is not None:
            SCHEDULED_TASK_RUN_DURATION.labels(status=run.status.value).observe(
                duration
            )
    except Exception:
        logger.debug("Failed to record automation run end", exc_info=True)
    logger.info(
        "scheduled_task_run_end task_id=%s run_id=%s tenant_id=%s status=%s "
        "error_class=%s trigger_source=%s duration_seconds=%s",
        run.task_id,
        run.id,
        tenant_id,
        run.status.value,
        error_class,
        run.trigger_source.value,
        f"{duration:.3f}" if duration is not None else "none",
    )
