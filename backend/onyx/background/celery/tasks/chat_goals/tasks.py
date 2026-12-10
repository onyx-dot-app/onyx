from celery import shared_task

from onyx.chat.process_message import dispatch_pending_chat_messages
from onyx.configs.constants import OnyxCeleryTask
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.goal_dispatch import active_goal_owners
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import CURRENT_USER_ID_CONTEXTVAR

logger = setup_logger()


@shared_task(name=OnyxCeleryTask.RECOVER_ACTIVE_CHAT_GOALS, ignore_result=True)
def recover_active_chat_goals(*, tenant_id: str) -> None:  # noqa: ARG001
    """Restart idle goals if a process stopped between saving a turn and dispatch."""
    with get_session_with_current_tenant() as session:
        active = active_goal_owners(session)
    for chat_id, user_id in active:
        token = CURRENT_USER_ID_CONTEXTVAR.set(str(user_id))
        try:
            dispatch_pending_chat_messages(chat_id, user_id)
        except Exception:
            logger.exception("Could not recover goal work in chat %s", chat_id)
        finally:
            CURRENT_USER_ID_CONTEXTVAR.reset(token)
