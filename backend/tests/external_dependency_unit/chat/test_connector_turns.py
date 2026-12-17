"""Real chat turns with a scripted model: an interactive turn gets the
connector directory functions of its model family; an offer opens a connect
request for each app, which outlives its turn; the card's Connect tells the
chat, and after the turn it starts a hidden follow-up turn; Not now dismisses
the card."""

import threading
from collections.abc import Generator
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import Request

from onyx.agents.models import ExecutionStatus, InputSource, RunStatus
from onyx.chat import execution
from onyx.chat.execution import chat_turn_work
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.db.chat import (
    delete_messages_and_files_from_chat_session,
    set_as_latest_chat_message,
    set_preferred_response,
)
from onyx.db.chat_connections import (
    NOTICE_ID_PREFIX,
    connections_since_previous_turn,
    offer_apps__no_commit,
)
from onyx.db.chat_inputs import pause_chat_queue__no_commit, read_chat_inbox
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    QuestionAnsweredVia,
    QuestionOutcome,
)
from onyx.db.integration_access import load_user_integration_states
from onyx.db.model_configuration import fetch_model_configuration_by_name_and_provider
from onyx.db.models import (
    AcceptedChatInput,
    ChatMessage,
    ChatResponseItem,
    ChatSession,
    Integration,
    QuestionRequest,
    User,
)
from onyx.db.question_request import (
    create_question_request__no_commit,
    offer_browser_switch__no_commit,
    resolve_question_requests__no_commit,
)
from onyx.db.skill import list_chat_skills
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import ConnectionSecret
from onyx.integrations.models import ChatApps
from onyx.llm.constants import LlmProviderNames
from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.model_response import Delta
from onyx.llm.models import AssistantMessage, TextContent
from onyx.server.query_and_chat.chat_backend import (
    _session_messages_and_packets,
    answer_questions,
)
from onyx.server.query_and_chat.models import ChatQuestionAnswersRequest
from onyx.server.query_and_chat.streaming_models import (
    CodeModeStart,
    IntegrationConnected,
    Packet,
    ToolQuestionRequest,
    ToolQuestionResolved,
)
from onyx.skills.built_in import skills_for_tools
from onyx.tools.tool_implementations.code_mode.shapes import (
    CLAUDE_CODE_MODE,
    CODE_MODE_SHAPES,
)
from onyx.tools.tool_implementations.question.models import (
    CONNECT_QUESTION_ID,
    CONNECTED_LABEL,
    NOT_CONNECTED_LABEL,
    ConnectTarget,
    ToolQuestion,
    ToolQuestionAnswer,
    ToolQuestionOption,
)
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.tools.tool_implementations.skills.skill_tools import SkillsListTool
from tests.common.models import CI_OPENAI_MODEL
from tests.external_dependency_unit.code_mode_helpers import (
    ChatLLM,
    code_step,
    send,
    tool_step,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_openapi_integration,
    turn_off_integrations,
)
from tests.external_dependency_unit.integrations.conftest import add_connection

ORDERS_SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "Orders", "description": "Orders", "version": "1"},
    "servers": [{"url": "https://orders.example.com"}],
    "paths": {"/orders": {"get": {"operationId": "listOrders", "summary": "List"}}},
}


@pytest.fixture(autouse=True)
def _tenant(tenant_context: None) -> None:  # noqa: ARG001
    return None


