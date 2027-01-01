"""Sharing replaced agent unlisting. The responses keep is_listed, always
true, for released CLI and Terraform versions. The deprecated listed route
stays for released Terraform providers: unlisting makes an agent private,
and listing changes nothing."""

import os
from collections.abc import Callable
from typing import Any

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import DATestUser

_EE = os.environ.get("RUN_EE_TESTS", "").lower() == "true"


def _set_listed(user: DATestUser, persona_id: int, is_listed: bool) -> int:
    return client.patch(
        f"{API_SERVER_URL}/admin/persona/{persona_id}/listed",
        json={"is_listed": is_listed},
        headers=user.headers,
    ).status_code


def _agent(admin: DATestUser, persona_id: int) -> dict[str, Any]:
    response = client.get(
        f"{API_SERVER_URL}/persona/{persona_id}", headers=admin.headers
    )
    response.raise_for_status()
    return response.json()


def _can_use(user: DATestUser, persona_id: int) -> bool:
    return (
        client.get(
            f"{API_SERVER_URL}/persona/{persona_id}", headers=user.headers
        ).status_code
        == 200
    )


def test_unlisting_a_public_shared_agent_makes_it_private(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    user_factory: Callable[[], DATestUser],
) -> None:
    shared_user = user_factory()
    group_member = user_factory()
    outsider = user_factory()
    group_ids = (
        [
            UserGroupManager.create(
                user_performing_action=admin_user, user_ids=[group_member.id]
            ).id
        ]
        if _EE
        else []
    )
    persona = PersonaManager.create(
        user_performing_action=admin_user,
        is_public=True,
        users=[shared_user.id],
        groups=group_ids,
    )
    assert _can_use(outsider, persona.id)
    assert _can_use(shared_user, persona.id)

    assert _set_listed(admin_user, persona.id, False) == 200

    agent = _agent(admin_user, persona.id)
    assert agent["is_public"] is False
    assert agent["users"] == []
    assert agent["groups"] == []
    assert agent["is_listed"] is True
    assert not _can_use(outsider, persona.id)
    assert not _can_use(shared_user, persona.id)
    if _EE:
        assert not _can_use(group_member, persona.id)
    # Listing changes nothing: the agent stays private.
    assert _set_listed(admin_user, persona.id, True) == 200
    assert _agent(admin_user, persona.id)["is_public"] is False
    assert not _can_use(outsider, persona.id)


def test_each_agent_response_says_is_listed_true(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    persona = PersonaManager.create(user_performing_action=admin_user)

    # FullPersonaSnapshot, MinimalPersonaSnapshot and PersonaSnapshot.
    full = client.get(
        f"{API_SERVER_URL}/persona/{persona.id}", headers=admin_user.headers
    )
    full.raise_for_status()
    assert full.json()["is_listed"] is True
    for path in ("/persona", "/admin/persona"):
        response = client.get(f"{API_SERVER_URL}{path}", headers=admin_user.headers)
        response.raise_for_status()
        agents = response.json()
        rows = agents["items"] if isinstance(agents, dict) else agents
        row = next(agent for agent in rows if agent["id"] == persona.id)
        assert row["is_listed"] is True, path
