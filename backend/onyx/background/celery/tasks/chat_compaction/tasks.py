"""Compact idle chats shortly before their prompt cache entries expire
(`chat/cache_expiry.py`)."""

import time
from datetime import UTC, datetime
from uuid import UUID

from celery import Task, shared_task
from celery.utils.log import get_task_logger

from onyx.agents.compaction import compact_history
from onyx.cache.factory import get_shared_cache_backend
from onyx.chat.agent import ChatFeature
from onyx.chat.cache_expiry import CACHE_EXPIRY_MARKERS_KEY, triage_expiry_markers
from onyx.chat.execution import create_chat_agent
from onyx.chat.models import CacheExpiryMarker
from onyx.chat.process_message import prepare_chat_turn
from onyx.configs.constants import (
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.chat import latest_chat_response
from onyx.db.chat_response import find_response__no_commit, save_summary__no_commit
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.users import fetch_user_by_id
from onyx.llm.cancellation import CancellationSignal
from onyx.server.query_and_chat.models import SendMessageRequest
from onyx.server.settings.store import load_settings
from onyx.tracing.framework.create import ChatTraceMetadata, trace

task_logger = get_task_logger(__name__)

# One drain reads at most this many markers; the rest wait for the next one.
MAX_DRAINED_MARKERS = 10_000


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.DRAIN_CHAT_CACHE_EXPIRY,
    bind=True,
    ignore_result=True,
)
def drain_chat_cache_expiry(
    self: Task,
    *,
    tenant_id: str | None = None,  # noqa: ARG001
) -> None:
    """Send a compaction for each chat whose cache entry expires soon, and
    drop the markers of entries that expired. Markers of every tenant share
    one set."""
    cache = get_shared_cache_backend()
    markers: list[CacheExpiryMarker] = []
    for member in cache.set_members(
        CACHE_EXPIRY_MARKERS_KEY, limit=MAX_DRAINED_MARKERS
    ):
        try:
            markers.append(CacheExpiryMarker.from_member(member))
        except ValueError:
            task_logger.warning("Dropping an unreadable cache expiry marker")
            cache.set_remove(CACHE_EXPIRY_MARKERS_KEY, member)
    due, expired = triage_expiry_markers(markers, time.time())
    for marker in expired:
        cache.set_remove(CACHE_EXPIRY_MARKERS_KEY, marker.member())
    for marker in due:
        # Removed first: a lost send skips one compaction, and a repeated
        # send would pay for two.
        cache.set_remove(CACHE_EXPIRY_MARKERS_KEY, marker.member())
        self.app.send_task(
            OnyxCeleryTask.COMPACT_CHAT_BEFORE_CACHE_EXPIRY,
            kwargs={
                "tenant_id": marker.tenant_id,
                "chat_session_id": str(marker.chat_session_id),
                "response_id": marker.response_id,
            },
            queue=OnyxCeleryQueues.CHAT_COMPACTION,
            priority=OnyxCeleryPriority.MEDIUM,
            # After the entry expires, the compaction no longer reads it.
            expires=datetime.fromtimestamp(marker.deadline, UTC),
        )


@shared_task(
    name=OnyxCeleryTask.COMPACT_CHAT_BEFORE_CACHE_EXPIRY,
    ignore_result=True,
)
def compact_chat_before_cache_expiry(
    *,
    tenant_id: str,  # noqa: ARG001
    chat_session_id: str,
    response_id: int,
) -> None:
    """Save a summary of the chat on its latest response, from the request
    that the chat's next turn would send, so the summary reads the prompt
    cache. Best effort: the task skips a chat that moved on, and a failure
    is logged and ends it."""
    session_id = UUID(chat_session_id)
    try:
        with get_session_with_current_tenant() as db_session:
            response = latest_chat_response(db_session, session_id, response_id)
            owner_id = response.chat_session.user_id if response else None
            user = fetch_user_by_id(db_session, owner_id) if owner_id else None
            model_name = (
                (response.request_params or {}).get("model_name") if response else None
            )
        if user is None or not user.is_active:
            task_logger.info("Chat %s moved on or has no active owner", session_id)
            return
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
        # Another model has no cache entry of this chat to read.
        if llm.config.model_name != model_name:
            task_logger.info("Chat %s now runs another model", session_id)
            return
        agent, feature = create_chat_agent(
            setup,
            user,
            0,
            CancellationSignal(),
            load_settings().auto_detect_search_filters is not False,
            with_subagents=True,
        )
        if not isinstance(feature, ChatFeature):
            return
        with trace(
            "chat",
            group_id=str(session_id),
            metadata=ChatTraceMetadata(
                chat_session_id=str(session_id),
                user_id=setup.user_identity.user_id,
            ).model_dump(),
        ):
            step_request = agent.step_request(max_steps=feature.max_steps)
            with get_session_with_current_tenant() as db_session:
                if latest_chat_response(db_session, session_id, response_id) is None:
                    task_logger.info("Chat %s moved on", session_id)
                    return
            checkpoint = compact_history(
                llm,
                agent.state.messages,
                setup.checkpoint,
                agent.generation_context,
                step_request=step_request,
                batch_fallback=False,
            )
        with get_session_with_current_tenant() as db_session:
            response = find_response__no_commit(db_session, response_id)
            if response is None:
                return
            save_summary__no_commit(db_session, response, checkpoint)
            db_session.commit()
    except Exception:
        task_logger.exception(
            "Compaction before cache expiry failed for chat %s", session_id
        )
