from datetime import UTC, datetime
from uuid import uuid4

import pytest

from onyx.db.enums import ScheduledTaskRunStatus, ScheduledTaskTriggerSource
from onyx.db.models import ScheduledTask, ScheduledTaskRun
from onyx.server.features.scheduled_tasks.api import ScheduledRunContextResponse


@pytest.mark.parametrize("source", list(ScheduledTaskTriggerSource))
def test_run_context_names_the_trigger_of_the_run(
    source: ScheduledTaskTriggerSource,
) -> None:
    run = ScheduledTaskRun(
        id=uuid4(),
        task_id=uuid4(),
        task=ScheduledTask(name="Daily digest"),
        status=ScheduledTaskRunStatus.SUCCEEDED,
        trigger_source=source,
        started_at=datetime(2026, 12, 18, tzinfo=UTC),
        finished_at=None,
        version=1,
        viewed_revision=None,
    )

    context = ScheduledRunContextResponse.from_run(run)

    assert context.trigger_source is source
    assert context.model_dump(mode="json")["trigger_source"] == source.value
