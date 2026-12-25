"""MCP forms of runs that the chat turn does not stream: a foreground and a
background agent park on a form as they park on an approval, and a fresh
store continues them after the answer. A reload shows a background agent's
form on the call that started the agent, named by the agent. A Stop ends a
form that waits, with no answer sent to the server, for a direct call and for
a program's call. A
program that cannot pause ends its form. A typed message answers the forms of
the root and of its foreground agent, also while the root still runs, and not
the forms of a background agent and of its spawner, which do not wait for each
other. An action that becomes
Blocked while its form waits does not run with the answer."""

import threading
from collections.abc import Callable
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from sqlalchemy import select

from onyx.agents.agent_coordination import AgentCoordinator
from onyx.agents.models import ExecutionCheckpoint, RunStatus
from onyx.agents.runtime import Agent
from onyx.agents.tools import (
    AgentLifetime,
    AgentTool,
    ChildRunWait,
    ToolInvocation,
    ToolOutcome,
)
from onyx.configs.constants import MessageType
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    QuestionOutcome,
)
from onyx.db.integration import (
    list_mcp_servers,
    replace_integration_actions__no_commit,
)
from onyx.db.models import ChatMessage, Persona, QuestionRequest
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.call_credentials import CallCredentials
from onyx.integrations.models import IntegrationActionSpec
from onyx.llm.interfaces import GenerationContext
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import (
    AssistantMessage,
    ToolCall,
    ToolDefinition,
    ToolResult,
    UserMessage,
)
from onyx.server.query_and_chat.chat_backend import answer_questions, get_chat_session
from onyx.server.query_and_chat.models import ChatQuestionAnswersRequest
from onyx.server.query_and_chat.streaming_models import (
    Packet,
    ToolQuestionRequest,
    ToolQuestionResolved,
)
from onyx.tools.constants import SPAWN_AGENT_TOOL_NAME
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.question.models import ToolQuestionAnswer
from onyx.tools.tool_implementations.subagents.shapes import AGENT_SHAPES
from onyx.tools.tool_implementations.subagents.subagent_tools import SpawnAgentTool
from onyx.tracing.flows import LLMFlow
from tests.external_dependency_unit.chat.test_chat_tool_approvals import (
    ApprovalChat,
    OwnedRun,
    _inbox,
    _parked,
    _poll,
    _replies,
    _start,
    _status,
    _store,
    chat,
    owned_runs,
)
from tests.external_dependency_unit.chat.test_run_store import chat_agent
from tests.external_dependency_unit.integration_helpers import (
    set_policy,
    stored_action_id,
)
from tests.external_dependency_unit.mcp_test_servers import ConfirmServer
from tests.unit.onyx.agents.fakes import FakeModelClient
from tests.unit.onyx.tools.code_mode.fakes import until

__all__ = ["chat", "owned_runs"]

ARGUMENTS: dict[str, Any] = {"to": "ann@example.com", "body": "Hi", "forms": 1}


_NO_HEADERS = Request({"type": "http", "headers": []})


def _tool(chat: ApprovalChat, confirm_server: ConfirmServer) -> MCPTool:
    """The confirming tool of the chat's stored server, which now has the
    test server's URL."""
    with get_session_with_current_tenant() as session:
        [server] = list_mcp_servers(chat.integration_id, session)
        server.server_url = confirm_server.url
        server_id = server.id
        replace_integration_actions__no_commit(
            chat.integration_id,
            [IntegrationActionSource.MCP],
            [
                IntegrationActionSpec(
                    key="send_message",
                    source=IntegrationActionSource.MCP,
                    display_name="Send message",
                    description=None,
                    read_only=False,
                    default_policy=IntegrationActionPolicyValue.ASK,
                    mcp_server_id=server_id,
                )
            ],
            session,
            authoritative=False,
        )
        session.commit()
        action_id = stored_action_id(
            session, chat.integration_id, "send_message", mcp_server_id=server_id
        )
    return MCPTool(
        integration_id=chat.integration_id,
        integration_name="confirmer",
        namespace_description=None,
        server_name="confirmer",
        server_url=confirm_server.url,
        mcp_server_id=server_id,
        transport=None,
        action_id=action_id,
        tool_name="send_message",
        tool_description="",
        tool_definition={
            "type": "object",
            "properties": {"to": {"type": "string"}, "body": {"type": "string"}},
        },
        acting_user_id=chat.user.id,
        chat_session_id=chat.chat_session_id,
        credentials=CallCredentials(
            integration_id=chat.integration_id,
            auth_method=None,
            connection_id=None,
            connection_user_id=None,
            headers={},
        ),
    )


