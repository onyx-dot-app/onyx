"""A chat root narrates only while an agent of the current user turn has not
finished: not for itself, its finished agents, or agents of earlier turns
that still run. The check reads the directory and registers nothing."""

import pytest

from onyx.agents.agent_coordination import AgentCoordinator
from onyx.agents.models import AgentInfo, RunStatus
from tests.unit.onyx.agents.fakes import FakeAgentDirectory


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


ROOT = _agent("root", parent_id=None)


@pytest.mark.parametrize(
    ("agents", "active"),
    [
        ((ROOT,), False),
        ((ROOT, _agent("done", status=RunStatus.COMPLETE)), False),
        ((ROOT, _agent("earlier", current_turn=False)), False),
        ((ROOT, _agent("research")), True),
        # An agent that waits for the user's approval has not finished.
        ((ROOT, _agent("asking", status=RunStatus.SUSPENDED)), True),
    ],
)
def test_current_turn_agents_active(
    agents: tuple[AgentInfo, ...], active: bool
) -> None:
    coordinator = AgentCoordinator(
        directory=FakeAgentDirectory(list_agents=lambda: list(agents))
    )
    assert coordinator.current_turn_agents_active() is active
    assert coordinator.registrations() == []


def test_without_a_directory_no_agents_are_active() -> None:
    assert AgentCoordinator().current_turn_agents_active() is False
