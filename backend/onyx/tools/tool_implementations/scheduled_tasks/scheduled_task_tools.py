"""The scheduled task tools: the root chat agent creates, finds, changes,
runs and deletes the user's scheduled tasks (onyx/scheduled_tasks/operations.py)
in the shape of its model's tool family (SCHEDULE_SHAPES). A chat turn builds
them per response; they have no tool row. Creating a task and turning a
paused task back on wait for the user's approval
(SCHEDULED_TASK_CREATE_APPROVAL, SCHEDULED_TASK_RESUME_APPROVAL)."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, JsonValue
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.approval_request import approved_call_asked_at
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ScheduledTaskRunStatus, ScheduledTaskStatus
from onyx.db.models import User
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import (
    SCHEDULED_TASK_CREATE_ACTION,
    SCHEDULED_TASK_RESUME_ACTION,
)
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.scheduled_tasks import operations
from onyx.scheduled_tasks.models import (
    ScheduledTaskDetail,
    ScheduledTaskListItem,
    TaskCreate,
    TaskUpdate,
)
from onyx.scheduled_tasks.schedule import (
    calendar_schedule_rrule,
    cron_schedule_rrule,
    validate_rrule,
)
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.scheduled_tasks.shapes import (
    CreateRequest,
    CronSchedule,
    FindRequest,
    ScheduleOperation,
    ScheduleShape,
    TaskRequest,
    UpdateRequest,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

# The built-in actions whose calls wait for the user's approval: a new task,
# by either tool family, and an update that turns a paused task on. The user
# approves each one (ALWAYS_ASK_BUILTIN_ACTIONS), so only a turn with a person
# to ask gets these tools (chat/execution.py).
SCHEDULED_TASK_CREATE_APPROVAL = ToolApprovalScope(
    integration_id=None, action_id=SCHEDULED_TASK_CREATE_ACTION
)
SCHEDULED_TASK_RESUME_APPROVAL = ToolApprovalScope(
    integration_id=None, action_id=SCHEDULED_TASK_RESUME_ACTION
)

RecordedStatus = Literal["in_progress", "completed", "failed", "no_update"]
_RECORDED_STATUS: dict[ScheduledTaskRunStatus, RecordedStatus] = {
    ScheduledTaskRunStatus.QUEUED: "in_progress",
    ScheduledTaskRunStatus.RUNNING: "in_progress",
    ScheduledTaskRunStatus.AWAITING_APPROVAL: "in_progress",
    ScheduledTaskRunStatus.SUCCEEDED: "completed",
    ScheduledTaskRunStatus.FAILED: "failed",
    ScheduledTaskRunStatus.CANCELLED: "failed",
    ScheduledTaskRunStatus.SKIPPED: "no_update",
}
_SCHEDULE_STATUS: dict[ScheduledTaskStatus, Literal["active", "paused", "finished"]] = {
    ScheduledTaskStatus.ACTIVE: "active",
    ScheduledTaskStatus.PAUSED: "paused",
    ScheduledTaskStatus.COMPLETED: "finished",
}


class TaskLastRun(BaseModel):
    id: str
    recorded_status: RecordedStatus
    started_at: datetime
    completed_at: datetime | None


class TaskLatestResult(BaseModel):
    """The latest run's result: its summary, or its error."""

    run_id: str
    content_text: str
    is_failure_message: bool
    # The run waits for the user's approval in its chat.
    requires_user_action: bool
    completed_at: datetime | None


class TaskRunDetails(BaseModel):
    last_run: TaskLastRun
    latest_result: TaskLatestResult | None


class TaskView(BaseModel):
    """A task as the tool results give it, in both tool families."""

    id: str
    title: str
    prompt: str
    # The cron or the rule text, as the shape gives it (cron_schedules).
    schedule: str
    # The schedule in words, in the task time zone.
    display_schedule: str
    default_timezone: str
    is_enabled: bool
    schedule_status: Literal["active", "paused", "finished"]
    # Also while the task is paused; None for a finished task.
    next_run_time: datetime | None
    last_run_time: datetime | None
    updated_at: datetime
    url: str
    run_details: TaskRunDetails | None


