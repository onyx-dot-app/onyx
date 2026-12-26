"""Compact idle chats shortly before their prompt cache entries expire
(`chat/cache_expiry.py`)."""

import time
from uuid import UUID

from celery import shared_task
from celery.utils.log import get_task_logger

from onyx.agents.compaction import ContextLimitError, compact_history, context_budget
from onyx.chat.execution import create_chat_agent
from onyx.chat.process_message import prepare_chat_turn
from onyx.configs.constants import (
    OnyxCeleryTask,
)
from onyx.db.chat import latest_chat_response
from onyx.db.chat_response import find_response__no_commit, save_summary__no_commit
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_request import prompt_cache_digest
from onyx.server.query_and_chat.models import SendMessageRequest
from onyx.server.settings.store import load_settings
from onyx.tracing.framework.create import ChatTraceMetadata, trace
from shared_configs.contextvars import CURRENT_USER_ID_CONTEXTVAR

task_logger = get_task_logger(__name__)

# The summary request must reach the provider before the entry expires, and
# a request can wait this long in the client before it is sent.
COMPACTION_START_MARGIN_SECONDS = 10


@shared_task(
    name=OnyxCeleryTask.COMPACT_CHAT_BEFORE_CACHE_EXPIRY,
    ignore_result=True,
)
def compact_chat_before_cache_expiry(
    *,
    tenant_id: str,  # noqa: ARG001
    chat_session_id: str,
    response_id: int,
    request_digest: str,
    deadline: int,
    prompt_tokens: int = 0,
    token_scale: float = 1.0,
) -> None:
    """Save a summary of the chat on its latest response, from the request
    that the chat's next turn would send, so the summary reads the prompt
    cache entry before it expires at `deadline` (epoch seconds). Best
    effort: the task skips a chat that moved on or a request whose
    `prompt_cache_digest` differs from `request_digest`, and a failure is
    logged and ends it. `prompt_tokens`, the provider's prompt size of the
    turn's last request, and `token_scale`, its provider tokens per counted
    token, select the compaction budget (`context_budget`)."""
    session_id = UUID(chat_session_id)
    try:
        with get_session_with_current_tenant() as db_session:
            response = latest_chat_response(db_session, session_id, response_id)
            owner_id = response.chat_session.user_id if response else None
            user = fetch_user_by_id(db_session, owner_id) if owner_id else None
        if user is None or not user.is_active:
            task_logger.info("Chat %s moved on or has no active owner", session_id)
            return
        user_token = CURRENT_USER_ID_CONTEXTVAR.set(str(user.id))
        try:
            setup = prepare_chat_turn(
                new_msg_req=SendMessageRequest(
                    message="",
                    chat_session_id=session_id,
                    parent_message_id=response_id,
                    accepts_follow_ups=True,
                ),
                user=user,
                llm_overrides=None,
                request_rebuild=True,
            )
            llm = setup.responses[0].llm
            agent, feature = create_chat_agent(
                setup,
                user,
                0,
                CancellationSignal(),
                load_settings().auto_detect_search_filters is not False,
                with_subagents=True,
            )
            step_request = agent.step_request(max_steps=feature.max_steps)
            # Another model configuration, endpoint or request head would
            # not read the cache entry.
            if prompt_cache_digest(step_request, llm.config) != request_digest:
                task_logger.info(
                    "Chat %s would send another request head or model; its cache "
                    "entry does not apply",
                    session_id,
                )
                return
            with get_session_with_current_tenant() as db_session:
                if latest_chat_response(db_session, session_id, response_id) is None:
                    task_logger.info("Chat %s moved on", session_id)
                    return
            remaining = deadline - COMPACTION_START_MARGIN_SECONDS - time.time()
            if remaining <= 0:
                task_logger.info("The cache entry of chat %s expires", session_id)
                return
            with trace(
                "chat_cache_expiry_compaction",
                group_id=str(session_id),
                metadata=ChatTraceMetadata(
                    chat_session_id=str(session_id),
                    user_id=setup.user_identity.user_id,
                ).model_dump(),
            ):
                checkpoint = compact_history(
                    llm,
                    agent.state.messages,
                    setup.checkpoint,
                    agent.generation_context.model_copy(
                        update={"total_timeout_s": remaining}
                    ),
                    step_request=step_request,
                    batch_fallback=False,
                    budget=context_budget(
                        llm, prompt_tokens=prompt_tokens, token_scale=token_scale
                    ),
                )
        finally:
            CURRENT_USER_ID_CONTEXTVAR.reset(user_token)
        with get_session_with_current_tenant() as db_session:
            response = find_response__no_commit(db_session, response_id)
            if response is None:
                return
            save_summary__no_commit(db_session, response, checkpoint)
            db_session.commit()
    except ContextLimitError as error:
        task_logger.info("Chat %s was not compacted: %s", session_id, error)
    except OnyxError as error:
        if error.error_code is not OnyxErrorCode.RATE_LIMITED:
            task_logger.exception(
                "Compaction before cache expiry failed for chat %s", session_id
            )
        else:
            task_logger.info("The owner of chat %s is over a usage limit", session_id)
    except Exception:
        task_logger.exception(
            "Compaction before cache expiry failed for chat %s", session_id
        )
