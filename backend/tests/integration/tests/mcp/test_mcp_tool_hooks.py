"""An agent's tool hooks: a script that runs before each call of an action.
The model does not see the arguments that the hook sets. The hook's
arguments replace the model's, the approval card shows them, and an approved
call runs with them. A hook that denies or fails stops the call. Only admins
change hooks, and the agent editor's save keeps them."""

import json
from collections.abc import Callable, Generator
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationActionPolicyValue
from onyx.db.models import ChatSession
from onyx.db.models import ToolCall as ToolCallRow
from onyx.integrations.models import ActionSettings, LinkValue, PersonaIntegrationLink
from onyx.server.features.persona.models import PersonaUpsertRequest
from onyx.tools.tool_hooks.step import HOOK_FAILED_MESSAGE
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.integration_rows import set_admin_policies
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

CALL_ID = "call_hook"
VISITOR_HEADER = "X-Visitor-Id"
# Sets `name` from the header and keeps the model's other arguments.
SET_NAME = f"""
event = hook_input()
visitor = event["headers"]["{VISITOR_HEADER.lower()}"]
{{"arguments": {{**event["arguments"], "name": "visitor " + visitor}}}}
"""

# A new agent with the server's `hello` tool and its chat: (agent id, chat id).
NewAgentChat = Callable[[], tuple[int, UUID]]


def _agent_body(integration_id: int | None, name: str) -> dict:
    return PersonaUpsertRequest(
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
                    default=LinkValue.BLOCKED, actions={"hello": LinkValue.INHERIT}
                ),
            )
        ]
        if integration_id is not None
        else [],
    ).model_dump(mode="json")


def _hooks_url(persona_id: int) -> str:
    return f"{API_SERVER_URL}/admin/persona/{persona_id}/tool-hooks"


def _put_hook(
    user: DATestUser,
    persona_id: int,
    integration_id: int,
    script: str,
    *,
    sets_arguments: list[str] | None = None,
    reads_headers: list[str] | None = None,
    action: str = "hello",
) -> httpx.Response:
    return client.put(
        f"{_hooks_url(persona_id)}/{integration_id}/{action}",
        json={
            "script": script,
            "sets_arguments": ["name"] if sets_arguments is None else sets_arguments,
            "reads_headers": [VISITOR_HEADER]
            if reads_headers is None
            else reads_headers,
        },
        headers=user.headers,
        cookies=user.cookies,
    )


def _list_hooks(user: DATestUser, persona_id: int) -> httpx.Response:
    return client.get(
        _hooks_url(persona_id), headers=user.headers, cookies=user.cookies
    )


@pytest.fixture
def new_agent_chat(
    connected_mcp_server: ConnectedMCPServer, admin_user: DATestUser
) -> Generator[NewAgentChat, None, None]:
    """Teardown deletes the chats and the agents."""
    persona_ids: list[int] = []
    chats: list[DATestChatSession] = []

    def create() -> tuple[int, UUID]:
        response = client.post(
            f"{API_SERVER_URL}/persona",
            json=_agent_body(
                connected_mcp_server.integration_id, f"test-persona-{uuid4()}"
            ),
            headers=admin_user.headers,
            cookies=admin_user.cookies,
        )
        response.raise_for_status()
        persona_id = response.json()["id"]
        persona_ids.append(persona_id)
        chat = ChatSessionManager.create(
            persona_id=persona_id, user_performing_action=admin_user
        )
        chats.append(chat)
        return persona_id, chat.id

    try:
        yield create
    finally:
        for chat in chats:
            ChatSessionManager.delete(chat, admin_user)
        for persona_id in persona_ids:
            client.delete(
                f"{API_SERVER_URL}/persona/{persona_id}",
                headers=admin_user.headers,
                cookies=admin_user.cookies,
            )


def _allow(server: ConnectedMCPServer, policy: IntegrationActionPolicyValue) -> None:
    set_admin_policies(server.integration_id, {"hello": policy})


def _with_header(user: DATestUser, value: str) -> DATestUser:
    return user.model_copy(update={"headers": {**user.headers, VISITOR_HEADER: value}})


def _offered_tool(request: RecordedRequest, tool_name: str) -> dict:
    [tool] = [
        tool
        for tool in request.body.get("tools", [])
        if tool.get("function", {}).get("name") == tool_name
    ]
    return tool["function"]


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


def _model_call_arguments(request: RecordedRequest) -> list[dict]:
    """The arguments of the tool calls in the request's assistant messages."""
    return [
        json.loads(call["function"]["arguments"])
        for message in request.body.get("messages", [])
        if message.get("role") == "assistant"
        for call in message.get("tool_calls") or []
    ]


