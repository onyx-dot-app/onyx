"""The chat's agent and another agent's open connect card
(`connector_tools._asked_by_other_agents`)."""

from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.chat.connections import CardAgent
from onyx.db.chat_connections import ConnectOffer
from onyx.integrations.models import ChatApps
from onyx.skills.naming import called_persona_id
from onyx.tools.tool_implementations.connectors import connector_tools
from onyx.tools.tool_implementations.question.models import ConnectTarget

ORDERS = 5


def _held(agent: CardAgent | None, loaded: frozenset[int]) -> dict[str, str]:
    offer = ConnectOffer(
        request_id=uuid4(),
        target=ConnectTarget(integration_id=ORDERS, name="Orders", agent_id=7),
        outcome=None,
        connected=False,
    )
    entry = MagicMock(id=f"integration:{ORDERS}", integration_id=ORDERS)
    turn = MagicMock(agent_id=None)
    with (
        patch.object(connector_tools, "get_chat_session_by_id"),
        patch.object(connector_tools, "list_offers", return_value=[offer]),
        patch.object(connector_tools, "card_agent", return_value=agent),
        patch.object(
            connector_tools, "chat_apps", return_value=ChatApps(loaded=loaded)
        ),
    ):
        return connector_tools._asked_by_other_agents(MagicMock(), turn, [entry])


@pytest.mark.parametrize(
    ("agent", "loaded", "held"),
    [
        (CardAgent(name="Sales", path="/root/agent-7-1"), frozenset({ORDERS}), True),
        # The user can no longer use the agent, or its links lost the app:
        # its card cannot be connected, so the chat's agent may offer one.
        (None, frozenset({ORDERS}), False),
        (CardAgent(name="Sales", path="/root/agent-7-1"), frozenset(), False),
    ],
)
def test_only_a_card_that_can_be_connected_holds_its_app(
    agent: CardAgent | None, loaded: frozenset[int], held: bool
) -> None:
    assert bool(_held(agent, loaded)) is held


def test_onyxs_own_id_names_the_agent_of_its_child() -> None:
    assert called_persona_id("mention:0") == 0
    assert called_persona_id("agent:0") == 0
