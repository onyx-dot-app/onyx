"""Each tool family's scheduled task arguments give the same typed request,
and the tool definitions keep the names and required arguments of the
shapes that the models are trained on."""

from datetime import date
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.llm.model_capabilities import ToolFamily
from onyx.scheduled_tasks.models import TASK_PROMPT_MAX_CHARS
from onyx.tools.interface import parse_tool_arguments, tool_definition_from_arguments
from onyx.tools.models import ToolCallException
from onyx.tools.tool_implementations.scheduled_tasks.shapes import (
    SCHEDULE_SHAPES,
    SCHEDULE_TOOL_NAMES,
    AutomationsCreateArguments,
    AutomationsPeekArguments,
    AutomationsRunNowArguments,
    AutomationsUpdateArguments,
    CalendarSchedule,
    CreateRequest,
    CronCreateArguments,
    CronDeleteArguments,
    CronListArguments,
    CronSchedule,
    FindRequest,
    TaskRequest,
    UpdateRequest,
)

VEVENT = (
    "BEGIN:VEVENT\nDTSTART;TZID=Europe/Berlin:20261207T090000\n"
    "RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO\nEND:VEVENT"
)


def test_cron_create_names_the_task_by_the_first_line_of_its_prompt() -> None:
    arguments = parse_tool_arguments(
        CronCreateArguments,
        {
            "cron": "0 9 * * 1-5",
            "prompt": "  Summarize my unread email\nThen post it to #team.",
            "durable": True,
        },
    )

    assert arguments.request() == CreateRequest(
        name="Summarize my unread email",
        prompt="Summarize my unread email\nThen post it to #team.",
        schedule=CronSchedule(cron="0 9 * * 1-5", recurring=True),
        timezone=None,
    )


def test_cron_create_that_is_not_recurring_asks_for_one_run() -> None:
    request = parse_tool_arguments(
        CronCreateArguments,
        {"cron": "30 14 3 12 *", "prompt": "Check the deploy", "recurring": False},
    ).request()

    assert request.schedule == CronSchedule(cron="30 14 3 12 *", recurring=False)


def test_cron_create_can_end_a_recurring_task() -> None:
    by_date = parse_tool_arguments(
        CronCreateArguments,
        {"cron": "0 9 * * 1-5", "prompt": "Digest", "until": "2026-12-31"},
    ).request()
    by_count = parse_tool_arguments(
        CronCreateArguments,
        {"cron": "0 9 * * 1-5", "prompt": "Digest", "count": 5},
    ).request()

    assert by_date.schedule == CronSchedule(
        cron="0 9 * * 1-5", recurring=True, until=date(2026, 12, 31)
    )
    assert by_count.schedule == CronSchedule(
        cron="0 9 * * 1-5", recurring=True, count=5
    )


@pytest.mark.parametrize(
    "arguments",
    [
        {"until": "2026-12-31", "count": 5},
        {"recurring": False, "count": 5},
        {"count": 0},
    ],
)
def test_cron_create_refuses_an_end_that_cannot_apply(
    arguments: dict[str, JsonValue],
) -> None:
    with pytest.raises(ToolCallException):
        parse_tool_arguments(
            CronCreateArguments,
            {"cron": "0 9 * * 1-5", "prompt": "Digest", **arguments},
        )


def test_cron_list_and_delete_requests() -> None:
    task_id = uuid4()

    assert parse_tool_arguments(CronListArguments, {}).request() == FindRequest(None)
    assert parse_tool_arguments(
        CronDeleteArguments, {"id": str(task_id)}
    ).request() == TaskRequest(task_id)
    with pytest.raises(ToolCallException, match="is not a task ID"):
        parse_tool_arguments(CronDeleteArguments, {"id": "job-1"})


def test_automations_create_keeps_the_vevent_and_its_timezone() -> None:
    request = parse_tool_arguments(
        AutomationsCreateArguments,
        {
            "title": "Biweekly sync notes",
            "prompt": "Write the sync notes.",
            "schedule": VEVENT,
            "default_timezone": "America/New_York",
            "timing_mode": "exact_schedule",
            "model": "any",
        },
    ).request()

    assert request == CreateRequest(
        name="Biweekly sync notes",
        prompt="Write the sync notes.",
        schedule=CalendarSchedule(text=VEVENT),
        timezone="America/New_York",
    )


@pytest.mark.parametrize(
    "timing",
    [
        {"timing_mode": "condition_watch"},
        {
            "timing_mode": "exact_schedule",
            "triggers": [{"connector_type": "gmail", "webhook_name": "message"}],
        },
    ],
)
def test_automations_create_names_the_supported_timing_modes(
    timing: dict[str, JsonValue],
) -> None:
    with pytest.raises(
        ToolCallException, match="exact_schedule or flexible_schedule"
    ) as error:
        parse_tool_arguments(
            AutomationsCreateArguments,
            {"title": "Watch", "prompt": "Watch it.", "schedule": "FREQ=DAILY"}
            | timing,
        )
    assert "exact_schedule or flexible_schedule" in error.value.llm_facing_message


