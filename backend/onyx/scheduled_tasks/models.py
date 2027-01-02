"""Requests and views of scheduled tasks that the HTTP API and the agent
tools share (operations.py)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal, NamedTuple
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

from onyx.chat.mention_models import PromptMention, PromptMentions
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
    # The hosted page that the task refreshes; the owner must be able to
    # edit it.
    page_id: UUID | None = None
    mentions: PromptMentions = Field(default_factory=list)


class TaskUpdate(BaseModel):
    """A partial update; None keeps the value. The update compiles a new
    schedule in `timezone`, else in the task's."""

    name: TaskName | None = None
    prompt: EditedTaskPrompt | None = None
    schedule: EditorSchedule | CalendarSchedule | None = None
    timezone: str | None = None
    status: RequestedTaskStatus | None = None
    integrations: list[IntegrationLinkConfiguration] | None = None
    # Only a request that sets the field changes the page: an id names the
    # page that the task refreshes, and None removes it.
    page_id: UUID | None = None
    # None keeps the mentions whose `/name` the prompt still holds.
    mentions: PromptMentions | None = None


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
    summary: str | None
    skip_reason: str | None
    error_class: str | None
    error_detail: str | None
    revision: int
    viewed_revision: int | None
    # The version of its page that the run published; None for a run that
    # published none, and for a run without a page.
    published_page_version: int | None = None
    # The revision of the last write that the run made to the saved data of
    # its page; None for a run that made none.
    page_data_revision: int | None = None

    @classmethod
    def from_model(cls, run: ScheduledTaskRun) -> RunSummary:
        return cls(
            id=str(run.id),
            status=run.status,
            trigger_source=run.trigger_source,
            started_at=run.started_at,
            finished_at=run.finished_at,
            chat_session_id=(
                str(run.chat_session_id) if run.chat_session_id is not None else None
            ),
            summary=run.summary,
            skip_reason=run.skip_reason,
            error_class=run.error_class,
            error_detail=run.error_detail,
            revision=run.version,
            viewed_revision=run.viewed_revision,
            published_page_version=run.published_page_version,
            page_data_revision=run.page_data_revision,
        )


class TaskPage(BaseModel):
    """The hosted page that a task refreshes."""

    artifact_id: UUID
    # The page's title, else its file name. None for a page that is gone.
    name: str | None
    # False: the page is gone. The task cannot run or resume, and an active
    # one pauses. It stays true while hosted pages are off.
    available: bool


class _ScheduledTaskBase(BaseModel):
    id: str
    name: str
    prompt: str
    mentions: list[PromptMention]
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
    # None: the task names no page.
    page: TaskPage | None = None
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


class SchedulePreview(BaseModel):
    """An editor schedule that is not saved: its description and next fires,
    or the reason that a save would refuse it."""

    human_readable_schedule: str | None
    next_runs: list[datetime]
    error: str | None
    # The shortest time between two runs that a save allows; 0 means no limit.
    min_interval_minutes: int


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
