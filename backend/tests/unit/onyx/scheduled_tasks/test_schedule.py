import random
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from unittest.mock import patch
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from croniter import croniter
from dateutil.rrule import rrulestr
from pydantic import TypeAdapter, ValidationError

from onyx.scheduled_tasks import schedule
from onyx.scheduled_tasks.operations import preview_schedule
from onyx.scheduled_tasks.schedule import (
    AdvancedPayload,
    DailyWeeklyPayload,
    EditorMode,
    EditorPayload,
    EditorState,
    IntervalPayload,
    TimezoneName,
    calendar_schedule_rrule,
    compile_to_rrule,
    compute_next_dispatch_at,
    cron_schedule_rrule,
    cron_to_rrule,
    decode_editor_state,
    describe_rrule,
    dispatch_fire,
    format_rrule,
    next_fires,
    offset_seconds,
    parse_rrule,
    rrule_to_cron,
    validate_rrule,
)

START = datetime(2026, 1, 1)
DAILY_9 = "DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0"
LA = "America/Los_Angeles"


@pytest.mark.parametrize(
    ("cron", "lines"),
    [
        ("* * * * *", ["RRULE:FREQ=MINUTELY"]),
        ("*/15 * * * *", ["RRULE:FREQ=HOURLY;BYMINUTE=0,15,30,45"]),
        ("5,10-12 * * * *", ["RRULE:FREQ=HOURLY;BYMINUTE=5,10,11,12"]),
        ("* 9 * * *", ["RRULE:FREQ=MINUTELY;BYHOUR=9"]),
        (
            "0 */6 * * *",
            ["RRULE:FREQ=DAILY;BYHOUR=0,6,12,18;BYMINUTE=0"],
        ),
        ("30 9 * * *", ["RRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=30"]),
        (
            "0 9 * * 1-5",
            ["RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0"],
        ),
        ("0 0 * * 0", ["RRULE:FREQ=WEEKLY;BYDAY=SU;BYHOUR=0;BYMINUTE=0"]),
        (
            "0 0 1,15 * *",
            ["RRULE:FREQ=MONTHLY;BYMONTHDAY=1,15;BYHOUR=0;BYMINUTE=0"],
        ),
        (
            "30 9 */10 * *",
            ["RRULE:FREQ=MONTHLY;BYMONTHDAY=1,11,21,31;BYHOUR=9;BYMINUTE=30"],
        ),
        ("0 0 L * *", ["RRULE:FREQ=MONTHLY;BYMONTHDAY=-1;BYHOUR=0;BYMINUTE=0"]),
        ("0 9 * * 5#3", ["RRULE:FREQ=MONTHLY;BYDAY=3FR;BYHOUR=9;BYMINUTE=0"]),
        ("0 9 * * L5", ["RRULE:FREQ=MONTHLY;BYDAY=-1FR;BYHOUR=9;BYMINUTE=0"]),
        (
            "0 9 * 2 L0",
            ["RRULE:FREQ=YEARLY;BYMONTH=2;BYDAY=-1SU;BYHOUR=9;BYMINUTE=0"],
        ),
        (
            "0 9 * * 1#1,1#3",
            ["RRULE:FREQ=MONTHLY;BYDAY=1MO,3MO;BYHOUR=9;BYMINUTE=0"],
        ),
        ("0 9 * 3 *", ["RRULE:FREQ=DAILY;BYMONTH=3;BYHOUR=9;BYMINUTE=0"]),
        (
            "0 0 29 2 *",
            ["RRULE:FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29;BYHOUR=0;BYMINUTE=0"],
        ),
        ("15 * * 6 1", ["RRULE:FREQ=HOURLY;BYMONTH=6;BYDAY=MO;BYMINUTE=15"]),
        # Cron fires when either day matches, so each day gets a line.
        (
            "0 0 1,15 * 1",
            [
                "RRULE:FREQ=MONTHLY;BYMONTHDAY=1,15;BYHOUR=0;BYMINUTE=0",
                "RRULE:FREQ=WEEKLY;BYDAY=MO;BYHOUR=0;BYMINUTE=0",
            ],
        ),
    ],
)
def test_cron_converts_to_a_rule_with_the_same_fires_and_back(
    cron: str, lines: list[str]
) -> None:
    rule = cron_to_rrule(cron, START)

    assert rule.splitlines()[1:] == lines
    assert rrule_to_cron(rule) == cron
    after = datetime(2026, 5, 25, 8, 59, 30, tzinfo=UTC)
    cron_fires = croniter(cron, after)
    expected = [cron_fires.get_next(datetime) for _ in range(200)]
    window_end = after + timedelta(days=3653)
    assert next_fires(rule, "UTC", after, 200) == [
        fire for fire in expected if fire <= window_end
    ]


@pytest.mark.parametrize(
    ("cron", "canonical"),
    [
        ("0 9 * * MON-FRI", "0 9 * * 1-5"),
        ("0-59/20 * * * *", "*/20 * * * *"),
        # A step reads well only for three or more values.
        ("0-59/30 * * * *", "0,30 * * * *"),
        ("0 9 * 1,12 *", "0 9 * 1,12 *"),
    ],
)
def test_a_cron_form_comes_back_in_numbers(cron: str, canonical: str) -> None:
    assert rrule_to_cron(cron_to_rrule(cron, START)) == canonical


def test_the_rule_starts_at_the_minute_of_dtstart() -> None:
    rule = cron_to_rrule("* * * * *", datetime(2026, 1, 1, 9, 30, 45, 120))

    assert rule.splitlines()[0] == "DTSTART:20260101T093000"


@pytest.mark.parametrize(
    "rule",
    [
        "DTSTART:20260101T000000\nRRULE:FREQ=MINUTELY;INTERVAL=45",
        "DTSTART:20260101T000000\nRRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=TU",
        "DTSTART:20260101T000000\nRRULE:FREQ=DAILY;COUNT=3",
        "DTSTART:20260101T000000\nRRULE:FREQ=MONTHLY;BYDAY=-1FR",
        "DTSTART:20260101T000030\nRRULE:FREQ=HOURLY;BYMINUTE=0",
        "DTSTART:20260105T090000\nRRULE:FREQ=MONTHLY;BYDAY=MO,1MO",
    ],
)
def test_a_rule_with_no_cron_form_has_no_cron(rule: str) -> None:
    assert rrule_to_cron(rule) is None


def test_an_interval_rule_fires_at_exact_intervals_from_its_start() -> None:
    saved = datetime(2026, 3, 5, 12, 7, 33, tzinfo=UTC)
    rule = compile_to_rrule(IntervalPayload(unit="minutes", every=45), "UTC", saved)

    assert rule == "DTSTART:20260305T125200\nRRULE:FREQ=MINUTELY;INTERVAL=45"
    assert next_fires(rule, "UTC", saved, 3) == [
        datetime(2026, 3, 5, 12, 52, tzinfo=UTC),
        datetime(2026, 3, 5, 13, 37, tzinfo=UTC),
        datetime(2026, 3, 5, 14, 22, tzinfo=UTC),
    ]


def test_a_day_interval_starts_at_the_next_time_of_day() -> None:
    saved = datetime(2026, 3, 5, 10, 0, tzinfo=UTC)
    payload = IntervalPayload(unit="days", every=3, time_of_day="09:00")
    rule = compile_to_rrule(payload, "UTC", saved)

    assert rule == (
        "DTSTART:20260306T090000\nRRULE:FREQ=DAILY;INTERVAL=3;BYHOUR=9;BYMINUTE=0"
    )
    assert next_fires(rule, "UTC", saved, 2) == [
        datetime(2026, 3, 6, 9, 0, tzinfo=UTC),
        datetime(2026, 3, 9, 9, 0, tzinfo=UTC),
    ]


def test_daily_and_weekly_payloads_have_a_cron_form() -> None:
    saved = datetime(2026, 3, 5, 10, 0, tzinfo=UTC)
    weekly = DailyWeeklyPayload(time_of_day="09:30", weekdays=[5, 1, 3])
    daily = DailyWeeklyPayload(time_of_day="18:00")

    assert rrule_to_cron(compile_to_rrule(weekly, LA, saved)) == "30 9 * * 1,3,5"
    assert rrule_to_cron(compile_to_rrule(daily, LA, saved)) == "0 18 * * *"
    assert rrule_to_cron(
        compile_to_rrule(AdvancedPayload(cron="0 9 * * 1-5"), LA, saved)
    ) == ("0 9 * * 1-5")


def test_an_interval_starts_one_interval_after_the_save_in_the_task_timezone() -> None:
    saved = datetime(2026, 3, 5, 10, 0, tzinfo=UTC)
    rule = compile_to_rrule(IntervalPayload(unit="hours", every=2), LA, saved)

    assert rule.splitlines()[0] == "DTSTART:20260305T040000"
    task_id = uuid4()
    offset = timedelta(seconds=offset_seconds(task_id))
    assert compute_next_dispatch_at(rule, LA, saved, task_id) == (
        datetime(2026, 3, 5, 12, 0, tzinfo=UTC) + offset
    )


def test_an_ordinal_day_fires_on_that_day_of_each_month() -> None:
    rule = "DTSTART:20260101T093000\nRRULE:FREQ=MONTHLY;BYDAY=-1FR"

    assert next_fires(rule, "UTC", datetime(2026, 1, 1, tzinfo=UTC), 3) == [
        datetime(2026, 1, 30, 9, 30, tzinfo=UTC),
        datetime(2026, 2, 27, 9, 30, tzinfo=UTC),
        datetime(2026, 3, 27, 9, 30, tzinfo=UTC),
    ]


