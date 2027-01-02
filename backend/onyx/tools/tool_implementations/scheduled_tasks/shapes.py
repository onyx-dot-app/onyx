"""The scheduled task tools' shapes in each tool family: the tool names, the
arguments that the model sends, and the descriptions. Each arguments model's
pure `request()` gives the operation's typed request, the same for each
family. A family can leave out an operation: the user edits, runs and deletes
a task on its page too."""

from collections.abc import Mapping
from datetime import date
from typing import Annotated, Literal, NamedTuple
from uuid import UUID

from pydantic import AfterValidator, Field, JsonValue, model_validator

from onyx.db.scheduled_task import clip_summary
from onyx.llm.model_capabilities import ToolFamily
from onyx.prompts.scheduled_task_tools import (
    AUTOMATIONS_CREATE_DESCRIPTION,
    AUTOMATIONS_DTSTART_OFFSET_DESCRIPTION,
    AUTOMATIONS_ENABLED_DESCRIPTION,
    AUTOMATIONS_ID_DESCRIPTION,
    AUTOMATIONS_PEEK_DESCRIPTION,
    AUTOMATIONS_PEEK_ID_DESCRIPTION,
    AUTOMATIONS_PROMPT_DESCRIPTION,
    AUTOMATIONS_RUN_NOW_DESCRIPTION,
    AUTOMATIONS_SCHEDULE_DESCRIPTION,
    AUTOMATIONS_TIMEZONE_DESCRIPTION,
    AUTOMATIONS_TIMING_MODE_DESCRIPTION,
    AUTOMATIONS_TITLE_DESCRIPTION,
    AUTOMATIONS_TRIGGERS_DESCRIPTION,
    AUTOMATIONS_UPDATE_COMPATIBILITY_DESCRIPTION,
    AUTOMATIONS_UPDATE_DESCRIPTION,
    AUTOMATIONS_UPDATE_PROMPT_DESCRIPTION,
    AUTOMATIONS_UPDATE_SCHEDULE_DESCRIPTION,
    AUTOMATIONS_UPDATE_TIMEZONE_DESCRIPTION,
    CRON_CREATE_COUNT_DESCRIPTION,
    CRON_CREATE_CRON_DESCRIPTION,
    CRON_CREATE_DESCRIPTION,
    CRON_CREATE_DURABLE_DESCRIPTION,
    CRON_CREATE_PROMPT_DESCRIPTION,
    CRON_CREATE_RECURRING_DESCRIPTION,
    CRON_CREATE_UNTIL_DESCRIPTION,
    CRON_DELETE_DESCRIPTION,
    CRON_DELETE_ID_DESCRIPTION,
    CRON_LIST_DESCRIPTION,
)
from onyx.scheduled_tasks.models import (
    CalendarSchedule,
    CronSchedule,
    TaskName,
    TaskPrompt,
)
from onyx.scheduled_tasks.schedule import (
    CALENDAR_SCHEDULE_MAX_CHARS,
    CRON_MAX_CHARS,
    MAX_COUNT,
)
from onyx.tools.constants import (
    AUTOMATIONS_CREATE_TOOL_NAME,
    AUTOMATIONS_PEEK_TOOL_NAME,
    AUTOMATIONS_RUN_NOW_TOOL_NAME,
    AUTOMATIONS_UPDATE_TOOL_NAME,
    CRON_CREATE_TOOL_NAME,
    CRON_DELETE_TOOL_NAME,
    CRON_LIST_TOOL_NAME,
)
from onyx.tools.models import ToolArguments


class CreateRequest(NamedTuple):
    name: str
    prompt: str
    schedule: CronSchedule | CalendarSchedule
    timezone: str | None


class FindRequest(NamedTuple):
    task_id: UUID | None


class TaskRequest(NamedTuple):
    """A call of an operation on one task: delete or run now."""

    task_id: UUID


class UpdateRequest(NamedTuple):
    """None keeps the value."""

    task_id: UUID
    name: str | None
    prompt: str | None
    schedule: CalendarSchedule | None
    timezone: str | None
    enabled: bool | None


def _task_id(value: str) -> str:
    try:
        UUID(value)
    except ValueError as e:
        raise ValueError(f"{value!r} is not a task ID") from e
    return value


TaskId = Annotated[str, AfterValidator(_task_id)]


