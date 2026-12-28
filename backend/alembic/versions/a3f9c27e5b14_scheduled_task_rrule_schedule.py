"""scheduled task rrule schedule

Each scheduled task stores an RFC 5545 rule and an IANA time zone in place of
a cron expression that runs in UTC. Each stored cron becomes a rule with the
same fire times: its DTSTART is the row's created_at in UTC, and its time
zone is UTC. A task of the interval editor becomes the interval itself, from
a fire of its cron (the pending fire, or else the first fire at or after
creation): a step that divides its period (60 minutes, 24 hours) keeps its
fire times, and another step becomes the true interval. The status
column gains the COMPLETED value.

Revision ID: a3f9c27e5b14
Revises: db8e1bfe4729
Create Date: 2026-12-02 12:30:00.000000

"""

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

import sqlalchemy as sa
from alembic import op
from croniter import croniter

# The dispatcher adds its offset from this setting. A row saved under another
# value falls back to the last cron fire at or before its dispatch.
from onyx.configs.app_configs import SCHEDULED_TASK_FIRE_WINDOW_SECONDS

# revision identifiers, used by Alembic.
revision = "a3f9c27e5b14"
down_revision = "db8e1bfe4729"
branch_labels = None
depends_on = None

_DAY_CODES = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


def _numbers(field: Sequence[int | str]) -> list[int]:
    # croniter keeps "*" in a list such as "0,*", which matches every value.
    if "*" in field:
        return []
    return sorted({-1 if value == "l" else int(value) for value in field})


def _cron_to_rrule(cron: str, dtstart: datetime) -> str:
    # croniter reads a W day (nearest weekday) as the plain day.
    expanded, nth_weekdays = croniter.expand(cron)
    minute, hour, monthday, month, cron_weekday = expanded
    days = sorted(
        {
            # croniter writes the last such day of the month as "l".
            ((day + 6) % 7, -1 if ordinal == "l" else ordinal)
            # croniter gives "*" for a weekday field whose days all have an
            # ordinal.
            for day in _numbers(cron_weekday) or sorted(nth_weekdays)
            for ordinal in nth_weekdays.get(day) or [None]
        },
        key=lambda day: (day[0], day[1] or 0),
    )
    monthdays = _numbers(monthday)
    # Cron fires when either day restriction matches, so each gets a line.
    # croniter ignores the day of the month next to an ordinal weekday.
    has_ordinals = any(ordinal is not None for _, ordinal in days)
    day_parts = (
        [([], days)]
        if has_ordinals
        else [(monthdays, []), ([], days)]
        if monthdays and days
        else [(monthdays, days)]
    )
    minutes, hours, months = _numbers(minute), _numbers(hour), _numbers(month)
    lines = [f"DTSTART:{dtstart:%Y%m%dT%H%M00}"]
    for line_monthdays, line_days in day_parts:
        has_ordinal = any(ordinal is not None for _, ordinal in line_days)
        if line_monthdays or has_ordinal:
            day_freq = "YEARLY" if months else "MONTHLY"
        elif line_days:
            day_freq = "YEARLY" if months else "WEEKLY"
        else:
            day_freq = "DAILY"
        if has_ordinal:
            freq = day_freq
            line_minutes = minutes or list(range(60))
            line_hours = hours or list(range(24))
        else:
            freq = "MINUTELY" if not minutes else "HOURLY" if not hours else day_freq
            line_minutes, line_hours = minutes, hours
        parts = [f"FREQ={freq}"]
        for name, values in (
            ("BYMONTH", [str(m) for m in months]),
            ("BYMONTHDAY", [str(d) for d in line_monthdays]),
            (
                "BYDAY",
                [
                    f"{'' if ordinal is None else ordinal}{_DAY_CODES[day]}"
                    for day, ordinal in line_days
                ],
            ),
            ("BYHOUR", [str(h) for h in line_hours]),
            ("BYMINUTE", [str(m) for m in line_minutes]),
        ):
            if values:
                parts.append(f"{name}={','.join(values)}")
        lines.append("RRULE:" + ";".join(parts))
    return "\n".join(lines)


