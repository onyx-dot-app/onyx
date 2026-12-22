"""A delegated agent's child runs on the root's sandbox turn, so it sees the
chat's file copies and the turn copies the agent's files, and the run store
gets its tools for approvals. It loads the integrations that the user
connects during its task by its agent's own links, when it starts and when
it is restored."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.agents.models import AgentState
from onyx.chat import agent, execution
from onyx.chat.models import DelegatedChild
from onyx.tools.tool_implementations.sandbox.sandbox_tools import SANDBOX_TOOLS


def test_a_delegated_child_uses_the_roots_sandbox_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn = MagicMock()
    root_tool = next(iter(SANDBOX_TOOLS.values())).tools[0](turn)
    child_tool = MagicMock()
    built: dict[str, Any] = {}
    agent_files = [MagicMock()]

    def construct(*_args: Any, **kwargs: Any) -> tuple[list[Any], None, None]:
        built.update(kwargs)
        return [child_tool], None, None

    monkeypatch.setattr(
        execution,
        "delegated_child_setup",
        lambda *_args: (MagicMock(), MagicMock(), MagicMock(), agent_files),
    )
    monkeypatch.setattr(execution, "construct_chat_tools", construct)
    monkeypatch.setattr(execution, "load_settings", MagicMock())
    connections = MagicMock()
    monkeypatch.setattr(execution, "_chat_connections", connections)
    registered: list[Any] = []

    child = execution._delegate_builder(
        MagicMock(),
        MagicMock(),
        7,
        [root_tool],
        lambda owner, tools: registered.append((owner, list(tools))),
    )("agent:5")

    assert built["sandbox_turn"] is turn
    turn.add_vm_chat_files.assert_called_once_with(agent_files)
    assert registered == [("agent:5", [child_tool])]
    assert child.tools == [child_tool]
    connections.assert_called_once()
    assert connections.call_args.args[2] == 7
    assert connections.call_args.kwargs == {"delegated": True}
    assert child.connections is connections.return_value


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
