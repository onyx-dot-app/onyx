from onyx.db.models import VoiceProvider
from onyx.utils.sensitive import SensitiveValue
from onyx.voice.interface import VoiceProviderInterface, normalize_provider_type


def _extract_sensitive_string(
    value: SensitiveValue[str] | str | None,
) -> str | None:
    if value is None or isinstance(value, str):
        return value
    return value.get_value(apply_mask=False)


def get_voice_provider(
    provider: VoiceProvider, *, tts_model_override: str | None = None
) -> VoiceProviderInterface:
    """
    Factory function to get the appropriate voice provider implementation.

    Args:
        provider: VoiceProvider model instance (can be from DB or constructed temporarily)
        tts_model_override: Candidate model to validate without mutating the stored row.

    Returns:
        VoiceProviderInterface implementation

    Raises:
        ValueError: If provider_type is not supported
    """
    provider_type = normalize_provider_type(provider.provider_type)

    # Handle both SensitiveValue (from DB) and plain string (from temp model)
    api_key = _extract_sensitive_string(provider.api_key)
    api_secret = _extract_sensitive_string(provider.api_secret)
    api_base = provider.api_base
    custom_config = provider.custom_config
    stt_model = provider.stt_model
    tts_model = (
        tts_model_override if tts_model_override is not None else provider.tts_model
    )
    default_voice = provider.default_voice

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
            custom_config=custom_config or {},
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

    elif provider_type == "inworld":
        from onyx.voice.providers.inworld import InworldVoiceProvider

        return InworldVoiceProvider(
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
            custom_config=custom_config or {},
            stt_model=stt_model,
        )

    else:
        raise ValueError(f"Unsupported voice provider type: {provider_type}")
