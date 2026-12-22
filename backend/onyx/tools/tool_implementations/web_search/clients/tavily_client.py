from __future__ import annotations

from typing import Any

import requests

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.tools.tool_implementations.web_search.models import (
    WebSearchProvider,
    WebSearchResult,
)
from onyx.tools.tool_implementations.web_search.provider_errors import (
    WebProviderError,
    connection_test_error,
    is_retryable_provider_error,
    request_provider_json,
)
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder

logger = setup_logger()

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
TAVILY_MAX_RESULTS = 20
TAVILY_SEARCH_DEPTH_OPTIONS = {"basic", "advanced"}
TAVILY_TOPIC_OPTIONS = {"general", "news"}


class TavilyClient(WebSearchProvider):
    def __init__(
        self,
        api_key: str,
        *,
        num_results: int = 10,
        search_depth: str | None = None,
        topic: str | None = None,
        country: str | None = None,
    ) -> None:
        self._api_key = api_key
        self._num_results = max(1, min(num_results, TAVILY_MAX_RESULTS))
        self._search_depth = _normalize_option(
            search_depth,
            field_name="search_depth",
            allowed_values=TAVILY_SEARCH_DEPTH_OPTIONS,
            default="basic",
        )
        self._topic = _normalize_option(
            topic,
            field_name="topic",
            allowed_values=TAVILY_TOPIC_OPTIONS,
            default="general",
        )
        self._country = _normalize_country(country)

    def _build_request_body(self, query: str) -> dict[str, Any]:
        body: dict[str, Any] = {
            "query": query,
            "max_results": self._num_results,
            "search_depth": self._search_depth,
            "topic": self._topic,
        }
        if self._country:
            body["country"] = self._country
        return body

    @retry_builder(
        tries=3,
        delay=1,
        backoff=2,
        retry_if=is_retryable_provider_error,
    )
    def search(self, query: str) -> list[WebSearchResult]:
        body = self._build_request_body(query)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        data = request_provider_json(
            "Tavily",
            lambda: requests.post(
                TAVILY_SEARCH_URL,
                headers=headers,
                json=body,
                timeout=30,
            ),
        )
        raw_results = data.get("results") or []

        results: list[WebSearchResult] = []
        for result in raw_results:
            if not isinstance(result, dict):
                continue

            link = _clean_string(result.get("url"))
            if not link:
                continue

            title = _clean_string(result.get("title"))
            snippet = _clean_string(result.get("content"))

            results.append(
                WebSearchResult(
                    title=title,
                    link=link,
                    snippet=snippet,
                    author=None,
                    published_date=None,
                )
            )

        return results

    def test_connection(self) -> dict[str, str]:
        try:
            test_results = self.search("test")
        except WebProviderError as e:
            raise connection_test_error(OnyxErrorCode.BAD_REQUEST, e) from e
        if not test_results or not any(result.link for result in test_results):
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST,
                "Tavily API key validation failed: search returned no results.",
            )

        logger.info("Web search provider test succeeded for Tavily.")
        return {"status": "ok"}


def _clean_string(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _normalize_country(country: str | None) -> str | None:
    if country is None:
        return None
    normalized = country.strip().upper()
    if not normalized:
        return None
    if len(normalized) != 2 or not normalized.isalpha():
        raise ValueError(
            "Tavily provider config 'country' must be a 2-letter ISO country code."
        )
    return normalized


def _normalize_option(
    value: str | None,
    *,
    field_name: str,
    allowed_values: set[str],
    default: str,
) -> str:
    if value is None:
        return default
    normalized = value.strip().lower()
    if not normalized:
        return default
    if normalized not in allowed_values:
        allowed = ", ".join(sorted(allowed_values))
        raise ValueError(
            f"Tavily provider config '{field_name}' must be one of: {allowed}."
        )
    return normalized
