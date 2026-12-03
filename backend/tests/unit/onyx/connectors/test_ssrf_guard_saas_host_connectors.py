"""Connectors whose server comes from the connector config or credential
send every request through the connector SSRF guard: at the most restrictive
level they never reach loopback, and at lower levels they do."""

import contextlib
import socket
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests
from pywikibot.comms import http as pywikibot_http

from onyx.configs.app_configs import REQUEST_TIMEOUT_SECONDS
from onyx.connectors.canvas.connector import CanvasConnector
from onyx.connectors.capability_checks.generic_row import ssrf_refusal_in_chain
from onyx.connectors.drupal_wiki.connector import DrupalWikiConnector
from onyx.connectors.egnyte.connector import EgnyteConnector
from onyx.connectors.exceptions import ConnectorValidationError, CredentialInvalidError
from onyx.connectors.freshdesk.connector import (
    FreshdeskConnector,
    _rate_limited_freshdesk_get,
)
from onyx.connectors.gong.connector import GongConnector
from onyx.connectors.highspot.connector import HighspotConnector
from onyx.connectors.lumapps.connector import LumAppsConnector
from onyx.connectors.mediawiki.wiki import MediaWikiConnector
from onyx.connectors.outbound_http import connector_http_session
from onyx.connectors.zendesk.connector import ZendeskConnector
from onyx.connectors.zulip.connector import ZulipConnector
from onyx.server.security.models import SSRFProtectionLevel


class _CountingServer(ThreadingHTTPServer):
    connections: int = 0

    def verify_request(self, request: Any, client_address: Any) -> bool:
        self.connections += 1
        return super().verify_request(request, client_address)


class _JsonHandler(BaseHTTPRequestHandler):
    def _answer(self) -> None:
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _answer
    do_POST = _answer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_CountingServer]:
    """A local server that every host name resolves to."""
    httpd = _CountingServer(("127.0.0.1", 0), _JsonHandler)
    port: int = httpd.server_address[1]
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()

    def resolve_to_server(
        _host: Any, _port: Any, *_args: Any, **_kwargs: Any
    ) -> list[tuple[Any, ...]]:
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("127.0.0.1", port),
            )
        ]

    monkeypatch.setattr("onyx.utils.url.socket.getaddrinfo", resolve_to_server)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    # Retry backoffs of the connectors and their libraries.
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    # MediaWiki guards pywikibot's process-wide session; later tests get the
    # session back as it was.
    pywikibot_adapters = dict(pywikibot_http.session.adapters)
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()
        pywikibot_http.session.adapters.clear()
        pywikibot_http.session.adapters.update(pywikibot_adapters)


def _set_level(level: SSRFProtectionLevel) -> contextlib.AbstractContextManager[Any]:
    settings = MagicMock()
    settings.ssrf_protection_level = level
    return patch(
        "onyx.connectors.outbound_http.get_security_settings", return_value=settings
    )


def _freshdesk(_port: int) -> None:
    connector = FreshdeskConnector()
    connector.load_credentials({"freshdesk_api_key": "key", "freshdesk_domain": "acme"})
    next(iter(connector.load_from_state()))


def _zendesk(_port: int) -> None:
    connector = ZendeskConnector(content_type="articles")
    connector.load_credentials(
        {
            "zendesk_subdomain": "acme",
            "zendesk_email": "agent@example.com",
            "zendesk_token": "token",
        }
    )
    connector.validate_connector_settings()


def _egnyte(_port: int) -> None:
    connector = EgnyteConnector()
    connector.load_credentials({"domain": "acme", "access_token": "token"})
    connector.validate_connector_settings()


def _highspot(port: int) -> None:
    connector = HighspotConnector()
    connector.load_credentials(
        {
            "highspot_url": f"http://127.0.0.1:{port}/v1.0/",
            "highspot_key": "key",
            "highspot_secret": "secret",
        }
    )
    next(iter(connector.load_from_state()))


def _lumapps(_port: int) -> None:
    connector = LumAppsConnector(
        base_url="https://lumapps.example.com", organization_id="org"
    )
    connector.load_credentials(
        {
            "lumapps_application_id": "app",
            "lumapps_api_key": "key",
            "lumapps_service_user": "svc@example.com",
        }
    )
    connector.validate_connector_settings()


def _canvas(_port: int) -> None:
    connector = CanvasConnector(canvas_base_url="https://canvas.example.com")
    connector.load_credentials({"canvas_access_token": "token"})
    connector.validate_connector_settings()


def _gong(_port: int) -> None:
    connector = GongConnector(workspaces=["sales"])
    connector.load_credentials(
        {
            "gong_access_key": "key",
            "gong_access_key_secret": "secret",
            "gong_base_url": "https://us-1.api.gong.io",
        }
    )
    for _ in connector.load_from_checkpoint(
        0, time.time(), connector.build_dummy_checkpoint()
    ):
        pass


def _zulip(port: int) -> None:
    connector = ZulipConnector("realm", "https://zulip.example.com")
    connector.load_credentials(
        {
            "zuliprc_content": (
                f"[api] email=bot@example.com key=key site=http://127.0.0.1:{port}"
            )
        }
    )
    next(iter(connector.load_from_state()))


def _mediawiki(port: int) -> None:
    connector = MediaWikiConnector(
        hostname=f"http://127.0.0.1:{port}/wiki",
        categories=[],
        pages=["Main_Page"],
        recurse_depth=0,
    )
    next(iter(connector.load_from_state()))


