import json
from typing import Any
from uuid import uuid4

from onyx.llm.constants import LlmProviderNames
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.mock_llm import (
    MOCK_IMAGE_MODEL_NAME,
    MOCK_LLM_API_KEY,
    mock_llm_api_base,
)
from tests.integration.common_utils.test_models import DATestImageModel, DATestUser


def _serialize_custom_config(
    custom_config: dict[str, Any] | None,
) -> dict[str, str] | None:
    """Convert custom_config values to strings (API expects dict[str, str])."""
    if custom_config is None:
        return None
    return {
        key: json.dumps(value) if not isinstance(value, str) else value
        for key, value in custom_config.items()
    }


class ImageModelManager:
    """Image models are model rows on an LLM provider: a provider save selects
    them (`image_models`), and the IMAGE_GENERATION role is the default."""

    @staticmethod
    def create(
        user_performing_action: DATestUser,
        model_name: str = MOCK_IMAGE_MODEL_NAME,
        provider: str = LlmProviderNames.OPENAI_COMPATIBLE,
        api_key: str | None = None,
        api_base: str | None = None,
        api_version: str | None = None,
        deployment_name: str | None = None,
        custom_config: dict[str, Any] | None = None,
        is_default: bool = False,
        provider_name: str | None = None,
    ) -> DATestImageModel:
        """A new LLM provider whose only selected model is this image model. By
        default, the provider is the mock LLM server, which returns one fixed
        image for each request."""
        if api_base is None and provider == LlmProviderNames.OPENAI_COMPATIBLE:
            api_base = mock_llm_api_base()
        response = client.put(
            f"{API_SERVER_URL}/admin/llm/provider?is_creation=true",
            json={
                "name": provider_name or f"test-image-provider-{uuid4()}",
                "provider": provider,
                "api_key": (
                    api_key
                    if api_key is not None or custom_config is not None
                    else MOCK_LLM_API_KEY
                ),
                "api_key_changed": True,
                "api_base": api_base,
                "api_version": api_version,
                "deployment_name": deployment_name,
                "custom_config": _serialize_custom_config(custom_config),
                "custom_config_changed": True,
                "is_public": True,
                "groups": [],
                "personas": [],
                "model_configurations": [],
                "image_models": [{"name": model_name, "is_enabled": True}],
            },
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        llm_provider_id = response.json()["id"]
        if is_default:
            ImageModelManager.set_default(
                llm_provider_id, model_name, user_performing_action
            )
        return ImageModelManager.get(
            llm_provider_id, model_name, user_performing_action
        )

    @staticmethod
    def select(
        llm_provider_id: int,
        model_name: str,
        user_performing_action: DATestUser,
        is_enabled: bool = True,
        is_default: bool = False,
    ) -> DATestImageModel:
        """Select (or deselect) an image model on a saved provider, as the
        provider modal's save does."""
        response = client.get(
            f"{API_SERVER_URL}/admin/llm/provider/{llm_provider_id}",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        provider = response.json()
        response = client.put(
            f"{API_SERVER_URL}/admin/llm/provider?is_creation=false",
            json={
                "id": llm_provider_id,
                "name": provider["name"],
                "provider": provider["provider"],
                "api_key": provider["api_key"],
                "api_key_changed": False,
                "api_base": provider["api_base"],
                "api_version": provider["api_version"],
                "deployment_name": provider["deployment_name"],
                "custom_config": provider["custom_config"],
                "is_public": provider["is_public"],
                "is_auto_mode": provider["is_auto_mode"],
                "groups": provider["groups"],
                "personas": provider["personas"],
                "model_configurations": [],
                "keep_existing_models": True,
                "image_models": [{"name": model_name, "is_enabled": is_enabled}],
            },
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        if is_default:
            ImageModelManager.set_default(
                llm_provider_id, model_name, user_performing_action
            )
        return ImageModelManager.get(
            llm_provider_id, model_name, user_performing_action
        )

    @staticmethod
    def list_llm_provider_models(
        user_performing_action: DATestUser,
    ) -> list[dict[str, Any]]:
        response = client.get(
            f"{API_SERVER_URL}/admin/image-generation/llm-providers",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return response.json()

    @staticmethod
    def get_listed_model(
        llm_provider_id: int, model_name: str, user_performing_action: DATestUser
    ) -> dict[str, Any]:
        """The image listing's entry for a provider's model."""
        provider = next(
            p
            for p in ImageModelManager.list_llm_provider_models(user_performing_action)
            if p["llm_provider_id"] == llm_provider_id
        )
        return next(m for m in provider["models"] if m["name"] == model_name)

    @staticmethod
    def get_default(user_performing_action: DATestUser) -> dict[str, Any] | None:
        """The IMAGE_GENERATION role's model, as `{provider_id, model_name}`."""
        response = client.get(
            f"{API_SERVER_URL}/admin/llm/provider?include_image_gen=true",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return response.json()["default_image_generation"]

    @staticmethod
    def get(
        llm_provider_id: int, model_name: str, user_performing_action: DATestUser
    ) -> DATestImageModel:
        response = client.get(
            f"{API_SERVER_URL}/admin/llm/provider/{llm_provider_id}"
            "?include_image_gen=true",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        provider = response.json()
        model = next(
            mc for mc in provider["model_configurations"] if mc["name"] == model_name
        )
        default = ImageModelManager.get_default(user_performing_action)
        return DATestImageModel(
            model_configuration_id=model["id"],
            model_name=model_name,
            llm_provider_id=llm_provider_id,
            llm_provider_name=provider["name"],
            is_default=default is not None
            and default["provider_id"] == llm_provider_id
            and default["model_name"] == model_name,
        )

    @staticmethod
    def set_default(
        llm_provider_id: int,
        model_name: str,
        user_performing_action: DATestUser,
    ) -> None:
        response = client.post(
            f"{API_SERVER_URL}/admin/llm/defaults",
            json={
                "default_changes": {
                    "image_generation": {
                        "provider_id": llm_provider_id,
                        "model_name": model_name,
                    }
                }
            },
            headers=user_performing_action.headers,
        )
        response.raise_for_status()

    @staticmethod
    def clear_default(user_performing_action: DATestUser) -> None:
        """Turn image generation off."""
        response = client.post(
            f"{API_SERVER_URL}/admin/llm/defaults",
            json={"default_changes": {"image_generation": None}},
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
