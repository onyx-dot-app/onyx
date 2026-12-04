"""Unit tests for onyx.db.voice: voice providers stored as llm_provider rows
with STT / TTS models and STT / TTS model roles."""

from collections.abc import Generator
from itertools import count
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.db import voice
from onyx.db.enums import LLMModelFlowType, ModelRole
from onyx.db.models import LLMModelFlow, LLMProvider, ModelConfiguration
from onyx.db.voice import (
    build_transient_voice_provider,
    deactivate_stt_provider,
    deactivate_tts_provider,
    delete_voice_provider,
    fetch_default_stt_provider,
    fetch_default_tts_provider,
    fetch_voice_provider_by_id,
    fetch_voice_provider_by_type,
    fetch_voice_providers,
    set_default_stt_provider,
    set_default_tts_provider,
    upsert_voice_provider,
)
from onyx.error_handling.exceptions import OnyxError

_ids = count(100)


def _model(
    name: str,
    *flows: LLMModelFlowType,
    is_visible: bool = True,
    id: int | None = None,
) -> ModelConfiguration:
    model = ModelConfiguration(
        id=id if id is not None else next(_ids),
        name=name,
        is_visible=is_visible,
    )
    model.llm_model_flows = [LLMModelFlow(llm_model_flow_type=flow) for flow in flows]
    return model


def _provider(
    id: int = 1,
    name: str = "Test Provider",
    provider: str = "openai",
    models: list[ModelConfiguration] | None = None,
    voice_config: dict[str, Any] | None = None,
) -> LLMProvider:
    row = LLMProvider(
        id=id,
        name=name,
        provider=provider,
        is_public=True,
        is_auto_mode=False,
        voice_config=voice_config,
    )
    row.model_configurations = models or []
    return row


class FakeVoiceDb:
    """Stands in for the role table and model writes of onyx.db.voice."""

    def __init__(self, provider: LLMProvider | None) -> None:
        self.provider = provider
        self.roles: dict[ModelRole, int] = {}

    def ensure_model(
        self,
        _db_session: Any,
        provider: LLMProvider,
        name: str,
        flow: LLMModelFlowType,
        *,
        is_visible: bool,
        display_name: str | None = None,  # noqa: ARG002
    ) -> ModelConfiguration:
        for model in provider.model_configurations:
            if model.name == name:
                model.is_visible = model.is_visible or is_visible
                if flow not in model.llm_model_flow_types:
                    model.llm_model_flows.append(LLMModelFlow(llm_model_flow_type=flow))
                return model
        model = _model(name, flow, is_visible=is_visible)
        provider.model_configurations.append(model)
        return model

    def set_role(
        self, _db_session: Any, role: ModelRole, model_configuration_id: int | None
    ) -> None:
        if model_configuration_id is None:
            self.roles.pop(role, None)
        else:
            self.roles[role] = model_configuration_id


@pytest.fixture
def fake_db() -> Generator[FakeVoiceDb, None, None]:
    db = FakeVoiceDb(provider=None)
    with (
        patch.object(
            voice,
            "_fetch_voice_llm_provider",
            side_effect=lambda *_args, **_kwargs: db.provider,
        ),
        patch.object(
            voice,
            "_fetch_voice_role_model_ids",
            side_effect=lambda _session: dict(db.roles),
        ),
        patch.object(voice, "_ensure_model", side_effect=db.ensure_model),
        patch.object(voice, "_set_role__no_commit", side_effect=db.set_role),
    ):
        yield db


