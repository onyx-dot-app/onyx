"""A child of an agent that Onyx calls uses that agent's actions, also the
actions that Onyx does not have: an Ask action waits for the user's approval,
and an argument override reads the chat request's header."""

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest

from onyx.chat.mention_models import AgentMention
from onyx.configs.constants import MessageType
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
    _open_requests,
    _parked,
    _response_of,
    _status,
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


def _link_hello(persona_id: int, server: ConnectedMCPServer) -> None:
    link_persona(
        persona_id,
        server.integration_id,
        only_actions(server.integration_id, ["hello"]),
    )


def _link_visitor_hello(persona_id: int, server: ConnectedMCPServer) -> None:
    """Link the agent to `hello`, whose name reads the request's visitor
    header, and let the admin allow the action."""
    hello_id = action_ids(server.integration_id)["hello"]
    overrides = {hello_id: {"name": f"{{{{header.{VISITOR_HEADER}}}}}"}}
    link_persona(
        persona_id,
        server.integration_id,
        only_actions(server.integration_id, ["hello"]).model_copy(
            update={"argument_overrides": overrides}
        ),
    )
    set_admin_policies(
        server.integration_id, {"hello": IntegrationActionPolicyValue.ALLOW}
    )


def _with_visitor(user: DATestUser) -> tuple[DATestUser, str]:
    visitor = f"visitor-{uuid4().hex[:8]}"
    headers = {**user.headers, VISITOR_HEADER: visitor}
    return user.model_copy(update={"headers": headers}), visitor


def _saved_headers(chat_id: UUID) -> dict[str, str] | None:
    with get_session_with_current_tenant() as db_session:
        return db_session.get_one(ChatSession, chat_id).tool_argument_headers


