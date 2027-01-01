from typing import Any
from uuid import UUID, uuid4

import httpx2

from onyx.db.enums import PluginInstallationPolicy
from onyx.server.features.persona.models import (
    AgentUserState,
    FullPersonaSnapshot,
    MinimalPersonaSnapshot,
    PersonaUpsertRequest,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import (
    DATestPersona,
    DATestPersonaLabel,
    DATestUser,
)


class PersonaManager:
    @staticmethod
    def create(
        user_performing_action: DATestUser,
        name: str | None = None,
        description: str | None = None,
        system_prompt: str | None = None,
        task_prompt: str | None = None,
        is_public: bool = True,
        datetime_aware: bool = False,
        document_set_ids: list[int] | None = None,
        tool_ids: list[int] | None = None,
        default_model_configuration_id: int | None = None,
        users: list[str] | None = None,
        groups: list[int] | None = None,
        label_ids: list[int] | None = None,
        user_file_ids: list[str] | None = None,
        display_priority: int | None = None,
        installation_policy: PluginInstallationPolicy | None = None,
        allow_delegation: bool | None = None,
    ) -> DATestPersona:
        name = name or f"test-persona-{uuid4()}"
        description = description or f"Description for {name}"
        system_prompt = system_prompt or f"System prompt for {name}"
        task_prompt = task_prompt or f"Task prompt for {name}"

        persona_creation_request = PersonaUpsertRequest(
            name=name,
            description=description,
            system_prompt=system_prompt,
            task_prompt=task_prompt,
            datetime_aware=datetime_aware,
            is_public=is_public,
            document_set_ids=document_set_ids or [],
            tool_ids=tool_ids or [],
            default_model_configuration_id=default_model_configuration_id,
            users=[UUID(user) for user in (users or [])],
            groups=groups or [],
            label_ids=label_ids or [],
            user_file_ids=user_file_ids or [],
            display_priority=display_priority,
            allow_delegation=allow_delegation,
        )

        response = client.post(
            f"{API_SERVER_URL}/persona",
            json=persona_creation_request.model_dump(mode="json"),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        persona_data = response.json()
        if installation_policy is not None:
            PersonaManager.set_installation_policy(
                persona_data["id"], installation_policy, user_performing_action
            )

        return DATestPersona(
            id=persona_data["id"],
            name=name,
            description=description,
            is_public=is_public,
            system_prompt=system_prompt,
            task_prompt=task_prompt,
            datetime_aware=datetime_aware,
            document_set_ids=document_set_ids or [],
            tool_ids=tool_ids or [],
            default_model_configuration_id=default_model_configuration_id,
            users=users or [],
            groups=groups or [],
            label_ids=label_ids or [],
            installation_policy=(
                installation_policy or PluginInstallationPolicy.AVAILABLE
            ),
        )

    @staticmethod
    def set_installation_policy(
        persona_id: int,
        installation_policy: PluginInstallationPolicy | None,
        user_performing_action: DATestUser,
        group_settings: list[dict[str, Any]] | None = None,
    ) -> None:
        client.patch(
            f"{API_SERVER_URL}/admin/persona/{persona_id}/installation-policy",
            json={
                "installation_policy": installation_policy,
                "group_settings": group_settings or [],
            },
            headers=user_performing_action.headers,
        ).raise_for_status()

    @staticmethod
    def get_states(user_performing_action: DATestUser) -> dict[int, AgentUserState]:
        response = client.get(
            f"{API_SERVER_URL}/persona/states", headers=user_performing_action.headers
        )
        response.raise_for_status()
        states = [AgentUserState(**state) for state in response.json()]
        return {state.persona_id: state for state in states}

    @staticmethod
    def set_preference(
        persona_id: int, enabled: bool, user_performing_action: DATestUser
    ) -> httpx2.Response:
        return client.put(
            f"{API_SERVER_URL}/persona/{persona_id}/preference",
            json={"enabled": enabled},
            headers=user_performing_action.headers,
        )

    @staticmethod
    def patch_fields(
        persona_id: int, fields: dict[str, Any], user_performing_action: DATestUser
    ) -> httpx2.Response:
        return client.patch(
            f"{API_SERVER_URL}/persona/{persona_id}/fields",
            json=fields,
            headers=user_performing_action.headers,
        )

    @staticmethod
    def get_listed(user_performing_action: DATestUser) -> list[MinimalPersonaSnapshot]:
        response = client.get(
            f"{API_SERVER_URL}/persona", headers=user_performing_action.headers
        )
        response.raise_for_status()
        return [MinimalPersonaSnapshot(**persona) for persona in response.json()]

    @staticmethod
    def bulk(
        body: dict[str, Any], user_performing_action: DATestUser
    ) -> dict[str, Any]:
        response = client.post(
            f"{API_SERVER_URL}/admin/agents/bulk",
            json=body,
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return response.json()

    @staticmethod
    def edit(
        persona: DATestPersona,
        user_performing_action: DATestUser,
        name: str | None = None,
        description: str | None = None,
        system_prompt: str | None = None,
        task_prompt: str | None = None,
        is_public: bool | None = None,
        datetime_aware: bool = False,
        document_set_ids: list[int] | None = None,
        tool_ids: list[int] | None = None,
        default_model_configuration_id: int | None = None,
        users: list[str] | None = None,
        groups: list[int] | None = None,
        label_ids: list[int] | None = None,
        installation_policy: PluginInstallationPolicy | None = None,
    ) -> DATestPersona:
        system_prompt = system_prompt or f"System prompt for {persona.name}"
        task_prompt = task_prompt or f"Task prompt for {persona.name}"

        persona_update_request = PersonaUpsertRequest(
            name=name or persona.name,
            description=description or persona.description,
            system_prompt=system_prompt,
            task_prompt=task_prompt,
            datetime_aware=datetime_aware,
            is_public=persona.is_public if is_public is None else is_public,
            document_set_ids=document_set_ids or persona.document_set_ids,
            tool_ids=tool_ids or persona.tool_ids,
            default_model_configuration_id=(
                default_model_configuration_id or persona.default_model_configuration_id
            ),
            users=[UUID(user) for user in (users or persona.users)],
            groups=groups or persona.groups,
            label_ids=label_ids or persona.label_ids,
        )

        response = client.patch(
            f"{API_SERVER_URL}/persona/{persona.id}",
            json=persona_update_request.model_dump(mode="json"),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        if installation_policy is not None:
            PersonaManager.set_installation_policy(
                persona.id, installation_policy, user_performing_action
            )
            response = client.get(
                f"{API_SERVER_URL}/persona/{persona.id}",
                headers=user_performing_action.headers,
            )
            response.raise_for_status()
        updated_persona_data = response.json()

        return DATestPersona(
            id=updated_persona_data["id"],
            name=updated_persona_data["name"],
            description=updated_persona_data["description"],
            is_public=updated_persona_data["is_public"],
            system_prompt=system_prompt,
            task_prompt=task_prompt,
            datetime_aware=datetime_aware,
            document_set_ids=[ds["id"] for ds in updated_persona_data["document_sets"]],
            tool_ids=[t["id"] for t in updated_persona_data["tools"]],
            default_model_configuration_id=updated_persona_data.get(
                "default_model_configuration_id"
            ),
            users=[user["email"] for user in updated_persona_data["users"]],
            groups=updated_persona_data["groups"],
            label_ids=[label["id"] for label in updated_persona_data["labels"]],
            installation_policy=updated_persona_data["installation_policy"],
        )

    @staticmethod
    def get_all(
        user_performing_action: DATestUser,
    ) -> list[FullPersonaSnapshot]:
        response = client.get(
            f"{API_SERVER_URL}/admin/persona",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return [FullPersonaSnapshot(**persona) for persona in response.json()]

    @staticmethod
    def get_one(
        persona_id: int,
        user_performing_action: DATestUser,
    ) -> list[FullPersonaSnapshot]:
        response = client.get(
            f"{API_SERVER_URL}/persona/{persona_id}",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return [FullPersonaSnapshot(**response.json())]

    @staticmethod
    def verify(
        persona: DATestPersona,
        user_performing_action: DATestUser,
    ) -> None:
        [fetched] = PersonaManager.get_one(
            persona_id=persona.id,
            user_performing_action=user_performing_action,
        )
        expected = {
            "name": persona.name,
            "description": persona.description,
            "is_public": persona.is_public,
            "installation_policy": persona.installation_policy,
            "default_model_configuration_id": persona.default_model_configuration_id,
            "system_prompt": persona.system_prompt,
            "task_prompt": persona.task_prompt,
            "datetime_aware": persona.datetime_aware,
            "document_set_ids": set(persona.document_set_ids),
            "tool_ids": set(persona.tool_ids),
            "users": set(persona.users),
            "groups": set(persona.groups),
            "label_ids": set(persona.label_ids),
        }
        actual = {
            "name": fetched.name,
            "description": fetched.description,
            "is_public": fetched.is_public,
            "installation_policy": fetched.installation_policy,
            "default_model_configuration_id": fetched.default_model_configuration_id,
            "system_prompt": fetched.system_prompt,
            "task_prompt": fetched.task_prompt,
            "datetime_aware": fetched.datetime_aware,
            "document_set_ids": {
                document_set.id for document_set in fetched.document_sets
            },
            "tool_ids": {tool.id for tool in fetched.tools},
            "users": {user.email for user in fetched.users},
            "groups": set(fetched.groups),
            "label_ids": {label.id for label in fetched.labels},
        }
        mismatches = [
            f"{field}: expected {expected[field]!r}, got {actual[field]!r}"
            for field in expected
            if actual[field] != expected[field]
        ]
        if mismatches:
            raise ValueError(f"Persona {persona.id} mismatch: {'; '.join(mismatches)}")

    @staticmethod
    def delete(
        persona: DATestPersona,
        user_performing_action: DATestUser,
    ) -> None:
        response = client.delete(
            f"{API_SERVER_URL}/persona/{persona.id}",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()


class PersonaLabelManager:
    @staticmethod
    def create(
        label: DATestPersonaLabel,
        user_performing_action: DATestUser,
    ) -> DATestPersonaLabel:
        response = client.post(
            f"{API_SERVER_URL}/persona/labels",
            json={
                "name": label.name,
            },
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        response_data = response.json()
        label.id = response_data["id"]
        return label

    @staticmethod
    def get_all(
        user_performing_action: DATestUser,
    ) -> list[DATestPersonaLabel]:
        response = client.get(
            f"{API_SERVER_URL}/persona/labels",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return [DATestPersonaLabel(**label) for label in response.json()]

    @staticmethod
    def update(
        label: DATestPersonaLabel,
        user_performing_action: DATestUser,
    ) -> DATestPersonaLabel:
        response = client.patch(
            f"{API_SERVER_URL}/admin/persona/label/{label.id}",
            json={
                "label_name": label.name,
            },
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return label

    @staticmethod
    def delete(
        label: DATestPersonaLabel,
        user_performing_action: DATestUser,
    ) -> None:
        response = client.delete(
            f"{API_SERVER_URL}/admin/persona/label/{label.id}",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()

    @staticmethod
    def verify(
        label: DATestPersonaLabel,
        user_performing_action: DATestUser,
    ) -> None:
        names = {
            fetched.id: fetched.name
            for fetched in PersonaLabelManager.get_all(user_performing_action)
        }
        if label.id not in names:
            raise ValueError(f"Persona label {label.id} not found")
        if names[label.id] != label.name:
            raise ValueError(
                f"Persona label {label.id} has the name {names[label.id]!r}, "
                f"expected {label.name!r}"
            )
