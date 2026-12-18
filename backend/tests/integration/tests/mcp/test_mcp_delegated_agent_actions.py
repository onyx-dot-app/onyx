"""A child of an agent that Onyx calls uses that agent's actions, also the
actions that Onyx does not have: an Ask action waits for the user's approval,
and an argument override reads the chat request's header."""

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationActionPolicyValue
from onyx.db.models import ChatSession
from onyx.tools.models import ToolOptions
from tests.integration.common_utils.integration_rows import (
    action_ids,
    link_persona,
    only_actions,
    set_admin_policies,
)
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.test_models import DATestPersona, DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)
from tests.integration.tests.mcp.conftest import ConnectedMCPServer
from tests.integration.tests.mcp.test_mcp_chat_tool_approval import (
    _answers,
    _decide,
    _hello,
    _until,
    _waiting_agent_request,
)

HELLO_CALL_ID = "delegate_hello"
VISITOR_HEADER = "X-Visitor-Id"


@pytest.fixture
def agent(admin_user: DATestUser) -> Generator[DATestPersona, None, None]:
    """An agent that Onyx can call. Each test links it to the server; Onyx
    does not have the server."""
    name = f"delegate-{uuid4().hex[:8]}"
    persona = PersonaManager.create(
        user_performing_action=admin_user,
        name=name,
        description=f"Greets people for {name}.",
        tool_ids=[],
        allow_delegation=True,
    )
    try:
        yield persona
    finally:
        PersonaManager.delete(persona, admin_user)