class TestFetchVoiceProviders:
    def test_maps_providers_to_voice_views(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        whisper = _model("whisper-1", LLMModelFlowType.STT)
        tts = _model("tts-1", LLMModelFlowType.TTS)
        hidden_tts = _model("tts-1-hd", LLMModelFlowType.TTS, is_visible=False)
        openai = _provider(
            id=1,
            name="OpenAI Voice",
            models=[whisper, tts, hidden_tts],
            voice_config={"default_voice": "alloy", "language": "en-US"},
        )
        azure = _provider(id=2, name="Azure", provider="azure_speech")
        mock_db_session.scalars.return_value.all.return_value = [openai, azure]
        fake_db.roles = {ModelRole.STT: whisper.id}

        result = fetch_voice_providers(mock_db_session)

        assert [s.provider.id for s in result] == [1, 2]
        first = result[0]
        assert first.provider_type == "openai"
        assert first.stt_model == "whisper-1"
        assert first.tts_model == "tts-1"
        assert first.is_default_stt is True
        assert first.is_default_tts is False
        assert first.default_voice == "alloy"
        assert first.settings == {"language": "en-US"}
        assert result[1].provider_type == "azure"
        assert result[1].stt_model is None

    def test_returns_empty_list_when_no_providers(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,  # noqa: ARG002
    ) -> None:
        mock_db_session.scalars.return_value.all.return_value = []

        assert fetch_voice_providers(mock_db_session) == []

    def test_tts_model_prefers_the_role_model(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        tts = _model("tts-1", LLMModelFlowType.TTS)
        tts_hd = _model("tts-1-hd", LLMModelFlowType.TTS)
        mock_db_session.scalars.return_value.all.return_value = [
            _provider(models=[tts, tts_hd])
        ]
        fake_db.roles = {ModelRole.TTS: tts_hd.id}

        (result,) = fetch_voice_providers(mock_db_session)

        assert result.tts_model == "tts-1-hd"
        assert result.is_default_tts is True


class TestFetchVoiceProviderById:
    def test_returns_snapshot_when_found(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=7, provider="zoom_ai")

        result = fetch_voice_provider_by_id(mock_db_session, 7)

        assert result is not None
        assert result.provider.id == 7
        assert result.provider_type == "zoom"

    def test_returns_none_when_not_found(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,  # noqa: ARG002
    ) -> None:
        assert fetch_voice_provider_by_id(mock_db_session, 999) is None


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

        result = fetch(mock_db_session)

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

        assert fetch(mock_db_session) is None


class TestFetchVoiceProviderByType:
    def test_returns_provider_when_found(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,  # noqa: ARG002
    ) -> None:
        mock_db_session.scalars.return_value.all.return_value = [
            _provider(id=1, provider="openai"),
            _provider(id=2, provider="azure_speech"),
        ]

        result = fetch_voice_provider_by_type(mock_db_session, " OpenAI ")

        assert result is not None
        assert result.provider.id == 1

    def test_returns_none_when_not_found(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,  # noqa: ARG002
    ) -> None:
        mock_db_session.scalars.return_value.all.return_value = []

        assert fetch_voice_provider_by_type(mock_db_session, "nonexistent") is None

    def test_rejects_ambiguous_matches(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,  # noqa: ARG002
    ) -> None:
        mock_db_session.scalars.return_value.all.return_value = [
            _provider(id=1, provider="openai"),
            _provider(id=2, provider="openai"),
        ]

        with pytest.raises(OnyxError, match="Multiple voice providers match"):
            fetch_voice_provider_by_type(mock_db_session, "openai")


class TestUpsertVoiceProvider:
    def test_creates_new_provider_with_models(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,  # noqa: ARG002
    ) -> None:
        result = upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=None,
            name="ElevenLabs",
            provider_type="ElevenLabs",
            api_key="test-key",
            api_key_changed=True,
            stt_model="scribe_v1",
            tts_model="eleven_multilingual_v2",
            default_voice="voice-1",
        )

        mock_db_session.add.assert_called_once()
        added = mock_db_session.add.call_args[0][0]
        assert isinstance(added, LLMProvider)
        assert added.name == "ElevenLabs"
        assert added.provider == "elevenlabs"
        assert added.is_public is True
        assert added.is_auto_mode is False
        assert added.voice_config == {"default_voice": "voice-1"}
        assert result.provider_type == "elevenlabs"
        assert result.stt_model == "scribe_v1"
        assert result.tts_model == "eleven_multilingual_v2"
        assert result.default_voice == "voice-1"

    def test_maps_azure_to_azure_speech(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,  # noqa: ARG002
    ) -> None:
        result = upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=None,
            name="Azure",
            provider_type="azure",
            api_key="test-key",
            api_key_changed=True,
            custom_config={"speech_region": "westus"},
        )

        assert result.provider.provider == "azure_speech"
        assert result.provider_type == "azure"
        assert result.settings == {"speech_region": "westus"}

    def test_rejects_unknown_type(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,  # noqa: ARG002
    ) -> None:
        with pytest.raises(OnyxError, match="Unsupported voice provider type"):
            upsert_voice_provider(
                db_session=mock_db_session,
                provider_id=None,
                name="Bad",
                provider_type="nope",
                api_key="k",
                api_key_changed=True,
            )

    def test_updates_existing_provider(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=1, name="Old Name")

        result = upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=1,
            name="Updated Name",
            provider_type="elevenlabs",
            api_key="new-key",
            api_key_changed=True,
        )

        mock_db_session.add.assert_not_called()
        assert result.provider is fake_db.provider
        assert fake_db.provider.name == "Updated Name"
        assert fake_db.provider.provider == "elevenlabs"

    def test_raises_when_provider_not_found(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,  # noqa: ARG002
    ) -> None:
        with pytest.raises(OnyxError) as exc_info:
            upsert_voice_provider(
                db_session=mock_db_session,
                provider_id=999,
                name="Test",
                provider_type="openai",
                api_key=None,
                api_key_changed=False,
            )

        assert "No voice provider with id 999" in str(exc_info.value)

    def test_zoom_cannot_change_type(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=1, provider="zoom_ai")

        with pytest.raises(OnyxError, match="cannot change provider type"):
            upsert_voice_provider(
                db_session=mock_db_session,
                provider_id=1,
                name="Zoom",
                provider_type="openai",
                api_key=None,
                api_key_changed=False,
            )

    def test_provider_with_language_models_cannot_change_type(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(
            id=1, models=[_model("gpt-6-luna", LLMModelFlowType.CHAT)]
        )

        with pytest.raises(OnyxError, match="language models"):
            upsert_voice_provider(
                db_session=mock_db_session,
                provider_id=1,
                name="Test",
                provider_type="elevenlabs",
                api_key=None,
                api_key_changed=False,
            )

    def test_does_not_update_api_key_when_not_changed(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=1)
        fake_db.provider.api_key = "original-key"  # ty: ignore[invalid-assignment]
        original_api_key = fake_db.provider.api_key

        upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=1,
            name="Test",
            provider_type="openai",
            api_key="new-key",
            api_key_changed=False,
        )

        assert fake_db.provider.api_key is original_api_key

    def test_updates_api_secret_when_changed(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=1, provider="zoom_ai")
        fake_db.provider.api_secret = "original-secret"  # ty: ignore[invalid-assignment]

        upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=1,
            name="Zoom",
            provider_type="zoom",
            api_key=None,
            api_key_changed=False,
            api_secret="new-secret",
            api_secret_changed=True,
        )

        assert fake_db.provider.api_secret is not None
        assert fake_db.provider.api_secret.get_value(apply_mask=False) == "new-secret"

    def test_preserves_api_secret_when_not_changed(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=1, provider="zoom_ai")
        fake_db.provider.api_secret = "original-secret"  # ty: ignore[invalid-assignment]
        original_api_secret = fake_db.provider.api_secret

        upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=1,
            name="Zoom",
            provider_type="zoom",
            api_key=None,
            api_key_changed=False,
            api_secret="new-secret",
            api_secret_changed=False,
        )

        assert fake_db.provider.api_secret is original_api_secret

    def test_sets_api_secret_when_missing_even_if_not_changed(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=1, provider="zoom_ai")

        upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=1,
            name="Zoom",
            provider_type="zoom",
            api_key=None,
            api_key_changed=False,
            api_secret="new-secret",
            api_secret_changed=False,
        )

        assert fake_db.provider.api_secret is not None
        assert fake_db.provider.api_secret.get_value(apply_mask=False) == "new-secret"

    def test_preserves_settings_when_custom_config_omitted(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(
            id=1,
            provider="azure_speech",
            voice_config={
                "speech_region": "swedencentral",
                "stt_languages": ["en-US", "fr-FR"],
                "default_voice": "old-voice",
            },
        )

        upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=1,
            name="Test",
            provider_type="azure",
            api_key=None,
            api_key_changed=False,
            default_voice="new-voice",
        )

        assert fake_db.provider.voice_config == {
            "speech_region": "swedencentral",
            "stt_languages": ["en-US", "fr-FR"],
            "default_voice": "new-voice",
        }

    def test_clears_settings_with_empty_dict(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(
            id=1, provider="azure_speech", voice_config={"speech_region": "x"}
        )

        result = upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=1,
            name="Test",
            provider_type="azure",
            api_key=None,
            api_key_changed=False,
            custom_config={},
        )

        assert fake_db.provider.voice_config == {}
        assert result.settings == {}

    def test_selecting_a_model_hides_the_others_of_its_direction(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        tts = _model("tts-1", LLMModelFlowType.TTS)
        whisper = _model("whisper-1", LLMModelFlowType.STT)
        fake_db.provider = _provider(id=1, models=[tts, whisper])

        result = upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=1,
            name="Test",
            provider_type="openai",
            api_key=None,
            api_key_changed=False,
            stt_model="whisper-1",
            tts_model="tts-1-hd",
        )

        assert tts.is_visible is False
        assert whisper.is_visible is True
        assert result.tts_model == "tts-1-hd"
        assert result.stt_model == "whisper-1"

    def test_role_follows_the_selected_model(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        tts = _model("tts-1", LLMModelFlowType.TTS)
        fake_db.provider = _provider(id=1, models=[tts])
        fake_db.roles = {ModelRole.TTS: tts.id}

        result = upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=1,
            name="Test",
            provider_type="openai",
            api_key=None,
            api_key_changed=False,
            tts_model="tts-1-hd",
        )

        assert fake_db.roles[ModelRole.TTS] != tts.id
        assert result.is_default_tts is True
        assert result.tts_model == "tts-1-hd"

    def test_no_model_clears_a_role_on_this_provider(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        whisper = _model("whisper-1", LLMModelFlowType.STT)
        fake_db.provider = _provider(id=1, models=[whisper])
        fake_db.roles = {ModelRole.STT: whisper.id}

        result = upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=1,
            name="Test",
            provider_type="openai",
            api_key=None,
            api_key_changed=False,
        )

        assert ModelRole.STT not in fake_db.roles
        assert whisper.is_visible is False
        assert result.stt_model is None
        assert result.is_default_stt is False

    def test_activates_stt_and_tts_when_requested(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=1)

        result = upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=1,
            name="Test",
            provider_type="openai",
            api_key=None,
            api_key_changed=False,
            stt_model="whisper-1",
            tts_model="tts-1",
            activate_stt=True,
            activate_tts=True,
        )

        assert set(fake_db.roles) == {ModelRole.STT, ModelRole.TTS}
        assert result.is_default_stt is True
        assert result.is_default_tts is True

    def test_activate_without_a_model_is_rejected(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=1)

        with pytest.raises(OnyxError, match="speech-to-text model"):
            upsert_voice_provider(
                db_session=mock_db_session,
                provider_id=1,
                name="Test",
                provider_type="openai",
                api_key=None,
                api_key_changed=False,
                activate_stt=True,
            )

    def test_decision_mode_adds_decision_models_to_the_same_zoom_provider(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=3, provider="zoom_ai")

        result = upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=3,
            name="Zoom",
            provider_type="zoom",
            api_key="key",
            api_key_changed=True,
            api_secret="secret",
            api_secret_changed=True,
            stt_model="scribe-live",
            link_decision_provider=True,
        )

        models = {mc.name: mc for mc in fake_db.provider.model_configurations}
        assert set(models) == {"scribe-live", "zoom-decisions", "zoom-decisions-pro"}
        for name in ("zoom-decisions", "zoom-decisions-pro"):
            assert models[name].llm_model_flow_types == [LLMModelFlowType.DECISION]
            assert models[name].is_visible is False
        assert result.provider.id == 3
        assert result.stt_model == "scribe-live"

    def test_voice_mode_keeps_existing_zoom_decision_models(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        decision = _model("zoom-decisions", LLMModelFlowType.DECISION, is_visible=False)
        fake_db.provider = _provider(id=3, provider="zoom_ai", models=[decision])

        upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=3,
            name="Zoom",
            provider_type="zoom",
            api_key=None,
            api_key_changed=False,
            stt_model="scribe-live",
        )

        names = {mc.name for mc in fake_db.provider.model_configurations}
        assert {"zoom-decisions", "zoom-decisions-pro"} <= names

    def test_voice_mode_does_not_add_decision_models(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=3, provider="zoom_ai")

        upsert_voice_provider(
            db_session=mock_db_session,
            provider_id=3,
            name="Zoom",
            provider_type="zoom",
            api_key=None,
            api_key_changed=False,
            stt_model="scribe-live",
        )

        assert [mc.name for mc in fake_db.provider.model_configurations] == [
            "scribe-live"
        ]