class CronCreateArguments(ToolArguments[CreateRequest]):
    """The shape Claude models are trained on."""

    cron: str = Field(
        min_length=1,
        max_length=CRON_MAX_CHARS,
        description=CRON_CREATE_CRON_DESCRIPTION,
    )
    prompt: TaskPrompt = Field(description=CRON_CREATE_PROMPT_DESCRIPTION)
    recurring: bool = Field(default=True, description=CRON_CREATE_RECURRING_DESCRIPTION)
    durable: bool = Field(default=False, description=CRON_CREATE_DURABLE_DESCRIPTION)
    until: date | None = Field(default=None, description=CRON_CREATE_UNTIL_DESCRIPTION)
    count: int | None = Field(
        default=None, ge=1, le=MAX_COUNT, description=CRON_CREATE_COUNT_DESCRIPTION
    )

    @model_validator(mode="after")
    def _one_end(self) -> "CronCreateArguments":
        if self.until is not None and self.count is not None:
            raise ValueError("Set until or count, not both.")
        if not self.recurring and (self.until is not None or self.count is not None):
            raise ValueError("Set until or count only with recurring: true.")
        return self

    def request(self) -> CreateRequest:
        # The task name is the prompt's first line, shortened.
        return CreateRequest(
            name=clip_summary(self.prompt.splitlines()[0].strip()),
            prompt=self.prompt,
            schedule=CronSchedule(
                cron=self.cron,
                recurring=self.recurring,
                until=self.until,
                count=self.count,
            ),
            timezone=None,
        )


class CronListArguments(ToolArguments[FindRequest]):
    def request(self) -> FindRequest:
        return FindRequest(task_id=None)


class CronDeleteArguments(ToolArguments[TaskRequest]):
    id: TaskId = Field(description=CRON_DELETE_ID_DESCRIPTION)

    def request(self) -> TaskRequest:
        return TaskRequest(task_id=UUID(self.id))


TimingMode = Literal["exact_schedule", "flexible_schedule", "condition_watch"]


def _check_scheduled_timing(
    timing_mode: TimingMode | None, triggers: list[dict[str, JsonValue]] | None
) -> None:
    if timing_mode == "condition_watch" or triggers:
        raise ValueError(
            "Tasks run on a schedule only: use timing_mode exact_schedule or "
            "flexible_schedule, with no triggers."
        )


class AutomationsCreateArguments(ToolArguments[CreateRequest]):
    """The shape OpenAI models are trained on."""

    title: TaskName = Field(description=AUTOMATIONS_TITLE_DESCRIPTION)
    prompt: TaskPrompt = Field(description=AUTOMATIONS_PROMPT_DESCRIPTION)
    schedule: str = Field(
        min_length=1,
        max_length=CALENDAR_SCHEDULE_MAX_CHARS,
        description=AUTOMATIONS_SCHEDULE_DESCRIPTION,
    )
    default_timezone: str | None = Field(
        default=None, description=AUTOMATIONS_TIMEZONE_DESCRIPTION
    )
    timing_mode: TimingMode = Field(description=AUTOMATIONS_TIMING_MODE_DESCRIPTION)
    dtstart_offset_json: str | None = Field(
        default=None, description=AUTOMATIONS_DTSTART_OFFSET_DESCRIPTION
    )
    triggers: list[dict[str, JsonValue]] | None = Field(
        default=None, description=AUTOMATIONS_TRIGGERS_DESCRIPTION
    )

    @model_validator(mode="after")
    def scheduled_timing(self) -> "AutomationsCreateArguments":
        _check_scheduled_timing(self.timing_mode, self.triggers)
        return self

    def request(self) -> CreateRequest:
        return CreateRequest(
            name=self.title,
            prompt=self.prompt,
            schedule=CalendarSchedule(text=self.schedule),
            timezone=self.default_timezone,
        )


class AutomationsUpdateArguments(ToolArguments[UpdateRequest]):
    jawbone_id: TaskId = Field(description=AUTOMATIONS_ID_DESCRIPTION)
    title: TaskName | None = Field(
        default=None, description=AUTOMATIONS_TITLE_DESCRIPTION
    )
    prompt: TaskPrompt | None = Field(
        default=None, description=AUTOMATIONS_UPDATE_PROMPT_DESCRIPTION
    )
    schedule: str | None = Field(
        default=None,
        min_length=1,
        max_length=CALENDAR_SCHEDULE_MAX_CHARS,
        description=AUTOMATIONS_UPDATE_SCHEDULE_DESCRIPTION,
    )
    default_timezone: str | None = Field(
        default=None, description=AUTOMATIONS_UPDATE_TIMEZONE_DESCRIPTION
    )
    is_enabled: bool | None = Field(
        default=None, description=AUTOMATIONS_ENABLED_DESCRIPTION
    )
    timing_mode: TimingMode | None = Field(
        default=None, description=AUTOMATIONS_UPDATE_COMPATIBILITY_DESCRIPTION
    )
    dtstart_offset_json: str | None = Field(
        default=None, description=AUTOMATIONS_UPDATE_COMPATIBILITY_DESCRIPTION
    )
    triggers: list[dict[str, JsonValue]] | None = Field(
        default=None, description=AUTOMATIONS_UPDATE_COMPATIBILITY_DESCRIPTION
    )

    @model_validator(mode="after")
    def scheduled_timing(self) -> "AutomationsUpdateArguments":
        _check_scheduled_timing(self.timing_mode, self.triggers)
        return self

    def request(self) -> UpdateRequest:
        return UpdateRequest(
            task_id=UUID(self.jawbone_id),
            name=self.title,
            prompt=self.prompt,
            schedule=None
            if self.schedule is None
            else CalendarSchedule(text=self.schedule),
            timezone=self.default_timezone,
            enabled=self.is_enabled,
        )