def test_a_rule_with_count_ends_after_its_last_fire() -> None:
    rule = "DTSTART:20260101T090000\nRRULE:FREQ=DAILY;COUNT=2"
    task_id = uuid4()
    last = datetime(2026, 1, 2, 9, 0, tzinfo=UTC)

    assert next_fires(rule, "UTC", datetime(2025, 12, 1, tzinfo=UTC), 5) == [
        datetime(2026, 1, 1, 9, 0, tzinfo=UTC),
        last,
    ]
    assert next_fires(rule, "UTC", last, 1) == []
    handled = last + timedelta(seconds=offset_seconds(task_id))
    assert compute_next_dispatch_at(rule, "UTC", handled, task_id, handled) is None


def test_a_rule_with_until_ends_at_that_local_time() -> None:
    rule = "DTSTART:20260101T090000\nRRULE:FREQ=DAILY;UNTIL=20260103T090000"

    assert next_fires(rule, LA, datetime(2026, 1, 1, tzinfo=UTC), 5) == [
        datetime(2026, 1, 1, 17, 0, tzinfo=UTC),
        datetime(2026, 1, 2, 17, 0, tzinfo=UTC),
        datetime(2026, 1, 3, 17, 0, tzinfo=UTC),
    ]


def test_a_local_time_stays_the_same_across_a_daylight_saving_change() -> None:
    rule = compile_to_rrule(
        DailyWeeklyPayload(time_of_day="09:00"),
        LA,
        datetime(2026, 3, 5, tzinfo=UTC),
    )

    assert next_fires(rule, LA, datetime(2026, 3, 6, tzinfo=UTC), 4) == [
        datetime(2026, 3, 6, 17, 0, tzinfo=UTC),
        datetime(2026, 3, 7, 17, 0, tzinfo=UTC),
        datetime(2026, 3, 8, 16, 0, tzinfo=UTC),
        datetime(2026, 3, 9, 16, 0, tzinfo=UTC),
    ]


def test_fires_move_forward_through_a_repeated_hour() -> None:
    rule = cron_to_rrule("*/30 * * * *", START)
    after = datetime(2026, 11, 1, 8, 10, tzinfo=UTC)

    fires = next_fires(rule, LA, after, 6)

    # 01:00 and 01:30 PST (09:00 and 09:30 UTC) repeat local times that
    # already fired, so they do not fire.
    assert fires == [
        datetime(2026, 11, 1, 8, 30, tzinfo=UTC),
        datetime(2026, 11, 1, 10, 0, tzinfo=UTC),
        datetime(2026, 11, 1, 10, 30, tzinfo=UTC),
        datetime(2026, 11, 1, 11, 0, tzinfo=UTC),
        datetime(2026, 11, 1, 11, 30, tzinfo=UTC),
        datetime(2026, 11, 1, 12, 0, tzinfo=UTC),
    ]


