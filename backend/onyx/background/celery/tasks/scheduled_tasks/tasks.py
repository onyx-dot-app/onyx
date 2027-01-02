"""Celery tasks for scheduled tasks.

- ``dispatch_due_scheduled_tasks`` (primary queue, per tenant, every 30 s):
  brings in-flight runs up to the status of their chat response, pauses the
  tasks whose page is gone, then claims
  due tasks with ``FOR UPDATE SKIP LOCKED``, advances ``next_run_at``, and
  writes a QUEUED run (enqueued after commit) or a SKIPPED run. A fire
  cancels a prior run that still waits for approval, and is skipped while a
  prior run is QUEUED or RUNNING, and for a task that names a page while
  hosted pages are off.
- ``run_scheduled_task(run_id)`` (``scheduled_tasks`` queue): runs the task
  as a chat turn.
- ``cleanup_stuck_scheduled_runs`` (primary queue, hourly): drops runs that
  stayed QUEUED (FAILED, ``no_worker``, no notification), and cancels runs that waited for approval for 24 hours.
  The wait counts from the latest approval request of the run's chat. A run
  that waits for an integration is cancelled 7 days after it started, and
  its task pauses.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from celery import Task, shared_task
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from onyx.agents.models import RunFailure, RunFailureKind, RunStatus
from onyx.background.celery.apps.app_base import task_logger
from onyx.cache.factory import get_cache_backend
from onyx.chat.run_store import interrupt_ownerless_responses
from onyx.configs.constants import NotificationType, OnyxCeleryTask
from onyx.configs.sandbox_configs import SCHEDULED_RUN_QUEUE_RESIDENCY_SECONDS
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskSkipReason,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.models import ScheduledTask
from onyx.db.scheduled_task import (
    advance_next_run_at,
    claim_due_scheduled_tasks,
    drop_run_without_response,
    fail_queued_run__no_commit,
    find_stuck_runs,
    get_run_response,
    has_in_flight_run_for_task,
    insert_run,
    list_chat_runs_in_flight,
    mark_run_status,
    missing_chat_session_ids,
    notify_run_owner__no_commit,
    oldest_queued_run_started_at,
    pause_scheduled_task__no_commit,
    pause_tasks_whose_page_is_gone__no_commit,
    sync_chat_run__no_commit,
)
from onyx.scheduled_tasks.cancel import (
    cancel_parked_runs__no_commit,
    cancel_parked_runs_of_stopped_tasks__no_commit,
)
from onyx.scheduled_tasks.enqueue import FIRE_AT_HEADER, send_scheduled_run
from onyx.server.metrics.scheduled_task_metrics import record_oldest_queued
from onyx.server.settings.store import load_hosted_pages_enabled

# Max tasks claimed per beat tick. Larger than typical per-tenant load to
# keep the dispatcher tick infrequent and the batch size healthy. The
# query is `FOR UPDATE SKIP LOCKED` so over-sizing the batch is safe —
# concurrent ticks just see "no rows" and exit.
DISPATCH_BATCH_SIZE = 50

# Celery expiry (send_scheduled_run) and the stuck-QUEUED sweep are one
# policy: a run that sat queued past the residency limit is dropped
# unexecuted and its row reclaimed by the same threshold.
STUCK_QUEUED_OLDER_THAN = timedelta(seconds=SCHEDULED_RUN_QUEUE_RESIDENCY_SECONDS)
# A started run makes its chat response within seconds; counted from the start.
NO_RESPONSE_OLDER_THAN = timedelta(minutes=15)
APPROVAL_WAIT_LIMIT = timedelta(hours=24)
_APPROVAL_WAIT_ENDED = {
    ScheduledTaskErrorClass.APPROVAL_TIMEOUT: RunFailure(
        kind=RunFailureKind.APPROVAL_EXPIRED,
        message="Nobody answered the approval request in time.",
    ),
    ScheduledTaskErrorClass.SUPERSEDED_BY_NEXT_FIRE: RunFailure(
        kind=RunFailureKind.APPROVAL_EXPIRED,
        message="The next scheduled run replaced this one.",
    ),
}


def _sync_chat_runs(db_session: Session, tenant_id: str, now: datetime) -> None:
    """Bring each in-flight chat run up to the status of its response. A
    response that lost its worker is interrupted first, so it fails."""
    runs = list_chat_runs_in_flight(db_session=db_session)
    responses = {
        run.id: get_run_response(db_session, run.chat_session_id)
        for run in runs
        if run.chat_session_id is not None
    }
    running_ids = [
        response.id
        for response in responses.values()
        if response is not None and response.response_status == RunStatus.RUNNING
    ]
    if running_ids and interrupt_ownerless_responses(
        get_cache_backend(), tenant_id, running_ids
    ):
        db_session.expire_all()
    deleted_chats = missing_chat_session_ids(
        db_session,
        [run.chat_session_id for run in runs if run.chat_session_id is not None],
    )
    for run in runs:
        try:
            if run.chat_session_id in deleted_chats:
                mark_run_status(
                    db_session=db_session,
                    run_id=run.id,
                    status=ScheduledTaskRunStatus.CANCELLED,
                    error_class=ScheduledTaskErrorClass.CHAT_DELETED,
                    error_detail="The chat of this run was deleted",
                    clear_chat_session=True,
                )
            elif (
                responses.get(run.id) is None
                and run.started_at < now - NO_RESPONSE_OLDER_THAN
            ):
                drop_run_without_response(db_session, run.id)
            else:
                sync_chat_run__no_commit(db_session, run)
        except Exception:
            task_logger.exception("Error syncing scheduled run %s", run.id)


# The SQLSTATE of a deadlock.
_DEADLOCK = "40P01"


def _record_failed_fire(
    db_session: Session, task: ScheduledTask, now: datetime
) -> None:
    """A fire that failed to dispatch rolled back, so its next_run_at did
    not advance and it would fail again on every tick. Skip the fire, and
    record it as a failed run the owner is told about. Pause only a schedule
    that cannot advance."""
    try:
        with db_session.begin_nested():
            advance_next_run_at(db_session=db_session, task=task, now=now)
    except Exception:
        task_logger.exception(
            "Could not advance scheduled task %s; pausing it", task.id
        )
        try:
            with db_session.begin_nested():
                pause_scheduled_task__no_commit(db_session, task.id)
        except Exception:
            task_logger.exception("Could not pause scheduled task %s", task.id)
    try:
        with db_session.begin_nested():
            run = insert_run(
                db_session=db_session,
                task_id=task.id,
                trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
            )
            failed = fail_queued_run__no_commit(
                db_session=db_session,
                run_id=run.id,
                error_detail="The scheduled run could not be started",
            )
            if failed is not None:
                notify_run_owner__no_commit(
                    db_session, failed, NotificationType.SCHEDULED_TASK_FAILED
                )
    except Exception:
        task_logger.exception(
            "Could not record the failed fire of scheduled task %s", task.id
        )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.SCHEDULED_TASKS_DISPATCH_DUE,
    ignore_result=True,
    bind=True,
)
def dispatch_due_scheduled_tasks(self: Task, *, tenant_id: str) -> int:
    """Claim due ``ScheduledTask`` rows and dispatch executor tasks.

    Returns the number of fires handled (queued or skipped).
    """
    now = datetime.now(tz=timezone.utc)
    dispatched_count = 0
    skipped_count = 0

    with get_session_with_current_tenant() as db_session:
        _sync_chat_runs(db_session, tenant_id, now)
        db_session.commit()
        # Before the claim, so a task whose page is gone does not fire. The
        # executor checks again, so a failure here does not stop the dispatch.
        try:
            pause_tasks_whose_page_is_gone__no_commit(db_session)
            db_session.commit()
        except Exception:
            db_session.rollback()
            task_logger.exception(
                "Could not pause the scheduled tasks whose page is gone"
            )
        try:
            record_oldest_queued(tenant_id, oldest_queued_run_started_at(db_session))
        except Exception:
            task_logger.exception("Could not read the oldest queued scheduled run")

    with get_session_with_current_tenant() as db_session:
        # FOR UPDATE SKIP LOCKED: concurrent ticks see the rest of the
        # rows; we don't double-fire. The locks release on commit at the
        # end of this `with` block.
        claimed_tasks = claim_due_scheduled_tasks(
            db_session=db_session,
            now=now,
            batch_size=DISPATCH_BATCH_SIZE,
        )

        if not claimed_tasks:
            return 0

        # We need to know the run id of every QUEUED insert so we can
        # enqueue the executor. Collect them inside the txn; only enqueue
        # AFTER commit so the executor doesn't see a phantom QUEUED row
        # if our transaction rolls back for some reason.
        # (run id, fire time) of each QUEUED run.
        to_enqueue: list[tuple[UUID, datetime]] = []
        # Read at most once a tick, for the first claimed task with a page.
        pages_on: bool | None = None

        for task in claimed_tasks:
            queued_run_id: UUID | None = None
            fire_at = task.next_run_at or now
            try:
                with db_session.begin_nested():
                    if task.page_id is not None and pages_on is None:
                        pages_on = load_hosted_pages_enabled()
                    if task.page_id is not None and not pages_on:
                        # Its run could not update the page. The fire is
                        # skipped, which is no failure, and the task stays
                        # active for the time when pages are on again.
                        insert_run(
                            db_session=db_session,
                            task_id=task.id,
                            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
                            status=ScheduledTaskRunStatus.SKIPPED,
                            skip_reason=ScheduledTaskSkipReason.HOSTED_PAGES_OFF,
                        )
                        advance_next_run_at(db_session=db_session, task=task, now=now)
                        skipped_count += 1
                        continue
                    parked = list_chat_runs_in_flight(
                        db_session=db_session,
                        task_id=task.id,
                        status=ScheduledTaskRunStatus.AWAITING_APPROVAL,
                    )
                    cancel_parked_runs__no_commit(
                        db_session,
                        tenant_id,
                        parked,
                        ScheduledTaskErrorClass.SUPERSEDED_BY_NEXT_FIRE,
                        _APPROVAL_WAIT_ENDED[
                            ScheduledTaskErrorClass.SUPERSEDED_BY_NEXT_FIRE
                        ],
                    )
                    # A run that the sync above failed can be the fifth
                    # failure in a row, which pauses the task.
                    db_session.refresh(task)
                    if task.status != ScheduledTaskStatus.ACTIVE:
                        continue
                    # A parked run that did not cancel (its response is still
                    # parking) stays in flight; the next fire tries again.
                    if has_in_flight_run_for_task(
                        db_session=db_session, task_id=task.id
                    ) or any(
                        run.status == ScheduledTaskRunStatus.AWAITING_APPROVAL
                        for run in parked
                    ):
                        # A prior run is still queued or running. Write a skipped
                        # row so the user can see the miss.
                        insert_run(
                            db_session=db_session,
                            task_id=task.id,
                            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
                            status=ScheduledTaskRunStatus.SKIPPED,
                            skip_reason=ScheduledTaskSkipReason.PRIOR_IN_FLIGHT,
                        )
                    else:
                        queued_run_id = insert_run(
                            db_session=db_session,
                            task_id=task.id,
                            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
                            status=ScheduledTaskRunStatus.QUEUED,
                        ).id

                    # Always advance next_run_at; otherwise the next tick
                    # would re-claim the same row.
                    advance_next_run_at(db_session=db_session, task=task, now=now)
            except Exception as exc:
                # A run sync can hold a parked run and wait to pause this task,
                # which this fire holds. Postgres ends one of the two. The fire
                # stays due, and the next tick takes it if the task is still
                # active.
                if (
                    isinstance(exc, DBAPIError)
                    and getattr(exc.orig, "pgcode", None)  # ods: ignore[getattr]
                    == _DEADLOCK
                ):
                    task_logger.warning(
                        "Scheduled task %s fire deadlocked; retrying next tick",
                        task.id,
                    )
                    continue
                task_logger.exception("Error dispatching scheduled task %s", task.id)
                _record_failed_fire(db_session, task, now)
                continue
            if queued_run_id is None:
                skipped_count += 1
            else:
                to_enqueue.append((queued_run_id, fire_at))
                dispatched_count += 1

        db_session.commit()

    # Post-commit enqueues. If we crash between commit and enqueue, the
    # stuck-run sweeper fails the QUEUED run after the residency limit.
    for run_id, fire_at in to_enqueue:
        try:
            send_scheduled_run(self.app, run_id, tenant_id, fire_at=fire_at)
        except Exception:
            task_logger.exception(
                "Could not send or fail scheduled run %s; "
                "the sweeper fails it if it stays QUEUED.",
                run_id,
            )

    if dispatched_count or skipped_count:
        task_logger.info(
            "dispatch_due_scheduled_tasks tenant=%s dispatched=%d skipped=%d",
            tenant_id,
            dispatched_count,
            skipped_count,
        )

    return dispatched_count + skipped_count


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.SCHEDULED_TASKS_RUN,
    ignore_result=True,
    # acks_late=False so a worker crash doesn't cause Celery to retry the
    # message — V1 has no retries, and the stuck-run sweeper handles dead
    # workers separately.
    acks_late=False,
    bind=True,
    track_started=True,
)
def run_scheduled_task(self: Task, *, run_id: str, tenant_id: str) -> None:
    """Thin Celery wrapper around :func:`run_scheduled_task_logic`.

    ``tenant_id`` is consumed by ``TenantAwareTask`` before this body
    runs (it sets ``CURRENT_TENANT_ID_CONTEXTVAR``); we accept it here
    only so Celery's argument unpacking succeeds.

    Swallows exceptions so Celery doesn't reschedule. The executor logic
    is responsible for translating failures into a ``FAILED`` row +
    notification.
    """
    _ = tenant_id
    try:
        from onyx.scheduled_tasks.executor import run_scheduled_task_logic

        fire_at = (self.request.headers or {}).get(FIRE_AT_HEADER)
        run_scheduled_task_logic(
            UUID(run_id),
            datetime.fromisoformat(fire_at) if isinstance(fire_at, str) else None,
        )
    except Exception:
        task_logger.exception(
            "Unhandled exception escaped run_scheduled_task_logic for run %s",
            run_id,
        )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.SCHEDULED_TASKS_CLEANUP_STUCK,
    ignore_result=True,
    bind=True,
)
def cleanup_stuck_scheduled_runs(self: Task, *, tenant_id: str) -> int:
    """Fail runs that stayed QUEUED too long, and cancel runs that waited
    for approval for ``APPROVAL_WAIT_LIMIT`` or whose task is paused (a
    fire) or deleted.
    Returns the number of runs ended."""
    _ = self
    marked = 0
    with get_session_with_current_tenant() as db_session:
        stuck = find_stuck_runs(
            db_session=db_session, queued_older_than=STUCK_QUEUED_OLDER_THAN
        )
        detail = f"queued > {int(STUCK_QUEUED_OLDER_THAN.total_seconds() // 60)} min"
        for run in stuck:
            try:
                mark_run_status(
                    db_session=db_session,
                    run_id=run.id,
                    status=ScheduledTaskRunStatus.FAILED,
                    error_class=ScheduledTaskErrorClass.NO_WORKER,
                    error_detail=detail,
                )
                marked += 1
            except Exception:
                task_logger.exception("Error marking stuck run %s as failed", run.id)
        now = datetime.now(tz=timezone.utc)
        expired = list_chat_runs_in_flight(
            db_session=db_session,
            status=ScheduledTaskRunStatus.AWAITING_APPROVAL,
            parked_before=now - APPROVAL_WAIT_LIMIT,
        )
        cancel_parked_runs__no_commit(
            db_session,
            tenant_id,
            expired,
            ScheduledTaskErrorClass.APPROVAL_TIMEOUT,
            _APPROVAL_WAIT_ENDED[ScheduledTaskErrorClass.APPROVAL_TIMEOUT],
        )
        marked += sum(run.status == ScheduledTaskRunStatus.CANCELLED for run in expired)
        stopped = cancel_parked_runs_of_stopped_tasks__no_commit(db_session, tenant_id)
        marked += sum(run.status == ScheduledTaskRunStatus.CANCELLED for run in stopped)
        db_session.commit()

    if marked:
        task_logger.info(
            "cleanup_stuck_scheduled_runs tenant=%s marked=%d", tenant_id, marked
        )
    return marked
