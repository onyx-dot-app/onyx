"""A message can pick an integration of its agent with `/`. The question
records the pick, and the model gets an `<integration>` message after the
question that names the integration's tool prefixes, on every later turn."""

import json
from collections.abc import Iterator
from uuid import uuid4

import pytest

from onyx.chat.mention_models import IntegrationMention, RecordedIntegrationMention
from onyx.configs.constants import MessageType
from onyx.db.enums import IntegrationKind
from tests.integration.common_utils.integration_rows import link_persona
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.integration import IntegrationManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.test_models import DATestPersona, DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    RecordedRequest,
    Reply,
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


@pytest.fixture
def agent_with_integration(
    admin_user: DATestUser,
) -> Iterator[tuple[DATestPersona, int, str]]:
    name = f"ping-{uuid4().hex[:8]}"
    integration_id = IntegrationManager.create(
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
        admin_user,
    ).id
    persona = PersonaManager.create(user_performing_action=admin_user)
    link_persona(persona.id, integration_id, {})
    yield persona, integration_id, name
    PersonaManager.delete(persona, user_performing_action=admin_user)
    IntegrationManager.delete(integration_id, admin_user).raise_for_status()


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
    expected = (
        f"<integration>\n<name>{name}</name>\n"
        "The user picked this integration for the message above. Use its "
        "tools for this request. Their names, or their code mode namespaces, "
        f"start with `app__{integration_id}__` or `custom__{integration_id}__`."
        "\n</integration>"
    )
    assert _text_after(first, question) == expected
    assert _text_after(second, question) == expected

    (question_row, _) = [
        message
        for message in ChatSessionManager.get_chat_history(chat_session, admin_user)
        if message.message_type == MessageType.USER
    ]
    assert [mention.type for mention in question_row.mentions] == ["integration"]
