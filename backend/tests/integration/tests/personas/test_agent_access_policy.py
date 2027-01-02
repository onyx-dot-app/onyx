"""Agents use the install settings of plugins: Required, On by default and
Available, for the organization and for each group. A pin adds an agent, and
Disable removes its pin. The `@` list still holds every agent the user can
use."""

import os
from collections.abc import Callable
from uuid import uuid4

import httpx2
import pytest

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import PluginInstallationPolicy
from onyx.db.models import User__PinnedPersona
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import DATestUser

REQUIRED = PluginInstallationPolicy.REQUIRED
DEFAULT = PluginInstallationPolicy.DEFAULT


def _pins(user: DATestUser) -> list[int]:
    return UserManager.get_user_info(user).preferences.pinned_assistants or []


def _listed_ids(user: DATestUser) -> set[int]:
    return {persona.id for persona in PersonaManager.get_listed(user)}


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

    PersonaManager.set_installation_policy(
        agent.id,
        None,
        admin_user,
        group_settings=[{"group_id": group.id, "installation_policy": REQUIRED}],
    )

    member_state = PersonaManager.get_states(member)[agent.id]
    assert member_state.installation_policy == REQUIRED
    assert member_state.active is True
    assert member_state.can_toggle is False
    outsider_state = PersonaManager.get_states(outsider)[agent.id]
    assert outsider_state.installation_policy == "AVAILABLE"
    assert outsider_state.active is False

    # Null removes the group's setting, and the member gets the organization
    # setting again.
    PersonaManager.set_installation_policy(
        agent.id,
        None,
        admin_user,
        group_settings=[{"group_id": group.id, "installation_policy": None}],
    )
    assert (
        PersonaManager.get_states(member)[agent.id].installation_policy == "AVAILABLE"
    )


def test_user_choice_under_each_setting(
    admin_user: DATestUser, user_factory: Callable[[], DATestUser]
) -> None:
    user = user_factory()
    agent = PersonaManager.create(user_performing_action=admin_user, is_public=True)

    # Available: not added, and `@` still lists it.
    assert PersonaManager.get_states(user)[agent.id].active is False
    assert agent.id in _listed_ids(user)

    PersonaManager.set_installation_policy(agent.id, DEFAULT, admin_user)
    assert PersonaManager.get_states(user)[agent.id].active is True
    assert PersonaManager.set_preference(agent.id, False, user).status_code == 200
    assert PersonaManager.get_states(user)[agent.id].active is False
    assert agent.id in _listed_ids(user)

    PersonaManager.set_installation_policy(agent.id, REQUIRED, admin_user)
    assert PersonaManager.set_preference(agent.id, False, user).status_code == 400
    assert PersonaManager.get_states(user)[agent.id].active is True

    with pytest.raises(httpx2.HTTPStatusError) as error:
        PersonaManager.set_installation_policy(
            agent.id, PluginInstallationPolicy.NOT_AVAILABLE, admin_user
        )
    assert error.value.response.status_code == 400


def test_pin_adds_and_disable_unpins(
    admin_user: DATestUser, user_factory: Callable[[], DATestUser]
) -> None:
    user = user_factory()
    first = PersonaManager.create(user_performing_action=admin_user, is_public=True)
    second = PersonaManager.create(user_performing_action=admin_user, is_public=True)
    assert PersonaManager.get_states(user)[first.id].active is False

    UserManager.pin_agents([first.id, second.id], user)

    states = PersonaManager.get_states(user)
    assert states[first.id].active is True
    assert states[second.id].active is True

    assert PersonaManager.set_preference(first.id, False, user).status_code == 200

    assert _pins(user) == [second.id]
    assert PersonaManager.get_states(user)[first.id].active is False

    # A list sent before the Disable does not bring the agent back, and the
    # response names the pins the server kept.
    assert UserManager.pin_agents([first.id, second.id], user) == [second.id]
    assert _pins(user) == [second.id]
    assert PersonaManager.get_states(user)[first.id].active is False

    # Once an admin makes it Required, the saved Disable no longer blocks a pin.
    PersonaManager.set_installation_policy(first.id, REQUIRED, admin_user)
    UserManager.pin_agents([second.id, first.id], user)
    assert _pins(user) == [second.id, first.id]


def test_private_agent_is_on_for_its_creator_only(
    admin_user: DATestUser, user_factory: Callable[[], DATestUser]
) -> None:
    other = user_factory()
    agent = PersonaManager.create(user_performing_action=admin_user, is_public=False)

    # A new agent is on for its creator.
    assert PersonaManager.get_states(admin_user)[agent.id].active is True
    assert agent.id not in PersonaManager.get_states(other)
    assert PersonaManager.set_preference(agent.id, True, other).status_code == 404
    assert PersonaManager.set_preference(agent.id, False, admin_user).status_code == 200
    assert PersonaManager.get_states(admin_user)[agent.id].active is False


def test_bulk_sets_access_and_deletes(
    admin_user: DATestUser, user_factory: Callable[[], DATestUser]
) -> None:
    member = user_factory()
    first = PersonaManager.create(user_performing_action=admin_user, is_public=True)
    second = PersonaManager.create(user_performing_action=admin_user, is_public=True)

    result = PersonaManager.bulk(
        {
            "action": "share",
            "persona_ids": [first.id, second.id, 0],
            "sharing": {"installation_policy": REQUIRED},
        },
        admin_user,
    )
    assert result["succeeded"] == [first.id, second.id]
    # The built-in Assistant cannot be changed; the others still are.
    assert [failure["persona_id"] for failure in result["failed"]] == [0]
    states = PersonaManager.get_states(member)
    assert states[first.id].installation_policy == REQUIRED
    assert states[second.id].active is True

    result = PersonaManager.bulk(
        {"action": "share", "persona_ids": [first.id], "sharing": {"is_public": False}},
        admin_user,
    )
    assert result["succeeded"] == [first.id]
    assert first.id not in _listed_ids(member)

    result = PersonaManager.bulk(
        {"action": "delete", "persona_ids": [second.id]}, admin_user
    )
    assert result == {"succeeded": [second.id], "failed": []}
    assert second.id not in _listed_ids(member)


def test_bulk_share_reports_a_missing_recipient(admin_user: DATestUser) -> None:
    first = PersonaManager.create(user_performing_action=admin_user, is_public=True)
    second = PersonaManager.create(user_performing_action=admin_user, is_public=True)
    missing_user_id = str(uuid4())

    result = PersonaManager.bulk(
        {
            "action": "share",
            "persona_ids": [first.id, second.id],
            "sharing": {
                "user_shares": [{"user_id": missing_user_id, "permission": "VIEWER"}]
            },
        },
        admin_user,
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
    assert PersonaManager.get_states(member)[agent.id].active is False

    with get_session_with_current_tenant() as db_session:
        db_session.add(
            User__PinnedPersona(user_id=member.id, persona_id=agent.id, display_order=0)
        )
        db_session.commit()

    assert PersonaManager.get_states(member)[agent.id].active is True
