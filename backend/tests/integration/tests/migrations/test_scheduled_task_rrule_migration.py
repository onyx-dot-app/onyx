"""Migration a3f9c27e5b14 converts the cron of each scheduled task to a rule
in UTC. The fire times stay the same. A task of the interval editor becomes
the interval itself."""

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from uuid import UUID, uuid4

import pytest
from croniter import croniter
from sqlalchemy import Engine, create_engine, text

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from onyx.server.features.scheduled_tasks.schedule import (
    EditorState,
    IntervalPayload,
    decode_editor_state,
    next_fires,
    offset_seconds,
    rrule_to_cron,
)
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

PREVIOUS_REVISION = "db8e1bfe4729"

CRONS = (
    "0 9 * * 1-5",
    "*/15 * * * *",
    "0 */2 * * *",
    "30 9 */3 * *",
    "0 0 1,15 * 1",
    "0 0 L * *",
    "0 9 * * 5#3",
    "0 9 * * L5",
    "0 9 * 2 L0",
    "0 9 * 3 *",
    "0 9 * * 1#1,2#1,3#1,4#1,5#1,6#1,0#1",
    "0,* 9 * * *",
    "0 9 1-7 * 1#1",
    "0 9 1-3 * 1#1",
)
# The cron that a converted rule gives back, where it is not the stored cron.
CANONICAL_CRONS: dict[str, str | None] = {
    "0,* 9 * * *": "* 9 * * *",
    "0 9 1-7 * 1#1": "0 9 * * 1#1",
    "0 9 1-3 * 1#1": "0 9 * * 1#1",
}
# Interval editor crons: the rule, the editor payload, the step between
# fires, the pending fire, and whether its dispatch has the task offset (a row
# saved before offsets has none). A step that divides its period (60 minutes,
# 24 hours) keeps the fire times of the cron (None); the other steps change
# them. DTSTART is the pending fire, or else the first fire of the cron at or
# after creation.
INTERVAL_CRONS: dict[
    str, tuple[str, IntervalPayload, timedelta | None, datetime | None, bool]
] = {
    "*/15 * * * *": (
        "DTSTART:20260525T090000\nRRULE:FREQ=MINUTELY;INTERVAL=15",
        IntervalPayload(unit="minutes", every=15),
        None,
        None,
        True,
    ),
    "*/45 * * * *": (
        "DTSTART:20261202T104500\nRRULE:FREQ=MINUTELY;INTERVAL=45",
        IntervalPayload(unit="minutes", every=45),
        timedelta(minutes=45),
        datetime(2026, 12, 2, 10, 45, tzinfo=UTC),
        True,
    ),
    # Saved without an offset: 11:00 less the offset is not a cron fire.
    "*/50 * * * *": (
        "DTSTART:20261202T110000\nRRULE:FREQ=MINUTELY;INTERVAL=50",
        IntervalPayload(unit="minutes", every=50),
        timedelta(minutes=50),
        datetime(2026, 12, 2, 11, 0, tzinfo=UTC),
        False,
    ),
    # The next cron fire after 10:59 is 11:00, inside the offset.
    "*/59 * * * *": (
        "DTSTART:20261202T105900\nRRULE:FREQ=MINUTELY;INTERVAL=59",
        IntervalPayload(unit="minutes", every=59),
        timedelta(minutes=59),
        datetime(2026, 12, 2, 10, 59, tzinfo=UTC),
        True,
    ),
    "0 */6 * * *": (
        "DTSTART:20260525T120000\nRRULE:FREQ=HOURLY;INTERVAL=6",
        IntervalPayload(unit="hours", every=6),
        None,
        None,
        True,
    ),
    "0 */5 * * *": (
        "DTSTART:20260525T100000\nRRULE:FREQ=HOURLY;INTERVAL=5",
        IntervalPayload(unit="hours", every=5),
        timedelta(hours=5),
        None,
        True,
    ),
    "30 9 */3 * *": (
        "DTSTART:20261204T093000\nRRULE:FREQ=DAILY;INTERVAL=3;BYHOUR=9;BYMINUTE=30",
        IntervalPayload(unit="days", every=3, time_of_day="09:30"),
        timedelta(days=3),
        datetime(2026, 12, 4, 9, 30, tzinfo=UTC),
        True,
    ),
}
# Seconds in created_at do not move the fires.
CREATED_AT = datetime(2026, 5, 25, 8, 59, 30, tzinfo=UTC)


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    try:
        downgrade_postgres(
            database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
        )
        engine = create_engine(
            build_connection_string(
                db=POSTGRES_DB,
                user=POSTGRES_USER,
                password=POSTGRES_PASSWORD,
                host=POSTGRES_HOST,
                port=POSTGRES_PORT,
                db_api=SYNC_DB_API,
            )
        )
        try:
            yield engine
        finally:
            engine.dispose()
    finally:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")