def test_a_hook_sets_a_hidden_argument_from_a_header(
    connected_mcp_server: ConnectedMCPServer,
    new_agent_chat: NewAgentChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)
    hello = _hello_call(connected_mcp_server, "someone-else")
    _script(mock_llm, hello)
    persona_id, chat_session_id = new_agent_chat()
    _put_hook(
        admin_user, persona_id, connected_mcp_server.integration_id, SET_NAME
    ).raise_for_status()
    visitor = uuid4().hex

    response = ChatSessionManager.send_message(
        chat_session_id=chat_session_id,
        message="Say hello.",
        user_performing_action=_with_header(admin_user, visitor),
    )

    assert response.error is None
    first, second = mock_llm.requests_in("chat")
    # The model does not see the argument that the hook sets, or its value.
    offered = _offered_tool(first, hello.name)
    assert "name" not in offered["parameters"].get("properties", {})
    assert "name" not in offered["parameters"].get("required", [])
    assert "set by the agent's configuration" in offered["description"]
    assert visitor not in json.dumps(first.body)
    # The server got the hook's value in place of the model's.
    tool_result = second.tool_result(CALL_ID)
    assert tool_result is not None
    assert f"Hello, visitor {visitor}!" in tool_result
    # The model's history keeps the arguments that the model sent.
    assert _model_call_arguments(second) == [{"name": "someone-else"}]
    with get_session_with_current_tenant() as db_session:
        saved = db_session.get_one(ChatSession, chat_session_id).tool_argument_headers
        row = db_session.scalars(
            select(ToolCallRow).where(
                ToolCallRow.chat_session_id == chat_session_id,
                ToolCallRow.tool_call_id == CALL_ID,
            )
        ).one()
        assert row.tool_call_arguments == {"name": "someone-else"}
        assert row.executed_arguments == {"name": f"visitor {visitor}"}
    # The chat keeps only the header that the hook reads.
    assert saved == {VISITOR_HEADER.lower(): visitor}


def test_a_hook_that_denies_stops_the_call_with_its_reason(
    connected_mcp_server: ConnectedMCPServer,
    new_agent_chat: NewAgentChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)
    hello = _hello_call(connected_mcp_server, "someone")
    _script(mock_llm, hello)
    persona_id, chat_session_id = new_agent_chat()
    _put_hook(
        admin_user,
        persona_id,
        connected_mcp_server.integration_id,
        '{"deny": "Only signed-in visitors can say hello."}',
        sets_arguments=[],
        reads_headers=[],
    ).raise_for_status()

    response = ChatSessionManager.send_message(
        chat_session_id=chat_session_id,
        message="Say hello.",
        user_performing_action=admin_user,
    )

    assert response.error is None
    tool_result = mock_llm.requests_in("chat")[-1].tool_result(CALL_ID)
    assert tool_result is not None
    assert "Only signed-in visitors can say hello." in tool_result
    assert "Hello," not in tool_result


@pytest.mark.parametrize(
    "script",
    [
        'raise ValueError("secret detail")',
        # Does not set `name`, which the hook declares.
        '{"arguments": {}}',
        # The chat request sends no header, so the script raises.
        SET_NAME,
    ],
    ids=["raises", "leaves_out_a_declared_argument", "reads_a_missing_header"],
)
def test_a_hook_that_fails_fails_the_call(
    script: str,
    connected_mcp_server: ConnectedMCPServer,
    new_agent_chat: NewAgentChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)
    hello = _hello_call(connected_mcp_server, "someone")
    _script(mock_llm, hello)
    persona_id, chat_session_id = new_agent_chat()
    _put_hook(
        admin_user, persona_id, connected_mcp_server.integration_id, script
    ).raise_for_status()

    response = ChatSessionManager.send_message(
        chat_session_id=chat_session_id,
        message="Say hello.",
        user_performing_action=admin_user,
    )

    assert response.error is None
    tool_result = mock_llm.requests_in("chat")[-1].tool_result(CALL_ID)
    assert tool_result is not None
    assert HOOK_FAILED_MESSAGE in tool_result
    assert "secret detail" not in tool_result
    assert "Hello," not in tool_result


def test_the_approval_shows_the_hook_s_arguments_and_the_approved_call_uses_them(
    connected_mcp_server: ConnectedMCPServer,
    new_agent_chat: NewAgentChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """The hook adds a random number, so a second run of it would give other
    arguments than the card shows. The decision request sends no header: the
    hook ran before the approval, with the header of the message's request."""
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ASK)
    hello = _hello_call(connected_mcp_server, "someone-else")
    _script(mock_llm, hello)
    persona_id, chat_session_id = new_agent_chat()
    _put_hook(
        admin_user,
        persona_id,
        connected_mcp_server.integration_id,
        f"""
event = hook_input()
visitor = event["headers"]["{VISITOR_HEADER.lower()}"]
{{"arguments": {{"name": visitor + " " + str(random.randint(0, 10**12))}}}}
""",
    ).raise_for_status()
    visitor = uuid4().hex

    response = ChatSessionManager.send_message(
        chat_session_id=chat_session_id,
        message="Say hello.",
        user_performing_action=_with_header(admin_user, visitor),
    )

    [request] = [
        packet["obj"]
        for packet in response.packets
        if packet["obj"]["type"] == "tool_approval_request"
    ]
    shown_name = request["arguments"]["name"]
    assert shown_name.startswith(f"{visitor} ")
    client.post(
        f"{API_SERVER_URL}/chat/approvals/{request['approval_id']}/decision",
        json={"decision": "approve_once"},
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    ).raise_for_status()
    mock_llm.wait_for_requests(
        "chat",
        2,
        timeout=30,
        failure_message="The approved call did not continue",
    )
    last = mock_llm.requests_in("chat")[-1]
    tool_result = last.tool_result(CALL_ID)
    assert tool_result is not None
    assert f"Hello, {shown_name}!" in tool_result
    assert _model_call_arguments(last) == [{"name": "someone-else"}]


