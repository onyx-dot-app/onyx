"""Exa and SearXNG retry only transient provider failures."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
import requests

import onyx.tools.tool_implementations.web_search.clients.exa_client as exa_module
from onyx.tools.tool_implementations.web_search.clients.exa_client import ExaClient
from onyx.tools.tool_implementations.web_search.clients.searxng_client import (
    SearXNGClient,
)
from onyx.tools.tool_implementations.web_search.models import WebSearchProvider
from onyx.tools.tool_implementations.web_search.provider_errors import (
    WebProviderError,
)


def _serve(status_code: int, calls: list[int]) -> Callable[..., requests.Response]:
    def _respond(*_args: Any, **_kwargs: Any) -> requests.Response:
        calls.append(1)
        response = requests.Response()
        response.status_code = status_code
        response._content = b'{"error": "rejected"}'
        return response

    return _respond


def _exa(monkeypatch: pytest.MonkeyPatch, status_code: int, calls: list[int]) -> Any:
    monkeypatch.setattr(exa_module.requests, "request", _serve(status_code, calls))
    return ExaClient(api_key="test-key")


def _searxng(
    monkeypatch: pytest.MonkeyPatch, status_code: int, calls: list[int]
) -> Any:
    monkeypatch.setattr(
        requests.Session,
        "post",
        lambda _session, *args, **kwargs: _serve(status_code, calls)(*args, **kwargs),
    )
    return SearXNGClient("https://searxng.example.com")


@pytest.mark.parametrize("build", [_exa, _searxng])
@pytest.mark.parametrize(("status_code", "expected_calls"), [(400, 1), (503, 3)])
def test_search_retries_only_transient_statuses(
    monkeypatch: pytest.MonkeyPatch,
    build: Callable[[pytest.MonkeyPatch, int, list[int]], WebSearchProvider],
    status_code: int,
    expected_calls: int,
) -> None:
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    calls: list[int] = []
    client = build(monkeypatch, status_code, calls)

    with pytest.raises(WebProviderError, match=f"HTTP {status_code}: rejected"):
        client.search("onyx")

    assert len(calls) == expected_calls
