from uuid import uuid4

from onyx.auth.api_key import ApiKeyDescriptor
from onyx.server.api_key.models import APIKeyArgs
from tests.integration.common_utils.constants import API_SERVER_URL, GENERAL_HEADERS
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import DATestAPIKey, DATestUser


class APIKeyManager:
    @staticmethod
    def create(
        user_performing_action: DATestUser,
        name: str | None = None,
        group_ids: list[int] | None = None,
        allowed_persona_ids: list[int] | None = None,
        can_read_chat_history: bool | None = None,
    ) -> DATestAPIKey:
        """`allowed_persona_ids` restricts the key to those agents."""
        name = f"{name}-api-key" if name else f"test-api-key-{uuid4()}"
        # Default to the Admin default group so API keys created without
        # explicit groups inherit admin-level permissions.
        if group_ids is None:
            admin_group = UserGroupManager.get_default(
                user_performing_action=user_performing_action,
                name="Admin",
            )
            group_ids = [admin_group.id]
        api_key_request = APIKeyArgs(
            name=name,
            group_ids=group_ids,
            restrict_personas=allowed_persona_ids is not None,
            allowed_persona_ids=allowed_persona_ids,
            can_read_chat_history=can_read_chat_history,
        )
        api_key_response = client.post(
            f"{API_SERVER_URL}/admin/api-key",
            json=api_key_request.model_dump(),
            headers=user_performing_action.headers,
        )
        api_key_response.raise_for_status()
        api_key = api_key_response.json()
        result_api_key = DATestAPIKey(
            api_key_id=api_key["api_key_id"],
            api_key_display=api_key["api_key_display"],
            api_key=api_key["api_key"],
            api_key_name=name,
            groups=api_key.get("groups", []),
            user_id=api_key["user_id"],
            headers=GENERAL_HEADERS,
        )
        result_api_key.headers["Authorization"] = f"Bearer {result_api_key.api_key}"
        return result_api_key

    @staticmethod
    def update(
        api_key: DATestAPIKey,
        user_performing_action: DATestUser,
        api_key_args: APIKeyArgs,
    ) -> ApiKeyDescriptor:
        response = client.patch(
            f"{API_SERVER_URL}/admin/api-key/{api_key.api_key_id}",
            json=api_key_args.model_dump(),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return ApiKeyDescriptor.model_validate(response.json())

    @staticmethod
    def delete(
        api_key: DATestAPIKey,
        user_performing_action: DATestUser,
    ) -> None:
        api_key_response = client.delete(
            f"{API_SERVER_URL}/admin/api-key/{api_key.api_key_id}",
            headers=user_performing_action.headers,
        )
        api_key_response.raise_for_status()

    @staticmethod
    def get_all(
        user_performing_action: DATestUser,
    ) -> list[DATestAPIKey]:
        api_key_response = client.get(
            f"{API_SERVER_URL}/admin/api-key",
            headers=user_performing_action.headers,
        )
        api_key_response.raise_for_status()
        return [DATestAPIKey(**api_key) for api_key in api_key_response.json()]

    @staticmethod
    def verify(
        api_key: DATestAPIKey,
        user_performing_action: DATestUser,
        verify_deleted: bool = False,
    ) -> None:
        retrieved_keys = APIKeyManager.get_all(
            user_performing_action=user_performing_action
        )
        for key in retrieved_keys:
            if key.api_key_id == api_key.api_key_id:
                if verify_deleted:
                    raise ValueError("API Key found when it should have been deleted")
                if key.api_key_name == api_key.api_key_name:
                    return

        if not verify_deleted:
            raise Exception("API Key not found")
