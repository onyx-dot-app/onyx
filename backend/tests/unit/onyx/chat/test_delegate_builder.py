"""A delegated agent's child runs on the root's sandbox turn, so it sees the
chat's file copies and the turn copies the agent's files, and the run store
gets its tools for approvals."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.chat import execution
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
    registered: list[Any] = []

    child = execution._delegate_builder(
        MagicMock(),
        MagicMock(),
        [root_tool],
        lambda owner, tools: registered.append((owner, list(tools))),
    )("agent:5")

    assert built["sandbox_turn"] is turn
    turn.add_vm_chat_files.assert_called_once_with(agent_files)
    assert registered == [("agent:5", [child_tool])]
    assert child.tools == [child_tool]