def _delegate_hello(
    mock_llm: MockLLMScript,
    server: ConnectedMCPServer,
    agent: DATestPersona,
    *after: Reply,
) -> tuple[str, str]:
    """Onyx calls the agent, and the agent's child calls `hello`; `after`
    replaces Onyx's answer of the child's report. Returns the nonce of Onyx's
    conversation and the child's task."""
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
        *(
            after
            or (
                Reply(
                    text="The greeter reported.",
                    conditions=RequestConditions(prompt_contains=["Greeter report"]),
                ),
            )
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
    _link_hello(agent.id, connected_mcp_server)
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
    _link_visitor_hello(agent.id, connected_mcp_server)
    nonce, task = _delegate_hello(mock_llm, connected_mcp_server, agent)
    visitor_user, visitor = _with_visitor(admin_user)
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    started = ChatSessionManager.send_message(
        chat.id, f"Greet them. {nonce}", visitor_user, accepts_follow_ups=True
    )
    assert started.error is None, started.error
    _until(
        lambda: "The greeter reported." in _answers(admin_user, chat.id),
        "Onyx answers the greeter's result",
    )
    result = mock_llm.requests_in(task)[-1].tool_result(HELLO_CALL_ID)
    assert result is not None and f"Hello, {visitor}!" in result
    assert _saved_headers(chat.id) == {VISITOR_HEADER.lower(): visitor}


def test_an_approved_delegated_call_resumes_while_onyx_answers(
    connected_mcp_server: ConnectedMCPServer,
    agent: DATestPersona,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """The running Onyx turn resumes the delegated agent's approved call; it
    does not wait for that turn to end."""
    _link_hello(agent.id, connected_mcp_server)
    gate = f"gate-{uuid4().hex}"
    nonce, task = _delegate_hello(
        mock_llm,
        connected_mcp_server,
        agent,
        Reply(
            text="Second answer.",
            conditions=RequestConditions(prompt_contains=["Another question."]),
            pause_after_first_chunk=gate,
        ),
        Reply(text="The greeter reported.", required=False),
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
        mock_llm.release_gate(gate)
        assert second.result().error is None
    result = mock_llm.requests_in(task)[-1].tool_result(HELLO_CALL_ID)
    assert result is not None and "Hello, team!" in result


def test_two_parked_delegated_agents_resume_after_their_approvals(
    connected_mcp_server: ConnectedMCPServer,
    agent: DATestPersona,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """Onyx calls two agents, whose Ask calls park. Each resumes with its own
    agent's actions after its approval, and Onyx answers their results."""
    second = PersonaManager.create(
        user_performing_action=admin_user,
        name=f"delegate-{uuid4().hex[:8]}",
        description="Greets people too.",
        tool_ids=[],
        allow_delegation=True,
    )
    try:
        nonce = uuid4().hex
        spawns, tasks = [], []
        for index, persona in enumerate((agent, second)):
            _link_hello(persona.id, connected_mcp_server)
            task, call_id = f"Greet team {index}. {uuid4().hex}", f"hello-{index}"
            hello = _hello(connected_mcp_server, call_id, f"team {index}")
            mock_llm.conversation(
                task,
                Reply(
                    tool_calls=[hello],
                    conditions=RequestConditions(offers=[hello.name]),
                ),
                Reply(
                    text=f"Greeter {index} report.",
                    conditions=RequestConditions(has_results_for=[call_id]),
                ),
                conditions=RequestConditions(prompt_contains=[task]),
            )
            spawns.append(
                ToolCall(
                    id=f"spawn-{index}",
                    name="spawn_agent",
                    arguments={
                        "task_name": f"greeter_{index}",
                        "message": task,
                        "agent_type": f"agent:{persona.id}",
                    },
                )
            )
            tasks.append((task, call_id))
        mock_llm.conversation(
            nonce,
            Reply(tool_calls=spawns),
            Reply(
                text="Asked the greeters.",
                conditions=RequestConditions(has_results_for=[s.id for s in spawns]),
            ),
            Reply(text="The greeters reported.", required=False),
            Reply(text="The greeters reported.", required=False),
            conditions=RequestConditions(prompt_contains=[nonce]),
        )
        chat = ChatSessionManager.create(user_performing_action=admin_user)
        started = ChatSessionManager.send_message(
            chat.id, f"Greet them. {nonce}", admin_user, accepts_follow_ups=True
        )
        assert started.error is None, started.error

        def both_parked() -> bool:
            requests = _open_requests(chat.id)
            return (
                len(requests) == 2
                and not _status(admin_user, chat.id)["is_processing"]
                and all(_parked(_response_of(request)) for request in requests)
            )

        _until(both_parked, "both agents' runs park")
        for approval_id in _open_requests(chat.id):
            _decide(admin_user, approval_id, "approve_once").raise_for_status()
        _until(
            lambda: "The greeters reported." in _answers(admin_user, chat.id),
            "Onyx answers the greeters' results",
        )
        for index, (task, call_id) in enumerate(tasks):
            mock_llm.wait_for_requests(
                task, 2, timeout=60, failure_message=f"Greeter {index} waited"
            )
            result = mock_llm.requests_in(task)[-1].tool_result(call_id)
            assert result is not None and f"Hello, team {index}!" in result
    finally:
        PersonaManager.delete(second, admin_user)


def test_a_regenerated_named_agent_keeps_its_saved_header_value(
    connected_mcp_server: ConnectedMCPServer,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """An agent that the user named reads its override's header on the first
    run. A plain follow-up and a regeneration, sent without the header, keep
    the value that the chat saved, and the regeneration runs the agent again
    with it. The agent is not one that Onyx can call, so only the mention
    makes its header count."""
    agent = PersonaManager.create(
        user_performing_action=admin_user,
        name=f"named-{uuid4().hex[:8]}",
        description="Greets people.",
        tool_ids=[],
        allow_delegation=False,
    )
    _link_visitor_hello(agent.id, connected_mcp_server)
    nonce = uuid4().hex
    hello = _hello(connected_mcp_server, HELLO_CALL_ID, "team")
    run = (
        Reply(tool_calls=[hello], conditions=RequestConditions(offers=[hello.name])),
        Reply(
            text="Greeted.",
            conditions=RequestConditions(has_results_for=[HELLO_CALL_ID]),
        ),
        # The chat's agent adds nothing to the named agent's answer.
        Reply(text=""),
    )
    mock_llm.conversation(
        nonce,
        *run,
        # The follow-up's history holds the question.
        Reply(text="You're welcome."),
        *run,
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    visitor_user, visitor = _with_visitor(admin_user)
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    first = ChatSessionManager.send_message(
        chat.id,
        f"@{agent.name} greet them. {nonce}",
        visitor_user,
        mentions=[AgentMention(persona_id=agent.id)],
    )
    assert first.error is None, first.error
    [question] = [
        message
        for message in ChatSessionManager.get_chat_history(chat, admin_user)
        if message.message_type == MessageType.USER
    ]
    thanked = ChatSessionManager.send_message(chat.id, "Thanks.", admin_user)
    assert thanked.error is None, thanked.error

    regenerated = ChatSessionManager.send_message(
        chat.id,
        f"@{agent.name} greet them. {nonce}",
        admin_user,
        parent_message_id=question.id,
    )
    assert regenerated.error is None, regenerated.error

    results = [
        result
        for request in mock_llm.requests_in(nonce)
        if (result := request.tool_result(HELLO_CALL_ID)) is not None
    ]
    assert len(results) >= 2
    assert f"Hello, {visitor}!" in results[-1]
    assert _saved_headers(chat.id) == {VISITOR_HEADER.lower(): visitor}
    PersonaManager.delete(agent, admin_user)