def _sends(tool: MCPTool) -> Callable[..., AssistantMessage]:
    return _replies(
        AssistantMessage(
            content=[ToolCall(id="send", name=tool.name, arguments=ARGUMENTS)]
        )
    )


def _rows(chat: ApprovalChat) -> list[QuestionRequest]:
    with get_session_with_current_tenant() as session:
        return list(
            session.scalars(
                select(QuestionRequest)
                .where(QuestionRequest.chat_session_id == chat.chat_session_id)
                .order_by(QuestionRequest.created_at)
            )
        )


def _allow(chat: ApprovalChat, row_id: UUID) -> None:
    with (
        get_session_with_current_tenant() as session,
        patch("onyx.server.query_and_chat.chat_backend.dispatch_pending_chat_messages"),
    ):
        answer_questions(
            question_request_id=row_id,
            body=ChatQuestionAnswersRequest(
                answers=[
                    ToolQuestionAnswer(
                        question_id="approval_choice", option_labels=["Allow once"]
                    )
                ]
            ),
            request=_NO_HEADERS,
            user=chat.user,
            db_session=session,
        )


@pytest.mark.parametrize(
    "lifetime", [AgentLifetime.FOREGROUND, AgentLifetime.BACKGROUND]
)
def test_an_agent_parks_on_a_form_and_a_fresh_store_continues_it(
    chat: ApprovalChat,
    owned_runs: list[OwnedRun],
    confirm_server: ConfirmServer,
    lifetime: AgentLifetime,
) -> None:
    tool = _tool(chat, confirm_server)

    def delegate(invocation: ToolInvocation) -> ToolOutcome:
        run_id = invocation.agents.spawn_agent(
            Agent(
                FakeModelClient(_sends(tool)),
                generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                tools=[tool.bind(ToolContext)],
            ),
            name="mailer",
            description="Email",
            messages=[UserMessage(content="Email Ann")],
            max_steps=3,
        ).run_id
        return ChildRunWait(run_ids=[run_id])

    background = lifetime is AgentLifetime.BACKGROUND
    owned = _start(
        chat,
        owned_runs,
        reply=_replies(
            AssistantMessage(
                content=[
                    ToolCall(
                        id="spawn",
                        name=SPAWN_AGENT_TOOL_NAME,
                        arguments={"task_name": "mailer", "message": "Email Ann"},
                    )
                    if background
                    else ToolCall(id="delegate", name="delegate", arguments={})
                ]
            )
        ),
        tools=[
            SpawnAgentTool(
                lambda: Agent(
                    FakeModelClient(_sends(tool)),
                    generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                    tools=[tool.bind(ToolContext)],
                ),
                AGENT_SHAPES[ToolFamily.OPENAI],
                max_steps=3,
            ).bind(ToolContext)
            if background
            else AgentTool(
                definition=ToolDefinition(
                    name="delegate", description="", parameters={}
                ),
                execute=delegate,
                result_from_children=lambda _invocation, states: ToolResult(
                    content=states[0].messages[-1].text
                ),
            )
        ],
        gated=[],
    )
    until(lambda: _poll(owned) and len(_rows(chat)) == 1)
    [row] = _rows(chat)
    child_id = row.chat_message_id
    assert child_id != chat.response_id and row.elicitation is not None
    until(lambda: _poll(owned) and _parked(child_id))
    if lifetime is AgentLifetime.FOREGROUND:
        until(lambda: _poll(owned) and _parked(chat.response_id))
    else:
        # The root ended; its store lets go of the chat.
        owned.run.result(timeout=10)
        owned.run.cancel()
        assert owned.coordinator.close(timeout=10)
        owned_runs.remove(owned)

    _allow(chat, row.id)
    if lifetime is AgentLifetime.FOREGROUND:
        assert [run.response_id for run in _inbox(chat).resumable_runs] == [child_id]
    fresh = _store(chat, [])
    coordinator = AgentCoordinator()

    def rebuild(checkpoint: ExecutionCheckpoint, _depth: int) -> Agent:
        return Agent(
            FakeModelClient(_sends(tool)),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            agent_id=checkpoint.run_state.agent_id,
            state=checkpoint.agent_state,
            tools=[tool.bind(ToolContext)],
        )

    fresh.bind(coordinator, build_agent=rebuild)
    try:
        until(
            lambda: (
                fresh.poll_control() is None
                and _status(child_id) == RunStatus.COMPLETE
                and not fresh.has_owned_work
            ),
            timeout=60,
        )
    finally:
        assert coordinator.close(timeout=10)
    first, retry = confirm_server.round_dumps()
    assert retry["arguments"] == first["arguments"] and retry["ran"]


