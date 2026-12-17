from datetime import datetime, timezone
from uuid import UUID

from celery import Task, shared_task

from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import (
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.api_key import fetch_api_key_chat_scope
from onyx.db.chat_search import users_with_recent_chats
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ModelRole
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
from onyx.server.settings.store import load_memory_enabled
from onyx.server.usage_limits import check_llm_cost_limit_for_provider
from onyx.utils.logger import setup_logger

logger = setup_logger()

# A dream left in the queue this long is skipped; the next day covers it.
DREAM_TASK_EXPIRES = 12 * 60 * 60
# The checker runs often and queues dreams once in this time. A little under a
# day, so the run does not drift later each day.
DREAM_RUN_INTERVAL_SECONDS = 23 * 60 * 60
_LAST_RUN_KEY = "memory_dreaming:last_run"


def run_user_dream(tenant_id: str, user_id: UUID, now: datetime) -> None:
    """One user's dream over the day before `now`, the time the day's dreams
    were picked, so a dream that waits in a queue reads the same chats. It
    runs when memory and the user's memory tool are still on and the user is
    within their budgets."""
    # An admin can turn memory off after the day's dreams were queued.
    if not load_memory_enabled():
        return
    with get_session_with_current_tenant() as db_session:
        user = fetch_user_by_id(db_session, user_id)
        if user is None:
            return
        # The user can turn the memory tool off after the dream was queued.
        if not fetch_user_preferences(user, db_session).enable_memory_tool:
            return
        # An admin can turn off an API key's chat history after the dream was
        # queued.
        key_scope = fetch_api_key_chat_scope(db_session, user)
        if key_scope is not None and key_scope.keeps_history_private:
            return
        try:
            # The admin's dreaming model, else the chat model.
            llm = get_default_utility_llm(ModelRole.MEMORY_DREAMING) or (
                get_default_llm()
            )
            # The same budgets as the user's chats.
            check_token_rate_limits(user)
            check_model_spend_limits(user, llm.config.model_configuration_id)
            check_llm_cost_limit_for_provider(
                db_session=db_session,
                tenant_id=tenant_id,
                llm_provider_api_key=llm.config.api_key,
                provider=llm.config.model_provider,
                custom_config=llm.config.custom_config,
            )
        except (OnyxError, ValueError) as error:
            logger.info("Dreaming for %s skipped: %s", user_id, error)
            return
    result = dream_user_memory(user_id, llm, now=now)
    logger.info(
        "Dreaming for %s: %s change(s) applied, %s skipped %s",
        user_id,
        len(result.applied),
        len(result.skipped),
        result.skipped,
    )


def _todays_users() -> tuple[datetime, list[UUID]] | None:
    """The time and the users of the one run a day that dreams, while memory
    is on: users who chatted in the day before then. Both schedulers claim the
    same key, so a Lite deployment that also runs Celery dreams once. A run
    that fails to pick its users releases the key, so the next check retries."""
    if not load_memory_enabled() or not get_cache_backend().set_if_absent(
        _LAST_RUN_KEY, 1, ex=DREAM_RUN_INTERVAL_SECONDS
    ):
        return None
    now = datetime.now(timezone.utc)
    try:
        with get_session_with_current_tenant() as db_session:
            return now, users_with_recent_chats(now - DREAM_WINDOW, db_session)
    except Exception:
        get_cache_backend().delete(_LAST_RUN_KEY)
        raise


def run_memory_dreaming_inline(tenant_id: str) -> None:
    """The day's dreams one after another, for a deployment with no Celery
    workers (Onyx Lite)."""
    if (todays := _todays_users()) is None:
        return
    now, user_ids = todays
    for user_id in user_ids:
        try:
            run_user_dream(tenant_id, user_id, now)
        except Exception:
            logger.exception("Dreaming for %s failed", user_id)


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_MEMORY_DREAMING,
    bind=True,
    ignore_result=True,
)
def check_for_memory_dreaming(self: Task, *, tenant_id: str) -> None:
    """Queue a dream for each user who chatted in the last day, once a day."""
    if (todays := _todays_users()) is None:
        return
    now, user_ids = todays
    try:
        for user_id in user_ids:
            self.app.send_task(
                OnyxCeleryTask.DREAM_USER_MEMORY,
                kwargs={
                    "tenant_id": tenant_id,
                    "user_id": str(user_id),
                    "now": now.isoformat(),
                },
                queue=OnyxCeleryQueues.MEMORY_DREAMING,
                priority=OnyxCeleryPriority.LOW,
                expires=DREAM_TASK_EXPIRES,
            )
    except Exception:
        # The next check retries the day. A user queued before the error can
        # dream twice; the second dream reads the first's result.
        get_cache_backend().delete(_LAST_RUN_KEY)
        raise
    logger.info("Dreaming: queued %s user(s)", len(user_ids))


@shared_task(name=OnyxCeleryTask.DREAM_USER_MEMORY, ignore_result=True)
def dream_user_memory_task(*, tenant_id: str, user_id: str, now: str) -> None:
    run_user_dream(tenant_id, UUID(user_id), datetime.fromisoformat(now))
