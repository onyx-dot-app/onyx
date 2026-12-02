"""A chat turn on a model with a cache lifetime sends a delayed compaction
task, and the task saves a summary that the next turn loads, unless the chat
moved on."""

import time
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.agents.compaction import ContextLimitError
from onyx.background.celery.tasks.chat_compaction import tasks
from onyx.background.celery.tasks.chat_compaction.tasks import (
    compact_chat_before_cache_expiry,
)
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.cache.factory import get_cache_backend
from onyx.chat.cache_expiry import COMPACTION_LEAD_SECONDS
from onyx.chat.execution import construct_chat_tools
from onyx.chat.models import AnswerStreamPart
from onyx.chat.process_message import handle_stream_message_objects, prepare_chat_turn
from onyx.configs.constants import MessageType, OnyxCeleryQueues, OnyxCeleryTask
from onyx.db.chat import find_summary_for_branch, load_message_branch
from onyx.db.enums import IncognitoRecordMode
from onyx.db.models import ChatMessage, ChatSession, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal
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
from onyx.server.features.build.sandbox.file_copy_state import copy_generation_key
from onyx.server.query_and_chat.models import (
    MessageResponseIDInfo,
    SendMessageRequest,
)
from onyx.tracing.flows import LLMFlow
from shared_configs.contextvars import get_current_tenant_id, get_current_user_id
from tests.external_dependency_unit.answer.stream_test_utils import (
    create_chat_session,
    final_answer,
)
from tests.external_dependency_unit.conftest import MakeTestUser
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

    def __init__(
        self,
        steps: list[Delta],
        summary: str,
        model_name: str = "claude-haiku-4-5",
    ) -> None:
        super().__init__(steps, max_input_tokens=200_000, family=ToolFamily.CLAUDE)
        self.summary = summary
        self.model_name = model_name
        self.model_configuration_id = 1
        self.summaries: list[GenerationRequest] = []
        self.summary_contexts: list[tuple[str | None, float | None]] = []

    @property
    def config(self) -> LLMConfig:
        return super().config.model_copy(
            update={
                "model_provider": "anthropic",
                "model_name": self.model_name,
                "model_configuration_id": self.model_configuration_id,
            }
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
        context: GenerationContext | None = None,
    ) -> AssistantMessage:
        self.summaries.append(request)
        # Who the usage records charge, and the call's time budget.
        self.summary_contexts.append(
            (get_current_user_id(), context.total_timeout_s if context else None)
        )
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


def _ids(parts: list[AnswerStreamPart]) -> MessageResponseIDInfo:
    return next(part for part in parts if isinstance(part, MessageResponseIDInfo))


def _response_id(parts: list[AnswerStreamPart]) -> int:
    return _ids(parts).reserved_assistant_message_id


@pytest.fixture(autouse=True)
def sent() -> Iterator[MagicMock]:
    """The tasks that turn ends send, without a broker."""
    with patch.object(client_app, "send_task") as send_task:
        yield send_task


def _sends(sent: MagicMock, response_id: int) -> list[Any]:
    return [
        call
        for call in sent.call_args_list
        if call.args == (OnyxCeleryTask.COMPACT_CHAT_BEFORE_CACHE_EXPIRY,)
        and call.kwargs["kwargs"]["response_id"] == response_id
    ]


def _compaction(sent: MagicMock, response_id: int) -> dict[str, Any]:
    (call,) = _sends(sent, response_id)
    kwargs: dict[str, Any] = call.kwargs["kwargs"]
    return kwargs


def _run_task(kwargs: dict[str, Any], **overrides: Any) -> None:
    # Typed loosely: celery's stubs do not know the task's keyword arguments.
    task: Any = compact_chat_before_cache_expiry
    task.run(**{**kwargs, **overrides})


def _chat(
    db_session: Session, make_test_user: MakeTestUser, name: str
) -> tuple[User, ChatSession]:
    user = make_test_user(name)
    session = create_chat_session(db_session, user)
    # A named chat is not auto-named, so no other request reads the model.
    session.description = "Launch planning"
    db_session.commit()
    return user, session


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


def _model(*answers: str) -> CachedClaude:
    return CachedClaude(
        [Delta(content=EARLIER_ANSWER), *(Delta(content=text) for text in answers)],
        summary="The user gave launch code CEDAR-7919 with long background.",
    )


