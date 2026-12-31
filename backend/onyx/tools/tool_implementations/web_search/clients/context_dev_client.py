from __future__ import annotations

from datetime import datetime
from typing import Any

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

CONTEXT_DEV_SEARCH_URL = "https://api.context.dev/v1/search"
_DEFAULT_TIMEOUT_SECONDS = 30
_MAX_ERROR_DETAIL_CHARS = 200


class RetryableContextDevSearchError(Exception):
    """Error type used to trigger retry for transient Context.dev search failures."""


class ContextDevSearchClient(WebSearchProvider):
    """Context.dev Search API (`POST /v1/search`)."""

    def __init__(
        self,
        api_key: str,
        *,
        num_results: int = 10,
        timeout_seconds: int = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError(
                "Context.dev provider config 'timeout_seconds' must be > 0."
            )

        self._api_key = api_key
        self._num_results = max(1, num_results)
        self._timeout_seconds = timeout_seconds

    @property
    def supports_site_filter(self) -> bool:
        return True

    def _build_request_body(self, query: str) -> dict[str, Any]:
        site_operators = extract_site_operators(query)
        include_domains = [
            d.removeprefix("www.") for d in site_operators.include_domains
        ]
        exclude_domains = [
            d.removeprefix("www.") for d in site_operators.exclude_domains
        ]
        index: dict[str, Any] = {"id": "web"}
        if include_domains:
            index["includeDomains"] = include_domains
        if exclude_domains:
            index["excludeDomains"] = exclude_domains

        return {
            "query": site_operators.query or query,
            "index": index,
            "limit": min(self._num_results, 100),
        }

    @retry_builder(
        tries=3,
        delay=1,
        backoff=2,
        exceptions=(RetryableContextDevSearchError,),
    )
    def _search_with_retries(self, query: str) -> list[WebSearchResult]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        try:
            response = requests.post(
                CONTEXT_DEV_SEARCH_URL,
                headers=headers,
                json=self._build_request_body(query),
                timeout=self._timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise RetryableContextDevSearchError(
                f"Context.dev search request failed: {exc}"
            ) from exc

        if 300 <= response.status_code < 400:
            raise ValueError(
                f"Context.dev search returned a redirect (status {response.status_code})."
            )

        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            error_msg = _build_error_message(response)
            if _is_retryable_status(response.status_code):
                raise RetryableContextDevSearchError(error_msg) from exc
            raise ValueError(error_msg) from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise RetryableContextDevSearchError(
                "Context.dev search returned a non-JSON response."
            ) from exc

        return _parse_results(data, self._num_results)

    def search(self, query: str) -> list[WebSearchResult]:
        try:
            return self._search_with_retries(query)
        except RetryableContextDevSearchError as exc:
            raise ValueError(str(exc)) from exc

    def test_connection(self) -> dict[str, str]:
        try:
            test_results = self.search("test")
            if not test_results or not any(result.link for result in test_results):
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    "Context.dev API key validation failed: search returned no results.",
                )
        except OnyxError:
            raise
        except (ValueError, requests.RequestException) as e:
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
                    f"Invalid Context.dev API key: {error_msg}",
                ) from e
            if "status 402" in lower or "payment" in lower or "credits" in lower:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    f"Context.dev account has insufficient credits: {error_msg}",
                ) from e
            if "status 429" in lower or "rate limit" in lower:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    f"Context.dev API rate limit exceeded: {error_msg}",
                ) from e
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"Context.dev API key validation failed: {error_msg}",
            ) from e

        logger.info("Web search provider test succeeded for Context.dev.")
        return {"status": "ok"}


def _parse_results(data: Any, num_results: int) -> list[WebSearchResult]:
    raw_results = data.get("results") if isinstance(data, dict) else None
    if raw_results is None:
        raw_results = []
    if not isinstance(raw_results, list):
        raise ValueError(
            "Context.dev search returned an unexpected response shape: "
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
                title=_clean_string(result.get("title")),
                link=link,
                snippet=_clean_string(result.get("description")),
                author=None,
                published_date=_parse_publish_date(result.get("published_at")),
            )
        )
        if len(results) >= num_results:
            break

    return results


def _parse_publish_date(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return time_str_to_utc(value.strip())
    except (ValueError, OverflowError):
        return None


def _build_error_message(response: requests.Response) -> str:
    return (
        "Context.dev search failed "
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
