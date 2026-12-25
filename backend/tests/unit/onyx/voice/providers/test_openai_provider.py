import asyncio
import io
import json
import struct
import wave
from collections.abc import AsyncIterator
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest

from onyx.voice.interface import STREAM_FAILED_ERROR
from onyx.voice.providers.openai import (
    OpenAIRealtimeMessageType,
    OpenAIStreamingTranscriber,
    OpenAIVoiceProvider,
    _create_wav_header,
    _http_to_ws_url,
)


def test_http_to_ws_url_converts_https_to_wss() -> None:
    assert _http_to_ws_url("https://api.openai.com") == "wss://api.openai.com"


def test_http_to_ws_url_converts_http_to_ws() -> None:
    assert _http_to_ws_url("http://localhost:9090") == "ws://localhost:9090"


def test_http_to_ws_url_passes_through_ws() -> None:
    assert _http_to_ws_url("wss://already.ws") == "wss://already.ws"


def test_realtime_message_type_compares_as_string() -> None:
    assert str(OpenAIRealtimeMessageType.ERROR) == "error"
    assert (
        str(OpenAIRealtimeMessageType.TRANSCRIPTION_DELTA)
        == "conversation.item.input_audio_transcription.delta"
    )
    assert isinstance(OpenAIRealtimeMessageType.ERROR, str)


def test_wav_header_is_44_bytes() -> None:
    assert len(_create_wav_header(1000)) == 44


def test_wav_header_chunk_size_matches_data_length() -> None:
    data_length = 2000
    header = _create_wav_header(data_length)
    chunk_size = struct.unpack_from("<I", header, 4)[0]
    assert chunk_size == 36 + data_length


def test_wav_header_byte_rate() -> None:
    header = _create_wav_header(100, sample_rate=24000, channels=1, bits_per_sample=16)
    byte_rate = struct.unpack_from("<I", header, 28)[0]
    assert byte_rate == 24000 * 1 * 16 // 8


def test_wav_header_produces_valid_wav() -> None:
    """Header + PCM data should parse as valid WAV."""
    data_length = 100
    pcm_data = b"\x00" * data_length
    header = _create_wav_header(data_length, sample_rate=24000)

    with wave.open(io.BytesIO(header + pcm_data), "rb") as wav_file:
        assert wav_file.getnchannels() == 1
        assert wav_file.getsampwidth() == 2
        assert wav_file.getframerate() == 24000
        assert wav_file.getnframes() == data_length // 2


def test_provider_default_models() -> None:
    provider = OpenAIVoiceProvider(api_key="test")
    assert provider.stt_model == "whisper-1"
    assert provider.tts_model == "tts-1"
    assert provider.default_voice == "alloy"


def test_provider_custom_models() -> None:
    provider = OpenAIVoiceProvider(
        api_key="test",
        stt_model="gpt-transcribe",
        tts_model="tts-1-hd",
        default_voice="nova",
    )
    assert provider.stt_model == "gpt-transcribe"
    assert provider.tts_model == "tts-1-hd"
    assert provider.default_voice == "nova"


def test_provider_get_available_voices_returns_copy() -> None:
    provider = OpenAIVoiceProvider(api_key="test")
    voices = provider.get_available_voices()
    voices.clear()
    assert len(provider.get_available_voices()) > 0


class FakeMessage:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.type = aiohttp.WSMsgType.TEXT
        self.data = json.dumps(payload)


class FakeWebSocket:
    def __init__(self, messages: list[FakeMessage]) -> None:
        self._messages = messages

    async def __aiter__(self) -> AsyncIterator[FakeMessage]:
        for message in self._messages:
            yield message


@pytest.mark.asyncio
async def test_streaming_error_event_reports_sanitized_error() -> None:
    transcriber = OpenAIStreamingTranscriber(api_key="test")
    transcriber._ws = cast(
        Any,
        FakeWebSocket(
            [
                FakeMessage(
                    {
                        "type": OpenAIRealtimeMessageType.ERROR,
                        "error": {"message": "raw upstream details"},
                    }
                )
            ]
        ),
    )

    await transcriber._receive_loop()

    result = await transcriber.receive_transcript()
    assert result is not None
    assert result.error == STREAM_FAILED_ERROR
    assert result.text == ""
    assert await transcriber.receive_transcript() is None


@pytest.mark.asyncio
async def test_streaming_error_event_ends_stream() -> None:
    """The socket stays open after an error, so the loop must stop on its own."""
    transcriber = OpenAIStreamingTranscriber(api_key="test")
    transcriber._ws = cast(
        Any,
        FakeWebSocket(
            [
                FakeMessage(
                    {
                        "type": OpenAIRealtimeMessageType.ERROR,
                        "error": {"message": "raw upstream details"},
                    }
                ),
                FakeMessage(
                    {
                        "type": OpenAIRealtimeMessageType.TRANSCRIPTION_COMPLETED,
                        "transcript": "late transcript",
                    }
                ),
            ]
        ),
    )

    await transcriber._receive_loop()

    result = await transcriber.receive_transcript()
    assert result is not None
    assert result.error == STREAM_FAILED_ERROR
    assert await transcriber.receive_transcript() is None


