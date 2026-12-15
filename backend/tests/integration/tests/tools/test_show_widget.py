"""Visuals through the real server: the widget guide and show_widget in a
chat turn, their replay, a switch of tool family in one chat, and the gates
that decide whether a turn offers the tools."""

from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlalchemy import update

from onyx.agents.models import MessageDelivery
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ChatSession
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.override_models import LLMOverride
from onyx.prompts.chat_prompts import DIAGRAM_GUIDANCE
from onyx.server.query_and_chat.models import (
    CurrentStreamInfo,
    MessageOrigin,
    PendingChatMessageRequest,
    SendMessageRequest,
)
from onyx.tools.constants import REQUEST_USER_INPUT_TOOL_NAME
from onyx.tools.models import ToolOptions
from onyx.tools.tool_implementations.widgets.shapes import WIDGET_SHAPES
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.test_models import DATestLLMProvider, DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    RecordedRequest,
    Reply,
    RequestConditions,
    ToolCall,
)

SVG = (
    '<svg viewBox="0 0 100 40" width="100%" role="img"><title>Bar</title>'
    '<rect width="80" height="20" fill="var(--color-series-1)"/></svg>'
)
SHOWN = "Shown to the user as `revenue_bar`. Continue the reply: say what it shows."
WIDGET_TOOL_NAMES = {"show_widget", *(s.guide_name for s in WIDGET_SHAPES.values())}
DIAGRAM_LINE = DIAGRAM_GUIDANCE.strip()
QUESTION = {
    "id": "scope",
    "header": "Scope",
    "question": "Who should get the email?",
    "options": [
        {"label": "Team", "description": "Only the team."},
        {"label": "Company", "description": "Everyone."},
    ],
}


def _script_visual(
    mock_llm: MockLLMScript, nonce: str, family: ToolFamily, answer: str
) -> None:
    """A turn that reads its family's guide for charts, then shows an SVG."""
    guide = WIDGET_SHAPES[family].guide_name
    other = next(s.guide_name for s in WIDGET_SHAPES.values() if s.guide_name != guide)
    mock_llm.conversation(
        f"{nonce}-{family.value}",
        Reply(
            tool_calls=[
                ToolCall(
                    id=f"guide-{family.value}",
                    name=guide,
                    arguments={"modules": ["chart"]},
                )
            ],
            conditions=RequestConditions(
                offers=[guide, "show_widget"], does_not_offer=[other]
            ),
        ),
        Reply(
            tool_calls=[
                ToolCall(
                    id=f"show-{family.value}",
                    name="show_widget",
                    arguments={"title": "revenue_bar", "widget_code": SVG},
                )
            ],
            conditions=RequestConditions(has_results_for=[f"guide-{family.value}"]),
        ),
        Reply(
            text=answer,
            conditions=RequestConditions(has_results_for=[f"show-{family.value}"]),
        ),
        conditions=RequestConditions(prompt_contains=[f"{nonce} {family.value}"]),
    )


def _objects(packets: list[dict[str, Any]], packet_type: str) -> list[dict[str, Any]]:
    return [packet["obj"] for packet in packets if packet["obj"]["type"] == packet_type]


def _replayed(session_id: UUID, user: DATestUser) -> list[dict[str, Any]]:
    response = client.get(
        f"{API_SERVER_URL}/chat/get-chat-session/{session_id}",
        headers=user.headers,
        cookies=user.cookies,
    )
    response.raise_for_status()
    return [packet for turn in response.json()["packets"] for packet in turn]


