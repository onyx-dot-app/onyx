from __future__ import annotations

from typing import TYPE_CHECKING, Any

from onyx.image_gen.exceptions import ImageProviderCredentialsError
from onyx.image_gen.interfaces import (
    ImageGenerationProvider,
    ImageGenerationProviderCredentials,
    ReferenceImage,
)
from onyx.llm.model_capabilities import model_identity_names
from onyx.tracing.flows import LLMFlow
from onyx.tracing.llm_utils import traced_llm_call

if TYPE_CHECKING:
    from onyx.image_gen.interfaces import ImageGenerationResponse


class AzureImageGenerationProvider(ImageGenerationProvider):
    _GPT_IMAGE_MODEL_PREFIX = "gpt-image-"
    _DALL_E_2_MODEL_NAME = "dall-e-2"

    def __init__(
        self,
        api_key: str,
        api_base: str,
        api_version: str,
        deployment_name: str | None = None,
        base_model: str | None = None,
    ):
        self._api_key = api_key
        self._api_base = api_base
        self._api_version = api_version
        self._deployment_name = deployment_name
        self._base_model = base_model

    @classmethod
    def validate_credentials(
        cls,
        credentials: ImageGenerationProviderCredentials,
    ) -> bool:
        return all(
            [
                credentials.api_key,
                credentials.api_base,
                credentials.api_version,
            ]
        )

    @classmethod
    def _build_from_credentials(
        cls,
        credentials: ImageGenerationProviderCredentials,
    ) -> AzureImageGenerationProvider:
        if not credentials.api_key:
            raise ImageProviderCredentialsError(
                "Azure image generation needs an API key"
            )
        if not credentials.api_base:
            raise ImageProviderCredentialsError(
                "Azure image generation needs an API base"
            )
        if not credentials.api_version:
            raise ImageProviderCredentialsError(
                "Azure image generation needs an API version"
            )

        return cls(
            api_key=credentials.api_key,
            api_base=credentials.api_base,
            api_version=credentials.api_version,
            deployment_name=credentials.deployment_name,
            base_model=credentials.base_model,
        )

    @property
    def supports_reference_images(self) -> bool:
        return True

    @property
    def max_reference_images(self) -> int:
        return 16

    def _normalize_model_name(self, model: str) -> str:
        return model.rsplit("/", 1)[-1]

    def _model_supports_image_edits(self, model: str) -> bool:
        normalized_model = self._normalize_model_name(
            model_identity_names(model, self._deployment_name, self._base_model)[0]
        )
        return (
            normalized_model.startswith(self._GPT_IMAGE_MODEL_PREFIX)
            or normalized_model == self._DALL_E_2_MODEL_NAME
        )

    def generate_image(
        self,
        prompt: str,
        model: str,
        size: str,
        n: int,
        quality: str | None = None,
        reference_images: list[ReferenceImage] | None = None,
        **kwargs: Any,
    ) -> ImageGenerationResponse:
        deployment = self._deployment_name or model
        model_name = f"azure/{deployment}"
        # The model behind the deployment; the catalog prices the call by it.
        catalog_model = model_identity_names(
            model, self._deployment_name, self._base_model
        )[0]

        if reference_images:
            if not self._model_supports_image_edits(model):
                raise ValueError(
                    f"Model '{model}' does not support image edits with reference images."
                )

            normalized_model = self._normalize_model_name(catalog_model)
            if (
                normalized_model == self._DALL_E_2_MODEL_NAME
                and len(reference_images) > 1
            ):
                raise ValueError(
                    "Model 'dall-e-2' only supports a single reference image for edits."
                )

            from litellm import image_edit

            from onyx.llm.litellm_singleton.ssrf_guard import guard_litellm_requests

            with (
                traced_llm_call(
                    flow=LLMFlow.IMAGE_EDIT,
                    model=deployment,
                    provider="azure",
                    image_count=n,
                    input_messages=[{"role": "user", "content": prompt}],
                ) as span,
                guard_litellm_requests(True),
            ):
                if catalog_model != deployment:
                    span.span_data.routed_model = catalog_model
                return image_edit(
                    image=[image.data for image in reference_images],
                    prompt=prompt,
                    model=model_name,
                    api_key=self._api_key,
                    api_base=self._api_base,
                    api_version=self._api_version,
                    size=size,
                    n=n,
                    quality=quality,
                    **kwargs,
                )

        from litellm import image_generation

        from onyx.llm.litellm_singleton.ssrf_guard import guard_litellm_requests

        with (
            traced_llm_call(
                flow=LLMFlow.IMAGE_GENERATION,
                model=deployment,
                provider="azure",
                image_count=n,
                input_messages=[{"role": "user", "content": prompt}],
            ) as span,
            guard_litellm_requests(True),
        ):
            if catalog_model != deployment:
                span.span_data.routed_model = catalog_model
            return image_generation(
                prompt=prompt,
                model=model_name,
                api_key=self._api_key,
                api_base=self._api_base,
                api_version=self._api_version,
                size=size,
                n=n,
                quality=quality,
                **kwargs,
            )
