import asyncio
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from fastapi import UploadFile

from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.redis.redis_pool import VoiceSessionLimitExceeded
from onyx.server.manage.voice import user_api
from onyx.voice.interface import VoiceSessionPolicy
from onyx.voice.providers.zoom import ZOOM_SESSION_POLICY

TEST_POLICY = ZOOM_SESSION_POLICY.model_copy(
    update={"max_session_seconds": 0.01, "teardown_seconds": 0.0}
)


class _FakeUpload:
    def __init__(self, filename: str, data: bytes) -> None:
        self.filename = filename
        self._data = data
        self._sent = False

    async def read(self, _size: int) -> bytes:
        if self._sent:
            return b""
        self._sent = True
        return self._data


class _ZoomProvider:
    def __init__(self, transcript: str = "hello") -> None:
        self.transcript = transcript
        self.calls: list[str] = []

    def session_policy(self) -> VoiceSessionPolicy | None:
        return TEST_POLICY

    async def transcribe(self, audio_data: bytes, audio_format: str) -> str:
        _ = audio_data
        self.calls.append(audio_format)
        if audio_format != "pcm16":
            raise ValueError("Zoom Scribe only supports pcm16 audio in Onyx.")
        return self.transcript


def _install_zoom_provider(
    monkeypatch: pytest.MonkeyPatch, provider: _ZoomProvider
) -> None:
    monkeypatch.setattr(
        user_api,
        "fetch_default_stt_provider",
        lambda _db_session, _user: SimpleNamespace(
            provider_type="Zoom",
            model_name="scribe-live",
            provider=SimpleNamespace(api_key="api-key"),
        ),
    )
    monkeypatch.setattr(
        user_api, "get_voice_provider", lambda *_args, **_kwargs: provider
    )


async def _transcribe(filename: str) -> dict[str, str]:
    return await user_api.transcribe_audio(
        audio=cast(UploadFile, _FakeUpload(filename, b"\x01\x00" * 100)),
        user=cast(User, SimpleNamespace(id="user-7")),
    )


@pytest.fixture(autouse=True)
def _no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(user_api, "get_session_with_current_tenant", nullcontext)


@pytest.mark.asyncio
async def test_rest_transcribe_admits_and_releases_zoom_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _ZoomProvider()
    _install_zoom_provider(monkeypatch, provider)
    acquire = AsyncMock(return_value="session-member-1")
    release = AsyncMock()
    monkeypatch.setattr(user_api, "acquire_voice_session", acquire)
    monkeypatch.setattr(user_api, "release_voice_session", release)

    assert await _transcribe("audio.pcm16") == {"text": "hello"}

    acquire.assert_awaited_once_with(policy=TEST_POLICY, user_id="user-7")
    release.assert_awaited_once_with(
        policy=TEST_POLICY, user_id="user-7", session_member_id="session-member-1"
    )


@pytest.mark.asyncio
async def test_rest_transcribe_releases_zoom_session_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _ZoomProvider()
    _install_zoom_provider(monkeypatch, provider)
    release = AsyncMock()
    monkeypatch.setattr(
        user_api,
        "acquire_voice_session",
        AsyncMock(return_value="session-member-1"),
    )
    monkeypatch.setattr(user_api, "release_voice_session", release)

    with pytest.raises(OnyxError) as exc_info:
        await _transcribe("audio.webm")

    assert exc_info.value.error_code == OnyxErrorCode.VALIDATION_ERROR
    release.assert_awaited_once()


@pytest.mark.asyncio
async def test_rest_transcribe_reports_zoom_session_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_zoom_provider(monkeypatch, _ZoomProvider())

    async def raise_limit(*, policy: VoiceSessionPolicy, user_id: str) -> str:
        _ = user_id
        raise VoiceSessionLimitExceeded(policy.limit_message)

    release = AsyncMock()
    monkeypatch.setattr(user_api, "acquire_voice_session", raise_limit)
    monkeypatch.setattr(user_api, "release_voice_session", release)

    with pytest.raises(OnyxError) as exc_info:
        await _transcribe("audio.pcm16")

    assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
    assert exc_info.value.detail == TEST_POLICY.limit_message
    release.assert_not_awaited()


class _UnconstrainedProvider(_ZoomProvider):
    def session_policy(self) -> None:
        return None


@pytest.mark.asyncio
async def test_rest_transcribe_skips_admission_for_unconstrained_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _UnconstrainedProvider()
    monkeypatch.setattr(
        user_api,
        "fetch_default_stt_provider",
        lambda _db_session, _user: SimpleNamespace(
            provider_type="openai",
            model_name="scribe-live",
            provider=SimpleNamespace(api_key="api-key"),
        ),
    )
    monkeypatch.setattr(
        user_api, "get_voice_provider", lambda *_args, **_kwargs: provider
    )
    acquire = AsyncMock()
    monkeypatch.setattr(user_api, "acquire_voice_session", acquire)

    assert await _transcribe("audio.pcm16") == {"text": "hello"}

    acquire.assert_not_awaited()


class _HangingZoomProvider(_ZoomProvider):
    async def transcribe(self, audio_data: bytes, audio_format: str) -> str:
        _ = (audio_data, audio_format)
        await asyncio.sleep(60)
        return self.transcript


@pytest.mark.asyncio
async def test_rest_transcribe_timeout_releases_zoom_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_zoom_provider(monkeypatch, _HangingZoomProvider())
    release = AsyncMock()
    monkeypatch.setattr(
        user_api,
        "acquire_voice_session",
        AsyncMock(return_value="session-member-1"),
    )
    monkeypatch.setattr(user_api, "release_voice_session", release)

    with pytest.raises(OnyxError) as exc_info:
        await _transcribe("audio.pcm16")

    assert exc_info.value.error_code == OnyxErrorCode.INTERNAL_ERROR
    release.assert_awaited_once_with(
        policy=TEST_POLICY, user_id="user-7", session_member_id="session-member-1"
    )


@pytest.mark.asyncio
async def test_rest_transcribe_holds_no_session_while_it_reads_the_upload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The read of a large upload waits for a thread, and all threads can be
    waiting for a database connection."""
    open_sessions = 0

    @contextmanager
    def session() -> Iterator[None]:
        nonlocal open_sessions
        open_sessions += 1
        yield
        open_sessions -= 1

    class Upload(_FakeUpload):
        async def read(self, _size: int) -> bytes:
            assert open_sessions == 0
            return await super().read(_size)

    class Provider(_UnconstrainedProvider):
        async def transcribe(self, audio_data: bytes, audio_format: str) -> str:
            assert open_sessions == 0
            return await super().transcribe(audio_data, audio_format)

    _install_zoom_provider(monkeypatch, Provider())
    monkeypatch.setattr(user_api, "get_session_with_current_tenant", session)

    assert await user_api.transcribe_audio(
        audio=cast(UploadFile, Upload("audio.pcm16", b"data")),
        user=cast(User, SimpleNamespace(id="user-7")),
    ) == {"text": "hello"}
