import logging
from contextvars import ContextVar

import requests

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.tools.tool_implementations.web_search.models import (
    WebSearchProvider,
    WebSearchResult,
)

SERPAPI_SEARCH_URL = "https://serpapi.com/search"
_SERPAPI_REQUEST_ACTIVE = ContextVar("serpapi_request_active", default=False)


class _SerpApiRequestLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:  # noqa: ARG002
        return not _SERPAPI_REQUEST_ACTIVE.get()


# urllib3 logs the request target at DEBUG, including the query-string API key.
# Suppress these records only during this client's request in the current context.
logging.getLogger("urllib3.connectionpool").addFilter(_SerpApiRequestLogFilter())


class SerpApiSearchClient(WebSearchProvider):
    def __init__(
        self,
        api_key: str,
        *,
        num_results: int = 10,
        timeout_seconds: int = 30,
        engine: str | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("SerpApi provider config 'timeout_seconds' must be > 0.")

        self._api_key = api_key
        self._num_results = max(1, num_results)
        self._timeout_seconds = timeout_seconds
        self._engine = (engine or "").strip() or "google"

    def _request(self, query: str) -> requests.Response:
        token = _SERPAPI_REQUEST_ACTIVE.set(True)
        try:
            return requests.get(
                SERPAPI_SEARCH_URL,
                params={
                    "engine": self._engine,
                    "q": query,
                    "num": self._num_results,
                    "source": "onyx",
                    "api_key": self._api_key,
                },
                timeout=self._timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException:
            pass
        finally:
            _SERPAPI_REQUEST_ACTIVE.reset(token)

        # Transport exceptions may include the full request URL. Do not chain them.
        raise ValueError("SerpApi search request failed.")

    def search(self, query: str) -> list[WebSearchResult]:
        response = self._request(query)
        status = response.status_code
        # Neither HTTPError nor the response body is safe to include in errors.
        if status == 401:
            raise ValueError("SerpApi search failed (status 401): invalid API key.")
        if status == 403:
            raise ValueError("SerpApi search failed (status 403): access forbidden.")
        if status == 429:
            raise ValueError(
                "SerpApi search failed (status 429): rate limit or search quota exceeded."
            )
        if not 200 <= status < 300:
            raise ValueError(f"SerpApi search failed (status {status}).")

        try:
            data = response.json()
        except ValueError:
            data = None

        if not isinstance(data, dict):
            raise ValueError("SerpApi search returned a malformed response.")

        error = data.get("error")
        if error:
            # SerpApi reports a successful search with no results as an HTTP 200 error.
            if (
                status == 200
                and isinstance(error, str)
                and "hasn't returned any results for this query" in error.casefold()
            ):
                return []
            raise ValueError("SerpApi search returned an error.")

        organic_results = data.get("organic_results")
        if organic_results is None:
            return []
        if not isinstance(organic_results, list):
            raise ValueError("SerpApi search returned malformed organic results.")

        results: list[WebSearchResult] = []
        for item in organic_results:
            if not isinstance(item, dict):
                continue
            link = _clean_string(item.get("link"))
            if not link:
                continue
            results.append(
                WebSearchResult(
                    title=_clean_string(item.get("title")),
                    link=link,
                    snippet=_clean_string(item.get("snippet")),
                )
            )
            if len(results) == self._num_results:
                break
        return results

    def test_connection(self) -> dict[str, str]:
        try:
            results = self.search("test")
        except ValueError as exc:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT, f"SerpApi connection test failed: {exc}"
            ) from exc

        if not results:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "SerpApi connection test failed: search returned no results.",
            )
        return {"status": "ok"}


def _clean_string(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""