@pytest.mark.parametrize("code_mode", [False, True])
def test_a_turn_reads_the_guide_shows_a_visual_and_replays_it(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    monkeypatch: pytest.MonkeyPatch,
    code_mode: bool,
) -> None:
    """The model reads the guide and calls show_widget as direct tools, also
    in code mode. The stream and a reload give the same guide step and the
    whole visual; the model reads the guide and one short result line."""
    monkeypatch.setattr("onyx.chat.agent.CODE_MODE_ENABLED", code_mode)
    nonce = uuid4().hex
    _script_visual(mock_llm, nonce, ToolFamily.OPENAI, "Here is the chart.")
    session = ChatSessionManager.create(user_performing_action=admin_user)
    try:
        response = ChatSessionManager.send_message(
            session.id,
            f"Chart the revenue. {nonce} {ToolFamily.OPENAI.value}",
            admin_user,
            origin=MessageOrigin.WEBAPP,
        )
        assert response.error is None, response.error
        assert response.full_message == "Here is the chart."
        replayed = _replayed(session.id, admin_user)
    finally:
        ChatSessionManager.delete(session, admin_user)

    expected_visual = {
        "type": "show_widget_start",
        "title": "revenue_bar",
        "widget_code": SVG,
        "complete": True,
    }
    for packets in (response.packets, replayed):
        assert _objects(packets, "widget_guide_start") == [
            {"type": "widget_guide_start", "modules": ["chart"]}
        ]
        assert _objects(packets, "show_widget_start") == [expected_visual]
        assert not any(
            packet["obj"].get("tool_name") in WIDGET_TOOL_NAMES
            for packet in packets
            if packet["obj"]["type"] in ("custom_tool_start", "custom_tool_delta")
        )

    first, _, last = mock_llm.requests_in(f"{nonce}-{ToolFamily.OPENAI.value}")
    assert {"read_widget_guide", "show_widget"} <= set(first.tools)
    assert ("execute_code" in first.tools) == code_mode
    assert "## Module: chart" in (last.tool_result("guide-openai") or "")
    assert last.tool_result("show-openai") == SHOWN


@pytest.mark.parametrize(
    "families",
    [
        (ToolFamily.CLAUDE, ToolFamily.OPENAI),
        (ToolFamily.OPENAI, ToolFamily.CLAUDE),
    ],
)
def test_a_chat_keeps_the_visuals_of_both_families(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    mock_llm_of_family: Callable[[ToolFamily], DATestLLMProvider | None],
    families: tuple[ToolFamily, ToolFamily],
) -> None:
    """Each turn's model gets its family's guide name. A reload replays the
    guide step and the visual of both turns, whatever name each model
    called the guide."""
    nonce = uuid4().hex
    for index, family in enumerate(families):
        _script_visual(mock_llm, nonce, family, f"Chart {index}.")
    session = ChatSessionManager.create(user_performing_action=admin_user)
    try:
        for index, family in enumerate(families):
            provider = mock_llm_of_family(family)
            response = ChatSessionManager.send_message(
                session.id,
                f"Chart the revenue. {nonce} {family.value}",
                admin_user,
                origin=MessageOrigin.WEBAPP,
                llm_override=None
                if provider is None
                else LLMOverride(
                    model_configuration_id=provider.model_configuration_ids[0]
                ),
            )
            assert response.error is None, response.error
            assert response.full_message == f"Chart {index}."
        replayed = _replayed(session.id, admin_user)
    finally:
        ChatSessionManager.delete(session, admin_user)

    assert len(_objects(replayed, "widget_guide_start")) == 2
    assert [obj["complete"] for obj in _objects(replayed, "show_widget_start")] == [
        True,
        True,
    ]
    # The second turn's history holds the first turn's call by the name its
    # model called, and the second model is offered only its own guide.
    second = mock_llm.requests_in(f"{nonce}-{families[1].value}")[0]
    first_guide = WIDGET_SHAPES[families[0]].guide_name
    assert any(
        call.name == first_guide
        for message in second.messages
        for call in message.tool_calls
    )
    assert WIDGET_SHAPES[families[1]].guide_name in second.tools
    assert first_guide not in second.tools


def _chat_request(mock_llm: MockLLMScript, nonce: str) -> RecordedRequest | None:
    chat = [
        request
        for request in mock_llm.requests
        if nonce in request.prompt_text and not request.is_tool_free
    ]
    return chat[-1] if chat else None


