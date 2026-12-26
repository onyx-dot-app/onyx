from collections.abc import Sequence

from pydantic import BaseModel
from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.image_generation import fetch_default_image_model
from onyx.db.models import ModelConfiguration
from onyx.image_gen.exceptions import ImageGenerationNotConfiguredError
from onyx.image_gen.factory import get_image_generation_provider, validate_credentials
from onyx.image_gen.interfaces import (
    ImageGenerationProvider,
    ImageGenerationProviderCredentials,
    ImageShape,
    ReferenceImage,
)
from onyx.llm.model_capabilities import model_identity_names
from onyx.utils.logger import setup_logger

logger = setup_logger()

_GPT_IMAGE_PREFIX = "gpt-image-"


class GeneratedImageData(BaseModel):
    b64_data: str
    revised_prompt: str


def resolve_image_size(model_names: Sequence[str], shape: ImageShape) -> str:
    """`model_names` are every name that could carry the model's identity, as
    `model_identity_names` gives them."""
    is_gpt_image = any(_GPT_IMAGE_PREFIX in name for name in model_names)
    if shape == ImageShape.LANDSCAPE:
        return "1536x1024" if is_gpt_image else "1792x1024"
    if shape == ImageShape.PORTRAIT:
        return "1024x1536" if is_gpt_image else "1024x1792"
    return "1024x1024"


def response_format_for_model(model_names: Sequence[str]) -> str | None:
    """gpt-image-* models reject the ``response_format`` param; every other
    model needs ``b64_json`` to return base64 inline."""
    if any(_GPT_IMAGE_PREFIX in name for name in model_names):
        return None
    return "b64_json"


def generate_images_with_provider(
    provider: ImageGenerationProvider,
    model: str,
    credentials: ImageGenerationProviderCredentials,
    prompt: str,
    shape: ImageShape,
    n: int = 1,
    quality: str | None = None,
    reference_images: list[ReferenceImage] | None = None,
) -> list[GeneratedImageData]:
    """`model` is the name sent to the provider; the request options follow the
    model behind it, which an aliased deployment names in `credentials`."""
    model_names = model_identity_names(
        model, credentials.deployment_name, credentials.base_model
    )
    size = resolve_image_size(model_names, shape)
    logger.debug("Generating %d image(s) with model=%s size=%s", n, model, size)
    response = provider.generate_image(
        prompt=prompt,
        model=model,
        size=size,
        n=n,
        quality=quality,
        reference_images=reference_images,
        response_format=response_format_for_model(model_names),
    )

    if not response.data:
        raise RuntimeError("No image data returned from the provider.")

    results: list[GeneratedImageData] = []
    for item in response.data:
        dumped = item.model_dump()
        b64 = dumped.get("b64_json")
        if not b64:
            continue
        results.append(
            GeneratedImageData(
                b64_data=b64,
                revised_prompt=dumped.get("revised_prompt") or prompt,
            )
        )

    if not results:
        raise RuntimeError("No base64 image data returned from the provider.")
    return results


class ImageModelTarget(BaseModel):
    """A resolved image model: where to send a generation and with what key."""

    provider_name: str
    model: str
    credentials: ImageGenerationProviderCredentials


def image_deployment_name(model_configuration: ModelConfiguration) -> str | None:
    """The deployment an image model is sent to, or None to send it to the
    deployment named like the model. A provider's `deployment_name` serves its
    chat model unless `deployment_serves_images` says it serves its image
    models."""
    llm_provider = model_configuration.llm_provider
    if not llm_provider.deployment_serves_images:
        return None
    return llm_provider.deployment_name


def resolve_image_model(
    model_configuration: ModelConfiguration | None,
) -> ImageModelTarget:
    """The provider, model and credentials behind an image model."""
    if model_configuration is None or model_configuration.llm_provider is None:
        raise ImageGenerationNotConfiguredError(
            "No default image generation provider is configured."
        )

    llm_provider = model_configuration.llm_provider
    credentials = ImageGenerationProviderCredentials(
        api_key=(
            llm_provider.api_key.get_value(apply_mask=False)
            if llm_provider.api_key
            else None
        ),
        api_base=llm_provider.api_base,
        api_version=llm_provider.api_version,
        deployment_name=image_deployment_name(model_configuration),
        base_model=model_configuration.base_model,
        custom_config=llm_provider.custom_config,
    )
    if not validate_credentials(llm_provider.provider, credentials):
        raise ImageGenerationNotConfiguredError(
            "The configured image generation provider has invalid credentials."
        )
    return ImageModelTarget(
        provider_name=llm_provider.provider,
        model=model_configuration.name,
        credentials=credentials,
    )


def _default_image_model(db_session: Session) -> ImageModelTarget:
    return resolve_image_model(fetch_default_image_model(db_session))


def is_image_generation_configured(db_session: Session) -> bool:
    try:
        _default_image_model(db_session)
        return True
    except ImageGenerationNotConfiguredError:
        return False


def generate_images_with_default_config(
    prompt: str,
    shape: ImageShape = ImageShape.SQUARE,
    n: int = 1,
    quality: str | None = None,
    reference_images: list[ReferenceImage] | None = None,
) -> list[GeneratedImageData]:
    # Resolve provider/model/credentials in a short-lived session and release it
    # before the (slow, minutes-long) provider call, so a pooled DB connection
    # isn't pinned for the whole generation round-trip.
    with get_session_with_current_tenant() as db_session:
        target = _default_image_model(db_session)
    return generate_images_with_model(
        target=target,
        prompt=prompt,
        shape=shape,
        n=n,
        quality=quality,
        reference_images=reference_images,
    )


def generate_images_with_model(
    target: ImageModelTarget,
    prompt: str,
    shape: ImageShape = ImageShape.SQUARE,
    n: int = 1,
    quality: str | None = None,
    reference_images: list[ReferenceImage] | None = None,
) -> list[GeneratedImageData]:
    provider_name, model = target.provider_name, target.model
    provider = get_image_generation_provider(provider_name, target.credentials)

    if reference_images and not provider.supports_reference_images:
        raise ValueError(
            f"Provider '{provider_name}' does not support image edits / reference images."
        )

    return generate_images_with_provider(
        provider=provider,
        model=model,
        credentials=target.credentials,
        prompt=prompt,
        shape=shape,
        n=n,
        quality=quality,
        reference_images=reference_images,
    )
