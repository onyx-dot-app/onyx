from typing import Any

from onyx.db.models import LLMProvider
from onyx.llm.model_catalog import voice_model_id
from onyx.utils.sensitive import SensitiveValue
from onyx.voice.interface import (
    VoiceProviderInterface,
    default_voice_from_config,
    voice_provider_type_for_llm,
    voice_settings_from_config,
)


def _extract_sensitive_string(
    value: SensitiveValue[str] | str | None,
) -> str | None:
    if value is None or isinstance(value, str):
        return value
    return value.get_value(apply_mask=False)


def get_voice_provider(
    provider: LLMProvider,
    *,
    stt_model: str | None = None,
    tts_model: str | None = None,
) -> VoiceProviderInterface:
    """Build the voice client for an llm_provider and the STT / TTS models to use.

    `provider` can come from the DB or be built in memory (not saved), with
    plain string credentials. The default voice and provider settings come
    from its voice_config.

    Raises:
        ValueError: If the provider type has no voice client
    """
    provider_type = voice_provider_type_for_llm(provider.provider)
    # A saved name can carry a `provider/` prefix; the API takes the bare id.
    if stt_model is not None:
        stt_model = voice_model_id(provider.provider, stt_model)
    if tts_model is not None:
        tts_model = voice_model_id(provider.provider, tts_model)

    # Handle both SensitiveValue (from DB) and plain string (from temp model)
    api_key = _extract_sensitive_string(provider.api_key)
    api_secret = _extract_sensitive_string(provider.api_secret)
    api_base = provider.api_base
    settings = voice_settings_from_config(provider.voice_config) or {}
    default_voice = default_voice_from_config(provider.voice_config)

    if provider_type == "openai":
        from onyx.voice.providers.openai import OpenAIVoiceProvider

        return OpenAIVoiceProvider(
            api_key=api_key,
            api_base=api_base,
            stt_model=stt_model,
            tts_model=tts_model,
            default_voice=default_voice,
        )

    elif provider_type == "azure":
        from onyx.voice.providers.azure import AzureVoiceProvider

        return AzureVoiceProvider(
            api_key=api_key,
            api_base=api_base,
            custom_config=settings,
            stt_model=stt_model,
            tts_model=tts_model,
            default_voice=default_voice,
        )

    elif provider_type == "elevenlabs":
        from onyx.voice.providers.elevenlabs import ElevenLabsVoiceProvider

        return ElevenLabsVoiceProvider(
            api_key=api_key,
            api_base=api_base,
            stt_model=stt_model,
            tts_model=tts_model,
            default_voice=default_voice,
        )

    elif provider_type == "zoom":
        from onyx.voice.providers.zoom import ZoomVoiceProvider

        return ZoomVoiceProvider(
            api_key=api_key,
            api_secret=api_secret,
            custom_config=settings,
            stt_model=stt_model,
        )

    else:
        raise ValueError(f"Unsupported voice provider type: {provider.provider}")


def build_transient_voice_provider(
    *,
    provider_type: str,
    api_key: str | None = None,
    api_secret: str | None = None,
    api_base: str | None = None,
    voice_config: dict[str, Any] | None = None,
) -> LLMProvider:
    """An unsaved llm_provider of `provider_type` (an llm_provider.provider),
    for testing credentials or listing voices.

    Raises:
        ValueError: If the provider type has no voice client
    """
    if voice_provider_type_for_llm(provider_type) is None:
        raise ValueError(f"Unsupported voice provider type: {provider_type}")
    provider = LLMProvider(
        name="__test__",
        provider=provider_type,
        api_base=api_base,
        voice_config=voice_config or {},
    )
    provider.api_key = api_key  # ty: ignore[invalid-assignment]
    provider.api_secret = api_secret  # ty: ignore[invalid-assignment]
    return provider