def task_view(
    task: ScheduledTaskDetail | ScheduledTaskListItem, shape: ScheduleShape
) -> dict[str, JsonValue]:
    """A task in a tool result: its schedule as the shape gives it, its next
    fire and its latest run."""
    run = task.last_run
    return TaskView(
        id=task.id,
        title=task.name,
        prompt=task.prompt,
        schedule=(task.cron_expression or task.human_readable_schedule)
        if shape.cron_schedules
        else task.rrule,
        display_schedule=task.human_readable_schedule,
        default_timezone=task.timezone,
        is_enabled=task.status == ScheduledTaskStatus.ACTIVE,
        schedule_status=_SCHEDULE_STATUS[task.status],
        next_run_time=task.next_run_at,
        last_run_time=None if run is None else run.started_at,
        updated_at=task.updated_at,
        url=f"{WEB_DOMAIN}/app/scheduled-tasks/{task.id}",
        run_details=None
        if run is None
        else TaskRunDetails(
            last_run=TaskLastRun(
                id=run.id,
                recorded_status=_RECORDED_STATUS[run.status],
                started_at=run.started_at,
                completed_at=run.finished_at,
            ),
            latest_result=TaskLatestResult(
                run_id=run.id,
                content_text=run.summary or run.error_detail or "",
                is_failure_message=run.status == ScheduledTaskRunStatus.FAILED,
                requires_user_action=run.status
                == ScheduledTaskRunStatus.AWAITING_APPROVAL,
                completed_at=run.finished_at,
            )
            if run.status.has_results()
            else None,
        ),
    ).model_dump(mode="json")


@contextmanager
def _owner_session(user_id: UUID) -> Iterator[tuple[Session, User]]:
    """A session with the task owner. The operations' errors and schedules
    that do not parse become the call's error result."""
    try:
        with get_session_with_current_tenant() as db_session:
            user = fetch_user_by_id(db_session, user_id)
            if user is None:
                raise ToolCallException(
                    f"User {user_id} not found", "The user was not found."
                )
            yield db_session, user
    except OnyxError as error:
        raise ToolCallException(error.detail, error.detail) from error
    except ValueError as error:
        raise ToolCallException(str(error), str(error)) from error


class _ScheduledTaskTool[R](Tool):
    """One operation of a tool family's shape, for the chat's user. Calls
    run in the user's tenant."""

    rank = ToolRank.SCHEDULED_TASKS
    id = None
    code_mode_exposure = CodeModeExposure.DIRECT

    def __init__(
        self,
        shape: ScheduleShape,
        operation: ScheduleOperation[R],
        *,
        user_id: UUID,
    ) -> None:
        self._shape = shape
        self._operation = operation
        self._user_id = user_id

    @property
    def name(self) -> str:
        return self._operation.name

    @property
    def description(self) -> str:
        return self._operation.description

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self._operation.arguments
        )

    def _request(self, arguments: dict[str, JsonValue]) -> R:
        return parse_tool_arguments(self._operation.arguments, arguments).request()

    def _result(self, message: str, values: dict[str, JsonValue]) -> ToolResult:
        return ToolResult(content=json.dumps({"message": message, **values}))


