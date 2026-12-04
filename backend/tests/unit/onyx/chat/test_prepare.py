import contextvars
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from typing import Any, cast
from unittest.mock import ANY, MagicMock, Mock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.agents.models import CompactionCheckpoint, MessageDelivery, RunStatus
from onyx.cache.interface import CacheLockLostError
from onyx.chat.chat_processing_checker import (
    PREPARATION_LEASE_SECONDS,
    ChatTurnAdmission,
)
from onyx.chat.chat_utils import capture_chat_history
from onyx.chat.mention_models import (
    AcceptedPicks,
    PickedSkillMessage,
    RecordedSkillMention,
    SkillMention,
)
from onyx.chat.models import (
    ChatHistoryMessage,
    ChatHistoryResult,
    ChatTurnSetup,
    ContextUserFiles,
    IncognitoAgentResponse,
    IncognitoState,
    PendingChatMessage,
    QueuedChatTurn,
    picked_skill_messages,
)
from onyx.chat.process_message import (
    prepare_chat_turn,
    process_chat_query,
)
from onyx.chat.prompt_utils import build_chat_prompt, prepare_prompt
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.context.models import UserInfo, UserMemoryContext
from onyx.context.search.models import BaseFilters, PersonaSearchInfo
from onyx.db.chat_inputs import START_FAILED_MESSAGE
from onyx.db.enums import IncognitoRecordMode
from onyx.db.models import (
    ChatMessage,
    ChatSession,
    Persona,
    Tool,
    User,
    UserPreferences,
    UserProject,
)
from onyx.deep_research.tool_definitions import RESEARCH_AGENT_IN_CODE_ID
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.models import (
    ChatFileInput,
    ChatLoadedFile,
    ExtractedContextFiles,
    UserFileMetadata,
)
from onyx.hooks.executor import HookSkipped, HookSoftFailed
from onyx.hooks.points.query_processing import QueryProcessingResponse
from onyx.llm.models import (
    AssistantMessage,
    ReasoningEffort,
    SystemMessage,
    TextContent,
    UserMessage,
)
from onyx.server.query_and_chat.models import SendMessageRequest
from onyx.server.settings.models import Settings
from onyx.skills.models import ChatSkill
from onyx.tools.models import (
    CapabilityEntry,
    PersonaToolConfiguration,
    ToolOptions,
)
from tests.unit.fakes import FakeCache
from tests.unit.onyx.agents.fakes import ScriptedLLM


@pytest.mark.parametrize(
    "hook_result, expected",
    [
        (HookSkipped(), "original query"),
        (HookSoftFailed(), "original query"),
        (QueryProcessingResponse(query="  rewritten query  "), "rewritten query"),
    ],
)
def test_process_query_applies_hook_result(
    chat_session: ChatSession,
    hook_result: QueryProcessingResponse | HookSkipped | HookSoftFailed,
    expected: str,
) -> None:
    with patch("onyx.chat.process_message.execute_hook", return_value=hook_result):
        result = process_chat_query(
            "original query",
            chat_session,
            User(id=uuid4(), email="reader@example.com"),
            MagicMock(spec=Session),
        )
    assert result == expected


@pytest.mark.parametrize("query", [None, "", "   "])
@pytest.mark.parametrize(
    "rejection_message", [None, "Queries about X are not allowed."]
)
def test_process_query_rejects_empty_hook_query(
    chat_session: ChatSession, query: str | None, rejection_message: str | None
) -> None:
    with (
        patch(
            "onyx.chat.process_message.execute_hook",
            return_value=QueryProcessingResponse(
                query=query, rejection_message=rejection_message
            ),
        ),
        pytest.raises(OnyxError) as exc_info,
    ):
        process_chat_query(
            "original query",
            chat_session,
            User(id=uuid4(), email="reader@example.com"),
            MagicMock(spec=Session),
        )
    assert exc_info.value.error_code is OnyxErrorCode.QUERY_REJECTED
    assert (rejection_message or "No rejection reason was provided.") in str(
        exc_info.value
    )


def test_document_set_denial_precedes_session_and_model_creation() -> None:
    from unittest.mock import MagicMock

    from onyx.chat.process_message import prepare_chat_turn
    from onyx.context.search.models import BaseFilters
    from onyx.server.query_and_chat.models import SendMessageRequest

    request = SendMessageRequest(
        message="hello",
        tool_options=ToolOptions(
            internal_search_filters=BaseFilters(document_set=["private"])
        ),
    )
    user = MagicMock(is_anonymous=False)
    with (
        patch("onyx.chat.process_message.get_session_with_current_tenant"),
        patch(
            "onyx.db.document_set.filter_document_set_names_by_user_access",
            return_value=[],
        ),
        patch(
            "onyx.chat.process_message.create_chat_session_from_request"
        ) as create_session,
        patch("onyx.chat.process_message.get_llm_for_persona") as create_model,
        pytest.raises(OnyxError) as error,
    ):
        prepare_chat_turn(request, user, llm_overrides=None)
    assert error.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS
    create_session.assert_not_called()
    create_model.assert_not_called()


@pytest.mark.parametrize(
    "persona_id, agent_prompt, project_prompt, replace_base, expected",
    [
        (DEFAULT_PERSONA_ID, None, None, False, None),
        (DEFAULT_PERSONA_ID, None, "Do X and Y", False, "Do X and Y"),
        (DEFAULT_PERSONA_ID, None, "", False, None),
        (1, "Custom system prompt", None, True, None),
        (1, "Custom system prompt", None, False, "Custom system prompt"),
        (1, "", None, False, None),
        (1, None, None, False, None),
        (
            1,
            "Custom system prompt",
            "Project instructions",
            False,
            "Project instructions:\nProject instructions\n\n"
            "Agent instructions:\nCustom system prompt\n\n"
            "If these instructions conflict, follow the agent instructions.",
        ),
        (
            1,
            "Custom system prompt",
            "Project instructions",
            True,
            "Project instructions",
        ),
        (1, "", "Project instructions", False, "Project instructions"),
    ],
)
def test_preparation_combines_project_and_agent_instructions(
    chat_session: ChatSession,
    _mock_chat_preparation: None,
    persona_id: int,
    agent_prompt: str | None,
    project_prompt: str | None,
    replace_base: bool,
    expected: str | None,
) -> None:
    chat_session.persona.id = persona_id
    chat_session.persona.system_prompt = agent_prompt
    chat_session.persona.replace_base_system_prompt = replace_base
    if project_prompt is not None:
        chat_session.project = UserProject(instructions=project_prompt)
    setup = prepare_chat_turn(
        SendMessageRequest(message="Question", chat_session_id=chat_session.id),
        User(id=uuid4(), email="reader@example.com"),
        llm_overrides=None,
    )
    assert setup.custom_agent_prompt == expected
    setup.admission.release()


