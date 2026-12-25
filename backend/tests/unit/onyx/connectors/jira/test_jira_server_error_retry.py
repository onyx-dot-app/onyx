"""The indexing client repeats a call that Jira answers with a server error.
The fast client of the checks does not."""

import json
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from typing import Any
from unittest.mock import patch

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors import outbound_http
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.jira import source_operations as jira_source_operations
from onyx.connectors.jira.source_operations import JiraApiError, JiraSourceOperations
from onyx.utils.url import OutboundSSRFParams

# The fixture replaces it with one that does not wait.
_CONFIGURED_RETRY = jira_source_operations._SERVER_ERROR_RETRY


class _JiraServer(HTTPServer):
    failures_left = 0
    failure_status = 500
    retry_after: str | None = None
    calls: list[str]


class _Handler(BaseHTTPRequestHandler):
    server: _JiraServer

    def _answer(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        status, body = 200, {"versionNumbers": [10, 0, 0], "deploymentType": "Cloud"}
        if not self.path.endswith("/serverInfo"):
            self.server.calls.append(self.command)
            body = {"issues": [{"key": "AS-3"}], "displayName": "Onyx Bot"}
            if self.server.failures_left:
                self.server.failures_left -= 1
                status, body = self.server.failure_status, {}
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        if status != 200 and self.server.retry_after:
            self.send_header("Retry-After", self.server.retry_after)
        self.end_headers()
        self.wfile.write(payload)

    do_GET = _answer
    do_POST = _answer

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def jira_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_JiraServer]:
    monkeypatch.setattr(
        jira_source_operations,
        "_SERVER_ERROR_RETRY",
        jira_source_operations._SERVER_ERROR_RETRY.new(backoff_factor=0),
    )
    monkeypatch.setattr(
        outbound_http,
        "connector_outbound_params",
        lambda: OutboundSSRFParams(
            allow_private_network=True,
            block_loopback_and_link_local=False,
            block_link_local_only=True,
        ),
    )
    server = _JiraServer(("127.0.0.1", 0), _Handler)
    server.calls = []
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


def _gateway(server: _JiraServer) -> JiraSourceOperations:
    return JiraSourceOperations(
        credentials_provider=OnyxStaticCredentialsProvider(
            None,
            DocumentSource.JIRA.value,
            {"jira_user_email": "bot@example.com", "jira_api_token": "t"},
        ),
        connector_specific_config={
            "jira_base_url": f"http://127.0.0.1:{server.server_port}"
        },
    )


def test_indexing_repeats_a_read_and_a_bulk_fetch(jira_server: _JiraServer) -> None:
    gateway = _gateway(jira_server)

    jira_server.failures_left = 1
    assert gateway.get_myself()["displayName"] == "Onyx Bot"
    jira_server.failures_left = 1
    assert gateway.bulk_fetch_issues(issue_ids=["AS-3"]) == [{"key": "AS-3"}]
    assert jira_server.calls == ["GET", "GET", "POST", "POST"]


def test_a_lasting_server_error_keeps_its_status(jira_server: _JiraServer) -> None:
    jira_server.failures_left = 100

    with pytest.raises(JiraApiError) as raised:
        _gateway(jira_server).get_myself()
    assert raised.value.status_code == 500


def test_the_fast_client_does_not_repeat(jira_server: _JiraServer) -> None:
    jira_server.failures_left = 1

    with pytest.raises(JiraApiError):
        _gateway(jira_server).get_myself(fast=True)
    assert jira_server.calls == ["GET"]


@pytest.mark.parametrize("status", [429, 503])
def test_only_the_sdk_retries_what_it_waits_for(
    jira_server: _JiraServer, status: int
) -> None:
    """The adapter leaves these to the SDK: 1 call and its 3 retries, each after
    the wait that Jira asked for."""
    gateway = _gateway(jira_server)
    gateway.get_myself()
    jira_server.calls.clear()
    jira_server.failures_left = 100
    jira_server.failure_status = status
    jira_server.retry_after = "30"

    with (
        patch("jira.resilientsession.time.sleep") as sleep,
        pytest.raises(JiraApiError),
    ):
        gateway.get_myself()

    assert len(jira_server.calls) == 4
    # The SDK doubles the wait, then takes 50 to 100 percent of it.
    waits = [call.args[0] for call in sleep.call_args_list]
    assert len(waits) == 3 and min(waits) >= 30


@pytest.mark.parametrize("status", [500, 502, 504])
def test_the_adapter_waits_are_short(
    jira_server: _JiraServer, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """A Retry-After on a status that only the adapter retries must not hold a
    worker."""
    monkeypatch.setattr(
        jira_source_operations, "_SERVER_ERROR_RETRY", _CONFIGURED_RETRY
    )
    gateway = _gateway(jira_server)
    gateway.get_myself()
    jira_server.calls.clear()
    jira_server.failures_left = 100
    jira_server.failure_status = status
    jira_server.retry_after = "3600"

    with (
        patch("urllib3.util.retry.time.sleep") as sleep,
        pytest.raises(JiraApiError) as raised,
    ):
        gateway.get_myself()

    assert raised.value.status_code == status
    assert len(jira_server.calls) == 4
    assert [call.args[0] for call in sleep.call_args_list] == [2, 4]


def test_a_503_without_a_wait_is_sent_again(jira_server: _JiraServer) -> None:
    jira_server.failures_left = 1
    jira_server.failure_status = 503

    assert _gateway(jira_server).get_myself()["displayName"] == "Onyx Bot"
