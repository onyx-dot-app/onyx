from datetime import datetime, timezone
from uuid import UUID

from celery import Task, shared_task

from onyx.configs.constants import (
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.chat_search import users_with_recent_chats
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import LLMModelFlowType
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.factory import get_default_llm, get_default_utility_llm
from onyx.secondary_llm_flows.memory_dreaming import (
    DREAM_WINDOW,
    dream_user_memory,
)
from onyx.server.query_and_chat.token_limit import (
    check_model_spend_limits,
    check_token_rate_limits,
)
from onyx.server.settings.store import load_settings
from onyx.server.usage_limits import check_llm_cost_limit_for_provider
from onyx.utils.logger import setup_logger

logger = setup_logger()

# A dream left in the queue this long is skipped; the next night covers it.
DREAM_TASK_EXPIRES = 12 * 60 * 60


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_MEMORY_DREAMING,
    bind=True,
    ignore_result=True,
)
def check_for_memory_dreaming(self: Task, *, tenant_id: str) -> None:
    """Queue a dream for each user who chatted in the last day."""
    if not load_settings().memory_dreaming_enabled:
        return
    since = datetime.now(timezone.utc) - DREAM_WINDOW
    with get_session_with_current_tenant() as db_session:
        user_ids = users_with_recent_chats(since, db_session)
    for user_id in user_ids:
        self.app.send_task(
            OnyxCeleryTask.DREAM_USER_MEMORY,
            kwargs={"tenant_id": tenant_id, "user_id": str(user_id)},
            queue=OnyxCeleryQueues.MEMORY_DREAMING,
            priority=OnyxCeleryPriority.LOW,
            expires=DREAM_TASK_EXPIRES,
        )
    logger.info("Dreaming: queued %s user(s)", len(user_ids))


@shared_task(name=OnyxCeleryTask.DREAM_USER_MEMORY, ignore_result=True)
def dream_user_memory_task(*, tenant_id: str, user_id: str) -> None:
    # An admin can turn dreaming off after the night's dreams were queued.
    if not load_settings().memory_dreaming_enabled:
        return
    with get_session_with_current_tenant() as db_session:
        user = fetch_user_by_id(db_session, UUID(user_id))
        if user is None:
            return
        try:
            # The admin's dreaming model, else the chat model.
            llm = get_default_utility_llm(LLMModelFlowType.MEMORY_DREAMING) or (
                get_default_llm()
            )
            # The same budgets as the user's chats.
            check_token_rate_limits(user)
            check_model_spend_limits(user, llm.config.model_configuration_id)
            check_llm_cost_limit_for_provider(
                db_session=db_session,
                tenant_id=tenant_id,
                llm_provider_api_key=llm.config.api_key,
            )
        except (OnyxError, ValueError) as error:
            logger.info("Dreaming for %s skipped: %s", user_id, error)
            return
    result = dream_user_memory(UUID(user_id), llm)
    logger.info(
        "Dreaming for %s: %s change(s) applied, %s skipped %s",
        user_id,
        len(result.applied),
        len(result.skipped),
        result.skipped,
    )
