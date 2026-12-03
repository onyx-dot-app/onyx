"""Self-hosted wiki and forum connectors send every request to their
configured server through the connector SSRF guard: at the strictest SSRF
Protection level a loopback server receives nothing, and at a lower level it
does."""

import json
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import NamedTuple
from unittest.mock import MagicMock, patch

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.axero.connector import AxeroConnector
from onyx.connectors.bookstack.connector import BookstackConnector
from onyx.connectors.confluence.connector import ConfluenceConnector
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.discourse.connector import DiscourseConnector
from onyx.connectors.drupal_wiki.connector import DrupalWikiConnector
from onyx.connectors.jira.connector import JiraConnector
from onyx.connectors.outline.connector import OutlineConnector
from onyx.connectors.testrail import connector as testrail
from onyx.connectors.xenforo.connector import XenforoConnector
from onyx.server.security.models import SSRFProtectionLevel
from onyx.utils.url import SSRFException


class _LocalServer(NamedTuple):
    base_url: str
    paths: list[str]


@pytest.fixture
def local_server() -> Iterator[_LocalServer]:
    paths: list[str] = []
    lock = threading.Lock()

    class _Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            with lock:
                paths.append(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            body = json.dumps({}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            self._answer()

        def do_POST(self) -> None:  # noqa: N802
            self._answer()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002, ARG002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        yield _LocalServer(f"http://127.0.0.1:{server.server_address[1]}", paths)
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(autouse=True)
def _no_retry_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry and rate-limit waits do not change where requests go."""
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)


def _jira(base_url: str) -> None:
    connector = JiraConnector(jira_base_url=base_url, project_key="PROJ")
    connector.load_credentials(
        {"jira_user_email": "user@example.com", "jira_api_token": "token"}
    )
    connector.validate_connector_settings()


def _jira_scoped_token(base_url: str) -> None:
    connector = JiraConnector(
        jira_base_url=base_url, project_key="PROJ", scoped_token=True
    )
    connector.load_credentials(
        {"jira_user_email": "user@example.com", "jira_api_token": "token"}
    )
    connector.validate_connector_settings()


def _confluence_connector(base_url: str, *, scoped_token: bool) -> None:
    connector = ConfluenceConnector(
        wiki_base=base_url, is_cloud=scoped_token, scoped_token=scoped_token
    )
    connector.set_credentials_provider(
        OnyxStaticCredentialsProvider(
            None,
            DocumentSource.CONFLUENCE.value,
            {
                "confluence_username": "user@example.com",
                "confluence_access_token": "token",
            },
        )
    )
    connector.validate_connector_settings()


def _confluence(base_url: str) -> None:
    _confluence_connector(base_url, scoped_token=False)


def _confluence_scoped_token(base_url: str) -> None:
    _confluence_connector(base_url, scoped_token=True)


def _drupal_wiki(base_url: str) -> None:
    connector = DrupalWikiConnector(base_url=base_url)
    connector.load_credentials({"drupal_wiki_api_token": "token"})
    connector.validate_connector_settings()


def _bookstack(base_url: str) -> None:
    connector = BookstackConnector()
    connector.load_credentials(
        {
            "bookstack_base_url": base_url,
            "bookstack_api_token_id": "id",
            "bookstack_api_token_secret": "secret",
        }
    )
    connector.validate_connector_settings()


def _outline(base_url: str) -> None:
    connector = OutlineConnector()
    connector.load_credentials(
        {"outline_api_token": "token", "outline_base_url": base_url}
    )
    connector.validate_connector_settings()


def _discourse(base_url: str) -> None:
    connector = DiscourseConnector(base_url=base_url)
    connector.load_credentials(
        {"discourse_api_key": "key", "discourse_api_username": "user"}
    )
    next(connector.poll_source(0, time.time()))


def _axero(base_url: str) -> None:
    connector = AxeroConnector()
    connector.load_credentials({"axero_api_token": "token", "base_url": base_url})
    next(connector.poll_source(0, time.time()))


def _xenforo(base_url: str) -> None:
    connector = XenforoConnector(base_url=f"{base_url}/forums/general/")
    connector.load_credentials({})
    next(connector.load_from_state())


def _testrail(base_url: str) -> None:
    connector = testrail.TestRailConnector()
    connector.load_credentials(
        {
            "testrail_base_url": base_url,
            "testrail_username": "user@example.com",
            "testrail_api_key": "key",
        }
    )
    connector.validate_connector_settings()


_CONNECTORS: dict[str, Callable[[str], None]] = {
    "jira": _jira,
    "jira_scoped_token": _jira_scoped_token,
    "confluence": _confluence,
    "confluence_scoped_token": _confluence_scoped_token,
    "drupal_wiki": _drupal_wiki,
    "bookstack": _bookstack,
    "outline": _outline,
    "discourse": _discourse,
    "axero": _axero,
    "xenforo": _xenforo,
    "testrail": _testrail,
}


def _refused_by_guard(error: BaseException) -> bool:
    """True when ``error`` is, or was raised while handling, an SSRF refusal."""
    current: BaseException | None = error
    while current is not None:
        if isinstance(current, SSRFException):
            return True
        current = current.__cause__ or current.__context__
    return False


def _security_settings(level: SSRFProtectionLevel) -> MagicMock:
    settings = MagicMock()
    settings.return_value.ssrf_protection_level = level
    return settings


@pytest.mark.parametrize(
    "run_connector", list(_CONNECTORS.values()), ids=list(_CONNECTORS)
)
def test_strictest_level_keeps_connector_requests_off_loopback(
    local_server: _LocalServer, run_connector: Callable[[str], None]
) -> None:
    with (
        patch(
            "onyx.connectors.outbound_http.get_security_settings",
            _security_settings(SSRFProtectionLevel.VALIDATE_ALL),
        ),
        pytest.raises(Exception) as raised,
    ):
        run_connector(local_server.base_url)

    assert _refused_by_guard(raised.value), repr(raised.value)
    assert local_server.paths == []


@pytest.mark.parametrize(
    "run_connector", list(_CONNECTORS.values()), ids=list(_CONNECTORS)
)
def test_lower_level_lets_connector_requests_reach_loopback(
    local_server: _LocalServer, run_connector: Callable[[str], None]
) -> None:
    with patch(
        "onyx.connectors.outbound_http.get_security_settings",
        _security_settings(SSRFProtectionLevel.VALIDATE_LLM),
    ):
        try:
            run_connector(local_server.base_url)
        except Exception:
            # The local server is not a real wiki; only reaching it matters.
            pass

    assert len(local_server.paths) >= 1