def _rich_answers(request: RecordedRequest | None) -> bool:
    """The turn's request offers the visuals and its prompt has the Mermaid
    line, or it has neither."""
    assert request is not None
    tools = set(request.tools)
    offered = {"show_widget", "read_widget_guide"} <= tools
    assert offered or not tools & WIDGET_TOOL_NAMES
    assert offered == (DIAGRAM_LINE in request.prompt_text)
    return offered


# Rich answers belong to an Onyx chat session, whichever Onyx client sends
# the turn; a raw API request sends no origin (UNSET). Turns of another
# surface get neither the visuals nor the Mermaid line.
@pytest.mark.parametrize(
    ("origin", "rich"),
    [
        (MessageOrigin.WEBAPP, True),
        (MessageOrigin.CHROME_EXTENSION, True),
        (MessageOrigin.MOBILE, True),
        (MessageOrigin.UNSET, True),
        (MessageOrigin.UNKNOWN, True),
        (MessageOrigin.SLACKBOT, False),
        (MessageOrigin.DISCORDBOT, False),
        (MessageOrigin.WIDGET, False),
        (MessageOrigin.DESKTOP, False),
        (MessageOrigin.API, False),
    ],
)
def test_onyx_chat_sessions_get_visuals_and_the_mermaid_line(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    origin: MessageOrigin,
    rich: bool,
) -> None:
    nonce = uuid4().hex
    session = ChatSessionManager.create(user_performing_action=admin_user)
    try:
        response = ChatSessionManager.send_message(
            session.id, f"Hello. {nonce}", admin_user, origin=origin
        )
        assert response.error is None, response.error
    finally:
        ChatSessionManager.delete(session, admin_user)
    assert _rich_answers(_chat_request(mock_llm, nonce)) == rich


def test_a_bot_session_gets_no_rich_answers_whatever_the_origin(
    admin_user: DATestUser, mock_llm: MockLLMScript
) -> None:
    nonce = uuid4().hex
    session = ChatSessionManager.create(user_performing_action=admin_user)
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(ChatSession)
            .where(ChatSession.id == session.id)
            .values(onyxbot_flow=True)
        )
        db_session.commit()
    try:
        response = ChatSessionManager.send_message(
            session.id, f"Hello. {nonce}", admin_user, origin=MessageOrigin.WEBAPP
        )
        assert response.error is None, response.error
    finally:
        ChatSessionManager.delete(session, admin_user)
    assert not _rich_answers(_chat_request(mock_llm, nonce))


def test_a_phone_turn_and_a_web_turn_of_one_chat_get_the_same_tools(
    admin_user: DATestUser, mock_llm: MockLLMScript
) -> None:
    nonces = [uuid4().hex, uuid4().hex]
    session = ChatSessionManager.create(user_performing_action=admin_user)
    try:
        for nonce, origin in zip(
            nonces, [MessageOrigin.MOBILE, MessageOrigin.WEBAPP], strict=True
        ):
            response = ChatSessionManager.send_message(
                session.id, f"Hello. {nonce}", admin_user, origin=origin
            )
            assert response.error is None, response.error
    finally:
        ChatSessionManager.delete(session, admin_user)
    # The web turn's history holds the phone turn's question too.
    phone = next(
        request
        for request in mock_llm.requests
        if nonces[0] in request.prompt_text and not request.is_tool_free
    )
    web = _chat_request(mock_llm, nonces[1])
    assert _rich_answers(phone) and _rich_answers(web)
    assert web is not None and set(phone.tools) == set(web.tools)


