"""An agent that Onyx calls shows connect cards for the integrations that
its own links give it, though the chat's tool options leave them out. The
card saves the agent, and Connect checks that agent's links and that the user
can still use the agent. The chat's own cards do not change."""

from contextlib import nullcontext
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.agents.tools import ToolInvocation
from onyx.chat import connections
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import chat_tools
from onyx.integrations.models import ChatApps, DirectoryEntry, DirectoryState
from onyx.llm.cancellation import CancellationSignal
from onyx.tools.tool_implementations.connectors import connector_tools
from onyx.tools.tool_implementations.connectors.connector_tools import (
    ConnectorTurn,
    _open_offer,
)
from onyx.tools.tool_implementations.question.models import ConnectTarget

AGENT_ID = 5
ORDERS_ID = 9


def _orders(agent_id: int | None = AGENT_ID) -> ConnectTarget:
    return ConnectTarget(integration_id=ORDERS_ID, name="Orders", agent_id=agent_id)


def test_a_called_agents_apps_use_its_links_and_not_the_chats_tool_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    linked: list[int] = []
    tool_options = MagicMock()
    # The user's tool choices for Onyx allow no integration.
    tool_options.allowed_integrations.return_value = {}
    monkeypatch.setattr(
        chat_tools,
        "list_persona_link_settings",
        lambda _db, persona_id: linked.append(persona_id) or {},
    )
    monkeypatch.setattr(
        chat_tools, "get_saved_tool_options", lambda *_args: tool_options
    )
    monkeypatch.setattr(
        chat_tools,
        "chat_integrations",
        lambda _db, _user, persona_id, *_args: (
            {ORDERS_ID: MagicMock()} if persona_id == AGENT_ID else {}
        ),
    )
    monkeypatch.setattr(chat_tools, "card_chat_integrations", lambda *_a, **_k: {})
    chat = MagicMock(persona_id=DEFAULT_PERSONA_ID, id=uuid4())

    assert chat_tools.chat_apps(MagicMock(), MagicMock(), chat).connectable == set()
    apps = chat_tools.chat_apps(MagicMock(), MagicMock(), chat, AGENT_ID)

    assert apps.loaded == {ORDERS_ID}
    assert linked == [DEFAULT_PERSONA_ID, AGENT_ID]


def test_a_called_agents_directory_and_cards_use_its_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn = ConnectorTurn(MagicMock(), uuid4(), AGENT_ID)
    apps = ChatApps(loaded=frozenset({ORDERS_ID}))
    chat_apps = MagicMock(return_value=apps)
    directory = MagicMock(return_value=[])
    monkeypatch.setattr(connector_tools, "chat_apps", chat_apps)
    monkeypatch.setattr(connector_tools, "directory_entries", directory)
    monkeypatch.setattr(connector_tools, "get_chat_session_by_id", MagicMock())
    monkeypatch.setattr(connector_tools, "list_offers", lambda *_args: [])
    monkeypatch.setattr(
        connector_tools,
        "get_session_with_current_tenant",
        lambda: nullcontext(MagicMock()),
    )

    turn.entries()

    assert chat_apps.call_args.args[3] == AGENT_ID
    assert directory.call_args.kwargs["apps"] is apps
    entry = DirectoryEntry(
        id=f"integration:{ORDERS_ID}",
        name="Orders",
        description="",
        sample_tools=[],
        state=DirectoryState.NOT_CONNECTED,
        enabled_in_chat=False,
        available_in_chat=True,
        may_suggest_unprompted=False,
        integration_id=ORDERS_ID,
    )
    with patch.object(
        connector_tools, "offer_apps__no_commit", return_value=({}, [])
    ) as offer:
        _open_offer(
            turn,
            ToolInvocation(
                call_id="call",
                arguments={},
                cancellation=CancellationSignal(),
                update=lambda _: None,
                run_id="42",
            ),
            [entry],
            (),
        )
    [target] = offer.call_args.kwargs["targets"]
    assert target.agent_id == AGENT_ID


@pytest.fixture
def answer(monkeypatch: pytest.MonkeyPatch) -> dict[str, MagicMock]:
    """The Connect answer with the agent's links giving Orders and the
    chat's links giving nothing."""
    mocks = {
        "check_chat_can_use": MagicMock(),
        "get_delegated_personas_for_user": MagicMock(return_value=[MagicMock()]),
        "lock_agent": MagicMock(),
        "resolve_question_requests__no_commit": MagicMock(return_value=True),
        "turn_on_after_connect__no_commit": MagicMock(),
        "resume_needs_integration_run__no_commit": MagicMock(),
    }
    for name, mock in mocks.items():
        monkeypatch.setattr(connections, name, mock)

    def chat_apps(*args: Any) -> ChatApps:
        agent_id = args[3] if len(args) > 3 else None
        return ChatApps(
            loaded=frozenset({ORDERS_ID}) if agent_id == AGENT_ID else frozenset()
        )

    monkeypatch.setattr(connections, "chat_apps", chat_apps)
    return mocks


def _connect(target: ConnectTarget) -> bool:
    return connections.answer_connect_card__no_commit(
        MagicMock(),
        MagicMock(),
        MagicMock(persona_id=DEFAULT_PERSONA_ID),
        uuid4(),
        target,
        connected=True,
        answers=[],
    )


def test_connect_on_a_called_agents_card_uses_the_agents_links(
    answer: dict[str, MagicMock],
) -> None:
    assert _connect(_orders())
    assert answer["turn_on_after_connect__no_commit"].call_args.args[2] == AGENT_ID


def test_connect_on_the_chats_card_keeps_the_chats_links(
    answer: dict[str, MagicMock],
) -> None:
    with pytest.raises(OnyxError):
        _connect(_orders(None))
    answer["resolve_question_requests__no_commit"].assert_not_called()


def test_connect_on_a_card_of_an_agent_that_the_user_cannot_use_fails(
    answer: dict[str, MagicMock],
) -> None:
    answer["get_delegated_personas_for_user"].return_value = []

    with pytest.raises(OnyxError):
        _connect(_orders())
    answer["resolve_question_requests__no_commit"].assert_not_called()
