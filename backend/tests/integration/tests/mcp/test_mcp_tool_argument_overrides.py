"""An agent's tool argument overrides: the model does not see an overridden
argument, and the agent's value replaces the model's. A value can read a
header of the chat request; a turn without that header fails the call, and
a turn after an approval uses the value that the chat saved."""

import json
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import httpx
import pytest

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationActionPolicyValue, LinkValue
from onyx.db.models import ChatSession
from onyx.integrations.models import ActionSettings, PersonaIntegrationLink
from onyx.server.features.persona.models import PersonaUpsertRequest
from onyx.tools.models import IntegrationEntry, ToolOptions
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.integration_rows import (
    action_ids,
    set_admin_policies,
)
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.test_models import DATestChatSession, DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    RecordedRequest,
    Reply,
    RequestConditions,
    ToolCall,
)
from tests.integration.tests.mcp.conftest import ConnectedMCPServer

CALL_ID = "call_override"
VISITOR_HEADER = "X-Visitor-Id"


# Makes the admin's chat whose agent has the server's `hello` and
# `get_ticket` tools with the given argument overrides, by action key.
NewChat = Callable[[dict[str, dict[str, str]]], UUID]


def _create_agent(
    admin_user: DATestUser,
    integration_id: int,
    overrides: dict[str, dict[str, str]],
) -> httpx.Response:
    """Save an agent with the overrides (by action key), as the agent editor
    does."""
    ids = action_ids(integration_id)
    name = f"test-persona-{uuid4()}"
    body = PersonaUpsertRequest(
        name=name,
        description=name,
        system_prompt=name,
        task_prompt="",
        datetime_aware=False,
        is_public=True,
        document_set_ids=[],
        tool_ids=[],
        users=[],
        groups=[],
        label_ids=[],
        user_file_ids=[],
        integrations=[
            PersonaIntegrationLink(
                integration_id=integration_id,
                action_settings=ActionSettings(
                    default=LinkValue.BLOCKED,
                    actions={
                        ids["hello"]: LinkValue.INHERIT,
                        ids["get_ticket"]: LinkValue.INHERIT,
                    },
                ),
            )
        ],
    ).model_dump(mode="json")
    # Raw, so a template that the model would reject reaches the server.
    body["integrations"][0]["action_settings"]["argument_overrides"] = {
        ids[key]: arguments for key, arguments in overrides.items()
    }
    return client.post(
        f"{API_SERVER_URL}/persona",
        json=body,
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )


@pytest.fixture
def created_agents(admin_user: DATestUser) -> Generator[list[int], None, None]:
    """Teardown deletes the agents whose ids the test adds."""
    persona_ids: list[int] = []
    try:
        yield persona_ids
    finally:
        for persona_id in persona_ids:
            client.delete(
                f"{API_SERVER_URL}/persona/{persona_id}",
                headers=admin_user.headers,
                cookies=admin_user.cookies,
            )


@pytest.fixture
def new_chat(
    connected_mcp_server: ConnectedMCPServer,
    admin_user: DATestUser,
    created_agents: list[int],
) -> Generator[NewChat, None, None]:
    """Teardown deletes the chats; `created_agents` deletes their agents."""
    chats: list[DATestChatSession] = []

    def create(overrides: dict[str, dict[str, str]]) -> UUID:
        response = _create_agent(
            admin_user, connected_mcp_server.integration_id, overrides
        )
        response.raise_for_status()
        persona_id = response.json()["id"]
        created_agents.append(persona_id)
        chat = ChatSessionManager.create(
            persona_id=persona_id, user_performing_action=admin_user
        )
        chats.append(chat)
        return chat.id

    try:
        yield create
    finally:
        for chat in chats:
            ChatSessionManager.delete(chat, admin_user)


def _allow(server: ConnectedMCPServer, policy: IntegrationActionPolicyValue) -> None:
    set_admin_policies(server.integration_id, {"hello": policy, "get_ticket": policy})


def _with_header(user: DATestUser, value: str) -> DATestUser:
    return user.model_copy(update={"headers": {**user.headers, VISITOR_HEADER: value}})


def _offered_tool(request: RecordedRequest, tool_name: str) -> dict:
    [tool] = [
        tool
        for tool in request.body.get("tools", [])
        if tool.get("function", {}).get("name") == tool_name
    ]
    return tool["function"]


