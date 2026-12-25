"""Pure helpers for task schedules.

A task stores one schedule: an RFC 5545 recurrence (``rrule``) and an IANA
``timezone``. The recurrence text is a ``DTSTART`` line with a local time in
the task timezone and no ``TZID``, then one or more ``RRULE`` lines. The
lines are evaluated as one set. Only a cron that restricts both the day of
the month and the day of the week gives two lines.

Cron is an input format: ``cron_to_rrule`` converts it on save, and
``rrule_to_cron`` gives it back for a rule that came from cron.

A rule is evaluated on the local wall clock and then placed in the task
timezone, so 9:00 stays 9:00 across a daylight saving change. A local time
that the clock skips fires later by the size of the change. A local time
that occurs two times fires at its first instance. A pure MINUTELY or HOURLY
interval counts elapsed time instead.

These functions do not touch the database.
"""

from __future__ import annotations

import calendar
import heapq
import re
from collections.abc import Iterable, Iterator, Sequence
from datetime import UTC, date, datetime, time, timedelta
from itertools import chain, islice, pairwise
from math import gcd, lcm
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from croniter import CroniterBadCronError, croniter
from dateutil.rrule import (
    DAILY,
    HOURLY,
    MINUTELY,
    MONTHLY,
    WEEKLY,
    YEARLY,
    rrule,
    weekday,
)
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from onyx.configs.app_configs import (
    SCHEDULED_TASK_FIRE_WINDOW_SECONDS,
    SCHEDULED_TASK_MIN_INTERVAL_MINUTES,
)
from onyx.utils.datetime import datetime_to_utc, is_known_timezone

EditorMode = Literal["interval", "daily_weekly", "advanced"]
IntervalUnit = Literal["minutes", "hours", "days"]

_HH_MM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _check_timezone(value: str) -> str:
    if not is_known_timezone(value):
        raise ValueError(
            f"Unknown time zone {value!r}. Use an IANA name, for example "
            "America/Los_Angeles."
        )
    return value


TimezoneName = Annotated[str, AfterValidator(_check_timezone)]


_FREQS = {
    "MINUTELY": MINUTELY,
    "HOURLY": HOURLY,
    "DAILY": DAILY,
    "WEEKLY": WEEKLY,
    "MONTHLY": MONTHLY,
    "YEARLY": YEARLY,
}
_FREQ_NAMES = {freq: name for name, freq in _FREQS.items()}
_PART_NAMES = frozenset(
    {
        "FREQ",
        "INTERVAL",
        "COUNT",
        "UNTIL",
        "BYMINUTE",
        "BYHOUR",
        "BYDAY",
        "BYMONTHDAY",
        "BYMONTH",
    }
)
_ACCEPTED_PARTS = (
    "Use only these rule parts: FREQ (MINUTELY, HOURLY, DAILY, WEEKLY, MONTHLY "
    "or YEARLY), INTERVAL, COUNT, UNTIL, BYMINUTE, BYHOUR, BYDAY, BYMONTHDAY "
    "and BYMONTH."
)
_DAY_CODES = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
_DAY_RE = re.compile(r"^([+-]?\d{1,2})?(MO|TU|WE|TH|FR|SA|SU)$")
_PERIODS = {
    MINUTELY: timedelta(minutes=1),
    HOURLY: timedelta(hours=1),
    DAILY: timedelta(days=1),
    WEEKLY: timedelta(weeks=1),
}
_HORIZON = timedelta(days=3653)
_NO_RUN_IN_WINDOW = (
    "The schedule has no run in the next 10 years. Onyx looks 10 years ahead."
)
_ONE_TIME_PASSED = "The time of this one-time schedule has passed. Ask for a new time."
# A larger COUNT would make the save time grow with the count.
MAX_COUNT = 1000


class RuleLine(BaseModel):
    """One ``RRULE`` line. An empty tuple is a part that the line does not
    give. Weekdays use the dateutil numbers (0 is Monday), each with its
    ordinal or None."""

    model_config = ConfigDict(frozen=True)

    freq: int
    interval: int = 1
    count: int | None = None
    # A naive UNTIL is a local time of the task zone; an aware one (UTC, "Z")
    # is an instant.
    until: datetime | None = None
    bymonth: tuple[int, ...] = ()
    bymonthday: tuple[int, ...] = ()
    byday: tuple[tuple[int, int | None], ...] = ()
    byhour: tuple[int, ...] = ()
    byminute: tuple[int, ...] = ()


class Recurrence(BaseModel):
    """A parsed ``rrule`` text. ``dtstart`` is a naive local time in the task
    timezone."""

    model_config = ConfigDict(frozen=True)

    dtstart: datetime
    lines: tuple[RuleLine, ...]


def _day_order(day: tuple[int, int | None]) -> tuple[int, int]:
    return day[0], day[1] or 0


def _parse_local_time(value: str, part: str) -> datetime:
    if not re.fullmatch(r"\d{8}(T\d{6})?", value):
        raise ValueError(f"{part} must have the form YYYYMMDDTHHMMSS")
    return datetime.fromisoformat(value)


def _int_list(value: str, part: str, low: int, high: int) -> tuple[int, ...]:
    try:
        numbers = {int(item) for item in value.split(",")}
    except ValueError as e:
        raise ValueError(f"{part} must be a list of numbers") from e
    if any(not low <= n <= high or n == 0 and low < 0 for n in numbers):
        raise ValueError(f"{part} values must be from {low} to {high}")
    return tuple(sorted(numbers))


