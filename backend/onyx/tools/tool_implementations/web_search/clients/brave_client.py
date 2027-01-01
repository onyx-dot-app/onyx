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

BRAVE_WEB_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
BRAVE_MAX_RESULTS_PER_REQUEST = 20
BRAVE_SAFESEARCH_OPTIONS = {"off", "moderate", "strict"}
BRAVE_FRESHNESS_OPTIONS = {"pd", "pw", "pm", "py"}


class BraveClient(WebSearchProvider):
    def __init__(
        self,
        api_key: str,
        *,
        num_results: int = 10,
        timeout_seconds: int = 10,
        country: str | None = None,
        search_lang: str | None = None,
        ui_lang: str | None = None,
        safesearch: str | None = None,
        freshness: str | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("Brave provider config 'timeout_seconds' must be > 0.")

        self._headers = {
            "Accept": "application/json",
            "X-Subscription-Token": api_key,
        }
        logger.debug("Count of results passed to BraveClient: %s", num_results)
        self._num_results = max(1, min(num_results, BRAVE_MAX_RESULTS_PER_REQUEST))
        self._timeout_seconds = timeout_seconds
        self._country = _normalize_country(country)
        self._search_lang = _normalize_language_code(
            search_lang, field_name="search_lang"
        )
        self._ui_lang = _normalize_language_code(ui_lang, field_name="ui_lang")
        self._safesearch = _normalize_option(
            safesearch,
            field_name="safesearch",
            allowed_values=BRAVE_SAFESEARCH_OPTIONS,
        )
        self._freshness = _normalize_option(
            freshness,
            field_name="freshness",
            allowed_values=BRAVE_FRESHNESS_OPTIONS,
        )

    def _build_search_params(self, query: str) -> dict[str, str]:
        params = {
            "q": query,
            "count": str(self._num_results),
        }
        if self._country:
            params["country"] = self._country
        if self._search_lang:
            params["search_lang"] = self._search_lang
        if self._ui_lang:
            params["ui_lang"] = self._ui_lang
        if self._safesearch:
            params["safesearch"] = self._safesearch
        if self._freshness:
            params["freshness"] = self._freshness
        return params

    @retry_builder(
        tries=3,
        delay=1,
        backoff=2,
        retry_if=is_retryable_provider_error,
    )
    def search(self, query: str) -> list[WebSearchResult]:
        params = self._build_search_params(query)

        data = request_provider_json(
            "Brave",
            lambda: requests.get(
                BRAVE_WEB_SEARCH_URL,
                headers=self._headers,
                params=params,
                timeout=self._timeout_seconds,
            ),
        )
        web_results = (data.get("web") or {}).get("results") or []

        results: list[WebSearchResult] = []
        for result in web_results:
            if not isinstance(result, dict):
                continue

            link = _clean_string(result.get("url"))
            if not link:
                continue

            title = _clean_string(result.get("title"))
            description = _clean_string(result.get("description"))

            results.append(
                WebSearchResult(
                    title=title,
                    link=link,
                    snippet=description,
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
                "Brave API key validation failed: search returned no results.",
            )

        logger.info("Web search provider test succeeded for Brave.")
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
            "Brave provider config 'country' must be a 2-letter ISO country code."
        )
    return normalized


def _normalize_language_code(value: str | None, *, field_name: str) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) > 20:
        raise ValueError(f"Brave provider config '{field_name}' is too long.")
    return normalized


def _normalize_option(
    value: str | None,
    *,
    field_name: str,
    allowed_values: set[str],
) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if not normalized:
        return None
    if normalized not in allowed_values:
        allowed = ", ".join(sorted(allowed_values))
        raise ValueError(
            f"Brave provider config '{field_name}' must be one of: {allowed}."
        )
    return normalized
