"""The dispatcher after a time with no dispatch (Beat or the primary worker
was down): it runs only the latest due fire, records the earlier fires as one
skipped row, and skips a fire that is later than the late-start limit."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any
from unittest.mock import PropertyMock, patch
from uuid import UUID

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.scheduled_tasks import tasks as dispatcher
from onyx.db.enums import (
    ScheduledTaskRunStatus,
    ScheduledTaskSkipReason,
)
from onyx.db.models import ScheduledTask, ScheduledTaskRun, User
from onyx.db.scheduled_task import create_scheduled_task
from onyx.scheduled_tasks.schedule import offset_seconds
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser

# The first fire of each test task.
_FIRE = datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def owner(
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> User:
    return make_test_user("missed_fires_owner")


@pytest.fixture
def cleanup(db_session: Session, owner: User) -> Generator[None, None, None]:
    try:
        yield
    finally:
        db_session.rollback()
        db_session.execute(
            delete(ScheduledTask).where(ScheduledTask.user_id == owner.id)
        )
        db_session.commit()


def _task(db_session: Session, owner: User, rule: str) -> ScheduledTask:
    task = create_scheduled_task(
        db_session=db_session,
        user_id=owner.id,
        name="Report",
        prompt="Write the report",
        rrule=f"DTSTART:{_FIRE:%Y%m%dT%H%M00}\nRRULE:{rule}",
        timezone="UTC",
        editor_mode="advanced",
        now=_FIRE - timedelta(minutes=1),
    )
    db_session.commit()
    return task


def _offset(task: ScheduledTask) -> timedelta:
    return timedelta(seconds=offset_seconds(task.id))


def _dispatch_at(now: datetime) -> list[UUID]:
    """Run one dispatch tick with the clock frozen at ``now``. Returns the
    ids of the runs that it sent."""

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> "_FrozenDatetime":  # noqa: ARG003
            return cls.fromtimestamp(now.timestamp(), tz=timezone.utc)

    sent: list[UUID] = []

    class _FakeApp:
        def send_task(self, name: str, **kwargs: Any) -> None:  # noqa: ARG002
            sent.append(UUID(kwargs["kwargs"]["run_id"]))

    task_instance = dispatcher.dispatch_due_scheduled_tasks.run.__self__
    with (
        patch.object(dispatcher, "datetime", _FrozenDatetime),
        patch.object(
            type(task_instance),
            "app",
            new_callable=PropertyMock,
            return_value=_FakeApp(),
        ),
    ):
        dispatcher.dispatch_due_scheduled_tasks.run(
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE  # ty: ignore[invalid-argument-type]
        )
    return sent


def _runs(db_session: Session, task: ScheduledTask) -> list[ScheduledTaskRun]:
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(ScheduledTaskRun)
            .where(ScheduledTaskRun.task_id == task.id)
            .order_by(ScheduledTaskRun.started_at)
        )
    )


def test_fires_missed_while_down_make_one_skipped_row_and_the_latest_runs(
    db_session: Session,
    owner: User,
    cleanup: None,  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, "FREQ=HOURLY")
    # Down from just before the 09:00 fire to after the 14:00 fire.
    now = _FIRE + timedelta(hours=5, minutes=30) + _offset(task)

    sent = _dispatch_at(now)

    missed, queued = _runs(db_session, task)
    assert missed.status == ScheduledTaskRunStatus.SKIPPED
    assert missed.skip_reason == ScheduledTaskSkipReason.MISSED_WHILE_DOWN
    # 09:00 to 13:00; the 14:00 fire runs.
    assert missed.error_detail == "5"
    assert missed.started_at == _FIRE
    assert queued.status == ScheduledTaskRunStatus.QUEUED
    assert sent == [queued.id]
    db_session.refresh(task)
    assert task.next_run_at == _FIRE + timedelta(hours=6) + _offset(task)


def test_a_fire_later_than_the_limit_is_skipped(
    db_session: Session,
    owner: User,
    cleanup: None,  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, "FREQ=DAILY")
    now = _FIRE + dispatcher.LATE_START_LIMIT + timedelta(minutes=1)

    sent = _dispatch_at(now)

    [late] = _runs(db_session, task)
    assert late.status == ScheduledTaskRunStatus.SKIPPED
    assert late.skip_reason == ScheduledTaskSkipReason.TOO_LATE
    assert late.started_at == _FIRE
    assert sent == []
    db_session.refresh(task)
    assert task.next_run_at == _FIRE + timedelta(days=1) + _offset(task)


def test_a_long_outage_records_the_missed_fires_and_skips_the_late_one(
    db_session: Session,
    owner: User,
    cleanup: None,  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, "FREQ=DAILY")
    now = _FIRE + timedelta(days=2, hours=4)

    sent = _dispatch_at(now)

    missed, late = _runs(db_session, task)
    assert missed.skip_reason == ScheduledTaskSkipReason.MISSED_WHILE_DOWN
    assert missed.error_detail == "2"
    assert late.skip_reason == ScheduledTaskSkipReason.TOO_LATE
    assert late.started_at == _FIRE + timedelta(days=2)
    assert sent == []
    db_session.refresh(task)
    assert task.next_run_at == _FIRE + timedelta(days=3) + _offset(task)


def test_a_fire_within_the_limit_runs_with_no_skipped_row(
    db_session: Session,
    owner: User,
    cleanup: None,  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, "FREQ=DAILY")
    now = _FIRE + dispatcher.LATE_START_LIMIT - timedelta(minutes=1)

    sent = _dispatch_at(now)

    [queued] = _runs(db_session, task)
    assert queued.status == ScheduledTaskRunStatus.QUEUED
    assert sent == [queued.id]
