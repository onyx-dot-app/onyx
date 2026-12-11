from uuid import uuid4

from onyx.llm.constants import LlmProviderNames
from onyx.server.manage.llm.models import (
    DefaultModel,
    LLMProviderUpsertRequest,
    LLMProviderView,
    ModelConfigurationUpsertRequest,
)
from tests.integration.common_utils.constants import API_SERVER_URL, GENERAL_HEADERS
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestLLMProvider, DATestUser

MOCK_LLM_MODEL_NAME = "mock-model"
MOCK_LLM_API_KEY = "sk-mock-llm-server"
# Deep Research needs at least 50000.
MOCK_LLM_MAX_INPUT_TOKENS = 200000

_mock_llm_api_base: str | None = None


def set_mock_llm_api_base(api_base: str | None) -> None:
    """Register the mock LLM script that providers use by default. The
    integration conftest registers one that answers every turn."""
    global _mock_llm_api_base
    _mock_llm_api_base = api_base


def mock_llm_api_base() -> str:
    if _mock_llm_api_base is None:
        raise RuntimeError(
            "The mock LLM server is not running. The integration conftest "
            "starts it for each session."
        )
    return _mock_llm_api_base


class LLMProviderManager:
    @staticmethod
    def create(
        user_performing_action: DATestUser,
        name: str | None = None,
        provider: str | None = None,
        api_key: str | None = None,
        default_model_name: str | None = None,
        api_base: str | None = None,
        api_version: str | None = None,
        groups: list[int] | None = None,
        personas: list[int] | None = None,
        is_public: bool | None = None,
        set_as_default: bool = True,
        model_names: list[str] | None = None,
        router_model_names: list[str] | None = None,
    ) -> DATestLLMProvider:
        """An OpenAI-compatible provider of the model `mock-model` on the mock
        LLM server, unless the caller names another provider or `api_base`.
        `model_names` adds visible models beside the default one.
        `router_model_names` adds visible router models."""
        provider = provider or LlmProviderNames.OPENAI_COMPATIBLE
        openai_compatible = provider == LlmProviderNames.OPENAI_COMPATIBLE
        if api_base is None and openai_compatible:
            api_base = mock_llm_api_base()
        default_model_name = default_model_name or MOCK_LLM_MODEL_NAME
        # Other providers take the limit from the model catalog.
        max_input_tokens = MOCK_LLM_MAX_INPUT_TOKENS if openai_compatible else None

        llm_provider = LLMProviderUpsertRequest(
            name=name or f"test-provider-{uuid4()}",
            provider=provider,
            api_key=api_key or MOCK_LLM_API_KEY,
            api_base=api_base,
            api_version=api_version,
            custom_config=None,
            is_public=True if is_public is None else is_public,
            groups=groups or [],
            personas=personas or [],
            model_configurations=[
                *(
                    ModelConfigurationUpsertRequest(
                        name=model_name,
                        is_enabled=True,
                        max_input_tokens=max_input_tokens,
                        display_name=model_name,
                        supports_image_input=True,
                    )
                    for model_name in [
                        default_model_name,
                        *(model_names or []),
                    ]
                ),
                *(
                    ModelConfigurationUpsertRequest(
                        name=model_name,
                        is_enabled=True,
                        max_input_tokens=max_input_tokens,
                        display_name=model_name,
                        supports_image_input=True,
                        is_router=True,
                    )
                    for model_name in (router_model_names or [])
                ),
            ],
            api_key_changed=True,
        )

        llm_response = client.put(
            f"{API_SERVER_URL}/admin/llm/provider?is_creation=true",
            json=llm_provider.model_dump(),
            headers=user_performing_action.headers,
        )
        llm_response.raise_for_status()
        response_data = llm_response.json()

        result_llm = DATestLLMProvider(
            id=response_data["id"],
            name=response_data["name"],
            provider=response_data["provider"],
            api_key=response_data["api_key"],
            default_model_name=default_model_name,
            is_public=response_data["is_public"],
            is_auto_mode=response_data.get("is_auto_mode", False),
            groups=response_data["groups"],
            personas=response_data.get("personas", []),
            api_base=response_data["api_base"],
            api_version=response_data["api_version"],
            model_configuration_ids=[
                mc["id"]
                for mc in response_data.get("model_configurations", [])
                if mc.get("id") is not None
            ],
        )

        if set_as_default:
            LLMProviderManager.set_default(
                DefaultModel(provider_id=result_llm.id, model_name=default_model_name),
                user_performing_action,
            )

        return result_llm

    @staticmethod
    def set_default(default: DefaultModel, user_performing_action: DATestUser) -> None:
        response = client.post(
            f"{API_SERVER_URL}/admin/llm/default",
            json=default.model_dump(),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()

    @staticmethod
    def delete(
        llm_provider: DATestLLMProvider | LLMProviderView,
        user_performing_action: DATestUser,
        force: bool = False,
    ) -> bool:
        url = f"{API_SERVER_URL}/admin/llm/provider/{llm_provider.id}"
        if force:
            url += "?force=true"
        response = client.delete(
            url,
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return True

    @staticmethod
    def get_all(
        user_performing_action: DATestUser,
    ) -> list[LLMProviderView]:
        response = client.get(
            f"{API_SERVER_URL}/admin/llm/provider",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return [LLMProviderView(**p) for p in response.json()["providers"]]

    @staticmethod
    def verify(
        llm_provider: DATestLLMProvider,
        user_performing_action: DATestUser,
        verify_deleted: bool = False,
    ) -> None:
        all_llm_providers = LLMProviderManager.get_all(user_performing_action)
        default_model = LLMProviderManager.get_default_model(user_performing_action)
        for fetched_llm_provider in all_llm_providers:
            model_names = [
                model.name for model in fetched_llm_provider.model_configurations
            ]
            if llm_provider.id == fetched_llm_provider.id:
                if verify_deleted:
                    raise ValueError(
                        f"LLM Provider {llm_provider.id} found but should be deleted"
                    )
                fetched_llm_groups = set(fetched_llm_provider.groups)
                llm_provider_groups = set(llm_provider.groups)

                if (
                    fetched_llm_groups == llm_provider_groups
                    and llm_provider.provider == fetched_llm_provider.provider
                    and (
                        default_model is None or default_model.model_name in model_names
                    )
                    and llm_provider.is_public == fetched_llm_provider.is_public
                    and set(fetched_llm_provider.personas) == set(llm_provider.personas)
                ):
                    return
        if not verify_deleted:
            raise ValueError(f"LLM Provider {llm_provider.id} not found")

    @staticmethod
    def set_default_vision(
        provider_id: int,
        user_performing_action: DATestUser,
        model_name: str,
    ) -> None:
        """Point image captioning at this provider's model. Without a default
        vision model, indexing skips captions entirely."""
        response = client.post(
            f"{API_SERVER_URL}/admin/llm/default-vision",
            json={
                "provider_id": provider_id,
                "model_name": model_name,
            },
            headers=user_performing_action.headers,
        )
        response.raise_for_status()

    @staticmethod
    def get_default_model(
        user_performing_action: DATestUser | None = None,
    ) -> DefaultModel | None:
        response = client.get(
            f"{API_SERVER_URL}/admin/llm/provider",
            headers=(
                user_performing_action.headers
                if user_performing_action
                else GENERAL_HEADERS
            ),
        )
        response.raise_for_status()
        default_text = response.json().get("default_text")
        if default_text is None:
            return None
        return DefaultModel(**default_text)
