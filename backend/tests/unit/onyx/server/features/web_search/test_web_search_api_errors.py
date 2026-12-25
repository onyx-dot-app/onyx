"""What the public web search routes show when a provider fails."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

import onyx.tools.tool_implementations.open_url.tavily as tavily_extract_module
import onyx.tools.tool_implementations.web_search.clients.google_pse_client as google_pse_module
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.web_search import api
from onyx.server.features.web_search.models import (
    OpenUrlsToolRequest,
    WebSearchToolRequest,
)
from onyx.tools.tool_implementations.open_url.tavily import TavilyExtractClient
from onyx.tools.tool_implementations.web_search.clients.google_pse_client import (
    GooglePSEClient,
)

SECRET_URL_ERROR = (
    "HTTPSConnectionPool(host='customsearch.googleapis.com', port=443): Max "
    "retries exceeded with url: /customsearch/v1?key=SECRET&cx=engine&q=onyx"
)


def _refuse_connection(*_args: Any, **_kwargs: Any) -> requests.Response:
    raise requests.ConnectionError(SECRET_URL_ERROR)


def test_search_lite_transport_failure_is_a_bad_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(google_pse_module.requests, "get", _refuse_connection)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    monkeypatch.setattr(
        api,
        "_get_active_search_provider",
        lambda _db: (
            MagicMock(),
            GooglePSEClient(api_key="SECRET", search_engine_id="engine"),
        ),
    )

    with pytest.raises(OnyxError) as exc_info:
        api.execute_web_search_lite(
            WebSearchToolRequest(queries=["onyx"]), MagicMock(), MagicMock()
        )

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == (
        "Web search provider failed to execute query: "
        "Google PSE request failed: connection error"
    )


def test_open_urls_whole_call_failure_is_a_bad_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tavily_extract_module.requests, "post", _refuse_connection)
    monkeypatch.setattr(
        api,
        "_get_active_content_provider",
        lambda _db: (MagicMock(), TavilyExtractClient(api_key="SECRET")),
    )

    with pytest.raises(OnyxError) as exc_info:
        api.execute_open_urls(
            OpenUrlsToolRequest(urls=["https://example.com"]),
            MagicMock(),
            MagicMock(),
        )

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == (
        "Web content provider failed to fetch URLs: "
        "Tavily request failed: connection error"
    )


def test_search_lite_other_failure_is_generic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = MagicMock()
    provider.search.side_effect = RuntimeError("internal detail")
    monkeypatch.setattr(
        api, "_get_active_search_provider", lambda _db: (MagicMock(), provider)
    )

    with pytest.raises(OnyxError) as exc_info:
        api.execute_web_search_lite(
            WebSearchToolRequest(queries=["onyx"]), MagicMock(), MagicMock()
        )

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "Web search provider failed to execute query."
