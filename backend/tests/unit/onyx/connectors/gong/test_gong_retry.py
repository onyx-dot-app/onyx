"""Gong's list endpoints are POST. A dropped or stalled connection or a transient
error status on one of them is retried, and does not fail the index attempt."""

import json
import socket
import struct
import threading
from collections.abc import Generator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests
from urllib3.util import Retry

from onyx.connectors.gong.connector import GongConnector
from onyx.server.security.models import SSRFProtectionLevel

_RESET = -1
_STALL = -2
_RESET_IN_BODY = -3
_STALL_IN_BODY = -4
_CALL: dict[str, Any] = {"metaData": {"id": "call1"}}


class _GongServer(ThreadingHTTPServer):
    """Answers each request with the next planned outcome, then with 200."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _GongHandler)
        self.outcomes: list[int] = []
        self.requests: list[tuple[str, Any]] = []
        self.stopping = threading.Event()


class _GongHandler(BaseHTTPRequestHandler):
    server: _GongServer

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.requests.append((self.path, json.loads(body)))
        outcome = self.server.outcomes.pop(0) if self.server.outcomes else 200
        if outcome in (_RESET_IN_BODY, _STALL_IN_BODY):
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"{")
        if outcome == _STALL_IN_BODY:
            self.server.stopping.wait(timeout=5)
            return
        if outcome in (_RESET, _RESET_IN_BODY):
            # A zero linger makes close() send RST instead of FIN.
            self.connection.setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )
            self.connection.close()
            return
        if outcome == _STALL:
            # A client without a timeout waits for this late error and fails.
            self.server.stopping.wait(timeout=5)
            outcome = 400
        payload = json.dumps(
            {"calls": [_CALL]} if outcome == 200 else {"errors": ["try later"]}
        ).encode()
        self.send_response(outcome)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def server() -> Generator[_GongServer, None, None]:
    gong = _GongServer()
    threading.Thread(target=gong.serve_forever, daemon=True).start()
    try:
        yield gong
    finally:
        gong.stopping.set()
        gong.shutdown()
        gong.server_close()


@pytest.fixture
def connector(server: _GongServer, monkeypatch: pytest.MonkeyPatch) -> GongConnector:
    monkeypatch.setattr(Retry, "sleep", lambda *_, **__: None)
    monkeypatch.setattr(GongConnector, "MIN_REQUEST_INTERVAL", 0)
    monkeypatch.setattr(GongConnector, "BODY_READ_RETRY_DELAY", 0)
    monkeypatch.setattr(GongConnector, "REQUEST_TIMEOUT", (5, 0.5))
    # Lets the connector reach the loopback server.
    monkeypatch.setattr(
        "onyx.connectors.outbound_http.get_security_settings",
        lambda: MagicMock(ssrf_protection_level=SSRFProtectionLevel.VALIDATE_LLM),
    )
    gong = GongConnector()
    gong.base_url = f"http://127.0.0.1:{server.server_port}"
    gong.load_credentials(
        {"gong_access_key": "key", "gong_access_key_secret": "secret"}
    )
    return gong


@pytest.mark.parametrize(
    "outcome", [_RESET, _STALL, _RESET_IN_BODY, _STALL_IN_BODY, 429, 503]
)
def test_transient_failure_of_a_post_is_retried(
    server: _GongServer, connector: GongConnector, outcome: int
) -> None:
    server.outcomes = [outcome, outcome]

    assert connector._get_call_details_by_ids(["call1"]) == {"call1": _CALL}

    assert len(server.requests) == 3
    assert all(request == server.requests[0] for request in server.requests)
    assert server.requests[0][0] == "/v2/calls/extensive"


def test_a_lasting_error_status_keeps_the_gong_response(
    server: _GongServer, connector: GongConnector
) -> None:
    server.outcomes = [503] * 50

    with pytest.raises(requests.HTTPError) as error:
        connector._get_call_details_by_ids(["call1"])

    assert error.value.response.json() == {"errors": ["try later"]}
    assert len(server.requests) == 11


def test_a_body_that_always_breaks_off_fails(
    server: _GongServer, connector: GongConnector
) -> None:
    server.outcomes = [_RESET_IN_BODY] * 50

    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        connector._get_call_details_by_ids(["call1"])

    assert len(server.requests) == GongConnector.MAX_BODY_READ_ATTEMPTS


def test_a_client_error_is_not_retried(
    server: _GongServer, connector: GongConnector
) -> None:
    server.outcomes = [400]

    with pytest.raises(requests.HTTPError):
        connector._get_call_details_by_ids(["call1"])

    assert len(server.requests) == 1
