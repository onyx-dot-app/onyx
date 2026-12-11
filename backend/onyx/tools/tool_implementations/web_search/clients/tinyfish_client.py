from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import urlparse

import requests

from onyx.connectors.cross_connector_utils.miscellaneous_utils import time_str_to_utc
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.tools.tool_implementations.web_search.models import (
    WebSearchProvider,
    WebSearchResult,
)
from onyx.tools.tool_implementations.web_search.utils import extract_site_operators
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder

logger = setup_logger()

TINYFISH_SEARCH_URL = "https://api.search.tinyfish.ai"
# The API returns up to 10 results per page; more results take another page.
TINYFISH_PAGE_SIZE = 10
TINYFISH_MAX_RESULTS = 20
# The API accepts page=0 through page=10.
TINYFISH_MAX_PAGE = 10
_DEFAULT_TIMEOUT_SECONDS = 30
_MAX_ERROR_DETAIL_CHARS = 200


class RetryableTinyFishSearchError(Exception):
    """Error type used to trigger retry for transient TinyFish search failures."""


class TinyFishSearchClient(WebSearchProvider):
    """TinyFish Search API (`GET https://api.search.tinyfish.ai`)."""

    def __init__(
        self,
        api_key: str,
        *,
        num_results: int = 10,
        timeout_seconds: int = _DEFAULT_TIMEOUT_SECONDS,
        location: str | None = None,
        language: str | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("TinyFish provider config 'timeout_seconds' must be > 0.")

        self._api_key = api_key
        self._num_results = max(1, min(num_results, TINYFISH_MAX_RESULTS))
        self._timeout_seconds = timeout_seconds
        self._location = _normalize_code(location, "location")
        self._language = _normalize_code(language, "language")

    @property
    def supports_site_filter(self) -> bool:
        # `site:` operators map to the include_domains / exclude_domains filters.
        return False

    def _build_params(self, query: str, page: int) -> dict[str, str]:
        site_operators = extract_site_operators(query)
        params: dict[str, str] = {"query": site_operators.query or query}
        include_domains = _domains(site_operators.include_domains)
        exclude_domains = _domains(site_operators.exclude_domains)
        if include_domains:
            params["include_domains"] = ",".join(include_domains)
        if exclude_domains:
            params["exclude_domains"] = ",".join(exclude_domains)
        if self._location:
            params["location"] = self._location
        if self._language:
            params["language"] = self._language
        if page:
            params["page"] = str(page)
        return params

    @retry_builder(
        tries=3,
        delay=1,
        backoff=2,
        exceptions=(RetryableTinyFishSearchError,),
    )
    def _search_page(self, query: str, page: int) -> list[WebSearchResult]:
        try:
            response = requests.get(
                TINYFISH_SEARCH_URL,
                headers={"X-API-Key": self._api_key, "Accept": "application/json"},
                params=self._build_params(query, page),
                timeout=self._timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise RetryableTinyFishSearchError(
                f"TinyFish search request failed: {exc}"
            ) from exc

        if 300 <= response.status_code < 400:
            raise ValueError(
                f"TinyFish search returned a redirect (status {response.status_code})."
            )

        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            error_msg = _build_error_message(response)
            if _is_retryable_status(response.status_code):
                raise RetryableTinyFishSearchError(error_msg) from exc
            raise ValueError(error_msg) from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise RetryableTinyFishSearchError(
                "TinyFish search returned a non-JSON response."
            ) from exc

        return _parse_results(data)

    def search(self, query: str) -> list[WebSearchResult]:
        excluded = _domains(extract_site_operators(query).exclude_domains)
        results: list[WebSearchResult] = []
        seen_links: set[str] = set()
        page = 0
        try:
            while len(results) < self._num_results and page <= TINYFISH_MAX_PAGE:
                page_results = self._search_page(query, page)
                for result in page_results:
                    # The API can ignore exclude_domains on some queries.
                    if _host_matches(result.link, excluded):
                        continue
                    if result.link not in seen_links:
                        seen_links.add(result.link)
                        results.append(result)
                if len(page_results) < TINYFISH_PAGE_SIZE:
                    break
                page += 1
        except (RetryableTinyFishSearchError, ValueError) as exc:
            # Keep the pages that succeeded; only fail when nothing came back.
            if not results:
                if isinstance(exc, ValueError):
                    raise
                raise ValueError(str(exc)) from exc
            logger.warning("TinyFish search stopped after page %d: %s", page, exc)
        return results[: self._num_results]

    def test_connection(self) -> dict[str, str]:
        try:
            test_results = self._search_page("test", 0)
            if not test_results:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    "TinyFish API key validation failed: search returned no results.",
                )
        except OnyxError:
            raise
        except (
            ValueError,
            RetryableTinyFishSearchError,
            requests.RequestException,
        ) as e:
            error_msg = str(e)
            lower = error_msg.lower()
            if (
                "status 401" in lower
                or "status 403" in lower
                or "api key" in lower
                or "unauthorized" in lower
            ):
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    f"Invalid TinyFish API key: {error_msg}",
                ) from e
            if "status 429" in lower or "rate limit" in lower:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    f"TinyFish API rate limit exceeded: {error_msg}",
                ) from e
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"TinyFish API key validation failed: {error_msg}",
            ) from e

        logger.info("Web search provider test succeeded for TinyFish.")
        return {"status": "ok"}


