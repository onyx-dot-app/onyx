"""Unit tests for multi-model streaming validation and DB helpers.

These are pure unit tests — no real database or LLM calls required.
The validation logic in handle_multi_model_stream fires before any external
calls, so we can trigger it with lightweight mocks.
"""

import asyncio
import contextvars
import threading
import time
from collections.abc import Callable, Generator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager, nullcontext
from datetime import timedelta
from typing import Any, cast
from unittest.mock import ANY, MagicMock, patch
from uuid import uuid4

import pytest
from litellm.exceptions import ContextWindowExceededError
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from onyx.agents.agent_coordination import AgentCoordinator
from onyx.agents.events import AgentEvent
from onyx.agents.models import (
    AgentState,
    ExecutionCheckpoint,
    RunFailureKind,
    RunProgress,
    RunState,
    RunStatus,
)
from onyx.agents.runtime import Agent, Run
from onyx.agents.tools import AgentTool, InputMode, PendingToolInput
from onyx.chat.agent import ChatFeature
from onyx.chat.checkpoint import CheckpointVersionError
from onyx.chat.emitter import Emitter
from onyx.chat.errors import EmptyLLMResponseError, chat_error
from onyx.chat.execution import (
    ChatTurnExecution,
    chat_turn_work,
    create_chat_agent,
    host_agent_work,
    start_chat_turn,
)
from onyx.chat.models import (
    PERSISTENCE_ERROR_MESSAGES,
    AnswerStreamPart,
    ChatFullResponse,
    ChatResponseOutcome,
    ChatResponseSnapshot,
    ChatTurnSetup,
    CreateChatSessionID,
    PersistenceStatus,
    ReservedChatResponse,
)
from onyx.chat.persistence import ChatResponsePersistence
from onyx.chat.presentation import replay_response
from onyx.chat.process_message import (
    _stream_chat_turn,
    gather_stream_full,
)
from onyx.chat.run_store import (
    RESUME_FAILED_MESSAGE,
    RESUME_UPDATED_MESSAGE,
    ChatRunStore,
)
from onyx.chat.stream_buffer import (
    ChatStream,
    StreamBufferWriter,
    StreamChunkRead,
    read_stream_chunks,
)
from onyx.configs.constants import MessageType
from onyx.db.chat import set_preferred_response__no_commit
from onyx.db.enums import IncognitoRecordMode
from onyx.db.models import ChatMessage, ChatSession, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.models import ContextFileMetadata, ExtractedContextFiles
from onyx.llm.cancellation import (
    CancellationSignal,
    cancellation_scope,
    current_cancellation,
)
from onyx.llm.exceptions import ClassifiedLLMError
from onyx.llm.interfaces import LLM, GenerationContext, LLMConfig, LLMUserIdentity
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    TextContent,
    ToolCall,
    ToolChoiceOptions,
    ToolDefinition,
)
from onyx.llm.override_models import LLMOverride
from onyx.server.query_and_chat.models import (
    MessageResponseIDInfo,
    ModelResponseSlot,
    MultiModelMessageResponseIDInfo,
    SendMessageRequest,
)
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    AgentResponseDelta,
    ChatHeartbeat,
    OverallStop,
    Packet,
    ReasoningStart,
    ReplayEnd,
    StreamingError,
)
from onyx.server.utils import get_json_line
from onyx.tools.models import CapabilityEntry
from onyx.tracing.flows import LLMFlow
from onyx.utils.threadpool_concurrency import (
    start_thread_future,
)
from onyx.utils.variable_functionality import global_version
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.unit.fakes import FakeCache
from tests.unit.onyx.agents.fakes import (
    FakeModelClient,
    FakeRunOwnership,
    FakeRunStore,
)

MODEL_REFUSAL_ERROR_CODE = "MODEL_REFUSAL"
CONTENT_FILTER_FINISH_REASON = "content_filter"


@pytest.fixture(autouse=True)
def _restore_ee_version() -> Generator[None, None, None]:
    """Reset EE global state after each test.

    Importing onyx.chat.process_message triggers set_is_ee_if_available()
    (via the celery client import chain).  Without this fixture, the EE flag stays
    True for the rest of the session and breaks unrelated tests that mock Confluence
    or other connectors and assume EE is disabled.
    """
    original = global_version._is_ee
    yield
    global_version._is_ee = original


@pytest.fixture(autouse=True)
def _search_selection_model() -> Generator[MagicMock, None, None]:
    with patch(
        "onyx.chat.execution.get_search_selection_llm",
        side_effect=lambda *, fallback, **_kwargs: fallback,
    ) as resolve:
        yield resolve


def _make_request(**kwargs: Any) -> SendMessageRequest:
    defaults: dict[str, Any] = {
        "message": "hello",
        "chat_session_id": uuid4(),
    }
    defaults.update(kwargs)
    return SendMessageRequest(**defaults)


def _make_override(provider: str = "openai", version: str = "gpt-4") -> LLMOverride:
    return LLMOverride(model_provider=provider, model_version=version)


def _first_from_stream(req: SendMessageRequest, overrides: list[LLMOverride]) -> Any:
    """Return the first item yielded by handle_multi_model_stream."""
    from onyx.chat.process_message import handle_multi_model_stream

    user = MagicMock()
    user.is_anonymous = False
    user.email = "test@example.com"

    gen = handle_multi_model_stream(req, user, overrides)
    return next(gen)


class TestRunMultiModelStreamValidation:
    def test_single_override_yields_error(self) -> None:
        """Exactly 1 override is not multi-model — yields StreamingError."""
        req = _make_request()
        result = _first_from_stream(req, [_make_override()])
        assert isinstance(result, StreamingError)
        assert "2-3" in result.error

    def test_four_overrides_yields_error(self) -> None:
        """4 overrides exceeds maximum — yields StreamingError."""
        req = _make_request()
        result = _first_from_stream(
            req,
            [
                _make_override("openai", "gpt-4"),
                _make_override("anthropic", "claude-3"),
                _make_override("google", "gemini-pro"),
                _make_override("cohere", "command-r"),
            ],
        )
        assert isinstance(result, StreamingError)
        assert "2-3" in result.error

    def test_zero_overrides_yields_error(self) -> None:
        """Empty override list yields StreamingError."""
        req = _make_request()
        result = _first_from_stream(req, [])
        assert isinstance(result, StreamingError)
        assert "2-3" in result.error

    def test_deep_research_yields_error(self) -> None:
        """deep_research=True is incompatible with multi-model — yields StreamingError."""
        req = _make_request(deep_research=True)
        result = _first_from_stream(
            req, [_make_override(), _make_override("anthropic", "claude-3")]
        )
        assert isinstance(result, StreamingError)
        assert "not supported" in result.error

    def test_exactly_two_overrides_is_minimum(self) -> None:
        """Boundary: 1 override yields error, 2 overrides passes validation."""
        req = _make_request()
        # 1 override must yield a StreamingError
        result = _first_from_stream(req, [_make_override()])
        assert isinstance(result, StreamingError), (
            "1 override should yield StreamingError"
        )
        # 2 overrides must NOT yield a validation StreamingError (may raise later due to
        # missing session, that's OK — validation itself passed)
        try:
            result2 = _first_from_stream(
                req, [_make_override(), _make_override("anthropic", "claude-3")]
            )
            if isinstance(result2, StreamingError) and "2-3" in result2.error:
                pytest.fail(
                    f"2 overrides should pass validation, got StreamingError: {result2.error}"
                )
        except Exception:
            pass  # Any non-validation error means validation passed


class TestSetPreferredResponseValidation:
    def test_user_message_not_found(self) -> None:
        db = MagicMock()
        db.get.return_value = None

        with pytest.raises(ValueError, match="not found"):
            set_preferred_response__no_commit(
                db, user_message_id=999, preferred_assistant_message_id=1
            )

    def test_wrong_message_type(self) -> None:
        """Cannot set preferred response on a non-USER message."""
        db = MagicMock()
        user_msg = MagicMock()
        user_msg.message_type = MessageType.ASSISTANT  # wrong type

        db.get.return_value = user_msg

        with pytest.raises(ValueError, match="not a user message"):
            set_preferred_response__no_commit(
                db, user_message_id=1, preferred_assistant_message_id=2
            )

    def test_assistant_message_not_found(self) -> None:
        db = MagicMock()
        user_msg = ChatMessage(
            message_type=MessageType.USER,
            last_summarized_message_id=None,
            chat_session=ChatSession(spawned_by_message_id=None),
        )

        # First call returns user_msg, second call (for assistant) returns None
        db.get.side_effect = [user_msg, None]

        with pytest.raises(ValueError, match="not found"):
            set_preferred_response__no_commit(
                db, user_message_id=1, preferred_assistant_message_id=2
            )

    @pytest.mark.parametrize(
        "message_type,same_session,parent_id,error",
        [
            (MessageType.USER, True, 1, "not an assistant message"),
            (MessageType.SYSTEM, True, 1, "not an assistant message"),
            (MessageType.ASSISTANT, False, 1, "not in the same chat session"),
            (MessageType.ASSISTANT, True, 999, "not a child"),
        ],
    )
    def test_invalid_response_leaves_selection_unchanged(
        self,
        message_type: MessageType,
        same_session: bool,
        parent_id: int,
        error: str,
    ) -> None:
        db = MagicMock()
        session_id = uuid4()
        user_msg = ChatMessage(
            id=1,
            message_type=MessageType.USER,
            chat_session_id=session_id,
            chat_session=ChatSession(spawned_by_message_id=None),
            preferred_response_id=3,
            latest_child_message_id=3,
        )
        candidate = ChatMessage(
            id=2,
            message_type=message_type,
            chat_session_id=session_id if same_session else uuid4(),
            parent_message_id=parent_id,
        )
        db.get.side_effect = [user_msg, candidate]

        with pytest.raises(ValueError, match=error):
            set_preferred_response__no_commit(
                db, user_message_id=1, preferred_assistant_message_id=2
            )

        assert user_msg.preferred_response_id == 3
        assert user_msg.latest_child_message_id == 3
        db.commit.assert_not_called()

    def test_valid_call_sets_preferred_response_id(self) -> None:
        db = MagicMock()
        session_id = uuid4()
        user_msg = ChatMessage(
            id=1,
            message_type=MessageType.USER,
            chat_session_id=session_id,
            chat_session=ChatSession(spawned_by_message_id=None),
            preferred_response_id=3,
            latest_child_message_id=3,
        )
        assistant_msg = ChatMessage(
            id=2,
            message_type=MessageType.ASSISTANT,
            chat_session_id=session_id,
            chat_session=ChatSession(spawned_by_message_id=None),
            parent_message_id=1,
        )
        db.get.side_effect = [user_msg, assistant_msg]

        set_preferred_response__no_commit(
            db, user_message_id=1, preferred_assistant_message_id=2
        )

        assert user_msg.preferred_response_id == 2
        assert user_msg.latest_child_message_id == 2
        db.commit.assert_not_called()


class TestLLMOverrideDisplayName:
    def test_display_name_defaults_none(self) -> None:
        override = LLMOverride(model_provider="openai", model_version="gpt-4")
        assert override.display_name is None

    def test_display_name_set(self) -> None:
        override = LLMOverride(
            model_provider="openai",
            model_version="gpt-4",
            display_name="GPT-4 Turbo",
        )
        assert override.display_name == "GPT-4 Turbo"

    def test_display_name_serializes(self) -> None:
        override = LLMOverride(
            model_provider="anthropic",
            model_version="claude-opus-4-6",
            display_name="Claude Opus",
        )
        d = override.model_dump()
        assert d["display_name"] == "Claude Opus"


def _make_setup(n_models: int = 1) -> MagicMock:
    """Chat setup with concrete values required by response preparation."""
    setup = MagicMock()
    setup.goal_run_settings = None
    setup.goal_checklist = None
    setup.automatic_goal_id = None
    setup.responses = []
    for index in range(n_models):
        llm = MagicMock(spec=LLM)
        llm.config = LLMConfig(
            model_provider="openai",
            model_name="test-model",
            max_input_tokens=32_000,
            temperature=0,
        )
        llm.redact_error.side_effect = lambda text: text
        setup.responses.append(
            ReservedChatResponse(
                llm=llm, message_id=1000 + index, display_name=f"model-{index}"
            )
        )
    setup.incognito_record_mode = None
    setup.sandbox_tools = False
    setup.mentions = []
    setup.has_chat_skills = False
    setup.resumed_response_id = None
    setup.cache.exists.return_value = False
    setup.admission.cache = setup.cache
    # Fields consumed by SearchToolConfig / CustomToolConfig / FileReaderToolConfig
    # constructors during model preparation — must be typed correctly for Pydantic.
    setup.new_msg_req.deep_research = False
    setup.is_deep_research = False
    setup.new_msg_req.internal_search_filters = None
    setup.new_msg_req.tool_options = None
    setup.new_msg_req.include_citations = True
    setup.search_params.project_id_filter = None
    setup.search_params.persona_id_filter = None
    setup.slack_context = None
    setup.available_files.user_file_ids = []
    setup.available_files.chat_file_ids = []
    setup.user_identity = LLMUserIdentity(
        user_id="test-user", session_id="test-session"
    )
    setup.preferred_tool = None
    setup.previous_run_id = None
    setup.checkpoint = None
    setup.messages = []
    setup.input_messages = []
    setup.chat_session_id = uuid4()
    setup.chat_session_project_id = None
    setup.user_message_id = 999
    setup.custom_tool_additional_headers = None
    setup.mcp_headers = None
    setup.argument_headers = {}
    setup.litellm_additional_headers = None
    setup.incognito_record_mode = None
    return setup


def _wait_for_stop() -> None:
    signal = current_cancellation()
    assert signal is not None
    stopped = threading.Event()
    with signal.on_cancel(stopped.set):
        assert stopped.wait(timeout=5)


def _chat_agent(agent: Agent, max_steps: int = 1) -> tuple[Agent, ChatFeature]:
    """`agent` with a chat feature that turn execution reads but the run does not use."""
    feature = ChatFeature(
        messages=[],
        tools=[],
        custom_agent_prompt=None,
        base_system_prompt="",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=None,
        llm=agent.llm,
    )
    feature.max_steps = max_steps
    return agent, feature


def _start_chat_turn(
    setup: ChatTurnSetup,
    user: User,
    response_future: Future[ChatResponseOutcome] | None = None,
    stream_buffer: StreamBufferWriter | None = None,
) -> ChatStream:
    with (
        patch("onyx.chat.execution.StreamBufferWriter", return_value=stream_buffer)
        if stream_buffer is not None
        else nullcontext()
    ):
        return start_chat_turn(setup, user, response_future)


def _launch_turn(turn: ChatTurnExecution) -> ChatStream:
    with patch("onyx.chat.execution.ChatTurnExecution", return_value=turn):
        return start_chat_turn(turn.setup, turn.user)


def _collect_chat_turn(setup: MagicMock) -> list:
    """Collect packets until chat delivery finishes."""

    reader = start_chat_turn(setup, MagicMock())
    try:
        return list(reader)
    finally:
        reader.close()