@pytest.mark.parametrize("origin", [MessageOrigin.WEBAPP, MessageOrigin.MOBILE])
def test_a_resumed_response_keeps_its_rich_answers(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
    origin: MessageOrigin,
) -> None:
    """The model asks a question; the answer resumes the parked response as
    a turn that the server starts, in the same Onyx chat session."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(
            tool_calls=[
                ToolCall(
                    id="ask",
                    name=REQUEST_USER_INPUT_TOOL_NAME,
                    arguments={"questions": [QUESTION]},
                )
            ],
            conditions=RequestConditions(offers=[REQUEST_USER_INPUT_TOOL_NAME]),
        ),
        Reply(text="Done.", conditions=RequestConditions(has_results_for=["ask"])),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    session = ChatSessionManager.create(user_performing_action=admin_user)
    try:
        with httpx2.Client(
            base_url=streaming_api,
            headers=admin_user.headers,
            cookies=admin_user.cookies,
            timeout=60,
        ) as http:
            with http.stream(
                "POST",
                "/chat/send-chat-message",
                json=SendMessageRequest(
                    chat_session_id=session.id,
                    message=f"Ask me. {nonce}",
                    origin=origin,
                ).model_dump(mode="json"),
            ) as asked:
                asked.raise_for_status()
                asked.read()
            [question_id] = [
                packet["obj"]["question_request_id"]
                for packet in _replayed(session.id, admin_user)
                if packet["obj"]["type"] == "tool_question_request"
            ]
            answered = http.post(
                f"/chat/question-requests/{question_id}/answers",
                json={"answers": [{"question_id": "scope", "option_labels": ["Team"]}]},
            )
            answered.raise_for_status()
            continuation = CurrentStreamInfo.model_validate(
                answered.json()["continuation"]
            )
            with http.stream(
                "GET",
                f"/chat/chat-session/{session.id}/resume-stream",
                params={"cursor": 0, "stream_id": continuation.stream_id},
            ) as resumed_stream:
                resumed_stream.raise_for_status()
                resumed_stream.read()
    finally:
        ChatSessionManager.delete(session, admin_user)
    first, resumed = mock_llm.requests_in(nonce)
    assert _rich_answers(first)
    assert _rich_answers(resumed)


def test_a_queued_turn_of_a_web_chat_gets_rich_answers(
    admin_user: DATestUser, mock_llm: MockLLMScript
) -> None:
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(text="Sent."),
        Reply(text="Queued."),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    session = ChatSessionManager.create(user_performing_action=admin_user)
    try:
        sent = ChatSessionManager.send_message(
            session.id, f"Hello. {nonce}", admin_user, origin=MessageOrigin.WEBAPP
        )
        assert sent.error is None, sent.error
        client.post(
            f"{API_SERVER_URL}/chat/chat-session/{session.id}/pending-messages",
            json=PendingChatMessageRequest(
                message="Queued", delivery=MessageDelivery.QUEUE
            ).model_dump(mode="json"),
            headers=admin_user.headers,
        ).raise_for_status()
        mock_llm.wait_for_requests(
            nonce, 2, timeout=60, failure_message="the queued turn did not start"
        )
    finally:
        ChatSessionManager.delete(session, admin_user)
    first, queued = mock_llm.requests_in(nonce)
    assert _rich_answers(first)
    assert _rich_answers(queued)


def test_a_custom_agent_without_any_tools_gets_the_visuals_on_the_web(
    admin_user: DATestUser, mock_llm: MockLLMScript
) -> None:
    """The visuals have no tool row: a web turn of any agent gets them, also
    when the agent and the turn's options select no tools."""
    persona = PersonaManager.create(tool_ids=[], user_performing_action=admin_user)
    nonce = uuid4().hex
    session = ChatSessionManager.create(
        persona_id=persona.id, user_performing_action=admin_user
    )
    try:
        response = ChatSessionManager.send_message(
            session.id,
            f"Hello. {nonce}",
            admin_user,
            origin=MessageOrigin.WEBAPP,
            tool_options=ToolOptions(allowed=[]),
        )
        assert response.error is None, response.error
    finally:
        ChatSessionManager.delete(session, admin_user)
        PersonaManager.delete(persona, user_performing_action=admin_user)
    assert _rich_answers(_chat_request(mock_llm, nonce))
