"""Agents use the install settings of plugins: Required, On by default and
Available, for the organization and for each group. A pin adds an agent, and
Disable removes its pin. The `@` list still holds every agent the user can
use."""

import os
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pytest

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import PluginInstallationPolicy
from onyx.db.models import User__PinnedPersona
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import DATestUser

REQUIRED = PluginInstallationPolicy.REQUIRED
DEFAULT = PluginInstallationPolicy.DEFAULT


def _states(user: DATestUser) -> dict[int, dict[str, Any]]:
    response = client.get(f"{API_SERVER_URL}/persona/states", headers=user.headers)
    response.raise_for_status()
    return {state["persona_id"]: state for state in response.json()}


def _set_preference(user: DATestUser, persona_id: int, enabled: bool) -> int:
    return client.put(
        f"{API_SERVER_URL}/persona/{persona_id}/preference",
        json={"enabled": enabled},
        headers=user.headers,
    ).status_code


def _set_policy(
    admin: DATestUser,
    persona_id: int,
    policy: PluginInstallationPolicy | None = None,
    group_settings: list[dict[str, Any]] | None = None,
) -> None:
    client.patch(
        f"{API_SERVER_URL}/admin/persona/{persona_id}/installation-policy",
        json={
            "installation_policy": policy,
            "group_settings": group_settings or [],
        },
        headers=admin.headers,
    ).raise_for_status()


def _pin(user: DATestUser, persona_ids: list[int]) -> list[int]:
    response = client.patch(
        f"{API_SERVER_URL}/user/pinned-assistants",
        json={"ordered_assistant_ids": persona_ids},
        headers=user.headers,
    )
    response.raise_for_status()
    return response.json()["ordered_assistant_ids"]


def _pins(user: DATestUser) -> list[int]:
    return UserManager.get_user_info(user).preferences.pinned_assistants or []


def _listed_ids(user: DATestUser) -> set[int]:
    response = client.get(f"{API_SERVER_URL}/persona", headers=user.headers)
    response.raise_for_status()
    return {persona["id"] for persona in response.json()}


@pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="User groups are enterprise only",
)
def test_group_setting_wins_for_members_only(
    admin_user: DATestUser, user_factory: Callable[[], DATestUser]
) -> None:
    member = user_factory()
    outsider = user_factory()
    group = UserGroupManager.create(
        user_performing_action=admin_user, user_ids=[member.id]
    )
    agent = PersonaManager.create(user_performing_action=admin_user, is_public=True)

    _set_policy(
        admin_user,
        agent.id,
        group_settings=[{"group_id": group.id, "installation_policy": REQUIRED}],
    )

    member_state = _states(member)[agent.id]
    assert member_state["installation_policy"] == REQUIRED
    assert member_state["active"] is True
    assert member_state["can_toggle"] is False
    outsider_state = _states(outsider)[agent.id]
    assert outsider_state["installation_policy"] == "AVAILABLE"
    assert outsider_state["active"] is False

    # Null removes the group's setting, and the member gets the organization
    # setting again.
    _set_policy(
        admin_user,
        agent.id,
        group_settings=[{"group_id": group.id, "installation_policy": None}],
    )
    assert _states(member)[agent.id]["installation_policy"] == "AVAILABLE"


def test_user_choice_under_each_setting(
    admin_user: DATestUser, user_factory: Callable[[], DATestUser]
) -> None:
    user = user_factory()
    agent = PersonaManager.create(user_performing_action=admin_user, is_public=True)

    # Available: not added, and `@` still lists it.
    assert _states(user)[agent.id]["active"] is False
    assert agent.id in _listed_ids(user)

    _set_policy(admin_user, agent.id, DEFAULT)
    assert _states(user)[agent.id]["active"] is True
    assert _set_preference(user, agent.id, False) == 200
    assert _states(user)[agent.id]["active"] is False
    assert agent.id in _listed_ids(user)

    _set_policy(admin_user, agent.id, REQUIRED)
    assert _set_preference(user, agent.id, False) == 400
    assert _states(user)[agent.id]["active"] is True

    response = client.patch(
        f"{API_SERVER_URL}/admin/persona/{agent.id}/installation-policy",
        json={"installation_policy": "NOT_AVAILABLE"},
        headers=admin_user.headers,
    )
    assert response.status_code == 400


