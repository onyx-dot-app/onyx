"""The user's Chrome as a chat browser, with a fake Onyx extension on the
real websocket (server/query_and_chat/chrome_browser.py), through the
integration test client.
"""

import json
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from starlette.testclient import TestClient, WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from onyx.browser_extension import relay
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.settings import SettingsManager
from tests.integration.common_utils.test_models import DATestUser

_TENANT = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
_RECEIVE_TIMEOUT_S = 30


@pytest.fixture(autouse=True)
def chrome_enabled(admin_user: DATestUser) -> Iterator[None]:
    """Chrome is off until an admin turns it on."""
    SettingsManager.set_chrome_browser_enabled(True, admin_user)
    yield
    SettingsManager.set_chrome_browser_enabled(False, admin_user)


def _token(user: DATestUser) -> str:
    response = client.post(
        f"{API_SERVER_URL}/chat/browser/extension/token", headers=user.headers
    )
    response.raise_for_status()
    return response.json()["token"]


@contextmanager
def _connect(user: DATestUser, token: str) -> Iterator[WebSocketTestSession]:
    """The extension's socket, through the test client (no server port)."""
    with cast(TestClient, client).websocket_connect(
        f"/chat/browser/extension/ws?token={token}"
    ) as socket:
        try:
            yield socket
        finally:
            # The test client cancels the server's task as the block ends, so
            # close first and let the server finish its cleanup.
            socket.close()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and relay.connected_installations(
                _TENANT, UUID(user.id)
            ):
                time.sleep(0.05)  # test-flakes: allow polls for the server's cleanup


@contextmanager
def _extension(user: DATestUser) -> Iterator[WebSocketTestSession]:
    """A connected fake extension that said hello."""
    with _connect(user, _token(user)) as socket:
        _send(socket, type="hello", installation_id=str(uuid4()), label="Test Chrome")
        assert _next(socket, "welcome")["account"] == user.email
        yield socket


def _send(socket: WebSocketTestSession, **message: Any) -> None:
    socket.send_text(json.dumps(message))


def _next(socket: WebSocketTestSession, kind: str) -> dict:
    """The next message of this kind, skipping pongs. A socket that stays
    silent for `_RECEIVE_TIMEOUT_S` fails the test instead of hanging it; the
    receive ends when the socket closes."""
    while True:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(socket.receive_text)
            try:
                text = pending.result(timeout=_RECEIVE_TIMEOUT_S)
            except FutureTimeout:
                socket.close()
                pytest.fail(f"No {kind} message within {_RECEIVE_TIMEOUT_S} s")
        message = json.loads(text)
        if message["type"] == kind:
            return message
        assert message["type"] == "pong", message


def _state(user: DATestUser, chat_id: str) -> dict:
    response = client.get(
        f"{API_SERVER_URL}/chat/sessions/{chat_id}/browser/chrome",
        headers=user.headers,
    )
    response.raise_for_status()
    return response.json()


def _chat(user: DATestUser) -> str:
    return str(ChatSessionManager.create(user_performing_action=user).id)


def _bind(user: DATestUser, chat_id: str) -> None:
    """What a turn from the extension's side panel does."""
    relay.bind_chat(
        _TENANT,
        UUID(user.id),
        UUID(chat_id),
        relay.connected_installations(_TENANT, UUID(user.id))[0],
        chat_title="Chat",
        window_id=3,
        tab_id=7,
        side_panel=True,
    )


def _report_tab(socket: WebSocketTestSession, chat_id: str) -> None:
    tab = {
        "id": "7",
        "title": "Wiki",
        "url": "https://wiki.example/",
        "origin": "https://wiki.example",
    }
    _send(
        socket,
        type="grant",
        grant={"chat_session_id": chat_id, "tabs": [tab], "current": "7"},
    )


@contextmanager
def _shared(user: DATestUser) -> Iterator[tuple[WebSocketTestSession, str]]:
    """An extension whose tab 7 a new chat holds."""
    chat_id = _chat(user)
    with _extension(user) as socket:
        _bind(user, chat_id)
        _next(socket, "bind")
        _report_tab(socket, chat_id)
        _next(socket, "grant_saved")
        yield socket, chat_id


def test_a_token_opens_one_socket(user_factory: Callable[[], DATestUser]) -> None:
    # Its own user: another test's socket cannot take its binds.
    user = user_factory()
    token = _token(user)
    with _connect(user, token) as socket:
        _send(socket, type="hello", installation_id=str(uuid4()))
        assert _next(socket, "welcome")
    # Single use: the same token is refused.
    with pytest.raises(WebSocketDisconnect):
        with _connect(user, token) as socket:
            socket.receive_text()


def test_a_side_panel_bind_reaches_the_extension_and_stops(
    user_factory: Callable[[], DATestUser],
) -> None:
    user = user_factory()
    chat_id = _chat(user)
    with _extension(user) as socket:
        state = _state(user, chat_id)
        assert any(i["label"] == "Test Chrome" for i in state["installations"])
        assert state["grant"] is None

        _bind(user, chat_id)
        bind = _next(socket, "bind")
        assert bind["chat_session_id"] == chat_id
        assert bind["window_id"] == 3 and bind["tab_id"] == 7
        assert bind["side_panel"] is True

        _report_tab(socket, chat_id)
        assert _next(socket, "grant_saved")["chat_session_id"] == chat_id
        grant = _state(user, chat_id)["grant"]
        assert grant["side_panel"] is True
        assert grant["current"] == "7"
        assert grant["origins"] == []
        assert grant["tabs"][0]["origin"] == "https://wiki.example"

        # A stop in Onyx ends the grant and tells the extension.
        client.delete(
            f"{API_SERVER_URL}/chat/sessions/{chat_id}/browser/chrome",
            headers=user.headers,
        ).raise_for_status()
        assert _next(socket, "end_grant")["chat_session_id"] == chat_id
        assert _state(user, chat_id)["grant"] is None


def test_a_report_without_a_grant_ends_the_extensions_grant(
    user_factory: Callable[[], DATestUser],
) -> None:
    user = user_factory()
    chat_id = _chat(user)
    with _extension(user) as socket:
        _report_tab(socket, chat_id)
        assert _next(socket, "end_grant")["chat_session_id"] == chat_id
        assert _state(user, chat_id)["grant"] is None


def test_a_stop_in_the_extension_ends_the_grant(
    user_factory: Callable[[], DATestUser],
) -> None:
    user = user_factory()
    with _shared(user) as (socket, chat_id):
        _send(socket, type="grant_ended", chat_session_id=chat_id)
        _send(socket, type="ping")
        _next(socket, "pong")
        assert _state(user, chat_id)["grant"] is None


def test_another_user_cannot_read_the_chat(
    admin_user: DATestUser, basic_user: DATestUser
) -> None:
    chat_id = _chat(admin_user)
    response = client.get(
        f"{API_SERVER_URL}/chat/sessions/{chat_id}/browser/chrome",
        headers=basic_user.headers,
    )
    assert response.status_code == 404


def test_the_admin_switch_closes_the_socket(
    admin_user: DATestUser, user_factory: Callable[[], DATestUser]
) -> None:
    user = user_factory()
    with _extension(user) as socket:
        SettingsManager.set_chrome_browser_enabled(False, admin_user)
        _send(socket, type="ping")
        with pytest.raises(WebSocketDisconnect) as closed:
            _next(socket, "never")
        assert closed.value.code == 4403
    response = client.post(
        f"{API_SERVER_URL}/chat/browser/extension/token",
        headers=user.headers,
    )
    assert response.status_code == 403
