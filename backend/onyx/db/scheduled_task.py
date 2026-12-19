"""Database operations for scheduled tasks.

Mirrors the style of ``backend/onyx/db/persona.py`` — every function takes
``db_session: Session`` first, all queries live here (per CLAUDE.md), and
ownership / NOT_FOUND raising is consistent.

The dispatcher's hot path (``claim_due_scheduled_tasks``) is the only
function that uses ``FOR UPDATE SKIP LOCKED``. Callers MUST advance
``next_run_at`` and insert any associated run row in the same transaction
that claimed the task so concurrent beat ticks don't double-fire.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    case,
    delete,
    desc,
    exists,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.engine.cursor import CursorResult
from sqlalchemy.orm import Session, aliased, selectinload

from onyx.agents.models import RunFailure, RunFailureKind, RunStatus
from onyx.configs.constants import MessageType, NotificationType
from onyx.db.chat import get_selected_branch
from onyx.db.chat_connections import follow_up_due, unmet_needs
from onyx.db.chat_response import waiting_approval_reply_ids
from onyx.db.enums import (
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskSkipReason,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.integration_policy import list_task_link_settings
from onyx.db.models import (
    ApprovalRequest,
    ChatMessage,
    ChatSession,
    QuestionRequest,
    ScheduledTask,
    ScheduledTask__Integration,
    ScheduledTask__RemovedIntegration,
    ScheduledTaskRun,
    User,
)
from onyx.db.notification import (
    create_notification,
    dismiss_notifications_by_data_value,
)
from onyx.db.permissions import SKIP_USER_PERMISSIONS
from onyx.db.users import get_active_admin_users
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.call_credentials import signed_in
from onyx.integrations.craft import replace_task_integrations__no_commit
from onyx.scheduled_tasks.schedule import (
    EditorMode,
    compute_next_dispatch_at,
    validate_rrule,
)
from onyx.server.metrics.scheduled_task_metrics import record_run_end_after_commit
from onyx.tools.models import IntegrationLinkConfiguration
from onyx.tools.tool_implementations.question.models import ConnectTarget
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

SUMMARY_MAX_CHARS = 120
ERROR_DETAIL_MAX_CHARS = 1000


def create_scheduled_task(
    *,
    db_session: Session,
    user_id: UUID,
    name: str,
    prompt: str,
    rrule: str,
    timezone: str,
    editor_mode: EditorMode,
    status: ScheduledTaskStatus = ScheduledTaskStatus.ACTIVE,
    integrations: list[IntegrationLinkConfiguration] | None = None,
    now: datetime | None = None,
) -> ScheduledTask:
    """Insert a new ``ScheduledTask``.

    Computes the initial ``next_run_at`` if ``status`` is ACTIVE; PAUSED
    tasks store NULL.

    Raises:
        OnyxError(INVALID_INPUT): the rule is not valid or has no future
            fire.
    """
    task_id = uuid4()
    now = now or datetime.now(tz=UTC)
    try:
        rrule = validate_rrule(rrule, timezone, now)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e
    next_run_at = compute_next_dispatch_at(rrule, timezone, now, task_id)

    task = ScheduledTask(
        id=task_id,
        user_id=user_id,
        name=name,
        prompt=prompt,
        rrule=rrule,
        timezone=timezone,
        editor_mode=editor_mode,
        status=status,
        next_run_at=next_run_at if status == ScheduledTaskStatus.ACTIVE else None,
    )
    db_session.add(task)
    db_session.flush()
    user = db_session.get(User, user_id)
    if user is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "User not found")
    if integrations is not None:
        replace_task_integrations__no_commit(db_session, user, task.id, integrations)
    return task


def get_scheduled_task(
    *,
    db_session: Session,
    task_id: UUID,
    user_id: UUID,
    lock: bool = False,
) -> ScheduledTask:
    """Fetch a non-deleted task owned by ``user_id``.

    Raises ``OnyxError(NOT_FOUND)`` when the task is missing, soft-deleted,
    or belongs to a different user. Callers should never need to inspect
    ``deleted`` themselves.
    """
    return _get_live_task(
        db_session,
        select(ScheduledTask).where(
            ScheduledTask.id == task_id,
            ScheduledTask.user_id == user_id,
            ScheduledTask.deleted.is_(False),
        ),
        lock,
    )


def get_scheduled_task_of_any_owner(
    db_session: Session, task_id: UUID, lock: bool = False
) -> ScheduledTask:
    """Fetch a non-deleted task of any owner, for an admin. Raises
    ``OnyxError(NOT_FOUND)`` as ``get_scheduled_task`` does."""
    return _get_live_task(
        db_session,
        select(ScheduledTask).where(
            ScheduledTask.id == task_id, ScheduledTask.deleted.is_(False)
        ),
        lock,
    )


def _get_live_task(
    db_session: Session, query: Select[tuple[ScheduledTask]], lock: bool
) -> ScheduledTask:
    if lock:
        # Refresh a task that the session already holds, so the caller reads
        # the row that it locked.
        query = query.with_for_update(key_share=True).execution_options(
            populate_existing=True
        )
    task = db_session.scalar(query)
    if task is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Automation not found")
    return task


def list_scheduled_tasks_for_user(
    *,
    db_session: Session,
    user_id: UUID,
) -> list[ScheduledTask]:
    """Return all non-deleted tasks for a user, newest first."""
    return list(
        db_session.execute(
            select(ScheduledTask)
            .where(
                ScheduledTask.user_id == user_id,
                ScheduledTask.deleted.is_(False),
            )
            .order_by(desc(ScheduledTask.created_at))
        ).scalars()
    )


def list_scheduled_tasks_of_all_owners(db_session: Session) -> list[ScheduledTask]:
    """Return the non-deleted tasks of every owner, newest first, each with
    its owner loaded."""
    return list(
        db_session.scalars(
            select(ScheduledTask)
            .where(ScheduledTask.deleted.is_(False))
            .options(selectinload(ScheduledTask.user).options(*SKIP_USER_PERMISSIONS))
            .order_by(desc(ScheduledTask.created_at))
        )
    )


def transfer_scheduled_task__no_commit(
    db_session: Session, task: ScheduledTask, new_owner: User
) -> None:
    """Make ``new_owner`` the owner of a task that the caller locked. Runs use
    the integrations and the access of the owner of the task, so the task
    gets no access that the new owner does not have.

    The chats of the earlier runs stay with the earlier owner, so the new
    owner cannot open them, and their summaries, which quote those chats, are
    removed. Those runs count as viewed, so they show no unviewed mark to the
    new owner."""
    task.user_id = new_owner.id
    task.user = new_owner
    # A queued run would start with the access of the new owner.
    cancel_queued_runs__no_commit(
        db_session,
        task.id,
        "The automation got a new owner before the run started",
    )
    # A worker that starts or syncs a run locks the run before the task, so
    # a run that it holds is skipped, not waited for: the reads hide its
    # chat and its summary from the new owner anyway (`run_chat_access`).
    db_session.execute(
        update(ScheduledTaskRun)
        .where(
            ScheduledTaskRun.id.in_(
                select(ScheduledTaskRun.id)
                .where(ScheduledTaskRun.task_id == task.id)
                .with_for_update(skip_locked=True)
                .scalar_subquery()
            )
        )
        .values(viewed_revision=ScheduledTaskRun.version, summary=None)
        .execution_options(synchronize_session=False)
    )
    db_session.flush()


def update_scheduled_task(
    *,
    db_session: Session,
    task: ScheduledTask,
    name: str | None = None,
    prompt: str | None = None,
    rrule: str | None = None,
    timezone: str | None = None,
    editor_mode: EditorMode | None = None,
    status: ScheduledTaskStatus | None = None,
    integrations: list[IntegrationLinkConfiguration] | None = None,
    now: datetime | None = None,
) -> ScheduledTask:
    """Apply a partial update to a task that the caller read for its owner
    and locked (``get_scheduled_task(lock=True)``). New integrations are
    checked against the access of the task's owner.

    A schedule change, a pause or a resume recomputes ``next_run_at`` from ``now``. A resumed
    task whose rule has no more fires becomes COMPLETED. A COMPLETED task
    keeps its schedule and status. A pause, also of a task that is paused
    already, cancels the QUEUED runs of fires; the caller cancels the parked
    ones after the commit.

    Raises:
        OnyxError(INVALID_INPUT): the new rule is not valid or has no future
            fire, or the task is COMPLETED and the update changes its schedule or status.
    """
    new_rrule = rrule if rrule != task.rrule else None
    new_timezone = timezone if timezone != task.timezone else None
    schedule_changed = new_rrule is not None or new_timezone is not None
    status_changed = status is not None and status != task.status
    if task.status == ScheduledTaskStatus.COMPLETED and (
        schedule_changed or status_changed
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "This automation is completed: its schedule has no more runs. "
            "Create a new automation to run it on a schedule again.",
        )

    if name is not None:
        task.name = name
    if prompt is not None:
        task.prompt = prompt
    if editor_mode is not None:
        task.editor_mode = editor_mode
    if new_rrule is not None:
        task.rrule = new_rrule
    if new_timezone is not None:
        task.timezone = new_timezone
    if status is not None:
        task.status = status

    now = now or datetime.now(tz=UTC)
    if schedule_changed:
        try:
            task.rrule = validate_rrule(task.rrule, task.timezone, now)
        except ValueError as e:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e
    if schedule_changed or status_changed:
        next_run_at = compute_next_dispatch_at(task.rrule, task.timezone, now, task.id)
        if task.status == ScheduledTaskStatus.ACTIVE and next_run_at is None:
            task.status = ScheduledTaskStatus.COMPLETED
        task.next_run_at = (
            next_run_at if task.status == ScheduledTaskStatus.ACTIVE else None
        )

    if (
        status == ScheduledTaskStatus.PAUSED
        and task.status == ScheduledTaskStatus.PAUSED
    ):
        cancel_queued_runs__no_commit(
            db_session,
            task.id,
            "The automation was paused before the run started",
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        )

    if integrations is not None:
        before = list_task_link_settings(db_session, task.id)
        replace_task_integrations__no_commit(
            db_session, task.user, task.id, integrations
        )
        db_session.flush()
        # A change of the integrations changes the task too, so an approval
        # of the task from before the change no longer applies.
        if list_task_link_settings(db_session, task.id) != before:
            task.updated_at = func.now()
    db_session.flush()
    return task


def soft_delete_scheduled_task(
    *,
    db_session: Session,
    task_id: UUID,
    user_id: UUID,
) -> None:
    """Mark a task as deleted and cancel its QUEUED runs. Idempotent for the
    owner; raises ``OnyxError(NOT_FOUND)`` when no task of ``user_id`` has
    this id. The caller stops the runs in flight after the commit.

    The row + its runs are retained so users can still open past runs from
    the task's run history; the dispatcher excludes deleted tasks from its
    claim query.
    """
    # The task row lock serializes the delete with a fire and with the
    # start of a run (executor._start_run).
    task = db_session.execute(
        select(ScheduledTask)
        .where(
            ScheduledTask.id == task_id,
            ScheduledTask.user_id == user_id,
        )
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if task is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Automation not found")
    if task.deleted:
        return
    task.deleted = True
    task.next_run_at = None
    cancel_queued_runs__no_commit(
        db_session, task_id, "The automation was deleted before the run started"
    )
    db_session.execute(
        delete(ScheduledTask__RemovedIntegration).where(
            ScheduledTask__RemovedIntegration.scheduled_task_id == task_id
        )
    )
    db_session.flush()


def pause_scheduled_task__no_commit(db_session: Session, task_id: UUID) -> bool:
    """Pause an active task that cannot run, so it stops firing. A completed
    task stays completed. Returns whether the task was paused.

    A caller that holds a run row lock can get here (a failure that is the
    fifth in a row). A fire, a pause or a start that holds the task can wait
    for a run row (`task-lock-first`), so this does not wait for the task: a
    task that another transaction holds is not paused. The next failure
    checks again."""
    result = cast(
        CursorResult[Any],
        db_session.execute(
            update(ScheduledTask)
            .where(
                ScheduledTask.id.in_(
                    select(ScheduledTask.id)
                    .where(ScheduledTask.id == task_id)
                    .with_for_update(key_share=True, skip_locked=True)
                    .scalar_subquery()
                ),
                ScheduledTask.status == ScheduledTaskStatus.ACTIVE,
                ScheduledTask.deleted.is_(False),
            )
            .values(status=ScheduledTaskStatus.PAUSED, next_run_at=None)
            .execution_options(synchronize_session="fetch")
        ),
    )
    return result.rowcount > 0


def lock_task_of_run(db_session: Session, run_id: UUID) -> ScheduledTask:
    """Lock and read the task of a run. A pause, a delete and a fire lock
    the task first too, so they see each other's changes.

    Raises ``OnyxError(NOT_FOUND)`` if the run does not exist."""
    task = db_session.scalar(
        select(ScheduledTask)
        .join(ScheduledTaskRun, ScheduledTaskRun.task_id == ScheduledTask.id)
        .where(ScheduledTaskRun.id == run_id)
        .with_for_update(of=ScheduledTask, key_share=True)
        .execution_options(populate_existing=True)
    )
    if task is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Automation run not found")
    return task


def cancel_queued_runs__no_commit(
    db_session: Session,
    task_id: UUID,
    error_detail: str,
    *,
    trigger_source: ScheduledTaskTriggerSource | None = None,
) -> list[ScheduledTaskRun]:
    """Cancel the QUEUED runs of a task (only those of ``trigger_source``
    when it is given). The executor then does not start them. The caller
    holds the task row lock."""
    stmt = select(ScheduledTaskRun.id).where(
        ScheduledTaskRun.task_id == task_id,
        ScheduledTaskRun.status == ScheduledTaskRunStatus.QUEUED,
    )
    if trigger_source is not None:
        stmt = stmt.where(ScheduledTaskRun.trigger_source == trigger_source)
    return [
        mark_run_status(
            db_session=db_session,
            run_id=run_id,
            status=ScheduledTaskRunStatus.CANCELLED,
            error_class=ScheduledTaskErrorClass.USER_CANCELLED,
            error_detail=error_detail,
        )
        for run_id in db_session.scalars(stmt.with_for_update()).all()
    ]


def claim_due_scheduled_tasks(
    *,
    db_session: Session,
    now: datetime,
    batch_size: int,
) -> list[ScheduledTask]:
    """Atomically claim up to ``batch_size`` due tasks for dispatch.

    Implementation: ``SELECT FOR UPDATE SKIP LOCKED`` on
    ``scheduled_task`` filtered by ``status='active' AND deleted=false AND
    next_run_at IS NOT NULL AND next_run_at <= now``.

    The caller MUST, in the same transaction that called this function:
      1. Insert any run row(s) the dispatch logic produces.
      2. Call ``advance_next_run_at`` on each returned task.
      3. Commit.

    Otherwise, releasing the row locks before advancing will allow a
    concurrent beat tick to claim the same rows and double-fire.

    Args:
        db_session: An open SQLAlchemy session (must be a transactional
            session, not autocommit).
        now: Wall-clock time used for the ``next_run_at <= now`` comparison.
            Always pass ``datetime.now(tz=UTC)`` from the caller —
            having the parameter explicit makes tests trivial.
        batch_size: Maximum number of tasks to claim in one tick.

    Returns:
        The claimed task rows, oldest-due first.
    """
    if batch_size <= 0:
        return []
    stmt = (
        select(ScheduledTask)
        .where(
            ScheduledTask.status == ScheduledTaskStatus.ACTIVE,
            ScheduledTask.deleted.is_(False),
            ScheduledTask.next_run_at.is_not(None),
            ScheduledTask.next_run_at <= now,
        )
        .order_by(ScheduledTask.next_run_at)
        .limit(batch_size)
        .with_for_update(key_share=True, skip_locked=True)
    )
    return list(db_session.execute(stmt).scalars())


def advance_next_run_at(
    *,
    db_session: Session,
    task: ScheduledTask,
    now: datetime,
) -> datetime | None:
    """Recompute ``task.next_run_at`` from ``now`` and persist. A rule with no
    more fires makes the task COMPLETED.

    Returns the new ``next_run_at`` (UTC), or None for a completed task.
    """
    next_run_at = compute_next_dispatch_at(
        task.rrule,
        task.timezone,
        now,
        task.id,
        handled_dispatch_at=task.next_run_at,
    )
    task.next_run_at = next_run_at
    if next_run_at is None:
        task.status = ScheduledTaskStatus.COMPLETED
    db_session.flush()
    return next_run_at


def has_in_flight_run_for_task(
    *,
    db_session: Session,
    task_id: UUID,
) -> bool:
    """Return True if ``task_id`` has a run currently QUEUED or RUNNING.

    The dispatcher writes a ``skipped`` run row for a fire while a prior run
    is in flight, and run-now refuses to start a second run.
    """
    stmt = (
        select(literal(1))
        .where(
            ScheduledTaskRun.task_id == task_id,
            ScheduledTaskRun.status.in_(
                (
                    ScheduledTaskRunStatus.QUEUED,
                    ScheduledTaskRunStatus.RUNNING,
                )
            ),
        )
        .limit(1)
    )
    return db_session.execute(stmt).first() is not None


def insert_run(
    *,
    db_session: Session,
    task_id: UUID,
    trigger_source: ScheduledTaskTriggerSource,
    status: ScheduledTaskRunStatus = ScheduledTaskRunStatus.QUEUED,
    skip_reason: ScheduledTaskSkipReason | None = None,
) -> ScheduledTaskRun:
    """Insert a new run row. Returns the persisted row (with id)."""
    started_at = datetime.now(tz=UTC)
    run = ScheduledTaskRun(
        task_id=task_id,
        status=status,
        trigger_source=trigger_source,
        skip_reason=skip_reason,
        started_at=started_at,
        # Skipped rows are terminal on insert — populate finished_at so the
        # UI doesn't have to special-case them.
        finished_at=(started_at if status == ScheduledTaskRunStatus.SKIPPED else None),
    )
    db_session.add(run)
    db_session.flush()
    if status.is_terminal():
        record_run_end_after_commit(db_session, run, None, get_current_tenant_id())
    return run


def mark_run_status(
    *,
    db_session: Session,
    run_id: UUID,
    status: ScheduledTaskRunStatus,
    chat_session_id: UUID | None = None,
    skip_reason: ScheduledTaskSkipReason | None = None,
    error_class: ScheduledTaskErrorClass | None = None,
    error_detail: str | None = None,
    missing_integration_ids: list[int] | None = None,
    summary: str | None = None,
    started_at: datetime | None = None,
    clear_chat_session: bool = False,
    clear_error_detail: bool = False,
) -> ScheduledTaskRun:
    """Update a run row's status + optional fields.

    A ``None`` field keeps the stored value. ``clear_error_detail`` writes
    ``error_detail`` as given, ``None`` included.

    A QUEUED run's ``started_at`` is its queue clock; the move to RUNNING
    passes ``started_at`` so it becomes the real start.

    Terminal statuses get ``finished_at = now()``. A move into a status
    with results (``has_results``) advances ``version``.
    """
    run = db_session.execute(
        select(ScheduledTaskRun)
        .where(ScheduledTaskRun.id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if run is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Automation run not found")
    prior_status = run.status
    newly_failed = (
        status == ScheduledTaskRunStatus.FAILED
        and run.status != ScheduledTaskRunStatus.FAILED
    )
    if status.has_results() and run.status != status:
        run.version += 1
    if (
        run.status == ScheduledTaskRunStatus.AWAITING_APPROVAL
        and status != ScheduledTaskRunStatus.AWAITING_APPROVAL
    ):
        for notif_type in (
            NotificationType.SCHEDULED_TASK_AWAITING_APPROVAL,
            NotificationType.SCHEDULED_TASK_NEEDS_SIGN_IN,
        ):
            dismiss_notifications_by_data_value(
                notif_type, "run_id", str(run.id), db_session
            )
    run.status = status
    if clear_chat_session:
        run.chat_session_id = None
    elif chat_session_id is not None:
        run.chat_session_id = chat_session_id
    if skip_reason is not None:
        run.skip_reason = skip_reason
    if error_class is not None:
        run.error_class = error_class
    if clear_error_detail or error_detail is not None:
        run.error_detail = error_detail
    if missing_integration_ids is not None:
        run.missing_integration_ids = missing_integration_ids
    if summary is not None:
        run.summary = summary
    if started_at is not None:
        run.started_at = started_at
    if status.is_terminal():
        run.finished_at = datetime.now(tz=UTC)
    db_session.flush()
    if status.is_terminal() and not prior_status.is_terminal():
        record_run_end_after_commit(
            db_session, run, prior_status, get_current_tenant_id()
        )
    if newly_failed:
        _pause_after_failures__no_commit(db_session, run)
    return run


FAILED_RUNS_BEFORE_PAUSE = 5

# Failures that say nothing about the task: no worker ran the run (a dropped
# run), the usage limit of the owner, or a model provider that was down. They
# do not count toward the pause.
_PASSING_ERROR_CLASSES = (
    ScheduledTaskErrorClass.NO_WORKER,
    ScheduledTaskErrorClass.WORKER_STOPPED,
    ScheduledTaskErrorClass.STUCK,
    ScheduledTaskErrorClass.RATE_LIMITED,
    ScheduledTaskErrorClass.PROVIDER_UNAVAILABLE,
)


def _pause_after_failures__no_commit(
    db_session: Session, run: ScheduledTaskRun
) -> None:
    """Pause an active task whose last ``FAILED_RUNS_BEFORE_PAUSE`` runs all
    failed, and tell the owner. A skipped fire is not a run, and a run that
    failed with a passing error does not count."""
    task = run.task
    if (
        task.status != ScheduledTaskStatus.ACTIVE
        or task.deleted
        or run.error_class in _PASSING_ERROR_CLASSES
    ):
        return
    statuses = db_session.scalars(
        select(ScheduledTaskRun.status)
        .where(
            ScheduledTaskRun.task_id == task.id,
            ScheduledTaskRun.status != ScheduledTaskRunStatus.SKIPPED,
            or_(
                ScheduledTaskRun.error_class.is_(None),
                ScheduledTaskRun.error_class.not_in(_PASSING_ERROR_CLASSES),
            ),
        )
        .order_by(desc(ScheduledTaskRun.started_at), desc(ScheduledTaskRun.id))
        .limit(FAILED_RUNS_BEFORE_PAUSE)
    ).all()
    if (
        len(statuses) == FAILED_RUNS_BEFORE_PAUSE
        and all(status == ScheduledTaskRunStatus.FAILED for status in statuses)
        and pause_scheduled_task__no_commit(db_session, task.id)
    ):
        notify_run_owner__no_commit(
            db_session, run, NotificationType.SCHEDULED_TASK_PAUSED
        )


def fail_queued_run__no_commit(
    *, db_session: Session, run_id: UUID, error_detail: str
) -> ScheduledTaskRun | None:
    """Fail a run that is still QUEUED, under its row lock. None: the run
    already left the queue, so an executor owns it."""
    status = db_session.execute(
        select(ScheduledTaskRun.status)
        .where(ScheduledTaskRun.id == run_id)
        .with_for_update()
    ).scalar_one_or_none()
    if status != ScheduledTaskRunStatus.QUEUED:
        return None
    return mark_run_status(
        db_session=db_session,
        run_id=run_id,
        status=ScheduledTaskRunStatus.FAILED,
        error_class=ScheduledTaskErrorClass.AGENT_EXCEPTION,
        error_detail=error_detail,
    )


def get_run(
    *,
    db_session: Session,
    run_id: UUID,
    for_update: bool = False,
) -> ScheduledTaskRun:
    """Fetch a single run by id. ``for_update`` locks the row until commit.

    Returns the run row. Ownership checks are the caller's responsibility —
    ``list_runs_for_task`` covers the user-scoped case.

    Raises ``OnyxError(NOT_FOUND)`` if the run does not exist.
    """
    stmt = select(ScheduledTaskRun).where(ScheduledTaskRun.id == run_id)
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    run = db_session.execute(stmt).scalar_one_or_none()
    if run is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Automation run not found")
    return run


def _unviewed_by_task_owner() -> ColumnElement[bool]:
    """A run with results that the task owner has not viewed. A run whose
    chat the owner does not own (a chat of an earlier owner of the task, or a
    deleted chat) has none to view, also when it ends after the transfer."""
    owner = aliased(ScheduledTask)
    return and_(
        func.coalesce(ScheduledTaskRun.viewed_revision, 0) < ScheduledTaskRun.version,
        or_(
            ScheduledTaskRun.chat_session_id.is_(None),
            exists()
            .where(
                ChatSession.id == ScheduledTaskRun.chat_session_id,
                ChatSession.user_id
                == select(owner.user_id)
                .where(owner.id == ScheduledTaskRun.task_id)
                .correlate(ScheduledTaskRun)
                .scalar_subquery(),
            )
            .correlate(ScheduledTaskRun),
        ),
    )


def run_chat_access(
    db_session: Session, runs: Collection[ScheduledTaskRun], viewer_id: UUID | None
) -> dict[UUID, bool]:
    """For each run chat that exists, whether ``viewer_id`` owns it (the
    owner of the run's task when ``viewer_id`` is None). A transfer leaves
    the chats of the earlier runs with the earlier owner. Compare with the
    viewer, not the task: a transfer can commit between the read of the
    tasks and the read of their runs."""
    chat_ids = {run.chat_session_id for run in runs if run.chat_session_id}
    if not chat_ids:
        return {}
    rows = db_session.execute(
        select(ChatSession.id, ChatSession.user_id, ScheduledTask.user_id)
        .join(ScheduledTaskRun, ScheduledTaskRun.chat_session_id == ChatSession.id)
        .join(ScheduledTask, ScheduledTask.id == ScheduledTaskRun.task_id)
        .where(ChatSession.id.in_(chat_ids))
    ).tuples()
    return {
        chat_id: chat_user_id == (viewer_id or task_user_id)
        for chat_id, chat_user_id, task_user_id in rows
    }


def list_runs_for_task(
    *,
    db_session: Session,
    task_id: UUID,
    user_id: UUID,
    cursor: tuple[datetime, UUID] | None = None,
    limit: int = 50,
    unviewed_only: bool = False,
) -> list[ScheduledTaskRun]:
    """List runs for a task, newest first, keyset-paginated.

    ``cursor`` is the ``(started_at, id)`` of the last row of the previous
    page. The ``id`` breaks ties between runs with the same ``started_at``.

    Raises:
        OnyxError(NOT_FOUND): the task does not exist or is not owned by
            this user. (We do this check rather than returning [] so the UI
            can distinguish "no runs yet" from "wrong user / deleted task".)
    """
    get_scheduled_task(db_session=db_session, task_id=task_id, user_id=user_id)

    conditions = [ScheduledTaskRun.task_id == task_id]
    if cursor is not None:
        cursor_started_at, cursor_id = cursor
        conditions.append(
            or_(
                ScheduledTaskRun.started_at < cursor_started_at,
                and_(
                    ScheduledTaskRun.started_at == cursor_started_at,
                    ScheduledTaskRun.id < cursor_id,
                ),
            )
        )
    if unviewed_only:
        conditions.append(_unviewed_by_task_owner())

    stmt = (
        select(ScheduledTaskRun)
        .where(and_(*conditions))
        .order_by(desc(ScheduledTaskRun.started_at), desc(ScheduledTaskRun.id))
        .limit(limit)
    )
    return list(db_session.execute(stmt).scalars())


def latest_runs_for_tasks(
    db_session: Session, task_ids: list[UUID]
) -> dict[UUID, ScheduledTaskRun]:
    """The newest run of each task, in one query. Callers check ownership."""
    if not task_ids:
        return {}
    stmt = (
        select(ScheduledTaskRun)
        .where(ScheduledTaskRun.task_id.in_(task_ids))
        .distinct(ScheduledTaskRun.task_id)
        .order_by(
            ScheduledTaskRun.task_id,
            desc(ScheduledTaskRun.started_at),
            desc(ScheduledTaskRun.id),
        )
    )
    return {run.task_id: run for run in db_session.execute(stmt).scalars()}


def unread_run_counts_for_user(
    *,
    db_session: Session,
    user_id: UUID,
) -> dict[UUID, int]:
    """Count runs with unviewed results per non-deleted task of ``user_id``."""
    rows = db_session.execute(
        select(ScheduledTaskRun.task_id, func.count())
        .join(ScheduledTask, ScheduledTaskRun.task_id == ScheduledTask.id)
        .where(
            ScheduledTask.user_id == user_id,
            ScheduledTask.deleted.is_(False),
            _unviewed_by_task_owner(),
        )
        .group_by(ScheduledTaskRun.task_id)
    ).tuples()
    return dict(rows.all())


def mark_runs_viewed(
    *,
    db_session: Session,
    task_id: UUID,
    user_id: UUID,
    revisions: dict[UUID, int],
) -> list[ScheduledTaskRun]:
    """Acknowledge only supplied revisions; newer results stay unread.

    Raises ``OnyxError(NOT_FOUND)`` for a task the user cannot see and
    ``ValueError`` when a revision is newer than the run's current version.
    """
    get_scheduled_task(db_session=db_session, task_id=task_id, user_id=user_id)
    if not revisions:
        return []
    # Lock before validating so the complete request succeeds or fails together.
    rows = db_session.execute(
        select(ScheduledTaskRun.id, ScheduledTaskRun.version)
        .where(
            ScheduledTaskRun.task_id == task_id,
            ScheduledTaskRun.id.in_(revisions),
        )
        .order_by(ScheduledTaskRun.id)
        .with_for_update()
    ).all()
    if any(revisions[run_id] > version for run_id, version in rows):
        raise ValueError("Run revision is newer than the current run")
    if not rows:
        return []
    viewed = case(revisions, value=ScheduledTaskRun.id)
    return list(
        db_session.scalars(
            update(ScheduledTaskRun)
            .where(ScheduledTaskRun.id.in_([run_id for run_id, _ in rows]))
            .values(
                viewed_revision=func.greatest(ScheduledTaskRun.viewed_revision, viewed)
            )
            .returning(ScheduledTaskRun)
            .execution_options(populate_existing=True, synchronize_session=False)
        )
    )


def find_stuck_runs(
    *,
    db_session: Session,
    queued_older_than: timedelta,
    now: datetime | None = None,
) -> list[ScheduledTaskRun]:
    """QUEUED runs older than ``queued_older_than``: the worker died between
    dispatch and pick-up, or the message expired. Locked, so a dispatch tick
    cannot requeue a run between this read and its failure; a run that a tick
    holds is left for the next sweep."""
    cutoff = (now or datetime.now(tz=UTC)) - queued_older_than
    return list(
        db_session.scalars(
            select(ScheduledTaskRun)
            .where(
                ScheduledTaskRun.status == ScheduledTaskRunStatus.QUEUED,
                ScheduledTaskRun.started_at < cutoff,
            )
            .with_for_update(skip_locked=True)
        )
    )


def oldest_queued_run_started_at(db_session: Session) -> datetime | None:
    return db_session.scalar(
        select(func.min(ScheduledTaskRun.started_at)).where(
            ScheduledTaskRun.status == ScheduledTaskRunStatus.QUEUED
        )
    )


def list_chat_runs_in_flight(
    *,
    db_session: Session,
    task_id: UUID | None = None,
    status: ScheduledTaskRunStatus | None = None,
    trigger_source: ScheduledTaskTriggerSource | None = None,
    parked_before: datetime | None = None,
) -> list[ScheduledTaskRun]:
    """Runs whose chat response has not ended. With ``parked_before``, only
    runs that started and made their latest approval request before it."""
    stmt = select(ScheduledTaskRun).where(
        ScheduledTaskRun.chat_session_id.is_not(None),
        ScheduledTaskRun.status.in_(_CHAT_IN_FLIGHT),
    )
    if task_id is not None:
        stmt = stmt.where(ScheduledTaskRun.task_id == task_id)
    if status is not None:
        stmt = stmt.where(ScheduledTaskRun.status == status)
    if trigger_source is not None:
        stmt = stmt.where(ScheduledTaskRun.trigger_source == trigger_source)
    if parked_before is not None:
        stmt = stmt.where(
            ScheduledTaskRun.started_at < parked_before,
            ~exists().where(
                ApprovalRequest.chat_session_id == ScheduledTaskRun.chat_session_id,
                ApprovalRequest.created_at >= parked_before,
            ),
        )
    return list(db_session.scalars(stmt))


def list_parked_runs_of_stopped_tasks(
    db_session: Session, *, deleted: bool
) -> list[ScheduledTaskRun]:
    """AWAITING_APPROVAL runs of deleted tasks, or (``deleted=False``) the
    AWAITING_APPROVAL fires of paused tasks. A pause or a delete cancels
    these runs; one that it missed stays here. Locks the tasks until the
    commit, so a Resume waits for the caller; a task that another
    transaction holds is left for the next sweep."""
    stmt = (
        select(ScheduledTaskRun)
        .join(ScheduledTask, ScheduledTask.id == ScheduledTaskRun.task_id)
        .where(
            ScheduledTaskRun.chat_session_id.is_not(None),
            ScheduledTaskRun.status == ScheduledTaskRunStatus.AWAITING_APPROVAL,
        )
    )
    if deleted:
        stmt = stmt.where(ScheduledTask.deleted.is_(True))
    else:
        stmt = stmt.where(
            ScheduledTask.deleted.is_(False),
            ScheduledTask.status == ScheduledTaskStatus.PAUSED,
            ScheduledTaskRun.trigger_source == ScheduledTaskTriggerSource.SCHEDULED,
        )
    return list(
        db_session.scalars(
            stmt.with_for_update(of=ScheduledTask, key_share=True, skip_locked=True)
        )
    )


_CHAT_IN_FLIGHT = (
    ScheduledTaskRunStatus.RUNNING,
    ScheduledTaskRunStatus.AWAITING_APPROVAL,
)

_RUN_STATUS_BY_RESPONSE_STATUS = {
    RunStatus.RUNNING: ScheduledTaskRunStatus.RUNNING,
    RunStatus.SUSPENDED: ScheduledTaskRunStatus.AWAITING_APPROVAL,
    RunStatus.COMPLETE: ScheduledTaskRunStatus.SUCCEEDED,
    RunStatus.LIMIT: ScheduledTaskRunStatus.SUCCEEDED,
    RunStatus.CANCELLED: ScheduledTaskRunStatus.CANCELLED,
    RunStatus.ERROR: ScheduledTaskRunStatus.FAILED,
}

_NOTIFICATION_BY_RUN_STATUS = {
    ScheduledTaskRunStatus.FAILED: NotificationType.SCHEDULED_TASK_FAILED,
    ScheduledTaskRunStatus.AWAITING_APPROVAL: (
        NotificationType.SCHEDULED_TASK_AWAITING_APPROVAL
    ),
}


def missing_chat_session_ids(
    db_session: Session, chat_session_ids: Collection[UUID]
) -> set[UUID]:
    """The ids with no chat session row: chats that were hard-deleted."""
    if not chat_session_ids:
        return set()
    present = set(
        db_session.scalars(
            select(ChatSession.id).where(ChatSession.id.in_(chat_session_ids))
        )
    )
    return set(chat_session_ids) - present


def drop_run_without_response(db_session: Session, run_id: UUID) -> None:
    """Drop a started run that made no chat response (``worker_stopped``).
    The caller saw the run in an unlocked read. Under the row lock, a run
    that ended or made its response since then keeps its outcome, because a
    drop does not count toward the pause."""
    run = get_run(db_session=db_session, run_id=run_id, for_update=True)
    if run.status.is_terminal() or (
        run.chat_session_id is not None
        and get_run_response(db_session, run.chat_session_id) is not None
    ):
        return
    mark_run_status(
        db_session=db_session,
        run_id=run_id,
        status=ScheduledTaskRunStatus.FAILED,
        error_class=ScheduledTaskErrorClass.WORKER_STOPPED,
        error_detail="no chat response",
    )


def get_run_response(db_session: Session, chat_session_id: UUID) -> ChatMessage | None:
    """The run's latest response: the response to the task prompt, or a
    hidden follow-up of it, such as the turn that a Connect answer on the
    run's connect card starts. Follow-up messages of the owner come after
    the prompt's response and are not the run's."""
    question = aliased(ChatMessage)
    responses = (
        select(ChatMessage)
        .join(question, question.id == ChatMessage.parent_message_id)
        .where(
            ChatMessage.chat_session_id == chat_session_id,
            ChatMessage.message_type == MessageType.ASSISTANT,
            ChatMessage.response_status.is_not(None),
        )
    )
    first = responses.with_only_columns(func.min(ChatMessage.id)).scalar_subquery()
    return db_session.scalar(
        responses.where(
            or_(
                ChatMessage.id == first,
                question.message_type == MessageType.AGENT_RESULTS,
            )
        )
        .order_by(ChatMessage.id.desc())
        .limit(1)
        # The response changes in other sessions; never decide on a stale copy.
        .execution_options(populate_existing=True)
    )


def clip_summary(text: str) -> str:
    if len(text) <= SUMMARY_MAX_CHARS:
        return text
    clipped = text[:SUMMARY_MAX_CHARS]
    last_space = clipped.rfind(" ")
    if last_space > SUMMARY_MAX_CHARS // 2:
        clipped = clipped[:last_space]
    return clipped.rstrip() + "…"


def record_removed_task_integration__no_commit(
    db_session: Session, integration_id: int, name: str
) -> None:
    """Record a deleted integration on each live task that uses it, and tell
    each owner. The record has no foreign key, so a delete locks no task row
    and cannot deadlock with a task save."""
    for task in db_session.scalars(
        select(ScheduledTask)
        .join(ScheduledTask__Integration)
        .where(
            ScheduledTask__Integration.integration_id == integration_id,
            ScheduledTask.deleted.is_(False),
        )
    ):
        db_session.add(
            ScheduledTask__RemovedIntegration(
                scheduled_task_id=task.id, integration_name=name
            )
        )
        try:
            with db_session.begin_nested():
                create_notification(
                    user_id=task.user_id,
                    notif_type=NotificationType.SCHEDULED_TASK_INTEGRATION_REMOVED,
                    db_session=db_session,
                    title=(
                        f'{name} was removed, so automation "{task.name}" '
                        "no longer uses it"
                    ),
                    additional_data={
                        "task_id": str(task.id),
                        "integration_id": integration_id,
                        "link": f"/app/automations/{task.id}",
                    },
                    autocommit=False,
                )
        except Exception:
            logger.exception(
                "Failed to create scheduled-task notification (task=%s)", task.id
            )


def notify_run_owner__no_commit(
    db_session: Session, run: ScheduledTaskRun, notif_type: NotificationType
) -> None:
    """Best effort: a notification error must not undo the status change."""
    task = run.task
    title = f'Automation "{task.name}" ' + {
        NotificationType.SCHEDULED_TASK_FAILED: "failed",
        NotificationType.SCHEDULED_TASK_NEEDS_SIGN_IN: "needs an integration",
        NotificationType.SCHEDULED_TASK_PAUSED: (
            f"is paused: its last {FAILED_RUNS_BEFORE_PAUSE} runs failed"
        ),
    }.get(notif_type, "needs approval")
    try:
        with db_session.begin_nested():
            notification = create_notification(
                user_id=task.user_id,
                notif_type=notif_type,
                db_session=db_session,
                title=title,
                additional_data={
                    "task_id": str(task.id),
                    "run_id": str(run.id),
                    "chat_session_id": (
                        str(run.chat_session_id) if run.chat_session_id else None
                    ),
                    # A run that failed before its chat opens its task.
                    "link": (
                        f"/app?chatId={run.chat_session_id}&scheduledTask={task.id}"
                        if run.chat_session_id
                        else f"/app/automations/{task.id}"
                    ),
                },
                autocommit=False,
            )
            # The notification of an earlier approval wait of the same run
            # was dismissed when that wait ended; show it again.
            if notification.dismissed:
                notification.dismissed = False
                notification.last_shown = func.now()
    except Exception:
        logger.exception(
            "Failed to create scheduled-task notification (task=%s run=%s)",
            task.id,
            run.id,
        )


# The model provider errors that pass: a rate limit or an outage (HTTP 503).
# Sign-in, quota, request and configuration errors fail the same way on each
# try. A connection error (a wrong endpoint too) and a generic API error (an
# HTTP 402 for no credits too) can also persist, so they count toward the
# pause. The LLM layer retries the passing errors before the first streamed
# chunk; a run that still fails with one is `provider_unavailable`.
_PASSING_LLM_ERROR_CODES = frozenset({"RATE_LIMIT", "SERVICE_UNAVAILABLE"})


def provider_unavailable(failure: RunFailure | None) -> bool:
    return (
        failure is not None
        and failure.llm_error is not None
        and failure.llm_error.error_code in _PASSING_LLM_ERROR_CODES
    )


ADMIN_AUTOMATIONS_LINK = "/admin/automations"


def notify_admins_of_owner_cannot_chat__no_commit(
    db_session: Session, task: ScheduledTask
) -> None:
    """Tell each admin that a task paused because its owner can no longer
    chat, so an admin can transfer it. Best effort, as
    ``notify_run_owner__no_commit``."""
    title = (
        f'Automation "{task.name}" is paused: its owner '
        f"{task.user.email} can no longer chat"
    )
    try:
        with db_session.begin_nested():
            for admin in get_active_admin_users(db_session):
                notification = create_notification(
                    user_id=admin.id,
                    notif_type=NotificationType.SCHEDULED_TASK_OWNER_CANNOT_CHAT,
                    db_session=db_session,
                    title=title,
                    additional_data={
                        "task_id": str(task.id),
                        "link": ADMIN_AUTOMATIONS_LINK,
                    },
                    autocommit=False,
                )
                # An alert of an earlier pause can name an earlier owner or
                # task name.
                notification.title = title
                # Each pause is a new problem, so a dismissed alert of an
                # earlier pause shows again.
                if notification.dismissed:
                    notification.dismissed = False
                    notification.last_shown = func.now()
    except Exception:
        logger.exception(
            "Failed to create scheduled-task notification (task=%s)", task.id
        )


def hand_over_tasks_of_deleted_user__no_commit(
    db_session: Session, user_to_delete: User, new_owner_id: UUID
) -> None:
    """Before a user is deleted, pause each live task of the user and make
    ``new_owner_id`` (the admin who deletes the user) its owner, with a
    notification. The task row cascades with its owner otherwise."""
    new_owner = db_session.get(User, new_owner_id)
    if new_owner is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "User not found")
    tasks = db_session.scalars(
        select(ScheduledTask)
        .where(
            ScheduledTask.user_id == user_to_delete.id,
            ScheduledTask.deleted.is_(False),
        )
        .order_by(ScheduledTask.id)
        .with_for_update()
    ).all()
    for task in tasks:
        paused = pause_scheduled_task__no_commit(db_session, task.id)
        transfer_scheduled_task__no_commit(db_session, task, new_owner)
        notify_new_owner__no_commit(
            db_session,
            task,
            f'Automation "{task.name}" of deleted user {user_to_delete.email} '
            "is now yours." + (" It is paused." if paused else ""),
        )


def notify_new_owner__no_commit(
    db_session: Session, task: ScheduledTask, title: str | None = None
) -> None:
    """Tell the new owner of a transferred task about it. Best effort."""
    title = title or f'Automation "{task.name}" is now yours'
    try:
        with db_session.begin_nested():
            notification = create_notification(
                user_id=task.user_id,
                notif_type=NotificationType.SCHEDULED_TASK_TRANSFERRED,
                db_session=db_session,
                title=title,
                additional_data={
                    "task_id": str(task.id),
                    "link": f"/app/automations/{task.id}",
                },
                autocommit=False,
            )
            # The notification of an earlier transfer can name an earlier
            # task name.
            notification.title = title
            if notification.dismissed:
                notification.dismissed = False
                notification.last_shown = func.now()
    except Exception:
        logger.exception(
            "Failed to create scheduled-task notification (task=%s)", task.id
        )


def sync_chat_run__no_commit(
    db_session: Session, run: ScheduledTaskRun
) -> ScheduledTaskRunStatus | None:
    """Give an in-flight run the status of its chat response, and notify the
    owner when it fails or waits for approval. The response is the source of
    truth; this converges whenever and however often it runs. A response
    that ends while an app that the task needs is not connected (a needed
    card that is open or answered Not now, and its sign-in does not work for
    the owner: `signed_in`) fails the run, which records those integrations
    (`missing_integration_ids`). A run stays in flight
    while a Connect answer starts its chat's follow-up turn.
    Returns the new status, or None when nothing changed."""
    # Lock and refresh the run first: the executor or another tick may have
    # moved it since the caller read it.
    run = get_run(db_session=db_session, run_id=run.id, for_update=True)
    if (
        run.chat_session_id is None
        or run.status not in _CHAT_IN_FLIGHT
        or (response := get_run_response(db_session, run.chat_session_id)) is None
        or response.response_status is None
    ):
        return None
    if (
        response.response_status.is_terminal
        and _answered_recently(db_session, run.chat_session_id)
        and (selected := get_selected_branch(db_session, run.chat_session_id)[0])
        is not None
        and selected.response_status is not None
        and selected.response_status.is_terminal
        and follow_up_due(db_session, selected.id)
    ):
        # A Connect answer starts the chat's follow-up turn under the chat's
        # selected response, also after the owner's own turns; it becomes
        # the run's response. A follow-up that never starts (for example
        # over the usage limit) lets the run end after the grace.
        return None
    failure = response.response_failure
    timed_out = failure is not None and failure.kind is RunFailureKind.DEADLINE
    status = (
        ScheduledTaskRunStatus.FAILED
        if timed_out
        else _RUN_STATUS_BY_RESPONSE_STATUS[response.response_status]
    )
    needed: list[ConnectTarget] = []
    if status == ScheduledTaskRunStatus.SUCCEEDED and (
        needed := [
            target
            for target in unmet_needs(db_session, run.chat_session_id)
            if not signed_in(target.integration_id, run.task.user, db_session)
        ]
    ):
        status = ScheduledTaskRunStatus.FAILED
    elif (
        status == ScheduledTaskRunStatus.AWAITING_APPROVAL
        and response.id
        not in waiting_approval_reply_ids(db_session, run.chat_session_id)
        and _answered_recently(db_session, run.chat_session_id)
    ):
        # Nothing waits for the owner: an answer resumed the response, and its
        # continuation has not started yet. A continuation that never starts
        # (for example over the usage limit) parks the run after the grace, so
        # the next fire and the approval expiry still end it.
        return None
    if status == run.status:
        return None
    mark_run_status(
        db_session=db_session,
        run_id=run.id,
        status=status,
        summary=(
            clip_summary(response.message.strip())
            if status == ScheduledTaskRunStatus.SUCCEEDED and response.message
            else None
        ),
        error_class=(
            ScheduledTaskErrorClass.NEEDS_INTEGRATION
            if needed
            else ScheduledTaskErrorClass.TIMEOUT
            if timed_out
            else ScheduledTaskErrorClass.PROVIDER_UNAVAILABLE
            if status == ScheduledTaskRunStatus.FAILED and provider_unavailable(failure)
            else ScheduledTaskErrorClass.AGENT_EXCEPTION
            if status == ScheduledTaskRunStatus.FAILED
            else ScheduledTaskErrorClass.USER_CANCELLED
            if status == ScheduledTaskRunStatus.CANCELLED
            else ScheduledTaskErrorClass.STEP_LIMIT
            if response.response_status == RunStatus.LIMIT
            else None
        ),
        missing_integration_ids=[
            target.integration_id
            for target in needed
            if target.integration_id is not None
        ]
        if needed
        else None,
        error_detail=(
            ", ".join(dict.fromkeys(target.name for target in needed))
            if needed
            else failure.message[:ERROR_DETAIL_MAX_CHARS]
            if failure is not None and status == ScheduledTaskRunStatus.FAILED
            else None
        ),
    )
    if notif_type := (
        NotificationType.SCHEDULED_TASK_NEEDS_SIGN_IN
        if needed
        else _NOTIFICATION_BY_RUN_STATUS.get(status)
    ):
        notify_run_owner__no_commit(db_session, run, notif_type)
    return status


ANSWER_RESUME_GRACE = timedelta(minutes=2)


def _answered_recently(db_session: Session, chat_session_id: UUID) -> bool:
    """Whether the owner answered a request of the chat within the grace."""
    answered_at = db_session.scalar(
        select(
            func.greatest(
                select(func.max(ApprovalRequest.decided_at))
                .where(ApprovalRequest.chat_session_id == chat_session_id)
                .scalar_subquery(),
                select(func.max(QuestionRequest.resolved_at))
                .where(QuestionRequest.chat_session_id == chat_session_id)
                .scalar_subquery(),
            )
        )
    )
    return answered_at is not None and answered_at > (
        datetime.now(tz=UTC) - ANSWER_RESUME_GRACE
    )


def resume_needs_integration_run__no_commit(
    db_session: Session, chat_session_id: UUID, owner: User
) -> None:
    """A Connect answer in its chat puts a run that failed as needing an
    integration in flight once each integration that it recorded works for
    the owner (`signed_in`); the connection starts the run chat's follow-up turn,
    and the record clears. A run of an earlier version, which recorded none,
    resumes on any Connect answer.

    Raises OnyxError(INVALID_INPUT) while another run of the task is in
    flight: the card shows the message and stays open. A 409 would close it."""
    # Lock the task first (`task-lock-first`), so that run-now cannot start
    # a second run and a delete cannot pass meanwhile. A run of a deleted
    # task stays failed. After a transfer, the run chat stays with the
    # earlier owner, who cannot start a run of the task again. Then lock the
    # run whatever its status: a sync that holds it can be about to fail it
    # on this card.
    task_row = db_session.execute(
        select(ScheduledTask.deleted, ScheduledTask.user_id)
        .join(ScheduledTaskRun, ScheduledTaskRun.task_id == ScheduledTask.id)
        .where(ScheduledTaskRun.chat_session_id == chat_session_id)
        .with_for_update(of=ScheduledTask, key_share=True)
    ).first()
    if task_row is None or task_row.deleted or task_row.user_id != owner.id:
        return
    run = db_session.scalar(
        select(ScheduledTaskRun)
        .where(ScheduledTaskRun.chat_session_id == chat_session_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        run is None
        or run.status != ScheduledTaskRunStatus.FAILED
        or run.error_class != ScheduledTaskErrorClass.NEEDS_INTEGRATION
        or (
            run.missing_integration_ids is not None
            and not all(
                signed_in(integration_id, owner, db_session)
                for integration_id in run.missing_integration_ids
            )
        )
    ):
        return
    if db_session.scalar(
        select(
            exists().where(
                ScheduledTaskRun.task_id == run.task_id,
                ScheduledTaskRun.status.in_(
                    (ScheduledTaskRunStatus.QUEUED, *_CHAT_IN_FLIGHT)
                ),
            )
        )
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Another run of this automation is in progress. Try again when it ends.",
        )
    run.status = ScheduledTaskRunStatus.RUNNING
    run.finished_at = None
    run.error_class = None
    run.error_detail = None
    run.missing_integration_ids = None
    dismiss_notifications_by_data_value(
        NotificationType.SCHEDULED_TASK_NEEDS_SIGN_IN,
        "run_id",
        str(run.id),
        db_session,
    )
    db_session.flush()


def get_run_of_chat_session(
    db_session: Session, chat_session_id: UUID, user_id: UUID
) -> ScheduledTaskRun | None:
    """The run that made the chat, if ``user_id`` owns its task."""
    return db_session.scalar(
        select(ScheduledTaskRun)
        .join(ScheduledTask, ScheduledTaskRun.task_id == ScheduledTask.id)
        .where(
            ScheduledTaskRun.chat_session_id == chat_session_id,
            ScheduledTask.user_id == user_id,
        )
        .options(selectinload(ScheduledTaskRun.task))
    )
