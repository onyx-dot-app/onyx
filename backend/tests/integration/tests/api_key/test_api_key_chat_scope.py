"""An API key's agent allowlist and chat history setting.

A website widget puts its key in public HTML, so every visitor is the key's
service account. A restricted key chats only with its agents, and its turns
get the agent's search tool and nothing else. A key without chat history
cannot list or search its chats, but it still reads a chat by its ID, as the
widget does after a page reload.
"""

import re
from uuid import UUID

import pytest

from onyx.configs.chat_configs import CODE_MODE_ENABLED
from onyx.configs.constants import DocumentSource
from onyx.llm.override_models import LLMOverride
from onyx.server.api_key.models import APIKeyArgs
from onyx.server.query_and_chat.models import (
    ChatSessionCreationRequest,
    SendMessageRequest,
)
from onyx.tools.constants import OPEN_URL_TOOL_ID, SEARCH_TOOL_ID
from onyx.tools.tool_implementations.code_mode.shapes import (
    RUN_TOOL_NAMES,
    WAIT_TOOL_NAMES,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.api_key import APIKeyManager
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.managers.tool import ToolManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import (
    DATestAPIKey,
    DATestPersona,
    DATestUser,
    StreamedResponse,
)
from tests.integration.mock_services.mock_llm_server.models import Reply

_SEARCH_TOOL_NAME = "internal_search"


def _create_session(api_key: DATestAPIKey, persona_id: int) -> int:
    """The status of a create-chat-session call for `persona_id`."""
    response = client.post(
        f"{API_SERVER_URL}/chat/create-chat-session",
        json=ChatSessionCreationRequest(persona_id=persona_id).model_dump(),
        headers=api_key.headers,
    )
    return response.status_code


def _session_id(api_key: DATestAPIKey, persona_id: int) -> UUID:
    response = client.post(
        f"{API_SERVER_URL}/chat/create-chat-session",
        json=ChatSessionCreationRequest(persona_id=persona_id).model_dump(),
        headers=api_key.headers,
    )
    response.raise_for_status()
    return UUID(response.json()["chat_session_id"])


def _send(api_key: DATestAPIKey, request: SendMessageRequest) -> StreamedResponse:
    with client.stream(
        "POST",
        f"{API_SERVER_URL}/chat/send-chat-message",
        json=request.model_dump(mode="json"),
        headers=api_key.headers,
    ) as response:
        if response.status_code != 200:
            response.read()
            raise AssertionError(f"{response.status_code}: {response.text}")
        return ChatSessionManager.analyze_response(response)


def _tool_id(admin_user: DATestUser, in_code_tool_id: str) -> int:
    for tool in ToolManager.list_tools(user_performing_action=admin_user):
        if tool.in_code_tool_id == in_code_tool_id:
            return tool.id
    raise AssertionError(f"{in_code_tool_id} must exist for this test")


def _agent(admin_user: DATestUser, *tool_ids: int) -> DATestPersona:
    return PersonaManager.create(
        user_performing_action=admin_user, tool_ids=list(tool_ids)
    )


def test_restricted_key_chats_only_with_its_agents(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    allowed = _agent(admin_user)
    other = _agent(admin_user)
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[allowed.id],
    )

    assert _create_session(api_key, allowed.id) == 200
    assert _create_session(api_key, other.id) == 403
    # The default agent is refused too: it is not on the list.
    assert _create_session(api_key, 0) == 403

    # A new session that the message itself creates is checked as well.
    refused = _send(
        api_key,
        SendMessageRequest(
            message="hello",
            chat_session_info=ChatSessionCreationRequest(persona_id=other.id),
        ),
    )
    assert refused.error is not None
    assert "cannot use agent" in refused.error.error


def test_restriction_applies_to_sessions_made_before_it(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    mock_llm.conversation("chat", Reply(text="hi", required=False))
    allowed = _agent(admin_user)
    other = _agent(admin_user)
    api_key = APIKeyManager.create(user_performing_action=admin_user, group_ids=[])
    session_id = _session_id(api_key, other.id)

    APIKeyManager.update(
        api_key,
        admin_user,
        APIKeyArgs(
            name=api_key.api_key_name,
            restrict_personas=True,
            allowed_persona_ids=[allowed.id],
        ),
    )

    refused = _send(
        api_key, SendMessageRequest(message="hello", chat_session_id=session_id)
    )
    assert refused.error is not None
    assert "cannot use agent" in refused.error.error


def test_update_without_the_settings_keeps_them(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    allowed = _agent(admin_user)
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[allowed.id],
        can_read_chat_history=False,
    )

    # A client that does not know the settings, such as an older Terraform
    # provider, renames the key.
    updated = APIKeyManager.update(
        api_key, admin_user, APIKeyArgs(name="renamed", group_ids=[])
    )

    assert updated.restrict_personas
    assert updated.allowed_persona_ids == [allowed.id]
    assert not updated.can_read_chat_history


def test_restricted_key_reaches_only_the_chat_routes(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    allowed = _agent(admin_user)
    admin_group = UserGroupManager.get_default(
        user_performing_action=admin_user, name="Admin"
    )
    # Even a key in the Admin group gets only the chat routes once restricted.
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[admin_group.id],
        allowed_persona_ids=[allowed.id],
    )

    assert _create_session(api_key, allowed.id) == 200
    assert (
        client.get(
            f"{API_SERVER_URL}/admin/api-key", headers=api_key.headers
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"{API_SERVER_URL}/search",
            json={"search_query": "hello", "persona_id": allowed.id},
            headers=api_key.headers,
        ).status_code
        == 403
    )


def _search_agent(admin_user: DATestUser, *more_tool_ids: int) -> DATestPersona:
    """An agent with the search tool. The tool is offered only when a
    connector exists, so this makes one."""
    CCPairManager.create_from_scratch(
        source=DocumentSource.INGESTION_API, user_performing_action=admin_user
    )
    return _agent(admin_user, _tool_id(admin_user, SEARCH_TOOL_ID), *more_tool_ids)


def test_restricted_key_turn_offers_only_the_search_tool(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    mock_llm.conversation("chat", Reply(text="hi"))
    agent = _search_agent(admin_user, _tool_id(admin_user, OPEN_URL_TOOL_ID))
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[agent.id],
    )
    session_id = _session_id(api_key, agent.id)

    response = _send(
        api_key, SendMessageRequest(message="hello", chat_session_id=session_id)
    )

    assert response.error is None
    [request] = mock_llm.requests_in("chat")
    if not CODE_MODE_ENABLED:
        assert set(request.tools) == {_SEARCH_TOOL_NAME}
        return
    # In code mode, a program calls the tools; `class tools` in the run
    # tool's description lists them.
    assert set(request.tools) <= RUN_TOOL_NAMES | WAIT_TOOL_NAMES
    [run_tool] = [
        tool["function"]
        for tool in request.body["tools"]
        if tool["function"]["name"] in RUN_TOOL_NAMES
    ]
    tool_functions = run_tool["description"].split("class tools:", 1)[1]
    assert set(re.findall(r"async def (\w+)\(", tool_functions)) == {_SEARCH_TOOL_NAME}


def test_restricted_key_cannot_override_the_model(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    mock_llm.conversation("chat", Reply(text="hi", required=False))
    agent = _agent(admin_user)
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[agent.id],
    )
    session_id = _session_id(api_key, agent.id)

    refused = _send(
        api_key,
        SendMessageRequest(
            message="hello",
            chat_session_id=session_id,
            llm_override=LLMOverride(model_version="any-model"),
        ),
    )
    assert refused.error is not None
    assert "model override" in refused.error.error


@pytest.mark.parametrize("restricted", [False, True])
def test_key_without_chat_history_reads_chats_only_by_id(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    restricted: bool,
) -> None:
    mock_llm.conversation("chat", Reply(text="hi"))
    # A restricted turn with no tools at all would skip the tool-using reply.
    agent = _search_agent(admin_user)
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[agent.id] if restricted else None,
        can_read_chat_history=False,
    )
    session_id = _session_id(api_key, agent.id)
    response = _send(
        api_key, SendMessageRequest(message="hello", chat_session_id=session_id)
    )
    assert response.error is None

    assert (
        client.get(
            f"{API_SERVER_URL}/chat/get-user-chat-sessions", headers=api_key.headers
        ).status_code
        == 403
    )
    assert (
        client.get(f"{API_SERVER_URL}/chat/search", headers=api_key.headers).status_code
        == 403
    )
    # The widget reloads its chat by the ID that it kept.
    assert (
        client.get(
            f"{API_SERVER_URL}/chat/get-chat-session/{session_id}",
            headers=api_key.headers,
        ).status_code
        == 200
    )
    # The turn could not read earlier chats or memories.
    [request] = mock_llm.requests_in("chat")
    assert "personal_context_search" not in request.tools
    assert not any(tool.startswith("memory") for tool in request.tools)


def test_new_key_keeps_its_chat_history(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    api_key = APIKeyManager.create(user_performing_action=admin_user, group_ids=[])
    _session_id(api_key, _agent(admin_user).id)

    response = client.get(
        f"{API_SERVER_URL}/chat/get-user-chat-sessions", headers=api_key.headers
    )

    response.raise_for_status()
    assert len(response.json()["sessions"]) == 1


def test_restriction_needs_at_least_one_agent(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    created = client.post(
        f"{API_SERVER_URL}/admin/api-key",
        json=APIKeyArgs(
            name="no-agents",
            group_ids=[],
            restrict_personas=True,
            allowed_persona_ids=[],
        ).model_dump(),
        headers=admin_user.headers,
    )
    assert created.status_code == 400

    api_key = APIKeyManager.create(user_performing_action=admin_user, group_ids=[])
    # Turning the restriction on without a list keeps the empty list.
    updated = client.patch(
        f"{API_SERVER_URL}/admin/api-key/{api_key.api_key_id}",
        json=APIKeyArgs(name=api_key.api_key_name, restrict_personas=True).model_dump(),
        headers=admin_user.headers,
    )
    assert updated.status_code == 400
    assert _create_session(api_key, _agent(admin_user).id) == 200
