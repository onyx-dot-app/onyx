"""Rich answers through the real server: which turns get the Mermaid line and
the answer card guidance in their prompt."""

from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlalchemy import update

from onyx.agents.models import MessageDelivery
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ChatSession
from onyx.prompts.chat_prompts import DIAGRAM_GUIDANCE, answer_card_guidance
from onyx.server.query_and_chat.models import (
    CurrentStreamInfo,
    MessageOrigin,
    PendingChatMessageRequest,
    SendMessageRequest,
)
from onyx.tools.constants import REQUEST_USER_INPUT_TOOL_NAME
from onyx.tools.models import ToolOptions
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    RecordedRequest,
    Reply,
    RequestConditions,
    ToolCall,
)

DIAGRAM_LINE = DIAGRAM_GUIDANCE.strip()
CARDS = answer_card_guidance().strip()
QUESTION = {
    "id": "scope",
    "header": "Scope",
    "question": "Who should get the email?",
    "options": [
        {"label": "Team", "description": "Only the team."},
        {"label": "Company", "description": "Everyone."},
    ],
}


def _replayed(session_id: UUID, user: DATestUser) -> list[dict[str, Any]]:
    response = client.get(
        f"{API_SERVER_URL}/chat/get-chat-session/{session_id}",
        headers=user.headers,
        cookies=user.cookies,
    )
    response.raise_for_status()
    return [packet for turn in response.json()["packets"] for packet in turn]


def _chat_request(mock_llm: MockLLMScript, nonce: str) -> RecordedRequest | None:
    chat = [
        request
        for request in mock_llm.requests
        if nonce in request.prompt_text and not request.is_tool_free
    ]
    return chat[-1] if chat else None


def _rich_answers(request: RecordedRequest | None) -> bool:
    """The turn's prompt has the Mermaid line and the card guidance, or it has
    neither."""
    assert request is not None
    cards = CARDS in request.prompt_text
    assert cards == (DIAGRAM_LINE in request.prompt_text)
    return cards


# Rich answers belong to an Onyx chat session, whichever Onyx client sends
# the turn; a raw API request sends no origin (UNSET). Turns of another
# surface get neither the Mermaid line nor the card guidance.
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
def test_onyx_chat_sessions_get_rich_answers(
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


def test_a_custom_agent_without_any_tools_gets_rich_answers(
    admin_user: DATestUser, mock_llm: MockLLMScript
) -> None:
    """A web turn of any agent gets them, also when the agent and the turn's
    options select no tools."""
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
