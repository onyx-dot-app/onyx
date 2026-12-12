"""A message can pick an integration of its agent with `/`. The question
records the pick, and the model gets an `<integration>` message after the
question that names the integration's tool prefixes, on every later turn."""

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from onyx.agents.models import MessageDelivery
from onyx.chat.mention_models import IntegrationMention, RecordedIntegrationMention
from onyx.configs.constants import MessageType
from onyx.db.enums import IntegrationKind
from onyx.integrations.models import ActionSettings
from onyx.server.query_and_chat.models import PendingChatMessageRequest
from onyx.server.query_and_chat.streaming_models import StreamingType
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.integration_rows import link_persona
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.integration import IntegrationManager
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMScript,
    tool_call_reply,
)
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.managers.skill import SkillManager
from tests.integration.common_utils.test_models import DATestPersona, DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    RecordedRequest,
    Reply,
    RequestConditions,
    ToolCall,
)

_PING_SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "Ping", "description": "Ping", "version": "1.0.0"},
    "servers": [{"url": "https://example.com"}],
    "paths": {
        "/ping": {
            "get": {
                "summary": "Ping the service",
                "operationId": "ping",
                "responses": {"200": {"description": "ok"}},
            }
        }
    },
}


def _create_integration(user: DATestUser, name: str) -> int:
    return IntegrationManager.create(
        {
            "for_organization": True,
            "name": name,
            "description": "Ping a service",
            "auth_mode": "none",
            "auth_method": None,
            "config": {
                "shape": "openapi",
                "openapi_document": json.dumps(_PING_SPEC),
            },
        },
        user,
    ).id


@pytest.fixture
def agent_with_integration(
    admin_user: DATestUser,
) -> Iterator[tuple[DATestPersona, int, str]]:
    name = f"ping-{uuid4().hex[:8]}"
    integration_id = _create_integration(admin_user, name)
    persona = PersonaManager.create(user_performing_action=admin_user)
    link_persona(persona.id, integration_id, ActionSettings())
    yield persona, integration_id, name
    PersonaManager.delete(persona, user_performing_action=admin_user)
    IntegrationManager.delete(integration_id, admin_user).raise_for_status()


def _expected_message(integration_id: int, name: str) -> str:
    return (
        f"<integration>\n<name>{name}</name>\n"
        "The user picked this integration for the message above. Use its "
        "tools for this request. Their names, or their code mode namespaces, "
        f"start with `app__{integration_id}__` or `custom__{integration_id}__`."
        "\n</integration>"
    )


def _text_after(request: RecordedRequest, question: str) -> str:
    user_texts = [m.content for m in request.messages if m.role == "user"]
    return user_texts[user_texts.index(question) + 1]


def test_picked_integration_follows_its_question_on_every_turn(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    agent_with_integration: tuple[DATestPersona, int, str],
) -> None:
    persona, integration_id, name = agent_with_integration
    question = f"Use /{name} to check the service."
    chat_session = ChatSessionManager.create(
        persona_id=persona.id, user_performing_action=admin_user
    )
    mock_llm.conversation("chat", Reply(text="First."), Reply(text="Second."))

    response = ChatSessionManager.send_message(
        chat_session_id=chat_session.id,
        message=question,
        user_performing_action=admin_user,
        mentions=[
            IntegrationMention(integration_id=integration_id),
            # Not an integration of the agent: left out.
            IntegrationMention(integration_id=integration_id + 100_000),
        ],
    )
    assert response.error is None, f"Unexpected stream error: {response.error}"
    assert response.mentions == [
        RecordedIntegrationMention(
            integration_id=integration_id, name=name, kind=IntegrationKind.API
        )
    ]

    ChatSessionManager.send_message(
        chat_session_id=chat_session.id,
        message="Thanks.",
        user_performing_action=admin_user,
    )
    first, second = mock_llm.requests_in("chat")
    expected = _expected_message(integration_id, name)
    assert _text_after(first, question) == expected
    assert _text_after(second, question) == expected

    (question_row, _) = [
        message
        for message in ChatSessionManager.get_chat_history(chat_session, admin_user)
        if message.message_type == MessageType.USER
    ]
    assert [mention.type for mention in question_row.mentions] == ["integration"]


def test_send_into_a_running_response_picks_only_the_agents_integrations(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    agent_with_integration: tuple[DATestPersona, int, str],
) -> None:
    persona, integration_id, name = agent_with_integration
    # An integration the user can use, but not one of this agent's.
    other_id = _create_integration(admin_user, f"other-{uuid4().hex[:8]}")
    # A custom skill gives the turn the skills tools, so its first step can
    # call one and pause there while the send arrives.
    skill = SkillManager.create_custom(admin_user)
    sent = f"Also use /{name}."
    gate = f"running-{uuid4().hex}"
    paused = tool_call_reply(ToolCall(id="call_list", name="skills_list"))
    paused.text = "Checking."
    paused.pause_after_first_chunk = gate
    mock_llm.conversation(
        "chat",
        paused,
        Reply(
            text="Answer.",
            conditions=RequestConditions(has_results_for=["call_list"]),
        ),
    )
    chat_session = ChatSessionManager.create(
        persona_id=persona.id, user_performing_action=admin_user
    )
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            try:
                held = executor.submit(
                    ChatSessionManager.send_message,
                    chat_session.id,
                    "Start.",
                    admin_user,
                )
                mock_llm.wait_for_requests(
                    "chat",
                    1,
                    timeout=60,
                    failure_message="The response did not start",
                )
                client.post(
                    f"{API_SERVER_URL}/chat/chat-session/{chat_session.id}/pending-messages",
                    json=PendingChatMessageRequest(
                        message=sent,
                        delivery=MessageDelivery.SEND,
                        mentions=[
                            IntegrationMention(integration_id=other_id),
                            IntegrationMention(integration_id=integration_id),
                        ],
                    ).model_dump(mode="json"),
                    headers=admin_user.headers,
                ).raise_for_status()
            finally:
                mock_llm.release_gate(gate)
            response = held.result(timeout=120)
    finally:
        SkillManager.delete_custom(skill, admin_user)
        IntegrationManager.delete(other_id, admin_user).raise_for_status()

    assert response.error is None, f"Unexpected stream error: {response.error}"
    (accepted,) = [
        packet["obj"]
        for packet in response.packets
        if packet["obj"]["type"] == StreamingType.USER_MESSAGE.value
    ]
    assert accepted["mentions"] == [
        {
            "type": "integration",
            "integration_id": integration_id,
            "name": name,
            "kind": "api",
        }
    ]
    _, next_step = mock_llm.requests_in("chat")
    assert _text_after(next_step, sent) == _expected_message(integration_id, name)
