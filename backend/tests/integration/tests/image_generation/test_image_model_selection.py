"""Image models are model rows on an LLM provider. A provider save selects
them with `is_enabled`, as for every other model, and the IMAGE_GENERATION
role is the image model in use."""

from typing import Any

import pytest

from onyx.llm.constants import LlmProviderNames
from onyx.server.manage.llm.models import (
    ImageModelRequest,
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.image_generation import (
    ImageModelManager,
)
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.reset import reset_all
from tests.integration.common_utils.test_models import DATestLLMProvider, DATestUser

CHAT_MODEL = "gpt-5.4-mini"
IMAGE_MODEL = "gpt-image-2.5-flare"


# Function-scoped: each test starts from a reset deployment, so none depends
# on the image selections or defaults another test left behind.
@pytest.fixture
def admin_user() -> DATestUser:
    reset_all()
    return UserManager.create(name="admin_user")


@pytest.fixture
def llm_provider(admin_user: DATestUser) -> DATestLLMProvider:
    return LLMProviderManager.create(
        user_performing_action=admin_user,
        provider=LlmProviderNames.OPENAI,
        api_key="sk-linked-test",
        default_model_name=CHAT_MODEL,
    )


def _provider_entry(admin_user: DATestUser, llm_provider_id: int) -> dict[str, Any]:
    providers = ImageModelManager.list_llm_provider_models(admin_user)
    return next(p for p in providers if p["llm_provider_id"] == llm_provider_id)


def _chat_model_names(admin_user: DATestUser, llm_provider_id: int) -> list[str]:
    providers = LLMProviderManager.get_all(user_performing_action=admin_user)
    provider = next(p for p in providers if p.id == llm_provider_id)
    return [mc.name for mc in provider.model_configurations]


def _save_provider(
    admin_user: DATestUser,
    llm_provider: DATestLLMProvider,
    model_configurations: list[ModelConfigurationUpsertRequest],
    image_models: list[ImageModelRequest],
) -> int:
    response = client.put(
        f"{API_SERVER_URL}/admin/llm/provider?is_creation=false",
        json=LLMProviderUpsertRequest(
            id=llm_provider.id,
            name=llm_provider.name,
            provider=llm_provider.provider,
            api_key=None,
            api_key_changed=False,
            is_public=True,
            groups=[],
            personas=[],
            model_configurations=model_configurations,
            keep_existing_models=not model_configurations,
            image_models=image_models,
        ).model_dump(),
        headers=admin_user.headers,
    )
    return response.status_code


def test_lists_catalog_image_models_for_connected_provider(
    admin_user: DATestUser, llm_provider: DATestLLMProvider
) -> None:
    models = {
        m["name"]: m for m in _provider_entry(admin_user, llm_provider.id)["models"]
    }
    assert models[IMAGE_MODEL]["is_recommended"] is True
    assert models[IMAGE_MODEL]["is_enabled"] is False
    assert models[CHAT_MODEL]["is_recommended"] is False
    assert models[CHAT_MODEL]["supports_image_generation"] is False
    assert "gpt-image-1" not in models  # deprecated


def test_select_survives_provider_edit_and_deselect_keeps_row(
    admin_user: DATestUser, llm_provider: DATestLLMProvider
) -> None:
    image_model = ImageModelManager.select(
        llm_provider_id=llm_provider.id,
        model_name=IMAGE_MODEL,
        user_performing_action=admin_user,
    )
    assert image_model.llm_provider_id == llm_provider.id
    # The first selected image model turns image generation on.
    assert image_model.is_default is True

    listed = ImageModelManager.get_listed_model(
        llm_provider.id, IMAGE_MODEL, admin_user
    )
    assert listed["is_enabled"] is True
    assert listed["supports_image_generation"] is True
    assert listed["model_configuration_id"] == image_model.model_configuration_id

    # The image model stays out of chat model lists.
    assert IMAGE_MODEL not in _chat_model_names(admin_user, llm_provider.id)

    # Saving the chat models without the image model keeps its selection.
    status = _save_provider(
        admin_user,
        llm_provider,
        [
            ModelConfigurationUpsertRequest(
                name=CHAT_MODEL, is_enabled=True, max_input_tokens=None
            )
        ],
        [],
    )
    assert status == 200
    listed = ImageModelManager.get_listed_model(
        llm_provider.id, IMAGE_MODEL, admin_user
    )
    assert listed["is_enabled"] is True

    # The default cannot be hidden.
    status = _save_provider(
        admin_user,
        llm_provider,
        [],
        [ImageModelRequest(name=IMAGE_MODEL, is_enabled=False)],
    )
    assert status == 400

    # After the default is cleared, deselecting keeps the row, hidden.
    ImageModelManager.clear_default(admin_user)
    assert ImageModelManager.get_default(admin_user) is None
    ImageModelManager.select(
        llm_provider_id=llm_provider.id,
        model_name=IMAGE_MODEL,
        is_enabled=False,
        user_performing_action=admin_user,
    )
    listed = ImageModelManager.get_listed_model(
        llm_provider.id, IMAGE_MODEL, admin_user
    )
    assert listed["is_enabled"] is False
    assert listed["model_configuration_id"] == image_model.model_configuration_id
    assert CHAT_MODEL in _chat_model_names(admin_user, llm_provider.id)

    # Making it the default selects it again.
    ImageModelManager.set_default(llm_provider.id, IMAGE_MODEL, admin_user)
    listed = ImageModelManager.get_listed_model(
        llm_provider.id, IMAGE_MODEL, admin_user
    )
    assert listed["is_enabled"] is True


def test_default_moves_between_providers(admin_user: DATestUser) -> None:
    first = ImageModelManager.create(
        user_performing_action=admin_user, api_key="sk-key-1", is_default=True
    )
    second = ImageModelManager.create(
        user_performing_action=admin_user, api_key="sk-key-2"
    )
    assert first.is_default is True
    assert second.is_default is False

    ImageModelManager.set_default(second.llm_provider_id, second.model_name, admin_user)
    assert ImageModelManager.get_default(admin_user) == {
        "provider_id": second.llm_provider_id,
        "model_name": second.model_name,
    }


def test_select_on_private_provider(admin_user: DATestUser) -> None:
    # A private provider's groups limit who can use its image models.
    private_provider = LLMProviderManager.create(
        user_performing_action=admin_user,
        provider=LlmProviderNames.OPENAI,
        api_key="sk-private-test",
        is_public=False,
        set_as_default=False,
    )
    assert _provider_entry(admin_user, private_provider.id)["is_public"] is False
    image_model = ImageModelManager.select(
        llm_provider_id=private_provider.id,
        model_name=IMAGE_MODEL,
        user_performing_action=admin_user,
    )
    assert image_model.llm_provider_id == private_provider.id