def parse_rrule(text: str) -> Recurrence:
    """Parse and validate a ``DTSTART`` line and its ``RRULE`` lines.

    Raises ``ValueError`` with a message for the user when the text is not a
    supported rule.
    """
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if not lines or not lines[0].upper().startswith("DTSTART:"):
        raise ValueError("The rule must start with a DTSTART line")
    dtstart = _parse_local_time(lines[0][len("DTSTART:") :], "DTSTART")
    rules: list[RuleLine] = []
    for line in lines[1:]:
        if not line.upper().startswith("RRULE:"):
            raise ValueError(f"Line {line!r} is not an RRULE line")
        parts: dict[str, str] = {}
        for item in line[len("RRULE:") :].split(";"):
            key, _, value = item.partition("=")
            key, value = key.strip().upper(), value.strip().upper()
            if not value:
                raise ValueError(f"Rule part {item!r} has no value. {_ACCEPTED_PARTS}")
            if key in parts:
                raise ValueError(f"Rule part {key} occurs more than one time")
            parts[key] = value
        unknown = parts.keys() - _PART_NAMES
        if unknown:
            raise ValueError(
                f"Rule part {', '.join(sorted(unknown))} is not supported. "
                f"{_ACCEPTED_PARTS}"
            )
        freq = _FREQS.get(parts.get("FREQ", ""))
        if freq is None:
            raise ValueError(
                f"FREQ {parts.get('FREQ')!r} is not supported. {_ACCEPTED_PARTS}"
            )
        if "COUNT" in parts and "UNTIL" in parts:
            raise ValueError("A rule can have COUNT or UNTIL, not both")
        byday: set[tuple[int, int | None]] = set()
        for token in parts["BYDAY"].split(",") if "BYDAY" in parts else []:
            match = _DAY_RE.match(token.strip())
            if match is None:
                raise ValueError(
                    f"BYDAY value {token!r} is not a day, such as MO or -1FR"
                )
            ordinal = int(match.group(1)) if match.group(1) else None
            if ordinal is not None and not (-5 <= ordinal <= 5 and ordinal != 0):
                raise ValueError("A BYDAY ordinal must be from -5 to 5, and not 0")
            if ordinal is not None and freq not in (MONTHLY, YEARLY):
                raise ValueError("A BYDAY ordinal needs FREQ=MONTHLY or FREQ=YEARLY")
            byday.add((_DAY_CODES.index(match.group(2)), ordinal))
        try:
            interval = int(parts.get("INTERVAL", "1"))
            count = int(parts["COUNT"]) if "COUNT" in parts else None
        except ValueError as e:
            raise ValueError("INTERVAL and COUNT must be whole numbers") from e
        if interval < 1 or (count is not None and count < 1):
            raise ValueError("INTERVAL and COUNT must be at least 1")
        if count is not None and count > MAX_COUNT:
            raise ValueError(f"COUNT must be at most {MAX_COUNT}")
        rules.append(
            RuleLine(
                freq=freq,
                interval=interval,
                count=count,
                until=(
                    _parse_local_time(parts["UNTIL"][:-1], "UNTIL").replace(tzinfo=UTC)
                    if parts["UNTIL"].endswith("Z")
                    else _parse_local_time(parts["UNTIL"], "UNTIL")
                )
                if "UNTIL" in parts
                else None,
                bymonth=_int_list(parts["BYMONTH"], "BYMONTH", 1, 12)
                if "BYMONTH" in parts
                else (),
                bymonthday=(
                    _int_list(parts["BYMONTHDAY"], "BYMONTHDAY", -31, 31)
                    if "BYMONTHDAY" in parts
                    else ()
                ),
                byday=tuple(sorted(byday, key=_day_order)),
                byhour=_int_list(parts["BYHOUR"], "BYHOUR", 0, 23)
                if "BYHOUR" in parts
                else (),
                byminute=(
                    _int_list(parts["BYMINUTE"], "BYMINUTE", 0, 59)
                    if "BYMINUTE" in parts
                    else ()
                ),
            )
        )
    if not rules:
        raise ValueError("The rule has no RRULE line")
    try:
        for rule in rules:
            _dateutil_rule(rule, dtstart, dtstart + _HORIZON, dtstart.second)
    except ValueError as e:
        # dateutil rejects a rule whose BY parts can never match.
        raise ValueError(_NO_RUN_IN_WINDOW) from e
    return Recurrence(dtstart=dtstart, lines=tuple(rules))


def _format_ints(values: tuple[int, ...]) -> str:
    return ",".join(str(value) for value in values)


def format_rrule(recurrence: Recurrence) -> str:
    """The stored text of a recurrence, with its parts in a fixed order."""
    lines = [f"DTSTART:{recurrence.dtstart:%Y%m%dT%H%M%S}"]
    for line in recurrence.lines:
        parts = [f"FREQ={_FREQ_NAMES[line.freq]}"]
        if line.interval != 1:
            parts.append(f"INTERVAL={line.interval}")
        if line.count is not None:
            parts.append(f"COUNT={line.count}")
        if line.until is not None:
            parts.append(
                f"UNTIL={line.until:%Y%m%dT%H%M%S}{'Z' if line.until.tzinfo else ''}"
            )
        if line.bymonth:
            parts.append(f"BYMONTH={_format_ints(line.bymonth)}")
        if line.bymonthday:
            parts.append(f"BYMONTHDAY={_format_ints(line.bymonthday)}")
        if line.byday:
            days = ",".join(
                f"{'' if ordinal is None else ordinal}{_DAY_CODES[day]}"
                for day, ordinal in line.byday
            )
            parts.append(f"BYDAY={days}")
        if line.byhour:
            parts.append(f"BYHOUR={_format_ints(line.byhour)}")
        if line.byminute:
            parts.append(f"BYMINUTE={_format_ints(line.byminute)}")
        lines.append("RRULE:" + ";".join(parts))
    return "\n".join(lines)


def _dateutil_rule(
    line: RuleLine, dtstart: datetime, until: datetime, second: int
) -> rrule:
    return rrule(
        line.freq,
        dtstart=dtstart,
        interval=line.interval,
        until=until,
        bysecond=second,
        bymonth=line.bymonth or None,
        bymonthday=line.bymonthday or None,
        byweekday=[weekday(day, ordinal) for day, ordinal in line.byday] or None,
        byhour=line.byhour or None,
        byminute=line.byminute or None,
    )


def _effective_parts(line: RuleLine, dtstart: datetime) -> RuleLine:
    """The line with the parts that it leaves out taken from DTSTART, as in
    dateutil. An empty BYHOUR or BYMINUTE stays empty for a frequency that
    steps through hours or minutes."""
    bymonth, bymonthday, byday = line.bymonth, line.bymonthday, line.byday
    if not (byday or bymonthday):
        if line.freq == WEEKLY:
            byday = ((dtstart.weekday(), None),)
        elif line.freq == MONTHLY:
            bymonthday = (dtstart.day,)
        elif line.freq == YEARLY:
            bymonthday = (dtstart.day,)
            bymonth = bymonth or (dtstart.month,)
    return line.model_copy(
        update={
            "bymonth": bymonth,
            "bymonthday": bymonthday,
            "byday": byday,
            "byhour": line.byhour or ((dtstart.hour,) if line.freq <= DAILY else ()),
            "byminute": line.byminute
            or ((dtstart.minute,) if line.freq <= HOURLY else ()),
        }
    )