@pytest.fixture
def chat_session() -> ChatSession:
    return ChatSession(
        id=uuid4(),
        persona=Persona(
            id=1,
            name="Assistant",
            system_prompt=None,
            task_prompt=None,
            datetime_aware=False,
            replace_base_system_prompt=False,
        ),
        reasoning_effort_override=ReasoningEffort.LOW,
    )


@pytest.fixture
def _mock_chat_preparation(
    monkeypatch: pytest.MonkeyPatch, chat_session: ChatSession
) -> None:
    parent = ChatMessage(
        id=1, message_type=MessageType.ASSISTANT, is_clarification=False, mentions=[]
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.incognito_session_ended", lambda _id: False
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_cache_backend", lambda **_kwargs: FakeCache()
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_session_with_current_tenant", Session
    )
    monkeypatch.setattr(
        "onyx.chat.process_message._load_session",
        lambda *_args: chat_session,
    )
    monkeypatch.setattr(
        "onyx.chat.process_message._select_models",
        lambda *_args: [(ScriptedLLM([]), "Test")],
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.load_message_branch",
        lambda *_args, **_kwargs: ([parent], parent),
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.execute_hook",
        lambda **_kwargs: QueryProcessingResponse(query="Accepted"),
    )
    tokenizer = MagicMock()
    tokenizer.encode.return_value = [1]
    monkeypatch.setattr(
        "onyx.chat.process_message.get_tokenizer", lambda *_args: tokenizer
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.create_new_chat_message",
        lambda **_kwargs: ChatMessage(id=2, message_type=MessageType.USER),
    )

    monkeypatch.setattr(
        "onyx.chat.process_message.resolve_context_user_files",
        lambda *_args: ContextUserFiles(project=[], agent=[]),
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.fetch_user_preferences",
        lambda user, _db_session: UserPreferences(
            user_id=user.id, use_memories=True, enable_memory_tool=True
        ),
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_run_of_chat_session",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_memories",
        lambda *_args: UserMemoryContext(user_info=UserInfo()),
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_default_base_system_prompt",
        lambda *_args: "System",
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.list_chat_skills", lambda *_args, **_kwargs: []
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.calculate_reserved_tokens", lambda **_kwargs: 100
    )
    monkeypatch.setattr("onyx.chat.process_message.get_tools", lambda *_args: [])
    monkeypatch.setattr(
        "onyx.chat.process_message.find_summary_for_branch",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.prepare_chat_file_inputs", lambda *_args: []
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.capture_persona_tool_configuration",
        lambda _persona, _db_session: PersonaToolConfiguration(
            persona_id=1,
            persona_name="Assistant",
            tools=[],
            search=PersonaSearchInfo(
                document_set_names=[],
                search_start_date=None,
                attached_document_ids=[],
                hierarchy_node_ids=[],
            ),
        ),
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.capture_chat_history",
        lambda _messages, _tools, _tokens, checkpoint: [
            ChatHistoryMessage(
                skill_messages=[],
                id=2,
                message_type=MessageType.USER,
                message="Accepted",
                token_count=8,
                files=[],
                is_clarification=False,
                response_messages=[],
                checkpoint=checkpoint,
            )
        ],
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.extract_context_files",
        lambda **_kwargs: ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=0,
        ),
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.load_chat_files", lambda _inputs, **_kwargs: []
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.reserve_chat_response_ids", lambda **_kwargs: [3]
    )


@pytest.mark.parametrize("expired_during_file_loading", [False, True])
def test_attachment_loading_releases_the_preparation_session(
    monkeypatch: pytest.MonkeyPatch,
    expired_during_file_loading: bool,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    cache = FakeCache()
    admission = ChatTurnAdmission(cache)
    monkeypatch.setattr(
        "onyx.chat.process_message.ChatTurnAdmission", lambda _cache: admission
    )
    started = Event()
    release = Event()
    active_sessions = 0
    session_id = chat_session.id

    @contextmanager
    def session_scope() -> Iterator[Session]:
        nonlocal active_sessions
        active_sessions += 1
        try:
            with Session() as session:
                yield session
        finally:
            active_sessions -= 1

    def load_files(
        user_files: list[UserFileMetadata],
        llm_max_context_window: int,
        reserved_token_count: int,
    ) -> ExtractedContextFiles:
        del user_files, llm_max_context_window, reserved_token_count
        started.set()
        assert release.wait(5)
        if expired_during_file_loading:
            admission._last_refresh -= PREPARATION_LEASE_SECONDS
        return ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=0,
        )

    monkeypatch.setattr(
        "onyx.chat.process_message.get_session_with_current_tenant", session_scope
    )

    monkeypatch.setattr("onyx.chat.process_message.extract_context_files", load_files)
    request = SendMessageRequest(message="Accepted", chat_session_id=session_id)
    user = User(id=uuid4(), email="reader@example.com")
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(
            contextvars.copy_context().run,
            lambda: prepare_chat_turn(request, user, llm_overrides=None),
        )
        try:
            assert started.wait(5)
            assert active_sessions == 0
        finally:
            release.set()
        if expired_during_file_loading:
            with pytest.raises(CacheLockLostError, match="renewal expired"):
                pending.result(timeout=5)
        else:
            setup = pending.result(timeout=5)
            assert isinstance(setup, ChatTurnSetup)
            setup.admission.release()
    assert active_sessions == 0


def test_admission_precedes_model_setup_and_releases_after_setup_failure() -> None:
    from unittest.mock import MagicMock
    from uuid import uuid4

    from onyx.chat.chat_processing_checker import is_chat_session_processing
    from onyx.server.query_and_chat.models import SendMessageRequest
    from tests.unit.fakes import FakeCache

    cache = FakeCache()
    session_id = uuid4()
    request = SendMessageRequest(message="hello", chat_session_id=session_id)

    def fail_model_setup(*_args: object) -> None:
        assert is_chat_session_processing(session_id, cache)
        raise RuntimeError("model setup failed")

    with (
        patch("onyx.chat.process_message.get_cache_backend", return_value=cache),
        patch("onyx.chat.process_message.get_session_with_current_tenant"),
        patch(
            "onyx.chat.process_message._load_session",
            return_value=ChatSession(id=session_id, persona=None),
        ),
        patch("onyx.chat.process_message._select_models", side_effect=fail_model_setup),
        patch(
            "onyx.chat.process_message.load_message_branch",
            return_value=([], MagicMock()),
        ),
        pytest.raises(RuntimeError, match="model setup failed"),
    ):
        prepare_chat_turn(request, MagicMock(), llm_overrides=None)
    assert not is_chat_session_processing(session_id, cache)


