from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.test_models import DATestUser


def _list_minimal_personas(user: DATestUser) -> list[dict]:
    response = client.get(
        f"{API_SERVER_URL}/persona",
        headers=user.headers,
        cookies=user.cookies,
    )
    response.raise_for_status()
    return response.json()


def _share_persona(
    persona_id: int, user_ids: list[str], acting_user: DATestUser
) -> None:
    response = client.patch(
        f"{API_SERVER_URL}/persona/{persona_id}/share",
        json={"user_ids": user_ids},
        headers=acting_user.headers,
        cookies=acting_user.cookies,
    )
    response.raise_for_status()


def test_persona_create_update_share_delete(
    admin_user: DATestUser,
    basic_user: DATestUser,
) -> None:
    expected_persona = PersonaManager.create(user_performing_action=admin_user)
    PersonaManager.verify(expected_persona, user_performing_action=admin_user)

    updated_persona = PersonaManager.edit(
        expected_persona,
        name=f"updated-{expected_persona.name}",
        description=f"updated-{expected_persona.description}",
        is_public=False,
        user_performing_action=admin_user,
    )
    assert PersonaManager.verify(updated_persona, user_performing_action=admin_user)

    creator_minimals = _list_minimal_personas(admin_user)
    assert any(p["id"] == updated_persona.id for p in creator_minimals)

    other_minimals_before = _list_minimal_personas(basic_user)
    assert all(p["id"] != updated_persona.id for p in other_minimals_before)

    _share_persona(updated_persona.id, [basic_user.id], admin_user)
    other_minimals_after = _list_minimal_personas(basic_user)
    assert any(p["id"] == updated_persona.id for p in other_minimals_after)

    # Delete persona and verify it no longer appears in lists
    assert PersonaManager.delete(updated_persona, user_performing_action=admin_user)

    # After deletion, list should not include it for either user
    creator_minimals_after_delete = _list_minimal_personas(admin_user)
    assert all(p["id"] != updated_persona.id for p in creator_minimals_after_delete)

    regular_minimals_after_delete = _list_minimal_personas(basic_user)
    assert all(p["id"] != updated_persona.id for p in regular_minimals_after_delete)