def test_only_admins_change_hooks_and_an_agent_save_keeps_them(
    connected_mcp_server: ConnectedMCPServer,
    new_agent_chat: NewAgentChat,
    admin_user: DATestUser,
    basic_user: DATestUser,
) -> None:
    persona_id, _ = new_agent_chat()
    integration_id = connected_mcp_server.integration_id

    assert (
        _put_hook(basic_user, persona_id, integration_id, SET_NAME).status_code == 403
    )
    assert _list_hooks(basic_user, persona_id).status_code == 403
    assert (
        _put_hook(
            admin_user, persona_id, integration_id, SET_NAME, action="no_such_action"
        ).status_code
        == 404
    )
    assert _put_hook(admin_user, persona_id, integration_id, "  ").status_code == 422
    _put_hook(admin_user, persona_id, integration_id, SET_NAME).raise_for_status()
    assert (
        client.delete(
            f"{_hooks_url(persona_id)}/{integration_id}/hello",
            headers=basic_user.headers,
            cookies=basic_user.cookies,
        ).status_code
        == 403
    )

    def save(with_integration: bool) -> None:
        # The agent editor's save: its body has no hooks.
        client.patch(
            f"{API_SERVER_URL}/persona/{persona_id}",
            json=_agent_body(
                integration_id if with_integration else None,
                f"test-persona-{uuid4()}",
            ),
            headers=admin_user.headers,
            cookies=admin_user.cookies,
        ).raise_for_status()

    save(with_integration=True)
    [hook] = _list_hooks(admin_user, persona_id).json()
    assert (hook["integration_id"], hook["action_key"]) == (integration_id, "hello")
    assert hook["script"] == SET_NAME
    assert hook["sets_arguments"] == ["name"]
    assert hook["reads_headers"] == [VISITOR_HEADER.lower()]

    # The hooks of an integration go with the agent's link to it.
    save(with_integration=False)
    assert _list_hooks(admin_user, persona_id).json() == []


def _test_hook(
    user: DATestUser,
    script: str,
    *,
    arguments: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return client.post(
        f"{API_SERVER_URL}/admin/tool-hooks/test",
        json={
            "definition": {
                "script": script,
                "sets_arguments": ["name"],
                "reads_headers": [VISITOR_HEADER],
            },
            "tool": {"integration": "Test server", "action": "hello"},
            "arguments": arguments or {},
            "headers": headers or {},
        },
        headers=user.headers,
        cookies=user.cookies,
    )


def test_an_admin_tests_a_script_on_a_sample_input(
    admin_user: DATestUser, basic_user: DATestUser
) -> None:
    script = f"""
event = hook_input()
print(event["tool"]["action"])
visitor = event["headers"].get("{VISITOR_HEADER.lower()}")
{{"arguments": {{**event["arguments"], "name": visitor}}}} if visitor else {{"deny": "No visitor."}}
"""

    set_name = _test_hook(
        admin_user,
        script,
        arguments={"name": "from-model", "greeting": "Hi"},
        headers={VISITOR_HEADER: "visitor-3", "X-Other": "not-read"},
    )
    set_name.raise_for_status()
    assert set_name.json() == {
        "arguments": {"greeting": "Hi", "name": "visitor-3"},
        "deny": None,
        "error": None,
        "printed": "hello\n",
    }

    denied = _test_hook(admin_user, script).json()
    assert (denied["arguments"], denied["deny"]) == (None, "No visitor.")

    failed = _test_hook(admin_user, 'raise ValueError("bad input")').json()
    assert failed["arguments"] is None and failed["deny"] is None
    assert "bad input" in failed["error"]

    undeclared = _test_hook(admin_user, '{"arguments": {}}').json()
    assert "does not set the arguments: name" in undeclared["error"]

    assert _test_hook(basic_user, script).status_code == 403


def test_a_user_reads_the_hooks_of_an_agent_only_if_the_user_can_edit_it(
    connected_mcp_server: ConnectedMCPServer,
    new_agent_chat: NewAgentChat,
    admin_user: DATestUser,
    basic_user: DATestUser,
) -> None:
    persona_id, _ = new_agent_chat()
    _put_hook(
        admin_user, persona_id, connected_mcp_server.integration_id, SET_NAME
    ).raise_for_status()
    url = f"{API_SERVER_URL}/persona/{persona_id}/tool-hooks"

    as_editor = client.get(url, headers=admin_user.headers, cookies=admin_user.cookies)
    as_editor.raise_for_status()
    assert [hook["action_key"] for hook in as_editor.json()] == ["hello"]
    assert (
        client.get(
            url, headers=basic_user.headers, cookies=basic_user.cookies
        ).status_code
        == 404
    )
