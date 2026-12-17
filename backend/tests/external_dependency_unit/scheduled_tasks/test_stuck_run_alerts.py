"""A stopped worker is not silent: the owner hears of the first stuck run of
each streak, and admins hear of runs that wait in the queue."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.scheduled_tasks.tasks import (
    NO_RESPONSE_OLDER_THAN,
    QUEUE_ALERT_AFTER,
    STUCK_QUEUED_OLDER_THAN,
    _sync_chat_runs,
    cleanup_stuck_scheduled_runs,
)
from onyx.configs.constants import DEFAULT_PERSONA_ID, NotificationType
from onyx.db.chat import create_chat_session
from onyx.db.enums import (
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.models import Notification, ScheduledTask, ScheduledTaskRun, User
from onyx.db.scheduled_task import create_scheduled_task, insert_run, mark_run_status
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser


@pytest.fixture
def owner(
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> User:
    return make_test_user("stuck_run_owner")


@pytest.fixture
def admin(make_test_user: MakeTestUser, owner: User) -> User:  # noqa: ARG001
    return make_test_user("stuck_run_admin", is_admin=True)


@pytest.fixture
def cleanup(db_session: Session, owner: User) -> Generator[None, None, None]:
    def clean() -> None:
        db_session.rollback()
        db_session.execute(
            delete(ScheduledTask).where(ScheduledTask.user_id == owner.id)
        )
        db_session.execute(delete(Notification).where(Notification.user_id == owner.id))
        db_session.execute(
            delete(Notification).where(
                Notification.notif_type
                == NotificationType.SCHEDULED_TASKS_QUEUE_STALLED
            )
        )
        # Queued runs of other tests would trip the queue alert.
        db_session.execute(
            delete(ScheduledTaskRun).where(
                ScheduledTaskRun.status == ScheduledTaskRunStatus.QUEUED
            )
        )
        db_session.commit()

    clean()
    try:
        yield
    finally:
        clean()


def _task(db_session: Session, owner: User) -> ScheduledTask:
    task = create_scheduled_task(
        db_session=db_session,
        user_id=owner.id,
        name="Daily digest",
        prompt="Summarize my day",
        rrule="DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        timezone="UTC",
        editor_mode="advanced",
    )
    db_session.commit()
    return task


def _run(
    db_session: Session,
    task: ScheduledTask,
    started_at: datetime,
    status: ScheduledTaskRunStatus = ScheduledTaskRunStatus.QUEUED,
) -> ScheduledTaskRun:
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        status=status,
    )
    run.started_at = started_at
    db_session.commit()
    return run


def _sweep() -> None:
    cleanup_stuck_scheduled_runs.run(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE  # ty: ignore[invalid-argument-type]
    )


def _failed_titles(db_session: Session, owner: User) -> list[str]:
    return list(
        db_session.scalars(
            select(Notification.title)
            .where(
                Notification.user_id == owner.id,
                Notification.notif_type == NotificationType.SCHEDULED_TASK_FAILED,
            )
            .order_by(Notification.id)
        )
    )


def _queue_alerts(db_session: Session, user: User) -> list[Notification]:
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(Notification).where(
                Notification.user_id == user.id,
                Notification.notif_type
                == NotificationType.SCHEDULED_TASKS_QUEUE_STALLED,
            )
        )
    )


@pytest.mark.usefixtures("cleanup")
def test_the_owner_hears_once_per_streak_of_stuck_runs(
    db_session: Session, owner: User
) -> None:
    task = _task(db_session, owner)
    now = datetime.now(timezone.utc)
    too_old = now - STUCK_QUEUED_OLDER_THAN - timedelta(minutes=1)

    first = _run(db_session, task, too_old - timedelta(hours=2))
    _sweep()
    db_session.expire_all()
    assert first.status == ScheduledTaskRunStatus.FAILED
    assert first.error_class == ScheduledTaskErrorClass.STUCK
    assert _failed_titles(db_session, owner) == [
        'Automation "Daily digest" failed: no worker picked up this run'
    ]

    # The outage goes on: the next stuck run tells nobody.
    _run(db_session, task, too_old - timedelta(hours=1))
    _sweep()
    assert len(_failed_titles(db_session, owner)) == 1

    # A success ends the streak, so the next stuck run tells the owner again.
    _run(
        db_session,
        task,
        too_old - timedelta(minutes=30),
        ScheduledTaskRunStatus.SUCCEEDED,
    )
    _run(db_session, task, too_old)
    _sweep()
    assert len(_failed_titles(db_session, owner)) == 2


@pytest.mark.usefixtures("cleanup")
def test_a_started_run_without_a_response_names_its_cause(
    db_session: Session, owner: User
) -> None:
    task = _task(db_session, owner)
    now = datetime.now(timezone.utc)
    chat = create_chat_session(
        db_session,
        description=task.name,
        user_id=owner.id,
        persona_id=DEFAULT_PERSONA_ID,
    )
    run = _run(db_session, task, now)
    mark_run_status(
        db_session=db_session,
        run_id=run.id,
        status=ScheduledTaskRunStatus.RUNNING,
        chat_session_id=chat.id,
        started_at=now - NO_RESPONSE_OLDER_THAN - timedelta(minutes=1),
    )
    db_session.commit()

    _sync_chat_runs(db_session, POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE, now)
    db_session.commit()

    db_session.expire_all()
    assert run.error_class == ScheduledTaskErrorClass.STUCK
    assert _failed_titles(db_session, owner) == [
        'Automation "Daily digest" failed: its worker stopped before the run started'
    ]


@pytest.mark.usefixtures("cleanup")
def test_admins_hear_once_of_runs_that_wait_in_the_queue(
    db_session: Session, owner: User, admin: User
) -> None:
    task = _task(db_session, owner)
    now = datetime.now(timezone.utc)

    # A short wait is no alert.
    waiting = _run(db_session, task, now - QUEUE_ALERT_AFTER + timedelta(minutes=5))
    _sweep()
    assert _queue_alerts(db_session, admin) == []

    waiting.started_at = now - QUEUE_ALERT_AFTER - timedelta(minutes=1)
    db_session.commit()
    _sweep()
    alerts = _queue_alerts(db_session, admin)
    assert len(alerts) == 1
    assert _queue_alerts(db_session, owner) == []
    alerts[0].dismissed = True
    db_session.commit()

    # Dismissed, and the queue still waits: no new alert.
    _sweep()
    alerts = _queue_alerts(db_session, admin)
    assert len(alerts) == 1 and alerts[0].dismissed

    # A worker starts a run: the alert clears, and a later stop alerts again.
    chat = create_chat_session(
        db_session,
        description=task.name,
        user_id=owner.id,
        persona_id=DEFAULT_PERSONA_ID,
    )
    mark_run_status(
        db_session=db_session,
        run_id=waiting.id,
        status=ScheduledTaskRunStatus.RUNNING,
        chat_session_id=chat.id,
        started_at=datetime.now(timezone.utc),
    )
    db_session.commit()
    _sweep()
    assert _queue_alerts(db_session, admin) == []

    _run(db_session, task, now - QUEUE_ALERT_AFTER - timedelta(minutes=1))
    _sweep()
    alerts = _queue_alerts(db_session, admin)
    assert len(alerts) == 1 and not alerts[0].dismissed


@pytest.mark.usefixtures("cleanup")
def test_a_multi_tenant_queue_wait_alerts_no_tenant_admin(
    db_session: Session, owner: User, admin: User
) -> None:
    task = _task(db_session, owner)
    _run(
        db_session,
        task,
        datetime.now(timezone.utc) - QUEUE_ALERT_AFTER - timedelta(minutes=1),
    )
    with patch("onyx.background.celery.tasks.scheduled_tasks.tasks.MULTI_TENANT", True):
        _sweep()
    assert _queue_alerts(db_session, admin) == []
