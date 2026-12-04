import pytest

from onyx.db.models import LLMProvider
from onyx.voice.factory import build_transient_voice_provider, get_voice_provider
from onyx.voice.providers.openai import OpenAIVoiceProvider


def _openai_provider() -> LLMProvider:
    provider = LLMProvider(
        id=1,
        name="Voice Provider",
        provider="openai",
        api_base=None,
        voice_config={},
    )
    provider.api_key = None
    provider.api_secret = None
    return provider


@pytest.mark.parametrize("provider_type", ["OpenAI", " openai ", "\tOpenAI\n"])
def test_factory_normalizes_legacy_provider_type(provider_type: str) -> None:
    llm_provider = _openai_provider()
    llm_provider.provider = provider_type

    provider = get_voice_provider(llm_provider)

    assert isinstance(provider, OpenAIVoiceProvider)


def test_factory_passes_selected_models() -> None:
    llm_provider = _openai_provider()
    llm_provider.voice_config = {"default_voice": "echo"}

    provider = get_voice_provider(
        llm_provider, stt_model="whisper-1", tts_model="tts-1-hd"
    )

    assert isinstance(provider, OpenAIVoiceProvider)
    assert provider.stt_model == "whisper-1"
    assert provider.tts_model == "tts-1-hd"
    assert provider.default_voice == "echo"


def test_transient_provider_rejects_type_without_voice_client() -> None:
    with pytest.raises(ValueError, match="Unsupported voice provider type"):
        build_transient_voice_provider(provider_type="anthropic")
