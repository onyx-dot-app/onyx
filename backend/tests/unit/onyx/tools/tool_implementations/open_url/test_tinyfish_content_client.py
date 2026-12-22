from __future__ import annotations

from typing import Any

import pytest
import requests

import onyx.tools.tool_implementations.open_url.tinyfish as tinyfish_module
from onyx.tools.tool_implementations.open_url.tinyfish import (
    TINYFISH_FETCH_URL,
    TinyFishFetchClient,
)


class DummyResponse:
    def __init__(
        self, *, status_code: int, payload: dict[str, Any] | None = None
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = ""

    def json(self) -> dict[str, Any]:
        if self._payload is None:
            raise ValueError("No JSON payload")
        return self._payload


def test_contents_maps_results_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def _mock_post(url: str, **kwargs: Any) -> DummyResponse:
        captured["url"] = url
        captured.update(kwargs)
        return DummyResponse(
            status_code=200,
            payload={
                "results": [
                    {
                        "url": "https://example.com/",
                        "final_url": "https://example.com/",
                        "title": "Example Domain",
                        "text": "# Example Domain\n\nThis domain is for examples.",
                    }
                ],
                "errors": [
                    {
                        "url": "https://example.com/missing",
                        "error": "page_not_found",
                        "status": 404,
                    }
                ],
            },
        )

    monkeypatch.setattr(tinyfish_module.requests, "post", _mock_post)
    client = TinyFishFetchClient(api_key="test-key", timeout_seconds=20)

    results = client.contents(["https://example.com/", "https://example.com/missing"])

    assert captured["url"] == TINYFISH_FETCH_URL
    assert captured["headers"]["X-API-Key"] == "test-key"
    assert captured["json"] == {
        "urls": ["https://example.com/", "https://example.com/missing"],
        "format": "markdown",
        "per_url_timeout_ms": 15000,
    }
    assert captured["timeout"] == 20
    assert captured["allow_redirects"] is False

    assert results[0].title == "Example Domain"
    assert results[0].full_content.startswith("# Example Domain")
    assert results[0].scrape_successful is True
    assert results[1].link == "https://example.com/missing"
    assert results[1].scrape_successful is False
    assert results[1].failure_reason == "page_not_found (status 404)"
    assert client.last_error is None


def test_contents_slow_page_does_not_fail_the_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Behaves like the API: a slow page only times out alone when its budget
    # ends before the client timeout.
    def _mock_post(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        per_url_timeout_ms = kwargs["json"].get("per_url_timeout_ms", 110_000)
        if per_url_timeout_ms >= kwargs["timeout"] * 1000:
            raise requests.ReadTimeout("read timed out")
        return DummyResponse(
            status_code=200,
            payload={
                "results": [{"url": "https://a.com/", "title": "A", "text": "a"}],
                "errors": [{"url": "https://slow.com/", "error": "timeout"}],
            },
        )

    monkeypatch.setattr(tinyfish_module.requests, "post", _mock_post)

    results = TinyFishFetchClient(api_key="test-key").contents(
        ["https://a.com/", "https://slow.com/"]
    )

    assert [r.scrape_successful for r in results] == [True, False]
    assert results[1].failure_reason == "timeout"


def test_contents_sends_at_most_ten_urls_per_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batches: list[list[str]] = []

    def _mock_post(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        urls = kwargs["json"]["urls"]
        batches.append(urls)
        return DummyResponse(
            status_code=200,
            payload={
                "results": [{"url": u, "title": "t", "text": "body"} for u in urls],
                "errors": [],
            },
        )

    monkeypatch.setattr(tinyfish_module.requests, "post", _mock_post)
    urls = [f"https://example.com/{i}" for i in range(23)]

    results = TinyFishFetchClient(api_key="test-key").contents(urls)

    assert [len(b) for b in batches] == [10, 10, 3]
    assert len(results) == 23
    assert all(r.scrape_successful for r in results)


def test_contents_marks_unreturned_urls_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _mock_post(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        return DummyResponse(
            status_code=200,
            payload={"results": [{"url": "https://a.com/", "text": "a"}]},
        )

    monkeypatch.setattr(tinyfish_module.requests, "post", _mock_post)

    results = TinyFishFetchClient(api_key="test-key").contents(
        ["https://a.com/", "https://b.com/"]
    )

    assert [r.scrape_successful for r in results] == [True, False]
    assert results[1].failure_reason == "no result returned"


def test_contents_client_error_fails_every_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _mock_post(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        return DummyResponse(status_code=401, payload={"error": "Invalid API key"})

    monkeypatch.setattr(tinyfish_module.requests, "post", _mock_post)
    client = TinyFishFetchClient(api_key="bad-key")

    results = client.contents(["https://a.com/", "https://b.com/"])

    assert [r.scrape_successful for r in results] == [False, False]
    assert client.last_error == "Invalid API key"


def test_contents_server_error_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def _mock_post(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        return DummyResponse(status_code=502, payload={"detail": "upstream"})

    monkeypatch.setattr(tinyfish_module.requests, "post", _mock_post)

    with pytest.raises(ValueError, match="status 502"):
        TinyFishFetchClient(api_key="test-key").contents(["https://a.com/"])


def test_contents_request_error_fails_every_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _mock_post(*args: Any, **kwargs: Any) -> DummyResponse:  # noqa: ARG001
        raise requests.ConnectionError("connection refused")

    monkeypatch.setattr(tinyfish_module.requests, "post", _mock_post)
    client = TinyFishFetchClient(api_key="test-key")

    results = client.contents(["https://a.com/"])

    assert results[0].scrape_successful is False
    assert client.last_error == "connection refused"


class _RawJsonResponse:
    def __init__(self, payload: Any) -> None:
        self.status_code = 200
        self.text = ""
        self._payload = payload

    def json(self) -> Any:
        return self._payload


@pytest.mark.parametrize(
    "payload",
    [None, [], {"results": 1}, {"results": [], "errors": "boom"}],
)
def test_contents_malformed_envelope_fails_every_url(
    monkeypatch: pytest.MonkeyPatch, payload: Any
) -> None:
    def _mock_post(*args: Any, **kwargs: Any) -> _RawJsonResponse:  # noqa: ARG001
        return _RawJsonResponse(payload)

    monkeypatch.setattr(tinyfish_module.requests, "post", _mock_post)
    client = TinyFishFetchClient(api_key="test-key")

    results = client.contents(["https://a.com/", "https://b.com/"])

    assert [r.scrape_successful for r in results] == [False, False]
    assert all(
        r.failure_reason == "TinyFish fetch returned an unexpected response shape."
        for r in results
    )
