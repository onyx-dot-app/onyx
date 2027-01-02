"""An OnyxError raised while a chat turn is set up keeps its status code:
the non-streaming endpoint raises it, and the streaming endpoint sends it as
an error packet with the same error code."""

import asyncio
import json
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from onyx.chat import process_message
from onyx.chat.chat_processing_checker import ChatTurnAdmission
from onyx.chat.models import ChatTurnSetup
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat import chat_backend
from onyx.server.query_and_chat.models import SendMessageRequest
from onyx.utils import fleet_query_telemetry
from tests.unit.fakes import FakeCache

_DETAIL = "Model 'unlisted' is not configured on this provider."


def _request() -> Request:
    return Request(
        scope={
            "app": FastAPI(),
            "type": "http",
            "method": "POST",
            "path": "/chat/send-chat-message",
            "headers": [],
            "query_string": b"",
        }
    )


def _call_endpoint(stream: bool, chat_session_id: UUID | None = None) -> object:
    user = Mock()
    user.is_anonymous = False
    return asyncio.run(
        chat_backend.handle_send_chat_message(
            chat_message_req=SendMessageRequest(
                message="hello", stream=stream, chat_session_id=chat_session_id
            ),
            request=_request(),
            user=user,
            _rate_limit_check=None,
            _api_key_usage_check=None,
        )
    )


@pytest.fixture(autouse=True)
def _setup_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(**_: object) -> ChatTurnSetup:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, _DETAIL)

    monkeypatch.setattr(process_message, "prepare_chat_turn", fail)
    monkeypatch.setattr(
        fleet_query_telemetry, "emit_telemetry", Mock(return_value=True)
    )


def test_non_streaming_raises_setup_error() -> None:
    with pytest.raises(OnyxError) as exc_info:
        _call_endpoint(stream=False)

    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert exc_info.value.detail == _DETAIL


def test_streaming_sends_setup_error_packet() -> None:
    response = _call_endpoint(stream=True)
    assert isinstance(response, StreamingResponse)

    async def collect() -> list[str]:
        return [
            chunk if isinstance(chunk, str) else bytes(chunk).decode()
            async for chunk in response.body_iterator
        ]

    chunks = asyncio.run(collect())

    assert len(chunks) == 1
    packet = json.loads(chunks[0])
    assert packet["error_code"] == OnyxErrorCode.INVALID_INPUT.code
    assert packet["error"] == _DETAIL


@pytest.mark.parametrize("stream", [True, False])
def test_a_message_to_a_busy_chat_is_refused_at_its_arrival(stream: bool) -> None:
    """In a burst, the turn of a second message starts late. A claim only at
    that time can come after the first answer, and both messages are answered."""
    cache = FakeCache()
    session_id = uuid4()
    running = ChatTurnAdmission(cache)
    running.claim(session_id)
    with (
        patch.object(chat_backend, "get_cache_backend", return_value=cache),
        patch.object(chat_backend, "get_session_with_current_tenant"),
        patch.object(chat_backend, "get_chat_session_by_id") as read_chat,
        patch.object(chat_backend, "_reject_while_user_input_waits"),
        patch.object(chat_backend, "resolve_agent_mentions"),
        patch.object(chat_backend, "fetch_api_key_chat_scope"),
    ):
        with pytest.raises(OnyxError) as refused:
            _call_endpoint(stream, session_id)
        assert refused.value.error_code is OnyxErrorCode.CONFLICT

        # Another person does not learn that the chat is busy.
        read_chat.side_effect = ValueError
        _expect_start(stream, session_id)
        read_chat.side_effect = None

        running.release()
        _expect_start(stream, session_id)


def _expect_start(stream: bool, session_id: UUID) -> None:
    """The send gets to the turn, whose setup fails in this file."""
    if stream:
        assert isinstance(_call_endpoint(stream, session_id), StreamingResponse)
        return
    with pytest.raises(OnyxError) as error:
        _call_endpoint(stream, session_id)
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
