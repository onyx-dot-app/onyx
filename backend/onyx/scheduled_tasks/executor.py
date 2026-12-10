"""Run one scheduled-task run as a chat turn of its owner, with nobody watching.

The run's chat response decides the run status (`sync_chat_run__no_commit`).
A response that waits for approval parks; the owner's approval resumes it on
an API server, and the dispatcher brings the run status up to date.
"""

from datetime import datetime, timezone
from uuid import UUID

from onyx.auth.permissions import has_global_permission
from onyx.chat.process_message import run_chat_turn
from onyx.configs.constants import DEFAULT_PERSONA_ID, NotificationType
from onyx.db.chat import create_chat_session__no_commit
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    Permission,
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskSkipReason,
)
from onyx.db.models import User
from onyx.db.scheduled_task import (
    ERROR_DETAIL_MAX_CHARS,
    get_run,
    last_check_needed_sign_in,
    mark_run_status,
    notify_run_owner__no_commit,
    pause_scheduled_task__no_commit,
    sync_chat_run__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.craft import task_integration_problems
from onyx.integrations.models import ApprovalMode
from onyx.server.features.scheduled_tasks.models import TaskIntegrationProblemKind
from onyx.server.query_and_chat.models import SendMessageRequest
from onyx.server.query_and_chat.token_limit import check_token_rate_limits
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import CURRENT_USER_ID_CONTEXTVAR

logger = setup_logger()


def run_scheduled_task_logic(run_id: UUID) -> None:
    """Never raises: a Celery retry would run the prompt and its side effects
    twice. Every failure ends as a FAILED run."""
    try:
        started = _start_run(run_id)
        if started is None:
            return
        user, chat_session_id, prompt, task_timezone = started
        token = CURRENT_USER_ID_CONTEXTVAR.set(str(user.id))
        try:
            run_chat_turn(
                # The task's time zone sets the date in the model's
                # instructions, so a run sees the date its owner sees.
                new_msg_req=SendMessageRequest(
                    message=prompt,
                    chat_session_id=chat_session_id,
                    timezone=task_timezone,
                ),
                user=user,
                approval_mode=ApprovalMode.INTERACTIVE,
            )
        finally:
            CURRENT_USER_ID_CONTEXTVAR.reset(token)
        with get_session_with_current_tenant() as db_session:
            sync_chat_run__no_commit(
                db_session, get_run(db_session=db_session, run_id=run_id)
            )
            db_session.commit()
    except Exception as error:
        logger.exception("Scheduled task run %s failed", run_id)
        _fail(run_id, error)


def _start_run(run_id: UUID) -> tuple[User, UUID, str, str] | None:
    """Move a QUEUED run to RUNNING in a new hidden chat. None: nothing to run."""
    with get_session_with_current_tenant() as db_session:
        # Celery can deliver a message twice; the lock makes one delivery win.
        run = get_run(db_session=db_session, run_id=run_id, for_update=True)
        if run.status != ScheduledTaskRunStatus.QUEUED:
            return None
        task = run.task
        if task.deleted:
            mark_run_status(
                db_session=db_session,
                run_id=run_id,
                status=ScheduledTaskRunStatus.CANCELLED,
                error_class=ScheduledTaskErrorClass.USER_CANCELLED,
                error_detail="The task was deleted before the run started",
            )
            db_session.commit()
            return None
        user = task.user
        # The checks of a chat send: an owner who can no longer chat, or who
        # is over budget, fails the run before its chat exists.
        if not user.is_active or not has_global_permission(user, Permission.WRITE_CHAT):
            # Every later fire would fail the same way, so the task pauses
            # and the owner gets one notification.
            mark_run_status(
                db_session=db_session,
                run_id=run_id,
                status=ScheduledTaskRunStatus.FAILED,
                error_class=ScheduledTaskErrorClass.OWNER_CANNOT_CHAT,
                error_detail="The task owner can no longer chat.",
            )
            pause_scheduled_task__no_commit(db_session, task.id)
            notify_run_owner__no_commit(
                db_session, run, NotificationType.SCHEDULED_TASK_FAILED
            )
            db_session.commit()
            return None
        problems = task_integration_problems(db_session, user, [task.id], acquire=True)[
            task.id
        ]
        detail = " ".join(
            f"{fix} {', '.join(names)}."
            for fix, kind in (
                ("Sign in to", TaskIntegrationProblemKind.NEEDS_SIGN_IN),
                ("Ask an admin to reconnect", TaskIntegrationProblemKind.NEEDS_ADMIN),
            )
            if (names := [problem.name for problem in problems if problem.kind is kind])
        )
        if detail:
            mark_run_status(
                db_session=db_session,
                run_id=run_id,
                status=ScheduledTaskRunStatus.SKIPPED,
                skip_reason=ScheduledTaskSkipReason.NEEDS_SIGN_IN,
                error_detail=detail[:ERROR_DETAIL_MAX_CHARS],
            )
            # One notification per outage.
            if not last_check_needed_sign_in(db_session, run):
                notify_run_owner__no_commit(
                    db_session, run, NotificationType.SCHEDULED_TASK_NEEDS_SIGN_IN
                )
            db_session.commit()
            return None
        check_token_rate_limits(user)
        chat_session = create_chat_session__no_commit(
            db_session,
            description=task.name,
            user_id=user.id,
            persona_id=DEFAULT_PERSONA_ID,
        )
        mark_run_status(
            db_session=db_session,
            run_id=run_id,
            status=ScheduledTaskRunStatus.RUNNING,
            chat_session_id=chat_session.id,
            started_at=datetime.now(tz=timezone.utc),
        )
        db_session.commit()
        return user, chat_session.id, task.prompt, task.timezone


_ERROR_CLASS_BY_CODE = {
    OnyxErrorCode.RATE_LIMITED: ScheduledTaskErrorClass.RATE_LIMITED,
    OnyxErrorCode.INSUFFICIENT_PERMISSIONS: ScheduledTaskErrorClass.OWNER_CANNOT_CHAT,
}


def _error_class(error: Exception) -> ScheduledTaskErrorClass:
    if isinstance(error, OnyxError):
        return _ERROR_CLASS_BY_CODE.get(
            error.error_code, ScheduledTaskErrorClass.AGENT_EXCEPTION
        )
    return ScheduledTaskErrorClass.AGENT_EXCEPTION


def _error_detail(error: Exception) -> str:
    """The owner sees this text. An ``OnyxError`` detail is written for users;
    any other message can hold internals, so only its type is kept."""
    if isinstance(error, OnyxError):
        return error.detail[:ERROR_DETAIL_MAX_CHARS]
    return f"Unexpected error ({type(error).__name__})"


def _fail(run_id: UUID, error: Exception) -> None:
    try:
        with get_session_with_current_tenant() as db_session:
            run = get_run(db_session=db_session, run_id=run_id)
            if run.status.is_terminal():
                return
            mark_run_status(
                db_session=db_session,
                run_id=run_id,
                status=ScheduledTaskRunStatus.FAILED,
                error_class=_error_class(error),
                error_detail=_error_detail(error),
            )
            notify_run_owner__no_commit(
                db_session, run, NotificationType.SCHEDULED_TASK_FAILED
            )
            db_session.commit()
    except Exception:
        logger.exception("Could not record the failure of scheduled run %s", run_id)
