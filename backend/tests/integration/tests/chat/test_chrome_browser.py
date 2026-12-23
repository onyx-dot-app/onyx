"""The user's Chrome as a chat browser, with a fake Onyx extension on the
real websocket (server/query_and_chat/chrome_browser.py), through the
integration test client.
"""

import json
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
from typing import cast
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from starlette.testclient import TestClient, WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from onyx.browser_extension import relay
from onyx.server.query_and_chat.models import MessageOrigin
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.scheduled_task import (
    ScheduledTaskManager,
)
from tests.integration.common_utils.managers.settings import SettingsManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
)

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
            assert not relay.connected_installations(_TENANT, UUID(user.id))


@contextmanager
def _extension(user: DATestUser) -> Iterator[WebSocketTestSession]:
    """A connected fake extension that said hello."""
    with _connect(user, _token(user)) as socket:
        _send(socket, type="hello", installation_id=str(uuid4()), label="Test Chrome")
        assert _next(socket, "welcome")["account"] == user.email
        yield socket


def _send(socket: WebSocketTestSession, **message: JsonValue) -> None:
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
        try:
            yield socket, chat_id
        finally:
            relay.end_grant(_TENANT, UUID(user.id), UUID(chat_id), notify=False)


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


def test_installations_list_the_connected_chrome(
    user_factory: Callable[[], DATestUser],
) -> None:
    """A new chat's switch reads this before the chat exists."""
    user = user_factory()

    def installations() -> list[dict]:
        response = client.get(
            f"{API_SERVER_URL}/chat/browser/chrome/installations",
            headers=user.headers,
        )
        response.raise_for_status()
        return response.json()

    assert installations() == []
    with _extension(user):
        listed = installations()
        assert [i["label"] for i in listed] == ["Test Chrome"]
        assert "connection_id" not in listed[0]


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


def _set_switch(user: DATestUser, chat_id: str, on: bool) -> None:
    client.put(
        f"{API_SERVER_URL}/chat/sessions/{chat_id}/browser/chrome",
        json={"use_chrome": on},
        headers=user.headers,
    ).raise_for_status()


def test_a_stop_marks_the_end_for_a_turn_that_binds_later(
    user_factory: Callable[[], DATestUser],
) -> None:
    """A turn that read the switch before a stop ends the grant that it binds
    after the stop."""
    user = user_factory()
    chat_id = _chat(user)
    read_at = time.time()
    assert not relay.revoked_since(_TENANT, UUID(user.id), UUID(chat_id), read_at)
    relay.end_grant(_TENANT, UUID(user.id), UUID(chat_id), notify=True)
    assert relay.revoked_since(_TENANT, UUID(user.id), UUID(chat_id), read_at)
    # A turn that read the switch after the stop keeps its grant
    assert not relay.revoked_since(
        _TENANT, UUID(user.id), UUID(chat_id), time.time() + 1
    )


def test_the_chats_switch_binds_chrome_and_ends_it(
    user_factory: Callable[[], DATestUser], mock_llm: MockLLMScript
) -> None:
    """The chat keeps its "Your Chrome" switch: a turn binds Chrome while it
    is on, and a stop in Chrome or the switch turns it off for every later
    turn."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(text="Hi."),
        Reply(text="Hi again."),
        Reply(text="Hi once more."),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    user = user_factory()
    chat_id = _chat(user)
    with _extension(user) as socket:
        # A new chat's first message sends the switch
        ChatSessionManager.send_message(
            UUID(chat_id), f"Say hi. {nonce}", user, browser=BrowserTarget.CHROME
        )
        bind = _next(socket, "bind")
        assert bind["chat_session_id"] == chat_id
        assert bind["side_panel"] is False
        assert _state(user, chat_id)["use_chrome"] is True

        # A stop in Chrome turns the switch off, so the next turn stays off
        _send(socket, type="grant_ended", chat_session_id=chat_id)
        _send(socket, type="ping")
        _next(socket, "pong")
        assert _state(user, chat_id)["use_chrome"] is False
        ChatSessionManager.send_message(UUID(chat_id), "Say hi again.", user)
        state = _state(user, chat_id)
        assert state["grant"] is None and state["use_chrome"] is False

        # On again: the next turn binds; off ends the access at once
        _set_switch(user, chat_id, True)
        ChatSessionManager.send_message(UUID(chat_id), "Say hi once more.", user)
        _next(socket, "bind")
        _set_switch(user, chat_id, False)
        assert _next(socket, "end_grant")["chat_session_id"] == chat_id
        state = _state(user, chat_id)
        assert state["grant"] is None and state["use_chrome"] is False


def test_a_turn_binds_again_without_extending_the_access(
    user_factory: Callable[[], DATestUser], mock_llm: MockLLMScript
) -> None:
    """The extension can lose its grant while Onyx keeps it (Chrome restarted,
    or the admin switch closed the socket). Each turn binds again, with the
    grant's own end."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(text="Hi."),
        Reply(text="Hi again."),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    user = user_factory()
    chat_id = _chat(user)
    with _extension(user) as socket:
        ChatSessionManager.send_message(
            UUID(chat_id), f"Say hi. {nonce}", user, browser=BrowserTarget.CHROME
        )
        first = _next(socket, "bind")
        ChatSessionManager.send_message(UUID(chat_id), "Say hi again.", user)
        again = _next(socket, "bind")
        assert again["chat_session_id"] == chat_id
        assert again["expires_at"] == first["expires_at"]


