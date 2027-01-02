from __future__ import annotations

from typing import TYPE_CHECKING, Any

from onyx.image_gen.exceptions import ImageProviderCredentialsError
from onyx.image_gen.interfaces import (
    ImageGenerationProvider,
    ImageGenerationProviderCredentials,
    ReferenceImage,
)
from onyx.tracing.flows import LLMFlow
from onyx.tracing.llm_utils import traced_llm_call

if TYPE_CHECKING:
    from onyx.image_gen.interfaces import ImageGenerationResponse


class OpenAIImageGenerationProvider(ImageGenerationProvider):
    _GPT_IMAGE_MODEL_PREFIX = "gpt-image-"
    _DALL_E_2_MODEL_NAME = "dall-e-2"

    def __init__(
        self,
        api_key: str,
        api_base: str | None = None,
    ):
        self._api_key = api_key
        self._api_base = api_base

    @classmethod
    def validate_credentials(
        cls,
        credentials: ImageGenerationProviderCredentials,
    ) -> bool:
        return bool(credentials.api_key)

    @classmethod
    def _build_from_credentials(
        cls,
        credentials: ImageGenerationProviderCredentials,
    ) -> OpenAIImageGenerationProvider:
        if not credentials.api_key:
            raise ImageProviderCredentialsError(
                "OpenAI image generation needs an API key"
            )

        return cls(
            api_key=credentials.api_key,
            api_base=credentials.api_base,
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
        normalized_model = self._normalize_model_name(model)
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
        normalized_model = self._normalize_model_name(model)
        # Explicitly prefix with `openai/` so LiteLLM routes correctly even
        # for models not yet in its built-in registry (e.g. new gpt-image-* releases).
        litellm_model = f"openai/{normalized_model}"

        if reference_images:
            if not self._model_supports_image_edits(model):
                raise ValueError(
                    f"Model '{model}' does not support image edits with reference images."
                )

            if (
                normalized_model == self._DALL_E_2_MODEL_NAME
                and len(reference_images) > 1
            ):
                raise ValueError(
                    "Model 'dall-e-2' only supports a single reference image for edits."
                )

            from litellm import image_edit

            from onyx.llm.litellm_singleton.ssrf_guard import (
                guard_litellm_requests,
                sends_to_configured_base_url,
            )

            with (
                traced_llm_call(
                    flow=LLMFlow.IMAGE_EDIT,
                    model=normalized_model,
                    provider="openai",
                    image_count=n,
                    input_messages=[{"role": "user", "content": prompt}],
                ),
                guard_litellm_requests(
                    sends_to_configured_base_url({"api_base": self._api_base, **kwargs})
                ),
            ):
                return image_edit(
                    image=[image.data for image in reference_images],
                    prompt=prompt,
                    model=litellm_model,
                    api_key=self._api_key,
                    api_base=self._api_base,
                    size=size,
                    n=n,
                    quality=quality,
                    **kwargs,
                )

        from litellm import image_generation

        from onyx.llm.litellm_singleton.ssrf_guard import (
            guard_litellm_requests,
            sends_to_configured_base_url,
        )

        with (
            traced_llm_call(
                flow=LLMFlow.IMAGE_GENERATION,
                model=normalized_model,
                provider="openai",
                image_count=n,
                input_messages=[{"role": "user", "content": prompt}],
            ),
            guard_litellm_requests(
                sends_to_configured_base_url({"api_base": self._api_base, **kwargs})
            ),
        ):
            return image_generation(
                prompt=prompt,
                model=litellm_model,
                api_key=self._api_key,
                api_base=self._api_base,
                size=size,
                n=n,
                quality=quality,
                **kwargs,
            )
