from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, cast

import pytest
import requests

import onyx.tools.tool_implementations.web_search.clients.tinyfish_client as tinyfish_module
from onyx.error_handling.exceptions import OnyxError
from onyx.tools.tool_implementations.web_search.clients.tinyfish_client import (
    TINYFISH_SEARCH_URL,
    TinyFishSearchClient,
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


def _page(count: int, start: int = 0) -> dict[str, Any]:
    return {
        "query": "q",
        "page": 0,
        "results": [
            {
                "position": start + i + 1,
                "url": f"https://example.com/{start + i}",
                "title": f"Result {start + i}",
                "snippet": f"Snippet {start + i}",
                "site_name": "example.com",
            }
            for i in range(count)
        ],
    }


def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _seconds: None)


def test_search_maps_tinyfish_response(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TinyFishSearchClient(api_key="test-key", num_results=5)

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        return DummyResponse(
            status_code=200,
            payload={
                "query": "onyx",
                "results": [
                    {
                        "url": "https://example.com/one",
                        "title": " Result 1 ",
                        "snippet": " Snippet 1 ",
                        "site_name": "example.com",
                        "date": "Aug 2, 2026",
                    },
                    {
                        "url": "https://example.com/two",
                        "title": None,
                        "snippet": None,
                        "site_name": "example.com",
                    },
                    {"title": "No URL", "snippet": "skipped"},
                    "not-a-dict",
                ],
            },
        )

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    results = client.search("onyx")

    assert len(results) == 2
    assert results[0].title == "Result 1"
    assert results[0].link == "https://example.com/one"
    assert results[0].snippet == "Snippet 1"
    assert results[0].published_date == datetime(2026, 8, 2, tzinfo=timezone.utc)
    # With no title, the site name stands in for it.
    assert results[1].title == "example.com"
    assert results[1].snippet == ""
    assert results[1].published_date is None


def test_search_sends_expected_request(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TinyFishSearchClient(
        api_key="test-key",
        num_results=5,
        timeout_seconds=12,
        location="gb",
        language="EN",
    )
    captured: dict[str, Any] = {}

    def _mock_get(url: str, **kwargs: Any) -> DummyResponse:
        captured["url"] = url
        captured.update(kwargs)
        return DummyResponse(status_code=200, payload=_page(0))

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    client.search("onyx enterprise search")

    assert captured["url"] == TINYFISH_SEARCH_URL
    assert captured["headers"]["X-API-Key"] == "test-key"
    assert captured["timeout"] == 12
    assert captured["allow_redirects"] is False
    assert captured["params"] == {
        "query": "onyx enterprise search",
        "location": "GB",
        "language": "en",
    }


def test_search_maps_site_operators_to_domain_filters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TinyFishSearchClient(api_key="test-key", num_results=5)
    captured: dict[str, Any] = {}

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        captured.update(kwargs["params"])
        return DummyResponse(status_code=200, payload=_page(0))

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    client.search(
        "release notes site:www.onyx.app site:docs.onyx.app/admins "
        "-site:spam.example.com"
    )

    assert captured == {
        "query": "release notes",
        "include_domains": "onyx.app,docs.onyx.app",
        "exclude_domains": "spam.example.com",
    }


def test_search_drops_results_from_excluded_domains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TinyFishSearchClient(api_key="test-key", num_results=5)

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        return DummyResponse(
            status_code=200,
            payload={
                "results": [
                    {"url": "https://github.com/a/onyx", "title": "a"},
                    {"url": "https://gist.github.com/b", "title": "b"},
                    {"url": "https://notgithub.com/c", "title": "c"},
                    {"url": "https://docs.onyx.app/", "title": "d"},
                ]
            },
        )

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    results = client.search("onyx -site:github.com")

    assert [r.link for r in results] == [
        "https://notgithub.com/c",
        "https://docs.onyx.app/",
    ]


def test_search_reads_a_second_page_for_more_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TinyFishSearchClient(api_key="test-key", num_results=15)
    pages: list[str | None] = []

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        page = kwargs["params"].get("page")
        pages.append(page)
        start = 10 * int(page or 0)
        return DummyResponse(status_code=200, payload=_page(10, start))

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    results = client.search("onyx")

    assert pages == [None, "1"]
    assert len(results) == 15
    assert results[-1].link == "https://example.com/14"


def test_search_stops_when_a_page_is_short(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TinyFishSearchClient(api_key="test-key", num_results=20)
    calls = 0

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        nonlocal calls
        calls += 1
        return DummyResponse(status_code=200, payload=_page(4))

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    results = client.search("onyx")

    assert calls == 1
    assert len(results) == 4


def test_search_keeps_first_page_when_second_page_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_sleep(monkeypatch)
    client = TinyFishSearchClient(api_key="test-key", num_results=20)

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        if kwargs["params"].get("page"):
            return DummyResponse(status_code=503, payload={"error": "busy"})
        return DummyResponse(status_code=200, payload=_page(10))

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    results = client.search("onyx")

    assert len(results) == 10


def test_search_keeps_first_page_when_second_page_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TinyFishSearchClient(api_key="test-key", num_results=20)

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        if kwargs["params"].get("page"):
            return DummyResponse(status_code=400, payload={"detail": "bad page"})
        return DummyResponse(status_code=200, payload=_page(10))

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    assert len(client.search("onyx")) == 10


def test_search_never_requests_past_the_last_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every result is on an excluded domain, so no page adds results.
    client = TinyFishSearchClient(api_key="test-key", num_results=20)
    pages: list[int] = []

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        page = int(kwargs["params"].get("page") or 0)
        pages.append(page)
        return DummyResponse(status_code=200, payload=_page(10, 10 * page))

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    assert client.search("onyx -site:example.com") == []
    assert pages == [0, 1, 2]


def test_search_retries_transient_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_sleep(monkeypatch)
    client = TinyFishSearchClient(api_key="test-key", num_results=5)
    responses = [
        DummyResponse(status_code=503, payload={"error": "busy"}),
        DummyResponse(status_code=200, payload=_page(3)),
    ]

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        return responses.pop(0)

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    assert len(client.search("onyx")) == 3


def test_search_raises_on_client_error(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TinyFishSearchClient(api_key="test-key")

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        return DummyResponse(status_code=400, payload={"detail": "bad query"})

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    with pytest.raises(ValueError, match=r"status 400\): bad query"):
        client.search("onyx")


def test_search_rejects_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TinyFishSearchClient(api_key="test-key")

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        return DummyResponse(status_code=302)

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    with pytest.raises(ValueError, match="redirect"):
        client.search("onyx")


def test_test_connection_reports_invalid_key(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TinyFishSearchClient(api_key="bad-key")

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        return DummyResponse(status_code=401, payload={"error": "Invalid API key"})

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    with pytest.raises(OnyxError, match="Invalid TinyFish API key"):
        client.test_connection()


def test_test_connection_forbidden_does_not_blame_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TinyFishSearchClient(api_key="test-key")

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        return DummyResponse(status_code=403, payload={"error": "forbidden"})

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    with pytest.raises(OnyxError, match="key validation failed.*status 403"):
        client.test_connection()


def test_test_connection_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TinyFishSearchClient(api_key="test-key")
    calls = 0

    def _mock_get(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        nonlocal calls
        calls += 1
        return DummyResponse(status_code=200, payload=_page(10))

    monkeypatch.setattr(tinyfish_module.requests, "get", _mock_get)

    assert client.test_connection() == {"status": "ok"}
    assert calls == 1


def test_rejects_invalid_location() -> None:
    with pytest.raises(ValueError, match="location"):
        TinyFishSearchClient(api_key="test-key", location="germany")


def test_rejects_invalid_language() -> None:
    with pytest.raises(ValueError, match="language"):
        TinyFishSearchClient(api_key="test-key", language="english")
