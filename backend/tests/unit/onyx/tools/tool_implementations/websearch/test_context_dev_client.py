from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, cast

import pytest
import requests

import onyx.tools.tool_implementations.web_search.clients.context_dev_client as context_dev_module
from onyx.error_handling.exceptions import OnyxError
from onyx.tools.tool_implementations.web_search.clients.context_dev_client import (
    CONTEXT_DEV_SEARCH_URL,
    ContextDevSearchClient,
)


class DummyResponse:
    def __init__(
        self,
        *,
        status_code: int,
        payload: dict[str, Any] | None = None,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            http_error = requests.HTTPError(f"{self.status_code} Client Error")
            http_error.response = cast(requests.Response, self)
            raise http_error

    def json(self) -> dict[str, Any]:
        if self._payload is None:
            raise ValueError("No JSON payload")
        return self._payload


def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _seconds: None)


def test_search_maps_context_dev_response(monkeypatch: pytest.MonkeyPatch) -> None:
    client = ContextDevSearchClient(api_key="test-key", num_results=5)
    captured: dict[str, Any] = {}

    def _mock_post(url: str, **kwargs: Any) -> DummyResponse:
        captured["url"] = url
        captured["headers"] = kwargs.get("headers")
        captured["json"] = kwargs.get("json")
        return DummyResponse(
            status_code=200,
            payload={
                "results": [
                    {
                        "url": "https://example.com/one",
                        "title": " Result 1 ",
                        "description": " First snippet ",
                        "published_at": "2025-02-01T12:00:00Z",
                    },
                    {
                        "url": "https://example.com/two",
                        "title": None,
                        "description": None,
                        "published_at": None,
                    },
                    {"title": "No URL", "description": "skipped"},
                    "not-a-dict",
                ],
            },
        )

    monkeypatch.setattr(context_dev_module.requests, "post", _mock_post)

    results = client.search("site:example.com -site:spam.example.com test query")
    assert captured["url"] == CONTEXT_DEV_SEARCH_URL
    assert captured["headers"]["Authorization"] == "Bearer test-key"
    assert captured["json"] == {
        "query": "test query",
        "index": {
            "id": "web",
            "includeDomains": ["example.com"],
            "excludeDomains": ["spam.example.com"],
        },
        "limit": 5,
    }
    assert len(results) == 2
    assert results[0].title == "Result 1"
    assert results[0].link == "https://example.com/one"
    assert results[0].snippet == "First snippet"
    assert results[0].published_date == datetime(2025, 2, 1, 12, 0, tzinfo=timezone.utc)
    assert results[1].title == ""
    assert results[1].snippet == ""


def test_search_retries_on_server_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_sleep(monkeypatch)
    client = ContextDevSearchClient(api_key="test-key", num_results=5)
    attempts = 0

    def _mock_post(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return DummyResponse(status_code=500, payload={"error": "upstream error"})
        return DummyResponse(
            status_code=200,
            payload={"results": [{"url": "https://example.com", "title": "OK", "description": "ok"}]},
        )

    monkeypatch.setattr(context_dev_module.requests, "post", _mock_post)
    results = client.search("hello")
    assert attempts == 2
    assert len(results) == 1


def test_test_connection_invalid_key_raises_onyx_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = ContextDevSearchClient(api_key="bad-key")

    def _mock_post(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        return DummyResponse(status_code=401, payload={"error": "Unauthorized"})

    monkeypatch.setattr(context_dev_module.requests, "post", _mock_post)
    with pytest.raises(OnyxError, match="Invalid Context.dev API key"):
        client.test_connection()
