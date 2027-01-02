from pydantic import BaseModel

from onyx.server.manage.llm.models import EnabledModelFields


class TestImageGenerationRequest(BaseModel):
    """Request model for testing image generation API key."""

    model_name: str  # e.g., "gpt-image-2.5-flare"
    provider: str | None = None  # e.g., "openai", "azure"
    api_key: str | None = None

    custom_config: dict[str, str] | None = None

    api_base: str | None = None
    api_version: str | None = None
    deployment_name: str | None = None
    # The model behind an aliased deployment.
    base_model: str | None = None


class ImageGenerationProviderModel(EnabledModelFields):
    """An image model a provider can serve. `is_enabled` is its row's, as for
    every other model; False with no row."""

    name: str
    # The stored name of a saved model; null shows `name`.
    display_name: str | None
    # The model behind an aliased deployment (an Azure image deployment).
    base_model: str | None = None
    # The suggested name of a model with no saved row.
    starter_display_name: str | None = None
    # Catalog or model name says this is an image generation model.
    is_recommended: bool
    # The saved row, if any. None for a model with no row yet.
    model_configuration_id: int | None
    # The row has the image generation capability: it was saved as an image
    # model.
    supports_image_generation: bool


class ImageGenerationLLMProvider(BaseModel):
    llm_provider_id: int
    llm_provider_name: str | None
    provider: str
    is_public: bool
    models: list[ImageGenerationProviderModel]