def _reloaded_question_packets(chat: ApprovalChat) -> list[Packet]:
    """The question packets of the root response, as a reload of the chat
    shows them."""
    with get_session_with_current_tenant() as session:
        detail = get_chat_session(
            chat.chat_session_id, user=chat.user, db_session=session
        )
    return [
        packet
        for packets in detail.packets
        for packet in packets
        if isinstance(packet.obj, (ToolQuestionRequest, ToolQuestionResolved))
    ]


def test_a_background_agents_form_shows_on_its_spawn_call_after_a_reload(
    chat: ApprovalChat, owned_runs: list[OwnedRun], confirm_server: ConfirmServer
) -> None:
    """The root ended, and its background agent waits on a form. A reload
    shows the form on the root's call that started the agent, named by the
    agent; its answer continues the agent, and a later reload shows the
    answer on the same call."""
    tool = _tool(chat, confirm_server)
    owned = _start(
        chat,
        owned_runs,
        reply=_replies(
            AssistantMessage(
                content=[
                    ToolCall(
                        id="spawn",
                        name=SPAWN_AGENT_TOOL_NAME,
                        arguments={"task_name": "mailer", "message": "Email Ann"},
                    )
                ]
            )
        ),
        tools=[
            SpawnAgentTool(
                lambda: Agent(
                    FakeModelClient(_sends(tool)),
                    generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                    tools=[tool.bind(ToolContext)],
                ),
                AGENT_SHAPES[ToolFamily.OPENAI],
                max_steps=3,
            ).bind(ToolContext)
        ],
        gated=[],
    )
    until(lambda: _poll(owned) and len(_rows(chat)) == 1)
    [row] = _rows(chat)
    child_id = row.chat_message_id
    until(lambda: _poll(owned) and _parked(child_id))
    owned.run.result(timeout=10)
    owned.run.cancel()
    assert owned.coordinator.close(timeout=10)
    owned_runs.remove(owned)

    [shown] = _reloaded_question_packets(chat)
    assert isinstance(shown.obj, ToolQuestionRequest)
    assert shown.obj.elicitation is not None
    assert (
        shown.obj.question_request_id,
        shown.obj.tool_call_id,
        shown.obj.agent_name,
    ) == (str(row.id), "spawn", "mailer")

    _allow(chat, row.id)
    fresh = _store(chat, [])
    coordinator = AgentCoordinator()

    def rebuild(checkpoint: ExecutionCheckpoint, _depth: int) -> Agent:
        return Agent(
            FakeModelClient(_sends(tool)),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            agent_id=checkpoint.run_state.agent_id,
            state=checkpoint.agent_state,
            tools=[tool.bind(ToolContext)],
        )

    fresh.bind(coordinator, build_agent=rebuild)
    try:
        until(
            lambda: (
                fresh.poll_control() is None
                and _status(child_id) == RunStatus.COMPLETE
                and not fresh.has_owned_work
            ),
            timeout=60,
        )
    finally:
        assert coordinator.close(timeout=10)
    assert confirm_server.round_dumps()[-1]["ran"]
    request, resolved = _reloaded_question_packets(chat)
    assert request.placement == shown.placement == resolved.placement
    assert isinstance(resolved.obj, ToolQuestionResolved)
    assert (resolved.obj.question_request_id, resolved.obj.outcome) == (
        str(row.id),
        "answered",
    )


