from datetime import datetime, timedelta

import pytest

from onyx.db.enums import ScheduledTaskTriggerSource
from onyx.db.seeding.automations import automation_views
from onyx.scheduled_tasks.schedule import next_fires


@pytest.mark.parametrize(
    "when", ["2026-03-01T08:59:59Z", "2026-03-02T09:00:00Z", "2026-12-31T23:59:00Z"]
)
def test_automation_history_follows_the_saved_schedule(when: str) -> None:
    anchor = datetime.fromisoformat(when)
    tasks = automation_views("large", anchor, anchor, {}, {}, [])
    advanced = automation_views("large", anchor, anchor + timedelta(days=1), {}, {}, [])
    assert [task.next_runs for task in advanced] != [task.next_runs for task in tasks]
    assert [task.history for task in advanced] == [task.history for task in tasks]
    for task in tasks:
        assert task.next_runs == next_fires(task.rrule, task.timezone, anchor, 3)
        assert task.next_run_at == next(iter(task.next_runs), None)
        starts = [
            row.started_at
            for row in reversed(task.history)
            if row.trigger_source == ScheduledTaskTriggerSource.SCHEDULED
        ]
        if starts:
            assert task.created_at <= starts[0] <= starts[-1] <= anchor
            assert starts == next_fires(
                task.rrule, task.timezone, starts[0] - timedelta(seconds=1), len(starts)
            )


def test_manual_report_acknowledges_only_its_own_example_history() -> None:
    from uuid import uuid4

    from onyx.db.seeding.models import MockRun

    now = datetime.fromisoformat("2026-03-02T09:00:00Z")
    before = automation_views("populated", now, now, {}, {}, [])
    digest = next(task for task in before if task.id == "dev-task-0")
    assert digest.unviewed_run_count == 1
    run = MockRun(
        task_id=digest.id,
        chat_session_id=uuid4(),
        summary="Done",
        started_at=now,
        finished_at=now,
    )
    after = automation_views("populated", now, now, {}, {}, [run])
    for original, updated in zip(before, after, strict=True):
        if updated.id != digest.id:
            assert updated == original
            continue
        assert [r.id for r in updated.history[1:]] == [r.id for r in original.history]
        assert updated.unviewed_run_count == 0
        assert all(r.viewed_revision == r.revision for r in updated.history)
