"""A source that accepts the connection and then sends nothing must not hold the
thread of a connector run forever. The error must also come out of the connector:
a skipped object or file is lost, because the next run starts after it."""

import importlib
import socket
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests
from atlassian import Confluence

from onyx.connectors import outbound_http
from onyx.connectors.airtable.airtable_connector import AirtableConnector
from onyx.connectors.confluence.source_operations import (
    ConfluenceSourceOperations,
    _OnyxConfluence,
)
from onyx.connectors.confluence.utils import convert_attachment_to_content
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.gitlab.connector import GitlabConnector
from onyx.connectors.guru.connector import GuruConnector
from onyx.connectors.imap.connector import ImapConnector
from onyx.connectors.jira.source_operations import JiraSourceOperations
from onyx.connectors.loopio.connector import LoopioConnector
from onyx.connectors.outbound_http import is_silent_source_error
from onyx.connectors.salesforce.onyx_salesforce import OnyxSalesforce
from onyx.connectors.salesforce.salesforce_calls import (
    _bulk_retrieve_from_salesforce,
    _object_type_has_api_data,
)
from onyx.server.security.models import SSRFProtectionLevel

_TIMEOUT_CONSTANT = "SILENT_SOURCE_TIMEOUT_SECONDS"
_TEST_TIMEOUT_SECONDS = 0.05
# Far above the retries of each client at the test timeout.
_STILL_WAITING_AFTER_SECONDS = 10


def _credentials(credential_json: dict[str, Any]) -> OnyxStaticCredentialsProvider:
    return OnyxStaticCredentialsProvider(None, "test", credential_json)


def _imap() -> None:
    connector = ImapConnector(host="imap.example.com")
    connector.set_credentials_provider(
        _credentials({"imap_username": "u", "imap_password": "p"})
    )
    connector._get_mail_client()


def _jira() -> None:
    JiraSourceOperations(
        credentials_provider=_credentials(
            {"jira_user_email": "u@example.com", "jira_api_token": "t"}
        ),
        connector_specific_config={"jira_base_url": "https://example.atlassian.net"},
    ).get_myself()


def _gitlab() -> None:
    connector = GitlabConnector("owner", "project")
    connector.load_credentials(
        {"gitlab_url": "https://gitlab.example.com", "gitlab_access_token": "t"}
    )
    next(iter(connector.load_from_state()))


def _airtable() -> None:
    connector = AirtableConnector(base_id="app1", table_name_or_id="tbl1")
    connector.load_credentials({"airtable_access_token": "t"})
    next(iter(connector.load_from_state()))


def _guru() -> None:
    connector = GuruConnector()
    connector.load_credentials({"guru_user": "u", "guru_user_token": "t"})
    next(iter(connector.load_from_state()))


def _loopio() -> None:
    connector = LoopioConnector()
    connector.load_credentials(
        {
            "loopio_subdomain": "example",
            "loopio_client_id": "id",
            "loopio_client_token": "t",
        }
    )
    next(iter(connector.load_from_state()))


def _salesforce_sign_in() -> None:
    OnyxSalesforce(username="u", password="p", security_token="t")


def _salesforce_session() -> OnyxSalesforce:
    return OnyxSalesforce(
        session_id="s", instance_url="https://example.my.salesforce.com"
    )


def _salesforce_query() -> None:
    _salesforce_session().safe_query("SELECT Id FROM User")


def _salesforce_describe() -> None:
    _salesforce_session().describe_type("Account")


def _salesforce_type_check() -> None:
    _object_type_has_api_data(_salesforce_session(), "Account", "")


def _salesforce_bulk_download() -> None:
    _bulk_retrieve_from_salesforce(
        "Account",
        "SELECT Id FROM Account",
        tempfile.gettempdir(),
        _salesforce_session(),
    )