@pytest.mark.parametrize("program", [False, True], ids=["direct", "program"])
def test_a_stop_ends_a_waiting_form_and_sends_nothing(
    chat: ApprovalChat,
    owned_runs: list[OwnedRun],
    confirm_server: ConfirmServer,
    program: bool,
) -> None:
    tool = _tool(chat, confirm_server)
    call = (
        ToolCall(
            id="send",
            name="execute_code",
            arguments={
                "code": f"print(await tools.{tool.name}"
                "(to='ann@example.com', body='Hi'))"
            },
        )
        if program
        else ToolCall(id="send", name=tool.name, arguments=ARGUMENTS)
    )
    owner = _store(chat, [])
    coordinator = AgentCoordinator()
    agent = chat_agent(
        FakeModelClient(_replies(AssistantMessage(content=[call]))),
        agent_id=str(chat.chat_session_id),
        tools=[tool],
        code_mode=program,
    )
    view = owner.bind(coordinator, build_agent=lambda _checkpoint, _depth: agent)
    owned = OwnedRun(
        owner=owner,
        coordinator=coordinator,
        run=agent.start(messages=[chat.question], max_steps=3, coordinator=view),
    )
    owned_runs.append(owned)
    until(lambda: len(_rows(chat)) == 1)
    [opened] = _rows(chat)
    # The row is saved before the run shows its request.
    until(
        lambda: (
            str(opened.id)
            in {request.request_id for request in owned.run.pending_inputs}
        )
    )

    owner.reject_waiting_inputs()

    [row] = _rows(chat)
    assert row.outcome == QuestionOutcome.CANCELLED
    until(lambda: owned.run.status.is_terminal)
    assert len(confirm_server.round_dumps()) == 1
    if program:
        # The form shows on the program's call, live and after a reload.
        until(lambda: _poll(owned) and not owned.owner.has_owned_work)
        request, resolved = _reloaded_question_packets(chat)
        assert request.placement.sub_turn_index == 0
        assert resolved.placement == request.placement


def test_a_program_that_cannot_pause_cancels_its_form(
    chat: ApprovalChat,
    owned_runs: list[OwnedRun],
    confirm_server: ConfirmServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The saved copy of the call's arguments does not fit, so the program
    # cannot pause for the form.
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.code_mode.cells.MAX_TOOL_ARGUMENT_BYTES", 1
    )
    tool = _tool(chat, confirm_server)
    call = ToolCall(
        id="send",
        name="execute_code",
        arguments={
            "code": f"print(await tools.{tool.name}(to='ann@example.com', body='Hi'))"
        },
    )
    owner = _store(chat, [])
    coordinator = AgentCoordinator()
    agent = chat_agent(
        FakeModelClient(_replies(AssistantMessage(content=[call]))),
        agent_id=str(chat.chat_session_id),
        tools=[tool],
        code_mode=True,
    )
    view = owner.bind(coordinator, build_agent=lambda _checkpoint, _depth: agent)
    owned = OwnedRun(
        owner=owner,
        coordinator=coordinator,
        run=agent.start(messages=[chat.question], max_steps=3, coordinator=view),
    )
    owned_runs.append(owned)

    until(lambda: _poll(owned) and owned.run.status.is_terminal, timeout=60)

    [row] = _rows(chat)
    assert row.outcome == QuestionOutcome.CANCELLED
    assert len(confirm_server.round_dumps()) == 1