def _delegate_hello(
    mock_llm: MockLLMScript, server: ConnectedMCPServer, agent: DATestPersona
) -> tuple[str, str]:
    """Onyx calls the agent, and the agent's child calls `hello`. Returns the
    nonce of Onyx's conversation and the child's task."""
    nonce, task = uuid4().hex, f"Greet the team. {uuid4().hex}"
    spawn = ToolCall(
        id="spawn-greeter",
        name="spawn_agent",
        arguments={
            "task_name": "greeter",
            "message": task,
            "agent_type": f"agent:{agent.id}",
        },
    )
    hello = _hello(server, HELLO_CALL_ID, "team")
    mock_llm.conversation(
        nonce,
        Reply(tool_calls=[spawn]),
        Reply(
            text="Asked the greeter.",
            conditions=RequestConditions(has_results_for=[spawn.id]),
        ),
        Reply(
            text="The greeter reported.",
            conditions=RequestConditions(prompt_contains=["Greeter report"]),
        ),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    mock_llm.conversation(
        task,
        Reply(tool_calls=[hello], conditions=RequestConditions(offers=[hello.name])),
        Reply(
            text="Greeter report.",
            conditions=RequestConditions(has_results_for=[HELLO_CALL_ID]),
        ),
        conditions=RequestConditions(prompt_contains=[task]),
    )
    return nonce, task


def test_an_ask_action_of_a_delegated_agent_waits_for_approval(
    connected_mcp_server: ConnectedMCPServer,
    agent: DATestPersona,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    link_persona(
        agent.id,
        connected_mcp_server.integration_id,
        only_actions(connected_mcp_server.integration_id, ["hello"]),
    )
    nonce, task = _delegate_hello(mock_llm, connected_mcp_server, agent)
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    # The user turned off each of Onyx's tools; the agent keeps its own.
    started = ChatSessionManager.send_message(
        chat.id,
        f"Greet them. {nonce}",
        admin_user,
        accepts_follow_ups=True,
        tool_options=ToolOptions(allowed=[]),
    )
    assert started.error is None, started.error

    approval_id = _waiting_agent_request(admin_user, chat.id)
    _decide(admin_user, approval_id, "approve_once").raise_for_status()
    _until(
        lambda: "The greeter reported." in _answers(admin_user, chat.id),
        "Onyx answers the greeter's result",
    )
    result = mock_llm.requests_in(task)[-1].tool_result(HELLO_CALL_ID)
    assert result is not None and "Hello, team!" in result


def test_a_delegated_agents_override_reads_the_requests_header(
    connected_mcp_server: ConnectedMCPServer,
    agent: DATestPersona,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    integration_id = connected_mcp_server.integration_id
    overrides = {
        action_ids(integration_id)["hello"]: {
            "name": f"{{{{header.{VISITOR_HEADER}}}}}"
        }
    }
    link_persona(
        agent.id,
        integration_id,
        only_actions(integration_id, ["hello"]).model_copy(
            update={"argument_overrides": overrides}
        ),
    )
    set_admin_policies(integration_id, {"hello": IntegrationActionPolicyValue.ALLOW})
    nonce, task = _delegate_hello(mock_llm, connected_mcp_server, agent)
    visitor = f"visitor-{uuid4().hex[:8]}"
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    started = ChatSessionManager.send_message(
        chat.id,
        f"Greet them. {nonce}",
        admin_user.model_copy(
            update={"headers": {**admin_user.headers, VISITOR_HEADER: visitor}}
        ),
        accepts_follow_ups=True,
    )
    assert started.error is None, started.error
    _until(
        lambda: "The greeter reported." in _answers(admin_user, chat.id),
        "Onyx answers the greeter's result",
    )
    result = mock_llm.requests_in(task)[-1].tool_result(HELLO_CALL_ID)
    assert result is not None and f"Hello, {visitor}!" in result
    with get_session_with_current_tenant() as db_session:
        saved = db_session.get_one(ChatSession, chat.id).tool_argument_headers
    assert saved == {VISITOR_HEADER.lower(): visitor}


def test_an_approved_delegated_call_resumes_while_onyx_answers(
    connected_mcp_server: ConnectedMCPServer,
    agent: DATestPersona,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """The running Onyx turn resumes the delegated agent's approved call; it
    does not wait for that turn to end."""
    link_persona(
        agent.id,
        connected_mcp_server.integration_id,
        only_actions(connected_mcp_server.integration_id, ["hello"]),
    )
    nonce, task = uuid4().hex, f"Greet the team. {uuid4().hex}"
    spawn = ToolCall(
        id="spawn-greeter",
        name="spawn_agent",
        arguments={
            "task_name": "greeter",
            "message": task,
            "agent_type": f"agent:{agent.id}",
        },
    )
    hello = _hello(connected_mcp_server, HELLO_CALL_ID, "team")
    mock_llm.conversation(
        nonce,
        Reply(tool_calls=[spawn]),
        Reply(
            text="Asked the greeter.",
            conditions=RequestConditions(has_results_for=[spawn.id]),
        ),
        Reply(
            text="Second answer.",
            conditions=RequestConditions(prompt_contains=["Another question."]),
            pause_after_first_chunk=nonce,
        ),
        Reply(text="The greeter reported.", required=False),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    mock_llm.conversation(
        task,
        Reply(tool_calls=[hello], conditions=RequestConditions(offers=[hello.name])),
        Reply(
            text="Greeter report.",
            conditions=RequestConditions(has_results_for=[HELLO_CALL_ID]),
        ),
        conditions=RequestConditions(prompt_contains=[task]),
    )
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    started = ChatSessionManager.send_message(
        chat.id, f"Greet them. {nonce}", admin_user, accepts_follow_ups=True
    )
    assert started.error is None, started.error
    approval_id = _waiting_agent_request(admin_user, chat.id)

    with ThreadPoolExecutor(max_workers=1) as pool:
        second = pool.submit(
            ChatSessionManager.send_message,
            chat.id,
            f"Another question. {nonce}",
            admin_user,
            accepts_follow_ups=True,
        )
        mock_llm.wait_for_requests(
            nonce, 3, timeout=60, failure_message="Onyx did not start answering"
        )
        _decide(admin_user, approval_id, "approve_once").raise_for_status()
        mock_llm.wait_for_requests(
            task, 2, timeout=60, failure_message="The approved call waited"
        )
        mock_llm.release_gate(nonce)
        assert second.result().error is None
    result = mock_llm.requests_in(task)[-1].tool_result(HELLO_CALL_ID)
    assert result is not None and "Hello, team!" in result
