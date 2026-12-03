"""Self-hosted wiki and forum connectors send every request to their
configured server through the connector SSRF guard: at the strictest SSRF
Protection level a loopback server receives nothing, and at a lower level it
does."""

import json
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import NamedTuple, NoReturn
from unittest.mock import MagicMock, patch

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.axero.connector import AxeroConnector
from onyx.connectors.bookstack.connector import BookstackConnector
from onyx.connectors.capability_checks.generic_row import ssrf_refusal_in_chain
from onyx.connectors.confluence.connector import ConfluenceConnector
from onyx.connectors.confluence.source_operations import (
    _fetch_user_email_by_userkey,
    _get_user,
    _OnyxConfluence,
)
from onyx.connectors.confluence.utils import process_attachment
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.discourse.connector import DiscourseConnector
from onyx.connectors.drupal_wiki.connector import DrupalWikiConnector
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.highspot.connector import HighspotConnector
from onyx.connectors.jira.connector import JiraConnector
from onyx.connectors.jira.source_operations import JiraApiError
from onyx.connectors.outline.client import (
    OutlineApiClient,
    OutlineClientRequestFailedError,
)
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
def _isolated_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Requests go straight to the local server whatever the runner's proxy
    settings, retry and rate-limit waits do not change where they go, and a
    run leaves no class state behind."""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        XenforoConnector,
        "has_been_run_before",
        XenforoConnector.has_been_run_before,
    )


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

    assert ssrf_refusal_in_chain(raised.value), repr(raised.value)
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


def _refuse(*_args: object, **_kwargs: object) -> NoReturn:
    raise SSRFException("refused")


def _drupal_with_refused_requests() -> DrupalWikiConnector:
    connector = DrupalWikiConnector(base_url="https://wiki.example.com")
    connector._get = _refuse
    return connector


def _drupal_attachment_list() -> None:
    _drupal_with_refused_requests()._get_page_attachments(1)


def _drupal_attachment_download() -> None:
    _drupal_with_refused_requests()._process_attachment(
        {"id": 1, "fileName": "notes.pdf", "fileSize": 10},
        1,
        "https://wiki.example.com/attachment/1",
    )


def _testrail_field_maps() -> None:
    connector = testrail.TestRailConnector()
    connector._api_get = _refuse  # ty: ignore[invalid-assignment]
    connector._build_field_maps()


def _highspot_item_content() -> None:
    connector = HighspotConnector()
    connector._client = MagicMock(get_item_content=_refuse)
    connector._get_item_content(
        {"id": "1", "content_name": "notes.pdf", "can_download": True}
    )


def _confluence_user_name() -> None:
    client = MagicMock(
        _url="https://refused.example.com",
        get_user_details_by_userkey=_refuse,
        get_user_details_by_accountid=_refuse,
    )
    _get_user(client, "refused-user")


def _confluence_user_email() -> None:
    _fetch_user_email_by_userkey(
        MagicMock(get_user_details_by_userkey=_refuse), "refused-key"
    )


def _confluence_server_version() -> None:
    _OnyxConfluence._probe_server_version(MagicMock(get=_refuse))


def _confluence_attachment() -> None:
    process_attachment(
        MagicMock(download_attachment=_refuse),
        {
            "title": "notes.pdf",
            "metadata": {"mediaType": "application/pdf"},
            "extensions": {"fileSize": 10},
        },
        None,
        allow_images=False,
    )


def _jira_issue_batch() -> None:
    connector = JiraConnector(
        jira_base_url="https://jira.example.com", project_key="PROJ"
    )
    search = MagicMock(side_effect=_refuse)
    connector._search_issues_by_key = search
    try:
        connector._fetch_issues_by_key(["PROJ-1", "PROJ-2"])
    finally:
        # A refused batch is not retried one key at a time.
        assert search.call_count == 1


_BEST_EFFORT_CALLS: dict[str, Callable[[], None]] = {
    "drupal_attachment_list": _drupal_attachment_list,
    "drupal_attachment_download": _drupal_attachment_download,
    "testrail_field_maps": _testrail_field_maps,
    "highspot_item_content": _highspot_item_content,
    "confluence_user_name": _confluence_user_name,
    "confluence_user_email": _confluence_user_email,
    "confluence_server_version": _confluence_server_version,
    "confluence_attachment": _confluence_attachment,
    "jira_issue_batch": _jira_issue_batch,
}


@pytest.mark.parametrize(
    "call", list(_BEST_EFFORT_CALLS.values()), ids=list(_BEST_EFFORT_CALLS)
)
def test_a_refusal_in_a_best_effort_path_propagates(call: Callable[[], None]) -> None:
    """Paths that skip a failed item still raise a refusal, so a blocked
    destination ends the run or fails its document instead of dropping
    content without a trace."""
    with pytest.raises(SSRFException):
        call()


def test_jira_validation_logs_a_capped_body_and_keeps_it_out_of_the_error() -> None:
    connector = JiraConnector(
        jira_base_url="https://jira.example.com", project_key="PROJ"
    )
    body = "x" * 5000
    with (
        patch("onyx.connectors.jira.connector.logger") as logger,
        pytest.raises(ConnectorValidationError) as raised,
    ):
        connector._handle_jira_connector_settings_error(
            JiraApiError("bad request", status_code=400, body=body)
        )

    logged_body = logger.error.call_args.args[2]
    assert logged_body == body[:1000]
    assert body[:100] not in str(raised.value)


def test_outline_invalid_json_logs_the_decode_error() -> None:
    client = OutlineApiClient("https://outline.example.com", "token")
    response = MagicMock(status_code=200, text="not json")
    response.json.side_effect = ValueError("Expecting value: line 1 column 1")
    client.session = MagicMock(post=MagicMock(return_value=response))

    with (
        patch("onyx.connectors.outline.client.logger") as logger,
        pytest.raises(OutlineClientRequestFailedError) as raised,
    ):
        client.post("documents.list")

    assert logger.warning.call_args.kwargs.get("exc_info") is True
    assert "not json" not in str(raised.value)
