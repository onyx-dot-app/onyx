"""A delegated agent's child loads the integrations that the user
connects during its task by its agent's own links, when it starts and when
it is restored."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.agents.models import AgentState
from onyx.chat import agent, delegation, execution
from onyx.chat.models import AvailableFiles, ChatTurnSetup, DelegatedChild
from onyx.context.search.models import BaseFilters
from onyx.llm.cancellation import (
    AgentCancelled,
    CancellationSignal,
    cancellation_scope,
)
from onyx.llm.interfaces import LLM
from onyx.server.query_and_chat.models import SendMessageRequest
from onyx.tools.models import CapabilityEntry, ChatApprovalMode, ToolOptions


def test_a_delegated_child_loads_connections_by_its_agents_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sandbox turn, the agent's files and the approval tools are in the
    VM files test and the delegated approval integration test."""
    monkeypatch.setattr(
        execution,
        "delegated_child_setup",
        lambda *_args: (MagicMock(), MagicMock(), MagicMock(), []),
    )
    monkeypatch.setattr(
        execution, "construct_chat_tools", lambda *_a, **_k: ([], None, None)
    )
    monkeypatch.setattr(execution, "load_settings", MagicMock())
    connections = MagicMock()
    monkeypatch.setattr(execution, "_chat_connections", connections)

    child = execution._delegate_builder(
        MagicMock(), MagicMock(), 7, [], lambda *_args: None
    )("agent:5")

    connections.assert_called_once()
    assert connections.call_args.args[2] == 7
    assert connections.call_args.kwargs == {"delegated": True}
    assert child.connections is connections.return_value


def test_a_stop_ends_the_wait_to_build_the_childs_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The build has a cancellation signal of its own, which nothing cancels."""
    monkeypatch.setattr(
        execution,
        "delegated_child_setup",
        lambda *_args: (MagicMock(), MagicMock(), MagicMock(), []),
    )
    build_tools = MagicMock(return_value=([], None, None))
    monkeypatch.setattr(execution, "construct_chat_tools", build_tools)
    monkeypatch.setattr(execution, "load_settings", MagicMock())
    monkeypatch.setattr(execution, "_chat_connections", MagicMock())
    signal = CancellationSignal()

    with cancellation_scope(signal):
        execution._delegate_builder(MagicMock(), MagicMock(), 7, [])("agent:5")
    signal.cancel("user")

    with pytest.raises(AgentCancelled):
        build_tools.call_args.kwargs["wait_check"]()


def test_a_started_delegated_child_gets_its_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connections = MagicMock()
    child = DelegatedChild(MagicMock(), MagicMock(), MagicMock(), [], None, connections)
    build = MagicMock(return_value=(MagicMock(), MagicMock()))
    monkeypatch.setattr(agent, "build_chat_agent", build)

    agent.delegated_chat_agent(
        lambda _address: child,
        "agent:5",
        AgentState(),
        None,
        None,
        inject_memories=False,
        depth=1,
        role="agent:5",
    )

    assert build.call_args.kwargs["connections"] is connections


@pytest.mark.usefixtures("no_session_slots")
def test_a_called_agent_takes_no_filters_or_tool_picks_of_the_root_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A called agent works with its own tools and knowledge: the search
    filters and tool picks of the message to Onyx do not reach it, and its
    search scope is its own agent's. Only the chat's approval mode applies."""
    persona = MagicMock(
        id=5,
        system_prompt="",
        task_prompt="",
        datetime_aware=False,
        replace_base_system_prompt=False,
    )
    llm = MagicMock(spec=LLM)
    llm.config.model_name = "agent-model"
    for name, value in {
        "get_session_with_current_tenant": MagicMock(),
        "check_delegated_access": MagicMock(),
        "get_persona_for_chat_turn": MagicMock(return_value=persona),
        "get_llm_for_persona": MagicMock(return_value=llm),
        "fetch_user_preferences": MagicMock(),
        "check_llm_cost_limit_for_provider": MagicMock(),
        "check_model_spend_limits": MagicMock(),
        "get_current_tenant_id": MagicMock(return_value="public"),
        "capture_user_file_metadata": MagicMock(return_value=[]),
        "resolve_context_user_files": MagicMock(),
        "capture_persona_tool_configuration": MagicMock(),
        "build_session_files_prompt": MagicMock(return_value=""),
        "calculate_reserved_tokens": MagicMock(return_value=0),
        "get_llm_token_counter": MagicMock(),
        "extract_context_files": MagicMock(),
        "determine_search_params": MagicMock(return_value="the agent's own"),
    }.items():
        monkeypatch.setattr(delegation, name, value)
    root_options = ToolOptions(
        allowed=[CapabilityEntry(tool_id=1)],
        internal_search_filters=BaseFilters(document_set=["Sales docs"]),
        approval_mode=ChatApprovalMode.AUTO,
    )
    setup = ChatTurnSetup.model_construct(
        new_msg_req=SendMessageRequest(message="hi", tool_options=root_options),
        responses=[MagicMock(message_id=9)],
        session_files=[],
        available_files=AvailableFiles(),
        chat_session_id=uuid4(),
        sandbox_tools=False,
        base_system_prompt="",
        files_section=None,
        browser_target=None,
        user_memory_context=None,
        litellm_additional_headers=None,
        incognito_record_mode=None,
    )

    child = delegation.delegated_child_setup(setup, MagicMock(), "agent:5").setup

    assert child.new_msg_req.internal_search_filters is None
    assert child.new_msg_req.tool_options == ToolOptions(
        approval_mode=ChatApprovalMode.AUTO
    )
    assert child.search_params == "the agent's own"
    assert delegation.determine_search_params.call_args.args[:2] == (5, None)


@pytest.mark.parametrize("address", [None, "chat"])
def test_an_address_that_names_no_agent_is_unavailable(address: str | None) -> None:
    """Agent 0 is Onyx itself: an address with no agent ID must not run it."""
    with pytest.raises(delegation.DelegatedAgentUnavailableError):
        delegation.check_delegated_access(MagicMock(), MagicMock(), address)
    with pytest.raises(delegation.DelegatedAgentUnavailableError):
        delegation.delegated_child_setup(MagicMock(), MagicMock(), address)