def test_busy_session_rejects_before_model_or_history_setup() -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from uuid import uuid4

    from onyx.chat.chat_processing_checker import (
        ChatTurnAdmission,
        is_chat_session_processing,
    )
    from onyx.server.query_and_chat.models import SendMessageRequest
    from tests.unit.fakes import FakeCache

    cache = FakeCache()
    session_id = uuid4()
    admitted = ChatTurnAdmission(cache)
    admitted.claim(session_id)
    request = SendMessageRequest(message="hello", chat_session_id=session_id)
    with (
        patch("onyx.chat.process_message.get_cache_backend", return_value=cache),
        patch("onyx.chat.process_message.get_session_with_current_tenant"),
        patch(
            "onyx.chat.process_message._load_session",
            return_value=SimpleNamespace(id=session_id, persona=None),
        ),
        patch("onyx.chat.process_message._select_models") as select_models,
        patch("onyx.chat.process_message.load_message_branch") as load_branch,
        pytest.raises(OnyxError) as error,
    ):
        prepare_chat_turn(request, MagicMock(), llm_overrides=None)
    assert error.value.error_code is OnyxErrorCode.CONFLICT
    select_models.assert_not_called()
    load_branch.assert_not_called()
    assert is_chat_session_processing(session_id, cache)
    admitted.release()


