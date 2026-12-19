"""Which turns get the create tool, and how a task's latest run reads in
tool results."""

from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest

from onyx.chat.execution import _schedule_tools
from onyx.chat.models import ChatTurnSetup
from onyx.db.enums import (
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.integrations.models import ApprovalMode
from onyx.llm.model_capabilities import ToolFamily
from onyx.scheduled_tasks.models import RunSummary, ScheduledTaskListItem
from onyx.tools.tool_implementations.scheduled_tasks.scheduled_task_tools import (
    task_view,
)
from onyx.tools.tool_implementations.scheduled_tasks.shapes import SCHEDULE_SHAPES

NOW = datetime(2026, 12, 2, 22, 0, tzinfo=UTC)


def test_an_eval_run_gets_no_tool_that_asks() -> None:
    """An eval run has nobody to ask, so it gets no create or update tool,
    and each tool it gets needs no approval."""
    setup = Mock(spec=ChatTurnSetup)
    setup.approval_mode = ApprovalMode.RUN_WITHOUT_ASKING
    setup.chat_session_id = uuid4()
    for family, shape in SCHEDULE_SHAPES.items():
        tools = _schedule_tools(setup, Mock(id=uuid4()))(shape, "UTC")
        names = {tool.name for tool in tools}
        assert shape.create.name not in names, family
        assert shape.update is None or shape.update.name not in names, family
        assert shape.find.name in names, family
        assert all(tool.approval is None for tool in tools), family


def _task(run_status: ScheduledTaskRunStatus | None) -> ScheduledTaskListItem:
    run_id = uuid4()
    return ScheduledTaskListItem(
        id=str(uuid4()),
        name="Report",
        prompt="Write the report.",
        human_readable_schedule="Every day at 9:00 AM",
        rrule="DTSTART:20261201T090000\nRRULE:FREQ=DAILY",
        timezone="UTC",
        cron_expression="0 9 * * *",
        editor_mode="advanced",
        editor_state=None,
        persona_id=None,
        model_configuration_id=None,
        status=ScheduledTaskStatus.ACTIVE,
        next_run_at=NOW,
        last_run=None
        if run_status is None
        else RunSummary(
            id=str(run_id),
            status=run_status,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
            started_at=NOW,
            finished_at=NOW if run_status.is_terminal() else None,
            chat_session_id=None,
            summary="Done." if run_status == ScheduledTaskRunStatus.SUCCEEDED else None,
            skip_reason=None,
            error_class=None,
            error_detail="Boom"
            if run_status == ScheduledTaskRunStatus.FAILED
            else None,
            revision=1,
            viewed_revision=None,
        ),
        created_at=NOW,
        updated_at=NOW,
        unviewed_run_count=0,
    )


@pytest.mark.parametrize(
    ("status", "recorded", "result"),
    [
        (ScheduledTaskRunStatus.QUEUED, "in_progress", None),
        (ScheduledTaskRunStatus.RUNNING, "in_progress", None),
        (
            ScheduledTaskRunStatus.AWAITING_APPROVAL,
            "in_progress",
            {
                "content_text": "",
                "is_failure_message": False,
                "requires_user_action": True,
            },
        ),
        (
            ScheduledTaskRunStatus.SUCCEEDED,
            "completed",
            {
                "content_text": "Done.",
                "is_failure_message": False,
                "requires_user_action": False,
            },
        ),
        (
            ScheduledTaskRunStatus.FAILED,
            "failed",
            {
                "content_text": "Boom",
                "is_failure_message": True,
                "requires_user_action": False,
            },
        ),
        (
            ScheduledTaskRunStatus.CANCELLED,
            "failed",
            {
                "content_text": "",
                "is_failure_message": False,
                "requires_user_action": False,
            },
        ),
        (
            ScheduledTaskRunStatus.SKIPPED,
            "no_update",
            {
                "content_text": "",
                "is_failure_message": False,
                "requires_user_action": False,
            },
        ),
    ],
)
def test_the_latest_run_reads_as_its_recorded_status_and_result(
    status: ScheduledTaskRunStatus,
    recorded: str,
    result: dict[str, object] | None,
) -> None:
    for shape in SCHEDULE_SHAPES.values():
        details = task_view(_task(status), shape)["run_details"]
        assert isinstance(details, dict)
        last_run = details["last_run"]
        assert isinstance(last_run, dict)
        assert last_run["recorded_status"] == recorded
        latest = details["latest_result"]
        if result is None:
            assert latest is None
        else:
            assert isinstance(latest, dict)
            assert {key: latest[key] for key in result} == result


def test_a_run_that_needs_an_integration_asks_the_user_to_act() -> None:
    task = _task(ScheduledTaskRunStatus.FAILED)
    assert task.last_run is not None
    task.last_run.error_class = ScheduledTaskErrorClass.NEEDS_INTEGRATION
    task.last_run.error_detail = "Slack"
    details = task_view(task, SCHEDULE_SHAPES[ToolFamily.CLAUDE])["run_details"]
    assert isinstance(details, dict)
    latest = details["latest_result"]
    assert isinstance(latest, dict)
    assert latest["requires_user_action"] is True
    assert latest["content_text"] == "Connect Slack in the run chat to finish this run."


def test_a_failed_run_without_a_detail_names_its_error_class() -> None:
    task = _task(ScheduledTaskRunStatus.FAILED)
    assert task.last_run is not None
    task.last_run.error_class = ScheduledTaskErrorClass.AGENT_EXCEPTION.value
    task.last_run.error_detail = None
    details = task_view(task, SCHEDULE_SHAPES[ToolFamily.CLAUDE])["run_details"]
    assert isinstance(details, dict)
    latest = details["latest_result"]
    assert isinstance(latest, dict)
    assert latest["is_failure_message"] is True
    assert latest["content_text"] == "The run did not finish (agent_exception)."


def test_a_task_with_no_run_has_no_run_details() -> None:
    view = task_view(_task(None), SCHEDULE_SHAPES[ToolFamily.CLAUDE])
    assert view["run_details"] is None
    assert view["schedule"] == "0 9 * * *"
    assert task_view(_task(None), SCHEDULE_SHAPES[ToolFamily.OPENAI])["schedule"] == (
        "DTSTART:20261201T090000\nRRULE:FREQ=DAILY"
    )
