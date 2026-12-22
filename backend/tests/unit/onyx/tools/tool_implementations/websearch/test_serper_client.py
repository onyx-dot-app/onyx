from __future__ import annotations

from typing import Any

import pytest
import requests

import onyx.tools.tool_implementations.web_search.clients.serper_client as serper_module
from onyx.tools.tool_implementations.web_search.clients.serper_client import (
    SerperClient,
)
from onyx.tools.tool_implementations.web_search.provider_errors import (
    WebProviderHTTPError,
)

NO_CREDITS_BODY = b'{"message":"Not enough credits","statusCode":400}'


def _serve(monkeypatch: pytest.MonkeyPatch, status_code: int, body: bytes) -> list[int]:
    """Answer every Serper call with one response; return the call log."""
    calls: list[int] = []

    def _mock_post(*_args: Any, **_kwargs: Any) -> requests.Response:
        calls.append(1)
        response = requests.Response()
        response.status_code = status_code
        response._content = body
        return response

    monkeypatch.setattr(serper_module.requests, "post", _mock_post)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    return calls


def test_search_error_names_status_and_provider_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _serve(monkeypatch, 400, NO_CREDITS_BODY)

    with pytest.raises(WebProviderHTTPError) as exc_info:
        SerperClient(api_key="test-key").search("onyx")

    assert str(exc_info.value) == "Serper returned HTTP 400: Not enough credits"
    assert len(calls) == 1


def test_search_retries_server_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _serve(monkeypatch, 503, b"upstream unavailable")

    with pytest.raises(WebProviderHTTPError, match="HTTP 503: upstream unavailable"):
        SerperClient(api_key="test-key").search("onyx")

    assert len(calls) == 3


def test_contents_reports_provider_message_per_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _serve(monkeypatch, 400, NO_CREDITS_BODY)

    [content] = SerperClient(api_key="test-key").contents(["https://example.com"])

    assert content.scrape_successful is False
    assert content.failure_reason == "Serper returned HTTP 400: Not enough credits"
    assert len(calls) == 1