def _offered_parameters(request: RecordedRequest, tool_name: str) -> dict:
    return _offered_tool(request, tool_name)["parameters"]


def _hello_call(server: ConnectedMCPServer, name: str) -> ToolCall:
    return ToolCall(
        id=CALL_ID, name=server.callable_name("hello"), arguments={"name": name}
    )


def _script(mock_llm: MockLLMScript, call: ToolCall) -> None:
    mock_llm.conversation(
        "chat",
        Reply(tool_calls=[call], conditions=RequestConditions(offers=[call.name])),
        Reply(text="Done.", conditions=RequestConditions(has_results_for=[CALL_ID])),
    )


def test_an_overridden_argument_is_hidden_and_takes_the_header_value(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)
    hello = _hello_call(connected_mcp_server, "someone-else")
    _script(mock_llm, hello)
    visitor = uuid4().hex
    chat_session_id = new_chat(
        {"hello": {"name": f"visitor {{{{header.{VISITOR_HEADER}}}}}"}}
    )

    response = ChatSessionManager.send_message(
        chat_session_id=chat_session_id,
        message="Say hello.",
        user_performing_action=_with_header(admin_user, visitor),
    )

    assert response.error is None
    first, second = mock_llm.requests_in("chat")
    parameters = _offered_parameters(first, hello.name)
    assert "name" not in parameters.get("properties", {})
    assert "name" not in parameters.get("required", [])
    # The description names the preset argument, never its value.
    description = _offered_tool(first, hello.name)["description"]
    assert "set by the agent's configuration" in description
    assert "name" in description and visitor not in json.dumps(first.body)
    tool_result = second.tool_result(CALL_ID)
    assert tool_result is not None
    assert f"Hello, visitor {visitor}!" in tool_result
    assert "someone-else" not in tool_result
    # The chat keeps only the header that the overrides read.
    with get_session_with_current_tenant() as db_session:
        saved = db_session.get_one(ChatSession, chat_session_id).tool_argument_headers
    assert saved == {VISITOR_HEADER.lower(): visitor}


def test_a_call_without_the_header_fails(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)
    hello = _hello_call(connected_mcp_server, "someone-else")
    _script(mock_llm, hello)

    response = ChatSessionManager.send_message(
        chat_session_id=new_chat(
            {"hello": {"name": f"{{{{header.{VISITOR_HEADER}}}}}"}}
        ),
        message="Say hello.",
        user_performing_action=admin_user,
    )

    assert response.error is None
    tool_result = mock_llm.requests_in("chat")[-1].tool_result(CALL_ID)
    assert tool_result is not None
    assert VISITOR_HEADER.lower() in tool_result
    assert "Hello" not in tool_result


def test_tool_options_keep_the_overrides(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """Tool options that pick the action do not give its argument back to
    the model."""
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)
    hello = _hello_call(connected_mcp_server, "someone-else")
    _script(mock_llm, hello)

    response = ChatSessionManager.send_message(
        chat_session_id=new_chat({"hello": {"name": "fixed"}}),
        message="Say hello.",
        user_performing_action=admin_user,
        tool_options=ToolOptions(
            allowed=[
                IntegrationEntry(
                    integration_id=connected_mcp_server.integration_id,
                    action_ids=[
                        action_ids(connected_mcp_server.integration_id)["hello"]
                    ],
                )
            ]
        ),
    )

    assert response.error is None
    first, second = mock_llm.requests_in("chat")
    assert "name" not in _offered_parameters(first, hello.name).get("properties", {})
    tool_result = second.tool_result(CALL_ID)
    assert tool_result is not None and "Hello, fixed!" in tool_result


def test_a_literal_value_takes_the_argument_type(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """`ticket_id` is an integer, so the text "42" is sent as 42."""
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)
    call = ToolCall(
        id=CALL_ID,
        name=connected_mcp_server.callable_name("get_ticket"),
        arguments={"ticket_id": 7},
    )
    _script(mock_llm, call)

    response = ChatSessionManager.send_message(
        chat_session_id=new_chat({"get_ticket": {"ticket_id": "42"}}),
        message="Get the ticket.",
        user_performing_action=admin_user,
    )

    assert response.error is None
    tool_result = mock_llm.requests_in("chat")[-1].tool_result(CALL_ID)
    assert tool_result is not None
    assert '"id": 42' in tool_result or '"id":42' in tool_result


