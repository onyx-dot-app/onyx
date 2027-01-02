"""Run one scheduled-task run as a chat turn of its owner, with nobody watching.

The run's chat response decides the run status (`sync_chat_run__no_commit`).
A response that waits for approval, or for the owner to connect an
integration that a call needs, parks; the owner's answer resumes it on an API
server, and the dispatcher brings the run status up to date.
"""

from datetime import datetime, timezone
from uuid import UUID

from onyx.auth.permissions import has_global_permission
from onyx.chat.mention_models import PromptMention
from onyx.chat.process_message import run_chat_turn
from onyx.configs.constants import DEFAULT_PERSONA_ID, NotificationType
from onyx.db.chat import create_chat_session__no_commit, get_chat_artifact_file
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    Permission,
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskSkipReason,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.hosted_page import user_id_can_edit_hosted_page
from onyx.db.models import User
from onyx.db.scheduled_task import (
    ERROR_DETAIL_MAX_CHARS,
    get_page_of_run_chat,
    get_run,
    lock_task_of_run,
    mark_run_status,
    notify_run_owner__no_commit,
    page_is_gone,
    pause_for_gone_page__no_commit,
    pause_scheduled_task__no_commit,
    sync_chat_run__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import ApprovalMode
from onyx.prompts.page_tools import PAGE_REFRESH_RUN_CONTEXT
from onyx.server.metrics.scheduled_task_metrics import observe_dispatch_lag
from onyx.server.query_and_chat.models import SendMessageRequest
from onyx.server.query_and_chat.token_limit import check_token_rate_limits
from onyx.server.settings.store import load_hosted_pages_enabled
from onyx.tools.models import ChatApprovalMode, ToolOptions
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import CURRENT_USER_ID_CONTEXTVAR

logger = setup_logger()

PAGE_NOT_EDITABLE_DETAIL = "The automation's owner cannot edit its artifact now."


def run_scheduled_task_logic(run_id: UUID, fire_at: datetime | None = None) -> None:
    """Never raises: a Celery retry would run the prompt and its side effects
    twice. Every failure ends as a FAILED run. ``fire_at`` is the schedule
    time of a scheduled fire; without it, the run's queue time is used."""
    try:
        started = _start_run(run_id, fire_at)
        if started is None:
            return
        user, chat_session_id, prompt, mentions, task_timezone = started
        token = CURRENT_USER_ID_CONTEXTVAR.set(str(user.id))
        try:
            run_chat_turn(
                # The task's time zone sets the date in the model's
                # instructions, so a run sees the date its owner sees.
                new_msg_req=SendMessageRequest(
                    message=prompt,
                    mentions=[*mentions],
                    chat_session_id=chat_session_id,
                    timezone=task_timezone,
                    additional_context=_page_context(chat_session_id),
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


def _start_run(
    run_id: UUID, fire_at: datetime | None = None
) -> tuple[User, UUID, str, list[PromptMention], str] | None:
    """Move a QUEUED run to RUNNING in a new hidden chat. None: nothing to run."""
    with get_session_with_current_tenant() as db_session:
        # A pause or a delete that holds the task waits for this start, or
        # this start sees what it did.
        task = lock_task_of_run(db_session, run_id)
        # Celery can deliver a message twice; the lock makes one delivery win.
        run = get_run(db_session=db_session, run_id=run_id, for_update=True)
        if run.status != ScheduledTaskRunStatus.QUEUED:
            return None
        # Run once also runs a paused task; only a fire stops on a pause.
        if task.deleted or (
            task.status == ScheduledTaskStatus.PAUSED
            and run.trigger_source == ScheduledTaskTriggerSource.SCHEDULED
        ):
            mark_run_status(
                db_session=db_session,
                run_id=run_id,
                status=ScheduledTaskRunStatus.CANCELLED,
                error_class=ScheduledTaskErrorClass.USER_CANCELLED,
                error_detail=(
                    "The automation was deleted before the run started"
                    if task.deleted
                    else "The automation was paused before the run started"
                ),
            )
            db_session.commit()
            return None
        # The setting or the page can go after the dispatch or the Run once
        # that queued the run. While hosted pages are off, a task with a page
        # starts no run and stays as it is. When its page is gone, no run of
        # it starts and an active task pauses.
        if task.page_id is not None and not load_hosted_pages_enabled():
            mark_run_status(
                db_session=db_session,
                run_id=run_id,
                status=ScheduledTaskRunStatus.SKIPPED,
                skip_reason=ScheduledTaskSkipReason.HOSTED_PAGES_OFF,
            )
            db_session.commit()
            return None
        if task.page_id is not None and page_is_gone(
            db_session, task.user_id, task.page_id
        ):
            pause_for_gone_page__no_commit(db_session, task)
            db_session.commit()
            return None
        # A page that is not gone can still be closed to its editor for a
        # time (the tier of a group share). The run fails, and the task stays.
        if task.page_id is not None and not user_id_can_edit_hosted_page(
            db_session, task.page_id, task.user_id
        ):
            mark_run_status(
                db_session=db_session,
                run_id=run_id,
                status=ScheduledTaskRunStatus.FAILED,
                error_class=ScheduledTaskErrorClass.PAGE_NOT_UPDATED,
                error_detail=PAGE_NOT_EDITABLE_DETAIL,
            )
            notify_run_owner__no_commit(
                db_session, run, NotificationType.SCHEDULED_TASK_FAILED
            )
            db_session.commit()
            return None
        user = task.user
        # The checks of a chat send: an owner who can no longer chat, or who
        # is over budget, fails the run before its chat exists.
        if not user.is_active or not has_global_permission(user, Permission.WRITE_CHAT):
            # Every later fire would fail the same way, so the task pauses
            # and the owner gets one notification.
            pause_scheduled_task__no_commit(db_session, task.id)
            mark_run_status(
                db_session=db_session,
                run_id=run_id,
                status=ScheduledTaskRunStatus.FAILED,
                error_class=ScheduledTaskErrorClass.OWNER_CANNOT_CHAT,
                error_detail="The automation owner can no longer chat.",
            )
            notify_run_owner__no_commit(
                db_session, run, NotificationType.SCHEDULED_TASK_FAILED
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
        # Nobody watches a run: the Auto Approve Model decides each action
        # that asks, and an action it does not find safe waits for the owner.
        chat_session.tool_options = ToolOptions(approval_mode=ChatApprovalMode.AUTO)
        queued_at = run.started_at
        started_at = datetime.now(tz=timezone.utc)
        started = mark_run_status(
            db_session=db_session,
            run_id=run_id,
            status=ScheduledTaskRunStatus.RUNNING,
            chat_session_id=chat_session.id,
            started_at=started_at,
        )
        # The run keeps the page that the task names now: it publishes to no
        # page that the task names later.
        started.page_id = task.page_id
        db_session.commit()
        observe_dispatch_lag(run, fire_at or queued_at, started_at)
        return user, chat_session.id, task.prompt, task.mentions, task.timezone


def _page_context(chat_session_id: UUID) -> str | None:
    """What tells the agent of the run which page the run refreshes. None
    for a run without a page."""
    with get_session_with_current_tenant() as db_session:
        page = get_page_of_run_chat(db_session, chat_session_id)
        found = (
            None
            if page is None
            else get_chat_artifact_file(db_session, page.page_id, None)
        )
    if page is None or found is None:
        return None
    file = found[1]
    return PAGE_REFRESH_RUN_CONTEXT.format(
        name=file.title or file.name,
        library_file_id=page.page_id,
        version=file.version,
    )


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


def _error_detail(error: Exception) -> str | None:
    """The owner sees this text. An ``OnyxError`` detail is written for users;
    any other message can hold internals, so the owner sees no detail."""
    if isinstance(error, OnyxError):
        return error.detail[:ERROR_DETAIL_MAX_CHARS]
    return None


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
                clear_error_detail=True,
            )
            notify_run_owner__no_commit(
                db_session, run, NotificationType.SCHEDULED_TASK_FAILED
            )
            db_session.commit()
    except Exception:
        logger.exception("Could not record the failure of scheduled run %s", run_id)
