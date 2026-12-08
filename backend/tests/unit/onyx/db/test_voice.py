"""Unit tests for onyx.db.voice: the STT / TTS model roles the voice runtime
reads, and the transient provider the admin test and voice listing build."""

from itertools import count
from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.db.enums import LLMModelFlowType
from onyx.db.models import LLMModelFlow, LLMProvider, ModelConfiguration
from onyx.db.voice import fetch_default_stt_provider, fetch_default_tts_provider
from onyx.voice.factory import build_transient_voice_provider

_ids = count(100)


def _model(name: str, *flows: LLMModelFlowType) -> ModelConfiguration:
    model = ModelConfiguration(id=next(_ids), name=name, is_enabled=True)
    model.llm_model_flows = [LLMModelFlow(llm_model_flow_type=flow) for flow in flows]
    return model


def _provider(provider: str = "openai") -> LLMProvider:
    return LLMProvider(
        id=1,
        name="Test Provider",
        provider=provider,
        is_public=True,
        is_auto_mode=False,
    )


class TestFetchDefaultProviders:
    @pytest.mark.parametrize(
        "fetch", [fetch_default_stt_provider, fetch_default_tts_provider]
    )
    def test_returns_role_model_and_provider(
        self, mock_db_session: MagicMock, fetch: Any
    ) -> None:
        provider = _provider(provider="elevenlabs")
        model = _model("eleven_multilingual_v2", LLMModelFlowType.TTS)
        model.llm_provider = provider
        mock_db_session.scalar.return_value = model

        result = fetch(mock_db_session, MagicMock())

        assert result is not None
        assert result.provider is provider
        assert result.provider_type == "elevenlabs"
        assert result.model_name == "eleven_multilingual_v2"

    @pytest.mark.parametrize(
        "fetch", [fetch_default_stt_provider, fetch_default_tts_provider]
    )
    def test_returns_none_when_role_is_empty(
        self, mock_db_session: MagicMock, fetch: Any
    ) -> None:
        mock_db_session.scalar.return_value = None

        assert fetch(mock_db_session, MagicMock()) is None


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