@pytest.mark.parametrize("posted_to", ["root", "agent"])
def test_a_typed_message_answers_the_forms_of_the_root_and_its_foreground_agent(
    chat: ApprovalChat,
    owned_runs: list[OwnedRun],
    confirm_server: ConfirmServer,
    posted_to: str,
) -> None:
    tool = _tool(chat, confirm_server)

    def delegate(invocation: ToolInvocation) -> ToolOutcome:
        run_id = invocation.agents.spawn_agent(
            Agent(
                FakeModelClient(_sends(tool)),
                generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                tools=[tool.bind(ToolContext)],
            ),
            name="mailer",
            description="Email",
            messages=[UserMessage(content="Email Ann")],
            max_steps=3,
        ).run_id
        return ChildRunWait(run_ids=[run_id])

    owned = _start(
        chat,
        owned_runs,
        reply=_replies(
            AssistantMessage(
                content=[
                    ToolCall(id="delegate", name="delegate", arguments={}),
                    ToolCall(id="send", name=tool.name, arguments=ARGUMENTS),
                ]
            )
        ),
        tools=[
            AgentTool(
                definition=ToolDefinition(
                    name="delegate", description="", parameters={}
                ),
                execute=delegate,
                result_from_children=lambda _invocation, states: ToolResult(
                    content=states[0].messages[-1].text
                ),
            ),
            tool.bind(ToolContext),
        ],
        gated=[],
    )
    until(lambda: _poll(owned) and len(_rows(chat)) == 2)
    rows = {row.chat_message_id: row for row in _rows(chat)}
    root_row = rows.pop(chat.response_id)
    [agent_row] = rows.values()
    until(
        lambda: (
            _poll(owned)
            and _parked(agent_row.chat_message_id)
            and _parked(chat.response_id)
        )
    )

    with (
        get_session_with_current_tenant() as session,
        patch("onyx.server.query_and_chat.chat_backend.dispatch_pending_chat_messages"),
    ):
        response = answer_questions(
            question_request_id=root_row.id if posted_to == "root" else agent_row.id,
            body=ChatQuestionAnswersRequest(message="Not now"),
            request=_NO_HEADERS,
            user=chat.user,
            db_session=session,
        )

    assert [(row.outcome, row.message) for row in _rows(chat)] == [
        (QuestionOutcome.ANSWERED, "Not now")
    ] * 2
    assert set(response.answered_question_request_ids) == {root_row.id, agent_row.id}


@pytest.mark.parametrize("posted_to", ["root", "agent"])
def test_a_typed_message_leaves_the_form_of_a_background_agent_or_its_spawner(
    chat: ApprovalChat,
    owned_runs: list[OwnedRun],
    confirm_server: ConfirmServer,
    posted_to: str,
) -> None:
    tool = _tool(chat, confirm_server)
    owned = _start(
        chat,
        owned_runs,
        reply=_replies(
            AssistantMessage(
                content=[
                    ToolCall(
                        id="spawn",
                        name=SPAWN_AGENT_TOOL_NAME,
                        arguments={"task_name": "mailer", "message": "Email Ann"},
                    ),
                    ToolCall(id="send", name=tool.name, arguments=ARGUMENTS),
                ]
            )
        ),
        tools=[
            SpawnAgentTool(
                lambda: Agent(
                    FakeModelClient(_sends(tool)),
                    generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                    tools=[tool.bind(ToolContext)],
                ),
                AGENT_SHAPES[ToolFamily.OPENAI],
                max_steps=3,
            ).bind(ToolContext),
            tool.bind(ToolContext),
        ],
        gated=[],
    )
    until(lambda: _poll(owned) and len(_rows(chat)) == 2)
    rows = {row.chat_message_id: row for row in _rows(chat)}
    root_row = rows.pop(chat.response_id)
    [agent_row] = rows.values()
    until(
        lambda: (
            _poll(owned)
            and _parked(agent_row.chat_message_id)
            and _parked(chat.response_id)
        )
    )
    answered, waiting = (
        (root_row, agent_row) if posted_to == "root" else (agent_row, root_row)
    )

    with (
        get_session_with_current_tenant() as session,
        patch("onyx.server.query_and_chat.chat_backend.dispatch_pending_chat_messages"),
    ):
        response = answer_questions(
            question_request_id=answered.id,
            body=ChatQuestionAnswersRequest(message="Not now"),
            request=_NO_HEADERS,
            user=chat.user,
            db_session=session,
        )
        repeat = answer_questions(
            question_request_id=answered.id,
            body=ChatQuestionAnswersRequest(message="Not now"),
            request=_NO_HEADERS,
            user=chat.user,
            db_session=session,
        )

    outcomes = {row.id: (row.outcome, row.message) for row in _rows(chat)}
    assert outcomes == {
        answered.id: (QuestionOutcome.ANSWERED, "Not now"),
        waiting.id: (None, None),
    }
    assert response.answered_question_request_ids == [answered.id]
    assert repeat.answered_question_request_ids == [answered.id]


