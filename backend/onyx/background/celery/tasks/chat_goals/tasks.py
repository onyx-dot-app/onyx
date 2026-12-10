from uuid import UUID

from celery import shared_task

from onyx.chat.chat_processing_checker import ChatTurnAdmission
from onyx.chat.process_message import (
    RESUME_RETRY_DELAYS_S,
    dispatch_pending_chat_messages,
)
from onyx.configs.chat_configs import CHAT_EXECUTION_TIMEOUT_S
from onyx.configs.constants import OnyxCeleryPriority, OnyxCeleryQueues, OnyxCeleryTask
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.goal_dispatch import active_goal_owners
from shared_configs.contextvars import CURRENT_USER_ID_CONTEXTVAR


@shared_task(name=OnyxCeleryTask.RECOVER_ACTIVE_CHAT_GOALS, ignore_result=True)
def recover_active_chat_goals(*, tenant_id: str) -> None:
    """Queue one candidate per chat. Candidates expire at the next scan."""
    with get_session_with_current_tenant() as session:
        active = active_goal_owners(session)
    for chat_id, user_id in active:
        recover_chat_goal_turn.apply_async(
            kwargs={
                "tenant_id": tenant_id,
                "chat_id": str(chat_id),
                "user_id": str(user_id),
            },
            queue=OnyxCeleryQueues.SCHEDULED_TASKS,
            priority=OnyxCeleryPriority.LOW,
            expires=60,
        )


@shared_task(name=OnyxCeleryTask.RECOVER_CHAT_GOAL_TURN, ignore_result=True)
def recover_chat_goal_turn(
    *,
    tenant_id: str,
    chat_id: str,
    user_id: str,
    timezone: str = "UTC",
    resume_retries: int = 0,
) -> None:
    """Hold a Celery slot until the turn and its hosted children drain."""

    def enqueue_successor(
        *,
        admission: ChatTurnAdmission | None = None,
        retry_resume: bool = False,
        timezone: str = "UTC",
    ) -> None:
        # Admission cannot transfer between processes. The successor claims it
        # and rechecks the durable inbox, as a periodic recovery does.
        if admission is not None:
            admission.release()
        if retry_resume and resume_retries >= len(RESUME_RETRY_DELAYS_S):
            return
        recover_chat_goal_turn.apply_async(
            kwargs={
                "tenant_id": tenant_id,
                "chat_id": chat_id,
                "user_id": user_id,
                "timezone": timezone,
                "resume_retries": resume_retries + 1 if retry_resume else 0,
            },
            queue=OnyxCeleryQueues.SCHEDULED_TASKS,
            priority=OnyxCeleryPriority.LOW,
            countdown=RESUME_RETRY_DELAYS_S[resume_retries] if retry_resume else 0,
            expires=CHAT_EXECUTION_TIMEOUT_S,
        )

    token = CURRENT_USER_ID_CONTEXTVAR.set(user_id)
    try:
        dispatch_pending_chat_messages(
            UUID(chat_id),
            UUID(user_id),
            timezone=timezone,
            worker_successor=enqueue_successor,
        )
    finally:
        CURRENT_USER_ID_CONTEXTVAR.reset(token)