class TestRunModels:
    """Tests for merged chat delivery and response ownership.

    All external dependencies (LLM, DB, tools) are patched out.  Worker threads
    still run but return immediately since agent is mocked.
    """

    def test_selection_model_routes_tools_without_changing_answer_model(
        self, _search_selection_model: MagicMock
    ) -> None:
        from onyx.db.enums import IncognitoRecordMode

        setup = _make_setup(n_models=1)
        setup.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY
        setup.litellm_additional_headers = {"X-Request-ID": "fast-routing"}
        fast_llm = MagicMock()
        _search_selection_model.side_effect = None
        _search_selection_model.return_value = fast_llm

        with (
            patch("onyx.chat.agent.ChatFeature") as answer,
            patch("onyx.chat.execution.construct_tools", return_value=[]) as tools,
            patch(
                "onyx.chat.execution.get_llm_token_counter", return_value=lambda _: 0
            ),
        ):
            create_chat_agent(
                setup, MagicMock(), 0, CancellationSignal(), True, with_subagents=True
            )

        assert answer.call_args.kwargs["llm"] is setup.responses[0].llm
        assert tools.call_args.kwargs["llm"] is setup.responses[0].llm
        _search_selection_model.assert_not_called()
        assert tools.call_args.kwargs["selection_llm_factory"]() is fast_llm
        resolved = _search_selection_model.call_args.kwargs
        assert resolved["additional_headers"] == {"X-Request-ID": "fast-routing"}
        assert resolved["policy_fn"]("openai").model_kwargs == {"store": False}

    @pytest.mark.parametrize("n_models", [1, 2])
    def test_only_single_model_turns_offer_agent_tools(self, n_models: int) -> None:
        """Results follow one answer, so a multi-model turn starts no agents."""
        offered: list[bool] = []

        def create(*_args: object, with_subagents: bool, **_kwargs: object) -> None:
            offered.append(with_subagents)
            raise RuntimeError("Agent construction recorded")

        setup = _make_setup(n_models=n_models)
        setup.new_msg_req.accepts_follow_ups = True
        with patch("onyx.chat.execution.create_chat_agent", side_effect=create):
            reader = start_chat_turn(
                setup, MagicMock(), dispatch_pending_messages=lambda **_: None
            )
            try:
                list(reader)
            finally:
                reader.close()

        assert offered == [n_models == 1] * n_models

    def test_n1_overall_stop_from_llm_loop_passes_through(self) -> None:
        """OverallStop emitted by agent is passed through the drain loop unchanged."""

        def emit_stop(**kwargs: Any) -> None:
            kwargs["emitter"].emit(
                Packet(
                    placement=Placement(turn_index=0),
                    obj=OverallStop(stop_reason="finished"),
                )
            )

        with (
            patch_execution(side_effect=emit_stop),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db"),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            packets = _collect_chat_turn(_make_setup(n_models=1))

        stops = [
            p
            for p in packets
            if isinstance(p, Packet) and isinstance(p.obj, OverallStop)
        ]
        assert len(stops) == 1
        stop_obj = stops[0].obj
        assert isinstance(stop_obj, OverallStop)
        assert stop_obj.stop_reason == "finished"

    def test_a_published_stream_id_has_a_buffer_to_resume(self) -> None:
        """A resume that reads the stream ID as soon as it is published finds
        the empty buffer, not a missing one."""
        setup = _make_setup(n_models=1)
        setup.cache = setup.admission.cache = FakeCache()
        setup.stream_id = 7
        at_publish: list[StreamChunkRead | None] = []
        setup.admission.publish.side_effect = lambda stream_id, _responses, **_: (
            at_publish.append(
                read_stream_chunks(setup.cache, setup.chat_session_id, stream_id, 0)
            )
        )

        with (
            patch_execution(),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db"),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            _collect_chat_turn(setup)

        assert at_publish == [
            StreamChunkRead(
                blocks=[], next_cursor=0, chunk_count=0, done=False, gap=False
            )
        ]

    @pytest.mark.parametrize(
        "error, message",
        [
            (OperationalError("SELECT 1", {}, Exception("connection lost")), None),
            (ValueError("The response is not suspended"), RESUME_FAILED_MESSAGE),
            (
                ValidationError.from_exception_data(
                    "LLMOverride",
                    [{"type": "missing", "loc": ("model_provider",), "input": {}}],
                ),
                RESUME_FAILED_MESSAGE,
            ),
            (
                CheckpointVersionError("Checkpoint changed shape"),
                RESUME_UPDATED_MESSAGE,
            ),
            (
                CheckpointVersionError("Checkpoint history changed"),
                RESUME_UPDATED_MESSAGE,
            ),
        ],
        ids=["transient", "lasting", "other_validation", "saved_shape", "saved_hash"],
    )
    def test_a_resume_that_cannot_start_fails_its_response_only_for_good(
        self, error: Exception, message: str | None
    ) -> None:
        """The stream still ends its (empty) replay. A transient error keeps
        the response suspended, and the turn's end asks dispatch to retry it
        after a backoff; a lasting one fails the response, and the stream
        shows its saved failure. Only saved data that this version cannot read
        says that Onyx was updated."""
        setup = _make_setup(n_models=1)
        setup.resumed_response_id = setup.responses[0].message_id
        dispatch = MagicMock()

        with (
            patch_execution(),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
            patch(
                "onyx.chat.execution.read_suspended_response_replay",
                side_effect=error,
            ),
            patch("onyx.chat.run_store._end_ownerless_response") as end,
        ):
            reader = start_chat_turn(
                setup, MagicMock(), dispatch_pending_messages=dispatch
            )
            try:
                packets = list(reader)
            finally:
                reader.close()

        assert [
            packet
            for packet in packets
            if isinstance(packet, Packet) and isinstance(packet.obj, ReplayEnd)
        ] == [Packet(placement=Placement(turn_index=0, model_index=0), obj=ReplayEnd())]
        assert [call.kwargs["failure"].message for call in end.call_args_list] == (
            [] if message is None else [message]
        )
        [dispatched] = dispatch.call_args_list
        assert dispatched.kwargs["retry_resume"] is (message is None)
        [published] = [p for p in packets if isinstance(p, StreamingError)]
        if message is not None:
            assert (
                published.error,
                published.error_code,
                published.is_retryable,
            ) == (message, "AGENT_EXECUTION_FAILED", False)

    def test_a_stop_during_a_resume_keeps_its_replay(self) -> None:
        """A Stop while a resumed turn replays the saved response drops only
        new output: the replay and its end reach the stream and its buffer, so
        a reader restores the saved response."""
        setup = _make_setup(n_models=1)
        setup.chat_session_id = uuid4()
        setup.resumed_response_id = setup.responses[0].message_id
        cache = FakeCache()
        buffer = StreamBufferWriter(cache, setup.chat_session_id, 42)
        saved = AgentResponseDelta(content="Saved answer")
        turns: list[ChatTurnExecution] = []
        build_turn = ChatTurnExecution.__init__

        def tracked(turn: ChatTurnExecution, *args: Any, **kwargs: Any) -> None:
            build_turn(turn, *args, **kwargs)
            turns.append(turn)

        def presenter(emitter: Emitter, **_kwargs: object) -> MagicMock:
            def replay(*_args: object) -> None:
                [turn] = turns
                turn.cancellation.cancel()
                emitter.emit(Packet(placement=Placement(turn_index=1), obj=saved))
                emitter.emit(Packet(placement=Placement(turn_index=0), obj=ReplayEnd()))

            made = MagicMock()
            made.replay.side_effect = replay
            return made

        with (
            patch.object(ChatTurnExecution, "__init__", tracked),
            patch("onyx.chat.execution.StreamBufferWriter", return_value=buffer),
            patch("onyx.chat.execution.ResponsePresenter", side_effect=presenter),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
            patch(
                "onyx.chat.execution.read_suspended_response_replay",
                return_value=(MagicMock(), MagicMock()),
            ),
            patch("onyx.chat.execution.fail_suspended_response"),
            patch("onyx.chat.history_store.save_chat_response_to_db"),
        ):
            reader = start_chat_turn(
                setup, MagicMock(), dispatch_pending_messages=MagicMock()
            )
            try:
                packets = list(reader)
            finally:
                reader.close()

        assert [
            packet.obj
            for packet in packets
            if isinstance(packet, Packet)
            and isinstance(packet.obj, (AgentResponseDelta, ReplayEnd))
        ] == [saved, ReplayEnd()]
        [turn] = turns
        turn.delivery.finished.result(timeout=5)
        read = read_stream_chunks(cache, setup.chat_session_id, 42, 0)
        assert read is not None
        assert read.replay_end is not None
        assert "Saved answer" in "".join(read.blocks[: read.replay_end])

    def test_a_resumed_turn_builds_one_root_feature(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The run store restores the root of a resumed response, which ends
        the turn's sandbox turn; the turn builds no other chat feature."""
        setup = _make_setup(n_models=1)
        setup.resumed_response_id = setup.responses[0].message_id
        setup.sandbox_tools = True
        setup.question_tool = False
        setup.auto_name = False
        saved = _chat_agent(
            Agent(
                setup.responses[0].llm,
                generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            )
        )[1]
        saved.context_files.file_metadata = [
            ContextFileMetadata(
                file_id="project-file", filename="notes.md", file_content="Notes"
            )
        ]
        checkpoint = ExecutionCheckpoint(
            agent_state=AgentState(),
            run_state=RunState(
                run_id=str(setup.resumed_response_id),
                agent_id=str(setup.chat_session_id),
                status=RunStatus.SUSPENDED,
                steps=[],
                progress=RunProgress(
                    step_limit=3,
                    feature_state=saved.capture_state().model_dump(mode="json"),
                ),
            ),
        )
        built: list[ChatFeature] = []
        build = ChatFeature.__init__

        def counted(feature: ChatFeature, *args: Any, **kwargs: Any) -> None:
            built.append(feature)
            build(feature, *args, **kwargs)

        monkeypatch.setattr(ChatFeature, "__init__", counted)
        restored: list[Agent] = []
        responses: list[ChatResponsePersistence] = []

        def run_store(
            *, root_response: ChatResponsePersistence, **_kwargs: object
        ) -> MagicMock:
            responses.append(root_response)
            store = MagicMock(spec=ChatRunStore)
            store.has_owned_work = False
            store.list_agents.return_value = []

            def bind(
                coordinator: AgentCoordinator,
                *,
                build_agent: Callable[[ExecutionCheckpoint, int], Agent],
            ) -> AgentCoordinator:
                store.resume.side_effect = lambda *_args, **_kwargs: restored.append(
                    build_agent(checkpoint, 0)
                )
                return coordinator.view(store=root_response)

            store.bind.side_effect = bind
            return store

        sandbox_turns: list[MagicMock] = []

        def sandbox_turn(*, shell: object, **_kwargs: object) -> MagicMock:
            sandbox_turns.append(MagicMock(shell=shell))
            return sandbox_turns[-1]

        with (
            patch("onyx.chat.execution.ChatRunStore", side_effect=run_store),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.execution.SandboxTurn", side_effect=sandbox_turn),
            patch(
                "onyx.chat.execution.read_suspended_response_replay",
                return_value=(MagicMock(), MagicMock()),
            ),
            patch("onyx.chat.execution.ResponsePresenter"),
            patch("onyx.chat.execution.fail_suspended_response"),
        ):
            reader = start_chat_turn(
                setup, MagicMock(), dispatch_pending_messages=MagicMock()
            )
            try:
                list(reader)
            finally:
                reader.close()

        [root] = restored
        [feature] = built
        assert root.feature is feature
        [response] = responses
        assert response.tool_ids == {
            tool.name: tool.id for tool in feature.application_tools
        }
        assert response.initial_citations == feature.initial_citations
        assert [doc.document_id for doc in response.initial_citations.values()] == [
            "project-file"
        ]
        [turn] = sandbox_turns
        assert root.on_drained is turn.end

    def test_idle_gap_emits_chat_heartbeat(self) -> None:
        """Idle gaps in the drain loop emit ChatHeartbeat packets."""

        def sleep_then_return(**_kwargs: Any) -> None:
            time.sleep(0.2)

        with (
            patch(
                "onyx.chat.stream_buffer.CHAT_HEARTBEAT_INTERVAL_S",
                0.05,
            ),
            patch_execution(
                side_effect=sleep_then_return,
            ),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db"),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            packets = _collect_chat_turn(_make_setup(n_models=1))

        heartbeats = [
            p
            for p in packets
            if isinstance(p, Packet) and isinstance(p.obj, ChatHeartbeat)
        ]
        assert heartbeats

    def test_n1_emitted_packet_has_model_index_zero(self) -> None:
        """Single-model path: model_index is 0 (Emitter defaults model_idx=0)."""

        def emit_one(**kwargs: Any) -> None:
            kwargs["emitter"].emit(
                Packet(
                    placement=Placement(turn_index=0),
                    obj=ReasoningStart(),
                )
            )

        with (
            patch_execution(side_effect=emit_one),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db"),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            packets = _collect_chat_turn(_make_setup(n_models=1))

        reasoning = [
            p
            for p in packets
            if isinstance(p, Packet) and isinstance(p.obj, ReasoningStart)
        ]
        assert len(reasoning) == 1
        assert reasoning[0].placement.model_index == 0

    def test_n2_each_model_packet_tagged_with_its_index(self) -> None:
        """Multi-model path: packets from model 0 get index=0, model 1 gets index=1."""

        def emit_one(**kwargs: Any) -> None:
            emitter = kwargs["emitter"]
            emitter.emit(
                Packet(
                    placement=Placement(turn_index=0),
                    obj=ReasoningStart(),
                )
            )

        with (
            patch_execution(side_effect=emit_one),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db"),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            packets = _collect_chat_turn(_make_setup(n_models=2))

        reasoning = [
            p
            for p in packets
            if isinstance(p, Packet) and isinstance(p.obj, ReasoningStart)
        ]
        assert len(reasoning) == 2
        indices = {p.placement.model_index for p in reasoning}
        assert indices == {0, 1}

    def test_preparation_error_yields_streaming_error(self) -> None:
        """An exception inside a worker thread is surfaced as a StreamingError."""

        with (
            patch(
                "onyx.chat.execution.create_chat_agent",
                side_effect=RuntimeError("intentional test failure"),
            ),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db"),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            packets = _collect_chat_turn(_make_setup(n_models=1))

        errors = [p for p in packets if isinstance(p, StreamingError)]
        assert len(errors) == 1
        # Internal exception details must not reach clients.
        assert errors[0].error_code == "UNKNOWN_ERROR"
        assert "intentional test failure" not in errors[0].error

    def test_context_window_overflow_surfaces_as_context_too_long(self) -> None:
        """A provider context-window rejection in a worker surfaces as
        CONTEXT_TOO_LONG and non-retryable through the _run_model -> drain path."""

        def overflow(**_kwargs: Any) -> None:
            raise ContextWindowExceededError(
                "This model's maximum context length is 8192 tokens",
                model="gpt-4",
                llm_provider="openai",
            )

        with (
            patch_execution(side_effect=overflow),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db"),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            packets = _collect_chat_turn(_make_setup(n_models=1))

        errors = [p for p in packets if isinstance(p, StreamingError)]
        assert len(errors) == 1
        assert errors[0].error_code == "CONTEXT_TOO_LONG"
        assert errors[0].is_retryable is False

    @pytest.mark.parametrize("tool_choice", [ToolChoiceOptions.AUTO, None])
    def test_model_refusal_preserves_error_classification(
        self, tool_choice: ToolChoiceOptions | None
    ) -> None:
        refusal_message = "The selected model declined to respond."
        refusal = EmptyLLMResponseError(
            provider="anthropic",
            model="claude-fable-5",
            tool_choice=tool_choice,
            client_error_msg=refusal_message,
            error_code=MODEL_REFUSAL_ERROR_CODE,
            is_retryable=False,
            finish_reason=CONTENT_FILTER_FINISH_REASON,
        )

        with (
            patch("onyx.chat.execution.create_chat_agent", side_effect=refusal),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db"),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            packets = _collect_chat_turn(_make_setup(n_models=1))

        errors = [packet for packet in packets if isinstance(packet, StreamingError)]
        assert len(errors) == 1
        assert errors[0].error == refusal_message
        assert errors[0].error_code == MODEL_REFUSAL_ERROR_CODE
        assert errors[0].is_retryable is False
        assert errors[0].details is not None
        assert errors[0].details["finish_reason"] == CONTENT_FILTER_FINISH_REASON

    def test_one_model_error_does_not_stop_other_models(self) -> None:
        """A failing model yields StreamingError; the surviving model's packets still arrive."""
        setup = _make_setup(n_models=2)

        def fail_model_0_succeed_model_1(**kwargs: Any) -> None:
            if kwargs["llm"] is setup.responses[0].llm:
                raise RuntimeError("model 0 failed")
            kwargs["emitter"].emit(
                Packet(
                    placement=Placement(turn_index=0),
                    obj=ReasoningStart(),
                )
            )

        with (
            patch_execution(
                side_effect=fail_model_0_succeed_model_1,
            ),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db"),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            packets = _collect_chat_turn(setup)

        errors = [p for p in packets if isinstance(p, StreamingError)]
        assert len(errors) == 1

        reasoning = [
            p
            for p in packets
            if isinstance(p, Packet) and isinstance(p.obj, ReasoningStart)
        ]
        assert len(reasoning) == 1
        assert reasoning[0].placement.model_index == 1

    def test_cancellation_yields_user_cancelled_stop(self) -> None:
        """A cached Stop request ends the turn with user_cancelled."""

        def slow_llm(**_kwargs: Any) -> None:
            _wait_for_stop()

        setup = _make_setup(n_models=1)
        setup.cache.exists.return_value = True
        completion_called = threading.Event()

        with (
            patch_execution(side_effect=slow_llm),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch(
                "onyx.chat.history_store.save_chat_response_to_db",
                side_effect=lambda *_, **__: completion_called.set(),
            ),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            packets = _collect_chat_turn(setup)
            assert completion_called.wait(timeout=5)

        stops = [
            p
            for p in packets
            if isinstance(p, Packet) and isinstance(p.obj, OverallStop)
        ]
        assert any(
            isinstance(s.obj, OverallStop) and s.obj.stop_reason == "user_cancelled"
            for s in stops
        )

    def test_stop_interrupts_workers_during_continuous_output(self) -> None:
        setup = _make_setup(n_models=2)
        started = [threading.Event(), threading.Event()]
        stopped = [threading.Event(), threading.Event()]
        deadline = time.monotonic() + 5

        def stop_requested(_key: str) -> bool:
            return all(event.is_set() for event in started)

        setup.cache.exists.side_effect = stop_requested

        def emit_until_cancelled(**kwargs: Any) -> None:
            index = next(
                i
                for i, model in enumerate(setup.responses)
                if model.llm is kwargs["llm"]
            )
            signal = current_cancellation()
            assert signal is not None
            started[index].set()
            try:
                while time.monotonic() < deadline:
                    time.sleep(0.001)
                    signal.check()
                    kwargs["emitter"].emit(
                        Packet(
                            placement=Placement(turn_index=0),
                            obj=ReasoningStart(),
                        )
                    )
                raise AssertionError("Stop did not reach the model worker")
            finally:
                stopped[index].set()

        with (
            patch_execution(
                side_effect=emit_until_cancelled,
            ),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db") as persist,
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            packets = _collect_chat_turn(setup)
            assert all(event.wait(2) for event in stopped)
            assert persist.call_count == 2
        assert not any(isinstance(packet, StreamingError) for packet in packets)
        assert any(
            isinstance(packet, Packet)
            and isinstance(packet.obj, OverallStop)
            and packet.obj.stop_reason == "user_cancelled"
            for packet in packets
        )

    def test_stop_button_calls_completion_for_all_models(self) -> None:
        """Stop persists each model once."""

        def slow_llm(**_kwargs: Any) -> None:
            _wait_for_stop()

        setup = _make_setup(n_models=2)
        setup.cache.exists.return_value = True
        model_0_persisted = threading.Event()
        model_1_persisted = threading.Event()

        def mark_persisted(*_: Any, **kwargs: Any) -> None:
            if kwargs["message_id"] is setup.responses[0].message_id:
                model_0_persisted.set()
            else:
                model_1_persisted.set()

        with (
            patch_execution(side_effect=slow_llm),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch(
                "onyx.chat.history_store.save_chat_response_to_db",
                side_effect=mark_persisted,
            ) as mock_handle,
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            packets = _collect_chat_turn(setup)
            assert model_0_persisted.wait(timeout=5)
            assert model_1_persisted.wait(timeout=5)
            assert mock_handle.call_count == 2

        stops = [
            p
            for p in packets
            if isinstance(p, Packet) and isinstance(p.obj, OverallStop)
        ]
        assert any(
            isinstance(stop.obj, OverallStop)
            and stop.obj.stop_reason == "user_cancelled"
            for stop in stops
        )
        persisted_messages = [
            call.kwargs["message_id"] for call in mock_handle.call_args_list
        ]
        assert persisted_messages.count(setup.responses[0].message_id) == 1
        assert persisted_messages.count(setup.responses[1].message_id) == 1

    def test_completion_handle_called_for_each_successful_model(self) -> None:
        """Normal completion persists each successful model once."""
        setup = _make_setup(n_models=2)

        with (
            patch_execution(),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db") as mock_handle,
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            _collect_chat_turn(setup)

        assert mock_handle.call_count == 2
        persisted_messages = [
            call.kwargs["message_id"] for call in mock_handle.call_args_list
        ]
        assert persisted_messages.count(setup.responses[0].message_id) == 1
        assert persisted_messages.count(setup.responses[1].message_id) == 1

    def test_failed_preparation_persists_snapshot_with_error(self) -> None:

        with (
            patch(
                "onyx.chat.execution.create_chat_agent",
                side_effect=RuntimeError("fail"),
            ),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db") as mock_handle,
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            _collect_chat_turn(_make_setup(n_models=1))

        mock_handle.assert_called_once()
        assert mock_handle.call_args.kwargs["response"].error == (
            "An unexpected error occurred while processing your request. Please try again later."
        )
        assert mock_handle.call_args.kwargs["message_id"] == 1000
        assert mock_handle.call_args.kwargs["response"].answer is None

    def test_http_disconnect_completion_via_generator_exit(self) -> None:
        """Worker-thread completion survives HTTP disconnect."""

        completion_called = threading.Event()
        client_gone = threading.Event()

        def emit_then_block_until_drain(**kwargs: Any) -> None:
            emitter = kwargs["emitter"]
            emitter.emit(
                Packet(
                    placement=Placement(turn_index=0),
                    obj=ReasoningStart(),
                )
            )
            client_gone.wait(timeout=5)

        setup = _make_setup(n_models=1)
        setup.cache.exists.return_value = False

        with (
            patch_execution(
                side_effect=emit_then_block_until_drain,
            ),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch(
                "onyx.chat.history_store.save_chat_response_to_db",
                side_effect=lambda *_, **__: completion_called.set(),
            ) as mock_handle,
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            gen = cast(Generator, _start_chat_turn(setup, MagicMock()))
            assert isinstance(
                next(gen), (MessageResponseIDInfo, MultiModelMessageResponseIDInfo)
            )
            first = next(gen)
            assert isinstance(first, Packet)
            gen.close()
            client_gone.set()

            assert completion_called.wait(timeout=5), (
                "Response execution must save the successful model"
            )
            assert mock_handle.call_count == 1

    def test_http_disconnect_error_saves_message_once(self) -> None:
        """Disconnecting during an erroring run saves the errored message once."""

        client_gone = threading.Event()

        def emit_then_raise_after_drain(**kwargs: Any) -> None:
            emitter = kwargs["emitter"]
            emitter.emit(
                Packet(
                    placement=Placement(turn_index=0),
                    obj=ReasoningStart(),
                )
            )
            client_gone.wait(timeout=5)
            raise ClassifiedLLMError(
                client_error_msg="disconnect failure",
                error_code="MODEL_ERROR",
                is_retryable=True,
            )

        setup = _make_setup(n_models=1)
        setup.cache.exists.return_value = False
        commit_called = threading.Event()
        with (
            patch_execution(
                side_effect=emit_then_raise_after_drain,
            ),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch(
                "onyx.chat.history_store.save_chat_response_to_db",
                side_effect=lambda **_kwargs: commit_called.set(),
            ) as mock_handle,
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            gen = cast(Generator, _start_chat_turn(setup, MagicMock()))
            assert isinstance(
                next(gen), (MessageResponseIDInfo, MultiModelMessageResponseIDInfo)
            )
            first = next(gen)
            assert isinstance(first, Packet)
            gen.close()
            client_gone.set()

            assert commit_called.wait(timeout=5)
            mock_handle.assert_called_once()
            assert (
                mock_handle.call_args.kwargs["message_id"]
                == setup.responses[0].message_id
            )
            assert (
                "disconnect failure" in mock_handle.call_args.kwargs["response"].error
            )

    def test_b1_race_disconnect_handler_completes_already_finished_model(self) -> None:
        """A finished worker is not persisted again after a later disconnect."""

        completion_called = threading.Event()

        def emit_and_return_immediately(**kwargs: Any) -> None:
            # Emit one packet so the drain loop has something to yield, then return
            # immediately — no blocking.  The worker will be done in microseconds.
            kwargs["emitter"].emit(
                Packet(
                    placement=Placement(turn_index=0),
                    obj=ReasoningStart(),
                )
            )

        setup = _make_setup(n_models=1)
        setup.cache.exists.return_value = False

        with (
            patch_execution(
                side_effect=emit_and_return_immediately,
            ),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch(
                "onyx.chat.history_store.save_chat_response_to_db",
                side_effect=lambda *_, **__: completion_called.set(),
            ) as mock_handle,
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            gen = cast(Generator, _start_chat_turn(setup, MagicMock()))
            assert isinstance(
                next(gen), (MessageResponseIDInfo, MultiModelMessageResponseIDInfo)
            )
            first = next(gen)
            assert isinstance(first, Packet)
            assert completion_called.wait(timeout=5)
            gen.close()

            assert completion_called.wait(timeout=5), (
                "completed model should stay persisted"
            )
            assert mock_handle.call_count == 1, "completion must be called exactly once"

    def test_http_disconnect_persists_each_model_once(self) -> None:
        """Disconnecting mid-run persists each model once, even with staggered exits."""

        client_gone = threading.Event()

        def emit_and_maybe_block(**kwargs: Any) -> None:
            emitter = kwargs["emitter"]
            llm = kwargs["llm"]
            emitter.emit(
                Packet(
                    placement=Placement(turn_index=0),
                    obj=ReasoningStart(),
                )
            )
            if llm is setup.responses[1].llm:
                client_gone.wait(timeout=5)

        setup = _make_setup(n_models=2)
        setup.cache.exists.return_value = False
        model_0_persisted = threading.Event()
        model_1_persisted = threading.Event()

        def mark_persisted(*_: Any, **kwargs: Any) -> None:
            if kwargs["message_id"] is setup.responses[0].message_id:
                model_0_persisted.set()
            else:
                model_1_persisted.set()

        with (
            patch_execution(
                side_effect=emit_and_maybe_block,
            ),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch(
                "onyx.chat.history_store.save_chat_response_to_db",
                side_effect=mark_persisted,
            ) as mock_handle,
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            gen = cast(Generator, _start_chat_turn(setup, MagicMock()))
            assert isinstance(
                next(gen), (MessageResponseIDInfo, MultiModelMessageResponseIDInfo)
            )
            first = next(gen)
            assert isinstance(first, Packet)
            assert model_0_persisted.wait(timeout=5)
            gen.close()
            client_gone.set()
            assert model_1_persisted.wait(timeout=5)

        assert mock_handle.call_count == 2
        persisted_messages = [
            call.kwargs["message_id"] for call in mock_handle.call_args_list
        ]
        assert persisted_messages.count(setup.responses[0].message_id) == 1
        assert persisted_messages.count(setup.responses[1].message_id) == 1

    def test_disconnect_buffers_full_stream_and_marks_done(self) -> None:
        """After a disconnect the writer keeps buffering to the end and marks done."""

        client_gone = threading.Event()

        def emit_then_block(**kwargs: Any) -> None:
            kwargs["emitter"].emit(
                Packet(
                    placement=Placement(turn_index=0),
                    obj=ReasoningStart(),
                )
            )
            client_gone.wait(timeout=5)
            kwargs["emitter"].emit(
                Packet(
                    placement=Placement(turn_index=0),
                    obj=ReasoningStart(),
                )
            )

        setup = _make_setup(n_models=1)
        setup.cache.exists.return_value = False
        stream_buffer = MagicMock(truncated=False)
        done_marked = threading.Event()
        stream_buffer.mark_done.side_effect = lambda: done_marked.set()

        with (
            patch_execution(
                side_effect=emit_then_block,
            ),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db"),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            gen = cast(
                Generator,
                _start_chat_turn(setup, MagicMock(), stream_buffer=stream_buffer),
            )
            assert isinstance(
                next(gen), (MessageResponseIDInfo, MultiModelMessageResponseIDInfo)
            )
            first = next(gen)
            assert isinstance(first, Packet)
            gen.close()
            client_gone.set()

            assert done_marked.wait(timeout=5), (
                "writer must mark the buffer done after the run finishes"
            )

        buffered = "".join(
            call.args[0] for call in stream_buffer.append_line.call_args_list
        )
        # Both packets reached the buffer — including the one emitted after the
        # client was gone.
        assert buffered.count("reasoning_start") == 2

    def test_stop_preserves_failed_and_cancelled_model_snapshots(self) -> None:

        def fail_model_0(**kwargs: Any) -> None:
            if kwargs["llm"] is setup.responses[0].llm:
                raise ClassifiedLLMError(
                    client_error_msg="model 0 errored",
                    error_code="MODEL_ERROR",
                    is_retryable=True,
                )
            _wait_for_stop()

        setup = _make_setup(n_models=2)
        failed_model_persisted = threading.Event()
        setup.cache.exists.side_effect = lambda *_: failed_model_persisted.is_set()

        with (
            patch_execution(side_effect=fail_model_0),
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch(
                "onyx.chat.history_store.save_chat_response_to_db",
                side_effect=lambda *_, **__: failed_model_persisted.set(),
            ) as mock_handle,
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            _collect_chat_turn(setup)
            assert failed_model_persisted.wait(timeout=5)
            assert mock_handle.call_count == 2

        persisted = {
            call.kwargs["message_id"]: call.kwargs
            for call in mock_handle.call_args_list
        }
        assert (
            "model 0 errored"
            in persisted[setup.responses[0].message_id]["response"].error
        )
        assert persisted[setup.responses[1].message_id]["response"].cancelled

    def test_response_future_used_for_model_zero(self) -> None:
        """When provided, response_future is used as response_futures[0]."""

        external = Future[ChatResponseOutcome]()
        setup = _make_setup(n_models=1)

        with (
            patch_execution() as mock_llm,
            patch("onyx.chat.execution.construct_tools", return_value=[]),
            patch("onyx.chat.history_store.save_chat_response_to_db"),
            patch(
                "onyx.chat.execution.get_llm_token_counter",
                return_value=lambda _: 0,
            ),
        ):
            list(_start_chat_turn(setup, MagicMock(), response_future=external))

        assert mock_llm.call_args.args[3] is external


type ModelExecution = Callable[
    [
        ChatTurnSetup,
        User,
        int,
        Future[ChatResponseOutcome],
        Emitter,
        CancellationSignal,
        bool,
    ],
    None,
]


@contextmanager
def mock_model_execution(
    *, side_effect: ModelExecution | BaseException | None = None
) -> Generator[MagicMock, None, None]:
    model = MagicMock(side_effect=side_effect)
    captured: dict[int, tuple[Future[ChatResponseOutcome], Emitter]] = {}
    lock = threading.Lock()
    original_execute = ChatTurnExecution._run_response

    def execute(
        turn: ChatTurnExecution,
        persistence: ChatResponsePersistence,
        emitter: Emitter,
        *,
        startup_error: BaseException | None = None,
    ) -> Run | None:
        with lock:
            captured[persistence.model_index] = (persistence.outcome, emitter)
        return original_execute(
            turn,
            persistence,
            emitter,
            startup_error=startup_error,
        )

    def prepare(
        setup: ChatTurnSetup,
        user: User,
        index: int,
        _cancellation: CancellationSignal,
        auto_filters: bool,
        **_kwargs: object,
    ) -> tuple[Agent, ChatFeature]:
        with lock:
            response_future, emitter = captured[index]

        def generate(
            _request: GenerationRequest, signal: CancellationSignal
        ) -> AssistantMessage:
            model(setup, user, index, response_future, emitter, signal, auto_filters)
            return AssistantMessage(content=[TextContent(text="Partial answer")])

        agent = Agent(
            FakeModelClient(generate),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        )
        return _chat_agent(agent)

    with (
        patch.object(ChatTurnExecution, "_run_response", execute),
        patch("onyx.chat.execution.create_chat_agent", side_effect=prepare),
        patch("onyx.chat.execution.ResponsePresenter"),
    ):
        yield model


def patch_execution(
    *, side_effect: Callable[..., Any] | BaseException | None = None
) -> AbstractContextManager[MagicMock]:
    def execute(
        setup: ChatTurnSetup,
        _user: User,
        index: int,
        state: Future[ChatResponseOutcome],
        emitter: Emitter,
        cancellation: CancellationSignal,
        _auto_filters: bool,
    ) -> None:
        with cancellation_scope(cancellation):
            if isinstance(side_effect, BaseException):
                raise side_effect
            if side_effect:
                side_effect(
                    emitter=emitter,
                    llm=setup.responses[index].llm,
                    response_future=state,
                )
            cancellation.check()

    return mock_model_execution(side_effect=execute)


@pytest.fixture(autouse=True)
def _mock_settings() -> Generator[None, None, None]:
    def run_store(
        *, root_response: ChatResponsePersistence, tenant_id: str, **_kwargs: object
    ) -> MagicMock:
        store = MagicMock(spec=ChatRunStore)
        store.tenant_id = tenant_id
        store.has_owned_work = False
        store.bind.side_effect = lambda coordinator, **_kwargs: coordinator.view(
            store=root_response
        )
        return store

    with (
        patch("onyx.chat.execution.load_settings"),
        # The real call reads the Plugin hooks setting, which needs a database.
        patch("onyx.chat.execution.active_plugin_hooks", return_value=[]),
        patch(
            "onyx.chat.execution.load_chat_branch",
            return_value=MagicMock(chat_session_id=ANY, message_ids=[]),
        ),
        patch("onyx.chat.execution.get_cache_backend"),
        patch("onyx.chat.execution.get_session_with_current_tenant"),
        patch("onyx.chat.execution.ChatRunStore", side_effect=run_store),
    ):
        yield


def _wait_for_chat_workers(workers: list[Future[Run | None]]) -> None:
    for worker in workers:
        worker.result(timeout=5)


@pytest.fixture(autouse=True)
def chat_workers(
    _mock_settings: None,
) -> Generator[list[Future[Run | None]], None, None]:
    workers: list[Future[Run | None]] = []

    def start(
        operation: Callable[[], Run | None], *, name: str, daemon: bool = True
    ) -> Future[Run | None]:
        worker = start_thread_future(operation, name=name, daemon=daemon)
        if name in {"chat-control", "chat-status-cleanup"}:
            assert not daemon
            workers.append(worker)
        return worker

    with patch("onyx.chat.execution.start_thread_future", side_effect=start):
        yield workers
        _wait_for_chat_workers(workers)
        assert chat_turn_work.wait_idle(timeout=5)


def test_persistence_failure_reaches_live_and_resumed_readers() -> None:

    setup = _make_setup()
    buffer = MagicMock(truncated=False)
    replay_finished = threading.Event()
    buffer.mark_done.side_effect = replay_finished.set
    with (
        mock_model_execution(),
        patch(
            "onyx.chat.history_store.save_chat_response_to_db",
            side_effect=RuntimeError("database unavailable"),
        ) as save,
    ):
        packets = list(_start_chat_turn(setup, MagicMock(), stream_buffer=buffer))
        assert replay_finished.wait(2)

    errors = [packet for packet in packets if isinstance(packet, StreamingError)]
    assert len(errors) == 1
    assert errors[0].error_code == "RESPONSE_SAVE_ERROR"
    assert errors[0].details == {"model_index": 0}
    assert "database unavailable" not in errors[0].error
    assert any(
        "RESPONSE_SAVE_ERROR" in call.args[0]
        for call in buffer.append_line.call_args_list
    )
    assert save.call_count == 1
    buffer.mark_done.assert_called_once()


@pytest.mark.parametrize(
    "failure_stage",
    ["startup", "publish", "worker", "launch", "branch_load", "branch_mismatch"],
)
def test_startup_failure_finishes_every_response(failure_stage: str) -> None:
    setup = _make_setup(2)
    if failure_stage == "publish":
        setup.admission.publish.side_effect = RuntimeError("Publish failed")
    buffer = MagicMock(truncated=False)
    replay_finished = threading.Event()
    buffer.mark_done.side_effect = replay_finished.set

    def start_job(operation: Callable[[], None], **kwargs: Any) -> Future[None]:
        name = kwargs.get("name")
        if (failure_stage == "worker" and name == "chat-response") or (
            failure_stage == "launch" and name == "chat-control"
        ):
            raise RuntimeError("Startup failed")
        return start_thread_future(operation, **kwargs)

    with (
        patch("onyx.chat.execution.start_thread_future", side_effect=start_job),
        patch(
            "onyx.chat.execution.load_settings",
            side_effect=RuntimeError("Startup failed"),
        )
        if failure_stage == "startup"
        else nullcontext(),
        patch(
            "onyx.chat.execution.load_chat_branch",
            side_effect=RuntimeError("Branch unavailable"),
        )
        if failure_stage == "branch_load"
        else patch(
            "onyx.chat.execution.load_chat_branch",
            return_value=MagicMock(chat_session_id=uuid4(), message_ids=[]),
        )
        if failure_stage == "branch_mismatch"
        else nullcontext(),
        patch("onyx.chat.execution.create_chat_agent") as prepare,
        patch("onyx.chat.history_store.save_chat_response_to_db") as save,
    ):
        if failure_stage in {"branch_load", "branch_mismatch"}:
            prepare.return_value = _chat_agent(
                Agent(
                    FakeModelClient(lambda *_: pytest.fail("Model must not start")),
                    generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                )
            )
        if failure_stage == "launch":
            with pytest.raises(RuntimeError, match="Startup failed"):
                _start_chat_turn(setup, MagicMock(), stream_buffer=buffer)
            save.assert_not_called()
        else:
            packets = list(_start_chat_turn(setup, MagicMock(), stream_buffer=buffer))
            assert save.call_count == 2
            assert {call.kwargs["message_id"] for call in save.call_args_list} == {
                1000,
                1001,
            }
            assert all(call.kwargs["response"].error for call in save.call_args_list)
            assert any(isinstance(packet, StreamingError) for packet in packets)
        if failure_stage in {"branch_load", "branch_mismatch"}:
            assert prepare.call_count == 2
        else:
            prepare.assert_not_called()
        assert replay_finished.wait(2)
    buffer.mark_done.assert_called_once()


def test_a_stop_after_turn_start_hooks_ends_the_sandbox_turn() -> None:
    """A Stop between the turn's hooks and the agent's start leaves no drain
    to end the sandbox turn that the hooks started, so startup ends it."""
    setup = _make_setup(1)
    agent, feature = _chat_agent(
        Agent(
            FakeModelClient(lambda *_: pytest.fail("Model must not start")),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        )
    )
    sandbox_turn = MagicMock()
    feature.sandbox_turn = sandbox_turn

    def hooks_then_stop(
        _setup: ChatTurnSetup,
        _hooks: object,
        _feature: ChatFeature,
        cancellation: CancellationSignal,
    ) -> None:
        cancellation.cancel("requested")

    with (
        patch("onyx.chat.execution.create_chat_agent", return_value=(agent, feature)),
        patch("onyx.chat.execution.get_session_with_current_tenant"),
        patch("onyx.chat.execution.run_turn_start_hooks", side_effect=hooks_then_stop),
        patch("onyx.chat.history_store.save_chat_response_to_db") as save,
    ):
        list(_start_chat_turn(setup, MagicMock()))
        assert save.call_count == 1
    sandbox_turn.end.assert_called_once_with()


@pytest.mark.parametrize("new_session", [False, True])
@pytest.mark.parametrize("multi_model", [False, True])
@pytest.mark.parametrize("incognito", [False, True])
def test_message_ids_match_replay_prefix_before_response_output(
    chat_workers: list[Future[Run | None]],
    new_session: bool,
    multi_model: bool,
    incognito: bool,
) -> None:
    setup = _make_setup(2 if multi_model else 1)
    setup.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY if incognito else None
    request = _make_request(
        chat_session_id=None if new_session else setup.chat_session_id
    )
    expected: list[AnswerStreamPart] = []
    if new_session:
        expected.append(
            CreateChatSessionID(
                chat_session_id=setup.chat_session_id, incognito=incognito
            )
        )
    expected.append(
        MultiModelMessageResponseIDInfo(
            mentions=[],
            user_message_id=999,
            responses=[
                ModelResponseSlot(message_id=1000, model_name="model-0"),
                ModelResponseSlot(message_id=1001, model_name="model-1"),
            ],
        )
        if multi_model
        else MessageResponseIDInfo(
            mentions=[], user_message_id=999, reserved_assistant_message_id=1000
        )
    )
    setup.new_msg_req = request

    response = Packet(placement=Placement(turn_index=0), obj=OverallStop())

    def emit_response(
        *, emitter: Emitter, **_kwargs: LLM | Future[ChatResponseOutcome]
    ) -> None:
        setup.admission.publish.assert_called_once_with(
            setup.stream_id,
            [response.message_id for response in setup.responses],
            resumed=False,
        )
        emitter.emit(response)

    with (
        patch("onyx.chat.process_message.prepare_chat_turn", return_value=setup),
        patch("onyx.chat.execution.StreamBufferWriter") as writer,
        patch_execution(side_effect=emit_response),
        patch("onyx.chat.history_store.save_chat_response_to_db"),
        patch("onyx.chat.history_store.save_incognito_response"),
    ):
        writer.return_value.truncated = False
        stream = cast(
            Generator[AnswerStreamPart, None, None],
            _stream_chat_turn(
                request,
                MagicMock(),
                llm_overrides=[_make_override(), _make_override()]
                if multi_model
                else None,
            ),
        )
        try:
            assert [next(stream) for _ in expected] == expected
            setup.admission.publish.assert_called_once_with(
                setup.stream_id,
                [response.message_id for response in setup.responses],
                resumed=False,
            )
            packets = list(stream)
            assert len(packets) == len(setup.responses)
            assert all(isinstance(packet, Packet) for packet in packets)
            _wait_for_chat_workers(chat_workers)
            assert [
                entry.args[0]
                for entry in writer.return_value.append_line.call_args_list
            ][: len(expected)] == [
                get_json_line(packet.model_dump()) for packet in expected
            ]
            assert writer.call_args.kwargs["delete_on_done"] is incognito
        finally:
            stream.close()
            _wait_for_chat_workers(chat_workers)


def test_disconnect_during_initial_packets_keeps_execution_and_replay_alive(
    chat_workers: list[Future[Run | None]],
) -> None:
    setup = _make_setup()

    entered = threading.Event()
    release = threading.Event()
    first = MessageResponseIDInfo(
        mentions=[], user_message_id=999, reserved_assistant_message_id=1000
    )

    def generate(**_kwargs: Emitter | LLM | Future[ChatResponseOutcome]) -> None:
        entered.set()
        assert release.wait(5)

    with (
        patch("onyx.chat.process_message.prepare_chat_turn", return_value=setup),
        patch("onyx.chat.execution.StreamBufferWriter") as writer,
        patch_execution(side_effect=generate),
        patch("onyx.chat.history_store.save_chat_response_to_db") as save,
    ):
        writer.return_value.truncated = False
        stream = cast(
            Generator[AnswerStreamPart, None, None],
            _stream_chat_turn(_make_request(), MagicMock()),
        )
        try:
            assert next(stream) == first
            assert entered.wait(5)
            stream.close()
            save.assert_not_called()
            release.set()
            _wait_for_chat_workers(chat_workers)
            save.assert_called_once()
            writer.return_value.mark_done.assert_called_once()
            assert writer.return_value.append_line.call_args_list[0].args[
                0
            ] == get_json_line(first.model_dump())
        finally:
            release.set()
            stream.close()
            _wait_for_chat_workers(chat_workers)


@pytest.mark.parametrize(
    "blocked_storage,save_fails",
    [("response", False), ("response", True), ("stream", False)],
)
def test_stop_reaches_other_model_before_blocked_storage_resumes(
    chat_workers: list[Future[Run | None]],
    blocked_storage: str,
    save_fails: bool,
) -> None:
    from contextvars import ContextVar

    from onyx.server.query_and_chat.streaming_models import heartbeat_packet

    outcome = Future[ChatResponseOutcome]()
    setup = _make_setup(2)
    buffer = MagicMock(truncated=False)
    provider_started = threading.Event()
    provider_cancelled = threading.Event()
    storage_started = threading.Event()
    release_storage = threading.Event()
    stop_requested = threading.Event()
    setup.cache.exists.side_effect = lambda _key: stop_requested.is_set()
    request_context: ContextVar[str] = ContextVar(
        "storage_test_context", default="unset"
    )
    token = request_context.set("request")

    def execute(*args: Any) -> None:
        index, _state, emitter, signal = args[2:6]
        if index == 0:
            assert provider_started.wait(2)
            emitter.emit(heartbeat_packet())
            return
        with signal.on_cancel(provider_cancelled.set):
            provider_started.set()
            assert provider_cancelled.wait(5)
            signal.check()

    def block() -> None:
        assert request_context.get() == "request"
        storage_started.set()
        assert release_storage.wait(5)

    def save(**kwargs: Any) -> None:
        assert request_context.get() == "request"
        if (
            blocked_storage == "response"
            and kwargs["message_id"] == setup.responses[0].message_id
        ):
            block()
            if save_fails:
                raise RuntimeError("database unavailable")

    if blocked_storage == "stream":
        buffer.append_line.side_effect = lambda _line: block()

    try:
        with (
            mock_model_execution(side_effect=execute),
            patch(
                "onyx.chat.history_store.save_chat_response_to_db", side_effect=save
            ) as persist,
            patch("onyx.chat.execution._CANCEL_POLL_INTERVAL_S", 0.01),
        ):
            reader = _start_chat_turn(
                setup,
                MagicMock(),
                response_future=outcome,
                stream_buffer=buffer,
            )
            try:
                assert storage_started.wait(2)
                stop_requested.set()
                cancelled_before_release = provider_cancelled.wait(2)
            finally:
                stop_requested.set()
                release_storage.set()
                list(reader)
                _wait_for_chat_workers(chat_workers)
        assert cancelled_before_release, (
            "Storage must not block Stop delivery to the provider"
        )
        assert persist.call_count == 2
        assert {call.kwargs["message_id"] for call in persist.call_args_list} == {
            1000,
            1001,
        }
        assert outcome.result(timeout=2).persistence_status == (
            PersistenceStatus.FAILED if save_fails else PersistenceStatus.SAVED
        )
        buffer.mark_done.assert_called_once()
    finally:
        request_context.reset(token)


def test_slow_reader_drains_packet_burst_before_completion() -> None:
    from onyx.chat.stream_buffer import ChatDelivery

    delivery = ChatDelivery(None)
    packets = [
        Packet(
            placement=Placement(turn_index=0),
            obj=AgentResponseDelta(content=str(index)),
        )
        for index in range(4096)
    ]
    for packet in packets:
        delivery.publish(packet)
    delivery.finish()

    assert list(delivery.reader) == packets


def test_overflowed_stream_storage_finishes_retention_cleanup(
    chat_workers: list[Future[Run | None]],
) -> None:
    from onyx.chat.emitter import Emitter
    from onyx.chat.models import ChatTurnSetup
    from onyx.llm.cancellation import CancellationSignal

    writing = threading.Event()
    release = threading.Event()
    closed = threading.Event()
    overflowed = threading.Event()
    buffer = MagicMock(truncated=False)

    def append(_line: str) -> None:
        writing.set()
        assert release.wait(3)

    buffer.append_line.side_effect = append
    buffer.mark_done.side_effect = closed.set
    buffer.mark_truncated.side_effect = lambda: setattr(buffer, "truncated", True)

    def execute(
        _setup: ChatTurnSetup,
        _user: User,
        _index: int,
        _state: Future[ChatResponseOutcome],
        emitter: Emitter,
        _signal: CancellationSignal,
        _filters: bool,
    ) -> None:
        emitter.emit(Packet(placement=Placement(turn_index=0), obj=ReasoningStart()))
        assert writing.wait(2)
        for _ in range(10):
            emitter.emit(
                Packet(placement=Placement(turn_index=0), obj=ReasoningStart())
            )
        overflowed.set()

    with (
        patch("onyx.chat.stream_buffer._REPLAY_BACKLOG_MAX_BYTES", 512),
        mock_model_execution(side_effect=execute),
        patch("onyx.chat.history_store.save_chat_response_to_db") as save,
    ):
        try:
            reader = _start_chat_turn(
                _make_setup(1),
                MagicMock(),
                stream_buffer=buffer,
            )
            assert overflowed.wait(2)
            assert not chat_workers[0].done()
            list(reader)
            assert save.call_count == 1
            assert buffer.append_line.call_count == 1
        finally:
            release.set()
        assert closed.wait(2)
        _wait_for_chat_workers(chat_workers)
    buffer.mark_truncated.assert_called_once()
    buffer.mark_done.assert_called_once()


def test_cache_failure_does_not_finalize_active_execution() -> None:
    release = threading.Event()
    cache_failed = threading.Event()
    buffer = MagicMock(truncated=False)
    replay_finished = threading.Event()
    buffer.mark_done.side_effect = replay_finished.set

    def fail_cache(_line: str) -> None:
        cache_failed.set()
        raise RuntimeError("Cache unavailable")

    def execute(
        _setup: ChatTurnSetup,
        _user: User,
        _index: int,
        _state: Future[ChatResponseOutcome],
        emitter: Emitter,
        _signal: CancellationSignal,
        _filters: bool,
    ) -> None:
        emitter.emit(Packet(placement=Placement(turn_index=0), obj=ReasoningStart()))
        assert release.wait(5)

    buffer.append_line.side_effect = fail_cache
    buffer.mark_truncated.side_effect = lambda: setattr(buffer, "truncated", True)
    with (
        mock_model_execution(side_effect=execute),
        patch("onyx.chat.history_store.save_chat_response_to_db") as persist,
    ):
        reader = _start_chat_turn(_make_setup(), MagicMock(), stream_buffer=buffer)
        try:
            assert cache_failed.wait(2)
            assert isinstance(next(reader), MessageResponseIDInfo)
            first = next(reader)
            assert isinstance(first, Packet)
            persist.assert_not_called()
        finally:
            release.set()
            remaining = list(reader)
        assert not any(isinstance(item, StreamingError) for item in remaining)
        persist.assert_called_once()
        assert replay_finished.wait(2)
    buffer.mark_done.assert_called_once()
    buffer.mark_truncated.assert_called_once()


def test_full_response_waits_for_execution_after_delivery_ends() -> None:
    entered = threading.Event()
    release = threading.Event()
    response_future = Future[ChatResponseOutcome]()

    def reply(
        _request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        entered.set()
        assert release.wait(5)
        return AssistantMessage(content=[TextContent(text="Finished answer")])

    prepared = _chat_agent(
        Agent(
            FakeModelClient(reply),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        )
    )

    with (
        patch("onyx.chat.execution.create_chat_agent", return_value=prepared),
        patch("onyx.chat.history_store.save_chat_response_to_db") as persist,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        reader = _start_chat_turn(
            _make_setup(), MagicMock(), response_future=response_future
        )
        try:
            assert entered.wait(2)
            ended_delivery: list[AnswerStreamPart] = [
                MessageResponseIDInfo(
                    mentions=[],
                    user_message_id=41,
                    reserved_assistant_message_id=42,
                ),
                StreamingError(error="Delivery gap", error_code="STREAM_GAP"),
            ]
            full = executor.submit(
                contextvars.copy_context().run,
                lambda: gather_stream_full(iter(ended_delivery), response_future),
            )
            with pytest.raises(TimeoutError):
                full.result(timeout=0.05)
            persist.assert_not_called()
            release.set()
            response = cast(ChatFullResponse, full.result(timeout=5))
            assert response.answer == "Finished answer"
            assert response.error_msg == "Delivery gap"
            list(reader)
            assert (
                persist.call_args.kwargs["response"]
                is response_future.result().response
            )
        finally:
            release.set()
            list(reader)


@pytest.mark.parametrize("failure_stage", ["execution", "projection"])
def test_failed_response_releases_full_response_waiter(failure_stage: str) -> None:
    response_future: Future[ChatResponseOutcome] = Future()
    with (
        mock_model_execution(
            side_effect=RuntimeError("Execution failed"),
        ),
        patch(
            "onyx.chat.persistence.chat_error",
            return_value=StreamingError(
                error="Execution failed", error_code="GENERATION_FAILED"
            ),
        ),
        patch("onyx.chat.history_store.save_chat_response_to_db"),
        patch(
            "onyx.chat.persistence.project_response",
            side_effect=ValueError("Invalid projection"),
        )
        if failure_stage == "projection"
        else nullcontext(),
    ):
        list(
            _start_chat_turn(
                _make_setup(), MagicMock(), response_future=response_future
            )
        )
        if failure_stage == "projection":
            with pytest.raises(ValueError, match="Invalid projection"):
                response_future.result()
        else:
            response = gather_stream_full(
                iter(
                    [
                        MessageResponseIDInfo(
                            mentions=[],
                            user_message_id=41,
                            reserved_assistant_message_id=42,
                        )
                    ]
                ),
                response_future,
            )
            assert response.answer == ""
            assert response.error_msg == "Execution failed"


@pytest.mark.parametrize(
    "save_behavior,execution_fails",
    [
        ("saved", False),
        ("failed", False),
        ("failed", True),
        ("late_success", False),
        ("late_failure", False),
    ],
)
def test_full_response_reports_save_outcome_after_delivery_ends(
    save_behavior: str,
    execution_fails: bool,
) -> None:
    response_future = Future[ChatResponseOutcome]()
    save_started = threading.Event()
    release_save = threading.Event()
    save_finished = threading.Event()
    is_late = save_behavior.startswith("late_")

    def save(
        *, message_id: int, response: ChatResponseSnapshot, **_kwargs: Any
    ) -> None:
        assert message_id == 1000
        assert response.answer == ("" if execution_fails else "Partial answer")
        save_started.set()
        try:
            assert release_save.wait(5)
            if save_behavior in {"failed", "late_failure"}:
                raise RuntimeError("Database unavailable")
        finally:
            save_finished.set()

    with (
        mock_model_execution(
            side_effect=RuntimeError("Generation failed") if execution_fails else None,
        ),
        patch(
            "onyx.chat.persistence.chat_error",
            return_value=StreamingError(
                error="Generation failed", error_code="GENERATION_FAILED"
            ),
        ),
        patch("onyx.chat.history_store.save_chat_response_to_db", side_effect=save),
        patch(
            "onyx.chat.persistence.PERSISTENCE_WAIT_SECONDS",
            0.15 if is_late else 5,
        ),
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        reader = _start_chat_turn(
            _make_setup(), MagicMock(), response_future=response_future
        )
        try:
            assert save_started.wait(2)
            ended_delivery: list[AnswerStreamPart] = [
                MessageResponseIDInfo(
                    mentions=[],
                    user_message_id=41,
                    reserved_assistant_message_id=1000,
                ),
                StreamingError(error="Delivery gap", error_code="STREAM_GAP"),
            ]
            full = executor.submit(
                contextvars.copy_context().run,
                lambda: gather_stream_full(iter(ended_delivery), response_future),
            )
            with pytest.raises(TimeoutError):
                full.result(timeout=0.03)
            if not is_late:
                release_save.set()
            response = cast(ChatFullResponse, full.result(timeout=2))
            outcome = response_future.result()
            expected = (
                PersistenceStatus.UNCONFIRMED
                if is_late
                else (
                    PersistenceStatus.FAILED
                    if save_behavior == "failed"
                    else PersistenceStatus.SAVED
                )
            )
            assert outcome.persistence_status == expected
            assert outcome.response.error == (
                "Generation failed" if execution_fails else None
            )
            assert response.answer == ("" if execution_fails else "Partial answer")
            expected_errors = ["Generation failed"] if execution_fails else []
            if expected != PersistenceStatus.SAVED:
                expected_errors.append(PERSISTENCE_ERROR_MESSAGES[expected])
            assert response.error_msg == (
                "\n".join(expected_errors) if expected_errors else "Delivery gap"
            )
            if is_late:
                assert not save_finished.is_set()
                release_save.set()
                assert save_finished.wait(2)
                assert response_future.result() is outcome
            packets = list(reader)
            save_errors = [
                packet
                for packet in packets
                if isinstance(packet, StreamingError)
                and packet.error_code == "RESPONSE_SAVE_ERROR"
            ]
            assert len(save_errors) == (0 if expected == PersistenceStatus.SAVED else 1)
        finally:
            release_save.set()
            assert save_finished.wait(2)
            list(reader)


def test_blocked_responses_do_not_prevent_new_chat_turns() -> None:
    release = threading.Event()
    started = [threading.Event() for _ in range(35)]
    readers: list[ChatStream] = []

    def execute(
        setup: ChatTurnSetup,
        _user: User,
        _index: int,
        _state: Future[ChatResponseOutcome],
        _emitter: Emitter,
        _signal: CancellationSignal,
        _filters: bool,
    ) -> None:
        started[setup.responses[0].message_id - 1000].set()
        assert release.wait(10)

    with (
        mock_model_execution(side_effect=execute),
        patch("onyx.chat.history_store.save_chat_response_to_db"),
    ):
        try:
            for index in range(len(started)):
                setup = _make_setup()
                setup.responses[0] = setup.responses[0].model_copy(
                    update={"message_id": 1000 + index}
                )
                readers.append(_start_chat_turn(setup, MagicMock()))
            assert all(event.wait(5) for event in started)
        finally:
            release.set()
            for reader in readers:
                list(reader)


def test_preparation_failure_reports_error_before_delivery() -> None:
    request = SendMessageRequest(message="Question", chat_session_id=uuid4())
    with (
        patch(
            "onyx.chat.process_message.prepare_chat_turn",
            side_effect=ValueError("Preparation failed"),
        ) as prepare,
        patch("onyx.chat.execution.StreamBufferWriter") as delivery,
    ):
        packets = list(_stream_chat_turn(request, MagicMock(spec=User)))
    prepare.assert_called_once()
    delivery.assert_not_called()
    assert any(isinstance(packet, StreamingError) for packet in packets)


@pytest.mark.parametrize("incognito", [False, True])
def test_api_execution_uses_threads_and_preserves_tenant_after_reader_closes(
    chat_workers: list[Future[Run | None]],
    incognito: bool,
) -> None:
    from onyx.agents.tools import AgentTool, ToolInvocation
    from onyx.llm.models import ToolCall, ToolResult
    from shared_configs.contextvars import (
        CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR,
        CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR,
    )

    async def exercise() -> None:
        api_thread = threading.get_ident()
        tool_entered = threading.Event()
        release_tool = threading.Event()
        saved = threading.Event()
        tenant = "stream-lifecycle-tenant"

        def tool(_invocation: ToolInvocation) -> ToolResult:
            assert threading.get_ident() != api_thread
            assert CURRENT_TENANT_ID_CONTEXTVAR.get() == tenant
            assert CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR.get() == (
                IncognitoRecordMode.USAGE_ONLY.value if incognito else None
            )
            assert CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR.get() == (
                str(setup.chat_session_id) if incognito else None
            )
            tool_entered.set()
            assert release_tool.wait(timeout=5)
            return ToolResult(content="Finished")

        replies = iter(
            [
                AssistantMessage(
                    content=[ToolCall(id="work", name="work", arguments={})]
                ),
                AssistantMessage(content=[TextContent(text="Answer")]),
            ]
        )
        agent = Agent(
            FakeModelClient(lambda *_: next(replies)),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            tools=[
                AgentTool(
                    definition=ToolDefinition(
                        name="work", description="", parameters={}
                    ),
                    execute=tool,
                )
            ],
        )
        prepared = _chat_agent(agent, max_steps=2)

        setup = _make_setup()
        setup.incognito_record_mode = (
            IncognitoRecordMode.USAGE_ONLY if incognito else None
        )
        response_future = Future[ChatResponseOutcome]()
        token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant)
        mode_token = CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR.set("outer-mode")
        session_token = CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR.set("outer-session")

        def launch() -> ChatStream:
            reader = start_chat_turn(setup, MagicMock(), response_future)
            assert CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR.get() == "outer-mode"
            assert CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR.get() == "outer-session"
            return reader

        try:
            with (
                patch("onyx.chat.execution.create_chat_agent", return_value=prepared),
                patch(
                    "onyx.chat.history_store.save_chat_response_to_db",
                    side_effect=lambda **_: saved.set(),
                ),
                patch("onyx.chat.history_store.save_incognito_response"),
                patch(
                    "onyx.chat.execution.StreamBufferWriter",
                    return_value=MagicMock(truncated=False),
                ),
                ThreadPoolExecutor(max_workers=1) as worker,
            ):
                reader = await asyncio.wrap_future(
                    worker.submit(
                        contextvars.copy_context().run,
                        launch,
                    )
                )
                try:
                    assert await asyncio.wrap_future(
                        worker.submit(
                            contextvars.copy_context().run, lambda: tool_entered.wait(5)
                        )
                    )
                    assert isinstance(reader, ChatStream)
                    reader.close()
                finally:
                    release_tool.set()
                outcome = await asyncio.wrap_future(
                    worker.submit(
                        contextvars.copy_context().run,
                        lambda: response_future.result(timeout=5),
                    )
                )
                assert isinstance(outcome, ChatResponseOutcome)
                assert outcome.response.answer == "Answer"
                assert saved.is_set()
                await asyncio.wrap_future(
                    worker.submit(
                        contextvars.copy_context().run,
                        lambda: _wait_for_chat_workers(chat_workers),
                    )
                )
        finally:
            CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR.reset(session_token)
            CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR.reset(mode_token)
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

    asyncio.run(exercise())


def test_stop_retains_turn_while_preparation_drains(
    chat_workers: list[Future[Run | None]],
) -> None:
    entered, release, saved = threading.Event(), threading.Event(), threading.Event()
    agent = Agent(
        FakeModelClient(
            lambda *_: pytest.fail("Cancelled preparation must not run the model")
        ),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
    )
    prepared = _chat_agent(agent)

    def prepare(
        _setup: ChatTurnSetup,
        _user: User,
        _index: int,
        _cancellation: CancellationSignal,
        _auto_filters: bool,
        **_kwargs: object,
    ) -> tuple[Agent, ChatFeature]:
        entered.set()
        assert release.wait(5)
        return prepared

    response_future = Future[ChatResponseOutcome]()
    with (
        patch("onyx.chat.execution.create_chat_agent", side_effect=prepare),
        patch(
            "onyx.chat.history_store.save_chat_response_to_db",
            side_effect=lambda **_: saved.set(),
        ),
    ):
        turn = ChatTurnExecution(_make_setup(), MagicMock(), response_future)
        _launch_turn(turn)
        try:
            assert entered.wait(timeout=3)
            turn.cancellation.cancel()
            assert not chat_workers[0].done()
            assert not saved.is_set()
        finally:
            release.set()
            turn.delivery.reader.close()
        _wait_for_chat_workers(chat_workers)
        assert response_future.result(timeout=1).response.cancelled
        assert saved.is_set()


def test_model_failure_does_not_cancel_comparison_response() -> None:

    def fail(
        _request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        raise ValueError("Invalid model response")

    def succeed(
        _request: GenerationRequest, signal: CancellationSignal
    ) -> AssistantMessage:
        time.sleep(0.05)
        signal.check()
        return AssistantMessage(content=[TextContent(text="Independent answer")])

    prepared = [
        _chat_agent(
            Agent(
                FakeModelClient(reply),
                generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            )
        )
        for reply in (fail, succeed)
    ]

    def prepare(
        _setup: ChatTurnSetup,
        _user: User,
        index: int,
        _cancellation: CancellationSignal,
        _auto_filters: bool,
        **_kwargs: object,
    ) -> tuple[Agent, ChatFeature]:
        return prepared[index]

    setup = _make_setup(2)
    setup.input_messages = []
    with (
        patch("onyx.chat.execution.create_chat_agent", side_effect=prepare),
        patch("onyx.chat.history_store.save_chat_response_to_db") as save,
    ):
        packets = list(_start_chat_turn(setup, MagicMock()))
    responses = {
        call.kwargs["message_id"]: call.kwargs["response"]
        for call in save.call_args_list
    }
    assert responses[setup.responses[0].message_id].error
    assert responses[setup.responses[1].message_id].answer == "Independent answer"
    assert not responses[setup.responses[1].message_id].cancelled
    assert (
        len([packet for packet in packets if isinstance(packet, StreamingError)]) == 1
    )


def test_renderer_attachment_failure_cancels_run_before_saving() -> None:
    agent = Agent(
        FakeModelClient(lambda *_: pytest.fail("Unbound response must not generate")),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
    )
    prepared = _chat_agent(agent)
    setup = _make_setup()
    setup.responses[0] = setup.responses[0].model_copy(update={"llm": agent.llm})
    with (
        patch("onyx.chat.execution.create_chat_agent", return_value=prepared),
        patch(
            "onyx.chat.execution.ResponsePresenter",
            side_effect=ValueError("Renderer unavailable"),
        ),
        patch("onyx.chat.history_store.save_chat_response_to_db") as save,
    ):
        packets = list(_start_chat_turn(setup, MagicMock()))
        save.assert_called_once()
        assert save.call_args.kwargs["response"].error
        assert any(isinstance(packet, StreamingError) for packet in packets)
    assert not agent.state.messages


def test_response_cancelled_before_entry_is_saved(
    chat_workers: list[Future[Run | None]],
) -> None:
    response_future: Future[ChatResponseOutcome] = Future()

    with (
        patch("onyx.chat.execution.create_chat_agent") as create_agent,
        patch("onyx.chat.history_store.save_chat_response_to_db") as save,
    ):
        turn = ChatTurnExecution(_make_setup(), MagicMock(), response_future)
        turn.cancellation.cancel()
        _launch_turn(turn)
        _wait_for_chat_workers(chat_workers)
        create_agent.assert_not_called()
        save.assert_called_once()
        assert save.call_args.kwargs["response"].cancelled
        assert response_future.result(timeout=1).response.cancelled
        assert chat_workers[0].done()


def test_rejected_turn_finishes_when_cleanup_worker_cannot_start(
    chat_workers: list[Future[Run | None]],
) -> None:

    outcome = Future[ChatResponseOutcome]()
    turn = ChatTurnExecution(_make_setup(), MagicMock(), outcome)
    launched: list[str] = []
    released = threading.Event()

    def start_job(
        operation: Callable[[], Run | None], *, name: str, daemon: bool = True
    ) -> Future[Run | None]:
        launched.append(name)
        if len(launched) <= 2:
            raise RuntimeError("Worker unavailable")
        worker = start_thread_future(operation, name=name, daemon=daemon)
        chat_workers.append(worker)
        return worker

    with (
        patch("onyx.chat.execution.start_thread_future", side_effect=start_job),
        patch.object(
            turn.setup.admission, "release", side_effect=lambda **_: released.set()
        ) as release_admission,
        patch("onyx.chat.history_store.save_chat_response_to_db") as save,
    ):
        with pytest.raises(RuntimeError, match="Worker unavailable"):
            _launch_turn(turn)
        assert released.wait(5)
        with pytest.raises(RuntimeError, match="Worker unavailable"):
            outcome.result(timeout=1)
        assert launched == ["chat-control", "chat-status-cleanup"]
        release_admission.assert_called_once()
        save.assert_not_called()
        _wait_for_chat_workers(chat_workers)


def test_rejection_returns_while_processing_status_cleanup_is_blocked(
    chat_workers: list[Future[Run | None]],
) -> None:
    entered = threading.Event()
    release = threading.Event()

    outcome = Future[ChatResponseOutcome]()
    turn = ChatTurnExecution(_make_setup(), MagicMock(), outcome)

    def start_job(
        operation: Callable[[], Run | None], *, name: str, daemon: bool = True
    ) -> Future[Run | None]:
        if name == "chat-control":
            raise RuntimeError("Control worker unavailable")
        worker = start_thread_future(operation, name=name, daemon=daemon)
        chat_workers.append(worker)
        return worker

    def processing_status(*, value: bool, **_kwargs: Any) -> None:
        if not value:
            entered.set()
            assert release.wait(5)

    with (
        patch("onyx.chat.execution.start_thread_future", side_effect=start_job),
        patch.object(
            turn.setup.admission,
            "release",
            side_effect=lambda **_: processing_status(value=False),
        ),
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        request = executor.submit(
            contextvars.copy_context().run, lambda: _launch_turn(turn)
        )
        try:
            assert entered.wait(5)
            with pytest.raises(RuntimeError, match="Control worker unavailable"):
                request.result(timeout=1)
            assert not chat_turn_work.wait_idle(timeout=0)
            release.set()
            assert chat_turn_work.wait_idle(timeout=5)
        finally:
            release.set()
            assert chat_turn_work.wait_idle(timeout=5)


def test_response_workers_track_generations_and_share_one_event_consumer(
    chat_workers: list[Future[Run | None]],
) -> None:
    setup = _make_setup(n_models=2)

    models_entered = threading.Barrier(2)
    model_threads: dict[int, int] = {}
    preparation_threads: dict[int, int] = {}
    observer_threads: set[int] = set()
    lock = threading.Lock()
    launched: list[str] = []

    def start_job(
        operation: Callable[[], Run | None], *, name: str, daemon: bool = True
    ) -> Future[Run | None]:
        launched.append(name)
        worker = start_thread_future(operation, name=name, daemon=daemon)
        if name == "chat-control":
            assert not daemon
            chat_workers.append(worker)
        return worker

    def prepare(
        _setup: ChatTurnSetup,
        _user: User,
        index: int,
        _cancellation: CancellationSignal,
        _auto_filters: bool,
        **_kwargs: object,
    ) -> tuple[Agent, ChatFeature]:
        with lock:
            preparation_threads[index] = threading.get_ident()

        def generate(
            _request: GenerationRequest, _signal: CancellationSignal
        ) -> AssistantMessage:
            with lock:
                model_threads[index] = threading.get_ident()
            models_entered.wait(timeout=5)
            return AssistantMessage(content=[TextContent(text=f"answer {index}")])

        return _chat_agent(
            Agent(
                FakeModelClient(generate),
                generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            )
        )

    def observe(_event: AgentEvent) -> None:
        with lock:
            observer_threads.add(threading.get_ident())

    with (
        patch("onyx.chat.execution.create_chat_agent", side_effect=prepare),
        patch("onyx.chat.execution.start_thread_future", side_effect=start_job),
        patch("onyx.chat.execution.ResponsePresenter") as presenter,
        patch("onyx.chat.history_store.save_chat_response_to_db") as save,
    ):
        presenter.return_value.consume.side_effect = observe
        reader = start_chat_turn(setup, MagicMock())
        try:
            list(reader)
            _wait_for_chat_workers(chat_workers)
        finally:
            reader.close()
        assert save.call_count == 2
    assert launched == ["chat-control", "chat-response", "chat-response"]
    assert model_threads == preparation_threads
    assert len(set(model_threads.values())) == 2
    assert len(observer_threads) == 1
    assert observer_threads.isdisjoint(model_threads.values())


def test_stop_after_suspension_retains_root_cancellation_and_saves_once(
    chat_workers: list[Future[Run | None]],
) -> None:
    setup = _make_setup()

    started = threading.Event()
    runs: list[Run] = []
    response_future = Future[ChatResponseOutcome]()

    def register(run: Run) -> None:
        runs.append(run)
        started.set()

    coordinator = AgentCoordinator(ownership=FakeRunOwnership(register=register))
    agent = Agent(
        FakeModelClient(
            lambda *_: AssistantMessage(
                content=[ToolCall(id="question", name="question", arguments={})]
            )
        ),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=[
            AgentTool(
                definition=ToolDefinition(
                    name="question", description="", parameters={}
                ),
                execute=lambda _: PendingToolInput(
                    request_id="answer", prompt="Question", mode=InputMode.RESULT
                ),
            )
        ],
    )
    with (
        patch("onyx.chat.execution.create_chat_agent", return_value=_chat_agent(agent)),
        patch(
            "onyx.chat.execution.ChatRunStore",
            side_effect=lambda **kwargs: MagicMock(
                has_owned_work=False,
                may_park=lambda _run: False,
                bind=lambda *_args, **_kwargs: coordinator.view(
                    store=kwargs["root_response"],
                    ownership=FakeRunOwnership(register=register),
                ),
            ),
        ),
        patch("onyx.chat.history_store.save_chat_response_to_db") as save,
    ):
        turn = ChatTurnExecution(setup, MagicMock(), response_future)
        _launch_turn(turn)
        reader = turn.delivery.reader
        try:
            assert started.wait(5)
            assert runs[0].wait_until_settled(5).status == RunStatus.SUSPENDED
            assert runs[0].wait_for_idle(5)
            assert not response_future.done()
            assert not chat_workers[0].done()
            setup.cache.exists.return_value = True
            outcome = response_future.result(timeout=5)
            assert outcome.response.cancelled
            assert outcome.persistence_status == PersistenceStatus.SAVED
            list(reader)
            _wait_for_chat_workers(chat_workers)
            assert save.call_count == 1
        finally:
            reader.close()
            assert coordinator.close(5)


def test_stop_cache_failure_retries_and_keeps_polling_ownership(
    chat_workers: list[Future[Run | None]],
) -> None:
    setup = _make_setup()
    provider_entered = threading.Event()
    cache_failed = threading.Event()
    cache_recovered = threading.Event()
    polled_after_completion = threading.Event()
    outcome = Future[ChatResponseOutcome]()

    store = MagicMock(spec=ChatRunStore)
    store.has_owned_work = True

    def generate(
        _request: GenerationRequest, signal: CancellationSignal
    ) -> AssistantMessage:
        cancelled = threading.Event()
        with signal.on_cancel(cancelled.set):
            provider_entered.set()
            assert cancelled.wait(5)
        signal.check()
        raise AssertionError("Cancelled provider must not produce an answer")

    def stop_read(_key: str) -> bool:
        if cache_recovered.is_set():
            return True
        if provider_entered.is_set():
            cache_failed.set()
            raise ConnectionError("Cache unavailable")
        return False

    def poll_owned_runs() -> None:
        if outcome.done():
            polled_after_completion.set()
            store.has_owned_work = False

    store.poll_control.side_effect = poll_owned_runs
    setup.cache.exists.side_effect = stop_read
    turn = ChatTurnExecution(setup, MagicMock(), outcome)
    turn._stores.append(store)
    with (
        patch(
            "onyx.chat.execution.create_chat_agent",
            return_value=_chat_agent(
                Agent(
                    FakeModelClient(generate),
                    generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                )
            ),
        ),
        patch("onyx.chat.history_store.save_chat_response_to_db") as save,
        patch("onyx.chat.execution._CANCEL_POLL_INTERVAL_S", 0.01),
        patch("onyx.chat.execution.PROCESSING_REFRESH_INTERVAL_S", 0),
        patch.object(turn.setup.admission, "release") as release_admission,
    ):
        _launch_turn(turn)
        try:
            assert cache_failed.wait(5)
            assert not turn.cancellation.cancelled
            assert not outcome.done()
            cache_recovered.set()
            assert outcome.result(timeout=5).response.cancelled
            assert polled_after_completion.wait(5)
            _wait_for_chat_workers(chat_workers)
            assert save.call_count == 1
            release_admission.assert_called_once()

        finally:
            turn.delivery.reader.close()
            _wait_for_chat_workers(chat_workers)


def test_storage_ownership_failure_reports_failed_response_without_writing(
    chat_workers: list[Future[Run | None]],
) -> None:
    setup = _make_setup()
    outcome = Future[ChatResponseOutcome]()

    def reject_save(_run: Run) -> None:
        raise RuntimeError("Response ownership was lost")

    coordinator = AgentCoordinator(store=FakeRunStore(save=reject_save))
    with (
        mock_model_execution(),
        patch(
            "onyx.chat.execution.ChatRunStore",
            return_value=MagicMock(
                has_owned_work=False,
                bind=lambda *_args, **_kwargs: coordinator,
            ),
        ),
        patch("onyx.chat.history_store.save_chat_response_to_db") as save,
    ):
        reader = start_chat_turn(setup, MagicMock(), outcome)
        try:
            result = outcome.result(timeout=5)
            assert result.persistence_status == PersistenceStatus.FAILED
            assert result.response.answer == "Partial answer"
            errors = [packet for packet in reader if isinstance(packet, StreamingError)]
            assert len(errors) == 1
            assert errors[0].error_code == "RESPONSE_SAVE_ERROR"
            assert "ownership" not in errors[0].error
            save.assert_not_called()
            _wait_for_chat_workers(chat_workers)
        finally:
            reader.close()
            assert coordinator.close(5)


def test_stop_cache_timeout_allows_next_ownership_poll(
    caplog: pytest.LogCaptureFixture,
) -> None:
    setup = _make_setup()
    control_cache = MagicMock()
    control_cache.exists.side_effect = [TimeoutError("Cache deadline exceeded"), False]
    setup.admission.cache = control_cache
    store = MagicMock(spec=ChatRunStore)
    turn = ChatTurnExecution(setup, MagicMock())
    turn._stores.append(store)
    turn._last_stop_check = 0
    turn._poll_control()
    assert "Failed to read chat Stop request" in caplog.text
    turn._last_stop_check = 0
    turn._poll_control()
    assert store.poll_control.call_count == 2
    assert control_cache.exists.call_count == 2
    setup.cache.exists.assert_not_called()
    assert not turn.cancellation.cancelled


def test_processing_marker_clears_after_inflight_refresh() -> None:
    refresh_entered = threading.Event()
    release_refresh = threading.Event()
    values: list[bool] = []
    turn = ChatTurnExecution(_make_setup(n_models=0), MagicMock())
    turn._last_refresh = 0

    def processing_status(*, value: bool, **_kwargs: Any) -> None:
        if value:
            refresh_entered.set()
            assert release_refresh.wait(5)
        values.append(value)

    with (
        patch.object(
            turn.setup.admission,
            "refresh",
            side_effect=lambda: processing_status(value=True),
        ),
        patch.object(
            turn.setup.admission,
            "release",
            side_effect=lambda **_: processing_status(value=False),
        ),
    ):
        control = start_thread_future(turn.run, name="test-chat-control")
        try:
            assert refresh_entered.wait(5)
            turn.delivery.finish()
            assert not control.done()
            assert not values
            release_refresh.set()
            control.result(timeout=5)
            assert values == [True, False]
            assert control.done()
        finally:
            release_refresh.set()
            turn.delivery.finish()
            control.result(timeout=5)


def test_processing_marker_failure_does_not_cancel_chat() -> None:
    turn = ChatTurnExecution(_make_setup(), MagicMock())
    with patch.object(
        turn.setup.admission,
        "refresh",
        side_effect=[ConnectionError("offline"), None],
    ) as processing:
        turn._last_refresh = 0
        turn._poll_control()
        assert not turn.cancellation.cancelled
        turn._last_refresh = 0
        turn._poll_control()
        assert processing.call_count == 2
        assert not turn.cancellation.cancelled


@pytest.mark.parametrize("dev_mode", [False, True])
def test_worker_traceback_only_reaches_development_clients(dev_mode: bool) -> None:
    with (
        patch("onyx.chat.errors.DEV_MODE", dev_mode),
        patch(
            "onyx.chat.execution.create_chat_agent",
            side_effect=RuntimeError("worker-frame"),
        ),
        patch("onyx.chat.history_store.save_chat_response_to_db"),
    ):
        packets = _collect_chat_turn(_make_setup())
    errors = [packet for packet in packets if isinstance(packet, StreamingError)]
    assert len(errors) == 1
    assert errors[0].error_code != "STREAM_WRITER_ERROR"
    if dev_mode:
        assert errors[0].stack_trace and "worker-frame" in errors[0].stack_trace
    else:
        assert errors[0].stack_trace is None


def test_save_completion_wakes_control_without_waiting_for_next_poll(
    chat_workers: list[Future[Run | None]],
) -> None:
    save_started = threading.Event()
    release_save = threading.Event()
    control_waiting = threading.Event()
    turn = ChatTurnExecution(_make_setup(), MagicMock())
    wait_for_change = turn._completion_changed.wait

    def save(**_kwargs: Any) -> None:
        save_started.set()
        assert release_save.wait(5)

    def wait_for_completion(timeout: float | None = None) -> bool:
        control_waiting.set()
        return wait_for_change(timeout)

    with (
        mock_model_execution(),
        patch("onyx.chat.history_store.save_chat_response_to_db", side_effect=save),
        # Completion must wake the controller independently of the polling interval.
        patch("onyx.chat.execution._CANCEL_POLL_INTERVAL_S", 60),
        patch.object(turn._completion_changed, "wait", side_effect=wait_for_completion),
        patch.object(turn.setup.admission, "release") as release_admission,
    ):
        _launch_turn(turn)
        control = chat_workers[0]
        try:
            assert save_started.wait(5)
            assert control_waiting.wait(5)
            assert not chat_workers[0].done()
            release_admission.assert_not_called()
            release_save.set()
            _wait_for_chat_workers([control])
            assert chat_workers[0].done()
            assert turn.delivery.finished.done()
            release_admission.assert_called_once()
        finally:
            release_save.set()
            turn._completion_changed.set()
            turn.delivery.reader.close()
            _wait_for_chat_workers([control])


def test_save_timeout_retains_processing_status_until_worker_drains(
    chat_workers: list[Future[Run | None]],
) -> None:
    save_started = threading.Event()
    release_save = threading.Event()
    status_cleared = threading.Event()
    outcome = Future[ChatResponseOutcome]()

    turn = ChatTurnExecution(_make_setup(), MagicMock(), outcome)

    def save(**_kwargs: Any) -> None:
        save_started.set()
        assert release_save.wait(5)

    def processing_status(*, value: bool, **_kwargs: Any) -> None:
        if not value:
            status_cleared.set()

    with (
        mock_model_execution(),
        patch("onyx.chat.history_store.save_chat_response_to_db", side_effect=save),
        patch("onyx.chat.persistence.PERSISTENCE_WAIT_SECONDS", 0.05),
        patch("onyx.chat.execution._CANCEL_POLL_INTERVAL_S", 0.01),
        patch.object(
            turn.setup.admission,
            "release",
            side_effect=lambda **_: processing_status(value=False),
        ),
    ):
        _launch_turn(turn)
        try:
            assert save_started.wait(5)
            assert (
                outcome.result(timeout=5).persistence_status
                == PersistenceStatus.UNCONFIRMED
            )
            assert not status_cleared.is_set()
            assert not turn.delivery.finished.done()
            assert not chat_workers[0].done()
            release_save.set()
            _wait_for_chat_workers(chat_workers)
            assert status_cleared.is_set()
            list(turn.delivery.reader)
        finally:
            release_save.set()
            turn.delivery.reader.close()
            _wait_for_chat_workers(chat_workers)


def test_control_failure_retains_turn_and_polls_ownership_until_workers_drain(
    chat_workers: list[Future[Run | None]],
) -> None:
    entered = threading.Event()
    release = threading.Event()
    polled_after_failure = threading.Event()
    outcome = Future[ChatResponseOutcome]()

    store = MagicMock(spec=ChatRunStore)
    store.has_owned_work = True
    turn = ChatTurnExecution(_make_setup(), MagicMock(), outcome)
    turn._stores.append(store)
    prepared = _chat_agent(
        Agent(
            FakeModelClient(
                lambda *_: pytest.fail("Cancelled preparation must not generate")
            ),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        )
    )

    def prepare(*_args: object, **_kwargs: object) -> tuple[Agent, ChatFeature]:
        entered.set()
        assert release.wait(5)
        return prepared

    failed = False
    poll_control = turn._poll_control

    def poll() -> None:
        nonlocal failed
        if entered.is_set() and not failed:
            failed = True
            raise RuntimeError("Control iteration failed")
        poll_control()

    def poll_ownership() -> None:
        if turn.cancellation.cancelled:
            polled_after_failure.set()
        if outcome.done():
            store.has_owned_work = False

    store.poll_control.side_effect = poll_ownership
    with (
        patch("onyx.chat.execution.create_chat_agent", side_effect=prepare),
        patch("onyx.chat.history_store.save_chat_response_to_db"),
        patch.object(turn, "_poll_control", side_effect=poll),
        patch("onyx.chat.execution._CANCEL_POLL_INTERVAL_S", 0.01),
    ):
        _launch_turn(turn)
        try:
            assert entered.wait(5)
            assert polled_after_failure.wait(5)
            assert not chat_workers[0].done()
            assert not outcome.done()
            release.set()
            assert outcome.result(timeout=5).response.cancelled
            _wait_for_chat_workers(chat_workers)
        finally:
            release.set()
            turn.delivery.reader.close()
            _wait_for_chat_workers(chat_workers)


def test_failed_ownership_poll_does_not_starve_other_stores() -> None:
    turn = ChatTurnExecution(_make_setup(), MagicMock())
    failed = MagicMock(spec=ChatRunStore)
    healthy = MagicMock(spec=ChatRunStore)
    failed.poll_control.side_effect = RuntimeError("Ownership poll failed")
    turn._stores.append(failed)
    turn._stores.append(healthy)
    turn._poll_control()
    assert turn.cancellation.cancelled
    healthy.poll_control.assert_called_once()
    failed.poll_control.side_effect = None
    turn._poll_control()
    assert failed.poll_control.call_count == 2
    assert healthy.poll_control.call_count == 2


def test_worker_without_outcome_finishes_turn_with_error(
    chat_workers: list[Future[Run | None]],
) -> None:
    outcome = Future[ChatResponseOutcome]()
    turn = ChatTurnExecution(_make_setup(), MagicMock(), outcome)

    with (
        patch.object(turn, "_run_response", return_value=None),
        patch("onyx.chat.execution._CANCEL_POLL_INTERVAL_S", 0.01),
    ):
        _launch_turn(turn)
        try:
            with pytest.raises(RuntimeError, match="finished without an outcome"):
                outcome.result(timeout=5)
            _wait_for_chat_workers(chat_workers)
            assert turn.cancellation.cancelled
            assert turn.delivery.is_closing
        finally:
            turn.delivery.reader.close()
            _wait_for_chat_workers(chat_workers)


def test_missing_response_outcome_cancels_run_and_drains_other_responses() -> None:
    turn = ChatTurnExecution(_make_setup(), MagicMock())
    run = MagicMock(spec=Run)
    run.id = str(uuid4())
    run.status = RunStatus.COMPLETE
    run.wait_for_idle.return_value = True
    run.delivery_failed = False
    persistence = ChatResponsePersistence(
        coordinator=AgentCoordinator(),
        history_store=MagicMock(),
        model_index=0,
        llm=turn.setup.responses[0].llm,
        delivery=turn.delivery,
        outcome=Future[ChatResponseOutcome](),
    )
    worker = Future[Run | None]()
    worker.set_result(run)
    other_worker = Future[Run | None]()
    other_worker.set_result(None)
    other_persistence = ChatResponsePersistence(
        coordinator=AgentCoordinator(),
        history_store=MagicMock(),
        model_index=1,
        llm=turn.setup.responses[0].llm,
        delivery=turn.delivery,
        outcome=Future[ChatResponseOutcome](),
    )
    turn._response_workers[worker] = persistence
    turn._response_workers[other_worker] = other_persistence
    turn._poll_responses()
    assert isinstance(persistence.outcome.exception(), RuntimeError)
    assert isinstance(other_persistence.outcome.exception(), RuntimeError)
    run.cancel.assert_called_once()
    assert other_worker not in turn._response_workers
    turn._poll_responses()
    assert not turn._response_workers


def test_stop_waits_for_model_read_and_persistence_before_ending_delivery(
    chat_workers: list[Future[Run | None]],
) -> None:
    entered, release = threading.Event(), threading.Event()
    outcome = Future[ChatResponseOutcome]()

    def generate(
        _request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        entered.set()
        assert release.wait(5)
        return AssistantMessage(content=[TextContent(text="Late output")])

    prepared = _chat_agent(
        Agent(
            FakeModelClient(generate),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        )
    )
    turn = ChatTurnExecution(_make_setup(), MagicMock(), outcome)
    with (
        patch.object(turn.setup.admission, "release") as release_admission,
        patch("onyx.chat.execution.create_chat_agent", return_value=prepared),
        patch("onyx.chat.history_store.save_chat_response_to_db"),
        patch(
            "onyx.chat.execution.is_stop_requested",
            side_effect=lambda *_args, **_kwargs: entered.is_set(),
        ),
        patch("onyx.chat.execution._CANCEL_POLL_INTERVAL_S", 0.01),
    ):
        _launch_turn(turn)
        try:
            assert entered.wait(3)
            reader = start_thread_future(
                lambda: list(turn.delivery.reader), name="test-reader"
            )
            with pytest.raises(TimeoutError):
                reader.result(timeout=0.1)
            assert turn.cancellation.cancelled
            assert not chat_workers[0].done()
            assert not outcome.done()
            release_admission.assert_not_called()
            release.set()
            assert outcome.result(timeout=3).response.cancelled
            _wait_for_chat_workers(chat_workers)
            packets = reader.result(timeout=2)
            assert any(
                isinstance(packet, Packet)
                and isinstance(packet.obj, OverallStop)
                and packet.obj.stop_reason == "user_cancelled"
                for packet in packets
            )
            release_admission.assert_called_once()
        finally:
            release.set()
            turn.delivery.reader.close()
            _wait_for_chat_workers(chat_workers)


@pytest.mark.parametrize("construction_fails", [False, True])
def test_stream_start_failure_releases_admission_once(construction_fails: bool) -> None:
    setup = _make_setup()

    released = threading.Event()
    setup.admission.release.side_effect = lambda **_: released.set()
    constructor = (
        patch(
            "onyx.chat.execution.ChatTurnExecution", side_effect=RuntimeError("failed")
        )
        if construction_fails
        else patch(
            "onyx.chat.execution.start_thread_future",
            side_effect=RuntimeError("failed"),
        )
    )
    with (
        patch("onyx.chat.process_message.prepare_chat_turn", return_value=setup),
        patch("onyx.chat.execution.StreamBufferWriter"),
        constructor,
    ):
        packets = list(_stream_chat_turn(_make_request(), MagicMock()))
        assert released.wait(5)
    assert any(isinstance(packet, StreamingError) for packet in packets)
    setup.admission.release.assert_called_once()


def test_startup_cleanup_failure_restores_calling_context() -> None:
    from shared_configs.contextvars import (
        CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR,
        CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR,
    )

    setup = _make_setup()
    setup.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY
    setup.admission.release.side_effect = RuntimeError("release failed")
    with (
        patch(
            "onyx.chat.execution.StreamBufferWriter",
            side_effect=RuntimeError("buffer failed"),
        ),
        pytest.raises(RuntimeError, match="release failed"),
    ):
        start_chat_turn(setup, MagicMock())
    setup.admission.release.assert_called_once()
    assert CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR.get() is None
    assert CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR.get() is None


@pytest.mark.parametrize("n_models", [1, 2])
@pytest.mark.parametrize("fails", [False, True])
def test_writer_reports_tool_usage_once_after_reader_disconnect(
    chat_workers: list[Future[Run | None]],
    n_models: int,
    fails: bool,
) -> None:
    from onyx.utils.fleet_query_telemetry import (
        CURRENT_QUERY_OBSERVATION,
        QueryMode,
        QueryObservation,
        observe_chat_packets,
    )
    from onyx.utils.fleet_telemetry import ToolKind

    released = threading.Event()
    observation = QueryObservation(channel="api", mode=QueryMode.CHAT)

    def run_until_released(*args: Any) -> None:
        emitter: Emitter = args[4]
        current = CURRENT_QUERY_OBSERVATION.get()
        assert current is observation
        current.tool_started(ToolKind.SEARCH)
        emitter.emit(Packet(placement=Placement(turn_index=0), obj=ReasoningStart()))
        assert released.wait(timeout=5)
        current.tool_started(ToolKind.WEB_SEARCH)
        if fails:
            raise RuntimeError("private failure after tool usage")

    with (
        mock_model_execution(side_effect=run_until_released),
        patch("onyx.chat.execution.load_settings"),
        patch("onyx.chat.history_store.save_chat_response_to_db"),
        patch("onyx.utils.fleet_query_telemetry.emit_telemetry") as sink,
    ):
        stream = start_chat_turn(
            _make_setup(n_models=n_models),
            MagicMock(),
            query_observation=observation,
        )
        reader = observe_chat_packets(stream, channel="api", observation=observation)
        try:
            next(reader)
            assert isinstance(reader, Generator)
            reader.close()
            sink.assert_not_called()
        finally:
            released.set()
            stream.close()
            _wait_for_chat_workers(chat_workers)
        sink.assert_called_once()
        data = sink.call_args.args[1]
        assert data["tool_usage"] == "search_and_other"
        assert data["outcome"] == ("failure" if fails else "success")
        assert "private" not in str(data)


@pytest.mark.parametrize("n_models", [1, 2])
def test_chat_delivery_reports_the_cycle_of_the_first_answer(
    chat_workers: list[Future[Run | None]], n_models: int
) -> None:
    from onyx.utils.fleet_query_telemetry import QueryMode, QueryObservation

    observation = QueryObservation(channel="api", mode=QueryMode.CHAT)

    def answer_then_keep_working(**kwargs: Any) -> None:
        emitter = kwargs["emitter"]
        emitter.llm_step_started()
        emitter.llm_step_started()
        emitter.emit(
            Packet(
                placement=Placement(turn_index=1),
                obj=AgentResponseDelta(content="private answer"),
            )
        )
        emitter.llm_step_started()

    with (
        patch_execution(side_effect=answer_then_keep_working),
        patch("onyx.chat.execution.load_settings"),
        patch("onyx.chat.history_store.save_chat_response_to_db"),
        patch("onyx.utils.fleet_query_telemetry.emit_telemetry") as sink,
    ):
        stream = start_chat_turn(
            _make_setup(n_models=n_models),
            MagicMock(),
            query_observation=observation,
        )
        try:
            list(stream)
        finally:
            stream.close()
            _wait_for_chat_workers(chat_workers)
        sink.assert_called_once()
        data = sink.call_args.args[1]
        assert (data["outcome"], data["llm_cycles"]) == ("success", 2)
        assert data["first_answer_ms"] is not None
        assert "private" not in str(data)


def test_caller_wait_timeout_does_not_cancel_execution_outcome() -> None:
    outcome = Future[ChatResponseOutcome]()
    packets: list[AnswerStreamPart] = [
        MessageResponseIDInfo(
            mentions=[], user_message_id=41, reserved_assistant_message_id=42
        )
    ]
    with patch("onyx.chat.process_message.CHAT_RESPONSE_WAIT_TIMEOUT_S", 0.001):
        with pytest.raises(TimeoutError):
            gather_stream_full(iter(packets), outcome)
    assert not outcome.done()
    assert not outcome.cancelled()


def test_execution_deadline_cancels_work_but_waits_for_preparation_to_drain(
    chat_workers: list[Future[Run | None]],
) -> None:
    entered = threading.Event()
    release = threading.Event()
    outcome = Future[ChatResponseOutcome]()

    with patch("onyx.chat.execution.CHAT_EXECUTION_TIMEOUT_S", 0):
        turn = ChatTurnExecution(_make_setup(), MagicMock(), outcome)
    prepared = _chat_agent(
        Agent(
            FakeModelClient(lambda *_: pytest.fail("Expired work must not generate")),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        )
    )

    def prepare(*_args: object, **_kwargs: object) -> tuple[Agent, ChatFeature]:
        entered.set()
        assert release.wait(5)
        return prepared

    with (
        patch("onyx.chat.execution.create_chat_agent", side_effect=prepare),
        patch("onyx.chat.history_store.save_chat_response_to_db"),
        patch("onyx.chat.execution._CANCEL_POLL_INTERVAL_S", 0.01),
    ):
        _launch_turn(turn)
        try:
            assert entered.wait(5)
            assert not chat_workers[0].done()
            assert not outcome.done()
            release.set()
            # The response run starts past its deadline, so it ends at once.
            response = outcome.result(timeout=5).response
            assert response.cancelled
            assert response.response is not None
            assert response.response.failure is not None
            assert response.response.failure.kind == RunFailureKind.DEADLINE
            _wait_for_chat_workers(chat_workers)
            # The run reports its own deadline; the turn adds no second stop.
            assert _stop_reasons(list(turn.delivery.reader)) == ["timed_out"]
        finally:
            release.set()
            turn.delivery.reader.close()
            _wait_for_chat_workers(chat_workers)


def _stop_reasons(packets: Sequence[AnswerStreamPart]) -> list[str | None]:
    return [
        packet.obj.stop_reason
        for packet in packets
        if isinstance(packet, Packet) and isinstance(packet.obj, OverallStop)
    ]


def test_preparation_that_outlives_the_deadline_ends_the_turn_as_timed_out(
    chat_workers: list[Future[Run | None]],
) -> None:
    outcome = Future[ChatResponseOutcome]()
    with patch("onyx.chat.execution.CHAT_EXECUTION_TIMEOUT_S", 0):
        turn = ChatTurnExecution(_make_setup(), MagicMock(), outcome)

    def hang(
        _setup: object,
        _user: object,
        _index: int,
        cancellation: CancellationSignal,
        _auto_filters: bool,
        **_kwargs: object,
    ) -> tuple[Agent, ChatFeature]:
        # Preparation that never starts a run, e.g. a slow tool server.
        stopped = threading.Event()
        with cancellation.on_cancel(stopped.set):
            assert stopped.wait(5)
        cancellation.check()
        raise AssertionError("Preparation was not cancelled")

    with (
        patch("onyx.chat.execution.create_chat_agent", side_effect=hang),
        patch("onyx.chat.history_store.save_chat_response_to_db"),
        patch("onyx.chat.execution._CANCEL_POLL_INTERVAL_S", 0.01),
        patch("onyx.chat.execution._DEADLINE_BACKSTOP", timedelta(seconds=0.2)),
    ):
        _launch_turn(turn)
        try:
            reader = start_thread_future(
                lambda: list(turn.delivery.reader), name="test-reader"
            )
            assert _stop_reasons(reader.result(timeout=5)) == ["timed_out"]
            assert turn.cancellation.reason == "deadline"
            response = outcome.result(timeout=5).response
            assert response.cancelled
            assert response.response is not None
            assert response.response.failure is not None
            assert response.response.failure.kind == RunFailureKind.DEADLINE
            assert _stop_reasons(replay_response(response.response, {}, {}, {})) == [
                "timed_out"
            ]
            _wait_for_chat_workers(chat_workers)
        finally:
            turn.delivery.reader.close()
            _wait_for_chat_workers(chat_workers)


def test_a_run_that_ends_at_the_deadline_but_saves_past_the_backstop_stops_once(
    chat_workers: list[Future[Run | None]],
) -> None:
    outcome = Future[ChatResponseOutcome]()
    with patch("onyx.chat.execution.CHAT_EXECUTION_TIMEOUT_S", 0):
        turn = ChatTurnExecution(_make_setup(), MagicMock(), outcome)
    prepared = _chat_agent(
        Agent(
            FakeModelClient(lambda *_: pytest.fail("Expired work must not generate")),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        )
    )

    def slow_save(*_args: object, **_kwargs: object) -> None:
        # The run already sent its stop; its save outlives the backstop.
        time.sleep(0.5)

    with (
        patch("onyx.chat.execution.create_chat_agent", return_value=prepared),
        patch(
            "onyx.chat.history_store.save_chat_response_to_db", side_effect=slow_save
        ),
        patch("onyx.chat.execution._CANCEL_POLL_INTERVAL_S", 0.01),
        patch("onyx.chat.execution._DEADLINE_BACKSTOP", timedelta(seconds=0.1)),
    ):
        _launch_turn(turn)
        try:
            reader = start_thread_future(
                lambda: list(turn.delivery.reader), name="test-reader"
            )
            assert _stop_reasons(reader.result(timeout=5)) == ["timed_out"]
            _wait_for_chat_workers(chat_workers)
        finally:
            turn.delivery.reader.close()
            _wait_for_chat_workers(chat_workers)


def test_invalid_preferred_tool_returns_an_actionable_error() -> None:
    setup = _make_setup(n_models=1)
    setup.preferred_tool = CapabilityEntry(tool_id=1)
    setup.preferred_tool_saved = False
    with patch("onyx.chat.execution.construct_tools", return_value=[]):
        with pytest.raises(OnyxError) as raised:
            create_chat_agent(
                setup, MagicMock(), 0, CancellationSignal(), True, with_subagents=True
            )
    assert raised.value.error_code == OnyxErrorCode.BAD_REQUEST
    packet = chat_error(raised.value, setup.responses[0].llm, model_index=1)
    assert packet.details == {
        "model_index": 1,
        "model": "test-model",
        "provider": "openai",
    }
    assert packet.error == "Preferred tool 1 not found in tools"
    assert not packet.is_retryable


@pytest.mark.parametrize("model_index", [None, 0, 1])
@pytest.mark.parametrize(
    "error", [ValueError("Invalid settings"), RuntimeError("Failed")]
)
def test_initialization_errors_preserve_model_identity(
    error: Exception, model_index: int | None
) -> None:
    packet = chat_error(error, model_index=model_index)
    assert packet.details == (
        {"model_index": model_index} if model_index is not None else {}
    )


@pytest.mark.parametrize("deadline", [False, True])
def test_completed_model_does_not_hide_a_second_models_stop(
    chat_workers: list[Future[Run | None]], deadline: bool
) -> None:
    turn = ChatTurnExecution(_make_setup(n_models=2), MagicMock())
    first_stopped = threading.Event()
    original_publish = turn._publish

    def publish(packet: Packet) -> None:
        original_publish(packet)
        if isinstance(packet.obj, OverallStop) and packet.placement.model_index == 0:
            first_stopped.set()

    def prepare(
        _setup: object,
        _user: object,
        index: int,
        cancellation: CancellationSignal,
        _auto_filters: bool,
        **_kwargs: object,
    ) -> tuple[Agent, ChatFeature]:
        if index == 0:
            return _chat_agent(
                Agent(
                    FakeModelClient(
                        lambda *_: AssistantMessage(content=[TextContent(text="Done")])
                    ),
                    generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                )
            )
        assert first_stopped.wait(5)
        if not deadline:
            turn._stopped_by_user = True
        turn.cancellation.cancel("deadline" if deadline else "requested")
        cancellation.check()
        raise AssertionError("Preparation was not cancelled")

    with (
        patch.object(turn, "_publish", side_effect=publish),
        patch("onyx.chat.execution.create_chat_agent", side_effect=prepare),
        patch("onyx.chat.history_store.save_chat_response_to_db"),
    ):
        _launch_turn(turn)
        try:
            packets = list(turn.delivery.reader)
            stops = [
                (packet.placement.model_index, packet.obj.stop_reason)
                for packet in packets
                if isinstance(packet, Packet) and isinstance(packet.obj, OverallStop)
            ]
            assert stops == [
                (0, "finished"),
                (1, "timed_out" if deadline else "user_cancelled"),
            ]
        finally:
            turn.delivery.reader.close()
            _wait_for_chat_workers(chat_workers)


def test_user_stop_after_run_deadline_keeps_live_and_saved_timeout(
    chat_workers: list[Future[Run | None]],
) -> None:
    outcome = Future[ChatResponseOutcome]()
    with patch("onyx.chat.execution.CHAT_EXECUTION_TIMEOUT_S", 0):
        turn = ChatTurnExecution(_make_setup(), MagicMock(), outcome)
    prepared = _chat_agent(
        Agent(
            FakeModelClient(lambda *_: pytest.fail("Expired work must not generate")),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        )
    )
    publish = turn._publish

    def stop_before_delivery(packet: Packet) -> None:
        if isinstance(packet.obj, OverallStop):
            assert packet.obj.stop_reason == "timed_out"
            turn._stopped_by_user = True
            turn.cancellation.cancel()
        publish(packet)

    with (
        patch.object(turn, "_publish", side_effect=stop_before_delivery),
        patch("onyx.chat.execution.create_chat_agent", return_value=prepared),
        patch("onyx.chat.history_store.save_chat_response_to_db"),
    ):
        _launch_turn(turn)
        try:
            assert _stop_reasons(list(turn.delivery.reader)) == ["timed_out"]
            response = outcome.result(timeout=5).response.response
            assert response is not None
            assert _stop_reasons(replay_response(response, {}, {}, {})) == ["timed_out"]
        finally:
            turn.delivery.reader.close()
            _wait_for_chat_workers(chat_workers)


def test_an_agent_host_runs_its_agents_inside_a_trace() -> None:
    """Generation spans record usage only inside a trace."""
    from onyx.tracing.framework.scope import Scope

    setup = _make_setup(n_models=1)
    setup.chat_session_id = uuid4()
    setup.user_identity.user_id = str(uuid4())
    traces: list[object | None] = []
    store = MagicMock()
    store.has_owned_work = False
    store.poll_control.side_effect = lambda: traces.append(Scope.get_current_trace())
    with (
        patch(
            "onyx.chat.execution.construct_chat_tools", return_value=([], None, None)
        ),
        patch("onyx.chat.execution.bind_run_store", return_value=(store, None)),
        patch("onyx.chat.execution.load_settings"),
    ):
        host_agent_work(setup, MagicMock(), MagicMock())
    assert traces and traces[0] is not None
    setup.admission.release.assert_called_once()


def test_worker_owned_turn_waits_for_control_thread_to_finish() -> None:
    observed = threading.Event()
    control = Future[None]()
    await_control = control.result

    def wait_for_control() -> None:
        observed.set()
        await_control(timeout=5)

    setup = _make_setup()
    setup.auto_name = False
    with (
        patch("onyx.chat.execution.load_settings"),
        patch("onyx.chat.execution.start_thread_future", return_value=control),
        patch.object(control, "result", side_effect=wait_for_control),
        ThreadPoolExecutor(max_workers=1) as worker,
    ):
        job = worker.submit(
            start_chat_turn, setup, MagicMock(), wait_for_completion=True
        )
        # Either the task joins the control worker, or it returns prematurely.
        job.add_done_callback(lambda _future: observed.set())
        try:
            assert observed.wait(timeout=5)
            assert not job.done()
        finally:
            control.set_result(None)
        job.result(timeout=5).close()