class AutomationsPeekArguments(ToolArguments[FindRequest]):
    jawbone_id: TaskId | None = Field(
        default=None, description=AUTOMATIONS_PEEK_ID_DESCRIPTION
    )

    def request(self) -> FindRequest:
        return FindRequest(
            task_id=None if self.jawbone_id is None else UUID(self.jawbone_id)
        )


class AutomationsRunNowArguments(ToolArguments[TaskRequest]):
    jawbone_id: TaskId = Field(description=AUTOMATIONS_ID_DESCRIPTION)

    def request(self) -> TaskRequest:
        return TaskRequest(task_id=UUID(self.jawbone_id))


class ScheduleOperation[R](NamedTuple):
    """How one tool family names and calls one operation."""

    name: str
    arguments: type[ToolArguments[R]]
    description: str


class ScheduleShape(NamedTuple):
    """How one tool family names and calls the scheduled task operations.
    None: the family has no tool for the operation."""

    create: ScheduleOperation[CreateRequest]
    find: ScheduleOperation[FindRequest]
    delete: ScheduleOperation[TaskRequest] | None
    update: ScheduleOperation[UpdateRequest] | None
    run_now: ScheduleOperation[TaskRequest] | None
    cron_schedules: bool
    task_key: str
    tasks_key: str


SCHEDULE_SHAPES: Mapping[ToolFamily, ScheduleShape] = {
    ToolFamily.OPENAI: ScheduleShape(
        create=ScheduleOperation(
            AUTOMATIONS_CREATE_TOOL_NAME,
            AutomationsCreateArguments,
            AUTOMATIONS_CREATE_DESCRIPTION,
        ),
        find=ScheduleOperation(
            AUTOMATIONS_PEEK_TOOL_NAME,
            AutomationsPeekArguments,
            AUTOMATIONS_PEEK_DESCRIPTION,
        ),
        delete=None,
        update=ScheduleOperation(
            AUTOMATIONS_UPDATE_TOOL_NAME,
            AutomationsUpdateArguments,
            AUTOMATIONS_UPDATE_DESCRIPTION,
        ),
        run_now=ScheduleOperation(
            AUTOMATIONS_RUN_NOW_TOOL_NAME,
            AutomationsRunNowArguments,
            AUTOMATIONS_RUN_NOW_DESCRIPTION,
        ),
        cron_schedules=False,
        task_key="automation",
        tasks_key="automations",
    ),
    ToolFamily.CLAUDE: ScheduleShape(
        create=ScheduleOperation(
            CRON_CREATE_TOOL_NAME, CronCreateArguments, CRON_CREATE_DESCRIPTION
        ),
        find=ScheduleOperation(
            CRON_LIST_TOOL_NAME, CronListArguments, CRON_LIST_DESCRIPTION
        ),
        delete=ScheduleOperation(
            CRON_DELETE_TOOL_NAME, CronDeleteArguments, CRON_DELETE_DESCRIPTION
        ),
        update=None,
        run_now=None,
        cron_schedules=True,
        task_key="task",
        tasks_key="tasks",
    ),
}
SCHEDULE_CREATE_TOOL_NAMES = frozenset(
    shape.create.name for shape in SCHEDULE_SHAPES.values()
)
SCHEDULE_FIND_TOOL_NAMES = frozenset(
    shape.find.name for shape in SCHEDULE_SHAPES.values()
)
SCHEDULE_TOOL_NAMES = frozenset(
    operation.name
    for shape in SCHEDULE_SHAPES.values()
    for operation in (
        shape.create,
        shape.find,
        shape.delete,
        shape.update,
        shape.run_now,
    )
    if operation is not None
)
