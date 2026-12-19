"""Requests and views of scheduled tasks that the HTTP API and the agent
tools share (operations.py)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Annotated, Literal, NamedTuple
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

from onyx.db.enums import (
    ScheduledTaskRunStatus,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.models import ScheduledTaskRun
from onyx.scheduled_tasks.schedule import EditorMode, EditorPayload, EditorState
from onyx.server.features.scheduled_tasks.models import TaskIntegrationProblem
from onyx.tools.models import IntegrationLinkConfiguration

TaskName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]
TASK_PROMPT_MAX_CHARS = 20_000
TaskPrompt = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=TASK_PROMPT_MAX_CHARS
    ),
]
# A task saved before the limit can keep its longer prompt; see
# `operations.update_task`.
EditedTaskPrompt = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1)
]
# COMPLETED is set only when the rule has no more fires.
RequestedTaskStatus = Literal[ScheduledTaskStatus.ACTIVE, ScheduledTaskStatus.PAUSED]


class EditorSchedule(NamedTuple):
    """A schedule of the task editor, compiled in the task time zone."""

    mode: EditorMode
    payload: EditorPayload


class CronSchedule(NamedTuple):
    """A 5-field cron in the task time zone. A recurring schedule can stop
    after its last fire on the date ``until`` or after ``count`` fires."""

    cron: str
    # False: one run, at the first match.
    recurring: bool
    until: date | None = None
    count: int | None = None


class CalendarSchedule(NamedTuple):
    """RFC 5545 RRULE lines with an optional DTSTART, or a VEVENT
    (schedule.calendar_schedule_rrule). A TZID on DTSTART sets the task time
    zone."""

    text: str


class TaskCreate(BaseModel):
    """A new task. `rrule` is a rule in `timezone` (schedule.py); the
    create validates both."""

    name: TaskName
    prompt: TaskPrompt
    rrule: str
    timezone: str
    editor_mode: EditorMode
    status: RequestedTaskStatus = ScheduledTaskStatus.ACTIVE
    run_immediately: bool = False
    integrations: list[IntegrationLinkConfiguration] | None = None


class TaskUpdate(BaseModel):
    """A partial update; None keeps the value. The update compiles a new
    schedule in `timezone`, else in the task's."""

    name: TaskName | None = None
    prompt: EditedTaskPrompt | None = None
    schedule: EditorSchedule | CalendarSchedule | None = None
    timezone: str | None = None
    status: RequestedTaskStatus | None = None
    integrations: list[IntegrationLinkConfiguration] | None = None


class RunSummary(BaseModel):
    """Shape used both as ``last_run`` on the list payload and as a row in
    the paginated runs listing.
    """

    id: str
    status: ScheduledTaskRunStatus
    trigger_source: ScheduledTaskTriggerSource
    started_at: datetime
    finished_at: datetime | None
    chat_session_id: str | None
    # The chat belongs to an earlier owner of a transferred task, so the
    # owner cannot open it: ``chat_session_id`` and the ``summary`` that
    # quotes the chat are None. A chat that no longer exists has neither
    # either, because no owner of it can be confirmed.
    earlier_owner_chat: bool
    summary: str | None
    skip_reason: str | None
    error_class: str | None
    error_detail: str | None
    revision: int
    viewed_revision: int | None

    @classmethod
    def from_model(
        cls, run: ScheduledTaskRun, chat_access: Mapping[UUID, bool]
    ) -> RunSummary:
        """``chat_access``: for each run chat that exists, whether the viewer
        owns it (``run_chat_access``)."""
        owns_chat = (
            chat_access.get(run.chat_session_id)
            if run.chat_session_id is not None
            else None
        )
        earlier_owner_chat = owns_chat is False
        chat_not_openable = run.chat_session_id is not None and not owns_chat
        return cls(
            id=str(run.id),
            status=run.status,
            trigger_source=run.trigger_source,
            started_at=run.started_at,
            finished_at=run.finished_at,
            chat_session_id=(str(run.chat_session_id) if owns_chat else None),
            earlier_owner_chat=earlier_owner_chat,
            summary=None if chat_not_openable else run.summary,
            skip_reason=run.skip_reason,
            error_class=run.error_class,
            error_detail=run.error_detail,
            revision=run.version,
            # A run whose chat the viewer cannot open (a chat of an earlier
            # owner, or a deleted chat) has nothing to view.
            viewed_revision=run.version if chat_not_openable else run.viewed_revision,
        )


class _ScheduledTaskBase(BaseModel):
    id: str
    name: str
    prompt: str
    human_readable_schedule: str
    rrule: str
    timezone: str
    cron_expression: str | None
    editor_mode: str
    # The editor mode and payload of the rule; None when the editor cannot
    # show it.
    editor_state: EditorState | None
    status: ScheduledTaskStatus
    next_run_at: datetime | None
    last_run: RunSummary | None
    created_at: datetime
    updated_at: datetime


class ScheduledTaskListItem(_ScheduledTaskBase):
    """Row in ``GET /scheduled-tasks``."""

    unviewed_run_count: int


class ScheduledTaskDetail(_ScheduledTaskBase):
    """One task with its next fires and integrations."""

    next_runs: list[datetime]
    # When the dispatcher starts the next run: the first of next_runs plus
    # the task's offset. Null when no run is pending.
    pending_dispatch_at: datetime | None
    # The integrations of the task that a run cannot use now, for the editor.
    integration_problems: list[TaskIntegrationProblem]
    integrations: list[IntegrationLinkConfiguration]


class AdminScheduledTaskItem(_ScheduledTaskBase):
    """Row in ``GET /admin/scheduled-tasks``: a task of any owner."""

    owner_id: str
    owner_email: str
    owner_is_active: bool


class AdminScheduledTaskTransfer(AdminScheduledTaskItem):
    """A transferred task, with the integrations that the new owner cannot
    use now."""

    integration_problems: list[TaskIntegrationProblem]


class AdminScheduledTaskListResponse(BaseModel):
    items: list[AdminScheduledTaskItem]


class TransferScheduledTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_owner_user_id: UUID


class RunNowResponse(BaseModel):
    run_id: str
    status: ScheduledTaskRunStatus


class ApprovalIntegration(BaseModel):
    """An integration that the task's runs get."""

    id: int
    name: str
    # Always null. Released mobile builds refuse a view without the key
    # (TECH-DEBT.md#app-type-null-in-task-views).
    app_type: None = None
    # The user must sign in (again) before a run can use it.
    needs_sign_in: bool


class ApprovalSkill(BaseModel):
    """A skill as the Customize page names it: a built-in by its id, a custom
    skill by its plugin id."""

    id: UUID
    source: Literal["builtin", "custom"]
    name: str
    description: str | None


class _TaskApproval(BaseModel):
    """What the approval card of a task shows, as the task will run. None
    for a list that could not be read."""

    name: str
    prompt: str
    schedule: str
    timezone: str
    rrule: str
    next_runs: list[datetime]
    integrations: list[ApprovalIntegration] | None
    skills: list[ApprovalSkill] | None


class ScheduledTaskCreateApproval(_TaskApproval):
    """The approval card of an agent's new task."""

    kind: Literal["scheduled_task_create"] = "scheduled_task_create"


class ScheduledTaskResumeApproval(_TaskApproval):
    """The approval card of an agent's update that turns a paused task on,
    with the values that the update gives it."""

    kind: Literal["scheduled_task_resume"] = "scheduled_task_resume"
    task_id: str
    # The task's last change when the card was made: the resume runs only on
    # this version of the task.
    task_updated_at: datetime