def _airtable_all_tables() -> None:
    connector = AirtableConnector()
    connector.load_credentials({"airtable_access_token": "t"})
    client = connector.airtable_client
    with patch.object(client, "bases", return_value=[client.base("app1")]):
        next(iter(connector.load_from_state()))


def _confluence_attachment() -> None:
    client = MagicMock(spec=_OnyxConfluence)
    client._is_cloud = False
    client._sdk_url.return_value = "https://wiki.example.com"
    client._call_with_retries.side_effect = lambda download, **_kwargs: download(
        Confluence("https://wiki.example.com", session=requests.Session())
    )
    with patch.object(ConfluenceSourceOperations, "_client", return_value=client):
        gateway = ConfluenceSourceOperations(
            credentials_provider=_credentials({}),
            connector_specific_config={"wiki_base": "https://wiki.example.com"},
        )
        convert_attachment_to_content(
            gateway,
            {
                "title": "a.pdf",
                "metadata": {"mediaType": "application/pdf"},
                "extensions": {"fileSize": 1},
                "_links": {"download": "/a.pdf"},
            },
            "1",
            allow_images=False,
        )


@pytest.fixture
def silent_source(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every host name resolves to a local server that never sends a byte."""
    server = socket.create_server(("127.0.0.1", 0), backlog=64)

    def resolve_to_server(*_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                server.getsockname(),
            )
        ]

    monkeypatch.setattr(socket, "getaddrinfo", resolve_to_server)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    # Retry backoffs of the libraries.
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    settings = MagicMock(ssrf_protection_level=SSRFProtectionLevel.VALIDATE_LLM)
    monkeypatch.setattr(
        "onyx.connectors.outbound_http.get_security_settings", lambda: settings
    )
    with server:
        yield


@pytest.mark.usefixtures("silent_source")
@pytest.mark.parametrize(
    ("module", "call"),
    [
        pytest.param("imap.connector", _imap, id="imap"),
        pytest.param("jira.source_operations", _jira, id="jira"),
        pytest.param("gitlab.connector", _gitlab, id="gitlab"),
        pytest.param("outbound_http", _airtable, id="airtable"),
        pytest.param("outbound_http", _airtable_all_tables, id="airtable_all_tables"),
        pytest.param("guru.connector", _guru, id="guru"),
        pytest.param("loopio.connector", _loopio, id="loopio"),
        pytest.param("outbound_http", _salesforce_sign_in, id="salesforce_sign_in"),
        pytest.param("outbound_http", _salesforce_query, id="salesforce_query"),
        pytest.param("outbound_http", _salesforce_describe, id="salesforce_describe"),
        pytest.param("outbound_http", _salesforce_type_check, id="salesforce_type"),
        pytest.param("outbound_http", _salesforce_bulk_download, id="salesforce_bulk"),
        pytest.param(
            "confluence.source_operations",
            _confluence_attachment,
            id="confluence_attachment",
        ),
    ],
)
def test_a_silent_source_ends_the_request_with_an_error(
    module: str, call: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        importlib.import_module(f"onyx.connectors.{module}"),
        _TIMEOUT_CONSTANT,
        _TEST_TIMEOUT_SECONDS,
    )
    errors: list[Exception] = []

    def run() -> None:
        try:
            call()
        except Exception as e:
            errors.append(e)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=_STILL_WAITING_AFTER_SECONDS)

    assert not thread.is_alive(), "still waits for the source"
    assert errors, "the connector skipped the data"
    assert is_silent_source_error(errors[0])


def test_the_adapter_ends_a_wait_for_the_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plain HTTP connects at once, so only the read limit can end the request."""
    monkeypatch.setattr(outbound_http, _TIMEOUT_CONSTANT, _TEST_TIMEOUT_SECONDS)
    session = requests.Session()
    session.mount("http://", outbound_http.SilentSourceTimeoutAdapter())
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        with pytest.raises(requests.ReadTimeout):
            session.get(f"http://127.0.0.1:{port}/")