@pytest.mark.parametrize(
    ("rule", "step"),
    [
        (
            "DTSTART:20000101T000000\nRRULE:FREQ=MINUTELY;INTERVAL=7",
            timedelta(minutes=7),
        ),
        (
            "DTSTART:20000101T001300\nRRULE:FREQ=HOURLY;INTERVAL=5;BYDAY=MO,TH",
            timedelta(hours=5),
        ),
        (
            "DTSTART:20000101T000000\nRRULE:FREQ=DAILY;INTERVAL=3;BYHOUR=9;BYMINUTE=0",
            timedelta(days=3),
        ),
        (
            "DTSTART:20000105T080000\nRRULE:FREQ=WEEKLY;INTERVAL=3;BYDAY=TU,SA",
            timedelta(weeks=3),
        ),
        (
            "DTSTART:20000101T000000\nRRULE:FREQ=MINUTELY;BYHOUR=9;BYMONTHDAY=-1",
            timedelta(minutes=1),
        ),
        ("DTSTART:19040229T090000\nRRULE:FREQ=YEARLY", None),
        ("DTSTART:20000131T090000\nRRULE:FREQ=MONTHLY;INTERVAL=5", None),
        ("DTSTART:20000105T093000\nRRULE:FREQ=MONTHLY;INTERVAL=3;BYDAY=-1FR", None),
    ],
)
def test_a_rule_with_an_old_start_gives_the_same_fires(
    rule: str, step: timedelta | None
) -> None:
    after = datetime(2026, 3, 5, 12, 34, 56)
    reference = rule
    if step is not None:
        # The reference starts on the same grid just before ``after``, so
        # dateutil does not step through each period since 2000.
        start = parse_rrule(rule).dtstart
        moved = start + step * ((after - start) // step - 1)
        reference = f"DTSTART:{moved:%Y%m%dT%H%M%S}\n" + rule.split("\n", 1)[1]

    assert next_fires(rule, "UTC", after.replace(tzinfo=UTC), 5) == [
        fire.replace(tzinfo=UTC)
        for fire in rrulestr(reference).xafter(after, count=5)
        if fire <= after + timedelta(days=3653)
    ]


@pytest.mark.parametrize(
    "rule_line",
    [
        "FREQ=SECONDLY",
        "FREQ=MINUTELY;BYSECOND=30",
        "FREQ=MONTHLY;BYDAY=MO;BYSETPOS=-1",
        "FREQ=YEARLY;BYWEEKNO=20",
        "FREQ=YEARLY;BYYEARDAY=100",
    ],
)
def test_a_rule_part_with_no_description_is_rejected(rule_line: str) -> None:
    with pytest.raises(ValueError, match="Use only these rule parts: FREQ"):
        parse_rrule(f"DTSTART:20260101T000000\nRRULE:{rule_line}")


@pytest.mark.parametrize(
    "rule",
    [
        "RRULE:FREQ=DAILY",
        "DTSTART:20260101T000000Z\nRRULE:FREQ=DAILY",
        "DTSTART;TZID=America/New_York:20260101T000000\nRRULE:FREQ=DAILY",
        "DTSTART:20260101T000000",
        "DTSTART:20260101T000000\nRRULE:FREQ=WEEKLY;BYDAY=-1FR",
        "DTSTART:20260101T000000\nRRULE:FREQ=DAILY;COUNT=2;UNTIL=20260301T000000",
        "DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=24",
        "DTSTART:20260101T000000\nRRULE:FREQ=MONTHLY;BYMONTHDAY=0",
        "DTSTART:20260101T000000\nRRULE:FREQ=DAILY;INTERVAL=0",
    ],
)
def test_a_malformed_rule_is_rejected(rule: str) -> None:
    with pytest.raises(ValueError):
        parse_rrule(rule)


def test_a_timezone_must_be_an_iana_name() -> None:
    adapter = TypeAdapter(TimezoneName)

    assert adapter.validate_python(LA) == LA
    assert adapter.validate_python("UTC") == "UTC"
    for name in ("Mars/Olympus_Mons", "PST8PDT-ish", ""):
        with pytest.raises(ValidationError, match="IANA name"):
            adapter.validate_python(name)


@pytest.mark.parametrize(
    ("rule_line", "description"),
    [
        ("FREQ=MINUTELY", "Every minute"),
        ("FREQ=MINUTELY;INTERVAL=45", "Every 45 minutes"),
        ("FREQ=HOURLY;INTERVAL=3", "Every 3 hours at minute 30"),
        ("FREQ=HOURLY;BYMINUTE=0,30", "Every hour at minutes 0 and 30"),
        ("FREQ=MINUTELY;BYHOUR=9", "Every minute during hour 9"),
        ("FREQ=DAILY", "Every day at 9:30 AM"),
        ("FREQ=DAILY;BYHOUR=9,17;BYMINUTE=0", "Every day at 9:00 AM and 5:00 PM"),
        (
            "FREQ=DAILY;BYHOUR=0,6,12,18;BYMINUTE=0,30",
            "Every day at minutes 0 and 30 of hours 0, 6, 12 and 18",
        ),
        (
            "FREQ=WEEKLY;INTERVAL=2;BYDAY=TU,TH;BYHOUR=14;BYMINUTE=5",
            "Every 2 weeks on Tuesday and Thursday at 2:05 PM",
        ),
        ("FREQ=WEEKLY", "Every week on Monday at 9:30 AM"),
        ("FREQ=MONTHLY;BYDAY=-1FR", "Every month on the last Friday at 9:30 AM"),
        ("FREQ=MONTHLY;BYDAY=2MO", "Every month on the second Monday at 9:30 AM"),
        (
            "FREQ=MONTHLY;BYMONTHDAY=1,-1",
            "Every month on day 1 and the last day at 9:30 AM",
        ),
        ("FREQ=MONTHLY", "Every month on day 5 at 9:30 AM"),
        (
            "FREQ=YEARLY;BYMONTH=3,9;BYMONTHDAY=15",
            "Every year in March and September on day 15 of the month at 9:30 AM",
        ),
        ("FREQ=DAILY;COUNT=5", "Every day at 9:30 AM for 5 times"),
        (
            "FREQ=DAILY;UNTIL=20261231T235900",
            "Every day at 9:30 AM until Dec 31, 2026 at 11:59 PM",
        ),
        ("FREQ=WEEKLY;BYDAY=FR;COUNT=1", "Once on Jan 9, 2026 at 9:30 AM"),
    ],
)
def test_each_rule_part_has_a_description(rule_line: str, description: str) -> None:
    assert describe_rrule(f"DTSTART:20260105T093000\nRRULE:{rule_line}", "UTC") == (
        description
    )


def test_a_rule_with_two_lines_describes_both() -> None:
    assert describe_rrule(cron_to_rrule("0 0 1 * 1", START), "UTC") == (
        "Every month on day 1 at 12:00 AM, and every week on Monday at 12:00 AM"
    )


def test_next_fires_treats_a_naive_after_as_utc() -> None:
    assert next_fires(DAILY_9, "UTC", datetime(2026, 5, 25, 9, 0), 1) == [  # noqa: DTZ001 - naive input
        datetime(2026, 5, 26, 9, 0, tzinfo=UTC)
    ]


_TASK_ID = UUID("8a6e0f2c-3b1d-4c5e-9f7a-0123456789ab")


@patch.object(schedule, "SCHEDULED_TASK_FIRE_WINDOW_SECONDS", 300)
def test_offset_is_stable_per_task_and_inside_the_window() -> None:
    offsets = [offset_seconds(uuid4()) for _ in range(200)]

    assert offset_seconds(_TASK_ID) == offset_seconds(UUID(str(_TASK_ID)))
    assert all(0 <= offset < 300 for offset in offsets)
    assert len(set(offsets)) > 1


def test_offset_is_zero_when_the_window_is_off() -> None:
    with patch.object(schedule, "SCHEDULED_TASK_FIRE_WINDOW_SECONDS", 0):
        assert offset_seconds(_TASK_ID) == 0
        assert compute_next_dispatch_at(
            DAILY_9, "UTC", datetime(2026, 5, 25, 8, 0, tzinfo=UTC), _TASK_ID
        ) == datetime(2026, 5, 25, 9, 0, tzinfo=UTC)


def _dispatches(
    rule: str, start: datetime, count: int, task_id: UUID
) -> list[datetime]:
    """Advance the way the dispatcher does: from the moment the run is due."""
    fires: list[datetime] = []
    after = start
    handled: datetime | None = None
    for _ in range(count):
        nxt = compute_next_dispatch_at(rule, "UTC", after, task_id, handled)
        assert nxt is not None and nxt > after
        fires.append(nxt)
        after = handled = nxt
    return fires


@pytest.mark.parametrize(
    ("cron", "step"),
    [("* * * * *", timedelta(minutes=1)), ("0 9 * * *", timedelta(days=1))],
)
def test_the_offset_keeps_every_fire(cron: str, step: timedelta) -> None:
    rule = cron_to_rrule(cron, START)
    start = datetime(2026, 5, 25, 8, 59, 30, tzinfo=UTC)

    for task_id in [uuid4() for _ in range(20)] + [_TASK_ID]:
        offset = timedelta(seconds=offset_seconds(task_id))
        dispatches = _dispatches(rule, start, 30, task_id)
        first = dispatches[0] - offset

        assert [d - offset for d in dispatches] == [first] + next_fires(
            rule, "UTC", first, 29
        )
        assert all(b - a == step for a, b in pairwise(dispatches))


@pytest.mark.parametrize("cron", ["* * * * *", "*/15 * * * *", "0 9 * * *"])
def test_the_next_dispatch_is_always_after_now(cron: str) -> None:
    rule = cron_to_rrule(cron, START)
    base = datetime(2026, 5, 25, 8, 55, tzinfo=UTC)
    for task_id in [uuid4() for _ in range(20)]:
        for second in range(0, 900, 7):
            after = base + timedelta(seconds=second)
            nxt = compute_next_dispatch_at(rule, "UTC", after, task_id)
            assert nxt is not None and nxt > after


_OFFSET_180 = UUID(int=180)


@pytest.mark.parametrize(
    ("cron", "handled", "expected"),
    [
        # A row saved without an offset fired at its fire time.
        (
            "0 9 * * *",
            datetime(2026, 5, 25, 9, 0, tzinfo=UTC),
            datetime(2026, 5, 26, 9, 3, tzinfo=UTC),
        ),
        (
            "0 9 * * *",
            datetime(2026, 5, 25, 9, 0, 40, tzinfo=UTC),
            datetime(2026, 5, 26, 9, 3, tzinfo=UTC),
        ),
        (
            "0 9 * * *",
            datetime(2026, 5, 25, 9, 3, tzinfo=UTC),
            datetime(2026, 5, 26, 9, 3, tzinfo=UTC),
        ),
        (
            "* * * * *",
            datetime(2026, 5, 25, 9, 3, tzinfo=UTC),
            datetime(2026, 5, 25, 9, 4, tzinfo=UTC),
        ),
    ],
)
def test_a_handled_fire_does_not_fire_again(
    cron: str, handled: datetime, expected: datetime
) -> None:
    rule = cron_to_rrule(cron, START)
    with patch.object(schedule, "SCHEDULED_TASK_FIRE_WINDOW_SECONDS", 300):
        assert offset_seconds(_OFFSET_180) == 180
        after = handled + timedelta(seconds=5)
        assert compute_next_dispatch_at(rule, "UTC", after, _OFFSET_180, handled) == (
            expected
        )


@pytest.mark.parametrize(
    "cron",
    [
        "0 9 1W * *",
        "0 9 L 2 L5",
        "0 9 1-7 * 1#1",
    ],
)
def test_a_cron_with_no_matching_rule_is_rejected(cron: str) -> None:
    with pytest.raises(ValidationError):
        AdvancedPayload(cron=cron)


def test_a_cron_with_no_future_fire_is_rejected_at_save() -> None:
    saved = datetime(2026, 3, 5, tzinfo=UTC)
    rule = compile_to_rrule(AdvancedPayload(cron="0 0 30 2 *"), "UTC", saved)

    with pytest.raises(ValueError, match="no run in the next 10 years"):
        validate_rrule(rule, "UTC", saved)


def test_a_rule_that_dateutil_cannot_build_is_rejected() -> None:
    with pytest.raises(ValueError, match="no run in the next 10 years"):
        parse_rrule("DTSTART:20260101T000000\nRRULE:FREQ=HOURLY;INTERVAL=24;BYHOUR=3")


def test_count_is_stored_as_the_until_of_its_last_fire() -> None:
    rule = "DTSTART:20260105T090000\nRRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=3"
    now = datetime(2026, 1, 1, tzinfo=UTC)

    stored = validate_rrule(rule, LA, now)

    assert stored == (
        "DTSTART:20260105T090000\nRRULE:FREQ=WEEKLY;UNTIL=20260119T170000Z;BYDAY=MO"
    )
    assert next_fires(stored, LA, now, 5) == next_fires(rule, LA, now, 5)
    assert len(next_fires(stored, LA, now, 5)) == 3
    with pytest.raises(ValueError, match="COUNT must be at most 1000"):
        parse_rrule("DTSTART:20260101T000000\nRRULE:FREQ=MINUTELY;COUNT=1001")


def test_a_count_on_an_interval_counts_elapsed_time() -> None:
    rule = "DTSTART:20260308T010000\nRRULE:FREQ=HOURLY;COUNT=3"

    stored = validate_rrule(rule, "America/New_York", datetime(2026, 3, 8, tzinfo=UTC))

    assert stored.endswith("UNTIL=20260308T080000Z")


def test_a_rule_with_no_fire_in_the_window_has_no_future_fire() -> None:
    now = datetime(2026, 3, 5, tzinfo=UTC)
    rule = "DTSTART:20260101T090000\nRRULE:FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29;BYDAY=MO"

    assert next_fires(rule, "UTC", now, 1) == []
    with pytest.raises(ValueError, match="no run in the next 10 years"):
        validate_rrule(rule, "UTC", now)


@pytest.mark.parametrize(
    ("rule_line", "first"),
    [
        ("FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29", datetime(2028, 2, 29, 9, 0)),
        ("FREQ=MONTHLY;BYDAY=5FR", datetime(2026, 5, 29, 9, 0)),
        ("FREQ=YEARLY;BYMONTH=12;BYDAY=-1SU", datetime(2026, 12, 27, 9, 0)),
    ],
)
def test_a_rare_rule_finds_its_next_fire_in_the_window(
    rule_line: str, first: datetime
) -> None:
    rule = f"DTSTART:20260101T090000\nRRULE:{rule_line}"

    assert next_fires(rule, "UTC", datetime(2026, 3, 5, tzinfo=UTC), 1) == [
        first.replace(tzinfo=UTC)
    ]


@pytest.mark.parametrize(
    "rule_line",
    [
        "FREQ=MINUTELY;BYMONTH=2;BYMONTHDAY=30",
        "FREQ=HOURLY;BYMONTH=4;BYMONTHDAY=31;BYDAY=MO",
        "FREQ=DAILY;INTERVAL=7;BYDAY=TU",
        "FREQ=WEEKLY;BYMONTH=2;BYMONTHDAY=30",
        "FREQ=MONTHLY;BYMONTH=2;BYMONTHDAY=30",
        "FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=30",
    ],
)
def test_a_rule_that_never_fires_evaluates_fast(rule_line: str) -> None:
    # Starts on a Wednesday, so the weekly Tuesday rule with INTERVAL=7 never
    # fires.
    rule = f"DTSTART:20000105T080000\nRRULE:{rule_line}"

    with patch.object(
        schedule, "_dateutil_rule", wraps=schedule._dateutil_rule
    ) as dateutil_rule:
        assert next_fires(rule, "UTC", datetime(2026, 3, 5, tzinfo=UTC), 3) == []

    # Only the parse check builds a dateutil rule; no day of the window
    # matches, so evaluation never steps through dateutil.
    assert dateutil_rule.call_count == 1


_DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


def _random_rule(rng: random.Random, after: datetime) -> str:
    freq = rng.choice(["MINUTELY", "HOURLY", "DAILY", "WEEKLY", "MONTHLY", "YEARLY"])
    parts = [f"FREQ={freq}"]
    if rng.random() < 0.5:
        parts.append(f"INTERVAL={rng.randint(2, 9)}")
    if rng.random() < 0.3:
        months = sorted(rng.sample(range(1, 13), rng.randint(1, 4)))
        parts.append("BYMONTH=" + ",".join(map(str, months)))
    if rng.random() < 0.3:
        monthdays = sorted(rng.sample([*range(1, 29), -1, -2], rng.randint(1, 3)))
        parts.append("BYMONTHDAY=" + ",".join(map(str, monthdays)))
    if rng.random() < 0.4:
        days = rng.sample(_DAYS, rng.randint(1, 2))
        if freq in ("MONTHLY", "YEARLY") and rng.random() < 0.5:
            parts.append(
                "BYDAY=" + ",".join(f"{rng.choice([1, 2, 3, -1, -2])}{d}" for d in days)
            )
        else:
            parts.append("BYDAY=" + ",".join(days))
    if freq != "MINUTELY" and rng.random() < 0.5:
        hours = sorted(rng.sample(range(24), rng.randint(1, 3)))
        parts.append("BYHOUR=" + ",".join(map(str, hours)))
    if rng.random() < 0.5:
        minutes = sorted(rng.sample(range(60), rng.randint(1, 3)))
        parts.append("BYMINUTE=" + ",".join(map(str, minutes)))
    # Near ``after``, so the dateutil reference does not step for long.
    start = after - timedelta(minutes=rng.randint(0, 60 * 24 * 3))
    return f"DTSTART:{start:%Y%m%dT%H%M00}\nRRULE:" + ";".join(parts)


def test_random_rules_give_the_fires_of_dateutil() -> None:
    rng = random.Random(7)
    compared = 0
    for _ in range(400):
        after = datetime(2025, 6, 1) + timedelta(minutes=rng.randint(0, 60 * 24 * 400))
        rule = _random_rule(rng, after)
        try:
            parse_rrule(rule)
        except ValueError:
            continue
        fires = next_fires(rule, "UTC", after.replace(tzinfo=UTC), 10)
        if not fires:
            # dateutil can step to year 9999 for a rule that never fires.
            continue
        expected = [
            fire.replace(tzinfo=UTC)
            for fire in rrulestr(rule).xafter(after, count=10)
            if fire <= after + schedule._HORIZON
        ]
        assert fires == expected, rule
        compared += 1
    assert compared > 300


NEW_YORK = "America/New_York"


def test_an_interval_counts_elapsed_time_when_clocks_move_forward() -> None:
    rule = "DTSTART:20260308T000000\nRRULE:FREQ=MINUTELY;INTERVAL=30"
    fires = next_fires(rule, NEW_YORK, datetime(2026, 3, 8, 5, 50, tzinfo=UTC), 6)

    assert fires == [
        datetime(2026, 3, 8, 6, 0, tzinfo=UTC) + timedelta(minutes=30) * step
        for step in range(6)
    ]


def test_an_interval_counts_elapsed_time_when_clocks_move_back() -> None:
    rule = "DTSTART:20261101T000000\nRRULE:FREQ=MINUTELY;INTERVAL=30"
    # Clocks in New York move back at 06:00 UTC on 2026-11-01; 01:00 to 02:00
    # local time occurs two times.
    fires = next_fires(rule, NEW_YORK, datetime(2026, 11, 1, 4, 50, tzinfo=UTC), 6)

    assert fires == [
        datetime(2026, 11, 1, 5, 0, tzinfo=UTC) + timedelta(minutes=30 * i)
        for i in range(6)
    ]


def test_an_hour_interval_keeps_its_length_across_a_clock_change() -> None:
    rule = "DTSTART:20260307T220000\nRRULE:FREQ=HOURLY;INTERVAL=5"

    fires = next_fires(rule, NEW_YORK, datetime(2026, 3, 8, 1, 0, tzinfo=UTC), 4)

    assert fires == [
        datetime(2026, 3, 8, 3, 0, tzinfo=UTC) + timedelta(hours=5) * step
        for step in range(4)
    ]


def test_a_skipped_local_time_fires_one_time_an_hour_later() -> None:
    rule = "DTSTART:20260301T023000\nRRULE:FREQ=DAILY;BYHOUR=2;BYMINUTE=30"
    fires = next_fires(rule, LA, datetime(2026, 3, 7, 12, 0, tzinfo=UTC), 3)

    assert [fire.astimezone(ZoneInfo(LA)).strftime("%d %H:%M") for fire in fires] == [
        "08 03:30",
        "09 02:30",
        "10 02:30",
    ]


def test_a_rule_with_one_fire_is_described_as_once() -> None:
    assert describe_rrule(
        "DTSTART:20260105T093000\nRRULE:FREQ=DAILY;UNTIL=20260105T093000", "UTC"
    ) == ("Once on Jan 5, 2026 at 9:30 AM")


def test_a_count_that_does_not_fit_in_the_window_is_rejected() -> None:
    with pytest.raises(ValueError, match="do not fit in the next 10 years"):
        validate_rrule(
            "DTSTART:20260101T090000\nRRULE:FREQ=YEARLY;COUNT=12",
            "UTC",
            datetime(2026, 1, 1, tzinfo=UTC),
        )


def test_a_rule_whose_first_fire_is_after_the_window_names_the_window() -> None:
    with pytest.raises(ValueError, match="Onyx looks 10 years ahead"):
        validate_rrule(
            "DTSTART:20260101T090000\nRRULE:FREQ=YEARLY;BYMONTH=2;BYDAY=5MO",
            "UTC",
            datetime(2026, 1, 1, tzinfo=UTC),
        )


def test_by_parts_that_never_match_give_the_window_message() -> None:
    rule = "DTSTART:20260101T000000\nRRULE:FREQ=MINUTELY;INTERVAL=9;BYHOUR=2;BYMINUTE=25,34,48"

    with pytest.raises(ValueError, match="Onyx looks 10 years ahead"):
        validate_rrule(rule, "UTC", datetime(2026, 1, 1, tzinfo=UTC))


@pytest.mark.parametrize(
    ("rule", "timezone", "runs"),
    [
        # 00:30, 01:00, 01:30 PDT and 01:00 PST; 01:00 occurs two times.
        (
            "DTSTART:20261101T003000\nRRULE:FREQ=MINUTELY;INTERVAL=30;COUNT=4",
            LA,
            4,
        ),
        ("DTSTART:20261101T003000\nRRULE:FREQ=HOURLY;COUNT=3", "America/New_York", 3),
    ],
)
def test_a_count_end_in_a_repeated_hour_keeps_each_run(
    rule: str, timezone: str, runs: int
) -> None:
    now = datetime(2026, 11, 1, 3, tzinfo=UTC)

    # The 30-minute rule needs a lower limit than the default.
    with patch.object(schedule, "SCHEDULED_TASK_MIN_INTERVAL_MINUTES", 15):
        stored = validate_rrule(rule, timezone, now)

    assert stored.splitlines()[1].endswith("Z")
    assert next_fires(stored, timezone, now, 10) == next_fires(rule, timezone, now, 10)
    assert len(next_fires(stored, timezone, now, 10)) == runs


def test_an_until_instant_is_described_in_the_task_timezone() -> None:
    rule = "DTSTART:20260105T090000\nRRULE:FREQ=DAILY;UNTIL=20260110T170000Z"

    assert (
        describe_rrule(rule, LA) == "Every day at 9:00 AM until Jan 10, 2026 at 9:00 AM"
    )
    assert parse_rrule(rule).lines[0].until == datetime(2026, 1, 10, 17, tzinfo=UTC)
    assert format_rrule(parse_rrule(rule)) == rule


def test_a_skipped_hour_never_gives_the_same_instant_two_times() -> None:
    rule = "DTSTART:20260301T000000\nRRULE:FREQ=MINUTELY;INTERVAL=30;BYDAY=SU"
    fires = next_fires(rule, LA, datetime(2026, 3, 8, 9, tzinfo=UTC), 6)

    assert [fire.strftime("%H:%M") for fire in fires] == [
        "09:30",
        "10:00",
        "10:30",
        "11:00",
        "11:30",
        "12:00",
    ]


@pytest.mark.parametrize(
    ("payload", "saved", "first"),
    [
        (
            IntervalPayload(unit="hours", every=5),
            datetime(2026, 11, 1, 7, tzinfo=UTC),
            datetime(2026, 11, 1, 12, tzinfo=UTC),
        ),
        # The first fire, 01:25 PST, is a local time that occurs two times.
        (
            IntervalPayload(unit="minutes", every=45),
            datetime(2026, 11, 1, 8, 40, tzinfo=UTC),
            datetime(2026, 11, 1, 9, 25, tzinfo=UTC),
        ),
    ],
)
def test_the_first_fire_of_an_interval_is_elapsed_time_after_the_save(
    payload: IntervalPayload, saved: datetime, first: datetime
) -> None:
    rule = compile_to_rrule(payload, LA, saved)

    assert next_fires(rule, LA, saved, 1) == [first]


@pytest.mark.parametrize(
    ("after", "count"),
    [
        (datetime(2026, 10, 3, 15, 0, tzinfo=UTC), 3),
        (datetime(2026, 10, 3, 15, 30, tzinfo=UTC), 2),
    ],
)
def test_fires_moved_by_a_short_clock_change_stay_in_time_order(
    after: datetime, count: int
) -> None:
    rule = cron_to_rrule("0,20,40 2 * * *", START)
    # Lord Howe clocks move from 02:00 to 02:30 on 2026-10-04 (15:30 UTC):
    # 02:00 and 02:20 move to 02:30 and 02:50, after 02:40.
    fires = next_fires(rule, "Australia/Lord_Howe", after, count)

    assert (
        fires
        == [
            datetime(2026, 10, 3, 15, 30, tzinfo=UTC),
            datetime(2026, 10, 3, 15, 40, tzinfo=UTC),
            datetime(2026, 10, 3, 15, 50, tzinfo=UTC),
        ][-count:]
    )


def test_a_save_does_not_dispatch_a_fire_at_or_before_the_save() -> None:
    saved = datetime(2026, 11, 1, 8, 40, tzinfo=UTC)
    # The first fire, 01:25 PST, occurs two times, so DTSTART moves back on
    # the grid to a fire at the save time.
    rule = compile_to_rrule(IntervalPayload(unit="minutes", every=45), LA, saved)

    with patch.object(schedule, "SCHEDULED_TASK_FIRE_WINDOW_SECONDS", 300):
        assert compute_next_dispatch_at(rule, LA, saved, _OFFSET_180) == datetime(
            2026, 11, 1, 9, 28, tzinfo=UTC
        )


@pytest.mark.parametrize(
    "payload",
    [
        DailyWeeklyPayload(time_of_day="02:30", weekdays=[]),
        IntervalPayload(unit="days", every=3, time_of_day="02:30"),
        AdvancedPayload(cron="30 2 * * *"),
    ],
)
def test_a_save_after_a_skipped_time_keeps_its_moved_fire(
    payload: EditorPayload,
) -> None:
    # Clocks in Los Angeles move from 02:00 to 03:00 on 2026-03-08 (10:00
    # UTC); 02:30 fires at 03:30 (10:30 UTC), after a save at 03:05.
    saved = datetime(2026, 3, 8, 10, 5, tzinfo=UTC)

    rule = compile_to_rrule(payload, LA, saved)

    assert next_fires(rule, LA, saved, 1) == [datetime(2026, 3, 8, 10, 30, tzinfo=UTC)]


def test_a_changed_offset_keeps_the_fires_after_the_handled_one() -> None:
    rule = cron_to_rrule("*/15 2 * * *", START)
    # Handled at 07:00:40 with an offset of 40 s; the offset is now 180 s.
    # Clocks in New York move from 02:00 to 03:00 at 07:00 UTC.
    handled = datetime(2026, 3, 8, 7, 0, 40, tzinfo=UTC)

    with patch.object(schedule, "SCHEDULED_TASK_FIRE_WINDOW_SECONDS", 300):
        assert compute_next_dispatch_at(
            rule, "America/New_York", handled, _OFFSET_180, handled
        ) == datetime(2026, 3, 8, 7, 18, tzinfo=UTC)


def test_a_dispatch_time_stands_for_its_fire() -> None:
    rule = "DTSTART:20260101T000000\nRRULE:FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0"
    fire = datetime(2026, 12, 7, 17, 0, tzinfo=UTC)

    with patch.object(schedule, "SCHEDULED_TASK_FIRE_WINDOW_SECONDS", 300):
        dispatch = fire + timedelta(seconds=180)
        assert (
            compute_next_dispatch_at(rule, LA, fire - timedelta(days=1), _OFFSET_180)
            == dispatch
        )
        assert dispatch_fire(rule, LA, dispatch, _OFFSET_180) == fire
        assert (
            dispatch_fire(rule, LA, fire + timedelta(seconds=40), _OFFSET_180) == fire
        )


def test_a_minute_rule_steps_from_the_search_floor() -> None:
    rule = cron_to_rrule("* * * * *", START)

    with patch.object(
        schedule, "_dateutil_rule", wraps=schedule._dateutil_rule
    ) as dateutil_rule:
        next_fires(rule, "UTC", datetime(2026, 5, 25, 23, 58, tzinfo=UTC), 1)

    assert dateutil_rule.call_args_list[-1].args[1] == datetime(2026, 5, 25, 23, 58)


def test_a_cron_longer_than_the_limit_is_rejected_before_parsing() -> None:
    with (
        patch.object(schedule.croniter, "expand") as expand,
        pytest.raises(ValidationError, match="at most 256 characters"),
    ):
        AdvancedPayload(cron="0 9 * * " + ",".join(["1"] * 200))

    expand.assert_not_called()


def test_a_saved_cron_longer_than_the_input_limit_still_decodes() -> None:
    days = ",".join(f"{day}#{nth}" for day in range(7) for nth in range(1, 6))
    payload = AdvancedPayload(cron=f"1-59/2 1-23/2 * * {days}")
    rule = compile_to_rrule(payload, "UTC", datetime(2026, 1, 5, tzinfo=UTC))

    state = decode_editor_state(rule, "advanced")

    assert state is not None and isinstance(state.payload, AdvancedPayload)
    assert len(state.payload.cron) > 256


def test_a_wildcard_in_a_list_matches_every_value() -> None:
    after = datetime(2026, 1, 7, 9, 0)

    fires = next_fires(
        cron_to_rrule("0,* 9 * * *", START), "UTC", after.replace(tzinfo=UTC), 5
    )

    cron_fires = croniter("* 9 * * *", after)
    assert fires == [
        cron_fires.get_next(datetime).replace(tzinfo=UTC) for _ in range(5)
    ]


def test_a_weekday_field_with_only_ordinal_days_keeps_its_days() -> None:
    cron = "0 9 * * 0#1,1#1,2#1,3#1,4#1,5#1,6#1"
    after = datetime(2026, 1, 7, 9, 0)

    fires = next_fires(cron_to_rrule(cron, START), "UTC", after.replace(tzinfo=UTC), 8)

    cron_fires = croniter(cron, after)
    assert fires == [
        cron_fires.get_next(datetime).replace(tzinfo=UTC) for _ in range(8)
    ]


def test_a_skipped_daily_time_fires_when_after_is_in_the_skipped_hour() -> None:
    rule = "DTSTART:20260301T023000\nRRULE:FREQ=DAILY;BYHOUR=2;BYMINUTE=30"
    after = datetime(2026, 3, 8, 10, 5, tzinfo=UTC)

    assert next_fires(rule, LA, after, 1) == [datetime(2026, 3, 8, 10, 30, tzinfo=UTC)]


@pytest.mark.parametrize(
    "after",
    [
        datetime(2026, 3, 8, 7, 0, tzinfo=UTC),
        datetime(2026, 3, 8, 7, 10, tzinfo=UTC),
    ],
)
def test_each_fire_in_a_skipped_hour_still_fires_after_an_earlier_one(
    after: datetime,
) -> None:
    rule = cron_to_rrule("*/15 2 * * *", START)
    fires = next_fires(rule, "America/New_York", after, 3)

    assert fires == [
        datetime(2026, 3, 8, 7, 15, tzinfo=UTC),
        datetime(2026, 3, 8, 7, 30, tzinfo=UTC),
        datetime(2026, 3, 8, 7, 45, tzinfo=UTC),
    ]


@pytest.mark.parametrize("unit", ["minutes", "hours", "days"])
def test_an_interval_longer_than_the_window_gives_the_window_message(
    unit: str,
) -> None:
    with pytest.raises(ValidationError, match="Onyx looks 10 years ahead"):
        IntervalPayload.model_validate(
            {"unit": unit, "every": 10**9, "time_of_day": "09:00"}
        )


def test_an_hour_interval_does_not_use_a_time_of_day() -> None:
    saved = datetime(2026, 1, 5, 12, 7, tzinfo=UTC)

    assert compile_to_rrule(
        IntervalPayload(unit="hours", every=2, time_of_day="09:00"), LA, saved
    ) == compile_to_rrule(IntervalPayload(unit="hours", every=2), LA, saved)


@pytest.mark.parametrize(
    ("mode", "payload"),
    [
        ("interval", IntervalPayload(unit="minutes", every=45)),
        ("interval", IntervalPayload(unit="hours", every=1)),
        ("interval", IntervalPayload(unit="days", every=3, time_of_day="07:05")),
        (
            "daily_weekly",
            DailyWeeklyPayload(time_of_day="09:00", weekdays=[1, 2, 3, 4, 5]),
        ),
        ("daily_weekly", DailyWeeklyPayload(time_of_day="18:30", weekdays=[])),
        ("daily_weekly", DailyWeeklyPayload(time_of_day="08:15", weekdays=[0, 6])),
        ("advanced", AdvancedPayload(cron="0 9 1 * *")),
        ("advanced", AdvancedPayload(cron="*/15 * * * *")),
    ],
)
def test_the_editor_state_of_a_compiled_rule_is_its_payload(
    mode: EditorMode, payload: EditorPayload
) -> None:
    rule = compile_to_rrule(payload, LA, datetime(2026, 3, 5, 10, tzinfo=UTC))

    assert decode_editor_state(rule, mode) == EditorState(mode=mode, payload=payload)


def test_a_rule_that_came_from_cron_opens_as_its_cron() -> None:
    rule = cron_to_rrule("*/15 * * * *", START)

    assert decode_editor_state(rule, "interval") == EditorState(
        mode="advanced", payload=AdvancedPayload(cron="*/15 * * * *")
    )


@pytest.mark.parametrize(
    "rule_line",
    [
        "FREQ=WEEKLY;INTERVAL=2;BYDAY=TU",
        "FREQ=MONTHLY;BYDAY=-1FR",
        "FREQ=DAILY;UNTIL=20260301T000000",
    ],
)
def test_a_rule_with_no_editor_form_has_no_editor_state(rule_line: str) -> None:
    assert (
        decode_editor_state(f"DTSTART:20260105T093000\nRRULE:{rule_line}", "interval")
        is None
    )


NOW = datetime(2026, 12, 2, 22, 0, tzinfo=UTC)


def test_a_cron_schedule_that_is_not_recurring_runs_once_at_the_next_match() -> None:
    # 14:30 on Dec 2 in Los Angeles is 22:30 UTC, after NOW (14:00 local).
    rule = cron_schedule_rrule("30 14 * * *", False, LA, NOW)

    assert rule == "DTSTART:20261202T143000\nRRULE:FREQ=DAILY;COUNT=1"
    assert next_fires(rule, LA, NOW, 3) == [datetime(2026, 12, 2, 22, 30, tzinfo=UTC)]
    assert describe_rrule(validate_rrule(rule, LA, NOW), LA) == (
        "Once on Dec 2, 2026 at 2:30 PM"
    )


@pytest.mark.parametrize(
    ("recurring", "count", "expected_count"),
    [(False, None, 1), (True, None, 2), (True, 1, 1)],
)
@pytest.mark.parametrize(
    ("zone", "now", "cron", "first", "second"),
    [
        (
            LA,
            datetime(2026, 3, 8, 10, 5, tzinfo=UTC),
            "30 2 * * *",
            datetime(2026, 3, 8, 10, 30, tzinfo=UTC),
            datetime(2026, 3, 9, 9, 30, tzinfo=UTC),
        ),
        (
            "America/Nuuk",
            datetime(2027, 3, 28, 1, 5, tzinfo=UTC),
            "30 23 * * *",
            datetime(2027, 3, 28, 1, 30, tzinfo=UTC),
            datetime(2027, 3, 29, 0, 30, tzinfo=UTC),
        ),
    ],
)
def test_a_cron_created_after_a_skipped_time_keeps_its_moved_fire(
    recurring: bool,
    count: int | None,
    expected_count: int,
    zone: str,
    now: datetime,
    cron: str,
    first: datetime,
    second: datetime,
) -> None:
    # A skipped local time can still be in the future, including when
    # the gap is at midnight and the local date has changed.
    rule = validate_rrule(
        cron_schedule_rrule(cron, recurring, zone, now, count=count), zone, now
    )
    assert next_fires(rule, zone, now, 2) == [first, second][:expected_count]


def test_a_cron_created_after_a_gap_can_end_on_the_save_date() -> None:
    now = datetime(2026, 3, 8, 10, 5, tzinfo=UTC)
    rule = validate_rrule(
        cron_schedule_rrule("30 2 * * *", True, LA, now, until=date(2026, 3, 8)),
        LA,
        now,
    )
    assert next_fires(rule, LA, now, 2) == [datetime(2026, 3, 8, 10, 30, tzinfo=UTC)]


def test_a_recurring_cron_schedule_runs_at_each_match_in_the_timezone() -> None:
    rule = cron_schedule_rrule("0 9 * * 1-5", True, LA, NOW)

    assert next_fires(rule, LA, NOW, 2) == [
        datetime(2026, 12, 3, 17, 0, tzinfo=UTC),
        datetime(2026, 12, 4, 17, 0, tzinfo=UTC),
    ]


def test_a_cron_schedule_with_a_count_stops_after_that_many_runs() -> None:
    rule = validate_rrule(
        cron_schedule_rrule("0 9 * * 1-5", True, LA, NOW, count=3), LA, NOW
    )

    assert next_fires(rule, LA, NOW, 5) == [
        datetime(2026, 12, 3, 17, 0, tzinfo=UTC),
        datetime(2026, 12, 4, 17, 0, tzinfo=UTC),
        datetime(2026, 12, 7, 17, 0, tzinfo=UTC),
    ]


def test_a_count_counts_the_runs_of_a_cron_with_two_rule_lines() -> None:
    # A cron that sets both day fields runs on the 1st and on each Monday:
    # two rule lines, whose own COUNTs would give up to six runs.
    rule = validate_rrule(
        cron_schedule_rrule("0 9 1 * 1", True, LA, NOW, count=3), LA, NOW
    )

    assert len(parse_rrule(rule).lines) == 2
    assert next_fires(rule, LA, NOW, 10) == [
        datetime(2026, 12, 7, 17, 0, tzinfo=UTC),
        datetime(2026, 12, 14, 17, 0, tzinfo=UTC),
        datetime(2026, 12, 21, 17, 0, tzinfo=UTC),
    ]


def test_a_cron_schedule_with_an_end_date_runs_through_that_date() -> None:
    rule = validate_rrule(
        cron_schedule_rrule("0 9 * * 1-5", True, LA, NOW, until=date(2026, 12, 8)),
        LA,
        NOW,
    )

    assert next_fires(rule, LA, NOW, 10) == [
        datetime(2026, 12, 3, 17, 0, tzinfo=UTC),
        datetime(2026, 12, 4, 17, 0, tzinfo=UTC),
        datetime(2026, 12, 7, 17, 0, tzinfo=UTC),
        datetime(2026, 12, 8, 17, 0, tzinfo=UTC),
    ]


# The runs of this test are closer than the default minimum interval.
@patch.object(schedule, "SCHEDULED_TASK_MIN_INTERVAL_MINUTES", 0)
def test_a_count_does_not_run_a_time_that_spring_forward_skips_after_it() -> None:
    # On March 14, 2027 Los Angeles skips 02:00-03:00. Both 02:00 and 02:30
    # move after the change: 02:00 to 10:00 UTC, 02:30 to 10:30 UTC.
    now = datetime(2027, 3, 13, 11, 0, tzinfo=UTC)
    rule = validate_rrule(
        cron_schedule_rrule("0,30 2 * * *", True, LA, now, count=1), LA, now
    )

    assert next_fires(rule, LA, now, 5) == [datetime(2027, 3, 14, 10, 0, tzinfo=UTC)]


def test_an_until_date_does_not_run_a_match_that_spring_forward_moves_past_it() -> None:
    # On March 27, 2027 Nuuk skips 23:00-24:00. The 23:30 match of that date
    # maps to 01:30 UTC, which is 00:30 on March 28.
    nuuk = "America/Nuuk"
    now = datetime(2027, 3, 25, 12, 0, tzinfo=UTC)
    rule = validate_rrule(
        cron_schedule_rrule("30 23 * * *", True, nuuk, now, until=date(2027, 3, 27)),
        nuuk,
        now,
    )

    assert next_fires(rule, nuuk, now, 5) == [
        datetime(2027, 3, 26, 1, 30, tzinfo=UTC),
        datetime(2027, 3, 27, 1, 30, tzinfo=UTC),
    ]


# The runs of this test are closer than the default minimum interval.
@patch.object(schedule, "SCHEDULED_TASK_MIN_INTERVAL_MINUTES", 0)
def test_a_count_keeps_its_runs_when_spring_forward_changes_their_order() -> None:
    # On October 4, 2026 Lord Howe skips 02:00-02:30. 02:00 and 02:20 map
    # later (15:30 and 15:50 UTC), so 02:40 (15:40 UTC) comes between them.
    lord_howe = "Australia/Lord_Howe"
    now = datetime(2026, 10, 1, tzinfo=UTC)
    rule = validate_rrule(
        "DTSTART:20261004T000000\nRRULE:FREQ=DAILY;BYHOUR=2;BYMINUTE=0,20,40;COUNT=3",
        lord_howe,
        now,
    )

    assert next_fires(rule, lord_howe, now, 5) == [
        datetime(2026, 10, 3, 15, 30, tzinfo=UTC),
        datetime(2026, 10, 3, 15, 40, tzinfo=UTC),
        datetime(2026, 10, 3, 15, 50, tzinfo=UTC),
    ]


def test_a_count_line_counts_on_the_clock_of_the_whole_schedule() -> None:
    # Alone, the hourly line counts elapsed time. With the daily line, the
    # schedule runs on the New York clock, where 01:00 on November 1, 2026
    # occurs two times and maps to its first instance.
    now = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
    rule = validate_rrule(
        "DTSTART:20261101T000000\nRRULE:FREQ=HOURLY;COUNT=3\n"
        "RRULE:FREQ=DAILY;BYHOUR=12;BYMINUTE=0",
        "America/New_York",
        now,
    )

    assert next_fires(rule, "America/New_York", now, 3) == [
        datetime(2026, 11, 1, 4, 0, tzinfo=UTC),
        datetime(2026, 11, 1, 5, 0, tzinfo=UTC),
        datetime(2026, 11, 1, 7, 0, tzinfo=UTC),
    ]


def test_another_line_does_not_extend_a_counted_line_past_its_end() -> None:
    # On March 14, 2027 Los Angeles skips 02:00-03:00. The first line's one
    # run is 03:00 (10:00 UTC); its skipped 02:30 maps to 10:30 UTC, after
    # that end. The second line's later end must not let 10:30 through.
    now = datetime(2027, 3, 13, 12, 0, tzinfo=UTC)
    rule = validate_rrule(
        "DTSTART:20270314T000000\n"
        "RRULE:FREQ=DAILY;BYHOUR=2,3;BYMINUTE=0,30;COUNT=1\n"
        "RRULE:FREQ=DAILY;BYHOUR=12;COUNT=2",
        LA,
        now,
    )

    assert next_fires(rule, LA, now, 4) == [
        datetime(2027, 3, 14, 10, 0, tzinfo=UTC),
        datetime(2027, 3, 14, 19, 0, tzinfo=UTC),
        datetime(2027, 3, 15, 19, 0, tzinfo=UTC),
    ]


def test_a_count_from_a_skipped_dtstart_counts_the_first_match_after_it() -> None:
    # DTSTART 02:30 is skipped and maps to 03:30. The rule's 03:00 match
    # comes first in time, so COUNT=1 runs only at 03:00 (10:00 UTC).
    now = datetime(2027, 3, 13, 12, 0, tzinfo=UTC)
    rule = validate_rrule(
        "DTSTART:20270314T023000\nRRULE:FREQ=DAILY;BYHOUR=2,3;BYMINUTE=0,30;COUNT=1",
        LA,
        now,
    )

    assert next_fires(rule, LA, now, 3) == [datetime(2027, 3, 14, 10, 0, tzinfo=UTC)]


def test_a_cron_count_that_does_not_fit_in_the_window_is_rejected() -> None:
    # Once a year on January 1: only ten runs fit in the ten-year window.
    with pytest.raises(ValueError, match="12 runs do not fit"):
        cron_schedule_rrule("0 9 1 1 *", True, LA, NOW, count=12)


@pytest.mark.parametrize(
    ("recurring", "until", "count", "error"),
    [
        (True, date(2026, 12, 1), None, "has passed"),
        (True, date(9999, 12, 31), None, "too far ahead"),
        (True, date(2026, 12, 8), 3, "not both"),
        (False, None, 3, "recurring"),
    ],
)
def test_a_cron_schedule_end_that_cannot_apply_is_rejected(
    recurring: bool, until: date | None, count: int | None, error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        cron_schedule_rrule("0 9 * * 1-5", recurring, LA, NOW, until=until, count=count)


@pytest.mark.parametrize("cron", ["not a cron", "0 9 30 2 *"])
def test_a_cron_schedule_with_no_run_is_rejected(cron: str) -> None:
    with pytest.raises(ValueError):
        validate_rrule(cron_schedule_rrule(cron, False, LA, NOW), LA, NOW)


def test_a_vevent_with_a_tzid_sets_the_timezone() -> None:
    text = (
        "BEGIN:VEVENT\r\nSUMMARY:Team sync\r\n"
        "DTSTART;TZID=Europe/Berlin:20261207T090000\r\n"
        "RRULE:FREQ=WEEKLY;INTERVAL=2;\r\n BYDAY=MO\r\nEND:VEVENT"
    )

    rule, timezone = calendar_schedule_rrule(text, LA, NOW)

    assert timezone == "Europe/Berlin"
    assert rule == "DTSTART:20261207T090000\nRRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO"
    assert next_fires(rule, timezone, NOW, 2) == [
        datetime(2026, 12, 7, 8, 0, tzinfo=UTC),
        datetime(2026, 12, 21, 8, 0, tzinfo=UTC),
    ]


def test_a_rule_with_no_dtstart_starts_now_in_the_given_timezone() -> None:
    rule, timezone = calendar_schedule_rrule(
        "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "Asia/Tokyo", NOW
    )

    assert timezone == "Asia/Tokyo"
    assert rule == "DTSTART:20261203T070000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0"


def test_a_utc_dtstart_moves_to_the_clock_of_the_timezone() -> None:
    rule, timezone = calendar_schedule_rrule(
        "DTSTART:20261210T170000Z\nRRULE:FREQ=DAILY", "America/New_York", NOW
    )

    assert timezone == "America/New_York"
    assert rule == "DTSTART:20261210T120000\nRRULE:FREQ=DAILY"


def test_a_utc_dtstart_keeps_its_seconds() -> None:
    rule, _ = calendar_schedule_rrule(
        "DTSTART:20261210T170030Z\nRRULE:FREQ=DAILY", "America/New_York", NOW
    )

    assert rule == "DTSTART:20261210T120030\nRRULE:FREQ=DAILY"


def test_a_utc_dtstart_in_the_second_repeated_hour_is_rejected() -> None:
    with pytest.raises(ValueError, match="second instance"):
        calendar_schedule_rrule(
            "DTSTART:20261101T093000Z\nRRULE:FREQ=DAILY;COUNT=1",
            LA,
            datetime(2026, 11, 1, 6, 0, tzinfo=UTC),
        )
    # 08:30Z is the first 01:30 and keeps its instant.
    rule, _ = calendar_schedule_rrule(
        "DTSTART:20261101T083000Z\nRRULE:FREQ=DAILY;COUNT=1",
        LA,
        datetime(2026, 11, 1, 6, 0, tzinfo=UTC),
    )
    assert rule.startswith("DTSTART:20261101T013000")


def test_a_calendar_schedule_with_too_many_rules_is_rejected() -> None:
    text = "\n".join(f"RRULE:FREQ=DAILY;BYHOUR={hour}" for hour in range(11))

    with pytest.raises(ValueError, match="more than 10 RRULE lines"):
        calendar_schedule_rrule(text, LA, NOW)


@pytest.mark.parametrize(
    "text",
    [
        "SUMMARY:No rule",
        "RRULE:FREQ=MONTHLY;BYDAY=FR;BYSETPOS=-1",
        "RRULE:FREQ=DAILY\nEXDATE:20261210T090000",
        "DTSTART;TZID=Mars/Base:20261207T090000\nRRULE:FREQ=DAILY",
    ],
)
def test_a_calendar_schedule_with_no_supported_rule_is_rejected(text: str) -> None:
    with pytest.raises(ValueError):
        calendar_schedule_rrule(text, LA, NOW)


def test_an_unknown_timezone_is_a_value_error_for_each_schedule_input() -> None:
    for convert in (
        lambda: validate_rrule(DAILY_9, "Mars/Base", NOW),
        lambda: cron_schedule_rrule("0 9 * * *", True, "Mars/Base", NOW),
        lambda: calendar_schedule_rrule("FREQ=DAILY", "Mars/Base", NOW),
    ):
        with pytest.raises(ValueError, match="IANA name") as error:
            convert()
        assert "Cron expression" not in str(error.value)


@pytest.mark.parametrize(
    "rule",
    [
        # DTSTART in the hour that Los Angeles skips on March 14, 2027.
        "DTSTART:20270314T023000\nRRULE:FREQ=DAILY;BYHOUR=2,3;BYMINUTE=0,30;COUNT=1",
        # A counted line whose skipped 02:30 maps past its end, next to a
        # line that ends later.
        "DTSTART:20270314T000000\n"
        "RRULE:FREQ=DAILY;BYHOUR=2,3;BYMINUTE=0,30;COUNT=1\n"
        "RRULE:FREQ=DAILY;BYHOUR=12;COUNT=2",
        # Daily runs across the change.
        "DTSTART:20270312T023000\nRRULE:FREQ=DAILY;COUNT=4",
    ],
)
def test_the_stored_form_of_a_counted_rule_dispatches_the_same_runs(
    rule: str,
) -> None:
    now = datetime(2027, 3, 10, 12, 0, tzinfo=UTC)
    task_id = UUID(int=123)
    offset = timedelta(seconds=offset_seconds(task_id))
    stored = validate_rrule(rule, LA, now)
    expected = next_fires(rule, LA, now, 10)

    dispatched: list[datetime] = []
    after, handled = now, None
    while dispatch := compute_next_dispatch_at(stored, LA, after, task_id, handled):
        dispatched.append(dispatch - offset)
        after = handled = dispatch
        assert len(dispatched) <= len(expected)

    assert next_fires(stored, LA, now, 10) == expected
    assert dispatched == expected


@pytest.mark.parametrize(
    "lines",
    [
        "RRULE:FREQ=MINUTELY",
        "RRULE:FREQ=MINUTELY;INTERVAL=10",
        # cron */5.
        "RRULE:FREQ=HOURLY;BYMINUTE=0,5,10,15,20,25,30,35,40,45,50,55",
        # cron "0,10 * * * *": an hourly rule with two minutes.
        "RRULE:FREQ=HOURLY;BYMINUTE=0,10",
        "RRULE:FREQ=WEEKLY;BYDAY=WE;BYHOUR=9;BYMINUTE=0,10",
        # 9:55 and 10:05: the gap crosses the hour.
        "RRULE:FREQ=DAILY;BYHOUR=9,10;BYMINUTE=5,55",
        # 23:55 and 00:05 the next day: the gap crosses midnight.
        "RRULE:FREQ=DAILY;BYHOUR=0,23;BYMINUTE=5,55",
        # Sunday 23:55 and Monday 00:05.
        "RRULE:FREQ=WEEKLY;BYDAY=SU,MO;BYHOUR=0,23;BYMINUTE=5,55",
        # :50 and :00 of the next hour.
        "RRULE:FREQ=HOURLY;BYMINUTE=0,50",
        # Day 1 at 23:55 and day 2 at 00:05.
        "RRULE:FREQ=MONTHLY;BYMONTHDAY=1,2;BYHOUR=0,23;BYMINUTE=5,55",
        # The 31st at 23:55 and the 1st of the next month at 00:05.
        "RRULE:FREQ=MONTHLY;BYMONTHDAY=1,31;BYHOUR=0,23;BYMINUTE=5,55",
        # The last day of a month and the 1st of the next month.
        "RRULE:FREQ=MONTHLY;BYMONTHDAY=1,-1;BYHOUR=0,23;BYMINUTE=5,55",
        # A Sunday and the next Monday in one month.
        "RRULE:FREQ=MONTHLY;BYDAY=SU,MO;BYHOUR=0,23;BYMINUTE=5,55",
        # 0:55 and 1:05 with a 1-hour grid.
        "RRULE:FREQ=HOURLY;BYHOUR=0,1;BYMINUTE=5,55",
        # The 7-minute grid reaches :00 and :07 in the same hour.
        "RRULE:FREQ=MINUTELY;INTERVAL=7;BYMINUTE=0,7",
        # January 31 at 23:55 and February 1 at 00:05.
        "RRULE:FREQ=YEARLY;BYMONTH=1,2;BYMONTHDAY=1,31;BYHOUR=0,23;BYMINUTE=5,55",
        # The third run, 10:05, is 10 minutes after 09:55.
        "RRULE:FREQ=DAILY;BYHOUR=9,10;BYMINUTE=5,55;COUNT=3",
    ],
)
def test_a_rule_with_fires_closer_than_the_minimum_interval_is_refused(
    lines: str,
) -> None:
    rule = f"DTSTART:20260101T000000\n{lines}"
    with patch.object(schedule, "SCHEDULED_TASK_MIN_INTERVAL_MINUTES", 15):
        with pytest.raises(ValueError, match="at most one time every 15 minutes"):
            validate_rrule(rule, LA, START.replace(tzinfo=UTC))
    with patch.object(schedule, "SCHEDULED_TASK_MIN_INTERVAL_MINUTES", 0):
        validate_rrule(rule, LA, START.replace(tzinfo=UTC))


def test_a_cron_with_close_fires_only_across_a_month_without_runs_is_saved() -> None:
    rule = cron_to_rrule("5,55 0,23 1,31 1 *", datetime(2026, 12, 18))
    with patch.object(schedule, "SCHEDULED_TASK_MIN_INTERVAL_MINUTES", 15):
        validate_rrule(rule, "UTC", datetime(2026, 12, 18, tzinfo=UTC))


def test_a_cron_with_close_fires_is_refused() -> None:
    rule = cron_to_rrule("*/5 * * * *", datetime(2026, 12, 18))
    with patch.object(schedule, "SCHEDULED_TASK_MIN_INTERVAL_MINUTES", 15):
        with pytest.raises(ValueError, match="at most one time every 15 minutes"):
            validate_rrule(rule, "UTC", datetime(2026, 12, 18, tzinfo=UTC))


@pytest.mark.parametrize(
    "lines",
    [
        "RRULE:FREQ=MINUTELY;INTERVAL=15",
        "RRULE:FREQ=HOURLY",
        "RRULE:FREQ=HOURLY;BYMINUTE=0,15,30,45",
        "RRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        "RRULE:FREQ=DAILY;BYHOUR=0,23;BYMINUTE=0,45",
        # Close only across midnight, and the line skips every other day.
        "RRULE:FREQ=DAILY;INTERVAL=2;BYHOUR=0,23;BYMINUTE=5,55",
        "RRULE:FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0",
        "RRULE:FREQ=YEARLY",
        # The 5-minute grid fires only at :00 and :30.
        "RRULE:FREQ=MINUTELY;INTERVAL=5;BYMINUTE=0,30",
        # The 5-minute grid from :00 never reaches :01.
        "RRULE:FREQ=MINUTELY;INTERVAL=5;BYMINUTE=0,1",
        # The 2-hour grid from 0:00 never reaches 1:00.
        "RRULE:FREQ=HOURLY;INTERVAL=2;BYHOUR=0,1;BYMINUTE=5,55",
        # The 7-minute grid reaches :00 and :10 only in different hours:
        # 00:00, 01:10, 07:00, 08:10. The shortest gap is 70 minutes.
        "RRULE:FREQ=MINUTELY;INTERVAL=7;BYMINUTE=0,10",
        # The 7-hour grid reaches 1:00 only on the third day. The shortest
        # gap is 0:00 to 0:50.
        "RRULE:FREQ=HOURLY;INTERVAL=7;BYHOUR=0,1;BYMINUTE=0,50",
        # Close only across midnight, and February has no run.
        "RRULE:FREQ=YEARLY;BYMONTH=1;BYMONTHDAY=1,31;BYHOUR=0,23;BYMINUTE=5,55",
        # The rule ends before the close pair: it runs at 09:05 and 09:55.
        "RRULE:FREQ=DAILY;BYHOUR=9,10;BYMINUTE=5,55;COUNT=2",
        "RRULE:FREQ=DAILY;BYHOUR=9,10;BYMINUTE=5,55;UNTIL=20260101T100000",
        # Close only across midnight, and the days are never consecutive.
        "RRULE:FREQ=MONTHLY;BYMONTHDAY=1,15;BYHOUR=0,23;BYMINUTE=5,55",
        # The first Monday and the third Tuesday are never consecutive.
        "RRULE:FREQ=MONTHLY;BYDAY=1MO,3TU;BYHOUR=0,23;BYMINUTE=5,55",
        # Every 4 years from 2026 skips each leap year, so February 28 and 29
        # never both run.
        "RRULE:FREQ=YEARLY;INTERVAL=4;BYMONTH=2;BYMONTHDAY=28,29;BYHOUR=0,23;BYMINUTE=5,55",
        "RRULE:FREQ=MINUTELY;COUNT=1",
    ],
)
def test_a_rule_at_the_minimum_interval_is_saved(lines: str) -> None:
    with patch.object(schedule, "SCHEDULED_TASK_MIN_INTERVAL_MINUTES", 15):
        validate_rrule(
            f"DTSTART:20260101T000000\n{lines}", LA, START.replace(tzinfo=UTC)
        )


def test_a_grid_counts_only_the_days_that_the_rule_runs_on() -> None:
    # The 7-minute grid from Sunday 00:00 reaches :00 and :07 on Sundays.
    # On Mondays it reaches only :30, so the runs are one week apart.
    weekly = "RRULE:FREQ=MINUTELY;INTERVAL=7;BYHOUR=0;BYMINUTE=0,7,30"
    now = datetime(2026, 1, 1, tzinfo=UTC)
    with patch.object(schedule, "SCHEDULED_TASK_MIN_INTERVAL_MINUTES", 15):
        validate_rrule(f"DTSTART:20260104T000000\n{weekly};BYDAY=MO", "UTC", now)
        with pytest.raises(ValueError, match="at most one time every 15 minutes"):
            validate_rrule(f"DTSTART:20260104T000000\n{weekly};BYDAY=SU", "UTC", now)


def test_a_one_day_grid_with_day_filters_runs_one_day_apart() -> None:
    rule = "DTSTART:20260101T090000\nRRULE:FREQ=HOURLY;INTERVAL=24;BYDAY=MO,TU,WE,TH,FR"
    now = datetime(2026, 1, 1, tzinfo=UTC)
    validate_rrule(rule, "UTC", now)


def test_a_grid_checks_the_days_of_a_full_calendar_cycle() -> None:
    # The 49-minute grid reaches 00:00 and 00:49 on the 49-day grid days that
    # no February 29 falls on in the first 28 years, but February 29, 2028
    # falls on one.
    rule = (
        "DTSTART:19960101T004700\nRRULE:FREQ=MINUTELY;INTERVAL=49;BYMONTH=2;"
        "BYMONTHDAY=29;BYHOUR=0;BYMINUTE=0,49"
    )
    now = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(ValueError, match="at most one time every 60 minutes"):
        validate_rrule(rule, "UTC", now)


def test_the_default_minimum_interval_is_one_hour() -> None:
    now = datetime(2026, 12, 18, tzinfo=UTC)
    with pytest.raises(ValueError, match="at most one time every 60 minutes"):
        validate_rrule(cron_to_rrule("*/30 * * * *", now), "UTC", now)
    validate_rrule(cron_to_rrule("0 * * * *", now), "UTC", now)


def test_a_sparse_cron_preview_shows_the_runs_that_a_save_shows() -> None:
    now = datetime(2028, 3, 1, tzinfo=UTC)
    preview = preview_schedule("advanced", {"cron": "0 9 29 2 *"}, "UTC", now)

    assert preview.error is None
    assert preview.next_runs == [
        datetime(year, 2, 29, 9, tzinfo=UTC) for year in (2032, 2036, 2040)
    ]


def test_a_preview_gives_the_minimum_interval() -> None:
    now = datetime(2026, 12, 18, tzinfo=UTC)
    refused = preview_schedule("interval", {"unit": "minutes", "every": 30}, "UTC", now)
    saved = preview_schedule("interval", {"unit": "hours", "every": 1}, "UTC", now)

    assert refused.error is not None
    assert (refused.min_interval_minutes, saved.min_interval_minutes) == (60, 60)