def test_automations_update_peek_and_run_now_requests() -> None:
    task_id = uuid4()

    assert parse_tool_arguments(
        AutomationsUpdateArguments,
        {"jawbone_id": str(task_id), "is_enabled": False, "schedule": None},
    ).request() == UpdateRequest(
        task_id=task_id,
        name=None,
        prompt=None,
        schedule=None,
        timezone=None,
        enabled=False,
    )
    assert parse_tool_arguments(
        AutomationsUpdateArguments,
        {"jawbone_id": str(task_id), "schedule": "FREQ=HOURLY"},
    ).request().schedule == CalendarSchedule(text="FREQ=HOURLY")
    assert parse_tool_arguments(AutomationsPeekArguments, {}).request() == FindRequest(
        None
    )
    assert parse_tool_arguments(
        AutomationsPeekArguments, {"jawbone_id": str(task_id)}
    ).request() == FindRequest(task_id)
    assert parse_tool_arguments(
        AutomationsRunNowArguments, {"jawbone_id": str(task_id)}
    ).request() == TaskRequest(task_id)


@pytest.mark.parametrize(
    ("arguments", "values"),
    [
        (CronCreateArguments, {"cron": "1," * 200 + "2 * * * *", "prompt": "Run."}),
        (
            AutomationsCreateArguments,
            {
                "title": "Long",
                "prompt": "Run.",
                "schedule": "FREQ=DAILY\n" + "X-NOTE:a\n" * 600,
                "timing_mode": "exact_schedule",
            },
        ),
        (
            AutomationsUpdateArguments,
            {"jawbone_id": str(uuid4()), "schedule": "FREQ=DAILY;" * 500},
        ),
    ],
)
def test_a_schedule_longer_than_its_limit_is_rejected_before_parsing(
    arguments: type[CronCreateArguments]
    | type[AutomationsCreateArguments]
    | type[AutomationsUpdateArguments],
    values: dict[str, JsonValue],
) -> None:
    with pytest.raises(ToolCallException):
        parse_tool_arguments(arguments, values)


def test_an_update_prompt_longer_than_the_task_limit_is_rejected() -> None:
    """The resume card shows the new prompt, so a prompt that the update
    cannot save fails before the card."""
    with pytest.raises(ToolCallException):
        parse_tool_arguments(
            AutomationsUpdateArguments,
            {
                "jawbone_id": str(uuid4()),
                "is_enabled": True,
                "prompt": "x" * (TASK_PROMPT_MAX_CHARS + 1),
            },
        )


_TRAINED = {
    # until and count are Onyx's own, optional, so the trained calls work.
    "CronCreate": (
        {"cron", "prompt", "recurring", "durable", "until", "count"},
        {"cron", "prompt"},
    ),
    "CronList": (set(), set()),
    "CronDelete": ({"id"}, {"id"}),
    "automations_create": (
        {
            "title",
            "prompt",
            "schedule",
            "default_timezone",
            "timing_mode",
            "dtstart_offset_json",
            "triggers",
        },
        {"title", "prompt", "schedule", "timing_mode"},
    ),
    "automations_update": (
        {
            "jawbone_id",
            "title",
            "prompt",
            "schedule",
            "default_timezone",
            "is_enabled",
            "timing_mode",
            "dtstart_offset_json",
            "triggers",
        },
        {"jawbone_id"},
    ),
    "automations_peek": ({"jawbone_id"}, set()),
    "automations_run_now": ({"jawbone_id"}, {"jawbone_id"}),
}


def test_each_tool_definition_has_the_trained_arguments() -> None:
    definitions = {
        operation.name: tool_definition_from_arguments(
            operation.name, operation.description, operation.arguments
        )
        for shape in SCHEDULE_SHAPES.values()
        for operation in (
            shape.create,
            shape.find,
            shape.delete,
            shape.update,
            shape.run_now,
        )
        if operation is not None
    }

    assert set(definitions) == SCHEDULE_TOOL_NAMES == set(_TRAINED)
    for name, (properties, required) in _TRAINED.items():
        parameters = definitions[name].parameters
        found = parameters.get("properties", {})
        needed = parameters.get("required", [])
        assert isinstance(found, dict) and isinstance(needed, list), name
        assert set(found) == properties, name
        assert set(needed) == required, name


def test_each_family_has_a_create_and_a_find_tool() -> None:
    assert {
        family: (shape.create.name, shape.find.name)
        for family, shape in SCHEDULE_SHAPES.items()
    } == {
        ToolFamily.CLAUDE: ("CronCreate", "CronList"),
        ToolFamily.OPENAI: ("automations_create", "automations_peek"),
    }