def test_an_action_blocked_while_its_form_waits_does_not_run_with_the_answer(
    chat: ApprovalChat, owned_runs: list[OwnedRun], confirm_server: ConfirmServer
) -> None:
    """Another call keeps the run live while the form waits, so the answer
    continues the call in the same run. The action is Blocked by then, so
    the call gives the blocked result and sends nothing to the server."""
    tool = _tool(chat, confirm_server)
    release = threading.Event()

    def slow(_invocation: ToolInvocation) -> ToolResult:
        assert release.wait(30)
        return ToolResult(content="slow")

    owned = _start(
        chat,
        owned_runs,
        reply=_replies(
            AssistantMessage(
                content=[
                    ToolCall(id="send", name=tool.name, arguments=ARGUMENTS),
                    ToolCall(id="slow", name="slow", arguments={}),
                ]
            )
        ),
        tools=[
            tool.bind(ToolContext),
            AgentTool(
                definition=ToolDefinition(name="slow", description="", parameters={}),
                execute=slow,
            ),
        ],
        gated=[],
    )
    try:
        until(lambda: _poll(owned) and len(_rows(chat)) == 1)
        [row] = _rows(chat)
        until(
            lambda: (
                _poll(owned)
                and str(row.id)
                in {request.request_id for request in owned.run.pending_inputs}
            )
        )
        assert tool.integration_action is not None
        with get_session_with_current_tenant() as session:
            set_policy(
                session,
                chat.integration_id,
                tool.integration_action.key,
                IntegrationActionPolicyValue.BLOCKED,
            )

        _allow(chat, row.id)
        until(
            lambda: (
                _poll(owned)
                and owned.run.snapshot().steps[0].tools["send"].result is not None
            )
        )
    finally:
        release.set()
    until(lambda: _poll(owned) and owned.run.status.is_terminal)

    assert owned.first_result("send") == (
        '"send_message" is blocked, so this call did not run.'
    )
    assert len(confirm_server.round_dumps()) == 1


def test_a_typed_message_to_a_form_that_ended_answers_no_other_form(
    chat: ApprovalChat, owned_runs: list[OwnedRun], confirm_server: ConfirmServer
) -> None:
    """The root's form and its foreground agent's form wait. The agent's
    form was answered on its card, so a message posted to it is a conflict,
    and the root's form still waits."""
    tool = _tool(chat, confirm_server)

    def delegate(invocation: ToolInvocation) -> ToolOutcome:
        run_id = invocation.agents.spawn_agent(
            Agent(
                FakeModelClient(_sends(tool)),
                generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                tools=[tool.bind(ToolContext)],
            ),
            name="mailer",
            description="Email",
            messages=[UserMessage(content="Email Ann")],
            max_steps=3,
        ).run_id
        return ChildRunWait(run_ids=[run_id])

    owned = _start(
        chat,
        owned_runs,
        reply=_replies(
            AssistantMessage(
                content=[
                    ToolCall(id="delegate", name="delegate", arguments={}),
                    ToolCall(id="send", name=tool.name, arguments=ARGUMENTS),
                ]
            )
        ),
        tools=[
            AgentTool(
                definition=ToolDefinition(
                    name="delegate", description="", parameters={}
                ),
                execute=delegate,
                result_from_children=lambda _invocation, states: ToolResult(
                    content=states[0].messages[-1].text
                ),
            ),
            tool.bind(ToolContext),
        ],
        gated=[],
    )
    until(lambda: _poll(owned) and len(_rows(chat)) == 2)
    rows = {row.chat_message_id: row for row in _rows(chat)}
    root_row = rows.pop(chat.response_id)
    [agent_row] = rows.values()
    until(
        lambda: (
            _poll(owned)
            and _parked(agent_row.chat_message_id)
            and _parked(chat.response_id)
        )
    )
    _allow(chat, agent_row.id)

    with (
        get_session_with_current_tenant() as session,
        patch("onyx.server.query_and_chat.chat_backend.dispatch_pending_chat_messages"),
        pytest.raises(OnyxError) as conflict,
    ):
        answer_questions(
            question_request_id=agent_row.id,
            body=ChatQuestionAnswersRequest(message="Not now"),
            request=_NO_HEADERS,
            user=chat.user,
            db_session=session,
        )

    assert conflict.value.error_code == OnyxErrorCode.CONFLICT
    outcomes = {row.id: row.outcome for row in _rows(chat)}
    assert outcomes == {
        agent_row.id: QuestionOutcome.ANSWERED,
        root_row.id: None,
    }


