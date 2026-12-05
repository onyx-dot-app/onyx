from unittest.mock import MagicMock

import pytest

from onyx.db.models import LLMProvider
from onyx.db.voice import VoiceProviderSnapshot
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.voice.api import (
    STORED_API_SECRET_PLACEHOLDER,
    _provider_to_view,
    upsert_voice_provider_endpoint,
)
from onyx.server.manage.voice.api import (
    test_voice_provider as voice_provider_test_endpoint,
)
from onyx.server.manage.voice.models import (
    VoiceProviderTestRequest,
    VoiceProviderUpsertRequest,
)


def _make_provider(
    provider_type: str = "openai",
    settings: dict[str, object] | None = None,
) -> VoiceProviderSnapshot:
    provider = LLMProvider(
        id=1,
        name="Test",
        provider="azure_speech" if provider_type == "azure" else provider_type,
        api_base=None,
        voice_config=settings if settings is not None else {},
    )
    provider.api_key = None
    provider.api_secret = None
    return VoiceProviderSnapshot(
        provider=provider,
        provider_type=provider_type,
        stt_model=None,
        tts_model=None,
        is_default_stt=False,
        is_default_tts=False,
        default_voice=None,
        settings=settings if settings is not None else {},
    )


def test_provider_to_view_returns_fixed_secret_placeholder() -> None:
    provider = _make_provider()
    provider.provider.api_key = "provider-key"  # ty: ignore[invalid-assignment]
    provider.provider.api_secret = "actual-secret-value"  # ty: ignore[invalid-assignment]

    view = _provider_to_view(provider)

    assert view.api_key is not None
    assert view.api_key != "provider-key"
    assert view.api_secret == STORED_API_SECRET_PLACEHOLDER
    assert "actual" not in view.api_secret


def test_provider_to_view_strips_legacy_custom_config_credentials() -> None:
    provider = _make_provider(
        settings={
            "speech_region": "us-east",
            "nested": {
                "API_SECRET": "legacy-secret",
                "allowed": [{"api_key": "legacy-key"}, {"voice": "alloy"}],
            },
        }
    )

    view = _provider_to_view(provider)

    assert view.custom_config == {
        "speech_region": "us-east",
        "nested": {
            "allowed": [{}, {"voice": "alloy"}],
        },
    }


@pytest.mark.asyncio
async def test_upsert_rejects_custom_config_credentials() -> None:
    with pytest.raises(OnyxError, match="custom_config cannot contain"):
        await upsert_voice_provider_endpoint(
            VoiceProviderUpsertRequest(
                name="Test",
                provider_type="openai",
                api_key="key",
                api_key_changed=True,
                custom_config={"nested": [{"api_secret": "secret"}]},
            ),
            MagicMock(),
            MagicMock(),
        )


@pytest.mark.asyncio
async def test_voice_provider_test_uses_stored_secret_independently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored_provider = _make_provider()
    stored_provider.provider.api_secret = "stored-secret"  # ty: ignore[invalid-assignment]

    monkeypatch.setattr(
        "onyx.server.manage.voice.api.fetch_voice_provider_by_id",
        lambda *_args, **_kwargs: stored_provider,
    )
    db_session = MagicMock()
    captured_provider: LLMProvider | None = None

    class MockTestVoiceProvider:
        async def validate_credentials(self) -> None:
            return None

    def mock_get_voice_provider(
        provider: LLMProvider, **_kwargs: object
    ) -> MockTestVoiceProvider:
        nonlocal captured_provider
        captured_provider = provider
        return MockTestVoiceProvider()

    monkeypatch.setattr(
        "onyx.server.manage.voice.api.get_voice_provider", mock_get_voice_provider
    )

    await voice_provider_test_endpoint(
        VoiceProviderTestRequest(
            id=1,
            provider_type="openai",
            api_key="provided-key",
            use_stored_secret=True,
        ),
        MagicMock(),
        db_session,
    )

    assert captured_provider is not None
    assert captured_provider.api_key is not None
    assert captured_provider.api_secret is not None
    assert captured_provider.api_key.get_value(apply_mask=False) == "provided-key"
    assert captured_provider.api_secret.get_value(apply_mask=False) == "stored-secret"


@pytest.mark.asyncio
async def test_voice_provider_test_requires_id_for_stored_secret() -> None:
    with pytest.raises(OnyxError, match="Provider id is required"):
        await voice_provider_test_endpoint(
            VoiceProviderTestRequest(
                provider_type="openai",
                api_key="provided-key",
                use_stored_secret=True,
            ),
            MagicMock(),
            MagicMock(),
        )


@pytest.mark.asyncio
async def test_voice_provider_test_rejects_stored_secret_type_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored_provider = _make_provider(provider_type="azure")
    stored_provider.provider.api_secret = "stored-secret"  # ty: ignore[invalid-assignment]

    monkeypatch.setattr(
        "onyx.server.manage.voice.api.fetch_voice_provider_by_id",
        lambda *_args, **_kwargs: stored_provider,
    )
    db_session = MagicMock()

    with pytest.raises(OnyxError, match="does not match"):
        await voice_provider_test_endpoint(
            VoiceProviderTestRequest(
                id=1,
                provider_type="openai",
                api_key="provided-key",
                use_stored_secret=True,
            ),
            MagicMock(),
            db_session,
        )
