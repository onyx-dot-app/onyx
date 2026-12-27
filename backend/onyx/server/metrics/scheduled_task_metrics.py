"""Automation (scheduled task) run metrics and the run-end log line.

Labels hold only closed enums: no task, run or tenant id. The run-end log
line carries the ids.

The oldest QUEUED age is a gauge that the dispatcher samples once per tenant
tick. The process exports the largest age of the tenants it sampled in the
last ``_OLDEST_QUEUED_SAMPLE_TTL_SECONDS``. Take the max across pods.

Run ends are recorded after the outermost transaction commits, so a
rolled-back end is not recorded. Each
end belongs to the transaction or savepoint that was open when it was queued: a
released savepoint passes its ends to its parent, and a rolled-back one drops
only its own ends. A run that waits for an integration and then resumes ends
twice and is counted at each end, so the counts are approximate.
"""

import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime

from prometheus_client import Counter, Histogram
from prometheus_client.core import REGISTRY, GaugeMetricFamily, Metric
from prometheus_client.registry import Collector
from sqlalchemy import event
from sqlalchemy.orm import Session, SessionTransaction

from onyx.db.enums import ScheduledTaskErrorClass, ScheduledTaskRunStatus
from onyx.db.models import ScheduledTaskRun
from onyx.server.metrics.models import RunEnd
from onyx.utils.logger import setup_logger

logger = setup_logger()

_NO_ERROR_CLASS = "none"

_PENDING_RUN_ENDS = "onyx_pending_scheduled_task_run_ends"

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


def record_run_end_after_commit(
    db_session: Session,
    run: ScheduledTaskRun,
    prior_status: ScheduledTaskRunStatus | None,
    tenant_id: str,
) -> None:
    """Record the end of ``run`` when ``db_session`` commits. ``prior_status``
    is None for a run inserted as terminal (SKIPPED)."""
    started = prior_status not in (None, ScheduledTaskRunStatus.QUEUED)
    # The column is a string; a row written in this session still holds the enum.
    error_class = (
        run.error_class.value
        if isinstance(run.error_class, ScheduledTaskErrorClass)
        else run.error_class or _NO_ERROR_CLASS
    )
    end = RunEnd(
        run_id=run.id,
        task_id=run.task_id,
        tenant_id=tenant_id,
        status=run.status,
        error_class=error_class,
        trigger_source=run.trigger_source,
        duration_seconds=(
            (run.finished_at - run.started_at).total_seconds()
            if started and run.finished_at is not None
            else None
        ),
    )
    transaction = db_session.get_nested_transaction() or db_session.get_transaction()
    if transaction is None:
        raise RuntimeError("Bug: a run end is recorded outside a transaction")
    _pending(db_session).append((transaction, end))


def _pending(session: Session) -> list[tuple[SessionTransaction, RunEnd]]:
    return session.info.setdefault(_PENDING_RUN_ENDS, [])


@event.listens_for(Session, "after_commit")
def _on_commit(session: Session) -> None:
    # Savepoint releases fire this event too. The committing transaction is
    # still the session's current one here.
    pending = session.info.get(_PENDING_RUN_ENDS)
    if not pending:
        return
    committed = session.get_nested_transaction() or session.get_transaction()
    if committed is not None and committed.parent is not None:
        session.info[_PENDING_RUN_ENDS] = [
            (committed.parent if transaction is committed else transaction, end)
            for transaction, end in pending
        ]
        return
    session.info.pop(_PENDING_RUN_ENDS, None)
    for _, end in pending:
        record_run_end(end)


@event.listens_for(Session, "after_soft_rollback")
def _on_rollback(session: Session, previous_transaction: SessionTransaction) -> None:
    pending = session.info.get(_PENDING_RUN_ENDS)
    if not pending:
        return
    if previous_transaction.parent is None:
        session.info.pop(_PENDING_RUN_ENDS, None)
        return
    session.info[_PENDING_RUN_ENDS] = [
        (transaction, end)
        for transaction, end in pending
        if transaction is not previous_transaction
    ]


def record_run_end(end: RunEnd) -> None:
    try:
        SCHEDULED_TASK_RUNS.labels(
            status=end.status.value,
            error_class=end.error_class,
            trigger_source=end.trigger_source.value,
        ).inc()
        if end.duration_seconds is not None:
            SCHEDULED_TASK_RUN_DURATION.labels(status=end.status.value).observe(
                end.duration_seconds
            )
        logger.info(
            "scheduled_task_run_end task_id=%s run_id=%s tenant_id=%s status=%s "
            "error_class=%s trigger_source=%s duration_seconds=%s",
            end.task_id,
            end.run_id,
            end.tenant_id,
            end.status.value,
            end.error_class,
            end.trigger_source.value,
            f"{end.duration_seconds:.3f}"
            if end.duration_seconds is not None
            else "none",
        )
    except Exception:
        logger.debug("Failed to record automation run end", exc_info=True)
