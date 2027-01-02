"""A run that fails because the model provider was down, or because the owner
reached the usage limit, says nothing about the task: it does not count toward
the pause after repeated failures."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

from onyx.agents.models import RunFailure, RunFailureKind, RunStatus
from onyx.configs.constants import NotificationType
from onyx.db.enums import (
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.models import User
from onyx.db.scheduled_task import (
    insert_run,
    mark_run_status,
    sync_chat_run__no_commit,
)
from onyx.llm.models import LLMErrorInfo
from tests.external_dependency_unit.scheduled_tasks.test_chat_runs import (  # noqa: F401
    _notifications,
    _run_with_response,
    _task,
    cleanup,
    owner,
)


def _provider_failure(error_code: str) -> RunFailure:
    return RunFailure(
        kind=RunFailureKind.LLM,
        message="The provider failed.",
        llm_error=LLMErrorInfo(
            message="The provider failed.", error_code=error_code, is_retryable=True
        ),
    )


@pytest.mark.parametrize(
    ("error_code", "error_class"),
    [
        ("RATE_LIMIT", ScheduledTaskErrorClass.PROVIDER_UNAVAILABLE),
        ("SERVICE_UNAVAILABLE", ScheduledTaskErrorClass.PROVIDER_UNAVAILABLE),
        # Sign-in and quota errors fail the same way on each try. A connection
        # error (a wrong endpoint) and a generic API error (no credits) can too.
        ("AUTH_ERROR", ScheduledTaskErrorClass.AGENT_EXCEPTION),
        ("BUDGET_EXCEEDED", ScheduledTaskErrorClass.AGENT_EXCEPTION),
        ("CONNECTION_ERROR", ScheduledTaskErrorClass.AGENT_EXCEPTION),
        ("API_ERROR", ScheduledTaskErrorClass.AGENT_EXCEPTION),
    ],
)
def test_a_provider_failure_fails_the_run_as_provider_unavailable(
    db_session: Session,
    owner: User,  # noqa: F811
    cleanup: list[int],  # noqa: ARG001, F811
    error_code: str,
    error_class: ScheduledTaskErrorClass,
) -> None:
    run, _ = _run_with_response(
        db_session,
        _task(db_session, owner),
        RunStatus.ERROR,
        failure=_provider_failure(error_code),
    )
    db_session.commit()

    assert sync_chat_run__no_commit(db_session, run) == ScheduledTaskRunStatus.FAILED
    db_session.commit()

    db_session.refresh(run)
    assert run.error_class == error_class
    assert _notifications(db_session, owner) == [NotificationType.SCHEDULED_TASK_FAILED]


def test_passing_failures_do_not_count_toward_the_pause(
    db_session: Session,
    owner: User,  # noqa: F811
    cleanup: list[int],  # noqa: ARG001, F811
) -> None:
    task = _task(db_session, owner)
    now = datetime.now(timezone.utc)
    passing = (
        ScheduledTaskErrorClass.RATE_LIMITED,
        ScheduledTaskErrorClass.PROVIDER_UNAVAILABLE,
    )
    classes = [
        ScheduledTaskErrorClass.TIMEOUT,
        *passing,
        ScheduledTaskErrorClass.TIMEOUT,
        ScheduledTaskErrorClass.TIMEOUT,
        ScheduledTaskErrorClass.TIMEOUT,
        *passing,
    ]
    runs = [
        insert_run(
            db_session=db_session,
            task_id=task.id,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        )
        for _ in classes
    ]
    for hours_ago, run in zip(range(len(runs), 0, -1), runs, strict=True):
        run.started_at = now - timedelta(hours=hours_ago)
    db_session.commit()

    for run, error_class in zip(runs, classes, strict=True):
        mark_run_status(
            db_session=db_session,
            run_id=run.id,
            status=ScheduledTaskRunStatus.FAILED,
            error_class=error_class,
        )
        db_session.commit()

    db_session.expire_all()
    # Four failures that count, then passing ones: the task stays active.
    assert task.status == ScheduledTaskStatus.ACTIVE
    assert NotificationType.SCHEDULED_TASK_PAUSED not in _notifications(
        db_session, owner
    )

    last = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    db_session.commit()
    mark_run_status(
        db_session=db_session,
        run_id=last.id,
        status=ScheduledTaskRunStatus.FAILED,
        error_class=ScheduledTaskErrorClass.AGENT_EXCEPTION,
    )
    db_session.commit()

    db_session.expire_all()
    assert task.status == ScheduledTaskStatus.PAUSED