@pytest.mark.usefixtures("mock_external_deps", "initialize_file_store")
@pytest.mark.parametrize("moved_on", [False, True], ids=["idle", "moved-on"])
def test_idle_chat_is_compacted_before_its_cache_expires(
    db_session: Session,
    make_test_user: MakeTestUser,
    sent: MagicMock,
    moved_on: bool,
) -> None:
    user, session = _chat(db_session, make_test_user, "cache-expiry")
    model = _model("The plan is ready.", "The code is CEDAR-7919.")
    with patch("onyx.chat.process_message.get_llm_for_persona", return_value=model):
        assert final_answer(_send(EARLIER_QUESTION, session, user)) == EARLIER_ANSWER
        sent_at = time.time()
        latest = _send("Prepare the launch plan.", session, user)
        assert final_answer(latest) == "The plan is ready."
        response_id = _response_id(latest)
        (call,) = _sends(sent, response_id)
        kwargs = call.kwargs["kwargs"]
        assert kwargs["tenant_id"] == get_current_tenant_id()
        assert kwargs["chat_session_id"] == str(session.id)
        # The 300 s Claude entry counts from the turn's last request.
        assert sent_at - 1 <= kwargs["deadline"] - 300 <= time.time()
        assert call.kwargs["queue"] == OnyxCeleryQueues.CHAT_COMPACTION
        assert call.kwargs["expires"] == datetime.fromtimestamp(kwargs["deadline"], UTC)
        countdown = call.kwargs["countdown"]
        assert 0 < countdown <= kwargs["deadline"] - COMPACTION_LEAD_SECONDS - sent_at

        if moved_on:
            assert (
                final_answer(_send("What is the code?", session, user))
                == "The code is CEDAR-7919."
            )
        # The entry expires in 40 s, which bounds the summary call.
        _run_task(kwargs, deadline=int(time.time()) + 40)
        summaries = _summaries(db_session, session.id)
        if moved_on:
            assert not model.summaries
            assert not summaries
            return

        # The summary request extends the next turn's request.
        assert len(model.summaries) == 1
        charged_user, timeout = model.summary_contexts[0]
        assert charged_user == str(user.id)
        assert timeout is not None and timeout <= 30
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


