from collections.abc import Sequence
from typing import Any

import requests
from exa_py import Exa
from exa_py.api import HighlightsContentsOptions

from onyx.connectors.cross_connector_utils.miscellaneous_utils import time_str_to_utc
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.tools.tool_implementations.open_url.models import (
    WebContent,
    WebContentProvider,
)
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
from onyx.tools.tool_implementations.web_search.utils import extract_site_operators
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder

logger = setup_logger()

# 1 minute timeout for Exa API requests to prevent indefinite hangs
EXA_REQUEST_TIMEOUT_SECONDS = 60


class ExaWithTimeout(Exa):
    """Exa client subclass that adds timeout support to HTTP requests.

    The base Exa SDK uses requests without timeout, which can cause indefinite hangs.
    This subclass overrides the request method to add a configurable timeout.
    """

    def __init__(
        self,
        api_key: str,
        timeout_seconds: int = EXA_REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(api_key=api_key)
        self._timeout_seconds = timeout_seconds

    def request(
        self,
        endpoint: str,
        data: dict[str, Any] | str | None = None,
        method: str = "POST",
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any] | requests.Response:
        """Override request method to add timeout support."""
        url = f"{self.base_url}/{endpoint}"
        final_headers = {**self.headers, **(headers or {})}

        if method not in ("GET", "POST", "PATCH", "DELETE"):
            raise ValueError(f"Unsupported HTTP method: {method}")

        return request_provider_json(
            "Exa",
            lambda: requests.request(
                method,
                url,
                headers=final_headers,
                json=data if method in ("POST", "PATCH") else None,
                params=params,
                timeout=self._timeout_seconds,
            ),
        )


class ExaClient(WebSearchProvider, WebContentProvider):
    def __init__(self, api_key: str, num_results: int = 10) -> None:
        self.exa = ExaWithTimeout(api_key=api_key)
        self._num_results = num_results

    @property
    def supports_site_filter(self) -> bool:
        return False

    def _search_exa(
        self, query: str, include_domains: list[str] | None = None
    ) -> list[WebSearchResult]:
        response = self.exa.search_and_contents(
            query,
            type="auto",
            highlights=HighlightsContentsOptions(
                num_sentences=2,
                highlights_per_url=1,
            ),
            num_results=self._num_results,
            include_domains=include_domains,
        )

        results: list[WebSearchResult] = []
        for result in response.results:
            title = (result.title or "").strip()
            # library type stub issue
            snippet = (result.highlights[0] if result.highlights else "").strip()
            results.append(
                WebSearchResult(
                    title=title,
                    link=result.url,
                    snippet=snippet,
                    author=result.author,
                    published_date=(
                        time_str_to_utc(result.published_date)
                        if result.published_date
                        else None
                    ),
                )
            )

        return results

    @retry_builder(tries=3, delay=1, backoff=2, retry_if=is_retryable_provider_error)
    def search(self, query: str) -> list[WebSearchResult]:
        site_operators = extract_site_operators(query)
        cleaned_query = site_operators.query or query
        full_domains = site_operators.include_domains

        if full_domains:
            base_domains = [d.split("/")[0].removeprefix("www.") for d in full_domains]
            results = self._search_exa(cleaned_query, include_domains=base_domains)
            if results:
                return results

        query_with_domains = f"{cleaned_query} {' '.join(full_domains)}".strip()
        return self._search_exa(query_with_domains)

    def test_connection(self) -> dict[str, str]:
        try:
            test_results = self.search("test")
        except WebProviderError as e:
            raise connection_test_error(OnyxErrorCode.BAD_REQUEST, e) from e
        if not test_results or not any(result.link for result in test_results):
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST,
                "API key validation failed: search returned no results.",
            )

        logger.info("Web search provider test succeeded for Exa.")
        return {"status": "ok"}

    @retry_builder(tries=3, delay=1, backoff=2, retry_if=is_retryable_provider_error)
    def contents(self, urls: Sequence[str]) -> list[WebContent]:
        response = self.exa.get_contents(
            urls=list(urls),
            text=True,
            livecrawl="preferred",
        )

        # Exa can return partial/empty content entries; skip those to avoid
        # downstream prompt + UI pollution.
        contents: list[WebContent] = []
        for result in response.results:
            title = (result.title or "").strip()
            full_content = (result.text or "").strip()
            contents.append(
                WebContent(
                    title=title,
                    link=result.url,
                    full_content=full_content,
                    published_date=(
                        time_str_to_utc(result.published_date)
                        if result.published_date
                        else None
                    ),
                    scrape_successful=bool(full_content),
                )
            )

        return contents
