"""File downloads go out in large chunks, and the file closes on each exit path."""

import asyncio
import tempfile
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import IO, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import Request, Response
from starlette.requests import ClientDisconnect
from starlette.types import Message

from onyx.configs.constants import FileOrigin
from onyx.db.models import User
from onyx.server.features.persona import api as persona_api
from onyx.server.file_response import FILE_RESPONSE_CHUNK_BYTES, OpenFileResponse
from onyx.server.manage import users as users_api
from tests.common.asgi import sent_body_chunks

# The worst case for a response that iterates the file by line.
NEWLINES = b"\n" * 1000
REQUEST = cast(Request, SimpleNamespace(headers={}))
USER = cast(User, SimpleNamespace(id=uuid4()))


def _response(file: IO[bytes]) -> OpenFileResponse:
    return OpenFileResponse(file, media_type="application/octet-stream", headers={})


@pytest.mark.parametrize(
    ("content", "expected_chunks"),
    [
        (b"", 0),
        (b"\n" * (2 * FILE_RESPONSE_CHUNK_BYTES + 1), 3),
        (b"x" * (2 * FILE_RESPONSE_CHUNK_BYTES), 2),
    ],
    ids=["empty", "all newlines", "one long line"],
)
def test_the_chunk_count_depends_on_the_size_only(
    content: bytes, expected_chunks: int
) -> None:
    file = BytesIO(content)
    response = _response(file)

    chunks = sent_body_chunks(response)

    assert b"".join(chunks) == content
    assert len(chunks) == expected_chunks
    assert response.headers["content-length"] == str(len(content))
    assert file.closed


def test_a_file_is_sent_from_its_current_position() -> None:
    file = BytesIO(b"skipped-sent")
    file.seek(len(b"skipped-"))
    response = _response(file)

    assert sent_body_chunks(response) == [b"sent"]
    assert response.headers["content-length"] == "4"


@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
@pytest.mark.parametrize("sent_before_disconnect", [0, 1, 2])
def test_a_disconnect_closes_and_removes_the_temporary_file(
    spec_version: str, sent_before_disconnect: int
) -> None:
    """ASGI 2.3 servers report a disconnect through `receive`, and 2.4 servers
    through an `OSError` from `send`."""
    file = tempfile.NamedTemporaryFile()
    file.write(b"\n" * (4 * FILE_RESPONSE_CHUNK_BYTES))
    file.seek(0)
    response = _response(file)
    messages: list[Message] = []

    async def run() -> None:
        disconnected = asyncio.Event()

        async def receive() -> Message:
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message: Message) -> None:
            if len(messages) == sent_before_disconnect:
                if spec_version == "2.4":
                    raise OSError
                disconnected.set()
                await asyncio.Event().wait()
            messages.append(message)

        scope = {"type": "http", "asgi": {"spec_version": spec_version}}
        await asyncio.wait_for(response(scope, receive, send), timeout=10)

    if spec_version == "2.4":
        with pytest.raises(ClientDisconnect):
            asyncio.run(run())
    else:
        asyncio.run(run())

    assert len(messages) == sent_before_disconnect
    assert file.closed
    assert not Path(file.name).exists()


def _persona_avatar(monkeypatch: pytest.MonkeyPatch, store: MagicMock) -> Response:
    monkeypatch.setattr(persona_api, "get_session_with_current_tenant", MagicMock())
    monkeypatch.setattr(persona_api, "get_persona_by_id", MagicMock())
    monkeypatch.setattr(
        persona_api,
        "get_filerecord_by_file_id_optional",
        lambda *_: SimpleNamespace(
            file_origin=FileOrigin.CHAT_UPLOAD, file_type="image/png"
        ),
    )
    monkeypatch.setattr(persona_api, "get_default_file_store", lambda: store)
    return persona_api.get_persona_avatar(1, REQUEST, USER)


def _profile_image(monkeypatch: pytest.MonkeyPatch, store: MagicMock) -> Response:
    monkeypatch.setattr(users_api, "fetch_user_by_id", MagicMock())
    monkeypatch.setattr(
        users_api,
        "get_filerecord_by_file_id_optional",
        lambda *_: SimpleNamespace(
            file_origin=FileOrigin.USER_PROFILE_IMAGE, file_type="image/png"
        ),
    )
    monkeypatch.setattr(users_api, "get_default_file_store", lambda: store)
    return users_api.get_user_profile_image(uuid4(), REQUEST, USER, MagicMock())


@pytest.mark.parametrize("route", [_persona_avatar, _profile_image])
def test_an_image_route_sends_a_small_image_in_one_chunk(
    monkeypatch: pytest.MonkeyPatch,
    route: Callable[[pytest.MonkeyPatch, MagicMock], Response],
) -> None:
    store = MagicMock()
    store.read_file.return_value = BytesIO(NEWLINES)

    assert sent_body_chunks(route(monkeypatch, store)) == [NEWLINES]


def test_the_users_csv_is_sent_in_one_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    users = [
        SimpleNamespace(email=f"user{i}@example.com", account_type=None, is_active=True)
        for i in range(100)
    ]
    monkeypatch.setattr(users_api, "get_all_users", lambda _: users)

    [body] = sent_body_chunks(users_api.download_users_csv(USER, MagicMock()))

    assert len(body.splitlines()) == 101