@pytest.mark.usefixtures("mock_external_deps", "initialize_file_store")
@pytest.mark.parametrize(
    "change",
    [
        "deleted",
        "branch-switch",
        "model-switch",
        "provider-switch",
        "instructions",
        "request-head",
        "deadline",
        "uncacheable",
        "rate-limited",
    ],
)
def test_compaction_skips_a_chat_whose_cache_entry_no_longer_applies(
    db_session: Session,
    make_test_user: MakeTestUser,
    sent: MagicMock,
    change: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user, session = _chat(db_session, make_test_user, "cache-expiry-skip")
    model = _model("The plan is ready.", "The revised plan is ready.")
    # Project and agent instructions reach the request as a user message
    # before the conversation.
    instructions = "Write for the launch team."
    with (
        patch("onyx.chat.process_message.get_llm_for_persona", return_value=model),
        patch(
            "onyx.chat.process_message.combine_chat_instructions",
            side_effect=lambda *_: instructions,
        ),
    ):
        final_answer(_send(EARLIER_QUESTION, session, user))
        latest = _send("Prepare the launch plan.", session, user)
        final_answer(latest)
        kwargs = _compaction(sent, _response_id(latest))
        overrides: dict[str, Any] = {}
        if change == "deleted":
            session.deleted = True
            db_session.commit()
        elif change == "branch-switch":
            question_id = _ids(latest).user_message_id
            regenerated = list(
                handle_stream_message_objects(
                    new_msg_req=SendMessageRequest(
                        message="Prepare the launch plan.",
                        chat_session_id=session.id,
                        parent_message_id=question_id,
                        accepts_follow_ups=True,
                    ),
                    user=user,
                )
            )
            final_answer(regenerated)
            kwargs = _compaction(sent, _response_id(regenerated))
            # The user selects the first answer again.
            question = db_session.get(ChatMessage, question_id)
            assert question is not None
            question.latest_child_message_id = _response_id(latest)
            db_session.commit()
        elif change == "request-head":
            overrides["request_digest"] = "0" * 16
        elif change == "deadline":
            overrides["deadline"] = int(time.time())
        if change == "model-switch":
            model.model_name = "claude-sonnet-4-5"
        elif change == "provider-switch":
            # The same model through another saved provider configuration.
            model.model_configuration_id = 2
        elif change == "instructions":
            instructions = "Write for the finance team."
        with (
            patch.object(
                tasks,
                "compact_history",
                side_effect=ContextLimitError("The cache cannot be read")
                if change == "uncacheable"
                else tasks.compact_history,
            ),
            patch(
                "onyx.chat.process_message.check_token_rate_limits",
                side_effect=OnyxError(OnyxErrorCode.RATE_LIMITED, "Over budget")
                if change == "rate-limited"
                else None,
            ),
        ):
            _run_task(kwargs, **overrides)
    assert not model.summaries
    assert not _summaries(db_session, session.id)
    # An expected outcome, not a failure.
    assert not [record for record in caplog.records if record.levelname == "ERROR"]


@pytest.mark.usefixtures("mock_external_deps", "initialize_file_store")
def test_no_task_when_compaction_would_summarize_only_the_first_question(
    db_session: Session, make_test_user: MakeTestUser, sent: MagicMock
) -> None:
    user, session = _chat(db_session, make_test_user, "cache-expiry-short-tail")
    # A long first question and a short exchange after it: the kept tail
    # holds everything after the question, so the summary would hold no
    # model output to anchor the cache-reading request.
    model = CachedClaude(
        [Delta(content="Noted."), Delta(content="Entry 0.")],
        summary="Unused.",
    )
    with patch("onyx.chat.process_message.get_llm_for_persona", return_value=model):
        final_answer(_send("Ledger entry. " * 20000, session, user))
        final_answer(_send("Which entry is first?", session, user))
    assert not sent.call_args_list


@pytest.mark.usefixtures("mock_external_deps", "initialize_file_store")
@pytest.mark.parametrize("excluded", ["no-celery", "incognito", "unpaid"])
def test_no_task_for_a_turn_that_does_not_qualify(
    db_session: Session, make_test_user: MakeTestUser, sent: MagicMock, excluded: str
) -> None:
    user, session = _chat(db_session, make_test_user, "cache-expiry-excluded")
    if excluded == "incognito":
        session.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY
        db_session.commit()
    model = _model("The plan is ready.")
    with (
        patch("onyx.chat.process_message.get_llm_for_persona", return_value=model),
        patch("onyx.chat.cache_expiry.DISABLE_VECTOR_DB", excluded == "no-celery"),
        patch(
            "onyx.chat.cache_expiry.compaction_before_expiry_pays",
            return_value=excluded != "unpaid",
        ),
    ):
        final_answer(_send(EARLIER_QUESTION, session, user))
        final_answer(_send("Prepare the launch plan.", session, user))
    assert not sent.call_args_list


@pytest.mark.usefixtures("mock_external_deps", "initialize_file_store")
def test_a_rebuild_keeps_the_sandbox_copy_generation(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user, session = _chat(db_session, make_test_user, "cache-expiry-sandbox")
    model = _model()
    cache = get_cache_backend()
    key = copy_generation_key(session.id)
    try:
        with patch("onyx.chat.process_message.get_llm_for_persona", return_value=model):
            latest = _send(EARLIER_QUESTION, session, user)
            setup = prepare_chat_turn(
                new_msg_req=SendMessageRequest(
                    message="",
                    chat_session_id=session.id,
                    parent_message_id=_response_id(latest),
                    accepts_follow_ups=True,
                ),
                user=user,
                llm_overrides=None,
                request_rebuild=True,
            ).model_copy(update={"sandbox_tools": True})
        before = cache.get(key)
        tools, turn = construct_chat_tools(setup, user, 0, CancellationSignal(), False)
        assert turn is not None and any(tool.name for tool in tools)
        assert cache.get(key) == before
        # A turn that runs its tools takes the next generation.
        construct_chat_tools(
            setup.model_copy(update={"request_rebuild": False}),
            user,
            0,
            CancellationSignal(),
            False,
        )
        assert cache.get(key) != before
    finally:
        cache.delete(key)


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
    db_session: Session,
    make_test_user: MakeTestUser,
    sent: MagicMock,
    test_secrets: dict[TestSecret, str],
) -> None:
    user, session = _chat(db_session, make_test_user, "cache-expiry-live")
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

    with (
        patch("onyx.chat.process_message.get_llm_for_persona", return_value=model),
        # Too short to pay; the task still carries the last request's digest.
        patch(
            "onyx.chat.cache_expiry.compaction_before_expiry_pays",
            return_value=True,
        ),
    ):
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
        # The rebuilt request's head matches the head the turn sent.
        _run_task(_compaction(sent, _response_id(latest)))
    assert len(model.summaries) == 1
    usage = model.summaries[0].usage
    assert usage is not None
    print("Compaction usage:", usage.model_dump())
    # prompt_tokens includes the cached tokens that were read.
    assert usage.cache_read_input_tokens >= 0.8 * usage.prompt_tokens
    assert len(_summaries(db_session, session.id)) == 1