def test_a_sandbox_choice_on_a_deep_research_turn_ends_chrome(
    user_factory: Callable[[], DATestUser], mock_llm: MockLLMScript
) -> None:
    """A turn without browser tools still applies the switch: off ends the
    chat's Chrome access."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(text="Hi."),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    user = user_factory()
    chat_id = _chat(user)
    with _extension(user) as socket:
        ChatSessionManager.send_message(
            UUID(chat_id), f"Say hi. {nonce}", user, browser=BrowserTarget.CHROME
        )
        _next(socket, "bind")
        ChatSessionManager.send_message(
            UUID(chat_id),
            "Research hi.",
            user,
            deep_research=True,
            browser=BrowserTarget.SANDBOX,
        )
        state = _state(user, chat_id)
        assert state["grant"] is None and state["use_chrome"] is False
        assert _next(socket, "end_grant")["chat_session_id"] == chat_id


def test_a_new_chat_takes_the_default_browser_without_a_connected_chrome(
    user_factory: Callable[[], DATestUser], mock_llm: MockLLMScript
) -> None:
    """With Your Chrome as the default and no Chrome connected, the chat's
    first turn still turns the switch on, so the agent asks to connect."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(text="Hi."),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    user = user_factory()
    client.patch(
        f"{API_SERVER_URL}/user/default-browser",
        json={"default_browser": "CHROME"},
        headers=user.headers,
    ).raise_for_status()
    chat_id = _chat(user)
    assert _state(user, chat_id)["use_chrome"] is None
    ChatSessionManager.send_message(UUID(chat_id), f"Say hi. {nonce}", user)
    assert _state(user, chat_id)["use_chrome"] is True


def test_an_automation_run_does_not_use_the_owners_chrome(
    user_factory: Callable[[], DATestUser], mock_llm: MockLLMScript
) -> None:
    """Nobody watches an automation run, so it never takes the owner's
    Chrome, also when Chrome is the default browser and is connected."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(text="Done."),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    user = user_factory()
    client.patch(
        f"{API_SERVER_URL}/user/default-browser",
        json={"default_browser": "CHROME"},
        headers=user.headers,
    ).raise_for_status()
    task_id = ScheduledTaskManager.create_paused(f"Check the dashboard. {nonce}", user)
    try:
        with _extension(user) as socket, ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(ScheduledTaskManager.run_and_wait, task_id, user)
            # Pings keep the extension present while the worker runs; a bind
            # among the replies fails the test.
            while not wait([pending], timeout=10).done:
                _send(socket, type="ping")
                _next(socket, "pong")
            run = pending.result()
        assert run["status"] == "SUCCEEDED", run
        # A bind saves a grant, whatever order the socket sent it in.
        state = _state(user, run["chat_session_id"])
        assert state["grant"] is None and state["use_chrome"] is not True
        # The run's chat cannot turn Chrome on later either.
        refused = client.put(
            f"{API_SERVER_URL}/chat/sessions/{run['chat_session_id']}/browser/chrome",
            json={"use_chrome": True},
            headers=user.headers,
        )
        assert refused.status_code == 400
    finally:
        ScheduledTaskManager.delete(task_id, user)


def test_the_extensions_new_tab_page_sets_the_switch(
    user_factory: Callable[[], DATestUser], mock_llm: MockLLMScript
) -> None:
    """A chat from the extension's new-tab page (no side panel) keeps its
    "Your Chrome" choice and binds Chrome."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(text="Hi."),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    user = user_factory()
    chat_id = _chat(user)
    with _extension(user) as socket:
        ChatSessionManager.send_message(
            UUID(chat_id),
            f"Say hi. {nonce}",
            user,
            browser=BrowserTarget.CHROME,
            origin=MessageOrigin.CHROME_EXTENSION,
        )
        assert _next(socket, "bind")["chat_session_id"] == chat_id
        assert _state(user, chat_id)["use_chrome"] is True


def test_show_brings_the_chats_tab_to_the_front(
    user_factory: Callable[[], DATestUser],
) -> None:
    user = user_factory()
    show = f"{API_SERVER_URL}/chat/sessions/{{}}/browser/chrome/show"
    # A chat with no tab in Chrome has nothing to show
    response = client.post(show.format(_chat(user)), headers=user.headers)
    assert response.status_code == 404
    with _shared(user) as (socket, chat_id):
        client.post(show.format(chat_id), headers=user.headers).raise_for_status()
        assert _next(socket, "show_tab")["chat_session_id"] == chat_id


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
    user_factory: Callable[[], DATestUser], basic_user: DATestUser
) -> None:
    chat_id = _chat(user_factory())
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
