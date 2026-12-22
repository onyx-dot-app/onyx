from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import requests

from onyx.tools.tool_implementations.open_url.models import (
    WebContent,
    WebContentProvider,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

TINYFISH_FETCH_URL = "https://api.fetch.tinyfish.ai"
TINYFISH_FETCH_MAX_URLS = 10
_DEFAULT_TIMEOUT_SECONDS = 60
# Leaves time for the response to arrive after the slowest page gives up.
_TIMEOUT_MARGIN_SECONDS = 5
_MAX_PER_URL_TIMEOUT_SECONDS = 110


class TinyFishFetchClient(WebContentProvider):
    """TinyFish Fetch API: returns pages as markdown, rendering JavaScript when needed."""

    def __init__(
        self,
        api_key: str,
        *,
        timeout_seconds: int = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._api_key = api_key
        self._timeout_seconds = timeout_seconds
        self._last_error: str | None = None

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def contents(self, urls: Sequence[str]) -> list[WebContent]:
        if not urls:
            return []

        all_results: list[WebContent] = []
        for i in range(0, len(urls), TINYFISH_FETCH_MAX_URLS):
            batch = list(urls[i : i + TINYFISH_FETCH_MAX_URLS])
            all_results.extend(self._fetch_batch(batch))
        return all_results

    def _fetch_batch(self, urls: list[str]) -> list[WebContent]:
        headers = {
            "X-API-Key": self._api_key,
            "Content-Type": "application/json",
        }
        # A page over this budget fails alone in `errors`. Without it, one slow page
        # can outlast the client timeout and fail the whole batch.
        per_url_timeout_seconds = min(
            max(1, self._timeout_seconds - _TIMEOUT_MARGIN_SECONDS),
            _MAX_PER_URL_TIMEOUT_SECONDS,
        )
        body: dict[str, Any] = {
            "urls": urls,
            "format": "markdown",
            "per_url_timeout_ms": per_url_timeout_seconds * 1000,
        }

        try:
            response = requests.post(
                TINYFISH_FETCH_URL,
                headers=headers,
                json=body,
                timeout=self._timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            self._last_error = str(exc)
            return _failed(urls, "request failed")

        if response.status_code != 200:
            error_detail = _extract_error_detail(response)
            self._last_error = error_detail

            if 300 <= response.status_code < 500:
                return _failed(urls, error_detail)

            raise ValueError(
                f"TinyFish fetch failed with status {response.status_code}: {error_detail}"
            )

        self._last_error = None
        try:
            data = response.json()
        except ValueError:
            self._last_error = "TinyFish fetch returned a non-JSON response."
            return _failed(urls, self._last_error)

        raw_results = data.get("results") if isinstance(data, dict) else None
        raw_errors = data.get("errors") if isinstance(data, dict) else None
        if (
            not isinstance(data, dict)
            or not isinstance(raw_results or [], list)
            or not isinstance(raw_errors or [], list)
        ):
            self._last_error = "TinyFish fetch returned an unexpected response shape."
            return _failed(urls, self._last_error)

        results: list[WebContent] = []
        returned: set[str] = set()

        for item in raw_results or []:
            if not isinstance(item, dict):
                continue
            url = item.get("url") or ""
            text = item.get("text") or ""
            if not isinstance(text, str):
                text = str(text)
            returned.add(url)
            results.append(
                WebContent(
                    title=item.get("title") or "",
                    link=url,
                    full_content=text,
                    scrape_successful=bool(text.strip()),
                    failure_reason=None if text.strip() else "page has no text",
                )
            )

        # Pages that could not be read come back in `errors` with the reason
        # and, when there is one, the HTTP status the site answered with.
        for item in raw_errors or []:
            if not isinstance(item, dict):
                continue
            url = item.get("url") or ""
            reason = str(item.get("error") or "unknown error")
            if item.get("status"):
                reason = f"{reason} (status {item['status']})"
            logger.warning("TinyFish fetch failed for url=%s: %s", url, reason)
            returned.add(url)
            results.append(
                WebContent(
                    title="",
                    link=url,
                    full_content="",
                    scrape_successful=False,
                    failure_reason=reason,
                )
            )

        missing = [url for url in urls if url not in returned]
        if missing and len(returned) < len(urls):
            results.extend(_failed(missing, "no result returned"))

        return results


def _failed(urls: Sequence[str], reason: str) -> list[WebContent]:
    return [
        WebContent(
            title="",
            link=url,
            full_content="",
            scrape_successful=False,
            failure_reason=reason,
        )
        for url in urls
    ]


def _extract_error_detail(response: requests.Response) -> str:
    try:
        payload: Any = response.json()
    except Exception:
        text = response.text.strip()
        return text[:200] if text else "No error details"

    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            error = error.get("message")
        detail = error or payload.get("message") or payload.get("detail")
        if isinstance(detail, str):
            return detail[:200]

    return str(payload)[:200]
