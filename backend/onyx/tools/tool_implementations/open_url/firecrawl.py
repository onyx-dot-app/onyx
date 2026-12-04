from __future__ import annotations

from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any

import requests
from pydantic import BaseModel, ConfigDict, SkipValidation

from onyx.connectors.cross_connector_utils.miscellaneous_utils import time_str_to_utc
from onyx.server.security.models import configured_server_ssrf_params
from onyx.tools.tool_implementations.open_url.models import (
    WebContent,
    WebContentProvider,
)
from onyx.utils.logger import setup_logger
from onyx.utils.url import mount_ssrf_guard

logger = setup_logger()

FIRECRAWL_SCRAPE_URL = "https://api.firecrawl.dev/v2/scrape"
_DEFAULT_MAX_WORKERS = 5

# Timeout is tuned to stay under the 2-minute outer timeout in
_DEFAULT_TIMEOUT_SECONDS = 55  # 10 max urls, 2 max batches


class ExtractedContentFields(BaseModel):
    model_config = ConfigDict(strict=True)

    text: SkipValidation[str]
    title: SkipValidation[str]
    published_date: datetime | None


class FirecrawlClient(WebContentProvider):
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = FIRECRAWL_SCRAPE_URL,
        timeout_seconds: int = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds
        self._session = mount_ssrf_guard(
            requests.Session(), configured_server_ssrf_params(allow_loopback=True)
        )
        self._last_error: str | None = None

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def contents(self, urls: Sequence[str]) -> list[WebContent]:
        if not urls:
            return []

        max_workers = min(_DEFAULT_MAX_WORKERS, len(urls))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            return list(executor.map(self._get_webpage_content_safe, urls))

    def iter_contents(self, urls: Sequence[str]) -> Iterator[WebContent]:
        if not urls:
            return

        max_workers = min(_DEFAULT_MAX_WORKERS, len(urls))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [
                executor.submit(self._get_webpage_content_safe, url) for url in urls
            ]
            for future in as_completed(futures):
                yield future.result()

    # This allows the contents call to continue even if one URL fails, and return the results for the other URLs.
    def _get_webpage_content_safe(self, url: str) -> WebContent:
        try:
            return self._get_webpage_content(url)
        except Exception as exc:
            self._last_error = str(exc)
            return WebContent(
                title="",
                link=url,
                full_content="",
                published_date=None,
                scrape_successful=False,
            )

    # Note: explicitly deciding not to retry here, Firecrawl does not seem to ever recover on failed site crawls
    # Retrying causes other issues like timing out and dropping the entire batch when it's not needed.
    def _get_webpage_content(self, url: str) -> WebContent:
        payload = {
            "url": url,
            "formats": ["markdown"],
        }

        response = self._session.post(
            self._base_url,
            headers=self._headers,
            json=payload,
            timeout=self._timeout_seconds,
            # A redirect would resend the key to another host.
            allow_redirects=False,
        )

        if response.status_code != 200:
            try:
                error_payload = response.json()
            except Exception:
                error_payload = response.text
            self._last_error = (
                error_payload if isinstance(error_payload, str) else str(error_payload)
            )

            if 400 <= response.status_code < 500:
                return WebContent(
                    title="",
                    link=url,
                    full_content="",
                    published_date=None,
                    scrape_successful=False,
                )

            raise ValueError(
                f"Firecrawl fetch failed with status {response.status_code}."
            )
        else:
            self._last_error = None

        response_json = response.json()
        extracted = self._extract_content_fields(response_json, url)

        return WebContent(
            title=extracted.title,
            link=url,
            full_content=extracted.text,
            published_date=extracted.published_date,
            scrape_successful=bool(extracted.text),
        )

    @staticmethod
    def _extract_content_fields(
        response_json: dict[str, Any], url: str
    ) -> ExtractedContentFields:
        data_section = response_json.get("data") or {}
        metadata = data_section.get("metadata") or response_json.get("metadata") or {}

        text_candidates = [
            data_section.get("markdown"),
            data_section.get("content"),
            data_section.get("text"),
            response_json.get("markdown"),
            response_json.get("content"),
            response_json.get("text"),
        ]

        text = next((candidate for candidate in text_candidates if candidate), "")
        title = metadata.get("title") or response_json.get("title") or ""
        published_date = None

        published_date_str = (
            metadata.get("publishedTime")
            or metadata.get("date")
            or response_json.get("publishedTime")
            or response_json.get("date")
        )

        if published_date_str:
            try:
                published_date = time_str_to_utc(published_date_str)
            except Exception:
                published_date = None

        if not text:
            logger.warning("Firecrawl returned empty content for url=%s", url)

        return ExtractedContentFields(
            text=text or "",
            title=title or "",
            published_date=published_date,
        )
