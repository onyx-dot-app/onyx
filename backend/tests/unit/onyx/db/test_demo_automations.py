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