def test_cron_tasks_keep_their_fire_times(engine: Engine) -> None:
    user_id = uuid4()
    # A task with a pending fire gets an offset of 180 s with the default
    # window of 300 s, more than the minute after the 10:59 fire of */59.
    task_ids = {("advanced", cron): uuid4() for cron in CRONS} | {
        ("interval", cron): (
            UUID(int=uuid4().int // 300 * 300 + 180)
            if INTERVAL_CRONS[cron][3]
            else uuid4()
        )
        for cron in INTERVAL_CRONS
    }
    dispatches = {
        task_id: pending
        + timedelta(seconds=offset_seconds(task_id) if INTERVAL_CRONS[cron][4] else 0)
        for (mode, cron), task_id in task_ids.items()
        if mode == "interval" and (pending := INTERVAL_CRONS[cron][3]) is not None
    }
    with engine.begin() as conn:
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified) VALUES (:id, :email, '', true, false, true)"
            ),
            {"id": user_id, "email": f"rrule-{user_id.hex[:8]}@example.com"},
        )
        for (mode, cron), task_id in task_ids.items():
            conn.execute(
                text(
                    "INSERT INTO scheduled_task (id, user_id, name, prompt, "
                    "cron_expression, editor_mode, created_at, next_run_at) VALUES "
                    "(:id, :user_id, 'Digest', 'Summarize', :cron, :mode, "
                    ":created_at, :next_run_at)"
                ),
                {
                    "id": task_id,
                    "user_id": user_id,
                    "cron": cron,
                    "mode": mode,
                    "created_at": CREATED_AT,
                    "next_run_at": dispatches.get(task_id),
                },
            )

    try:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")

        with engine.connect() as conn:
            rows = {
                row.id: row
                for row in conn.execute(
                    text(
                        "SELECT id, rrule, timezone, next_run_at FROM scheduled_task "
                        "WHERE user_id = :user_id"
                    ),
                    {"user_id": user_id},
                )
            }
        after = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
        # Evaluation looks ten years ahead.
        window_end = after + timedelta(days=3653)
        for (mode, cron), task_id in task_ids.items():
            row = rows[task_id]
            assert row.timezone == "UTC"
            fires = next_fires(row.rrule, row.timezone, after, 100)
            cron_fires = croniter(cron, after)
            cron_times = [cron_fires.get_next(datetime) for _ in range(100)]
            if mode == "advanced":
                assert row.rrule.startswith("DTSTART:20260525T085900\n")
                assert rrule_to_cron(row.rrule) == CANONICAL_CRONS.get(cron, cron)
                assert fires == [f for f in cron_times if f <= window_end], cron
                continue
            rule, payload, step, _, _ = INTERVAL_CRONS[cron]
            assert row.rrule == rule
            # The pending dispatch stays.
            assert row.next_run_at == dispatches.get(task_ids[(mode, cron)]), cron
            assert decode_editor_state(row.rrule, "interval") == EditorState(
                mode="interval", payload=payload
            )
            if step is None:
                assert fires == cron_times, cron
            else:
                assert len(fires) == 100, cron
                assert all(b - a == step for a, b in pairwise(fires)), cron

        # The widened status column holds COMPLETED; a downgrade pauses it.
        completed_id = task_ids[("advanced", "0 9 * 3 *")]
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE scheduled_task SET status = 'COMPLETED', "
                    "next_run_at = :next_run_at WHERE id = :id"
                ),
                {"id": completed_id, "next_run_at": after},
            )
        downgrade_postgres(
            database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
        )
        with engine.connect() as conn:
            status, next_run_at = conn.execute(
                text("SELECT status, next_run_at FROM scheduled_task WHERE id = :id"),
                {"id": completed_id},
            ).one()
        assert (status, next_run_at) == ("PAUSED", None)
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM scheduled_task WHERE user_id = :id"), {"id": user_id}
            )
            conn.execute(text('DELETE FROM "user" WHERE id = :id'), {"id": user_id})