def test_a_typed_message_answers_the_form_of_a_foreground_agent_while_its_root_runs(
    chat: ApprovalChat, owned_runs: list[OwnedRun], confirm_server: ConfirmServer
) -> None:
    """A slow call keeps the root running, so it saves no checkpoint. Its
    foreground agent's form still waits in its run tree, and a message to the
    root's form answers both forms."""
    tool = _tool(chat, confirm_server)
    release = threading.Event()

    def delegate(invocation: ToolInvocation) -> ToolOutcome:
        run_id = invocation.agents.spawn_agent(
            Agent(
                FakeModelClient(_sends(tool)),
                generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                tools=[tool.bind(ToolContext)],
            ),
            name="mailer",
            description="Email",
            messages=[UserMessage(content="Email Ann")],
            max_steps=3,
        ).run_id
        return ChildRunWait(run_ids=[run_id])

    def slow(_invocation: ToolInvocation) -> ToolResult:
        assert release.wait(30)
        return ToolResult(content="slow")

    owned = _start(
        chat,
        owned_runs,
        reply=_replies(
            AssistantMessage(
                content=[
                    ToolCall(id="delegate", name="delegate", arguments={}),
                    ToolCall(id="send", name=tool.name, arguments=ARGUMENTS),
                    ToolCall(id="slow", name="slow", arguments={}),
                ]
            )
        ),
        tools=[
            AgentTool(
                definition=ToolDefinition(
                    name="delegate", description="", parameters={}
                ),
                execute=delegate,
                result_from_children=lambda _invocation, states: ToolResult(
                    content=states[0].messages[-1].text
                ),
            ),
            tool.bind(ToolContext),
            AgentTool(
                definition=ToolDefinition(name="slow", description="", parameters={}),
                execute=slow,
            ),
        ],
        gated=[],
    )
    try:
        until(lambda: _poll(owned) and len(_rows(chat)) == 2)
        rows = {row.chat_message_id: row for row in _rows(chat)}
        root_row = rows.pop(chat.response_id)
        [agent_row] = rows.values()
        assert not _parked(chat.response_id)

        with (
            get_session_with_current_tenant() as session,
            patch(
                "onyx.server.query_and_chat.chat_backend.dispatch_pending_chat_messages"
            ),
        ):
            response = answer_questions(
                question_request_id=root_row.id,
                body=ChatQuestionAnswersRequest(message="Not now"),
                request=_NO_HEADERS,
                user=chat.user,
                db_session=session,
            )
    finally:
        release.set()

    assert [(row.outcome, row.message) for row in _rows(chat)] == [
        (QuestionOutcome.ANSWERED, "Not now")
    ] * 2
    assert set(response.answered_question_request_ids) == {root_row.id, agent_row.id}