def upgrade() -> None:
    op.add_column("scheduled_task", sa.Column("rrule", sa.Text(), nullable=True))
    op.add_column(
        "scheduled_task",
        sa.Column("timezone", sa.String(), nullable=False, server_default="UTC"),
    )
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, cron_expression, editor_mode, created_at, next_run_at "
            "FROM scheduled_task"
        )
    ).all()
    updates = []
    for task_id, cron, editor_mode, created_at, next_run_at in rows:
        created = created_at.astimezone(UTC).replace(
            tzinfo=None, second=0, microsecond=0
        )
        minutes = re.fullmatch(r"\*/(?P<every>\d+) \* \* \* \*", cron)
        hours = re.fullmatch(r"0 \*/(?P<every>\d+) \* \* \*", cron)
        days = re.fullmatch(r"\d+ \d+ \*/(?P<every>\d+) \* \*", cron)
        interval_match = minutes or hours or days
        if editor_mode != "interval" or interval_match is None:
            updates.append({"id": task_id, "rrule": _cron_to_rrule(cron, created)})
            continue
        # DTSTART is a fire of the cron, in UTC: the pending fire, so that
        # next_run_at stays on the new grid, or else the first fire at or
        # after creation. The dispatcher sets next_run_at to the fire plus the
        # task offset: the task id modulo the fire window of the app setting.
        # A dispatch saved with another offset (an older row, or a changed
        # window) stands for the last fire at or before it.
        if next_run_at is None:
            start = croniter(cron, created - timedelta(seconds=1)).get_next(datetime)
        else:
            dispatch = next_run_at.astimezone(UTC).replace(tzinfo=None)
            fire = dispatch - timedelta(
                seconds=UUID(str(task_id)).int % SCHEDULED_TASK_FIRE_WINDOW_SECONDS
                if SCHEDULED_TASK_FIRE_WINDOW_SECONDS > 0
                else 0
            )
            start = (
                fire
                if fire.second == 0 and croniter.match(cron, fire)
                else croniter(cron, dispatch + timedelta(seconds=1)).get_prev(datetime)
            )
        freq = "MINUTELY" if minutes else "HOURLY" if hours else "DAILY"
        every = int(interval_match["every"])
        parts = (
            f";BYHOUR={start.hour};BYMINUTE={start.minute}" if freq == "DAILY" else ""
        )
        interval = f";INTERVAL={every}" if every != 1 else ""
        updates.append(
            {
                "id": task_id,
                "rrule": f"DTSTART:{start:%Y%m%dT%H%M%S}\n"
                f"RRULE:FREQ={freq}{interval}{parts}",
            }
        )
    if updates:
        conn.execute(
            sa.text("UPDATE scheduled_task SET rrule = :rrule WHERE id = :id"),
            updates,
        )
    op.alter_column("scheduled_task", "rrule", nullable=False)
    op.drop_column("scheduled_task", "cron_expression")
    op.alter_column(
        "scheduled_task",
        "status",
        existing_type=sa.String(length=6),
        type_=sa.String(length=9),
        existing_nullable=False,
        existing_server_default="ACTIVE",
    )


def _cron_field(values: list[str], step: str) -> str:
    return ",".join(values) if values else step


def _rrule_to_cron(text: str) -> str:
    """The cron closest to a rule, in UTC. A rule that came from cron gives
    the same cron. A local time in another zone keeps its hour."""
    dtstart_line, *lines = text.splitlines()
    dtstart = datetime.strptime(dtstart_line[len("DTSTART:") :], "%Y%m%dT%H%M%S")  # noqa: DTZ007 - local wall time
    fields: dict[str, set[str]] = {
        key: set() for key in ("BYMINUTE", "BYHOUR", "BYMONTHDAY", "BYMONTH", "BYDAY")
    }
    freq, interval = "DAILY", 1
    for line in lines:
        parts = dict(item.split("=", 1) for item in line[len("RRULE:") :].split(";"))
        freq, interval = parts["FREQ"], int(parts.get("INTERVAL", "1"))
        for key, values in fields.items():
            values.update(parts[key].split(",") if key in parts else [])
    weekdays = []
    for day in sorted(fields["BYDAY"]):
        cron_day = (_DAY_CODES.index(day[-2:]) + 1) % 7
        ordinal = day[:-2]
        if not ordinal:
            weekdays.append(str(cron_day))
        elif ordinal == "-1":
            weekdays.append(f"L{cron_day}")
        elif int(ordinal) > 0:
            weekdays.append(f"{cron_day}#{int(ordinal)}")
    if not fields["BYDAY"] and not fields["BYMONTHDAY"] and freq == "WEEKLY":
        weekdays.append(str((dtstart.weekday() + 1) % 7))
    monthdays = sorted(
        ("L" if day == "-1" else day)
        for day in fields["BYMONTHDAY"]
        if int(day) > 0 or day == "-1"
    )

    def numbers(key: str) -> list[str]:
        return sorted(fields[key], key=int)

    # A step that cron cannot hold becomes every value; a downgrade keeps the
    # nearest cron.
    def step(limit: int) -> str:
        return f"*/{interval}" if 1 < interval <= limit else "*"

    minute = _cron_field(
        numbers("BYMINUTE"),
        step(59) if freq == "MINUTELY" else str(dtstart.minute),
    )
    hour = _cron_field(
        numbers("BYHOUR"),
        step(23)
        if freq == "HOURLY"
        else "*"
        if freq == "MINUTELY"
        else str(dtstart.hour),
    )
    monthday = _cron_field(monthdays, step(31) if freq == "DAILY" else "*")
    return " ".join(
        [
            minute,
            hour,
            monthday,
            _cron_field(numbers("BYMONTH"), "*"),
            ",".join(weekdays) or "*",
        ]
    )


def downgrade() -> None:
    op.add_column(
        "scheduled_task", sa.Column("cron_expression", sa.String(), nullable=True)
    )
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, rrule FROM scheduled_task")).all()
    if rows:
        conn.execute(
            sa.text("UPDATE scheduled_task SET cron_expression = :cron WHERE id = :id"),
            [{"id": task_id, "cron": _rrule_to_cron(text)} for task_id, text in rows],
        )
    op.execute(
        "UPDATE scheduled_task SET status = 'PAUSED', next_run_at = NULL "
        "WHERE status = 'COMPLETED'"
    )
    op.alter_column("scheduled_task", "cron_expression", nullable=False)
    op.alter_column(
        "scheduled_task",
        "status",
        existing_type=sa.String(length=9),
        type_=sa.String(length=6),
        existing_nullable=False,
        existing_server_default="ACTIVE",
    )
    op.drop_column("scheduled_task", "timezone")
    op.drop_column("scheduled_task", "rrule")