def _day_matches(line: RuleLine, parts: RuleLine, day: date) -> bool:
    """Whether the day filters of ``line`` (BYMONTH, BYMONTHDAY, BYDAY with
    its ordinal) let it fire on ``day``. ``parts`` is the line with its
    effective parts. The INTERVAL is not checked here."""
    days_in_month = calendar.monthrange(day.year, day.month)[1]
    in_year = line.freq == YEARLY and not line.bymonth
    position = day.timetuple().tm_yday if in_year else day.day
    length = (366 if calendar.isleap(day.year) else 365) if in_year else days_in_month
    return (
        (not parts.bymonth or day.month in parts.bymonth)
        and (
            not parts.bymonthday
            or any(
                (d if d > 0 else days_in_month + d + 1) == day.day
                for d in parts.bymonthday
            )
        )
        and (
            not parts.byday
            or any(
                wd == day.weekday()
                and (
                    ordinal is None
                    or (ordinal > 0 and (position - 1) // 7 + 1 == ordinal)
                    or (ordinal < 0 and (length - position) // 7 + 1 == -ordinal)
                )
                for wd, ordinal in parts.byday
            )
        )
    )


def _line_fires(
    line: RuleLine, dtstart: datetime, floor: datetime, end: datetime
) -> Iterator[datetime]:
    """The fires of one line strictly after ``floor`` and up to ``end``.

    The days are checked here, from the day of ``floor``, so the cost does not
    grow with the age of the rule. A dateutil rule that can match no date
    steps until the year 9999, so dateutil gives only the times in a day
    that matches.
    """
    if line.count is not None:
        raise ValueError("Bug: a COUNT becomes its end (_count_end) first")
    until = min(line.until, end) if line.until is not None else end
    parts = _effective_parts(line, dtstart)
    start_day = dtstart.date()
    day = max(floor.date(), start_day)
    while datetime.combine(day, time()) <= until:
        if {
            YEARLY: day.year - start_day.year,
            MONTHLY: (day.year - start_day.year) * 12 + day.month - start_day.month,
            WEEKLY: (day - start_day + timedelta(days=start_day.weekday())).days // 7,
            DAILY: (day - start_day).days,
        }.get(line.freq, 0) % line.interval == 0 and _day_matches(line, parts, day):
            day_start = datetime.combine(day, time())
            day_end = min(day_start + timedelta(days=1, microseconds=-1), until)
            if line.freq in (MINUTELY, HOURLY):
                step = _PERIODS[line.freq] * line.interval
                # Start at the grid point at or before the search floor, so a
                # search late in the day does not step through its earlier fires.
                anchor = max(day_start, floor)
                aligned = (
                    dtstart + step * ((anchor - dtstart) // step)
                    if dtstart < anchor
                    else dtstart
                )
                fires: Iterable[datetime] = _dateutil_rule(
                    line.model_copy(
                        update={"bymonth": (), "bymonthday": (), "byday": ()}
                    ),
                    aligned,
                    day_end,
                    dtstart.second,
                )
            else:
                fires = (
                    day_start.replace(hour=hour, minute=minute, second=dtstart.second)
                    for hour in parts.byhour
                    for minute in parts.byminute
                )
            try:
                for fire in fires:
                    if fire > day_end:
                        break
                    if fire > floor and fire >= max(dtstart, day_start):
                        yield fire
            except ValueError as e:
                # dateutil finds while it steps that the BY parts of a minute
                # or hour rule never match.
                raise ValueError(_NO_RUN_IN_WINDOW) from e
        day += timedelta(days=1)


def _local_fires(
    recurrence: Recurrence, floor: datetime, end: datetime
) -> Iterator[datetime]:
    """The fires of all lines strictly after ``floor`` and up to ``end``, in
    order, each one time."""
    previous: datetime | None = None
    for fire in heapq.merge(
        *(
            _line_fires(line, recurrence.dtstart, floor, end)
            for line in recurrence.lines
        )
    ):
        if fire != previous:
            yield fire
        previous = fire


def _on_clock(recurrence: Recurrence, timezone: str) -> tuple[Recurrence, ZoneInfo]:
    """The recurrence on the clock that it runs on, and the zone of that
    clock. A pure interval (MINUTELY or HOURLY with no BY part) counts elapsed
    time, so it runs on UTC from the instant of DTSTART. Other rules run on
    the local wall clock, as cron does. An UNTIL instant moves to the clock."""
    zone = ZoneInfo(timezone)
    clock = (
        ZoneInfo("UTC")
        if all(
            line.freq in (MINUTELY, HOURLY)
            and not (
                line.bymonth
                or line.bymonthday
                or line.byday
                or line.byhour
                or line.byminute
            )
            for line in recurrence.lines
        )
        else zone
    )

    def on_clock(value: datetime) -> datetime:
        if value.tzinfo is None and clock is zone:
            return value
        aware = value if value.tzinfo else value.replace(tzinfo=zone)
        return aware.astimezone(clock).replace(tzinfo=None)

    return (
        Recurrence(
            dtstart=on_clock(recurrence.dtstart),
            lines=tuple(
                line.model_copy(
                    update={"until": on_clock(line.until) if line.until else None}
                )
                for line in recurrence.lines
            ),
        ),
        clock,
    )


def _local_fire_floor(after: datetime, zone: ZoneInfo) -> datetime:
    """The earliest local time that could map to an instant after `after`."""
    # A local time that the clock skips maps on the offset before the change,
    # so a fire soon after a change can have a local time before local_after.
    local_after = after.astimezone(zone).replace(tzinfo=None)
    return min(
        local_after,
        (after - timedelta(days=1)).astimezone(zone).replace(tzinfo=None)
        + timedelta(days=1),
    )


def next_fires(
    rrule_text: str, timezone: str, after: datetime, n: int
) -> list[datetime]:
    """The next ``n`` UTC fire times strictly after ``after`` in the window;
    fewer when the rule ends. A naive ``after`` is UTC. Validation, previews
    and dispatch all take their fires from here (``_fire_stream``)."""
    if n <= 0:
        return []
    after = datetime_to_utc(after)
    parsed = parse_rrule(rrule_text)
    zone = _on_clock(parsed, timezone)[1]
    local_after = after.astimezone(zone).replace(tzinfo=None)
    local_floor = _local_fire_floor(after, zone)
    return list(
        islice(
            (
                fire
                for fire in _fire_stream(
                    parsed, timezone, local_floor, local_after + _HORIZON
                )
                # A local time in a repeated hour maps to its first instance,
                # which can be before ``after``.
                if fire > after
            ),
            n,
        )
    )


def _fire_stream(
    parsed: Recurrence, timezone: str, local_floor: datetime, local_end: datetime
) -> Iterator[datetime]:
    """The one definition of a run: the distinct UTC fires of the rule for
    the local times strictly after ``local_floor`` and up to ``local_end``,
    in time order. The clock is chosen once for the whole schedule. Each line
    gives its own stream of instants and its own end applies there (an UNTIL
    instant, or the instant of its COUNT-th fire), before the lines merge: a
    time that a spring-forward change skips maps to an instant after its own
    line's end, which another line must not let through."""
    clocked, zone = _on_clock(parsed, timezone)
    streams: list[Iterator[datetime]] = []
    for line, clocked_line in zip(parsed.lines, clocked.lines, strict=True):
        end: datetime | None = None
        if clocked_line.count is not None:
            end = _count_end(clocked, zone, clocked_line)
            clocked_line = clocked_line.model_copy(update={"count": None})
        elif line.until is not None and line.until.tzinfo is not None:
            end = datetime_to_utc(line.until)
        streams.append(
            _ended(
                _instant_fires(
                    clocked.model_copy(update={"lines": (clocked_line,)}),
                    zone,
                    local_floor,
                    local_end,
                ),
                end,
            )
        )
    last: datetime | None = None
    for fire in heapq.merge(*streams):
        # Two lines can give the same instant.
        if last is not None and fire <= last:
            continue
        last = fire
        yield fire


def _instant_fires(
    recurrence: Recurrence,
    zone: ZoneInfo,
    local_floor: datetime,
    local_end: datetime,
) -> Iterator[datetime]:
    """The UTC instants of the fires of ``recurrence`` (on its clock ``zone``)
    strictly after ``local_floor`` and up to ``local_end``, in time order,
    each one time."""
    # A local time that the clock skips maps later by the size of the change,
    # so its instant can come after that of a later local time. Each instant
    # waits here until the local times pass its own local time.
    pending: list[datetime] = []
    last: datetime | None = None
    for local in chain(_local_fires(recurrence, local_floor, local_end), (None,)):
        if local is not None:
            heapq.heappush(pending, local.replace(tzinfo=zone).astimezone(UTC))
        while pending and (
            local is None or pending[0].astimezone(zone).replace(tzinfo=None) <= local
        ):
            fire = heapq.heappop(pending)
            if last is not None and fire <= last:
                continue
            last = fire
            yield fire


def _ended(fires: Iterator[datetime], end: datetime | None) -> Iterator[datetime]:
    """``fires`` up to and including ``end``."""
    for fire in fires:
        if end is not None and fire > end:
            return
        yield fire


def _count_end(clocked: Recurrence, clock: ZoneInfo, line: RuleLine) -> datetime:
    """The UTC instant of the COUNT-th fire of ``line`` in time order, which
    ``next_fires`` keeps as a hard end. ``line`` and ``clocked`` are on the
    clock of the whole schedule, which one line alone can change. The count
    starts at the local DTSTART, as dispatch does, also when a spring-forward
    change skips DTSTART itself. Raises ``ValueError`` when the fires do not
    all fit in the window."""
    if line.count is None:
        raise ValueError("Bug: a line without COUNT has no COUNT end")
    alone = clocked.model_copy(
        update={"lines": (line.model_copy(update={"count": None}),)}
    )
    fires = list(
        islice(
            _instant_fires(
                alone,
                clock,
                clocked.dtstart - timedelta(seconds=1),
                clocked.dtstart + _HORIZON,
            ),
            line.count,
        )
    )
    if len(fires) < line.count:
        raise ValueError(
            f"The {line.count} runs of COUNT do not fit in the next 10 years, "
            "which Onyx looks ahead. Use a smaller COUNT or an UNTIL date."
        )
    return fires[-1]


def validate_rrule(rrule_text: str, timezone: str, now: datetime) -> str:
    """The stored form of a rule. COUNT becomes the UNTIL instant (UTC) of its
    last fire, so the evaluation cost does not grow with COUNT, and the end
    names one instant also in an hour that occurs two times.

    Raises ``ValueError`` for an unknown time zone, a rule that is not
    supported, a rule that has no fire in the window after ``now``, or a rule
    with two fires closer than ``SCHEDULED_TASK_MIN_INTERVAL_MINUTES``.
    """
    _check_timezone(timezone)
    recurrence = parse_rrule(rrule_text)
    clocked, clock = _on_clock(recurrence, timezone)
    stored = format_rrule(
        recurrence.model_copy(
            update={
                "lines": tuple(
                    line
                    if line.count is None
                    else line.model_copy(
                        update={
                            "count": None,
                            "until": _count_end(clocked, clock, clocked_line),
                        }
                    )
                    for line, clocked_line in zip(
                        recurrence.lines, clocked.lines, strict=True
                    )
                )
            }
        )
    )
    if not next_fires(stored, timezone, now, 1):
        one_time = len(recurrence.lines) == 1 and recurrence.lines[0].count == 1
        raise ValueError(_ONE_TIME_PASSED if one_time else _NO_RUN_IN_WINDOW)
    _check_min_interval(clocked)
    return stored


# The number of periods of a line with an INTERVAL above 1 after which the
# weekdays and leap years of its periods repeat: 28 years, 28 * 12 months,
# and 1461 weeks (28 years).
_REPEAT_PERIODS = {YEARLY: 28, MONTHLY: 28 * 12, WEEKLY: 1461}
# Dates and weekdays repeat every 400 years of the Gregorian calendar.
_GREGORIAN_CYCLE_DAYS = 146097


def _next_day_fires(line: RuleLine, parts: RuleLine, dtstart: datetime) -> bool:
    """Whether the day filters of ``line`` can let it fire on two consecutive
    dates. ``parts`` is the line with its effective parts. A line that fires
    in every week, month or year checks each date of 28 years, after which
    dates and weekdays repeat (in 1901-2099). A line with an INTERVAL above 1
    checks only the periods that it fires in, from ``dtstart``; two of them
    are never next to each other."""
    if line.freq == DAILY and line.interval > 1:
        return False

    def pair_in(first: date, days: int) -> bool:
        dates = [first + timedelta(days=n) for n in range(days)]
        return any(
            _day_matches(line, parts, today) and _day_matches(line, parts, tomorrow)
            for today, tomorrow in pairwise(dates)
        )

    periods = _REPEAT_PERIODS.get(line.freq)
    if line.interval == 1 or periods is None:
        return pair_in(date(2001, 1, 1), 28 * 366)
    start = dtstart.date()
    for n in range(0, periods * line.interval, line.interval):
        try:
            if line.freq == YEARLY:
                begin = date(start.year + n, 1, 1)
                end = date(begin.year + 1, 1, 1)
            elif line.freq == MONTHLY:
                month = start.year * 12 + start.month - 1 + n
                begin = date(month // 12, month % 12 + 1, 1)
                end = date((month + 1) // 12, (month + 1) % 12 + 1, 1)
            else:
                begin = start - timedelta(days=start.weekday()) + timedelta(weeks=n)
                end = begin + timedelta(weeks=1)
        except (ValueError, OverflowError):
            # The periods pass the year 9999.
            break
        if pair_in(begin, (end - begin).days):
            return True
    return False


def _grid_min_gap(line: RuleLine, parts: RuleLine, dtstart: datetime) -> int | None:
    """The smallest gap of a MINUTELY or HOURLY line. The interval grid and
    the day repeat together after ``period`` minutes, so the fires in one
    period give each gap that the line can make. There are at most 1440.

    Day ``n`` of the period holds the times of each date ``n`` days (modulo
    the period) after the date of ``dtstart``. With day filters, only the days
    that a matching date can fall on count. The matching dates repeat every
    400 years, so a date ``m`` days after ``dtstart`` in the first 400 years
    falls on each day ``n`` with ``n = m`` modulo the GCD of the two periods.
    """
    step = line.interval * (60 if line.freq == HOURLY else 1)
    period = lcm(step, 24 * 60)
    days = period // (24 * 60)
    start = 60 * dtstart.hour + (dtstart.minute if line.freq == MINUTELY else 0)
    grid = [(start + k * step) % period for k in range(period // step)]
    if line.freq == HOURLY:
        times = {t + m for t in grid for m in parts.byminute}
    else:
        times = {t for t in grid if not parts.byminute or t % 60 in parts.byminute}
    fires = sorted(t for t in times if not parts.byhour or t // 60 % 24 in parts.byhour)
    if not fires:
        return None
    if not (parts.bymonth or parts.bymonthday or parts.byday):
        gaps = [b - a for a, b in pairwise(fires)]
        return min([*gaps, period - fires[-1] + fires[0]])
    by_day: dict[int, list[int]] = {}
    for t in fires:
        by_day.setdefault(t // 1440, []).append(t)
    # One more date than the cycle gives the pair across its end.
    matched: list[bool] = []
    for n in range(_GREGORIAN_CYCLE_DAYS + 1):
        try:
            matched.append(
                _day_matches(line, parts, dtstart.date() + timedelta(days=n))
            )
        except OverflowError:
            break
    shared = gcd(days, _GREGORIAN_CYCLE_DAYS)
    run_classes = {n % shared for n, ok in enumerate(matched[:-1]) if ok}
    # A gap to a later day that is not the next is more than one day, which
    # is more than the largest minimum.
    next_classes = {n % shared for n, (a, b) in enumerate(pairwise(matched)) if a and b}
    gaps = [
        b - a
        for n, times_of_day in by_day.items()
        if n % shared in run_classes
        for a, b in pairwise(times_of_day)
    ]
    for n, today in by_day.items():
        tomorrow = by_day.get((n + 1) % days)
        if tomorrow and n % shared in next_classes:
            # One fire a day on a one-day grid is a full day apart, not zero.
            gaps.append((tomorrow[0] - today[-1]) % period or period)
    return min(gaps, default=None)


def _min_gap_minutes(line: RuleLine, dtstart: datetime) -> int | None:
    """The smallest number of minutes between two fires of ``line`` that its
    parts allow, or None when it finds no pair. It reads the rule parts, not
    the fires: it does not see a pair from two lines or from a change of the
    clock offset."""
    if line.count == 1:
        return None
    parts = _effective_parts(line, dtstart)
    if line.freq in (HOURLY, MINUTELY):
        return _grid_min_gap(line, parts, dtstart)
    minutes, hours = parts.byminute, parts.byhour
    hour_steps = [60 * (b - a) for a, b in pairwise(hours)]
    if _next_day_fires(line, parts, dtstart):
        hour_steps.append(60 * (24 - hours[-1] + hours[0]))
    gaps = [b - a for a, b in pairwise(minutes)]
    gaps += [step - (minutes[-1] - minutes[0]) for step in hour_steps]
    return min(gaps, default=None)


def _check_min_interval(recurrence: Recurrence) -> None:
    """Raises ``ValueError`` when a line of the rule can fire two times closer
    than ``SCHEDULED_TASK_MIN_INTERVAL_MINUTES``."""
    minimum = SCHEDULED_TASK_MIN_INTERVAL_MINUTES
    if minimum <= 0:
        return
    for line in recurrence.lines:
        gap = _min_gap_minutes(line, recurrence.dtstart)
        if gap is None or gap >= minimum:
            continue
        if line.count is not None or line.until is not None:
            # A line that ends has a pair only when its real fires have one.
            fires = list(
                islice(
                    _line_fires(
                        line.model_copy(update={"count": None}),
                        recurrence.dtstart,
                        recurrence.dtstart - timedelta(seconds=1),
                        recurrence.dtstart + _HORIZON,
                    ),
                    min(line.count or MAX_COUNT + 1, MAX_COUNT + 1),
                )
            )
            if len(fires) <= MAX_COUNT and all(
                b - a >= timedelta(minutes=minimum) for a, b in pairwise(fires)
            ):
                continue
        raise ValueError(
            f"An automation can run at most one time every {minimum} "
            f"minutes. Choose a schedule with at least {minimum} minutes "
            "between runs."
        )


def offset_seconds(task_id: UUID) -> int:
    """Seconds after each fire time at which ``task_id`` fires. Stable per task."""
    if SCHEDULED_TASK_FIRE_WINDOW_SECONDS <= 0:
        return 0
    return task_id.int % SCHEDULED_TASK_FIRE_WINDOW_SECONDS


def compute_next_dispatch_at(
    rrule_text: str,
    timezone: str,
    after: datetime,
    task_id: UUID,
    handled_dispatch_at: datetime | None = None,
) -> datetime | None:
    """The next fire of the rule plus the task's offset. None: the rule has
    no more fires.

    Without ``handled_dispatch_at`` (a save or a resume at ``after``), the
    fire is strictly after ``after``. The dispatcher gives
    ``handled_dispatch_at``, and the dispatch is strictly after ``after``:
    shifting ``after`` back by the offset keeps every fire, even when the
    offset is longer than the interval of the rule. ``handled_dispatch_at`` is
    the dispatch time that just fired; its fire is never chosen again.
    """
    offset = timedelta(seconds=offset_seconds(task_id))
    floor = datetime_to_utc(after)
    if handled_dispatch_at is not None:
        floor = max(
            floor - offset,
            dispatch_fire(rrule_text, timezone, handled_dispatch_at, task_id),
        )
    fires = next_fires(rrule_text, timezone, floor, 1)
    return fires[0] + offset if fires else None


def dispatch_fire(
    rrule_text: str, timezone: str, dispatch_at: datetime, task_id: UUID
) -> datetime:
    """The fire of the rule that a dispatch time stands for: the time that
    the user sees. Usually the dispatch time less the task's offset. A
    dispatch saved with another offset (an older row, or a changed window)
    stands for the last fire at or before it, in the day before it."""
    dispatch = datetime_to_utc(dispatch_at)
    fire = dispatch - timedelta(seconds=offset_seconds(task_id))
    if next_fires(rrule_text, timezone, fire - timedelta(seconds=1), 1) == [fire]:
        return fire
    # A clock change can map a local time to an instant on the other side of
    # the dispatch, so compare instants.
    recurrence, zone = _on_clock(parse_rrule(rrule_text), timezone)
    local_dispatch = dispatch.astimezone(zone).replace(tzinfo=None)
    previous = [
        candidate
        for local in _local_fires(
            recurrence,
            local_dispatch - timedelta(days=1),
            local_dispatch + timedelta(days=1),
        )
        if (candidate := local.replace(tzinfo=zone).astimezone(UTC)) <= dispatch
    ]
    return max(previous) if previous else fire


# The name and accepted values of each cron field, in order.
_CRON_FIELDS = (
    ("minute", "0-59"),
    ("hour", "0-23"),
    ("day of month", "1-31"),
    ("month", "1-12 or JAN-DEC"),
    ("day of week", "0-7 or SUN-SAT"),
)


def _cron_field_problem(fields: list[str]) -> str | None:
    """A message that names the first cron field that croniter refuses, or
    None when no one field is the cause."""
    if len(fields) != len(_CRON_FIELDS):
        return None
    for index, ((name, values), field) in enumerate(
        zip(_CRON_FIELDS, fields, strict=True)
    ):
        alone = ["*"] * len(fields)
        alone[index] = field
        try:
            croniter.expand(" ".join(alone))
        except CroniterBadCronError:
            return f"The {name} field '{field}' is not valid. Use {values}."
    return None


def cron_to_rrule(cron: str, dtstart: datetime) -> str:
    """Convert a 5-field cron to a rule with the same fire times on the local
    wall clock. ``dtstart`` is a naive local time; its seconds are dropped.

    Raises ``ValueError`` for a cron form that has no rule.
    """
    fields = cron.split()
    if len(fields) == 5 and "W" in fields[2].upper():
        raise ValueError("A cron day with W (nearest weekday) is not supported")
    try:
        expanded, nth_weekdays = croniter.expand(cron)
    except CroniterBadCronError as e:
        raise ValueError(_cron_field_problem(fields) or str(e)) from e
    minute, hour, monthday, month, cron_weekday = expanded

    def numbers(field: Sequence[int | str]) -> tuple[int, ...]:
        # croniter keeps "*" in a list such as "0,*", which matches every value.
        if "*" in field:
            return ()
        values = {-1 if value == "l" else value for value in field}
        if not all(isinstance(value, int) for value in values):
            raise ValueError(f"Cron expression {cron!r} has no matching rule")
        return tuple(sorted(int(value) for value in values))

    days: set[tuple[int, int | None]] = set()
    for day in numbers(cron_weekday) or tuple(sorted(nth_weekdays)):
        for nth in nth_weekdays.get(day) or [None]:
            ordinal = -1 if nth == "l" else nth
            if ordinal is not None and not (
                isinstance(ordinal, int) and (1 <= ordinal <= 5 or ordinal == -1)
            ):
                raise ValueError(f"Cron expression {cron!r} has no matching rule")
            days.add(((day + 6) % 7, ordinal))
    sorted_days = tuple(sorted(days, key=_day_order))
    monthdays = numbers(monthday)
    if monthdays and any(ordinal is not None for _, ordinal in sorted_days):
        raise ValueError(
            "A cron with an ordinal weekday (# or L) cannot also restrict the "
            "day of the month"
        )
    minutes, hours, months = numbers(minute), numbers(hour), numbers(month)
    lines: list[RuleLine] = []
    # Cron fires when either day restriction matches; one rule line needs
    # both to match, so each gets its own line.
    for line_monthdays, line_days in (
        [(monthdays, ()), ((), sorted_days)]
        if monthdays and sorted_days
        else [(monthdays, sorted_days)]
    ):
        # The coarsest FREQ that keeps each other part a short list.
        has_ordinal = any(ordinal is not None for _, ordinal in line_days)
        if line_monthdays or has_ordinal:
            day_freq = YEARLY if months else MONTHLY
        elif line_days:
            day_freq = YEARLY if months else WEEKLY
        else:
            day_freq = DAILY
        if has_ordinal:
            # An ordinal day needs FREQ=MONTHLY or YEARLY, so the rule lists
            # each minute and hour that the cron leaves open.
            line_minutes = minutes or tuple(range(60))
            line_hours = hours or tuple(range(24))
            freq = day_freq
        else:
            line_minutes, line_hours = minutes, hours
            freq = MINUTELY if not minutes else HOURLY if not hours else day_freq
        lines.append(
            RuleLine(
                freq=freq,
                bymonth=months,
                bymonthday=line_monthdays,
                byday=line_days,
                byhour=line_hours,
                byminute=line_minutes,
            )
        )
    return format_rrule(
        Recurrence(dtstart=dtstart.replace(second=0, microsecond=0), lines=tuple(lines))
    )


def _cron_field(values: tuple[int, ...], low: int, high: int) -> str:
    if not values:
        return "*"
    # A step reads well only when it covers at least three values.
    if len(values) >= 3 and values == tuple(
        range(low, high + 1, values[1] - values[0])
    ):
        return f"*/{values[1] - values[0]}"
    runs: list[list[int]] = []
    for value in values:
        if runs and value == runs[-1][-1] + 1:
            runs[-1].append(value)
        else:
            runs.append([value])
    return ",".join(
        f"{run[0]}-{run[-1]}" if len(run) > 1 else str(run[0]) for run in runs
    )


def rrule_to_cron(rrule_text: str) -> str | None:
    """The cron of a rule that came from cron; None for a rule with no cron
    form."""
    recurrence = parse_rrule(rrule_text)
    lines = recurrence.lines
    monthdays = tuple(sorted({d for line in lines for d in line.bymonthday}))
    days = sorted({day for line in lines for day in line.byday}, key=_day_order)
    if (
        recurrence.dtstart.second
        or len(lines) > 2
        or any(d < -1 for d in monthdays)
        or any(ordinal is not None and ordinal < -1 for _, ordinal in days)
    ):
        return None
    has_ordinal = any(ordinal is not None for _, ordinal in days)
    first = lines[0]
    weekday_items = [
        f"L{(day + 1) % 7}" if ordinal == -1 else f"{(day + 1) % 7}#{ordinal}"
        for day, ordinal in days
        if ordinal is not None
    ]
    plain_days = tuple(
        sorted((day + 1) % 7 for day, ordinal in days if ordinal is None)
    )
    if plain_days:
        weekday_items.insert(0, _cron_field(plain_days, 0, 6))
    cron = " ".join(
        [
            "*"
            if has_ordinal and first.byminute == tuple(range(60))
            else _cron_field(first.byminute, 0, 59),
            "*"
            if has_ordinal and first.byhour == tuple(range(24))
            else _cron_field(first.byhour, 0, 23),
            ",".join("L" if d == -1 else str(d) for d in monthdays)
            if -1 in monthdays
            else _cron_field(monthdays, 1, 31),
            _cron_field(first.bymonth, 1, 12),
            ",".join(weekday_items) or "*",
        ]
    )
    try:
        converted = parse_rrule(cron_to_rrule(cron, recurrence.dtstart))
    except (ValueError, KeyError):
        return None
    return cron if converted.lines == lines else None


def _local_now(timezone: str, now: datetime) -> datetime:
    """``now`` on the clock of the time zone, to the minute."""
    zone = ZoneInfo(_check_timezone(timezone))
    return (
        datetime_to_utc(now)
        .astimezone(zone)
        .replace(tzinfo=None, second=0, microsecond=0)
    )


def cron_schedule_rrule(
    cron: str,
    recurring: bool,
    timezone: str,
    now: datetime,
    *,
    until: date | None = None,
    count: int | None = None,
) -> str:
    """The rule of a cron in the time zone. A schedule that is not
    recurring fires one time, at the first match of the cron after ``now``.
    A recurring one stops after its last fire on the local date ``until``,
    or after its first ``count`` fires after ``now``. Both become one UNTIL
    on each line, because a cron can give two lines and a COUNT counts the
    fires of its own line only.

    Raises ``ValueError`` for an unknown time zone, a cron with no rule, or
    an end on a schedule that is not recurring.
    """
    local_now = _local_now(timezone, now)
    # Start early enough to include a skipped local time whose fire is still
    # in the future. next_fires filters out any instants at or before now.
    dtstart = _local_fire_floor(datetime_to_utc(now), ZoneInfo(timezone))
    try:
        rule = cron_to_rrule(cron, dtstart)
    except (ValueError, KeyError) as e:
        raise ValueError(f"Cron expression {cron!r} is not valid: {e}") from e
    if (until is not None or count is not None) and not recurring:
        raise ValueError("Set until or count only on a recurring schedule.")
    if until is not None and count is not None:
        raise ValueError("Set until or count, not both.")
    if count is not None:
        fires = next_fires(rule, timezone, now, count)
        if not fires:
            raise ValueError(_NO_RUN_IN_WINDOW)
        if len(fires) < count:
            raise ValueError(
                f"The {count} runs do not fit in the next 10 years, which Onyx "
                "looks ahead. Use a smaller count or an until date."
            )
        return _with_until(rule, fires[-1])
    if until is not None:
        if until < local_now.date():
            raise ValueError(f"The end date {until.isoformat()} has passed.")
        # The instant before the next local date starts, so a match that a
        # spring-forward change moves to the next date does not run. 23:59:59
        # itself can be a skipped time.
        try:
            next_day = datetime.combine(
                until + timedelta(days=1), time(0), tzinfo=ZoneInfo(timezone)
            )
        except OverflowError as e:
            raise ValueError(
                f"The end date {until.isoformat()} is too far ahead. Use an "
                "earlier date."
            ) from e
        return _with_until(rule, next_day.astimezone(UTC) - timedelta(seconds=1))
    if recurring:
        return rule
    fires = next_fires(rule, timezone, now, 1)
    if not fires:
        raise ValueError(_NO_RUN_IN_WINDOW)
    first = fires[0].astimezone(ZoneInfo(timezone)).replace(tzinfo=None)
    return format_rrule(
        Recurrence(dtstart=first, lines=(RuleLine(freq=DAILY, count=1),))
    )


def _with_until(rule: str, until: datetime) -> str:
    """``rule`` with ``until`` as the UNTIL of each line: an aware instant, or
    a naive local time of the task zone."""
    recurrence = parse_rrule(rule)
    return format_rrule(
        recurrence.model_copy(
            update={
                "lines": tuple(
                    line.model_copy(update={"until": until})
                    for line in recurrence.lines
                )
            }
        )
    )


# A VEVENT with a long description fits; a longer text is not a schedule.
CALENDAR_SCHEDULE_MAX_CHARS = 4096
_MAX_SCHEDULE_RULES = 10

# Calendar properties that describe an event and do not change its fires.
_EVENT_PROPERTIES = frozenset(
    {
        "BEGIN",
        "END",
        "UID",
        "DTSTAMP",
        "CREATED",
        "LAST-MODIFIED",
        "SEQUENCE",
        "SUMMARY",
        "DESCRIPTION",
        "LOCATION",
        "STATUS",
        "DTEND",
        "DURATION",
        "TRANSP",
        "CLASS",
        "CATEGORIES",
    }
)


def calendar_schedule_rrule(text: str, timezone: str, now: datetime) -> tuple[str, str]:
    """The rule and the time zone of an RFC 5545 schedule: ``RRULE`` lines
    (the ``RRULE:`` prefix is optional), with an optional ``DTSTART``, as
    plain lines or in a ``VEVENT``. A ``TZID`` on ``DTSTART`` sets the
    time zone; else the times are in ``timezone``. A UTC ``DTSTART``
    (``Z``) moves to the clock of the time zone. With no ``DTSTART``, the
    rule starts at ``now``. The tool arguments limit the text to
    CALENDAR_SCHEDULE_MAX_CHARS characters.

    Raises ``ValueError`` for an unknown time zone, a schedule that has no
    supported rule, or a schedule with more than _MAX_SCHEDULE_RULES rules.
    """
    # Folded lines continue with a space or a tab (RFC 5545 3.1).
    unfolded = re.sub(r"\r?\n[ \t]", "", text.strip())
    dtstart: str | None = None
    rules: list[str] = []
    for raw in unfolded.splitlines():
        line = raw.strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("FREQ="):
            rules.append(upper)
            continue
        name, _, value = line.partition(":")
        property_name, *params = name.split(";")
        property_name = property_name.upper()
        if property_name == "RRULE":
            rules.append(value.strip().upper())
        elif property_name == "DTSTART":
            if dtstart is not None:
                raise ValueError("The schedule has more than one DTSTART")
            for param in params:
                key, _, param_value = param.partition("=")
                if key.strip().upper() == "TZID":
                    timezone = param_value.strip().strip('"')
            dtstart = value.strip().upper()
        elif property_name not in _EVENT_PROPERTIES and not property_name.startswith(
            "X-"
        ):
            raise ValueError(
                f"Calendar property {property_name} is not supported. Give "
                "RRULE lines, with an optional DTSTART."
            )
    if not rules:
        raise ValueError("The schedule has no RRULE")
    if len(rules) > _MAX_SCHEDULE_RULES:
        raise ValueError(
            f"The schedule has more than {_MAX_SCHEDULE_RULES} RRULE lines"
        )
    if dtstart is None:
        start = _local_now(timezone, now)
    elif dtstart.endswith("Z"):
        instant = _parse_local_time(dtstart[:-1], "DTSTART").replace(tzinfo=UTC)
        local = instant.astimezone(ZoneInfo(_check_timezone(timezone)))
        # A stored start is a local time, which names the first instance of
        # an hour that occurs two times.
        if local.fold:
            raise ValueError(
                f"DTSTART {dtstart} is in the second instance of a local hour "
                f"that occurs two times in {timezone}. A schedule starts at a "
                "local time, so give another start time."
            )
        start = local.replace(tzinfo=None)
    else:
        _check_timezone(timezone)
        start = _parse_local_time(dtstart, "DTSTART")
    text_rule = "\n".join(
        [f"DTSTART:{start:%Y%m%dT%H%M%S}", *(f"RRULE:{rule}" for rule in rules)]
    )
    return format_rrule(parse_rrule(text_rule)), timezone


_DAY_NAMES = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_ORDINAL_WORDS = {
    1: "first",
    2: "second",
    3: "third",
    4: "fourth",
    5: "fifth",
    -1: "last",
    -2: "second-to-last",
    -3: "third-to-last",
    -4: "fourth-to-last",
    -5: "fifth-to-last",
}
_FREQ_UNITS = {
    MINUTELY: "minute",
    HOURLY: "hour",
    DAILY: "day",
    WEEKLY: "week",
    MONTHLY: "month",
    YEARLY: "year",
}
# Up to this many times of day show one by one; more show as minutes and
# hours.
_MAX_LISTED_TIMES = 6


def _join(items: list[str]) -> str:
    if len(items) == 1:
        return items[0]
    return f"{', '.join(items[:-1])} and {items[-1]}"


def _time(hour: int, minute: int) -> str:
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def _date(value: datetime) -> str:
    return f"{_MONTH_NAMES[value.month - 1][:3]} {value.day}, {value.year}"


def describe_rrule(rrule_text: str, timezone: str) -> str:
    """The rule in words, with times on the local clock of the task."""
    recurrence = parse_rrule(rrule_text)
    dtstart = recurrence.dtstart
    zone = ZoneInfo(timezone)
    clocked = _on_clock(recurrence, timezone)[0]
    fires = list(
        islice(
            _fire_stream(
                recurrence,
                timezone,
                clocked.dtstart - timedelta(seconds=1),
                clocked.dtstart + _HORIZON,
            ),
            2,
        )
    )
    if len(fires) == 1:
        once = fires[0].astimezone(zone)
        return f"Once on {_date(once)} at {_time(once.hour, once.minute)}"
    texts: list[str] = []
    for line in recurrence.lines:
        parts = _effective_parts(line, dtstart)
        byminute, byhour = parts.byminute, parts.byhour
        byday, bymonthday, bymonth = parts.byday, parts.bymonthday, parts.bymonth
        unit = _FREQ_UNITS[line.freq]
        words = [
            f"every {line.interval} {unit}s" if line.interval > 1 else f"every {unit}"
        ]
        if bymonth:
            words.append("in " + _join([_MONTH_NAMES[m - 1] for m in bymonth]))
        if bymonthday:
            words.append(
                "on "
                + _join(
                    [
                        f"day {d}"
                        if d > 0
                        else "the last day"
                        if d == -1
                        else f"day {-d} from the end"
                        for d in sorted(bymonthday, key=lambda d: (d < 0, d))
                    ]
                )
                + ("" if line.freq == MONTHLY else " of the month")
            )
        if byday:
            words.append(
                "on "
                + _join(
                    [
                        _DAY_NAMES[day]
                        if ordinal is None
                        else f"the {_ORDINAL_WORDS[ordinal]} {_DAY_NAMES[day]}"
                        for day, ordinal in byday
                    ]
                )
            )
        if byhour and byminute and len(byhour) * len(byminute) <= _MAX_LISTED_TIMES:
            words.append("at " + _join([_time(h, m) for h in byhour for m in byminute]))
        else:
            if byminute:
                words.append(
                    f"at minute{'s' if len(byminute) > 1 else ''} "
                    + _join([str(m) for m in byminute])
                )
            if byhour:
                words.append(
                    f"{'of' if byminute else 'during'} "
                    f"hour{'s' if len(byhour) > 1 else ''} "
                    + _join([str(h) for h in byhour])
                )
        if line.count is not None:
            words.append(f"for {line.count} times")
        if line.until is not None:
            until = line.until.astimezone(zone) if line.until.tzinfo else line.until
            words.append(f"until {_date(until)} at {_time(until.hour, until.minute)}")
        texts.append(" ".join(words))
    text = ", and ".join(texts)
    return text[0].upper() + text[1:]


class _PayloadBase(BaseModel):
    """Common config for editor payload models — reject unknown fields."""

    model_config = ConfigDict(extra="forbid")


def _validate_time_of_day(value: str | None) -> str | None:
    if value is not None and not _HH_MM_RE.match(value):
        raise ValueError("time_of_day must be in 'HH:MM' form (24-hour)")
    return value


class IntervalPayload(_PayloadBase):
    """Validated payload for ``editor_mode == "interval"``. The interval is
    exact: it counts from the save time."""

    unit: IntervalUnit
    every: int = Field(ge=1)
    # Required when ``unit == "days"``; other units do not use it.
    time_of_day: Annotated[str | None, AfterValidator(_validate_time_of_day)] = None

    @model_validator(mode="after")
    def _check_interval(self) -> IntervalPayload:
        if self.unit == "days" and self.time_of_day is None:
            raise ValueError("time_of_day is required when unit == 'days'")
        if self.every > _HORIZON / _PERIODS[_INTERVAL_FREQS[self.unit]]:
            raise ValueError(_NO_RUN_IN_WINDOW)
        return self


class DailyWeeklyPayload(_PayloadBase):
    """Validated payload for ``editor_mode == "daily_weekly"``.

    Weekdays follow the cron convention (0=Sunday .. 6=Saturday). An empty
    list means every day.
    """

    time_of_day: Annotated[str, AfterValidator(_validate_time_of_day)]
    weekdays: list[int] = Field(default_factory=list)

    @field_validator("weekdays")
    @classmethod
    def _validate_weekdays(cls, v: list[int]) -> list[int]:
        for d in v:
            if not 0 <= d <= 6:
                raise ValueError("weekdays must be ints in 0..6 (0=Sunday)")
        return v


# A 5-field cron with long lists fits; a longer string is not a schedule.
CRON_MAX_CHARS = 256


class AdvancedPayload(_PayloadBase):
    """Validated payload for ``editor_mode == "advanced"``."""

    cron: str = Field(max_length=CRON_MAX_CHARS)

    @field_validator("cron")
    @classmethod
    def _validate_cron(cls, v: str) -> str:
        v = v.strip()
        if len(v.split()) != 5:
            raise ValueError("Cron expression must have exactly 5 fields")
        cron_to_rrule(v, datetime.now(UTC).replace(tzinfo=None))
        return v


EditorPayload = IntervalPayload | DailyWeeklyPayload | AdvancedPayload

EDITOR_PAYLOAD_MODELS: dict[EditorMode, type[EditorPayload]] = {
    "interval": IntervalPayload,
    "daily_weekly": DailyWeeklyPayload,
    "advanced": AdvancedPayload,
}

_INTERVAL_FREQS: dict[IntervalUnit, int] = {
    "minutes": MINUTELY,
    "hours": HOURLY,
    "days": DAILY,
}


def compile_to_rrule(payload: EditorPayload, timezone: str, now: datetime) -> str:
    """Compile a validated editor payload to the stored rule. ``now`` is the
    save time; an interval counts from it."""
    zone = ZoneInfo(timezone)
    local_now = datetime_to_utc(now).astimezone(zone).replace(tzinfo=None)
    # A rule on the wall clock starts on the save day. Its fires before the
    # save do not run, and a fire that a clock change moves after the save
    # still runs.
    dtstart = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    if isinstance(payload, AdvancedPayload):
        return cron_to_rrule(payload.cron, dtstart)
    if isinstance(payload, IntervalPayload):
        line = RuleLine(freq=_INTERVAL_FREQS[payload.unit], interval=payload.every)
        if payload.unit != "days" or payload.time_of_day is None:
            # The first fire is one interval of elapsed time after the save,
            # so a save does not fire at once. A local time that occurs two
            # times names no one instant, so DTSTART moves back on the same
            # grid to one that does; fires before the save do not run.
            step = _PERIODS[line.freq] * payload.every
            first = datetime_to_utc(now).replace(second=0, microsecond=0) + step
            while (
                first.astimezone(zone).replace(fold=0).utcoffset()
                != first.astimezone(zone).replace(fold=1).utcoffset()
            ):
                first -= step
            dtstart = first.astimezone(zone).replace(tzinfo=None)
        else:
            hour, minute = (int(part) for part in payload.time_of_day.split(":"))
            dtstart = dtstart.replace(hour=hour, minute=minute)
            if dtstart.replace(tzinfo=zone) <= datetime_to_utc(now):
                dtstart += timedelta(days=1)
            line = line.model_copy(update={"byhour": (hour,), "byminute": (minute,)})
        return format_rrule(Recurrence(dtstart=dtstart, lines=(line,)))
    hour, minute = (int(part) for part in payload.time_of_day.split(":"))
    days = tuple(sorted({((d + 6) % 7, None) for d in payload.weekdays}))
    return format_rrule(
        Recurrence(
            dtstart=dtstart,
            lines=(
                RuleLine(
                    freq=WEEKLY if days else DAILY,
                    byday=days,
                    byhour=(hour,),
                    byminute=(minute,),
                ),
            ),
        )
    )


class EditorState(BaseModel):
    """The editor mode and payload of a stored rule."""

    mode: EditorMode
    payload: EditorPayload


def decode_editor_state(rrule_text: str, editor_mode: str) -> EditorState | None:
    """The editor mode and payload that compile to the rule, with
    ``editor_mode`` as the hint; None when the editor cannot show the rule.
    A rule that the interval and daily/weekly modes cannot give opens as its
    cron in the advanced mode."""
    [line, *other_lines] = parse_rrule(rrule_text).lines
    time_of_day = (
        f"{line.byhour[0]:02d}:{line.byminute[0]:02d}"
        if len(line.byhour) == len(line.byminute) == 1
        else None
    )
    plain = not (
        other_lines
        or line.count is not None
        or line.until is not None
        or line.bymonth
        or line.bymonthday
        or any(ordinal is not None for _, ordinal in line.byday)
    )
    if plain and editor_mode == "interval":
        if line.freq in (MINUTELY, HOURLY) and not (
            line.byday or line.byhour or line.byminute
        ):
            return EditorState(
                mode="interval",
                payload=IntervalPayload(
                    unit="minutes" if line.freq == MINUTELY else "hours",
                    every=line.interval,
                ),
            )
        if line.freq == DAILY and not line.byday and time_of_day:
            return EditorState(
                mode="interval",
                payload=IntervalPayload(
                    unit="days", every=line.interval, time_of_day=time_of_day
                ),
            )
    if (
        plain
        and editor_mode == "daily_weekly"
        and line.interval == 1
        and time_of_day
        and (
            line.freq == DAILY and not line.byday or line.freq == WEEKLY and line.byday
        )
    ):
        return EditorState(
            mode="daily_weekly",
            payload=DailyWeeklyPayload(
                time_of_day=time_of_day,
                weekdays=sorted((day + 1) % 7 for day, _ in line.byday),
            ),
        )
    cron = rrule_to_cron(rrule_text)
    if cron is None:
        return None
    # A saved rule can give a cron longer than the input limit; it is the
    # output of the stored rule, so it skips the input checks.
    return EditorState(
        mode="advanced", payload=AdvancedPayload.model_construct(cron=cron)
    )
