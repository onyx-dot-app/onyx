import base64
import io
from uuid import uuid4

import pytest
from PIL import Image

from onyx.llm.model_catalog import iter_image_generation_models
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.image_generation import (
    ImageModelManager,
)
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.llm_workflows.test_nightly_provider_chat_workflow import (
    NightlyProviderConfig,
    assert_integration_mode_enabled,
    create_provider_payload,
    default_api_base_for_provider,
    load_provider_config,
    skip_or_fail,
    validate_provider_config,
)

_PROVIDERS_WITHOUT_SHARED_IMAGE_ACCESS = frozenset({"azure"})
_GENERATE_TIMEOUT_S = 300


def _create_llm_provider(admin_user: DATestUser, config: NightlyProviderConfig) -> int:
    model_name = config.model_names[0]
    payload = create_provider_payload(
        provider=config.provider,
        provider_name=f"nightly-image-{config.provider}-{uuid4().hex[:12]}",
        model_name=model_name,
        api_key=config.api_key,
        api_base=config.api_base or default_api_base_for_provider(config.provider),
        api_version=config.api_version,
        deployment_name=config.deployment_name,
        custom_config=config.custom_config,
    )
    response = client.put(
        f"{API_SERVER_URL}/admin/llm/provider?is_creation=true",
        headers=admin_user.headers,
        json=payload,
    )
    assert response.status_code == 200, (
        f"Provider creation failed for provider={config.provider}: "
        f"{response.status_code} {response.text}"
    )
    return response.json()["id"]


def _recommended_image_models(
    admin_user: DATestUser, llm_provider_id: int
) -> list[str]:
    response = client.get(
        f"{API_SERVER_URL}/admin/image-generation/llm-providers",
        headers=admin_user.headers,
    )
    response.raise_for_status()
    for llm_provider in response.json():
        if llm_provider["llm_provider_id"] == llm_provider_id:
            return [m["name"] for m in llm_provider["models"] if m["is_recommended"]]
    return []


def _select_and_generate(
    admin_user: DATestUser, llm_provider_id: int, model_name: str
) -> None:
    previous_default = ImageModelManager.get_default(admin_user)
    ImageModelManager.select(
        llm_provider_id=llm_provider_id,
        model_name=model_name,
        is_default=True,
        user_performing_action=admin_user,
    )
    try:
        generate_response = client.post(
            f"{API_SERVER_URL}/image-generation/generate",
            headers=admin_user.headers,
            json={
                "prompt": "A red circle on a white background",
                "n": 1,
                "quality": "low" if "gpt-image-" in model_name.lower() else None,
            },
            timeout=_GENERATE_TIMEOUT_S,
        )
        assert generate_response.status_code == 200, (
            f"generate failed: {generate_response.status_code} {generate_response.text}"
        )
        body = generate_response.json()
        assert "error_code" not in body, f"generate error: {body}"
        images = body["images"]
        assert images, "no images returned"
        image_bytes = base64.b64decode(images[0]["data_base64"])
        with Image.open(io.BytesIO(image_bytes)) as image:
            image.verify()
    finally:
        if previous_default:
            ImageModelManager.set_default(
                previous_default["provider_id"],
                previous_default["model_name"],
                admin_user,
            )
        else:
            ImageModelManager.clear_default(admin_user)
        ImageModelManager.select(
            llm_provider_id=llm_provider_id,
            model_name=model_name,
            is_enabled=False,
            user_performing_action=admin_user,
        )


def test_nightly_provider_image_generation(admin_user: DATestUser) -> None:
    """Real generation for every recommended image model on the provider."""
    assert_integration_mode_enabled()
    config = load_provider_config()
    validate_provider_config(config)
    if config.provider in _PROVIDERS_WITHOUT_SHARED_IMAGE_ACCESS:
        skip_or_fail(False, f"provider={config.provider} has no shared image access")

    llm_provider_id = _create_llm_provider(admin_user, config)
    failures: list[str] = []
    try:
        model_names = _recommended_image_models(admin_user, llm_provider_id)
        if not model_names:
            skip_or_fail(
                config.strict and bool(iter_image_generation_models(config.provider)),
                f"provider={config.provider} has no catalog image models",
            )
        for model_name in model_names:
            try:
                _select_and_generate(admin_user, llm_provider_id, model_name)
            except Exception as exc:
                failures.append(
                    f"provider={config.provider} model={model_name} "
                    f"error={type(exc).__name__}: {exc}"
                )
    finally:
        client.delete(
            f"{API_SERVER_URL}/admin/llm/provider/{llm_provider_id}",
            headers=admin_user.headers,
        )

    if failures:
        pytest.fail(
            "Nightly provider image generation failures:\n" + "\n".join(failures)
        )
