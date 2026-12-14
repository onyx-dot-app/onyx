"""The root narrates only while agents that the user's latest message started
still work: not for itself, its finished agents, or agents of earlier
messages that still run."""

from unittest.mock import Mock

import pytest

from onyx.agents.agent_coordination import AgentCoordinator
from onyx.agents.models import AgentInfo, RunStatus
from onyx.chat.execution import _turn_agents_working


def _agent(
    agent_id: str,
    *,
    parent_id: str | None = "root",
    status: RunStatus | None = RunStatus.RUNNING,
    current_turn: bool = True,
) -> AgentInfo:
    return AgentInfo(
        id=agent_id,
        path=f"/root/{agent_id}",
        parent_id=parent_id,
        description="",
        restoration_config=None,
        status=status,
        current_turn=current_turn,
    )


def _coordinator(*agents: AgentInfo) -> AgentCoordinator:
    coordinator = Mock(spec=AgentCoordinator)
    coordinator.discover_agents.return_value = list(agents)
    return coordinator


ROOT = _agent("root", parent_id=None)


@pytest.mark.parametrize(
    ("agents", "working"),
    [
        ((ROOT,), False),
        ((ROOT, _agent("done", status=RunStatus.COMPLETE)), False),
        ((ROOT, _agent("earlier", current_turn=False)), False),
        ((ROOT, _agent("research")), True),
        # Waiting for the user's approval is not finished work.
        ((ROOT, _agent("asking", status=RunStatus.SUSPENDED)), True),
    ],
)
def test_turn_agents_working(agents: tuple[AgentInfo, ...], working: bool) -> None:
    assert _turn_agents_working(_coordinator(*agents)) is working
