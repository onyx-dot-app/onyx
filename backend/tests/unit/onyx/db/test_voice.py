"""Unit tests for the transient provider that the admin voice test and the voice
listing build."""

import pytest

from onyx.voice.factory import build_transient_voice_provider


class TestBuildTransientVoiceProvider:
    def test_builds_unsaved_provider_with_voice_type(self) -> None:
        provider = build_transient_voice_provider(
            provider_type="azure_speech",
            api_key="key",
            api_base="https://westus.api.cognitive.microsoft.com/",
            voice_config={"speech_region": "westus"},
        )

        assert provider.id is None
        assert provider.provider == "azure_speech"
        assert provider.voice_config == {"speech_region": "westus"}
        assert provider.api_key is not None
        assert provider.api_key.get_value(apply_mask=False) == "key"

    def test_rejects_unknown_type(self) -> None:
        with pytest.raises(ValueError):
            build_transient_voice_provider(provider_type="nope")
