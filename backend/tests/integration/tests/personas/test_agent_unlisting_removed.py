"""Sharing replaced agent unlisting, so the route and the field are gone."""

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

    agent = client.get(
        f"{API_SERVER_URL}/persona/{persona.id}", headers=admin_user.headers
    )
    agent.raise_for_status()
    assert "is_listed" not in agent.json()
