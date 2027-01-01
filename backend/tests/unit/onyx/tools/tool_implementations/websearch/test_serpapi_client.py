import json
import logging
import traceback
from typing import Any
from urllib.parse import urlencode

import pytest
import requests

import onyx.tools.tool_implementations.web_search.clients.serpapi_client as serpapi_module
from onyx.configs.sentry import (
    _redact_sensitive_breadcrumb,
    _redact_sensitive_query_params,
)
from onyx.error_handling.exceptions import OnyxError
from onyx.tools.tool_implementations.web_search.clients.serpapi_client import (
    SerpApiSearchClient,
)
from onyx.tools.tool_implementations.web_search.providers import (
    build_search_provider_from_config,
)
from shared_configs.enums import WebSearchProviderType

_API_KEY = "fake-credential-for-tests"
_SEARCH_URL = "https://serpapi.com/search"
_KEY_QUERY = urlencode({"api_key": _API_KEY})


def _response(status_code: int, payload: dict[str, Any]) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response.url = f"{_SEARCH_URL}?{_KEY_QUERY}"
    response._content = json.dumps(payload).encode()  # noqa: SLF001
    return response


def test_search_maps_google_organic_results(monkeypatch: pytest.MonkeyPatch) -> None:
    def mock_get(
        url: str,
        *,
        params: dict[str, str | int],
        timeout: int,
        allow_redirects: bool,
    ) -> requests.Response:
        assert url == _SEARCH_URL
        assert params == {
            "engine": "google",
            "q": "onyx documentation",
            "num": 2,
            "source": "onyx",
            "api_key": _API_KEY,
        }
        assert timeout == 30
        assert not allow_redirects
        return _response(
            200,
            {
                "search_metadata": {"status": "Success"},
                "organic_results": [
                    {
                        "position": 1,
                        "title": " Onyx docs ",
                        "link": "https://docs.onyx.app/overview",
                        "snippet": " Learn about Onyx. ",
                    },
                    {"position": 2, "title": "Missing link"},
                    {"position": 3, "link": "https://example.com/onyx"},
                    {"position": 4, "link": "https://example.com/over-limit"},
                ],
            },
        )

    monkeypatch.setattr(serpapi_module.requests, "get", mock_get)
    client = SerpApiSearchClient(api_key=_API_KEY, num_results=2)

    results = client.search("onyx documentation")

    assert [(r.title, r.link, r.snippet) for r in results] == [
        ("Onyx docs", "https://docs.onyx.app/overview", "Learn about Onyx."),
        ("", "https://example.com/onyx", ""),
    ]


def test_search_maps_search_index_organic_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = build_search_provider_from_config(
        provider_type=WebSearchProviderType.SERPAPI,
        api_key=_API_KEY,
        config={
            "engine": "search_index",
            "num_results": "5",
            "timeout_seconds": "12",
        },
    )

    def mock_get(url: str, **kwargs: Any) -> requests.Response:
        assert url == _SEARCH_URL
        assert kwargs["params"]["engine"] == "search_index"
        assert kwargs["params"]["num"] == 5
        assert kwargs["timeout"] == 12
        return _response(
            200,
            {
                "search_information": {"query_displayed": "onyx"},
                "organic_results": [
                    {
                        "position": 1,
                        "title": "Onyx",
                        "link": "https://onyx.app/company",
                        "displayed_link": "onyx.app/company",
                        "source": "onyx.app",
                        "snippet": "Meet the team behind Onyx.",
                    }
                ],
            },
        )

    monkeypatch.setattr(serpapi_module.requests, "get", mock_get)

    assert [(r.title, r.link, r.snippet) for r in client.search("onyx")] == [
        ("Onyx", "https://onyx.app/company", "Meet the team behind Onyx."),
    ]
    assert client.test_connection() == {"status": "ok"}


