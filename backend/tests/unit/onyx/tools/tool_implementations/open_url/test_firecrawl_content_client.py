from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
import requests

from onyx.server.security import models as security_models
from onyx.tools.tool_implementations.open_url.firecrawl import FirecrawlClient


def _patch_session_post(
    monkeypatch: pytest.MonkeyPatch, post: Callable[..., Any]
) -> None:
    """Stand in for the POST of the client's SSRF-guarded session."""
    monkeypatch.setattr(
        requests.Session,
        "post",
        lambda _session, *args, **kwargs: post(*args, **kwargs),
    )


def test_contents_blocks_private_base_url_on_cloud(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(security_models, "MULTI_TENANT", True)
    client = FirecrawlClient(
        api_key="fc-key", base_url="http://169.254.169.254/v2/scrape"
    )

    results = client.contents(["https://example.com"])

    assert results[0].scrape_successful is False
    assert "169.254.169.254" in (results[0].failure_reason or "")


def test_contents_reports_provider_message_per_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _mock_post(_url: str, **_kwargs: Any) -> requests.Response:
        response = requests.Response()
        response.status_code = 410
        response._content = (
            b'{"success":false,"code":"ENDPOINT_REMOVED",'
            b'"error":"/v1/scrape is deprecated. Use /v2/scrape instead."}'
        )
        return response

    _patch_session_post(monkeypatch, _mock_post)
    client = FirecrawlClient(api_key="fc-key")

    [result] = client.contents(["https://example.com"])

    assert result.scrape_successful is False
    assert result.failure_reason == (
        "Firecrawl returned HTTP 410: /v1/scrape is deprecated. Use /v2/scrape instead."
    )


def test_contents_does_not_follow_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    post_kwargs: list[dict[str, Any]] = []

    def _mock_post(_url: str, **kwargs: Any) -> requests.Response:
        post_kwargs.append(kwargs)
        response = requests.Response()
        response.status_code = 307
        response.headers["Location"] = "http://169.254.169.254/latest"
        response._content = b""
        return response

    _patch_session_post(monkeypatch, _mock_post)
    client = FirecrawlClient(api_key="fc-key")

    results = client.contents(["https://example.com"])

    assert len(post_kwargs) == 1
    assert post_kwargs[0]["allow_redirects"] is False
    assert results[0].scrape_successful is False
