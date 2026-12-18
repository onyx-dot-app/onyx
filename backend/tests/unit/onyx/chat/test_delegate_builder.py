"""A delegated agent's child runs on the root's sandbox turn, so it sees the
chat's file copies, and the run store gets its tools for approvals."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.chat import execution
from onyx.chat.run_store import _approves_another_action
from onyx.tools.tool_implementations.sandbox.sandbox_tools import SANDBOX_TOOLS


def test_a_delegated_child_uses_the_roots_sandbox_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn = MagicMock()
    root_tool = next(iter(SANDBOX_TOOLS.values())).tools[0](turn)
    child_tool = MagicMock()
    built: dict[str, Any] = {}

    def construct(*_args: Any, **kwargs: Any) -> tuple[list[Any], None, None]:
        built.update(kwargs)
        return [child_tool], None, None

    monkeypatch.setattr(
        execution,
        "delegated_child_setup",
        lambda *_args: (MagicMock(), MagicMock(), MagicMock()),
    )
    monkeypatch.setattr(execution, "construct_chat_tools", construct)
    monkeypatch.setattr(execution, "load_settings", MagicMock())
    registered: list[Any] = []

    child = execution._delegate_builder(
        MagicMock(), MagicMock(), [root_tool], registered.extend
    )("agent:5")

    assert built["sandbox_turn"] is turn
    assert child.tools == registered == [child_tool]


def test_an_approval_matches_any_action_of_its_tool_name() -> None:
    """A delegated agent's tool can have a root tool's name and another action."""
    identities = {"mcp__crm__lookup": {1, 2}}
    approval = MagicMock(tool_name="mcp__crm__lookup", integration_action_id=2)
    assert not _approves_another_action(approval, identities)
    approval.integration_action_id = 3
    assert _approves_another_action(approval, identities)