@pytest.mark.parametrize("expires_in_hook", [False, True])
def test_expired_preparation_does_not_save_user_messages(
    expires_in_hook: bool,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    admission = ChatTurnAdmission(FakeCache())

    def process_query() -> QueryProcessingResponse:
        if expires_in_hook:
            admission._last_refresh -= PREPARATION_LEASE_SECONDS
        return QueryProcessingResponse(query="Accepted")

    def tokenize(_text: str) -> list[int]:
        if not expires_in_hook:
            admission._last_refresh -= PREPARATION_LEASE_SECONDS
        return [1]

    with (
        patch("onyx.chat.process_message.ChatTurnAdmission", return_value=admission),
        patch(
            "onyx.chat.process_message.execute_hook",
            side_effect=lambda **_kwargs: process_query(),
        ),
        patch("onyx.chat.process_message.get_tokenizer") as tokenizer,
        patch("onyx.chat.process_message.create_new_chat_message") as create_message,
    ):
        tokenizer.return_value.encode.side_effect = tokenize
        with pytest.raises(CacheLockLostError, match="renewal expired"):
            prepare_chat_turn(
                SendMessageRequest(message="Question", chat_session_id=chat_session.id),
                User(id=uuid4(), email="reader@example.com"),
                llm_overrides=None,
            )
    create_message.assert_not_called()


def test_a_queued_turn_uses_the_saved_tools_and_search_filters(
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    filters = BaseFilters(document_set=["Handbook"])
    saved = ToolOptions(
        allowed=[CapabilityEntry(tool_id=3)],
        preferred=CapabilityEntry(tool_id=3),
        internal_search_filters=filters,
    )
    chat_session.tool_options = saved
    question = ChatMessage(id=5, message_type=MessageType.USER)
    with (
        patch("onyx.chat.process_message.accept_queued_turn__no_commit"),
        patch(
            "onyx.chat.process_message.create_new_chat_message", return_value=question
        ),
        patch("onyx.chat.process_message.reserve_chat_response_ids", return_value=[6]),
        patch("onyx.chat.process_message.set_response_model_names__no_commit"),
        patch("onyx.chat.process_message.has_global_permission", return_value=True),
        patch("onyx.chat.process_message.check_token_rate_limits"),
        patch("onyx.chat.process_message.require_document_set_access") as check_access,
    ):
        setup = prepare_chat_turn(
            SendMessageRequest(message="Queued", chat_session_id=chat_session.id),
            User(id=uuid4(), email="reader@example.com"),
            llm_overrides=None,
            queued_turn=QueuedChatTurn(
                parent_response_id=1,
                message=PendingChatMessage(
                    mentions=[],
                    id="queued",
                    message="Queued",
                    delivery=MessageDelivery.QUEUE,
                    target_response_id=None,
                ),
            ),
        )
    assert setup.new_msg_req.tool_options == saved
    assert setup.preferred_tool == CapabilityEntry(tool_id=3)
    check_access.assert_called_once_with(ANY, ["Handbook"], ANY)
    setup.admission.release()


def test_an_agent_host_uses_the_saved_tool_options(
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    saved = ToolOptions(allowed=[CapabilityEntry(tool_id=3)])
    chat_session.tool_options = saved
    with patch("onyx.chat.process_message.check_token_rate_limits"):
        setup = prepare_chat_turn(
            SendMessageRequest(message="", chat_session_id=chat_session.id),
            User(id=uuid4(), email="reader@example.com"),
            llm_overrides=None,
            agent_host=True,
        )
    assert setup.new_msg_req.tool_options == saved
    setup.admission.release()


def test_an_agent_host_checks_the_owner_budget_for_every_model(
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    with (
        patch(
            "onyx.chat.process_message.check_token_rate_limits",
            side_effect=OnyxError(OnyxErrorCode.RATE_LIMITED, "Budget exhausted"),
        ),
        pytest.raises(OnyxError) as raised,
    ):
        prepare_chat_turn(
            SendMessageRequest(message="", chat_session_id=chat_session.id),
            User(id=uuid4(), email="reader@example.com"),
            llm_overrides=None,
            agent_host=True,
        )
    assert raised.value.error_code == OnyxErrorCode.RATE_LIMITED


def _capture_reservations(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    reserved: list[int] = []

    def extract(*, reserved_token_count: int, **_kwargs: object) -> object:
        reserved.append(reserved_token_count)
        return ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=0,
        )

    monkeypatch.setattr("onyx.chat.process_message.extract_context_files", extract)
    return reserved


def _review_pick(token_count: int) -> AcceptedPicks:
    version_id = uuid4()
    return AcceptedPicks(
        mentions=[RecordedSkillMention(name="review", version_id=version_id)],
        skill_messages=[
            PickedSkillMessage(
                version_id=version_id,
                content="<skill>\n<name>review</name>\nCheck it.\n</skill>",
                token_count=token_count,
            )
        ],
    )


@pytest.mark.parametrize("record_mode", [None, IncognitoRecordMode.USAGE_ONLY])
def test_a_question_saves_its_picks_and_reserves_room_for_their_skills(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
    record_mode: IncognitoRecordMode | None,
) -> None:
    chat_session.incognito_record_mode = record_mode
    picks = _review_pick(token_count=40)
    monkeypatch.setattr(
        "onyx.chat.process_message.accept_picked_skills",
        lambda *_args, **_kwargs: [picks],
    )
    created: list[ChatMessage] = []

    def create(**kwargs: Any) -> ChatMessage:
        created.append(
            ChatMessage(
                id=2,
                chat_session=chat_session,
                message_type=MessageType.USER,
                message=kwargs["message"],
                token_count=kwargs["token_count"],
                files=kwargs["files"],
                is_clarification=False,
                mentions=kwargs["mentions"],
                skill_messages=kwargs["skill_messages"] or [],
            )
        )
        return created[-1]

    monkeypatch.setattr("onyx.chat.process_message.create_new_chat_message", create)
    # History is read from the saved rows.
    monkeypatch.setattr(
        "onyx.chat.process_message.capture_chat_history", capture_chat_history
    )
    parent = ChatMessage(
        id=1,
        chat_session=chat_session,
        message_type=MessageType.ASSISTANT,
        message="Earlier answer",
        token_count=2,
        is_clarification=False,
        mentions=[],
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.load_message_branch",
        lambda *_args, **_kwargs: ([parent], parent),
    )
    store = MagicMock()
    store.prepare_messages.side_effect = lambda history, _text: (history, None, None)
    monkeypatch.setattr(
        "onyx.chat.process_message.RedisChatHistoryStore", lambda **_kwargs: store
    )
    reserved = _capture_reservations(monkeypatch)

    setup = prepare_chat_turn(
        SendMessageRequest(
            message="Review it.",
            chat_session_id=chat_session.id,
            mentions=[SkillMention(name="review")],
        ),
        User(id=uuid4(), email="reader@example.com"),
        llm_overrides=None,
    )
    setup.admission.release()

    # The question records its pick; a content-free row keeps no skill text.
    (question,) = created
    assert question.mentions == picks.mentions
    assert question.skill_messages == (
        [] if record_mode is not None else picks.skill_messages
    )
    assert setup.mentions == picks.mentions
    # The skill message follows the question, and the reservation holds it
    # with the system prompt.
    assert [(message.id, message.text) for message in setup.input_messages][1:] == [
        (
            f"chat:2:skill:{picks.mentions[0].version_id}:",
            picks.skill_messages[0].content,
        )
    ]
    assert reserved == [140]


_DEEP_RESEARCH_SKILL = ChatSkill(
    name="onyx:deep-research",
    folder="onyx--deep-research",
    description="Research.",
    version_id=uuid4(),
    built_in_skill_id="deep-research",
)


_DEEP_RESEARCH_PICK = SkillMention(name=_DEEP_RESEARCH_SKILL.name)


def _prepare_deep_research(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    *,
    listed: bool,
    deep_research: bool = False,
    mentions: list[SkillMention] | None = None,
    enabled: bool | None = None,
) -> tuple[ChatTurnSetup, Mock]:
    """Prepare a question that asks for deep research with the request's
    option or with `mentions`. The pick is accepted when the skill is in the
    list it is accepted against."""
    monkeypatch.setattr(
        "onyx.chat.process_message.list_chat_skills",
        lambda *_args, **_kwargs: [_DEEP_RESEARCH_SKILL] if listed else [],
    )
    monkeypatch.setattr(
        "onyx.skills.built_in.load_settings",
        lambda: Settings(deep_research_enabled=enabled),
    )
    record = RecordedSkillMention(
        name=_DEEP_RESEARCH_SKILL.name, version_id=_DEEP_RESEARCH_SKILL.version_id
    )
    skill_message = PickedSkillMessage(
        version_id=record.version_id, content="<skill>Research.</skill>", token_count=4
    )
    accept = Mock(
        side_effect=lambda _picks, skills, *_args, **_kwargs: [
            AcceptedPicks(mentions=[record], skill_messages=[skill_message])
            if skills
            else AcceptedPicks()
        ]
    )
    monkeypatch.setattr("onyx.chat.process_message.accept_picked_skills", accept)
    monkeypatch.setattr(
        "onyx.chat.process_message.get_tools",
        lambda *_args: [
            Tool(id=9, name="research", in_code_tool_id=RESEARCH_AGENT_IN_CODE_ID)
        ],
    )
    setup = prepare_chat_turn(
        SendMessageRequest(
            message="Research it.",
            chat_session_id=chat_session.id,
            deep_research=deep_research,
            mentions=mentions or [],
        ),
        User(id=uuid4(), email="reader@example.com"),
        llm_overrides=None,
    )
    return setup, accept


def test_a_deep_research_pick_is_accepted_from_the_chat_skills(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    setup, accept = _prepare_deep_research(
        monkeypatch, chat_session, listed=True, mentions=[_DEEP_RESEARCH_PICK]
    )
    setup.admission.release()

    assert accept.call_args.args[1] == [_DEEP_RESEARCH_SKILL]
    assert [mention.name for mention in setup.mentions] == ["onyx:deep-research"]
    assert setup.has_chat_skills


def test_a_deep_research_turn_does_not_list_the_deep_research_skill(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    monkeypatch.setattr(
        "onyx.chat.process_message.list_chat_skills",
        lambda *_args, **_kwargs: [_DEEP_RESEARCH_SKILL],
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.get_tools",
        lambda *_args: [
            Tool(id=9, name="research", in_code_tool_id=RESEARCH_AGENT_IN_CODE_ID)
        ],
    )

    setup = prepare_chat_turn(
        SendMessageRequest(
            message="Research it.",
            chat_session_id=chat_session.id,
            deep_research=True,
        ),
        User(id=uuid4(), email="reader@example.com"),
        llm_overrides=None,
    )
    setup.admission.release()

    assert not setup.has_chat_skills


@pytest.mark.parametrize(
    "mentions",
    [
        [],
        [_DEEP_RESEARCH_PICK],
        [SkillMention(name="review"), _DEEP_RESEARCH_PICK],
        [SkillMention(name="review")],
    ],
)
def test_the_deep_research_option_picks_the_skill_once(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
    mentions: list[SkillMention],
) -> None:
    create_message = Mock(return_value=ChatMessage(id=2, message_type=MessageType.USER))
    monkeypatch.setattr(
        "onyx.chat.process_message.create_new_chat_message", create_message
    )
    telemetry = Mock()
    monkeypatch.setattr("onyx.chat.process_message.mt_cloud_telemetry", telemetry)

    setup, accept = _prepare_deep_research(
        monkeypatch, chat_session, listed=True, deep_research=True, mentions=mentions
    )
    setup.admission.release()

    (picked,) = accept.call_args.args[0]
    assert picked.count(_DEEP_RESEARCH_PICK) == 1
    assert set(picked) == {*mentions, _DEEP_RESEARCH_PICK}
    assert accept.call_args.args[1] == [_DEEP_RESEARCH_SKILL]
    # The question records the pick, as a send with the mention does.
    assert [
        mention.name for mention in create_message.call_args.kwargs["mentions"]
    ] == ["onyx:deep-research"]
    assert [mention.name for mention in setup.mentions] == ["onyx:deep-research"]
    # The turn is a chat turn: nothing starts the Deep Research agent.
    assert not setup.is_deep_research
    # Usage records still say that the user asked for deep research.
    assert telemetry.call_args.kwargs["properties"]["deep_research"] is True


_INCOGNITO_REFUSAL = (
    "Deep research is not available in incognito. Start a normal chat to use it."
)
_PROJECT_REFUSAL = "Deep research is not supported for projects"


def _set_chat_mode(chat_session: ChatSession, mode: str) -> None:
    if mode == "incognito":
        chat_session.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY
    if mode == "project":
        chat_session.project_id = 1


@pytest.mark.parametrize(
    ("mode", "detail"),
    [("incognito", _INCOGNITO_REFUSAL), ("project", _PROJECT_REFUSAL)],
)
def test_the_deep_research_option_is_refused_before_the_question_is_saved(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
    mode: str,
    detail: str,
) -> None:
    _set_chat_mode(chat_session, mode)
    create_message = Mock()
    monkeypatch.setattr(
        "onyx.chat.process_message.create_new_chat_message", create_message
    )
    # A rejected question reads no skills.
    monkeypatch.setattr(
        "onyx.chat.process_message.accept_picked_skills",
        Mock(side_effect=AssertionError("read skills")),
    )

    with pytest.raises(OnyxError) as raised:
        prepare_chat_turn(
            SendMessageRequest(
                message="Question",
                chat_session_id=chat_session.id,
                deep_research=True,
                mentions=[SkillMention(name="review")],
            ),
            User(id=uuid4(), email="reader@example.com"),
            llm_overrides=None,
        )

    assert raised.value.error_code == OnyxErrorCode.BAD_REQUEST
    assert raised.value.detail == detail
    create_message.assert_not_called()


@pytest.mark.parametrize("mode", ["incognito", "project"])
def test_a_typed_deep_research_pick_has_no_chat_mode_rule(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
    mode: str,
) -> None:
    _set_chat_mode(chat_session, mode)
    # An incognito chat keeps its history in the cache, which a unit test lacks.
    monkeypatch.setattr(
        "onyx.chat.history_store.load_incognito_context",
        lambda *_args, **_kwargs: IncognitoState(messages=[]),
    )
    monkeypatch.setattr(
        "onyx.chat.history_store.save_incognito_user_messages",
        lambda *_args, **_kwargs: None,
    )

    setup, _ = _prepare_deep_research(
        monkeypatch, chat_session, listed=True, mentions=[_DEEP_RESEARCH_PICK]
    )
    setup.admission.release()

    assert [mention.name for mention in setup.mentions] == ["onyx:deep-research"]


def test_the_deep_research_option_runs_on_a_small_model(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    model = ScriptedLLM([], max_input_tokens=4096)
    monkeypatch.setattr(
        "onyx.chat.process_message._select_models", lambda *_args: [(model, "Test")]
    )

    setup, _ = _prepare_deep_research(
        monkeypatch, chat_session, listed=True, deep_research=True
    )
    setup.admission.release()

    assert [mention.name for mention in setup.mentions] == ["onyx:deep-research"]
    assert not setup.is_deep_research


@pytest.mark.parametrize(
    ("enabled", "error_code"),
    [
        # The admin setting is off.
        (False, OnyxErrorCode.FEATURE_DISABLED),
        # The skill is on, but the user's list does not have it.
        (None, OnyxErrorCode.BAD_REQUEST),
    ],
)
@pytest.mark.parametrize("deep_research", [False, True])
def test_deep_research_that_cannot_run_is_refused_before_it_is_saved(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
    deep_research: bool,
    enabled: bool | None,
    error_code: OnyxErrorCode,
) -> None:
    create_message = Mock()
    monkeypatch.setattr(
        "onyx.chat.process_message.create_new_chat_message", create_message
    )

    with pytest.raises(OnyxError) as raised:
        _prepare_deep_research(
            monkeypatch,
            chat_session,
            listed=False,
            deep_research=deep_research,
            mentions=[] if deep_research else [_DEEP_RESEARCH_PICK],
            enabled=enabled,
        )

    assert raised.value.error_code == error_code
    create_message.assert_not_called()


def test_another_dropped_pick_does_not_refuse_the_question(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    monkeypatch.setattr(
        "onyx.chat.process_message.accept_picked_skills",
        lambda *_args, **_kwargs: [AcceptedPicks()],
    )

    setup = prepare_chat_turn(
        SendMessageRequest(
            message="Review it.",
            chat_session_id=chat_session.id,
            mentions=[SkillMention(name="review")],
        ),
        User(id=uuid4(), email="reader@example.com"),
        llm_overrides=None,
    )
    setup.admission.release()

    assert setup.mentions == []


def test_incognito_regeneration_reserves_room_for_the_questions_skills(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    chat_session.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY
    picks = _review_pick(token_count=40)
    # The content-free question keeps the record of its pick; temporary
    # history holds its skill message.
    question = ChatMessage(
        id=2, message_type=MessageType.USER, message="", mentions=picks.mentions
    )
    store = MagicMock()
    store.prepare_messages.return_value = (
        ChatHistoryResult(
            messages=[
                UserMessage(id="chat:2", content="Review it."),
                *picked_skill_messages("chat:2", picks.mentions, picks.skill_messages),
            ],
            input_start=0,
            all_injected_file_metadata={},
        ),
        None,
        None,
    )
    reserved = _capture_reservations(monkeypatch)

    with (
        patch(
            "onyx.chat.process_message.load_message_branch",
            return_value=([question], question),
        ),
        patch("onyx.chat.process_message.RedisChatHistoryStore", return_value=store),
    ):
        setup = prepare_chat_turn(
            SendMessageRequest(message="", chat_session_id=chat_session.id),
            User(id=uuid4(), email="reader@example.com"),
            llm_overrides=None,
        )
    setup.admission.release()

    assert setup.mentions == picks.mentions
    assert reserved == [140]


def test_regeneration_reuses_user_message_without_writing(
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    parent = ChatMessage(id=2, message_type=MessageType.USER, mentions=[])
    with (
        patch(
            "onyx.chat.process_message.load_message_branch",
            return_value=([parent], parent),
        ),
        patch("onyx.chat.process_message.execute_hook") as query_hook,
        patch("onyx.chat.process_message.get_tokenizer") as tokenizer,
        patch("onyx.chat.process_message.create_new_chat_message") as create_message,
    ):
        setup = prepare_chat_turn(
            SendMessageRequest(message="Question", chat_session_id=chat_session.id),
            User(id=uuid4(), email="reader@example.com"),
            llm_overrides=None,
        )
    assert setup.user_message_id == parent.id
    assert len(setup.input_messages) == 1
    assert isinstance(setup.input_messages[0], UserMessage)
    assert setup.input_messages[0].content == "Accepted"
    query_hook.assert_not_called()
    tokenizer.assert_not_called()
    create_message.assert_not_called()
    setup.admission.release()


def _regenerate_with_deep_research(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    parent: ChatMessage,
    *,
    listed: bool = True,
    enabled: bool | None = None,
    picks_research: bool = True,
    option: bool = False,
) -> tuple[ChatTurnSetup, Mock]:
    """Regenerate the answer to `parent` with the Deep Research pick in the
    request, or the `deep_research` option in its place. The pick is accepted
    when the skill is listed."""
    monkeypatch.setattr(
        "onyx.chat.process_message.list_chat_skills",
        lambda *_args, **_kwargs: [_DEEP_RESEARCH_SKILL] if listed else [],
    )
    monkeypatch.setattr(
        "onyx.skills.built_in.load_settings",
        lambda: Settings(deep_research_enabled=enabled),
    )
    record = RecordedSkillMention(
        name=_DEEP_RESEARCH_SKILL.name, version_id=_DEEP_RESEARCH_SKILL.version_id
    )
    skill_message = PickedSkillMessage(
        version_id=_DEEP_RESEARCH_SKILL.version_id,
        path="",
        content="<skill>research</skill>",
        token_count=3,
    )
    accept = Mock(
        side_effect=lambda picks, skills, *_args, **_kwargs: [
            AcceptedPicks(mentions=[record], skill_messages=[skill_message])
            if skills and picks[0]
            else AcceptedPicks()
        ]
    )
    monkeypatch.setattr("onyx.chat.process_message.accept_picked_skills", accept)
    monkeypatch.setattr(
        "onyx.chat.process_message.load_message_branch",
        lambda *_args, **_kwargs: ([parent], parent),
    )
    setup = prepare_chat_turn(
        SendMessageRequest(
            message="Question",
            chat_session_id=chat_session.id,
            deep_research=option,
            mentions=[
                SkillMention(name="review"),
                *(
                    [SkillMention(name=_DEEP_RESEARCH_SKILL.name)]
                    if picks_research and not option
                    else []
                ),
            ],
        ),
        User(id=uuid4(), email="reader@example.com"),
        llm_overrides=None,
    )
    return setup, accept


def test_regeneration_adds_the_deep_research_pick_for_its_response(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    parent = ChatMessage(id=2, message_type=MessageType.USER, mentions=[])
    setup, accept = _regenerate_with_deep_research(monkeypatch, chat_session, parent)

    # Only the research pick is accepted, and the saved question keeps its record.
    assert [mention.name for mention in accept.call_args.args[0][0]] == [
        _DEEP_RESEARCH_SKILL.name
    ]
    assert [mention.name for mention in setup.mentions] == [_DEEP_RESEARCH_SKILL.name]
    assert parent.mentions == []
    assert any(
        isinstance(message, UserMessage)
        and message.content == "<skill>research</skill>"
        for message in setup.input_messages
    )
    setup.admission.release()


@pytest.mark.parametrize(
    ("enabled", "error_code"),
    [(False, OnyxErrorCode.FEATURE_DISABLED), (None, OnyxErrorCode.BAD_REQUEST)],
)
def test_regeneration_with_a_deep_research_pick_that_cannot_run_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
    enabled: bool | None,
    error_code: OnyxErrorCode,
) -> None:
    parent = ChatMessage(id=2, message_type=MessageType.USER, mentions=[])
    with pytest.raises(OnyxError) as raised:
        _regenerate_with_deep_research(
            monkeypatch, chat_session, parent, listed=False, enabled=enabled
        )

    assert raised.value.error_code == error_code
    assert parent.mentions == []


def test_incognito_regeneration_with_the_deep_research_pick_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    chat_session.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY
    parent = ChatMessage(id=2, message_type=MessageType.USER, message="", mentions=[])
    store = MagicMock()
    with (
        patch("onyx.chat.process_message.RedisChatHistoryStore", return_value=store),
        pytest.raises(OnyxError) as raised,
    ):
        _regenerate_with_deep_research(monkeypatch, chat_session, parent)

    assert raised.value.error_code == OnyxErrorCode.BAD_REQUEST
    assert raised.value.detail == "Deep research cannot run for this message."
    assert parent.mentions == []
    store.prepare_messages.assert_not_called()


def test_incognito_regeneration_without_the_deep_research_pick_accepts_no_pick(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    chat_session.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY
    parent = ChatMessage(id=2, message_type=MessageType.USER, message="", mentions=[])
    store = MagicMock()
    store.prepare_messages.return_value = (
        ChatHistoryResult(
            messages=[UserMessage(id="chat:2", content="Question")],
            input_start=0,
            all_injected_file_metadata={},
        ),
        None,
        None,
    )
    with patch("onyx.chat.process_message.RedisChatHistoryStore", return_value=store):
        setup, accept = _regenerate_with_deep_research(
            monkeypatch, chat_session, parent, picks_research=False
        )
    setup.admission.release()

    accept.assert_not_called()
    assert setup.mentions == []
    store.prepare_messages.assert_called_once()


def test_regeneration_with_the_deep_research_option_adds_the_pick(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    parent = ChatMessage(id=2, message_type=MessageType.USER, mentions=[])
    setup, _accept = _regenerate_with_deep_research(
        monkeypatch, chat_session, parent, option=True
    )

    assert [mention.name for mention in setup.mentions] == [_DEEP_RESEARCH_SKILL.name]
    assert not setup.new_msg_req.deep_research
    assert parent.mentions == []
    setup.admission.release()


def test_regeneration_with_the_deep_research_option_is_refused_when_turned_off(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    parent = ChatMessage(id=2, message_type=MessageType.USER, mentions=[])
    with pytest.raises(OnyxError) as raised:
        _regenerate_with_deep_research(
            monkeypatch,
            chat_session,
            parent,
            listed=False,
            enabled=False,
            option=True,
        )

    assert raised.value.error_code == OnyxErrorCode.FEATURE_DISABLED


def test_regeneration_without_the_deep_research_pick_accepts_no_pick(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    parent = ChatMessage(id=2, message_type=MessageType.USER, mentions=[])
    setup, accept = _regenerate_with_deep_research(
        monkeypatch, chat_session, parent, picks_research=False
    )

    accept.assert_not_called()
    assert setup.mentions == []
    assert len(setup.input_messages) == 1
    setup.admission.release()


@pytest.mark.parametrize("expiry_stage", ["files", "conversion", "history_load"])
def test_expired_history_preparation_cannot_append_after_new_owner_claims(
    chat_session: ChatSession,
    _mock_chat_preparation: None,
    expiry_stage: str,
) -> None:
    cache = FakeCache()
    admission = ChatTurnAdmission(cache)
    next_admission = ChatTurnAdmission(cache)
    chat_session.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY

    def replace_owner() -> None:
        cache.delete(ChatTurnAdmission._owner_key(chat_session.id))
        next_admission.claim(chat_session.id)

    converted = ChatHistoryResult(
        messages=[UserMessage(content="Accepted")],
        input_start=0,
        all_injected_file_metadata={},
    )
    with (
        patch("onyx.chat.process_message.ChatTurnAdmission", return_value=admission),
        patch("onyx.chat.process_message.load_chat_files") as load_files,
        patch("onyx.chat.process_message.convert_chat_history") as convert_history,
        patch("onyx.chat.history_store.save_incognito_user_messages") as append_message,
        patch("onyx.chat.history_store.load_incognito_context") as load_history,
    ):

        def load(
            _file_inputs: list[ChatFileInput], **_kwargs: object
        ) -> list[ChatLoadedFile]:
            if expiry_stage == "files":
                replace_owner()
            return []

        def convert() -> ChatHistoryResult:
            if expiry_stage == "conversion":
                replace_owner()
            return converted

        def load_stored(_session_id: UUID) -> IncognitoState:
            if expiry_stage == "history_load":
                replace_owner()
            return IncognitoState(messages=[])

        load_files.side_effect = load
        convert_history.side_effect = lambda **_kwargs: convert()
        load_history.side_effect = load_stored
        with pytest.raises(CacheLockLostError, match="admission was lost"):
            prepare_chat_turn(
                SendMessageRequest(message="Question", chat_session_id=chat_session.id),
                User(id=uuid4(), email="reader@example.com"),
                llm_overrides=None,
            )
    append_message.assert_not_called()
    next_admission.refresh()
    next_admission.release()


@pytest.mark.parametrize("accepted_text", [None, "", "Accepted"])
def test_incognito_history_retains_summary_checkpoint(
    chat_session: ChatSession,
    _mock_chat_preparation: None,
    accepted_text: str | None,
) -> None:
    chat_session.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY
    stored = IncognitoState(
        messages=[
            UserMessage(id="chat:0", content="Earlier question"),
            AssistantMessage(id="previous-run:0", content=[TextContent(text="Answer")]),
            *(
                [UserMessage(id="chat:2", content="Accepted")]
                if accepted_text is None
                else []
            ),
        ],
        previous_run_id="previous-run",
        responses={
            "1": IncognitoAgentResponse(
                replay_digest="",
                run_id="previous-run",
                message_ids=["previous-run:0"],
                checkpoint=CompactionCheckpoint(
                    summary="Summary", covered_through_message_id="chat:0"
                ),
            )
        },
    )
    parent = ChatMessage(
        id=2 if accepted_text is None else 1,
        is_clarification=False,
        mentions=[],
        message_type=MessageType.USER
        if accepted_text is None
        else MessageType.ASSISTANT,
    )
    canonical = [
        UserMessage(id="chat:0", content=""),
        AssistantMessage(id="chat:1", content=[]),
    ]
    if accepted_text is not None:
        canonical.append(UserMessage(id="chat:2", content=accepted_text))
    with (
        patch(
            "onyx.chat.process_message.convert_chat_history",
            return_value=ChatHistoryResult(
                messages=canonical, input_start=2, all_injected_file_metadata={}
            ),
        ),
        patch(
            "onyx.chat.process_message.load_message_branch",
            return_value=([parent], parent),
        ),
        patch(
            "onyx.chat.process_message.execute_hook",
            return_value=QueryProcessingResponse(query="Accepted"),
        ) as query_hook,
        patch("onyx.chat.history_store.load_incognito_context", return_value=stored),
        patch("onyx.chat.history_store.save_incognito_user_messages") as append_message,
    ):
        setup = prepare_chat_turn(
            SendMessageRequest(
                message=accepted_text or "", chat_session_id=chat_session.id
            ),
            User(id=uuid4(), email="reader@example.com"),
            llm_overrides=None,
        )
    expected = list(stored.messages)
    if accepted_text is not None:
        current_user = setup.input_messages[0]
        assert isinstance(current_user, UserMessage)
        assert current_user.content == accepted_text
        expected.append(current_user)
        append_message.assert_called_once_with(
            chat_session.id,
            [current_user],
            admission=setup.admission,
            file_metadata={},
            history_message_ids=["chat:0", "previous-run:0"],
        )
    else:
        append_message.assert_called_once_with(
            chat_session.id,
            setup.input_messages,
            admission=setup.admission,
            file_metadata={},
            history_message_ids=["chat:0", "previous-run:0"],
        )
    assert setup.messages + setup.input_messages == expected
    assert setup.checkpoint is not None
    assert setup.checkpoint.summary == "Summary"
    assert setup.checkpoint.covered_through_message_id == "chat:0"
    assert setup.previous_run_id == (
        "previous-run" if accepted_text is not None else None
    )
    query_hook.assert_not_called()
    setup.admission.release()


@pytest.mark.parametrize("source_has_user_message", [False, True])
def test_storage_saves_its_resolved_input(
    chat_session: ChatSession,
    _mock_chat_preparation: None,
    source_has_user_message: bool,
) -> None:
    chat_session.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY
    source = ChatHistoryResult(
        messages=[UserMessage(content="Prompt with attachments")]
        if source_has_user_message
        else [],
        input_start=0,
        all_injected_file_metadata={},
    )
    stored_user = UserMessage(content="Backend-normalized input")
    store = MagicMock()
    stored_history = ChatHistoryResult(
        messages=[stored_user], input_start=0, all_injected_file_metadata={}
    )
    store.prepare_messages.return_value = (stored_history, "prior-run", None)
    with (
        patch("onyx.chat.process_message.convert_chat_history", return_value=source),
        patch("onyx.chat.process_message.RedisChatHistoryStore", return_value=store),
    ):
        setup = prepare_chat_turn(
            SendMessageRequest(message="Question", chat_session_id=chat_session.id),
            User(id=uuid4(), email="reader@example.com"),
            llm_overrides=None,
        )
    assert setup.input_messages == [stored_user]
    store.save_user_messages.assert_called_once_with(stored_history)
    assert store.save_user_messages.call_args.args[0] is stored_history
    setup.admission.release()


@pytest.mark.parametrize("stage", ["_select_models"])
def test_expired_preparation_cannot_write_next_message(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
    stage: str,
) -> None:
    import onyx.chat.process_message as preparation

    admission = ChatTurnAdmission(FakeCache())
    monkeypatch.setattr(preparation, "ChatTurnAdmission", lambda _cache: admission)
    operation = cast(
        Callable[..., object],
        preparation._select_models
        if stage == "_select_models"
        else preparation.convert_chat_history,
    )

    def expire(*args: object, **kwargs: object) -> object:
        result = operation(*args, **kwargs)
        admission._last_refresh -= PREPARATION_LEASE_SECONDS
        return result

    next_write = (
        "create_new_chat_message"
        if stage == "_select_models"
        else "reserve_chat_response_ids"
    )
    with (
        patch.object(preparation, stage, side_effect=expire),
        patch.object(preparation, next_write) as write,
        pytest.raises(CacheLockLostError, match="renewal expired"),
    ):
        prepare_chat_turn(
            SendMessageRequest(message="Question", chat_session_id=chat_session.id),
            User(id=uuid4(), email="reader@example.com"),
            llm_overrides=None,
        )
    write.assert_not_called()


def test_preparation_uses_selected_recorded_response_as_predecessor(
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    recorded = ChatMessage(
        id=7,
        message_type=MessageType.ASSISTANT,
        response_status=RunStatus.CANCELLED,
        is_clarification=False,
    )
    legacy = ChatMessage(
        id=8, message_type=MessageType.ASSISTANT, is_clarification=False, mentions=[]
    )
    with patch(
        "onyx.chat.process_message.load_message_branch",
        return_value=([recorded, legacy], legacy),
    ):
        setup = prepare_chat_turn(
            SendMessageRequest(message="Next", chat_session_id=chat_session.id),
            User(id=uuid4(), email="reader@example.com"),
            llm_overrides=None,
        )
    assert setup.previous_run_id == "7"
    setup.admission.release()


def test_incognito_preparation_fails_its_response_when_the_context_ended(
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    chat_session.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY
    with (
        patch("onyx.chat.process_message.incognito_session_ended", return_value=True),
        patch(
            "onyx.chat.history_store.load_incognito_context",
            return_value=IncognitoState(messages=[]),
        ),
        patch("onyx.chat.history_store.save_incognito_user_messages"),
        patch(
            "onyx.chat.process_message.fail_response_start__no_commit"
        ) as fail_response,
    ):
        with pytest.raises(RuntimeError, match="Incognito session ended"):
            prepare_chat_turn(
                SendMessageRequest(message="Question", chat_session_id=chat_session.id),
                User(id=uuid4(), email="reader@example.com"),
                llm_overrides=None,
            )
    fail_response.assert_called_once_with(ANY, 3, START_FAILED_MESSAGE)


def test_a_refusal_after_the_response_is_reserved_shows_its_detail(
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    chat_session.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY
    refusal = OnyxError(OnyxErrorCode.BAD_REQUEST, "Deep research cannot run.")
    with (
        patch("onyx.chat.process_message.incognito_session_ended", side_effect=refusal),
        patch(
            "onyx.chat.history_store.load_incognito_context",
            return_value=IncognitoState(messages=[]),
        ),
        patch("onyx.chat.history_store.save_incognito_user_messages"),
        patch(
            "onyx.chat.process_message.fail_response_start__no_commit"
        ) as fail_response,
    ):
        with pytest.raises(OnyxError):
            prepare_chat_turn(
                SendMessageRequest(message="Question", chat_session_id=chat_session.id),
                User(id=uuid4(), email="reader@example.com"),
                llm_overrides=None,
            )
    fail_response.assert_called_once_with(ANY, 3, "Deep research cannot run.")


def test_incognito_preparation_saves_temporary_history_after_its_context_files(
    monkeypatch: pytest.MonkeyPatch,
    chat_session: ChatSession,
    _mock_chat_preparation: None,
) -> None:
    chat_session.incognito_record_mode = IncognitoRecordMode.USAGE_ONLY
    store = MagicMock()
    store.prepare_messages.return_value = (
        ChatHistoryResult(
            messages=[UserMessage(id="chat:2", content="Question")],
            input_start=0,
            all_injected_file_metadata={},
        ),
        None,
        None,
    )

    def extract(**_kwargs: object) -> ExtractedContextFiles:
        raise RuntimeError("Context files failed")

    monkeypatch.setattr("onyx.chat.process_message.extract_context_files", extract)
    with patch("onyx.chat.process_message.RedisChatHistoryStore", return_value=store):
        with pytest.raises(RuntimeError, match="Context files failed"):
            prepare_chat_turn(
                SendMessageRequest(message="Question", chat_session_id=chat_session.id),
                User(id=uuid4(), email="reader@example.com"),
                llm_overrides=None,
            )
    store.prepare_messages.assert_called_once()
    store.save_user_messages.assert_not_called()


@pytest.mark.parametrize("replace_base", [False, True])
@pytest.mark.parametrize("base_prompt", ["Base prompt", ""])
def test_project_instructions_supplement_agent_prompt(
    chat_session: ChatSession,
    _mock_chat_preparation: None,
    replace_base: bool,
    base_prompt: str,
) -> None:
    chat_session.persona.system_prompt = "Answer tersely."
    chat_session.persona.replace_base_system_prompt = replace_base
    chat_session.project = UserProject(instructions="Use the project glossary.")
    setup = prepare_chat_turn(
        SendMessageRequest(message="Question", chat_session_id=chat_session.id),
        User(id=uuid4(), email="reader@example.com"),
        llm_overrides=None,
    )
    setup.admission.release()
    prompt = build_chat_prompt(
        tools=[],
        persona=setup.persona,
        custom_prompt=setup.custom_agent_prompt,
        base_prompt=base_prompt,
        files=setup.extracted_context_files,
        memory=None,
        inject_memories=False,
        reminders_enabled=False,
        results=[],
        previous_results=[],
        is_last_step=False,
    )
    history = prepare_prompt(
        [UserMessage(content="Question")],
        system_prompt=prompt.system_prompt,
        custom_agent_prompt=prompt.custom_prompt,
        reminder_message=None,
        context_files=setup.extracted_context_files,
        token_counter=len,
        search_passage_cache={},
    )
    text = "\n".join(message.text for message in history)
    assert text.count("Answer tersely.") == 1
    assert text.count("Use the project glossary.") == 1
    assert history[-1].text == "Question"
    if replace_base:
        assert isinstance(history[0], SystemMessage)
        assert history[0].text == "Answer tersely."
        assert isinstance(history[1], UserMessage)
        assert history[1].text == "Use the project glossary."
        assert "Base prompt" not in text
    elif base_prompt:
        assert isinstance(history[1], UserMessage)
    else:
        assert isinstance(history[0], SystemMessage)


@pytest.mark.parametrize("mode", ["agent_host", "handed_admission"])
def test_request_rebuild_starts_nothing_else(mode: str) -> None:
    with pytest.raises(ValueError, match="request rebuild"):
        prepare_chat_turn(
            new_msg_req=SendMessageRequest(message="", chat_session_id=uuid4()),
            user=MagicMock(spec=User),
            llm_overrides=None,
            request_rebuild=True,
            agent_host=mode == "agent_host",
            handed_admission=MagicMock(spec=ChatTurnAdmission)
            if mode == "handed_admission"
            else None,
        )