@pytest.mark.asyncio
async def test_streaming_clean_end_reports_no_error() -> None:
    """The client closed the socket, so the close is expected."""
    transcriber = OpenAIStreamingTranscriber(api_key="test")
    transcriber._ws = cast(
        Any,
        FakeWebSocket(
            [FakeMessage({"type": OpenAIRealtimeMessageType.SESSION_CREATED})]
        ),
    )
    transcriber._socket_closing = True

    await transcriber._receive_loop()

    assert await transcriber.receive_transcript() is None


@pytest.mark.asyncio
async def test_streaming_unexpected_server_close_reports_error() -> None:
    """A close while `close()` awaits the final transcript is still a failure."""
    transcriber = OpenAIStreamingTranscriber(api_key="test")
    transcriber._ws = cast(Any, FakeWebSocket([]))
    transcriber._closed = True

    await transcriber._receive_loop()

    result = await transcriber.receive_transcript()
    assert result is not None
    assert result.error == STREAM_FAILED_ERROR
    assert await transcriber.receive_transcript() is None


class FakeClosable:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_close_after_cancelled_close_still_cleans_up() -> None:
    """A cancelled close leaves `_closed` set, so cleanup must still run."""
    transcriber = OpenAIStreamingTranscriber(api_key="test")
    websocket = FakeClosable()
    session = FakeClosable()
    transcriber._ws = cast(Any, websocket)
    transcriber._session = cast(Any, session)
    transcriber._closed = True

    await transcriber.close()

    assert websocket.closed
    assert session.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("during_handshake", [True, False])
@pytest.mark.parametrize("cancelled", [False, True])
async def test_failed_streaming_connection_closes_allocated_resources(
    monkeypatch: pytest.MonkeyPatch, during_handshake: bool, cancelled: bool
) -> None:
    """The factory never returns a transcriber when connection setup fails."""
    session = Mock(spec=aiohttp.ClientSession)
    websocket = Mock(spec=aiohttp.ClientWebSocketResponse)
    session.ws_connect = AsyncMock(return_value=websocket)
    websocket.send_str = AsyncMock()
    failure = asyncio.CancelledError() if cancelled else ConnectionError("setup failed")
    if during_handshake:
        session.ws_connect.side_effect = failure
    else:
        websocket.send_str.side_effect = failure
    monkeypatch.setattr(aiohttp, "ClientSession", lambda: session)

    provider = OpenAIVoiceProvider(api_key="test")
    with pytest.raises(type(failure)) as error:
        await provider.create_streaming_transcriber()

    assert error.value is failure
    session.close.assert_awaited_once()
    if during_handshake:
        websocket.close.assert_not_awaited()
    else:
        websocket.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_streaming_connection_closes_session_if_socket_close_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Mock(spec=aiohttp.ClientSession)
    websocket = Mock(spec=aiohttp.ClientWebSocketResponse)
    session.ws_connect = AsyncMock(return_value=websocket)
    failure = ConnectionError("setup failed")
    websocket.send_str = AsyncMock(side_effect=failure)
    websocket.close = AsyncMock(side_effect=RuntimeError("close failed"))
    monkeypatch.setattr(aiohttp, "ClientSession", lambda: session)

    provider = OpenAIVoiceProvider(api_key="test")
    with pytest.raises(ConnectionError) as error:
        await provider.create_streaming_transcriber()

    assert error.value is failure
    websocket.close.assert_awaited_once()
    session.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_successful_streaming_connection_keeps_resources_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Mock(spec=aiohttp.ClientSession)
    websocket = Mock(spec=aiohttp.ClientWebSocketResponse)
    session.ws_connect = AsyncMock(return_value=websocket)
    websocket.send_str = AsyncMock()
    monkeypatch.setattr(aiohttp, "ClientSession", lambda: session)
    transcriber = OpenAIStreamingTranscriber(api_key="test")
    receive_loop = AsyncMock()
    monkeypatch.setattr(transcriber, "_receive_loop", receive_loop)

    await transcriber.connect()
    assert transcriber._receive_task is not None
    await transcriber._receive_task

    session.ws_connect.assert_awaited_once()
    websocket.send_str.assert_awaited_once()
    receive_loop.assert_awaited_once()
    websocket.close.assert_not_awaited()
    session.close.assert_not_awaited()

    # Skip the manual commit in close(): the mock has already ended.
    transcriber._closed = True
    await transcriber.close()
    websocket.close.assert_awaited_once()
    session.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_websocket_handshake_closes_real_client_session() -> None:
    transcriber = OpenAIStreamingTranscriber(
        api_key="test", api_base="not-a-websocket-url"
    )
    try:
        # Invalid URL errors before making a network connection.
        with pytest.raises(aiohttp.InvalidURL):
            await transcriber.connect()

        assert transcriber._session is not None
        assert transcriber._session.closed
    finally:
        if transcriber._session is not None:
            await transcriber._session.close()