def _parse_results(data: Any) -> list[WebSearchResult]:
    raw_results = data.get("results") if isinstance(data, dict) else None
    if raw_results is None:
        raw_results = []
    if not isinstance(raw_results, list):
        raise ValueError(
            "TinyFish search returned an unexpected response shape: "
            f"'results' is {type(raw_results).__name__}, expected a list."
        )

    results: list[WebSearchResult] = []
    for result in raw_results:
        if not isinstance(result, dict):
            continue

        link = _clean_string(result.get("url"))
        if not link:
            continue

        results.append(
            WebSearchResult(
                title=_clean_string(result.get("title"))
                or _clean_string(result.get("site_name")),
                link=link,
                snippet=_clean_string(result.get("snippet")),
                author=None,
                published_date=_parse_date(result.get("date")),
            )
        )

    return results


def _domains(site_domains: list[str]) -> list[str]:
    """TinyFish filters by host, so `site:reddit.com/r/x` filters on reddit.com."""
    domains: list[str] = []
    for site in site_domains:
        host = site.strip().lower().split("/", 1)[0].removeprefix("www.")
        if host and host not in domains:
            domains.append(host)
    return domains


def _host_matches(link: str, domains: list[str]) -> bool:
    if not domains:
        return False
    host = (urlparse(link).hostname or "").lower().removeprefix("www.")
    return any(host == d or host.endswith(f".{d}") for d in domains)


def _parse_date(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return time_str_to_utc(value.strip())
    except (ValueError, OverflowError):
        return None


def _build_error_message(response: requests.Response) -> str:
    return (
        "TinyFish search failed "
        f"(status {response.status_code}): {_extract_error_detail(response)}"
    )


def _extract_error_detail(response: requests.Response) -> str:
    try:
        payload: Any = response.json()
    except Exception:
        text = response.text.strip()
        return text[:_MAX_ERROR_DETAIL_CHARS] if text else "No error details"

    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            error = error.get("message")
        detail = error or payload.get("message") or payload.get("detail")
        if isinstance(detail, str):
            return detail[:_MAX_ERROR_DETAIL_CHARS]

    return str(payload)[:_MAX_ERROR_DETAIL_CHARS]


def _is_retryable_status(status_code: int) -> bool:
    return status_code == 429 or status_code >= 500


def _clean_string(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _normalize_code(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) != 2 or not (normalized.isascii() and normalized.isalpha()):
        raise ValueError(
            f"TinyFish provider config '{field_name}' must be a 2-letter code."
        )
    return normalized.upper() if field_name == "location" else normalized.lower()
