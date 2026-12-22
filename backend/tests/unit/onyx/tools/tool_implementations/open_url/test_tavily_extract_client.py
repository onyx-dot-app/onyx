from __future__ import annotations

from typing import Any

import pytest
import requests

import onyx.tools.tool_implementations.open_url.tavily as tavily_module
from onyx.tools.tool_implementations.open_url.tavily import TavilyExtractClient


def test_failed_results_carry_the_per_url_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _mock_post(*_args: Any, **_kwargs: Any) -> requests.Response:
        response = requests.Response()
        response.status_code = 200
        response._content = (
            b'{"results": [], "failed_results": '
            b'[{"url": "https://example.com/page", "error": "Page not found"}]}'
        )
        return response

    monkeypatch.setattr(tavily_module.requests, "post", _mock_post)

    [content] = TavilyExtractClient(api_key="test-key").contents(
        ["https://example.com/page"]
    )

    assert content.scrape_successful is False
    assert content.failure_reason == "Tavily could not extract the page: Page not found"


def test_failed_result_reason_keeps_addresses_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _mock_post(*_args: Any, **_kwargs: Any) -> requests.Response:
        response = requests.Response()
        response.status_code = 200
        response._content = (
            b'{"results": [], "failed_results": [{"url": "https://example.com/page", '
            b'"error": "Fetch of https://user:pw@example.com/page?token=SECRET failed"}]}'
        )
        return response

    monkeypatch.setattr(tavily_module.requests, "post", _mock_post)

    [content] = TavilyExtractClient(api_key="test-key").contents(
        ["https://example.com/page"]
    )

    assert content.failure_reason == (
        "Tavily could not extract the page: Fetch of <address> failed"
    )
