from __future__ import annotations

from datetime import datetime
from typing import Any

import requests
from fastapi import HTTPException

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.tools.tool_implementations.web_search.models import (
    WebSearchProvider,
    WebSearchResult,
)
from onyx.tools.tool_implementations.web_search.provider_errors import (
    is_retryable_provider_error,
    raise_for_provider_status,
)
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder

logger = setup_logger()

GOOGLE_CUSTOM_SEARCH_URL = "https://customsearch.googleapis.com/customsearch/v1"


class GooglePSEClient(WebSearchProvider):
    def __init__(
        self,
        api_key: str,
        search_engine_id: str,
        *,
        num_results: int = 10,
        timeout_seconds: int = 10,
    ) -> None:
        self._api_key = api_key
        self._search_engine_id = search_engine_id
        self._num_results = min(num_results, 10)  # Google API max is 10
        self._timeout_seconds = timeout_seconds

    @retry_builder(tries=3, delay=1, backoff=2, retry_if=is_retryable_provider_error)
    def search(self, query: str) -> list[WebSearchResult]:
        params: dict[str, str] = {
            "key": self._api_key,
            "cx": self._search_engine_id,
            "q": query,
            "num": str(self._num_results),
        }

        response = requests.get(
            GOOGLE_CUSTOM_SEARCH_URL, params=params, timeout=self._timeout_seconds
        )

        raise_for_provider_status("Google PSE", response)

        data = response.json()

        if "error" in data:
            error_info = data["error"]
            error_message = error_info.get("message", "Unknown error")
            error_code = error_info.get("code", "Unknown")
            raise ValueError(f"Google PSE API error ({error_code}): {error_message}")

        items: list[dict[str, Any]] = data.get("items", [])
        results: list[WebSearchResult] = []

        for item in items:
            link = item.get("link")
            if not link:
                continue

            snippet = item.get("snippet") or ""

            pagemap = item.get("pagemap") or {}
            metatags = pagemap.get("metatags", [])
            published_date: datetime | None = None
            author: str | None = None

            if metatags:
                meta = metatags[0]
                author = meta.get("og:site_name") or meta.get("author")
                published_str = (
                    meta.get("article:published_time")
                    or meta.get("og:updated_time")
                    or meta.get("date")
                )
                if published_str:
                    try:
                        published_date = datetime.fromisoformat(published_str)
                    except ValueError:
                        logger.debug(
                            "Failed to parse published_date '%s' for link %s",
                            published_str,
                            link,
                        )
                        published_date = None

            results.append(
                WebSearchResult(
                    title=item.get("title") or "",
                    link=link,
                    snippet=snippet,
                    author=author,
                    published_date=published_date,
                )
            )

        return results

    # TODO: I'm not really satisfied with how tailored this is to the particulars of Google PSE.
    # In particular, I think this might flatten errors that are caused by the API key vs. ones caused
    # by the search engine ID, or by other factors.
    # I (David Edelstein) don't feel knowledgeable enough about the return behavior of the Google PSE API
    # to ensure that we have nicely descriptive and actionable error messages. (Like, what's up with the
    # thing where 200 status codes can have error messages in the response body?)
    def test_connection(self) -> dict[str, str]:
        try:
            test_results = self.search("test")
            if not test_results or not any(result.link for result in test_results):
                raise OnyxError(
                    OnyxErrorCode.BAD_REQUEST,
                    "Google PSE validation failed: search returned no results.",
                )
        except (HTTPException, OnyxError):
            raise
        except Exception as e:
            error_msg = str(e)
            if (
                "api" in error_msg.lower()
                or "key" in error_msg.lower()
                or "auth" in error_msg.lower()
            ):
                raise OnyxError(
                    OnyxErrorCode.BAD_REQUEST,
                    f"Invalid Google PSE API key: {error_msg}",
                ) from e
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST, f"Google PSE validation failed: {error_msg}"
            ) from e

        logger.info("Web search provider test succeeded for Google PSE.")
        return {"status": "ok"}
