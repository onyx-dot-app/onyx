"""A save of one tab of an agent's page sends only that tab's fields
(`PATCH /persona/{id}/fields`), so it keeps the fields that the editor cannot
read, such as a model the editor cannot use."""

import json

from sqlalchemy import update

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import Persona
from onyx.integrations.models import ActionSettings, LinkValue
from onyx.tools.constants import OPEN_URL_TOOL_ID
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.integration_rows import link_persona
from tests.integration.common_utils.managers.integration import IntegrationManager
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.managers.tool import ToolManager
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


_PING_SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "Ping", "description": "Ping", "version": "1.0.0"},
    "servers": [{"url": "https://example.com"}],
    "paths": {
        "/ping": {
            "get": {
                "operationId": "ping",
                "summary": "Ping the service",
                "responses": {"200": {"description": "OK"}},
            }
        }
    },
}


def test_a_built_in_tool_toggle_keeps_the_integration_links(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    """A tool change without link changes keeps the agent's OpenAPI
    integration and its settings."""
    integration_id = IntegrationManager.create(
        {
            "name": "ping-patch-fields",
            "description": "Ping a service",
            "auth_mode": "none",
            "auth_method": None,
            "config": {"shape": "openapi", "openapi_document": json.dumps(_PING_SPEC)},
        },
        admin_user,
    ).id
    open_url_id = next(
        tool.id
        for tool in ToolManager.list_tools(user_performing_action=admin_user)
        if tool.in_code_tool_id == OPEN_URL_TOOL_ID
    )
    persona = PersonaManager.create(
        user_performing_action=admin_user, tool_ids=[open_url_id]
    )
    link_persona(persona.id, integration_id, ActionSettings(default=LinkValue.ASK))

    client.patch(
        f"{API_SERVER_URL}/persona/{persona.id}/fields",
        json={"remove_tool_ids": [open_url_id]},
        headers=admin_user.headers,
    ).raise_for_status()

    stored = _agent(persona.id, admin_user)
    assert open_url_id not in [tool["id"] for tool in stored["tools"]]
    links = {link["integration_id"]: link for link in stored["integrations"]}
    assert integration_id in links
    assert links[integration_id]["action_settings"]["default"] == "ask"


def test_a_rename_keeps_a_stored_null_prompt(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    """An old agent can store null prompts (it uses the default prompt). A
    save that does not send the prompts keeps them null."""
    persona = PersonaManager.create(user_performing_action=admin_user)
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(Persona)
            .where(Persona.id == persona.id)
            .values(system_prompt=None, task_prompt=None)
        )
        db_session.commit()

    client.patch(
        f"{API_SERVER_URL}/persona/{persona.id}/fields",
        json={"name": "Renamed agent"},
        headers=admin_user.headers,
    ).raise_for_status()

    with get_session_with_current_tenant() as db_session:
        stored = db_session.get_one(Persona, persona.id)
        assert stored.name == "Renamed agent"
        assert stored.system_prompt is None
        assert stored.task_prompt is None


def test_only_the_model_cutoff_and_starters_take_null(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    persona = PersonaManager.create(
        user_performing_action=admin_user, system_prompt="Old instructions"
    )
    client.patch(
        f"{API_SERVER_URL}/persona/{persona.id}/fields",
        json={"starter_messages": [{"name": "Hi", "message": "Hi"}]},
        headers=admin_user.headers,
    ).raise_for_status()
    for field in ("name", "system_prompt", "add_tool_ids", "allow_delegation"):
        response = client.patch(
            f"{API_SERVER_URL}/persona/{persona.id}/fields",
            json={field: None},
            headers=admin_user.headers,
        )
        assert response.status_code == 422, (field, response.text)
    # Removing the last conversation starter sends null, which clears them.
    client.patch(
        f"{API_SERVER_URL}/persona/{persona.id}/fields",
        json={"search_start_date": None, "starter_messages": None},
        headers=admin_user.headers,
    ).raise_for_status()
    stored = _agent(persona.id, admin_user)
    assert stored["system_prompt"] == "Old instructions"
    assert not stored["starter_messages"]


def test_a_mixed_save_that_fails_saves_nothing(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    """Edit mode saves the changes of every tab in one request. The
    integration part fails after the prompt part is applied, and the prompt
    stays as stored."""
    persona = PersonaManager.create(
        user_performing_action=admin_user,
        description="Answers billing questions",
        system_prompt="Old instructions",
    )

    response = client.patch(
        f"{API_SERVER_URL}/persona/{persona.id}/fields",
        json={
            "description": "Answers every question",
            "system_prompt": "New instructions",
            "set_integrations": [
                {
                    "integration_id": 999_999,
                    "action_settings": {"default": "ask"},
                }
            ],
        },
        headers=admin_user.headers,
    )
    assert response.status_code == 400, response.text

    stored = _agent(persona.id, admin_user)
    assert stored["system_prompt"] == "Old instructions"
    assert stored["description"] == "Answers billing questions"


def _built_in_tool_id(user: DATestUser, in_code_tool_id: str) -> int:
    return next(
        tool.id
        for tool in ToolManager.list_tools(user_performing_action=user)
        if tool.in_code_tool_id == in_code_tool_id
    )


def test_a_tool_change_keeps_another_editors_tool_change(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    """Two edit sessions open on the same agent. One turns Open URL off and
    saves; the other then turns Web Search on. Open URL stays off."""
    client.post(
        f"{API_SERVER_URL}/admin/web-search/search-providers",
        json={
            "name": "Tool change search",
            "provider_type": "exa",
            "api_key": "test-key",
            "api_key_changed": True,
            "activate": True,
        },
        headers=admin_user.headers,
    ).raise_for_status()
    open_url_id = _built_in_tool_id(admin_user, OPEN_URL_TOOL_ID)
    web_search_id = _built_in_tool_id(admin_user, "WebSearchTool")
    persona = PersonaManager.create(
        user_performing_action=admin_user, tool_ids=[open_url_id]
    )

    client.patch(
        f"{API_SERVER_URL}/persona/{persona.id}/fields",
        json={"remove_tool_ids": [open_url_id]},
        headers=admin_user.headers,
    ).raise_for_status()
    client.patch(
        f"{API_SERVER_URL}/persona/{persona.id}/fields",
        json={"add_tool_ids": [web_search_id]},
        headers=admin_user.headers,
    ).raise_for_status()

    tools = [tool["id"] for tool in _agent(persona.id, admin_user)["tools"]]
    assert web_search_id in tools
    assert open_url_id not in tools


def test_a_link_change_keeps_another_editors_link_change(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    """Two edit sessions change two different integrations of an agent. Each
    save keeps the other's change."""
    first, second = (
        IntegrationManager.create(
            {
                "name": f"ping-links-{index}",
                "description": "Ping a service",
                "auth_mode": "none",
                "auth_method": None,
                "config": {
                    "shape": "openapi",
                    "openapi_document": json.dumps(_PING_SPEC),
                },
            },
            admin_user,
        ).id
        for index in (1, 2)
    )
    persona = PersonaManager.create(user_performing_action=admin_user)
    link_persona(persona.id, first, ActionSettings(default=LinkValue.ASK))
    link_persona(persona.id, second, ActionSettings(default=LinkValue.ASK))

    for integration_id in (first, second):
        client.patch(
            f"{API_SERVER_URL}/persona/{persona.id}/fields",
            json={
                "set_integrations": [
                    {
                        "integration_id": integration_id,
                        "action_settings": {"default": "allow"},
                    }
                ]
            },
            headers=admin_user.headers,
        ).raise_for_status()

    links = {
        link["integration_id"]: link["action_settings"]["default"]
        for link in _agent(persona.id, admin_user)["integrations"]
    }
    assert links == {first: "allow", second: "allow"}


def test_a_create_with_null_prompts_does_not_reuse_a_deleted_agents_prompts(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    """A create can reuse the row of a deleted agent with the same name. Null
    prompts and tools on a create mean none, not the deleted agent's."""
    old = PersonaManager.create(
        user_performing_action=admin_user,
        name="Recycled agent",
        system_prompt="Old instructions",
        task_prompt="Old reminders",
    )
    PersonaManager.delete(old, user_performing_action=admin_user)

    response = client.post(
        f"{API_SERVER_URL}/persona",
        json={
            "name": "Recycled agent",
            "description": "",
            "system_prompt": None,
            "task_prompt": None,
            "datetime_aware": False,
            "document_set_ids": [],
            "users": [],
            "groups": [],
            "starter_messages": None,
            "is_public": False,
        },
        headers=admin_user.headers,
    )
    response.raise_for_status()

    stored = _agent(response.json()["id"], admin_user)
    assert stored["system_prompt"] == ""
    assert stored["task_prompt"] == ""
