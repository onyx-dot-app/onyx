"""A bot gets its socket back after an outage of Slack, and keeps it through an
outage of the database. The Slack SDK is real; only its network calls are fake."""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from email.message import Message
from io import BytesIO
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

import psycopg2.errors
import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError

from onyx.onyxbot.slack.listener import SlackbotHandler
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

_LISTENER = "onyx.onyxbot.slack.listener"
_TENANT = "tenant_aaaaaaaa-0000-0000-0000-000000000000"
_OTHER_TENANT = "tenant_bbbbbbbb-0000-0000-0000-000000000000"
_BOT_ID = 4

_AUTH_TEST = "auth.test"
_OPEN_SOCKET = "apps.connections.open"

_OK_BODY = json.dumps(
    {
        "ok": True,
        "user_id": "U1",
        "user": {"real_name": "Onyx", "name": "onyx"},
        "url": "wss://slack.test/link",
    }
)

_Answer = tuple[int, str] | Exception


class _FakeSlack:
    """Answers the SDK. `failures` maps an API method to its failing answer."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.failures: dict[str, _Answer] = {}

    def urlopen(self, req: Request, **_: object) -> MagicMock:
        method = req.full_url.split("?")[0].rsplit("/", 1)[-1]
        self.calls.append(method)
        answer = self.failures.get(method, (200, _OK_BODY))
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        headers = Message()
        headers["Content-Type"] = "application/json; charset=utf-8"
        if status == 429:
            headers["Retry-After"] = "30"
        if status != 200:
            raise HTTPError(
                req.full_url, status, "error", headers, BytesIO(body.encode())
            )
        response = MagicMock(code=status, headers=headers)
        response.read.return_value = body.encode()
        return response


def _error_body(code: str) -> str:
    return json.dumps({"ok": False, "error": code})


@contextmanager
def _fake_session() -> Iterator[MagicMock]:
    yield MagicMock()


def _bot(bot_id: int = _BOT_ID) -> MagicMock:
    bot = MagicMock(id=bot_id)
    bot.bot_token.get_value.return_value = f"xoxb-{bot_id}"
    bot.app_token.get_value.return_value = f"xapp-{bot_id}"
    return bot


@pytest.fixture
def handler() -> Iterator[SlackbotHandler]:
    """A handler without `__init__`, which starts threads and a metrics server."""
    handler = object.__new__(SlackbotHandler)
    handler.tenant_ids = set()
    handler.socket_clients = {}
    handler.slack_bot_tokens = {}
    handler.unreachable_bots = set()
    handler.redis_locks = {}
    yield handler
    for client in handler.socket_clients.values():
        client.close()


@pytest.fixture
def slack() -> Iterator[_FakeSlack]:
    fake = _FakeSlack()
    with (
        patch("slack_sdk.web.base_client.urlopen", fake.urlopen),
        patch("slack_sdk.socket_mode.builtin.client.Connection"),
        patch("time.sleep"),
    ):
        yield fake


@pytest.fixture
def warm_up() -> Iterator[MagicMock]:
    with (
        patch(f"{_LISTENER}.get_session_with_current_tenant", _fake_session),
        patch(f"{_LISTENER}.get_session_with_tenant", lambda **_: _fake_session()),
        patch(f"{_LISTENER}.get_current_search_settings"),
        patch(f"{_LISTENER}.EmbeddingModel"),
        patch(
            f"{_LISTENER}.get_cache_backend",
            side_effect=lambda **_: MagicMock(lock=lambda *_a, **_k: MagicMock()),
        ),
        patch(f"{_LISTENER}.warm_up_bi_encoder") as warm_up,
    ):
        yield warm_up


def _run_pass(
    handler: SlackbotHandler,
    fetch_bots: Callable[..., list[MagicMock]],
    tenants: list[str] | None = None,
    gated: set[str] | None = None,
) -> None:
    with (
        patch(
            f"{_LISTENER}.fetch_ee_implementation_or_noop",
            return_value=lambda: gated or set(),
        ),
        patch(f"{_LISTENER}.get_all_tenant_ids", return_value=tenants or [_TENANT]),
        patch(f"{_LISTENER}.fetch_slack_bots", side_effect=fetch_bots),
    ):
        handler.acquire_tenants()


@pytest.mark.parametrize("method", [_AUTH_TEST, _OPEN_SOCKET])
@pytest.mark.parametrize(
    "answer",
    [
        URLError(ConnectionRefusedError()),
        TimeoutError("timed out"),
        (503, ""),
        (502, "<html>bad gateway</html>"),
        (403, _error_body("blocked_by_proxy")),
        (429, _error_body("ratelimited")),
        (200, "<html>maintenance</html>"),
        (200, _error_body("internal_error")),
        (502, json.dumps({"error": {"code": 502, "message": "Bad Gateway"}})),
        (502, json.dumps(["bad gateway"])),
        (200, _error_body("accesslimited")),
        (200, _error_body("no_permission")),
    ],
    ids=repr,
)
def test_bot_connects_after_slack_is_back(
    handler: SlackbotHandler,
    slack: _FakeSlack,
    warm_up: MagicMock,
    method: str,
    answer: _Answer,
) -> None:
    slack.failures[method] = answer
    _run_pass(handler, lambda **_: [_bot()])
    assert handler.socket_clients == {}
    # One short try for each pass, so this bot does not hold up the others.
    assert slack.calls.count(method) == 1

    slack.failures.clear()
    _run_pass(handler, lambda **_: [_bot()])
    client = handler.socket_clients[(_TENANT, _BOT_ID)]
    assert client.bot_name == "Onyx"
    warm_up.assert_called_once()

    slack.calls.clear()
    _run_pass(handler, lambda **_: [_bot()])
    assert slack.calls == []
    assert handler.socket_clients == {(_TENANT, _BOT_ID): client}


@pytest.mark.parametrize("method", [_AUTH_TEST, _OPEN_SOCKET])
@pytest.mark.parametrize(
    "code", ["invalid_auth", "account_inactive", "token_revoked", "missing_scope"]
)
@pytest.mark.usefixtures("warm_up")
def test_refused_tokens_are_tried_one_time(
    handler: SlackbotHandler, slack: _FakeSlack, method: str, code: str
) -> None:
    slack.failures[method] = (200, _error_body(code))
    for _ in range(3):
        _run_pass(handler, lambda **_: [_bot()])

    assert slack.calls.count(method) == 1
    assert handler.socket_clients == {}


@pytest.mark.usefixtures("warm_up")
def test_one_unreachable_bot_does_not_stop_the_others(
    handler: SlackbotHandler, slack: _FakeSlack
) -> None:
    def urlopen(req: Request, **kwargs: object) -> MagicMock:
        if req.get_header("Authorization") == "Bearer xoxb-1":
            slack.calls.append("unreachable")
            raise URLError(TimeoutError())
        return slack.urlopen(req, **kwargs)

    with patch("slack_sdk.web.base_client.urlopen", urlopen):
        _run_pass(handler, lambda **_: [_bot(1), _bot(2)])

    assert slack.calls.count("unreachable") == 1
    assert set(handler.socket_clients) == {(_TENANT, 2)}


def _database_away(**_: object) -> list[MagicMock]:
    raise OperationalError("SELECT", {}, Exception("server closed the connection"))


def _query_refused(**_: object) -> list[MagicMock]:
    raise ProgrammingError("SELECT", {}, psycopg2.errors.InsufficientPrivilege())


def _table_gone(**_: object) -> list[MagicMock]:
    raise ProgrammingError("SELECT", {}, psycopg2.errors.UndefinedTable())


@pytest.fixture
def connected(
    handler: SlackbotHandler, slack: _FakeSlack, warm_up: MagicMock
) -> SlackbotHandler:
    del slack, warm_up
    _run_pass(handler, lambda **_: [_bot()], tenants=[_TENANT, _OTHER_TENANT])
    assert set(handler.socket_clients) == {
        (_TENANT, _BOT_ID),
        (_OTHER_TENANT, _BOT_ID),
    }
    return handler


@pytest.mark.parametrize("fetch_bots", [_database_away, _query_refused])
def test_database_error_keeps_sockets_locks_and_tenants(
    connected: SlackbotHandler, fetch_bots: Callable[..., list[MagicMock]]
) -> None:
    clients = dict(connected.socket_clients)
    locks = dict(connected.redis_locks)

    _run_pass(connected, fetch_bots, tenants=[_TENANT, _OTHER_TENANT])

    assert connected.socket_clients == clients
    assert not any(client.closed for client in clients.values())
    assert connected.redis_locks == locks
    for lock in locks.values():
        assert isinstance(lock, MagicMock)
        lock.release.assert_not_called()
    # The heartbeat and the active-tenant gauge read this set.
    assert connected.tenant_ids == {_TENANT, _OTHER_TENANT}


def test_failed_session_of_one_tenant_does_not_end_the_pass(
    connected: SlackbotHandler,
) -> None:
    clients = dict(connected.socket_clients)
    # The pass goes through the known tenants in the order of this set.
    first, second = list(connected.tenant_ids)

    @contextmanager
    def session() -> Iterator[MagicMock]:
        if CURRENT_TENANT_ID_CONTEXTVAR.get() == first:
            raise OperationalError("connect", {}, Exception("no connection"))
        yield MagicMock()

    with patch(f"{_LISTENER}.get_session_with_current_tenant", session):
        _run_pass(connected, lambda **_: [], tenants=[_TENANT, _OTHER_TENANT])

    assert connected.socket_clients == {(first, _BOT_ID): clients[(first, _BOT_ID)]}
    assert clients[(second, _BOT_ID)].closed


def test_gated_tenant_is_disconnected_while_the_database_is_away(
    connected: SlackbotHandler,
) -> None:
    _run_pass(
        connected, _database_away, tenants=[_TENANT, _OTHER_TENANT], gated={_TENANT}
    )

    assert set(connected.socket_clients) == {(_OTHER_TENANT, _BOT_ID)}
    assert connected.tenant_ids == {_OTHER_TENANT}


@pytest.mark.parametrize("fetch_bots", [_table_gone, lambda **_: []])
def test_removed_tenant_is_disconnected(
    connected: SlackbotHandler, fetch_bots: Callable[..., list[MagicMock]]
) -> None:
    clients = list(connected.socket_clients.values())

    _run_pass(connected, fetch_bots, tenants=[_TENANT, _OTHER_TENANT])

    assert connected.socket_clients == {}
    assert all(client.closed for client in clients)
    assert connected.tenant_ids == set()