@pytest.fixture
def chat(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[tuple[User, ChatSession], None, None]:
    user = make_test_user("connector_turns")
    session = ChatSession(
        id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID, description=""
    )
    db_session.add(session)
    db_session.commit()
    chat_id = session.id
    try:
        yield user, session
    finally:
        try:
            assert chat_turn_work.wait_idle(timeout=30)
        finally:
            db_session.rollback()
            delete_messages_and_files_from_chat_session(chat_id, db_session)


@pytest.fixture
def orders(db_session: Session) -> Generator[Integration, None, None]:
    integration, _ = make_openapi_integration(
        db_session,
        openapi_schema=ORDERS_SPEC,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Key": "{api_key}"},
    )
    give_access(db_session, [integration])
    db_session.commit()
    try:
        yield integration
    finally:
        delete_integrations(db_session, [integration.id])


@pytest.mark.parametrize(
    ("family", "functions"),
    [
        (
            ToolFamily.OPENAI,
            {"search_plugins", "suggest_plugins", "request_connector_auth"},
        ),
        (ToolFamily.CLAUDE, {"SearchMcpRegistry", "SuggestConnectors"}),
    ],
)
def test_an_interactive_turn_gets_its_familys_connector_functions(
    chat: tuple[User, ChatSession], family: ToolFamily, functions: set[str]
) -> None:
    user, session = chat
    built: list[str] = []

    def construct(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        built.extend(tool.name for tool in result[0])
        return result

    original = execution.construct_chat_tools
    with patch.object(execution, "construct_chat_tools", construct):
        send(session.id, user, ChatLLM([Delta(content="Done.")], family=family), "Hi")
    assert functions <= set(built)
    others = {
        "search_plugins",
        "suggest_plugins",
        "request_connector_auth",
        "SearchMcpRegistry",
        "SuggestConnectors",
    } - functions
    assert not others & set(built)


@pytest.mark.parametrize("code_mode", [True, False])
def test_each_model_run_of_a_turn_gets_its_familys_built_in_skills(
    chat: tuple[User, ChatSession], code_mode: bool
) -> None:
    """In a turn that compares a Claude and an OpenAI model, the turn lists
    its skills once, plugin-management (an OpenAI-only built-in) included.
    Only the OpenAI run's skill tools list it."""
    user, session = chat
    claude = ChatLLM([Delta(content="Done.")], family=ToolFamily.CLAUDE)
    openai = ChatLLM([Delta(content="Done.")], family=ToolFamily.OPENAI)
    turn_skills: list[str] = []
    # The skills that each run's list tool lists; None: the run has none.
    listed: dict[ToolFamily, set[str] | None] = {}

    def construct(setup: Any, *args: Any, **kwargs: Any) -> Any:
        result = original(setup, *args, **kwargs)
        family = setup.responses[args[1]].llm.config.tool_family
        turn_skills[:] = [skill.name for skill in setup.chat_skills]
        list_tool = next(
            (tool for tool in result[0] if isinstance(tool, SkillsListTool)), None
        )
        if list_tool is None:
            listed[family] = None
            return result
        # Each model run builds its tools on its own thread, so each lists
        # the skills in its own session.
        with get_session_with_current_tenant() as run_session:
            listed[family] = {
                skill.name
                for skill in skills_for_tools(
                    list_chat_skills(
                        run_session, user, with_sandbox=list_tool.with_sandbox
                    ),
                    list_tool.tool_names,
                )
            }
        return result

    original = execution.construct_chat_tools
    with (
        patch.object(execution, "construct_chat_tools", construct),
        patch(
            "onyx.chat.process_message._select_models",
            return_value=[(claude, "Claude"), (openai, "GPT")],
        ),
    ):
        send(session.id, user, claude, "Hi", code_mode=code_mode)

    plugin_management = {name for name in turn_skills if "plugin-management" in name}
    assert plugin_management
    openai_listed = listed[ToolFamily.OPENAI]
    assert openai_listed is not None and plugin_management <= openai_listed
    claude_listed = listed[ToolFamily.CLAUDE]
    assert claude_listed is None or not plugin_management & claude_listed
    # In code mode every signed-in chat has the skill tools.
    if code_mode:
        assert claude_listed is not None


def _request() -> Request:
    return Request({"type": "http", "headers": []})


def _suggest(integration: Integration) -> Delta:
    return tool_step(
        "suggest_plugins",
        "offer",
        {"intent": "required", "plugin_ids": [f"integration:{integration.id}"]},
    )


def _offer(db_session: Session, session: ChatSession) -> QuestionRequest:
    db_session.expire_all()
    [offer] = db_session.scalars(
        select(QuestionRequest).where(QuestionRequest.chat_session_id == session.id)
    ).all()
    return offer


def _answer(
    db_session: Session, user: User, offer: QuestionRequest, label: str
) -> None:
    answer_questions(
        offer.id,
        ChatQuestionAnswersRequest(
            answers=[
                ToolQuestionAnswer(
                    question_id=CONNECT_QUESTION_ID, option_labels=[label]
                )
            ]
        ),
        _request(),
        user,
        db_session,
    )


def _replayed(db_session: Session, user: User, session: ChatSession) -> list[Packet]:
    db_session.expire_all()
    _, packets = _session_messages_and_packets(db_session, session.id, user.id)
    return [packet for response in packets for packet in response]


def test_an_offer_opens_a_card_that_outlives_its_turn(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    user, session = chat
    parts = send(
        session.id,
        user,
        ChatLLM([_suggest(orders), Delta(content="Connect it first.")]),
        "Show my orders",
        code_mode=False,
    )

    # The card shows while the turn goes on.
    [live] = [
        part.obj
        for part in parts
        if isinstance(part, Packet) and isinstance(part.obj, ToolQuestionRequest)
    ]
    [question] = live.questions
    assert question.connect is not None
    assert (question.connect.integration_id, question.connect.name) == (
        orders.id,
        orders.name,
    )
    assert live.tool_call_id == "offer"

    # The turn's end and a typed message leave it open.
    offer = _offer(db_session, session)
    assert offer.outcome is None
    assert str(offer.id) == live.question_request_id
    assert (
        resolve_question_requests__no_commit(
            db_session,
            QuestionOutcome.ANSWERED,
            chat_message_ids=[offer.chat_message_id],
            answered_via=QuestionAnsweredVia.MESSAGE,
            message="Never mind",
        )
        == []
    )
    db_session.commit()
    assert _offer(db_session, session).outcome is None

    # A reload shows the open card.
    replayed = _replayed(db_session, user, session)
    assert [
        packet.obj.question_request_id
        for packet in replayed
        if isinstance(packet.obj, ToolQuestionRequest)
    ] == [live.question_request_id]
    assert not any(isinstance(packet.obj, ToolQuestionResolved) for packet in replayed)


def test_an_offer_in_a_program_shows_its_card_on_the_programs_call(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    user, session = chat
    parts = send(
        session.id,
        user,
        ChatLLM(
            [
                code_step(
                    CLAUDE_CODE_MODE,
                    "program",
                    f"await tools.SuggestConnectors(uuids=['integration:{orders.id}'])\n",
                ),
                Delta(content="Connect it first."),
            ],
            family=ToolFamily.CLAUDE,
        ),
        "Show my orders",
    )
    live = [
        part
        for part in parts
        if isinstance(part, Packet) and isinstance(part.obj, ToolQuestionRequest)
    ]
    replayed = _replayed(db_session, user, session)
    for packets in (live, replayed):
        [request] = [
            packet for packet in packets if isinstance(packet.obj, ToolQuestionRequest)
        ]
        [start] = [
            packet
            for packet in (parts if packets is live else replayed)
            if isinstance(packet, Packet) and isinstance(packet.obj, CodeModeStart)
        ]
        # On the program's first call.
        assert request.placement == start.placement.model_copy(
            update={"sub_turn_index": 0}
        )
        assert isinstance(request.obj, ToolQuestionRequest)
        assert request.obj.tool_call_id == "program"


class _NamedModel(ChatLLM):
    """A scripted model with a model configuration, as a real one has."""

    configuration_id: int | None = None

    @property
    def config(self) -> LLMConfig:
        return super().config.model_copy(
            update={"model_configuration_id": self.configuration_id}
        )


def test_connect_after_the_turn_starts_a_follow_up_with_the_connected_line(
    db_session: Session,
    chat: tuple[User, ChatSession],
    orders: Integration,
    default_llm_provider: None,  # noqa: ARG001
) -> None:
    user, session = chat
    configuration = fetch_model_configuration_by_name_and_provider(
        db_session, CI_OPENAI_MODEL, LlmProviderNames.OPENAI
    )
    assert configuration is not None
    configuration.display_name = "Orders Model"
    db_session.commit()
    llm = _NamedModel(
        [_suggest(orders), Delta(content="Connect it first."), Delta(content="Here.")]
    )
    llm.configuration_id = configuration.id
    send(session.id, user, llm, "Show my orders", code_mode=False)
    offer = _offer(db_session, session)

    # A sign-in that does not work tells the chat nothing, and the card
    # stays.
    with pytest.raises(OnyxError):
        _answer(db_session, user, offer, CONNECTED_LABEL)
    db_session.rollback()
    assert _offer(db_session, session).outcome is None

    add_connection(
        db_session, orders, user.id, ConnectionSecret(fields={"api_key": "k"})
    )
    db_session.commit()
    with (
        patch("onyx.chat.agent.CODE_MODE_ENABLED", True),
        patch("onyx.chat.process_message.get_llm_for_persona", return_value=llm),
    ):
        _answer(db_session, user, offer, CONNECTED_LABEL)
        assert chat_turn_work.wait_idle(timeout=60)

    # The follow-up turn's model read that the integration is connected.
    assert len(llm.requests) == 3
    notice = f"{orders.name} is connected."
    assert any(notice in str(message) for message in llm.requests[2]["prompt"])
    assert _offer(db_session, session).outcome == QuestionOutcome.ANSWERED
    questions = db_session.scalars(
        select(ChatMessage.message_type).where(
            ChatMessage.chat_session_id == session.id,
            ChatMessage.message_type.in_((MessageType.USER, MessageType.AGENT_RESULTS)),
        )
    ).all()
    # The transcript shows the user's one message; the follow-up's question
    # is hidden.
    assert sorted(questions) == sorted([MessageType.USER, MessageType.AGENT_RESULTS])
    # The follow-up names its model as the model picker does.
    follow_up_response = db_session.scalars(
        select(ChatMessage)
        .where(
            ChatMessage.chat_session_id == session.id,
            ChatMessage.message_type == MessageType.ASSISTANT,
        )
        .order_by(ChatMessage.id.desc())
    ).first()
    assert follow_up_response is not None
    assert follow_up_response.model_display_name == "Orders Model"

    # The follow-up shows the connected app before its first step, and the
    # offer shows no line of its own.
    _, packets = _session_messages_and_packets(db_session, session.id, user.id)
    line = packets[1][0].obj
    assert isinstance(line, IntegrationConnected)
    assert line.name == orders.name
    [resolved] = [
        packet.obj
        for packet in packets[0]
        if isinstance(packet.obj, ToolQuestionResolved)
    ]
    assert resolved.answers == [
        ToolQuestionAnswer(
            question_id=CONNECT_QUESTION_ID, option_labels=[CONNECTED_LABEL]
        )
    ]


def test_a_new_offer_of_an_app_replaces_its_open_card(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    user, session = chat
    again = tool_step(
        "suggest_plugins",
        "again",
        {"intent": "required", "plugin_ids": [f"integration:{orders.id}"]},
    )
    send(
        session.id,
        user,
        ChatLLM([_suggest(orders), again, Delta(content="Connect it first.")]),
        "Show my orders",
        code_mode=False,
    )
    db_session.expire_all()
    cards = db_session.scalars(
        select(QuestionRequest)
        .where(QuestionRequest.chat_session_id == session.id)
        .order_by(QuestionRequest.created_at, QuestionRequest.id)
    ).all()
    assert [(card.tool_call_id, card.outcome) for card in cards] == [
        ("offer", QuestionOutcome.CANCELLED),
        ("again", None),
    ]


def test_a_requested_card_turns_on_an_app_that_the_user_turned_off(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    """The agent cannot offer an app that the user turned off unprompted. On
    request it shows a card, and Connect turns the app on again."""
    user, session = chat
    turn_off_integrations(db_session, user.id, [orders])
    proactive = tool_step(
        "suggest_plugins",
        "proactive",
        {"intent": "proactive", "plugin_ids": [f"integration:{orders.id}"]},
    )
    llm = ChatLLM(
        [
            proactive,
            _suggest(orders),
            Delta(content="Connect it first."),
            Delta(content="Here."),
        ]
    )
    send(session.id, user, llm, "Show my orders", code_mode=False)
    offer = _offer(db_session, session)
    assert offer.tool_call_id == "offer"
    assert not ConnectTarget.model_validate(offer.questions[0]["connect"]).proactive

    add_connection(
        db_session, orders, user.id, ConnectionSecret(fields={"api_key": "k"})
    )
    db_session.commit()
    with patch("onyx.chat.process_message.get_llm_for_persona", return_value=llm):
        _answer(db_session, user, offer, CONNECTED_LABEL)
        assert chat_turn_work.wait_idle(timeout=60)

    db_session.expire_all()
    [state] = load_user_integration_states([user.id], db_session, [orders.id])
    assert state.turned_on
    assert _offer(db_session, session).outcome == QuestionOutcome.ANSWERED


def test_not_now_dismisses_the_card(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    user, session = chat
    send(
        session.id,
        user,
        ChatLLM([_suggest(orders), Delta(content="Connect it first.")]),
        "Show my orders",
        code_mode=False,
    )
    _answer(db_session, user, _offer(db_session, session), NOT_CONNECTED_LABEL)
    assert chat_turn_work.wait_idle(timeout=30)

    offer = _offer(db_session, session)
    assert (offer.outcome, offer.answered_via) == (
        QuestionOutcome.ANSWERED,
        QuestionAnsweredVia.CARD,
    )
    [resolved] = [
        packet.obj
        for packet in _replayed(db_session, user, session)
        if isinstance(packet.obj, ToolQuestionResolved)
    ]
    assert resolved.answers == [
        ToolQuestionAnswer(
            question_id=CONNECT_QUESTION_ID, option_labels=[NOT_CONNECTED_LABEL]
        )
    ]


def test_connect_is_refused_for_an_app_that_the_chat_does_not_use(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    user, session = chat
    send(
        session.id,
        user,
        ChatLLM([_suggest(orders), Delta(content="Connect it first.")]),
        "Show my orders",
        code_mode=False,
    )
    add_connection(
        db_session, orders, user.id, ConnectionSecret(fields={"api_key": "k"})
    )
    db_session.commit()
    with patch("onyx.chat.connections.chat_apps", return_value=ChatApps()):
        with pytest.raises(OnyxError):
            _answer(db_session, user, _offer(db_session, session), CONNECTED_LABEL)
    db_session.rollback()
    assert _offer(db_session, session).outcome is None


def test_connect_mid_turn_tells_the_running_turn_once_and_starts_no_follow_up(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    """The user connects while the turn's second step runs: the third step
    tells the model, the turn ends, and no follow-up turn starts."""
    user, session = chat
    add_connection(
        db_session, orders, user.id, ConnectionSecret(fields={"api_key": "k"})
    )
    db_session.commit()

    def connect() -> None:
        with get_session_with_current_tenant() as answering:
            [card] = answering.scalars(
                select(QuestionRequest).where(
                    QuestionRequest.chat_session_id == session.id
                )
            ).all()
            _answer(answering, user, card, CONNECTED_LABEL)

    llm = ChatLLM(
        [
            code_step(
                CLAUDE_CODE_MODE,
                "offer",
                f"await tools.SuggestConnectors(uuids=['integration:{orders.id}'])\n",
            ),
            code_step(CLAUDE_CODE_MODE, "wait", "print('waiting')\n"),
            Delta(content="Done."),
        ],
        gates={1: connect},
        family=ToolFamily.CLAUDE,
    )
    send(session.id, user, llm, "Show my orders")
    assert chat_turn_work.wait_idle(timeout=30)

    notice = f"{orders.name} is connected."
    told = [
        sum(notice in str(message) for message in request["prompt"])
        for request in llm.requests
    ]
    assert told == [0, 0, 1]
    assert not _starts_a_turn(db_session, session)
    assert (
        len(
            db_session.scalars(
                select(ChatMessage.id).where(
                    ChatMessage.chat_session_id == session.id,
                    ChatMessage.message_type == MessageType.ASSISTANT,
                )
            ).all()
        )
        == 1
    )
    [line] = [
        packet.obj
        for packet in _replayed(db_session, user, session)
        if isinstance(packet.obj, IntegrationConnected)
    ]
    assert line.name == orders.name

    # The user's next turn reads the notice from its history only.
    later = ChatLLM([Delta(content="Sure.")], family=ToolFamily.CLAUDE)
    send(session.id, user, later, "Thanks")
    [request] = later.requests
    assert sum(notice in str(message) for message in request["prompt"]) == 1


def _answered(
    db_session: Session, user: User, session: ChatSession, status: RunStatus
) -> ChatMessage:
    """A turn that the chat answered, which ended with `status`."""
    send(session.id, user, ChatLLM([Delta(content="Done.")]), "Hi")
    db_session.expire_all()
    response = db_session.scalars(
        select(ChatMessage)
        .where(
            ChatMessage.chat_session_id == session.id,
            ChatMessage.message_type == MessageType.ASSISTANT,
        )
        .order_by(ChatMessage.id.desc())
    ).first()
    assert response is not None
    response.response_status = status
    db_session.commit()
    return response


def _connect(
    db_session: Session,
    session: ChatSession,
    response: ChatMessage,
    integration: Integration,
) -> UUID:
    """A card of the response for `integration`, which the user answers
    with Connect."""
    [card], _ = offer_apps__no_commit(
        db_session,
        chat_session_id=session.id,
        response_id=response.id,
        tool_call_id="offer",
        targets=[ConnectTarget(integration_id=integration.id, name=integration.name)],
    )
    db_session.commit()
    assert resolve_question_requests__no_commit(
        db_session,
        QuestionOutcome.ANSWERED,
        question_request_ids=[UUID(card)],
        answered_via=QuestionAnsweredVia.CARD,
        answers=[
            {"question_id": CONNECT_QUESTION_ID, "option_labels": [CONNECTED_LABEL]}
        ],
    )
    db_session.commit()
    return UUID(card)


def _starts_a_turn(db_session: Session, session: ChatSession) -> bool:
    db_session.expire_all()
    turn = read_chat_inbox(db_session, session.id).next_turn
    return turn is not None and turn.message is None


def test_an_offer_keeps_the_app_needed_when_it_supersedes_a_needed_card(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    user, session = chat
    response = _answered(db_session, user, session, RunStatus.COMPLETE)
    target = ConnectTarget(integration_id=orders.id, name=orders.name)
    offer_apps__no_commit(
        db_session,
        chat_session_id=session.id,
        response_id=response.id,
        tool_call_id="needed",
        targets=[target],
    )
    db_session.commit()
    offer_apps__no_commit(
        db_session,
        chat_session_id=session.id,
        response_id=response.id,
        tool_call_id="proactive",
        targets=[target.model_copy(update={"proactive": True})],
    )
    db_session.commit()
    cards = db_session.scalars(
        select(QuestionRequest)
        .where(QuestionRequest.chat_session_id == session.id)
        .order_by(QuestionRequest.created_at, QuestionRequest.id)
    ).all()
    assert [(card.tool_call_id, card.outcome) for card in cards] == [
        ("needed", QuestionOutcome.CANCELLED),
        ("proactive", None),
    ]
    assert not ConnectTarget.model_validate(cards[1].questions[0]["connect"]).proactive


def test_a_connection_before_a_stop_waits_and_one_after_it_starts_a_turn(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    user, session = chat
    response = _answered(db_session, user, session, RunStatus.CANCELLED)
    _connect(db_session, session, response, orders)
    pause_chat_queue__no_commit(db_session, session.id)
    db_session.commit()
    assert not _starts_a_turn(db_session, session)

    _connect(db_session, session, response, orders)
    assert _starts_a_turn(db_session, session)


def test_a_connection_after_a_failed_turn_starts_a_turn(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    user, session = chat
    response = _answered(db_session, user, session, RunStatus.ERROR)
    assert not _starts_a_turn(db_session, session)
    _connect(db_session, session, response, orders)
    assert _starts_a_turn(db_session, session)


def test_the_next_turn_tells_of_a_connection_that_a_stopped_turn_did_not(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    """A connection made before a Stop starts no turn; the user's next turn
    tells its model once, and the turn after that reads it from history."""
    user, session = chat
    give_access(db_session, [orders], turned_on_for=[user.id])
    add_connection(
        db_session, orders, user.id, ConnectionSecret(fields={"api_key": "k"})
    )
    db_session.commit()
    stopped = _answered(db_session, user, session, RunStatus.CANCELLED)
    _connect(db_session, session, stopped, orders)
    pause_chat_queue__no_commit(db_session, session.id)
    db_session.commit()
    assert not _starts_a_turn(db_session, session)

    notice = f"{orders.name} is connected."
    for text in ("Go on", "Thanks"):
        llm = ChatLLM([Delta(content="Sure.")])
        send(session.id, user, llm, text)
        [request] = llm.requests
        assert sum(notice in str(message) for message in request["prompt"]) == 1


def test_a_connect_answer_of_a_released_build_tells_nothing(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    """A connect request of a released build paused its response, and its
    answer resumed that response: it starts no turn and tells no model."""
    user, session = chat
    response = _answered(db_session, user, session, RunStatus.COMPLETE)
    question = ToolQuestion(
        id=CONNECT_QUESTION_ID,
        header="Connect",
        question=f"Connect {orders.name} to continue.",
        options=[
            ToolQuestionOption(label=CONNECTED_LABEL, description=""),
            ToolQuestionOption(label=NOT_CONNECTED_LABEL, description=""),
        ],
        connect=ConnectTarget(integration_id=orders.id, name=orders.name),
    ).model_dump(mode="json")
    question["connect"] = {
        "integration_id": orders.id,
        "name": orders.name,
        "needs_admin": False,
    }
    request_id = uuid4()
    create_question_request__no_commit(
        db_session,
        question_request_id=request_id,
        chat_session_id=session.id,
        chat_message_id=response.id,
        tool_call_id="call",
        questions=[question],
    )
    resolve_question_requests__no_commit(
        db_session,
        QuestionOutcome.ANSWERED,
        question_request_ids=[request_id],
        answered_via=QuestionAnsweredVia.CARD,
        answers=[
            {"question_id": CONNECT_QUESTION_ID, "option_labels": [CONNECTED_LABEL]}
        ],
    )
    db_session.commit()
    assert not _starts_a_turn(db_session, session)
    assert connections_since_previous_turn(db_session, session.id, response.id) == []


def test_selecting_an_older_branch_starts_no_turn(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    user, session = chat
    older = _answered(db_session, user, session, RunStatus.COMPLETE)
    root_id = db_session.scalar(
        select(ChatMessage.id).where(
            ChatMessage.chat_session_id == session.id,
            ChatMessage.parent_message_id.is_(None),
        )
    )
    send(
        session.id,
        user,
        ChatLLM([Delta(content="Again.")]),
        "Hi",
        parent_message_id=root_id,
    )
    db_session.expire_all()
    newer = db_session.scalars(
        select(ChatMessage)
        .where(
            ChatMessage.chat_session_id == session.id,
            ChatMessage.message_type == MessageType.ASSISTANT,
        )
        .order_by(ChatMessage.id.desc())
    ).first()
    assert newer is not None and newer.id != older.id
    _connect(db_session, session, newer, orders)
    assert _starts_a_turn(db_session, session)

    question = db_session.get(ChatMessage, older.parent_message_id)
    assert question is not None
    set_as_latest_chat_message(question, user.id, db_session)
    assert not _starts_a_turn(db_session, session)


def test_picking_the_other_model_of_a_turn_starts_no_turn(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    """One model of a multi-model turn tells its model of the connection;
    the other ended before it. Either as the preferred response, the turn
    needs no follow-up."""
    user, session = chat
    add_connection(
        db_session, orders, user.id, ConnectionSecret(fields={"api_key": "k"})
    )
    db_session.commit()
    second_started = threading.Event()

    def connect() -> None:
        assert second_started.wait(30)
        with get_session_with_current_tenant() as answering:
            [card] = answering.scalars(
                select(QuestionRequest).where(
                    QuestionRequest.chat_session_id == session.id
                )
            ).all()
            _answer(answering, user, card, CONNECTED_LABEL)

    first = ChatLLM(
        [
            code_step(
                CLAUDE_CODE_MODE,
                "offer",
                f"await tools.SuggestConnectors(uuids=['integration:{orders.id}'])\n",
            ),
            code_step(CLAUDE_CODE_MODE, "wait", "print('waiting')\n"),
            Delta(content="Done."),
        ],
        gates={1: connect},
        family=ToolFamily.CLAUDE,
    )
    second = ChatLLM(
        [Delta(content="Other.")],
        gates={0: second_started.set},
        family=ToolFamily.CLAUDE,
    )
    with patch(
        "onyx.chat.process_message._select_models",
        return_value=[(first, "First"), (second, "Second")],
    ):
        send(session.id, user, first, "Show my orders")
    assert chat_turn_work.wait_idle(timeout=30)
    notice = f"{orders.name} is connected."
    assert any(notice in str(message) for message in first.requests[-1]["prompt"])

    db_session.expire_all()
    responses = db_session.scalars(
        select(ChatMessage).where(
            ChatMessage.chat_session_id == session.id,
            ChatMessage.message_type == MessageType.ASSISTANT,
        )
    ).all()
    assert len(responses) == 2
    for response in responses:
        assert response.parent_message_id is not None
        set_preferred_response(db_session, response.parent_message_id, response.id)
        assert not _starts_a_turn(db_session, session)


def test_picking_the_other_model_after_the_follow_up_starts_no_turn(
    db_session: Session, chat: tuple[User, ChatSession], orders: Integration
) -> None:
    """The follow-up of one model's response told its model of the
    connection. Picking the other model's response of that turn starts no
    second follow-up."""
    user, session = chat
    first = _answered(db_session, user, session, RunStatus.COMPLETE)
    assert first.parent_message_id is not None
    other = ChatMessage(
        chat_session_id=session.id,
        parent_message_id=first.parent_message_id,
        message="Other.",
        token_count=1,
        message_type=MessageType.ASSISTANT,
        response_status=RunStatus.COMPLETE,
    )
    db_session.add(other)
    db_session.commit()
    card = _connect(db_session, session, first, orders)
    assert _starts_a_turn(db_session, session)

    hidden = ChatMessage(
        chat_session_id=session.id,
        parent_message_id=first.id,
        message="",
        token_count=0,
        message_type=MessageType.AGENT_RESULTS,
    )
    db_session.add(hidden)
    db_session.flush()
    follow_up = ChatMessage(
        chat_session_id=session.id,
        parent_message_id=hidden.id,
        message="Here.",
        token_count=1,
        message_type=MessageType.ASSISTANT,
        response_status=RunStatus.COMPLETE,
    )
    db_session.add(follow_up)
    db_session.flush()
    item_id = str(uuid4())
    db_session.add(
        ChatResponseItem(
            id=item_id,
            chat_message_id=follow_up.id,
            step_index=0,
            message=AssistantMessage(id=item_id, content=[TextContent(text="Here.")]),
            inputs=[
                AcceptedChatInput(
                    id=f"{NOTICE_ID_PREFIX}{card}",
                    source=InputSource.CONNECTION,
                    content=f"{orders.name} is connected.",
                )
            ],
            generation_status=ExecutionStatus.COMPLETE,
        )
    )
    db_session.commit()
    assert not _starts_a_turn(db_session, session)

    set_preferred_response(db_session, first.parent_message_id, other.id)
    assert not _starts_a_turn(db_session, session)


@pytest.mark.parametrize("browser", list(BrowserTarget))
@pytest.mark.parametrize("accept", [True, False])
def test_browser_offer_changes_only_this_chat_on_accept(
    db_session: Session,
    chat: tuple[User, ChatSession],
    browser: BrowserTarget,
    accept: bool,
) -> None:
    user, session = chat
    response = _answered(db_session, user, session, RunStatus.COMPLETE)
    session.use_chrome = browser is BrowserTarget.SANDBOX
    cards, _ = offer_browser_switch__no_commit(
        db_session,
        chat_session_id=session.id,
        response_id=response.id,
        tool_call_id="switch",
        browser=browser,
        reason="Continue on the requested site.",
    )
    db_session.commit()
    [request_id] = cards
    assert not _starts_a_turn(db_session, session)
    assert not resolve_question_requests__no_commit(
        db_session,
        QuestionOutcome.ANSWERED,
        chat_message_ids=[response.id],
        answered_via=QuestionAnsweredVia.MESSAGE,
        message="Switch",
    )
    decision = ChatQuestionAnswersRequest(
        answers=[
            ToolQuestionAnswer(
                question_id="browser_switch",
                option_labels=["Switch" if accept else "Not now"],
            )
        ]
    )
    with (
        patch("onyx.server.query_and_chat.chat_backend.dispatch_pending_chat_messages"),
        patch(
            "onyx.server.query_and_chat.chat_backend.load_browser_enabled",
            return_value=True,
        ),
        patch(
            "onyx.server.query_and_chat.chat_backend.connected_installations",
            return_value=[object()],
        ),
        patch(
            "onyx.server.query_and_chat.chat_backend.sandbox_tools_available",
            return_value=True,
        ),
        patch(
            "onyx.server.query_and_chat.chat_backend.browser_tools_available",
            return_value=True,
        ),
        patch("onyx.server.query_and_chat.chat_backend.end_grant") as stop,
    ):
        for _ in range(2):
            answer_questions(UUID(request_id), decision, _request(), user, db_session)
        assert stop.call_count == int(accept and browser is BrowserTarget.SANDBOX)
    db_session.refresh(session)
    assert session.use_chrome is (accept == (browser is BrowserTarget.CHROME))
    assert _starts_a_turn(db_session, session) is accept


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
@pytest.mark.parametrize("target", list(BrowserTarget))
def test_browser_switch_stream_replay_and_follow_up(
    db_session: Session,
    chat: tuple[User, ChatSession],
    family: ToolFamily,
    target: BrowserTarget,
) -> None:
    user, session = chat
    session.use_chrome = target is BrowserTarget.SANDBOX
    db_session.commit()
    llm = ChatLLM(
        [
            code_step(
                CODE_MODE_SHAPES[family],
                "program",
                f"await tools.browser_switch(browser='{target.value}', reason='Use the requested browser.')\n",
            ),
            Delta(content="Choose a browser."),
            code_step(
                CODE_MODE_SHAPES[family],
                "status",
                "print(await tools.browser_status())\n",
            ),
            Delta(content="Continuing."),
        ],
        family=family,
    )
    with (
        patch(
            "onyx.chat.process_message.connected_installations", return_value=[object()]
        ),
        patch(
            "onyx.server.query_and_chat.chat_backend.connected_installations",
            return_value=[object()],
        ),
        patch("onyx.chat.process_message.bind_chat"),
        patch("onyx.chat.agent.CODE_MODE_ENABLED", True),
        patch.object(
            execution.SandboxBrowser, "call", return_value={"tabs": []}
        ) as sandbox,
        patch.object(
            execution.ChromeBrowser, "call", return_value={"tabs": []}
        ) as chrome,
        patch("onyx.chat.process_message.load_browser_enabled", return_value=True),
        patch("onyx.chat.process_message.sandbox_tools_available", return_value=True),
        patch("onyx.chat.process_message.browser_tools_available", return_value=True),
        patch("onyx.chat.process_message.get_llm_for_persona", return_value=llm),
        patch(
            "onyx.server.query_and_chat.chat_backend.load_browser_enabled",
            return_value=True,
        ),
        patch(
            "onyx.server.query_and_chat.chat_backend.sandbox_tools_available",
            return_value=True,
        ),
        patch(
            "onyx.server.query_and_chat.chat_backend.browser_tools_available",
            return_value=True,
        ),
    ):
        parts = send(session.id, user, llm, f"Use {target.value}")
        for packets in (parts, _replayed(db_session, user, session)):
            offers = [
                p.obj
                for p in packets
                if isinstance(p, Packet) and isinstance(p.obj, ToolQuestionRequest)
            ]
            assert len(offers) == 1
            assert offers[0].questions[0].browser_switch == target
        offer = _offer(db_session, session)
        answer_questions(
            offer.id,
            ChatQuestionAnswersRequest(
                answers=[
                    ToolQuestionAnswer(
                        question_id="browser_switch", option_labels=["Switch"]
                    )
                ]
            ),
            _request(),
            user,
            db_session,
        )
        assert chat_turn_work.wait_idle(timeout=60)
    assert chrome.call_count == int(target is BrowserTarget.CHROME)
    assert sandbox.call_count == int(target is BrowserTarget.SANDBOX)
    assert len(llm.requests) == 4
    assert "accepted the browser switch" in str(llm.requests[2]["prompt"])
    assert not _starts_a_turn(db_session, session)