def test_a_call_after_an_approval_uses_the_saved_header_value(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """The decision request sends no header: the continuation reads the
    value that the chat saved from the message's request."""
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ASK)
    hello = _hello_call(connected_mcp_server, "someone-else")
    _script(mock_llm, hello)
    visitor = uuid4().hex

    response = ChatSessionManager.send_message(
        chat_session_id=new_chat(
            {"hello": {"name": f"{{{{header.{VISITOR_HEADER}}}}}"}}
        ),
        message="Say hello.",
        user_performing_action=_with_header(admin_user, visitor),
    )

    [approval_id] = [
        packet["obj"]["approval_id"]
        for packet in response.packets
        if packet["obj"]["type"] == "tool_approval_request"
    ]
    decision = client.post(
        f"{API_SERVER_URL}/chat/approvals/{approval_id}/decision",
        json={"decision": "approve_once"},
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    decision.raise_for_status()
    mock_llm.wait_for_requests(
        "chat",
        2,
        timeout=30,
        failure_message="The approved call did not continue",
    )
    tool_result = mock_llm.requests_in("chat")[-1].tool_result(CALL_ID)
    assert tool_result is not None
    assert f"Hello, {visitor}!" in tool_result


def test_an_unsupported_placeholder_is_rejected(
    connected_mcp_server: ConnectedMCPServer,
    admin_user: DATestUser,
    created_agents: list[int],
) -> None:
    """Only header placeholders are supported; `{{user.email}}` would
    otherwise reach the tool as literal text."""
    response = _create_agent(
        admin_user,
        connected_mcp_server.integration_id,
        {"hello": {"name": "{{user.email}}"}},
    )
    if response.is_success:
        created_agents.append(response.json()["id"])

    assert response.status_code == 422, response.text


def test_each_queued_message_uses_the_headers_that_queued_it(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """Two messages queued with different header values run with their own
    values, not the last values that the chat saved."""
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)
    gate = uuid4().hex
    first, second = f"first {gate}", f"second {gate}"
    hello_a = ToolCall(
        id="call_a", name=connected_mcp_server.callable_name("hello"), arguments={}
    )
    hello_b = ToolCall(
        id="call_b", name=connected_mcp_server.callable_name("hello"), arguments={}
    )
    mock_llm.conversation(
        "chat",
        Reply(text="Working.", pause_after_first_chunk=gate),
        Reply(
            tool_calls=[hello_a], conditions=RequestConditions(prompt_contains=[first])
        ),
        Reply(text="A done.", conditions=RequestConditions(has_results_for=["call_a"])),
        Reply(
            tool_calls=[hello_b], conditions=RequestConditions(prompt_contains=[second])
        ),
        Reply(text="B done.", conditions=RequestConditions(has_results_for=["call_b"])),
    )
    chat_session_id = new_chat({"hello": {"name": f"{{{{header.{VISITOR_HEADER}}}}}"}})

    def queue(message: str, visitor: str) -> None:
        user = _with_header(admin_user, visitor)
        client.post(
            f"{API_SERVER_URL}/chat/chat-session/{chat_session_id}/pending-messages",
            json={"message": message, "delivery": "queue"},
            headers=user.headers,
            cookies=user.cookies,
        ).raise_for_status()

    with ThreadPoolExecutor(max_workers=1) as executor:
        try:
            held = executor.submit(
                ChatSessionManager.send_message,
                chat_session_id,
                "Start.",
                _with_header(admin_user, "visitor-0"),
            )
            mock_llm.wait_for_requests(
                "chat", 1, timeout=30, failure_message="The first turn did not start"
            )
            queue(first, "visitor-a")
            queue(second, "visitor-b")
        finally:
            mock_llm.release_gate(gate)
        held.result(timeout=60)
    mock_llm.wait_for_requests(
        "chat", 5, timeout=60, failure_message="The queued turns did not finish"
    )
    requests = mock_llm.requests_in("chat")
    result_a = next(
        r.tool_result("call_a") for r in requests if r.tool_result("call_a")
    )
    result_b = next(
        r.tool_result("call_b") for r in requests if r.tool_result("call_b")
    )
    assert result_a is not None and "Hello, visitor-a!" in result_a
    assert result_b is not None and "Hello, visitor-b!" in result_b
