"""Compact idle chats shortly before their prompt cache entries expire
(`chat/cache_expiry.py`)."""

import time
from datetime import UTC, datetime
from uuid import UUID

from celery import Task, shared_task
from celery.utils.log import get_task_logger

from onyx.agents.compaction import ContextLimitError, compact_history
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
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal
from onyx.server.query_and_chat.models import SendMessageRequest
from onyx.server.settings.store import load_settings
from onyx.tracing.framework.create import ChatTraceMetadata, trace
from shared_configs.contextvars import CURRENT_USER_ID_CONTEXTVAR

task_logger = get_task_logger(__name__)

# One drain reads at most this many markers. Each drain scans from the start
# of the set, so markers past the limit wait until earlier ones leave it.
MAX_DRAINED_MARKERS = 10_000
# The summary request must reach the provider before the entry expires, and
# a request can wait this long in the client before it is sent.
COMPACTION_START_MARGIN_SECONDS = 10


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
    one set; a marker goes to the drain whose removal claims it."""
    cache = get_shared_cache_backend()
    members = cache.set_members(CACHE_EXPIRY_MARKERS_KEY, limit=MAX_DRAINED_MARKERS)
    markers: list[CacheExpiryMarker] = []
    for member in members:
        try:
            markers.append(CacheExpiryMarker.from_member(member))
        except ValueError:
            task_logger.warning("Dropping an unreadable cache expiry marker")
            cache.set_remove(CACHE_EXPIRY_MARKERS_KEY, member)
    due, expired = triage_expiry_markers(markers, time.time())
    task_logger.info(
        "Cache expiry markers: read=%d (limit %d) due=%d expired=%d",
        len(members),
        MAX_DRAINED_MARKERS,
        len(due),
        len(expired),
    )
    for marker in expired:
        cache.set_remove(CACHE_EXPIRY_MARKERS_KEY, marker.member())
    for marker in due:
        # Removed before the send: a lost send skips one compaction, and a
        # repeated send would pay for two.
        if not cache.set_remove(CACHE_EXPIRY_MARKERS_KEY, marker.member()):
            continue
        self.app.send_task(
            OnyxCeleryTask.COMPACT_CHAT_BEFORE_CACHE_EXPIRY,
            kwargs={
                "tenant_id": marker.tenant_id,
                "chat_session_id": str(marker.chat_session_id),
                "response_id": marker.response_id,
                "request_digest": marker.request_digest,
                "deadline": marker.deadline,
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
    request_digest: str,
    deadline: int,
) -> None:
    """Save a summary of the chat on its latest response, from the request
    that the chat's next turn would send, so the summary reads the prompt
    cache entry before it expires at `deadline` (epoch seconds). Best
    effort: the task skips a chat that moved on or a request whose head
    differs from `request_digest`, and a failure is logged and ends it."""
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
        # Usage records charge the compaction to the chat's user.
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
                raise RuntimeError("Bug: a request rebuild prepares no deep research")
            step_request = agent.step_request(max_steps=feature.max_steps)
            if step_request.head_digest() != request_digest:
                task_logger.info(
                    "Chat %s would send another request head; its cache entry "
                    "does not apply",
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
