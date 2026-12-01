"""A chat turn on a model with a cache lifetime marks the chat, and the
compaction task saves a summary that the next turn loads, unless the chat
moved on."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.chat_compaction.tasks import (
    compact_chat_before_cache_expiry,
)
from onyx.cache.factory import get_shared_cache_backend
from onyx.chat.cache_expiry import CACHE_EXPIRY_MARKERS_KEY
from onyx.chat.models import AnswerStreamPart, CacheExpiryMarker
from onyx.chat.process_message import handle_stream_message_objects
from onyx.configs.constants import MessageType
from onyx.db.chat import (
    delete_chat_session,
    find_summary_for_branch,
    load_message_branch,
)
from onyx.db.models import ChatMessage, ChatSession, User
from onyx.llm.interfaces import GenerationContext, LLMConfig
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.model_request import ChatCompletionMessage
from onyx.llm.model_response import Delta, ModelResponseStream
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    GenerationRequestParams,
    ReasoningEffort,
    TextContent,
    Usage,
)
from onyx.llm.multi_llm import LitellmLLM
from onyx.prompts.compression_prompts import AGENT_COMPACTION_PROMPT
from onyx.server.query_and_chat.models import (
    MessageResponseIDInfo,
    SendMessageRequest,
)
from onyx.tracing.flows import LLMFlow
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.answer.stream_test_utils import (
    create_chat_session,
    final_answer,
)
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user
from tests.unit.onyx.agents.fakes import ScriptedLLM
from tests.utils.secret_names import TestSecret

# The provider reports a long cached prefix, so compaction pays.
CACHED_TOKENS = 150_000
EARLIER_QUESTION = "The launch code is CEDAR-7919. Write the background."
# Longer than the kept tail, so compaction summarizes the first exchange.
EARLIER_ANSWER = "Background noted. " + "Launch background detail. " * 12000


class CachedClaude(ScriptedLLM):
    """Claude whose chat requests report a long cached prefix, and whose
    summaries the test scripts."""

    def __init__(self, steps: list[Delta], summary: str) -> None:
        super().__init__(steps, max_input_tokens=200_000, family=ToolFamily.CLAUDE)
        self.summary = summary
        self.summaries: list[GenerationRequest] = []

    @property
    def config(self) -> LLMConfig:
        return super().config.model_copy(
            update={"model_provider": "anthropic", "model_name": "claude-haiku-4-5"}
        )

    def stream_raw(
        self, prompt: list[ChatCompletionMessage], *args: Any, **kwargs: Any
    ) -> Iterator[ModelResponseStream]:
        kwargs["operation"].request_params = GenerationRequestParams(
            model_name=self.config.model_name,
            model_provider=self.config.model_provider,
            reasoning_effort=ReasoningEffort.AUTO,
            max_tokens=None,
            sent_kwargs={},
        )
        for chunk in super().stream_raw(prompt, *args, **kwargs):
            yield chunk.model_copy(
                update={
                    "usage": Usage(
                        prompt_tokens=CACHED_TOKENS + 50,
                        completion_tokens=50,
                        total_tokens=CACHED_TOKENS + 100,
                        cache_read_input_tokens=CACHED_TOKENS - 2000,
                        cache_creation_input_tokens=2000,
                    )
                }
            )

    def invoke(
        self,
        request: GenerationRequest,
        context: GenerationContext | None = None,  # noqa: ARG002
    ) -> AssistantMessage:
        self.summaries.append(request)
        return AssistantMessage(content=[TextContent(text=self.summary)])


def _send(text: str, session: ChatSession, user: User) -> list[AnswerStreamPart]:
    # The web client accepts follow-ups; a turn without them does not qualify.
    return list(
        handle_stream_message_objects(
            new_msg_req=SendMessageRequest(
                message=text, chat_session_id=session.id, accepts_follow_ups=True
            ),
            user=user,
        )
    )


def _response_id(parts: list[AnswerStreamPart]) -> int:
    return next(
        part for part in parts if isinstance(part, MessageResponseIDInfo)
    ).reserved_assistant_message_id


def _markers(chat_session_id: UUID) -> list[CacheExpiryMarker]:
    return [
        marker
        for marker in (
            CacheExpiryMarker.from_member(member)
            for member in get_shared_cache_backend().set_members(
                CACHE_EXPIRY_MARKERS_KEY, limit=10_000
            )
        )
        if marker.chat_session_id == chat_session_id
    ]


def _summaries(db_session: Session, chat_session_id: UUID) -> list[ChatMessage]:
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(ChatMessage).where(
                ChatMessage.chat_session_id == chat_session_id,
                ChatMessage.message_type == MessageType.SUMMARY,
            )
        )
    )


@pytest.mark.usefixtures("mock_external_deps", "initialize_file_store")
@pytest.mark.parametrize("moved_on", [False, True], ids=["idle", "moved-on"])
def test_idle_chat_is_compacted_before_its_cache_expires(
    db_session: Session, moved_on: bool
) -> None:
    user = create_test_user(db_session, "cache-expiry")
    session = create_chat_session(db_session, user)
    # A named chat is not auto-named, so no other request reads the model.
    session.description = "Launch planning"
    db_session.commit()
    model = CachedClaude(
        [
            Delta(content=EARLIER_ANSWER),
            Delta(content="The plan is ready."),
            Delta(content="The code is CEDAR-7919."),
        ],
        summary="The user gave launch code CEDAR-7919 with long background.",
    )
    try:
        with patch("onyx.chat.process_message.get_llm_for_persona", return_value=model):
            assert (
                final_answer(_send(EARLIER_QUESTION, session, user)) == EARLIER_ANSWER
            )
            latest = _send("Prepare the launch plan.", session, user)
            assert final_answer(latest) == "The plan is ready."
            response_id = _response_id(latest)

            marker = next(
                marker
                for marker in _markers(session.id)
                if marker.response_id == response_id
            )
            assert marker.lifetime_seconds == 300
            assert marker.tenant_id == get_current_tenant_id()

            if moved_on:
                assert (
                    final_answer(_send("What is the code?", session, user))
                    == "The code is CEDAR-7919."
                )
            compact_chat_before_cache_expiry.run(
                tenant_id=get_current_tenant_id(),
                chat_session_id=str(session.id),
                response_id=response_id,
            )
            summaries = _summaries(db_session, session.id)
            if moved_on:
                assert not model.summaries
                assert not summaries
                return

            # The summary request extends the next turn's request.
            assert len(model.summaries) == 1
            request = model.summaries[0]
            assert request.tools
            assert request.messages[-1].text == AGENT_COMPACTION_PROMPT.format(
                summary_tokens=2048
            )
            assert len(summaries) == 1
            assert summaries[0].parent_message_id == response_id
            history, _ = load_message_branch(session.id, response_id, db_session)
            assert find_summary_for_branch(db_session, history) == summaries[0]

            assert (
                final_answer(_send("What is the code?", session, user))
                == "The code is CEDAR-7919."
            )
            prompt = "\n".join(
                message.model_dump_json() for message in model.requests[-1]["prompt"]
            )
            assert model.summary in prompt
            assert EARLIER_ANSWER not in prompt
    finally:
        cache = get_shared_cache_backend()
        for marker in _markers(session.id):
            cache.set_remove(CACHE_EXPIRY_MARKERS_KEY, marker.member())
        db_session.rollback()
        delete_chat_session(user.id, session.id, db_session, hard_delete=True)
        delete_test_user(db_session, user)
        db_session.commit()


class SummaryRecordingClaude(LitellmLLM):
    summaries: list[AssistantMessage]

    def invoke(
        self, request: GenerationRequest, context: GenerationContext | None = None
    ) -> AssistantMessage:
        response = super().invoke(request, context)
        if context is not None and context.flow == LLMFlow.CHAT_HISTORY_SUMMARIZATION:
            self.summaries.append(response)
        return response


@pytest.mark.secrets(TestSecret.ANTHROPIC_API_KEY)
@pytest.mark.usefixtures("mock_external_deps", "initialize_file_store")
def test_rebuilt_request_reads_the_prompt_cache_of_the_last_turn(
    db_session: Session, test_secrets: dict[TestSecret, str]
) -> None:
    user = create_test_user(db_session, "cache-expiry-live")
    session = create_chat_session(db_session, user)
    session.description = "Customs ledgers"
    db_session.commit()
    # The kept tail is a fifth of the limit, so the second ledger keeps the
    # first exchange out of it.
    model = SummaryRecordingClaude(
        api_key=test_secrets[TestSecret.ANTHROPIC_API_KEY],
        model_provider="anthropic",
        model_name="claude-haiku-4-5",
        max_input_tokens=60_000,
        temperature=0,
    )
    model.summaries = []
    # A unique prefix keeps earlier runs' cache entries out of the measurement.
    run = uuid4().hex

    def ledger(name: str, entries: int) -> str:
        return "\n".join(
            f"{name} ledger {run} entry {index}: shipment {index * 7919 + 12345} cleared customs."
            for index in range(entries)
        )

    try:
        with patch("onyx.chat.process_message.get_llm_for_persona", return_value=model):
            final_answer(
                _send(
                    f"{ledger('North', 300)}\n\nHow many North entries are there? One sentence.",
                    session,
                    user,
                )
            )
            latest = _send(
                f"{ledger('South', 450)}\n\nHow many South entries are there? One sentence.",
                session,
                user,
            )
            final_answer(latest)
            compact_chat_before_cache_expiry.run(
                tenant_id=get_current_tenant_id(),
                chat_session_id=str(session.id),
                response_id=_response_id(latest),
            )
        assert len(model.summaries) == 1
        usage = model.summaries[0].usage
        assert usage is not None
        print("Compaction usage:", usage.model_dump())
        # prompt_tokens includes the cached tokens that were read.
        assert usage.cache_read_input_tokens >= 0.8 * usage.prompt_tokens
        assert len(_summaries(db_session, session.id)) == 1
    finally:
        cache = get_shared_cache_backend()
        for marker in _markers(session.id):
            cache.set_remove(CACHE_EXPIRY_MARKERS_KEY, marker.member())
        db_session.rollback()
        delete_chat_session(user.id, session.id, db_session, hard_delete=True)
        delete_test_user(db_session, user)
        db_session.commit()