class ScheduledTaskCreateTool(_ScheduledTaskTool[CreateRequest]):
    display_name = "Create Scheduled Task"
    approval = SCHEDULED_TASK_CREATE_APPROVAL

    def __init__(
        self,
        shape: ScheduleShape,
        *,
        user_id: UUID,
        chat_session_id: UUID,
        timezone: str,
    ) -> None:
        super().__init__(shape, shape.create, user_id=user_id)
        self._chat_session_id = chat_session_id
        # The chat's time zone; a call can name another.
        self._timezone = timezone

    def _new_task(
        self, arguments: dict[str, JsonValue], called_at: datetime
    ) -> TaskCreate:
        """The task of a call that the model made at `called_at`: its
        schedule starts then, and a one-time task runs at the first match
        after it. The time zone is the call's, else the chat's.

        Raises ToolCallException or ValueError when the call does not give a
        valid task, also when the time of a one-time task has passed."""
        request = self._request(arguments)
        timezone = request.timezone or self._timezone
        if isinstance(request.schedule, CronSchedule):
            rrule = cron_schedule_rrule(
                request.schedule.cron, request.schedule.recurring, timezone, called_at
            )
        else:
            rrule, timezone = calendar_schedule_rrule(
                request.schedule.text, timezone, called_at
            )
        return TaskCreate(
            name=request.name,
            prompt=request.prompt,
            rrule=validate_rrule(rrule, timezone, datetime.now(tz=UTC)),
            timezone=timezone,
            # The advanced editor shows the cron of a rule that has one.
            editor_mode="advanced",
        )

    def approval_details(
        self, arguments: dict[str, JsonValue]
    ) -> ToolApprovalDetails | None:
        try:
            task = self._new_task(arguments, datetime.now(tz=UTC))
        except (ToolCallException, ValueError):
            return None
        return ToolApprovalDetails(
            display_name=f"Create the scheduled task \u201c{task.name}\u201d",
            payload=operations.create_approval(self._user_id, task).model_dump(
                mode="json"
            ),
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        with _owner_session(self._user_id) as (db_session, user):
            # The call asked for approval when the model made it.
            asked_at = approved_call_asked_at(
                db_session, self._chat_session_id, invocation.call_id
            )
            task = operations.create_task(
                db_session,
                user,
                self._new_task(invocation.arguments, asked_at or datetime.now(tz=UTC)),
            )
        return self._result(
            f"Created the scheduled task \u201c{task.name}\u201d.",
            {self._shape.task_key: task_view(task, self._shape)},
        )


class ScheduledTaskFindTool(_ScheduledTaskTool[FindRequest]):
    display_name = "Find Scheduled Tasks"

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        request = self._request(invocation.arguments)
        with _owner_session(self._user_id) as (db_session, user):
            tasks: list[ScheduledTaskDetail | ScheduledTaskListItem] = (
                list(operations.list_tasks(db_session, user))
                if request.task_id is None
                else [operations.get_task(db_session, user, request.task_id)]
            )
        return self._result(
            f"Found {len(tasks)} scheduled task{'' if len(tasks) == 1 else 's'}.",
            {self._shape.tasks_key: [task_view(task, self._shape) for task in tasks]},
        )


class ScheduledTaskUpdateTool(_ScheduledTaskTool[UpdateRequest]):
    """Changes a task. A call that turns a paused task on waits for the
    user's approval (SCHEDULED_TASK_RESUME_APPROVAL); other calls run."""

    display_name = "Update Scheduled Task"
    approval = SCHEDULED_TASK_RESUME_APPROVAL

    def _update(self, request: UpdateRequest) -> TaskUpdate:
        return TaskUpdate(
            name=request.name,
            prompt=request.prompt,
            schedule=request.schedule,
            timezone=request.timezone,
            status=None
            if request.enabled is None
            else ScheduledTaskStatus.ACTIVE
            if request.enabled
            else ScheduledTaskStatus.PAUSED,
        )

    def approval_details(
        self, arguments: dict[str, JsonValue]
    ) -> ToolApprovalDetails | None:
        try:
            request = self._request(arguments)
        except ToolCallException:
            return None
        if request.enabled is not True:
            return None
        try:
            approval = operations.resume_approval(
                self._user_id, request.task_id, self._update(request)
            )
        except Exception:
            logger.exception("scheduled_task_resume_approval_failed")
            # The task could not be read, so the call asks with its arguments.
            return ToolApprovalDetails(display_name="Resume the scheduled task")
        if approval is None:
            return None
        return ToolApprovalDetails(
            display_name=f"Resume the scheduled task \u201c{approval.name}\u201d",
            payload=approval.model_dump(mode="json"),
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        request = self._request(invocation.arguments)
        with _owner_session(self._user_id) as (db_session, user):
            task = operations.update_task(
                db_session, user, request.task_id, self._update(request)
            )
        return self._result(
            f"Updated the scheduled task \u201c{task.name}\u201d.",
            {self._shape.task_key: task_view(task, self._shape)},
        )


class ScheduledTaskRunNowTool(_ScheduledTaskTool[TaskRequest]):
    display_name = "Run Scheduled Task"

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        request = self._request(invocation.arguments)
        with _owner_session(self._user_id) as (db_session, user):
            operations.run_task_now(db_session, user, request.task_id)
            task = operations.get_task(db_session, user, request.task_id)
        return self._result(
            f"Started a run of \u201c{task.name}\u201d. Its results show on the "
            "task page.",
            {self._shape.task_key: task_view(task, self._shape)},
        )


class ScheduledTaskDeleteTool(_ScheduledTaskTool[TaskRequest]):
    display_name = "Delete Scheduled Task"

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        request = self._request(invocation.arguments)
        with _owner_session(self._user_id) as (db_session, user):
            operations.delete_task(db_session, user, request.task_id)
        return self._result("Deleted the scheduled task.", {"id": str(request.task_id)})


def scheduled_task_tools(
    shape: ScheduleShape,
    timezone: str,
    *,
    user_id: UUID,
    chat_session_id: UUID,
    can_ask: bool,
) -> list[Tool]:
    """The tools of the shape's operations for the user in the chat;
    `timezone` is the chat's, for new tasks. A new task and an update that
    turns a paused task on wait for the user's approval, so a turn with
    nobody to ask (`can_ask` False) gets neither tool."""
    tools: list[Tool] = [ScheduledTaskFindTool(shape, shape.find, user_id=user_id)]
    if can_ask:
        tools.append(
            ScheduledTaskCreateTool(
                shape,
                user_id=user_id,
                chat_session_id=chat_session_id,
                timezone=timezone,
            )
        )
        if shape.update is not None:
            tools.append(ScheduledTaskUpdateTool(shape, shape.update, user_id=user_id))
    if shape.run_now is not None:
        tools.append(ScheduledTaskRunNowTool(shape, shape.run_now, user_id=user_id))
    if shape.delete is not None:
        tools.append(ScheduledTaskDeleteTool(shape, shape.delete, user_id=user_id))
    return tools
