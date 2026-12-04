from datetime import datetime, timezone
from uuid import UUID

from celery import Task, shared_task

from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import (
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.chat_search import users_with_recent_chats
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import LLMModelFlowType
from onyx.db.user_preferences import fetch_user_preferences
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
# The checker runs often and queues dreams once in this time. A little under a
# day, so the run does not drift later each night.
DREAM_RUN_INTERVAL_SECONDS = 23 * 60 * 60
_LAST_RUN_KEY = "memory_dreaming:last_run"


def _dreaming_enabled() -> bool:
    """The admin's setting. Off when the settings cannot be read, since their
    defaults turn dreaming on."""
    try:
        return load_settings(raise_on_error=True).memory_dreaming_enabled
    except Exception:
        logger.warning("Dreaming skipped: the settings could not be read")
        return False


def _users_to_dream() -> list[UUID]:
    """Users who chatted in the last day, while dreaming is on."""
    if not _dreaming_enabled():
        return []
    since = datetime.now(timezone.utc) - DREAM_WINDOW
    with get_session_with_current_tenant() as db_session:
        return users_with_recent_chats(since, db_session)


def run_user_dream(tenant_id: str, user_id: UUID) -> None:
    """One user's dream, when dreaming and the user's memory tool are still on
    and the user is within their budgets."""
    # An admin can turn dreaming off after the night's dreams were queued.
    if not _dreaming_enabled():
        return
    with get_session_with_current_tenant() as db_session:
        user = fetch_user_by_id(db_session, user_id)
        if user is None:
            return
        # The user can turn the memory tool off after the dream was queued.
        if not fetch_user_preferences(user, db_session).enable_memory_tool:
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
    result = dream_user_memory(user_id, llm)
    logger.info(
        "Dreaming for %s: %s change(s) applied, %s skipped %s",
        user_id,
        len(result.applied),
        len(result.skipped),
        result.skipped,
    )


def run_memory_dreaming_inline(tenant_id: str) -> None:
    """The night's dreams one after another, for a deployment with no Celery
    workers (Onyx Lite)."""
    for user_id in _users_to_dream():
        try:
            run_user_dream(tenant_id, user_id)
        except Exception:
            logger.exception("Dreaming for %s failed", user_id)


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_MEMORY_DREAMING,
    bind=True,
    ignore_result=True,
)
def check_for_memory_dreaming(self: Task, *, tenant_id: str) -> None:
    """Queue a dream for each user who chatted in the last day, once a day."""
    if not _dreaming_enabled():
        return
    cache = get_cache_backend()
    if not cache.set_if_absent(_LAST_RUN_KEY, 1, ex=DREAM_RUN_INTERVAL_SECONDS):
        return
    try:
        user_ids = _users_to_dream()
        for user_id in user_ids:
            self.app.send_task(
                OnyxCeleryTask.DREAM_USER_MEMORY,
                kwargs={"tenant_id": tenant_id, "user_id": str(user_id)},
                queue=OnyxCeleryQueues.MEMORY_DREAMING,
                priority=OnyxCeleryPriority.LOW,
                expires=DREAM_TASK_EXPIRES,
            )
    except Exception:
        # The next check retries the day. A user queued before the error can
        # dream twice; the second dream reads the first's result.
        cache.delete(_LAST_RUN_KEY)
        raise
    logger.info("Dreaming: queued %s user(s)", len(user_ids))


@shared_task(name=OnyxCeleryTask.DREAM_USER_MEMORY, ignore_result=True)
def dream_user_memory_task(*, tenant_id: str, user_id: str) -> None:
    run_user_dream(tenant_id, UUID(user_id))
