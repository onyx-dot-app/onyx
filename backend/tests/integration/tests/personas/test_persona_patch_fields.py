"""A save of one tab of an agent's page sends only that tab's fields
(`PATCH /persona/{id}/fields`), so it keeps the fields that the editor cannot
read, such as a model the editor cannot use."""

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.test_models import DATestUser


def _agent(persona_id: int, user: DATestUser) -> dict:
    response = client.get(
        f"{API_SERVER_URL}/persona/{persona_id}", headers=user.headers
    )
    response.raise_for_status()
    return response.json()


def test_a_tab_save_keeps_a_model_hidden_from_the_editor(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    basic_user: DATestUser,
) -> None:
    LLMProviderManager.create(
        name="default-provider",
        is_public=True,
        set_as_default=True,
        default_model_name="gpt-6-luna",
        user_performing_action=admin_user,
    )
    # A provider that only admins can use.
    hidden = LLMProviderManager.create(
        is_public=False, set_as_default=False, user_performing_action=admin_user
    )
    model_id = hidden.model_configuration_ids[0]
    persona = PersonaManager.create(
        user_performing_action=admin_user,
        description="Answers billing questions",
        system_prompt="Old instructions",
        default_model_configuration_id=model_id,
    )
    client.patch(
        f"{API_SERVER_URL}/persona/{persona.id}/share",
        json={"user_shares": [{"user_id": basic_user.id, "permission": "EDITOR"}]},
        headers=admin_user.headers,
    ).raise_for_status()
    assert _agent(persona.id, basic_user)["default_model_configuration_id"] is None

    response = client.patch(
        f"{API_SERVER_URL}/persona/{persona.id}/fields",
        json={"system_prompt": "New instructions"},
        headers=basic_user.headers,
    )
    response.raise_for_status()

    stored = _agent(persona.id, admin_user)
    assert stored["system_prompt"] == "New instructions"
    assert stored["default_model_configuration_id"] == model_id
    assert stored["description"] == "Answers billing questions"

    # A field sent as null takes null: the editor can reset the model.
    client.patch(
        f"{API_SERVER_URL}/persona/{persona.id}/fields",
        json={"default_model_configuration_id": None},
        headers=admin_user.headers,
    ).raise_for_status()
    stored = _agent(persona.id, admin_user)
    assert stored["default_model_configuration_id"] is None
    assert stored["system_prompt"] == "New instructions"


def test_a_user_who_cannot_edit_the_agent_cannot_save_a_tab(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    basic_user: DATestUser,
) -> None:
    persona = PersonaManager.create(
        user_performing_action=admin_user, system_prompt="Old instructions"
    )
    response = client.patch(
        f"{API_SERVER_URL}/persona/{persona.id}/fields",
        json={"system_prompt": "New instructions"},
        headers=basic_user.headers,
    )
    assert response.status_code in (403, 404), response.text
    assert _agent(persona.id, admin_user)["system_prompt"] == "Old instructions"


def test_a_tab_save_keeps_a_tool_that_became_unavailable(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    """A save that does not change the tools keeps them as stored, also a
    built-in tool that an admin turned off since, so a rename or an
    Instructions save does not fail on it."""
    provider = client.post(
        f"{API_SERVER_URL}/admin/web-search/search-providers",
        json={
            "name": "Patch fields search",
            "provider_type": "exa",
            "api_key": "test-key",
            "api_key_changed": True,
            "activate": True,
        },
        headers=admin_user.headers,
    )
    provider.raise_for_status()
    provider_id = provider.json()["id"]
    tools = client.get(f"{API_SERVER_URL}/tool", headers=admin_user.headers)
    tools.raise_for_status()
    web_search_id = next(
        tool["id"]
        for tool in tools.json()
        if tool["in_code_tool_id"] == "WebSearchTool"
    )
    persona = PersonaManager.create(
        user_performing_action=admin_user,
        system_prompt="Old instructions",
        tool_ids=[web_search_id],
    )
    client.post(
        f"{API_SERVER_URL}/admin/web-search/search-providers/{provider_id}/deactivate",
        headers=admin_user.headers,
    ).raise_for_status()

    response = client.patch(
        f"{API_SERVER_URL}/persona/{persona.id}/fields",
        json={"system_prompt": "New instructions"},
        headers=admin_user.headers,
    )
    response.raise_for_status()

    stored = _agent(persona.id, admin_user)
    assert stored["system_prompt"] == "New instructions"
    assert web_search_id in [tool["id"] for tool in stored["tools"]]