def test_pin_adds_and_disable_unpins(
    admin_user: DATestUser, user_factory: Callable[[], DATestUser]
) -> None:
    user = user_factory()
    first = PersonaManager.create(user_performing_action=admin_user, is_public=True)
    second = PersonaManager.create(user_performing_action=admin_user, is_public=True)
    assert _states(user)[first.id]["active"] is False

    _pin(user, [first.id, second.id])

    states = _states(user)
    assert states[first.id]["active"] is True
    assert states[second.id]["active"] is True

    assert _set_preference(user, first.id, False) == 200

    assert _pins(user) == [second.id]
    assert _states(user)[first.id]["active"] is False

    # A list sent before the Disable does not bring the agent back, and the
    # response names the pins the server kept.
    assert _pin(user, [first.id, second.id]) == [second.id]
    assert _pins(user) == [second.id]
    assert _states(user)[first.id]["active"] is False

    # Once an admin makes it Required, the saved Disable no longer blocks a pin.
    _set_policy(admin_user, first.id, REQUIRED)
    _pin(user, [second.id, first.id])
    assert _pins(user) == [second.id, first.id]


def test_private_agent_is_on_for_its_creator_only(
    admin_user: DATestUser, user_factory: Callable[[], DATestUser]
) -> None:
    other = user_factory()
    agent = PersonaManager.create(user_performing_action=admin_user, is_public=False)

    # A new agent is on for its creator.
    assert _states(admin_user)[agent.id]["active"] is True
    assert agent.id not in _states(other)
    assert _set_preference(other, agent.id, True) == 404
    assert _set_preference(admin_user, agent.id, False) == 200
    assert _states(admin_user)[agent.id]["active"] is False


def _bulk(admin: DATestUser, body: dict[str, Any]) -> dict[str, Any]:
    response = client.post(
        f"{API_SERVER_URL}/admin/agents/bulk", json=body, headers=admin.headers
    )
    response.raise_for_status()
    return response.json()


def test_bulk_sets_access_and_deletes(
    admin_user: DATestUser, user_factory: Callable[[], DATestUser]
) -> None:
    member = user_factory()
    first = PersonaManager.create(user_performing_action=admin_user, is_public=True)
    second = PersonaManager.create(user_performing_action=admin_user, is_public=True)

    result = _bulk(
        admin_user,
        {
            "action": "share",
            "persona_ids": [first.id, second.id, 0],
            "sharing": {"installation_policy": REQUIRED},
        },
    )
    assert result["succeeded"] == [first.id, second.id]
    # The built-in Assistant cannot be changed; the others still are.
    assert [failure["persona_id"] for failure in result["failed"]] == [0]
    states = _states(member)
    assert states[first.id]["installation_policy"] == REQUIRED
    assert states[second.id]["active"] is True

    result = _bulk(
        admin_user,
        {"action": "share", "persona_ids": [first.id], "sharing": {"is_public": False}},
    )
    assert result["succeeded"] == [first.id]
    assert first.id not in _listed_ids(member)

    result = _bulk(admin_user, {"action": "delete", "persona_ids": [second.id]})
    assert result == {"succeeded": [second.id], "failed": []}
    assert second.id not in _listed_ids(member)


def test_bulk_share_reports_a_missing_recipient(admin_user: DATestUser) -> None:
    first = PersonaManager.create(user_performing_action=admin_user, is_public=True)
    second = PersonaManager.create(user_performing_action=admin_user, is_public=True)
    missing_user_id = str(uuid4())

    result = _bulk(
        admin_user,
        {
            "action": "share",
            "persona_ids": [first.id, second.id],
            "sharing": {
                "user_shares": [{"user_id": missing_user_id, "permission": "VIEWER"}]
            },
        },
    )
    assert result["succeeded"] == []
    assert [failure["persona_id"] for failure in result["failed"]] == [
        first.id,
        second.id,
    ]


def test_a_pin_written_by_an_old_pod_counts_as_added(
    admin_user: DATestUser, user_factory: Callable[[], DATestUser]
) -> None:
    """During a rolling deploy an old pod writes only the pin row, with no
    preference row. The agent must then show as on, as it shows as pinned."""
    member = user_factory()
    agent = PersonaManager.create(user_performing_action=admin_user, is_public=True)
    assert _states(member)[agent.id]["active"] is False

    with get_session_with_current_tenant() as db_session:
        db_session.add(
            User__PinnedPersona(user_id=member.id, persona_id=agent.id, display_order=0)
        )
        db_session.commit()

    assert _states(member)[agent.id]["active"] is True
