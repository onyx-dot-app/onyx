from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import StreamingResponse

from onyx.db.models import User, VoiceProvider
from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.server.manage.voice import user_api


@pytest.fixture
def synthesis_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    row = VoiceProvider(provider_type="inworld", api_key="test-key")
    monkeypatch.setattr(user_api, "get_session_with_current_tenant", MagicMock())
    monkeypatch.setattr(user_api, "fetch_default_tts_provider", lambda _: row)
    monkeypatch.setattr(
        user_api,
        "fetch_user_preferences",
        lambda *_: MagicMock(voice_playback_speed=1.8),
    )
    app = FastAPI()
    register_onyx_exception_handlers(app)

    @app.post("/synthesize")
    async def synthesize(body: user_api.SynthesizeRequest) -> StreamingResponse:
        return await user_api.synthesize_speech(body, user=User())

    return TestClient(app)


def test_unsupported_saved_speed_is_reported_without_silent_clamping(
    synthesis_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = MagicMock()
    monkeypatch.setattr("onyx.voice.providers.inworld.aiohttp.ClientSession", session)
    response = synthesis_client.post("/synthesize", json={"text": "Hello"})
    assert response.status_code == 400
    assert "Update your voice settings" in response.json()["detail"]
    session.assert_not_called()