def test_a_stop_cancels_the_form_of_a_foreground_agent_that_parked(
    chat: ApprovalChat, owned_runs: list[OwnedRun], confirm_server: ConfirmServer
) -> None:
    """A slow call keeps the root running while its foreground agent parks on
    a form, so the store no longer owns the agent's run. The user's Stop
    still cancels the agent's form, and the server gets no answer."""
    tool = _tool(chat, confirm_server)
    release = threading.Event()

    def delegate(invocation: ToolInvocation) -> ToolOutcome:
        run_id = invocation.agents.spawn_agent(
            Agent(
                FakeModelClient(_sends(tool)),
                generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                tools=[tool.bind(ToolContext)],
            ),
            name="mailer",
            description="Email",
            messages=[UserMessage(content="Email Ann")],
            max_steps=3,
        ).run_id
        return ChildRunWait(run_ids=[run_id])

    def slow(_invocation: ToolInvocation) -> ToolResult:
        assert release.wait(30)
        return ToolResult(content="slow")

    owned = _start(
        chat,
        owned_runs,
        reply=_replies(
            AssistantMessage(
                content=[
                    ToolCall(id="delegate", name="delegate", arguments={}),
                    ToolCall(id="slow", name="slow", arguments={}),
                ]
            )
        ),
        tools=[
            AgentTool(
                definition=ToolDefinition(
                    name="delegate", description="", parameters={}
                ),
                execute=delegate,
                result_from_children=lambda _invocation, states: ToolResult(
                    content=states[0].messages[-1].text
                ),
            ),
            AgentTool(
                definition=ToolDefinition(name="slow", description="", parameters={}),
                execute=slow,
            ),
        ],
        gated=[],
    )
    try:
        until(lambda: _poll(owned) and len(_rows(chat)) == 1)
        [row] = _rows(chat)
        until(lambda: _poll(owned) and _parked(row.chat_message_id))
        assert not _parked(chat.response_id)

        owned.owner.reject_waiting_inputs()

        [row] = _rows(chat)
        assert row.outcome == QuestionOutcome.CANCELLED
    finally:
        release.set()
    until(lambda: _poll(owned) and not owned.owner.has_owned_work)
    assert len(confirm_server.round_dumps()) == 1


def test_a_background_agents_form_checks_its_own_agent_after_another_answers(
    chat: ApprovalChat, owned_runs: list[OwnedRun], confirm_server: ConfirmServer
) -> None:
    """A later answer by an agent without the integration does not block a
    background agent's form: the reply checks the agent of the run's own
    response, and the action runs."""
    tool = _tool(chat, confirm_server)
    owned = _start(
        chat,
        owned_runs,
        reply=_replies(
            AssistantMessage(
                content=[
                    ToolCall(
                        id="spawn",
                        name=SPAWN_AGENT_TOOL_NAME,
                        arguments={"task_name": "mailer", "message": "Email Ann"},
                    )
                ]
            )
        ),
        tools=[
            SpawnAgentTool(
                lambda: Agent(
                    FakeModelClient(_sends(tool)),
                    generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                    tools=[tool.bind(ToolContext)],
                ),
                AGENT_SHAPES[ToolFamily.OPENAI],
                max_steps=3,
            ).bind(ToolContext)
        ],
        gated=[],
    )
    until(lambda: _poll(owned) and len(_rows(chat)) == 1)
    [row] = _rows(chat)
    child_id = row.chat_message_id
    until(lambda: _poll(owned) and _parked(child_id))
    owned.run.result(timeout=10)
    owned.run.cancel()
    assert owned.coordinator.close(timeout=10)
    owned_runs.remove(owned)
    # An agent with no link to the integration writes the chat's latest answer.
    with get_session_with_current_tenant() as session:
        other = Persona(
            name=f"Unlinked agent {uuid4().hex[:8]}",
            description="",
            system_prompt="",
            task_prompt="",
            tools=[],
            document_sets=[],
            user_id=chat.user.id,
            groups=[],
            is_listed=True,
            is_public=True,
            display_priority=None,
            starter_messages=None,
            deleted=False,
        )
        session.add(other)
        session.flush()
        session.add(
            ChatMessage(
                chat_session_id=chat.chat_session_id,
                parent_message_id=chat.response_id,
                message="Another answer.",
                token_count=2,
                message_type=MessageType.ASSISTANT,
                persona_id=other.id,
            )
        )
        session.commit()

    _allow(chat, row.id)
    fresh = _store(chat, [])
    coordinator = AgentCoordinator()

    def rebuild(checkpoint: ExecutionCheckpoint, _depth: int) -> Agent:
        return Agent(
            FakeModelClient(_sends(tool)),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            agent_id=checkpoint.run_state.agent_id,
            state=checkpoint.agent_state,
            tools=[tool.bind(ToolContext)],
        )

    fresh.bind(coordinator, build_agent=rebuild)
    try:
        until(
            lambda: (
                fresh.poll_control() is None
                and _status(child_id) == RunStatus.COMPLETE
                and not fresh.has_owned_work
            ),
            timeout=60,
        )
    finally:
        assert coordinator.close(timeout=10)
    first, retry = confirm_server.round_dumps()
    assert retry["arguments"] == first["arguments"] and retry["ran"]
