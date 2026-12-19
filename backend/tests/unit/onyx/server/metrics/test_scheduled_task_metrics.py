from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from prometheus_client import CollectorRegistry, Counter, Histogram

from onyx.db.enums import (
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.models import ScheduledTaskRun
from onyx.server.metrics import scheduled_task_metrics
from onyx.server.metrics.scheduled_task_metrics import (
    _PENDING_RUN_ENDS,
    _OldestQueuedCollector,
    record_run_end,
    record_run_end_after_commit,
)


@pytest.fixture
def registry() -> Iterator[CollectorRegistry]:
    registry = CollectorRegistry()
    runs = Counter(
        "runs_total", "", ["status", "error_class", "trigger_source"], registry=registry
    )
    duration = Histogram("duration_seconds", "", ["status"], registry=registry)
    with (
        patch.object(scheduled_task_metrics, "SCHEDULED_TASK_RUNS", runs),
        patch.object(scheduled_task_metrics, "SCHEDULED_TASK_RUN_DURATION", duration),
    ):
        yield registry


def _run(
    status: ScheduledTaskRunStatus, error_class: object = None
) -> ScheduledTaskRun:
    started_at = datetime(2026, 1, 1, tzinfo=UTC)
    return ScheduledTaskRun(
        id=uuid4(),
        task_id=uuid4(),
        status=status,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        error_class=error_class,
        started_at=started_at,
        finished_at=started_at + timedelta(seconds=90),
    )


def _end(run: ScheduledTaskRun, prior_status: ScheduledTaskRunStatus | None) -> None:
    session = MagicMock()
    session.info = {}
    record_run_end_after_commit(session, run, prior_status, "tenant_a")
    for _, end in session.info[_PENDING_RUN_ENDS]:
        record_run_end(end)


def test_a_failed_run_is_counted_timed_and_logged(registry: CollectorRegistry) -> None:
    run = _run(ScheduledTaskRunStatus.FAILED, ScheduledTaskErrorClass.TIMEOUT)

    with patch.object(scheduled_task_metrics, "logger", MagicMock()) as logger:
        _end(run, ScheduledTaskRunStatus.RUNNING)

    labels = {
        "status": "FAILED",
        "error_class": "timeout",
        "trigger_source": "SCHEDULED",
    }
    assert registry.get_sample_value("runs_total", labels) == 1
    assert registry.get_sample_value("duration_seconds_sum", {"status": "FAILED"}) == 90
    [call] = logger.info.call_args_list
    assert call.args[0] % call.args[1:] == (
        f"scheduled_task_run_end task_id={run.task_id} run_id={run.id} "
        "tenant_id=tenant_a status=FAILED error_class=timeout "
        "trigger_source=SCHEDULED duration_seconds=90.000"
    )


def test_a_run_that_never_started_is_counted_without_a_duration(
    registry: CollectorRegistry,
) -> None:
    for prior in (None, ScheduledTaskRunStatus.QUEUED):
        _end(_run(ScheduledTaskRunStatus.SKIPPED), prior)

    labels = {"status": "SKIPPED", "error_class": "none", "trigger_source": "SCHEDULED"}
    assert registry.get_sample_value("runs_total", labels) == 2
    assert (
        registry.get_sample_value("duration_seconds_count", {"status": "SKIPPED"})
        is None
    )


def _ages(collector: _OldestQueuedCollector) -> list[float]:
    return [sample.value for family in collector.collect() for sample in family.samples]


def test_the_oldest_queued_age_is_the_largest_fresh_tenant_age() -> None:
    collector = _OldestQueuedCollector()
    assert _ages(collector) == []

    now = datetime.now(tz=UTC)
    collector.record("tenant_a", now - timedelta(minutes=5))
    collector.record("tenant_b", now - timedelta(minutes=20))
    collector.record("tenant_c", None)
    [age] = _ages(collector)
    assert 20 * 60 <= age < 21 * 60

    with patch.object(scheduled_task_metrics.time, "monotonic", return_value=10**9):
        assert _ages(collector) == []


def test_no_queued_run_exports_zero() -> None:
    collector = _OldestQueuedCollector()
    collector.record("tenant_a", None)
    assert _ages(collector) == [0.0]