_CONNECTOR_RUNS: list[Any] = [
    pytest.param(_freshdesk, id="freshdesk"),
    pytest.param(_zendesk, id="zendesk"),
    pytest.param(_egnyte, id="egnyte"),
    pytest.param(_highspot, id="highspot"),
    pytest.param(_lumapps, id="lumapps"),
    pytest.param(_canvas, id="canvas"),
    pytest.param(_gong, id="gong"),
    pytest.param(_zulip, id="zulip"),
    pytest.param(_mediawiki, id="mediawiki"),
]


@pytest.mark.parametrize("run", _CONNECTOR_RUNS)
def test_strictest_level_refuses_a_loopback_server_before_connecting(
    server: _CountingServer, run: Callable[[int], None]
) -> None:
    error: BaseException | None = None
    with _set_level(SSRFProtectionLevel.VALIDATE_ALL):
        try:
            run(server.server_address[1])
        except Exception as e:
            error = e

    assert error is not None
    assert ssrf_refusal_in_chain(error), repr(error)
    assert server.connections == 0


@pytest.mark.parametrize("run", _CONNECTOR_RUNS)
def test_lower_level_lets_the_connector_reach_a_loopback_server(
    server: _CountingServer, run: Callable[[int], None]
) -> None:
    with (
        _set_level(SSRFProtectionLevel.VALIDATE_LLM),
        # The local server speaks no real API, so the run itself fails.
        contextlib.suppress(Exception),
    ):
        run(server.server_address[1])

    assert server.connections >= 1


@pytest.mark.parametrize(
    "domain", ["169.254.169.254#", "acme.internal.test/x?", "acme@10.0.0.5"]
)
def test_egnyte_token_exchange_refuses_a_domain_that_leaves_egnyte_com(
    server: _CountingServer, domain: str
) -> None:
    with (
        patch("onyx.connectors.egnyte.connector.EGNYTE_CLIENT_ID", "client"),
        patch("onyx.connectors.egnyte.connector.EGNYTE_CLIENT_SECRET", "secret"),
        pytest.raises(CredentialInvalidError),
    ):
        EgnyteConnector.oauth_code_to_token(
            "onyx.example.com", "code", {"egnyte_domain": domain}
        )

    assert server.connections == 0


@pytest.mark.parametrize(
    "domain", ["169.254.169.254#", "acme.internal.test/x?", "acme@10.0.0.5"]
)
def test_egnyte_authorization_url_refuses_a_domain_that_leaves_egnyte_com(
    domain: str,
) -> None:
    with (
        patch("onyx.connectors.egnyte.connector.EGNYTE_CLIENT_ID", "client"),
        pytest.raises(CredentialInvalidError),
    ):
        EgnyteConnector.oauth_authorization_url(
            "onyx.example.com", "state", {"egnyte_domain": domain}
        )


def _freshdesk_get() -> None:
    _rate_limited_freshdesk_get(
        connector_http_session(),
        "https://acme.freshdesk.com/api/v2/tickets",
        auth=("key", "x"),
        params={},
    )


def _drupal_get() -> None:
    connector = DrupalWikiConnector(base_url="https://wiki.example.com")
    connector.load_credentials({"drupal_wiki_api_token": "token"})
    connector._rate_limited_get("https://wiki.example.com/api/rest/scope/api/page")


@pytest.mark.parametrize(
    "guarded_get",
    [
        pytest.param(_freshdesk_get, id="freshdesk"),
        pytest.param(_drupal_get, id="drupal_wiki"),
    ],
)
def test_guarded_requests_have_a_timeout(guarded_get: Callable[[], None]) -> None:
    with (
        _set_level(SSRFProtectionLevel.VALIDATE_ALL),
        patch.object(
            requests.Session, "send", return_value=MagicMock(status_code=200)
        ) as send,
    ):
        guarded_get()

    assert send.call_args.kwargs["timeout"] == REQUEST_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    "hostname", ["127.0.0.1:{port}/wiki", "http://localhost:{port}"]
)
def test_mediawiki_refuses_a_wiki_host_before_pywikibot_sends(
    server: _CountingServer, hostname: str
) -> None:
    """pywikibot retries a refused request for minutes, so the connector
    refuses the wiki host when it is built and pywikibot never sends."""
    with (
        _set_level(SSRFProtectionLevel.VALIDATE_ALL),
        patch.object(pywikibot_http, "fetch") as fetch,
        pytest.raises(ConnectorValidationError) as raised,
    ):
        MediaWikiConnector(
            hostname=hostname.format(port=server.server_address[1]),
            categories=[],
            pages=["Main_Page"],
            recurse_depth=0,
        )

    assert ssrf_refusal_in_chain(raised.value)
    fetch.assert_not_called()
    assert server.connections == 0


def test_a_name_that_does_not_resolve_is_not_a_refusal() -> None:
    from onyx.utils.url import HostnameResolutionError, SSRFException

    try:
        raise ConnectorValidationError("Invalid URL") from HostnameResolutionError(
            "Could not resolve hostname 'wiki.example.com'"
        )
    except ConnectorValidationError as e:
        error = e

    assert not ssrf_refusal_in_chain(error)
    assert ssrf_refusal_in_chain(SSRFException("refused"))
