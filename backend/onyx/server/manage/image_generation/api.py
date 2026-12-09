from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import LLMModelFlowType, Permission
from onyx.db.llm import fetch_existing_llm_providers
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.image_gen.exceptions import ImageProviderCredentialsError
from onyx.image_gen.factory import get_image_generation_provider
from onyx.image_gen.interfaces import ImageGenerationProviderCredentials
from onyx.llm.constants import LlmProviderNames
from onyx.llm.exceptions import litellm_exception_to_safe_error
from onyx.llm.model_capabilities import model_identity_names
from onyx.llm.model_catalog import (
    image_generation_model_names,
    is_recommended_image_model,
    iter_image_generation_models,
)
from onyx.llm.utils import collect_credential_values
from onyx.llm.well_known_providers.llm_provider_options import (
    starter_display_name,
)
from onyx.server.manage.image_generation.models import (
    ImageGenerationLLMProvider,
    ImageGenerationProviderModel,
    TestImageGenerationRequest,
)
from onyx.server.manage.llm.api import _validate_and_normalize_vertex_auth
from onyx.server.playground import PlaygroundRestrictedFeature, restrict_in_playground
from onyx.server.security.models import validate_provider_base_url
from onyx.utils.logger import setup_logger

logger = setup_logger()

admin_router = APIRouter(
    prefix="/admin/image-generation",
    dependencies=[
        Depends(restrict_in_playground(PlaygroundRestrictedFeature.LLM_PROVIDERS))
    ],
)


def _get_test_quality_for_model(model_name: str) -> str | None:
    """Returns the fastest quality setting for credential testing.

    - gpt-image-*: 'low' (fastest)
    - Other models: None (use API default)
    """
    model_lower = model_name.lower()

    if "gpt-image-" in model_lower:
        return "low"
    return None


@admin_router.post("/test")
def test_image_generation(
    test_request: TestImageGenerationRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
) -> None:
    """Test if an API key is valid for image generation.

    Makes a minimal image generation request to verify credentials using LiteLLM.
    """
    api_key = test_request.api_key
    provider = test_request.provider

    if provider is None:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, "No provider provided")

    custom_config = _validate_and_normalize_vertex_auth(
        provider, test_request.custom_config
    )
    validate_provider_base_url(test_request.api_base, field="API base URL")

    try:
        image_provider = get_image_generation_provider(
            provider=provider,
            credentials=ImageGenerationProviderCredentials(
                api_key=api_key,
                api_base=test_request.api_base,
                api_version=test_request.api_version,
                # A named deployment, else the providers send the model name.
                deployment_name=test_request.deployment_name,
                base_model=test_request.base_model,
                custom_config=custom_config,
            ),
        )
    except ValueError:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"Invalid image generation provider: {provider}"
        )
    except ImageProviderCredentialsError:
        raise OnyxError(
            OnyxErrorCode.UNAUTHENTICATED, "Invalid image generation credentials"
        )

    quality = _get_test_quality_for_model(
        model_identity_names(
            test_request.model_name,
            test_request.deployment_name,
            test_request.base_model,
        )[0]
    )
    try:
        image_provider.generate_image(
            prompt="a simple blue circle on white background",
            model=test_request.model_name,
            size="1024x1024",
            n=1,
            quality=quality,
        )
    except (HTTPException, OnyxError):
        raise
    except Exception as e:
        logger.warning("Image generation test failed: %s", type(e).__name__)
        safe_error = litellm_exception_to_safe_error(
            e, secrets=collect_credential_values(api_key, custom_config)
        )
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, safe_error.message)


@admin_router.get("/llm-providers")
def list_llm_provider_image_models(
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[ImageGenerationLLMProvider]:
    """Connected LLM providers with every model they can serve. A provider's
    groups and agents also limit who can use its image models. Catalog image
    models are listed even when the provider's model list omits them, and are
    marked recommended."""
    result: list[ImageGenerationLLMProvider] = []
    for llm_provider in fetch_existing_llm_providers(
        db_session=db_session, flow_type_filter=[]
    ):
        catalog_models = set(
            iter_image_generation_models(llm_provider.provider, recommended_only=False)
        )
        stored_by_name = {mc.name: mc for mc in llm_provider.model_configurations}
        models: list[ImageGenerationProviderModel] = []
        for name in sorted(catalog_models | set(stored_by_name)):
            stored = stored_by_name.get(name)
            models.append(
                ImageGenerationProviderModel(
                    name=name,
                    display_name=stored.display_name if stored else None,
                    base_model=stored.base_model if stored else None,
                    starter_display_name=starter_display_name(
                        llm_provider.provider, name
                    ),
                    is_recommended=is_recommended_image_model(
                        llm_provider.provider, name
                    ),
                    model_configuration_id=stored.id if stored else None,
                    is_enabled=stored.is_enabled if stored else False,
                    supports_image_generation=(
                        stored is not None
                        and LLMModelFlowType.IMAGE_GENERATION
                        in stored.stored_flow_types
                    ),
                )
            )
        result.append(
            ImageGenerationLLMProvider(
                llm_provider_id=llm_provider.id,
                llm_provider_name=llm_provider.name,
                provider=llm_provider.provider,
                is_public=llm_provider.is_public,
                models=models,
            )
        )
    return result


@admin_router.get("/catalog/{provider}")
def list_catalog_image_models(
    provider: str,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
) -> list[ImageGenerationProviderModel]:
    """The catalog's image models for a provider type (e.g. "openai"), for a
    provider that is not saved yet. None of them is selected. Azure lists
    every image generation model, none recommended, so its form can tell an
    image deployment from a chat one."""
    names = (
        image_generation_model_names()
        if provider == LlmProviderNames.AZURE
        else sorted(set(iter_image_generation_models(provider, recommended_only=False)))
    )
    return [
        ImageGenerationProviderModel(
            name=name,
            display_name=None,
            starter_display_name=starter_display_name(provider, name),
            is_recommended=is_recommended_image_model(provider, name),
            model_configuration_id=None,
            is_enabled=False,
            supports_image_generation=False,
        )
        for name in names
    ]
