"""Sharing replaced agent unlisting. The route is gone; the responses keep
is_listed, always true, for released CLI and Terraform versions."""

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.test_models import DATestUser


def test_the_listed_route_is_gone(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    persona = PersonaManager.create(user_performing_action=admin_user)

    response = client.patch(
        f"{API_SERVER_URL}/admin/persona/{persona.id}/listed",
        json={"is_listed": False},
        headers=admin_user.headers,
    )
    assert response.status_code == 404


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