@pytest.mark.parametrize(
    "payload",
    [
        {
            "search_metadata": {"status": "Success"},
            "search_information": {"organic_results_state": "Fully empty"},
            "error": "Google hasn't returned any results for this query.",
        },
        {"organic_results": []},
    ],
)
def test_search_returns_empty_results(
    monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
) -> None:
    response = _response(200, payload)
    monkeypatch.setattr(serpapi_module.requests, "get", lambda *_a, **_kw: response)
    client = SerpApiSearchClient(api_key=_API_KEY)

    assert client.search("onyx") == []
    with pytest.raises(OnyxError, match="search returned no results"):
        client.test_connection()


@pytest.mark.parametrize(
    ("status_code", "message"),
    [(401, "status 401.*invalid API key"), (429, "status 429.*quota exceeded")],
)
def test_connection_errors_are_credential_safe(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    status_code: int,
    message: str,
) -> None:
    response = _response(status_code, {"error": f"Upstream echoed {_API_KEY}"})
    monkeypatch.setattr(serpapi_module.requests, "get", lambda *_a, **_kw: response)
    client = SerpApiSearchClient(api_key=_API_KEY)

    with pytest.raises(OnyxError, match=message) as exc_info:
        client.test_connection()

    assert _API_KEY not in str(exc_info.value)
    assert _API_KEY not in "".join(traceback.format_exception(exc_info.value))
    assert _API_KEY not in caplog.text


def test_transport_error_does_not_expose_request_url(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    logger = logging.getLogger("urllib3.connectionpool")
    caplog.set_level(logging.DEBUG, logger=logger.name)
    request_target = f"/search?{_KEY_QUERY}"

    def mock_get(*args: Any, **kwargs: Any) -> requests.Response:  # noqa: ARG001
        logger.debug("GET %s", request_target)
        raise requests.ConnectionError(f"Connection lost: {request_target}")

    monkeypatch.setattr(serpapi_module.requests, "get", mock_get)
    client = SerpApiSearchClient(api_key=_API_KEY)

    with pytest.raises(ValueError, match="SerpApi search request failed") as exc_info:
        client.search("onyx")

    logger.debug("unrelated request")
    assert exc_info.value.__context__ is None
    assert _API_KEY not in "".join(traceback.format_exception(exc_info.value))
    assert _API_KEY not in caplog.text
    assert "unrelated request" in caplog.messages


def test_sentry_transaction_redacts_serpapi_query_credentials() -> None:
    query = f"engine=google_light&{_KEY_QUERY}&q=onyx"
    span_data = {
        "http.query": query,
        "http.url": f"{_SEARCH_URL}?{query}#results",
    }
    request = {"query_string": query}

    _redact_sensitive_query_params(
        {"spans": [{"data": span_data}], "request": request}, {}
    )

    redacted = query.replace(_API_KEY, "[Filtered]")
    assert span_data["http.query"] == redacted
    assert span_data["http.url"] == f"{_SEARCH_URL}?{redacted}#results"
    assert request["query_string"] == redacted


def test_sentry_breadcrumb_redacts_serpapi_query_credentials() -> None:
    query = f"engine=google_light&{_KEY_QUERY}&q=onyx"
    crumb = {
        "type": "http",
        "category": "httplib",
        "data": {
            "http.query": query,
            "url": f"{_SEARCH_URL}?{query}#results",
            "http.url": f"{_SEARCH_URL}?{query}",
        },
    }

    _redact_sensitive_breadcrumb(crumb, {})

    redacted = query.replace(_API_KEY, "[Filtered]")
    assert crumb["data"]["http.query"] == redacted
    assert crumb["data"]["url"] == f"{_SEARCH_URL}?{redacted}#results"
    assert crumb["data"]["http.url"] == f"{_SEARCH_URL}?{redacted}"


def test_search_does_not_treat_other_api_errors_as_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _response(200, {"error": f"Search failed with key {_API_KEY}"})
    monkeypatch.setattr(serpapi_module.requests, "get", lambda *_a, **_kw: response)
    client = SerpApiSearchClient(api_key=_API_KEY)

    with pytest.raises(
        ValueError, match="SerpApi search returned an error"
    ) as exc_info:
        client.search("onyx")

    assert _API_KEY not in str(exc_info.value)
