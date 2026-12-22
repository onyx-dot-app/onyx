from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import requests

from onyx.tools.tool_implementations.open_url.models import (
    WebContent,
    WebContentProvider,
)
from onyx.tools.tool_implementations.web_search.provider_errors import (
    raise_for_provider_status,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

TAVILY_EXTRACT_URL = "https://api.tavily.com/extract"
TAVILY_EXTRACT_MAX_URLS = 20
_DEFAULT_TIMEOUT_SECONDS = 55


class TavilyExtractClient(WebContentProvider):
    def __init__(
        self,
        api_key: str,
        *,
        timeout_seconds: int = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._api_key = api_key
        self._timeout_seconds = timeout_seconds

    def contents(self, urls: Sequence[str]) -> list[WebContent]:
        if not urls:
            return []

        all_results: list[WebContent] = []
        for i in range(0, len(urls), TAVILY_EXTRACT_MAX_URLS):
            batch = list(urls[i : i + TAVILY_EXTRACT_MAX_URLS])
            all_results.extend(self._extract_batch(batch))
        return all_results

    def _extract_batch(self, urls: list[str]) -> list[WebContent]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "urls": urls,
            "format": "markdown",
        }

        try:
            response = requests.post(
                TAVILY_EXTRACT_URL,
                headers=headers,
                json=body,
                timeout=self._timeout_seconds,
            )
            raise_for_provider_status("Tavily", response)
        except requests.RequestException as exc:
            logger.warning("Tavily extract failed: %s", exc)
            return [
                WebContent(
                    title="",
                    link=url,
                    full_content="",
                    scrape_successful=False,
                    failure_reason=str(exc),
                )
                for url in urls
            ]

        data = response.json()

        results: list[WebContent] = []

        for item in data.get("results") or []:
            if not isinstance(item, dict):
                continue
            url = item.get("url", "")
            raw_content = item.get("raw_content", "")
            results.append(
                WebContent(
                    title="",
                    link=url,
                    full_content=raw_content,
                    scrape_successful=bool(raw_content),
                )
            )

        for item in data.get("failed_results") or []:
            if not isinstance(item, dict):
                continue
            url = item.get("url", "")
            error = item.get("error", "Unknown error")
            logger.warning("Tavily extract failed for url=%s: %s", url, error)
            results.append(
                WebContent(
                    title="",
                    link=url,
                    full_content="",
                    scrape_successful=False,
                    failure_reason=f"Tavily could not extract the page: {error}",
                )
            )

        return results