class TestDeleteVoiceProvider:
    def test_removes_the_llm_provider_when_found(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=1)

        with patch.object(voice, "remove_llm_provider") as remove:
            delete_voice_provider(mock_db_session, 1)

        remove.assert_called_once_with(mock_db_session, 1, commit=False)

    def test_does_nothing_when_provider_not_found(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,  # noqa: ARG002
    ) -> None:
        with patch.object(voice, "remove_llm_provider") as remove:
            delete_voice_provider(mock_db_session, 999)

        remove.assert_not_called()


class TestSetDefaultProviders:
    def test_set_default_stt_provider_sets_the_role(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        whisper = _model("whisper-1", LLMModelFlowType.STT)
        fake_db.provider = _provider(id=1, models=[whisper])

        result = set_default_stt_provider(db_session=mock_db_session, provider_id=1)

        assert fake_db.roles == {ModelRole.STT: whisper.id}
        assert result.is_default_stt is True

    def test_set_default_stt_provider_needs_an_stt_model(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        fake_db.provider = _provider(id=1)

        with pytest.raises(OnyxError, match="no speech-to-text model"):
            set_default_stt_provider(db_session=mock_db_session, provider_id=1)

    @pytest.mark.parametrize(
        "set_default", [set_default_stt_provider, set_default_tts_provider]
    )
    def test_raises_when_not_found(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,  # noqa: ARG002
        set_default: Any,
    ) -> None:
        with pytest.raises(OnyxError) as exc_info:
            set_default(db_session=mock_db_session, provider_id=999)

        assert "No voice provider with id 999" in str(exc_info.value)

    def test_set_default_tts_provider_sets_the_role(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        tts = _model("tts-1", LLMModelFlowType.TTS)
        fake_db.provider = _provider(id=1, models=[tts])

        result = set_default_tts_provider(db_session=mock_db_session, provider_id=1)

        assert fake_db.roles == {ModelRole.TTS: tts.id}
        assert result.is_default_tts is True

    def test_set_default_tts_provider_selects_the_given_model(
        self, mock_db_session: MagicMock, fake_db: FakeVoiceDb
    ) -> None:
        tts = _model("tts-1", LLMModelFlowType.TTS)
        fake_db.provider = _provider(id=1, models=[tts])

        result = set_default_tts_provider(
            db_session=mock_db_session, provider_id=1, tts_model="tts-1-hd"
        )

        assert result.tts_model == "tts-1-hd"
        assert result.is_default_tts is True
        assert tts.is_visible is False


class TestDeactivateProviders:
    @pytest.mark.parametrize(
        "deactivate,role,flow",
        [
            (deactivate_stt_provider, ModelRole.STT, LLMModelFlowType.STT),
            (deactivate_tts_provider, ModelRole.TTS, LLMModelFlowType.TTS),
        ],
    )
    def test_clears_the_role_on_this_provider(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,
        deactivate: Any,
        role: ModelRole,
        flow: LLMModelFlowType,
    ) -> None:
        model = _model("model", flow)
        fake_db.provider = _provider(id=1, models=[model])
        fake_db.roles = {role: model.id}

        deactivate(db_session=mock_db_session, provider_id=1)

        assert role not in fake_db.roles

    @pytest.mark.parametrize(
        "deactivate,role",
        [
            (deactivate_stt_provider, ModelRole.STT),
            (deactivate_tts_provider, ModelRole.TTS),
        ],
    )
    def test_keeps_a_role_on_another_provider(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,
        deactivate: Any,
        role: ModelRole,
    ) -> None:
        fake_db.provider = _provider(id=1)
        fake_db.roles = {role: 12345}

        deactivate(db_session=mock_db_session, provider_id=1)

        assert fake_db.roles == {role: 12345}

    @pytest.mark.parametrize(
        "deactivate", [deactivate_stt_provider, deactivate_tts_provider]
    )
    def test_raises_when_not_found(
        self,
        mock_db_session: MagicMock,
        fake_db: FakeVoiceDb,  # noqa: ARG002
        deactivate: Any,
    ) -> None:
        with pytest.raises(OnyxError) as exc_info:
            deactivate(db_session=mock_db_session, provider_id=999)

        assert "No voice provider with id 999" in str(exc_info.value)


class TestBuildTransientVoiceProvider:
    def test_builds_unsaved_provider_with_voice_type(self) -> None:
        provider = build_transient_voice_provider(
            provider_type="azure",
            api_key="key",
            api_base="https://westus.api.cognitive.microsoft.com/",
            custom_config={"speech_region": "westus"},
        )

        assert provider.id is None
        assert provider.provider == "azure_speech"
        assert provider.voice_config == {"speech_region": "westus"}
        assert provider.api_key is not None
        assert provider.api_key.get_value(apply_mask=False) == "key"

    def test_rejects_unknown_type(self) -> None:
        with pytest.raises(ValueError):
            build_transient_voice_provider(provider_type="nope")
