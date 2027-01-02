from __future__ import annotations

from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import urllib3

from onyx.configs.app_configs import (
    OPEN_URL_BODY_DEADLINE_SECONDS,
    OPEN_URL_MAX_HTML_SIZE_BYTES,
    OPEN_URL_MAX_PDF_SIZE_BYTES,
    OPEN_URL_PLAYWRIGHT_FALLBACK_ENABLED,
)
from onyx.file_processing.html_utils import ParsedHTML, web_html_cleanup
from onyx.server.security.models import outbound_allow_private_network
from onyx.server.security.store import get_security_settings
from onyx.tools.tool_implementations.open_url.models import (
    WebContent,
    WebContentProvider,
)
from onyx.utils.logger import setup_logger
from onyx.utils.playwright_fetch import (
    CLOUDFLARE_MITIGATED_HEADER,
    RenderedPage,
    fetch_rendered_html,
    is_bot_challenge,
    looks_like_cloudflare_challenge,
)
from onyx.utils.url import (
    BodyReadError,
    BodyReadFailure,
    SSRFException,
    read_bounded_body,
    ssrf_safe_get,
)
from onyx.utils.web_content import (
    decode_html_bytes,
    extract_pdf_text,
    is_pdf_resource,
    title_from_pdf_metadata,
    title_from_url,
)

logger = setup_logger()

DEFAULT_READ_TIMEOUT_SECONDS = 15
DEFAULT_CONNECT_TIMEOUT_SECONDS = 5
DEFAULT_USER_AGENT = "OnyxWebCrawler/1.0 (+https://www.onyx.app)"
DEFAULT_MAX_PDF_SIZE_BYTES = OPEN_URL_MAX_PDF_SIZE_BYTES
DEFAULT_MAX_HTML_SIZE_BYTES = OPEN_URL_MAX_HTML_SIZE_BYTES
DEFAULT_MAX_WORKERS = 5


# Failure-reason strings surfaced to the LLM. Centralized so we don't drift
# wording across call sites and so the LLM sees consistent text to reason
# over (e.g. "don't bother retrying this URL").
class FailureReason:
    CLOUDFLARE_CHALLENGE = (
        "blocked by a Cloudflare bot challenge that the built-in crawler "
        "cannot solve — try a different URL or configure Firecrawl as the "
        "web content provider"
    )
    # Generic 403 with no Cloudflare evidence. Kept distinct from
    # CLOUDFLARE_CHALLENGE so we don't tell the LLM to "configure Firecrawl"
    # for what's actually an auth wall, expired presigned URL, private repo, etc.
    HTTP_403_BLOCKED = (
        "upstream returned HTTP 403 — the URL likely requires authentication "
        "or is otherwise restricted from the built-in crawler"
    )
    SSRF_BLOCKED = "blocked by SSRF protection (URL resolves to an internal address)"
    NETWORK_ERROR = "network error while fetching the URL"
    OVERSIZED_HTML = "HTML response exceeded the configured maximum size"
    OVERSIZED_PDF = "PDF response exceeded the configured maximum size"
    OVERSIZED_BODY = "response body exceeded the configured maximum size"
    BODY_TIMEOUT = "response body took too long to download"
    DECODE_ERROR = "could not decode the response body"
    EMPTY_OR_UNPARSEABLE = "response could not be parsed into readable text"

    @staticmethod
    def http_status(status_code: int) -> str:
        return f"upstream returned HTTP {status_code}"


def _failed_result(url: str, failure_reason: str | None = None) -> WebContent:
    return WebContent(
        title="",
        link=url,
        full_content="",
        published_date=None,
        scrape_successful=False,
        failure_reason=failure_reason,
    )


_BODY_READ_FAILURE_REASONS: dict[BodyReadFailure, str] = {
    BodyReadFailure.TOO_LARGE: FailureReason.OVERSIZED_BODY,
    BodyReadFailure.DEADLINE: FailureReason.BODY_TIMEOUT,
}


def _is_from_cloudflare(response: requests.Response) -> bool:
    """Did Cloudflare serve this response? True for ordinary pages and errors of
    a proxied site too, so this alone is no evidence of a challenge."""
    headers = response.headers
    return (
        "cf-ray" in headers
        or CLOUDFLARE_MITIGATED_HEADER in headers
        or headers.get("Server", "").lower().startswith("cloudflare")
    )


def _failure_reason_for_status(response: requests.Response, challenged: bool) -> str:
    """Pick the LLM-facing failure reason for a 4xx/5xx upstream response.

    A bare 403 is far more often an auth wall or an access-restricted resource.
    Labelling it "Cloudflare" sends the LLM and the admin chasing the wrong fix.
    """
    if not challenged:
        return FailureReason.http_status(response.status_code)
    if _is_from_cloudflare(response):
        return FailureReason.CLOUDFLARE_CHALLENGE
    return FailureReason.HTTP_403_BLOCKED


def _parse_html_to_web_content(url: str, html: str) -> WebContent:
    """Run cleanup on raw HTML and shape the result into a WebContent.

    Used by both the fast `requests` path and the Playwright fallback, so
    they emit identical-shape results.
    """
    try:
        parsed: ParsedHTML = web_html_cleanup(html)
        text_content = parsed.cleaned_text or ""
        title = parsed.title or ""
    except Exception as exc:
        logger.warning(
            "Onyx crawler failed to parse %s (%s)", url, exc.__class__.__name__
        )
        return _failed_result(url, FailureReason.EMPTY_OR_UNPARSEABLE)

    if not text_content.strip():
        return _failed_result(url, FailureReason.EMPTY_OR_UNPARSEABLE)

    return WebContent(
        title=title,
        link=url,
        full_content=text_content,
        published_date=None,
        scrape_successful=True,
    )


class OnyxWebCrawler(WebContentProvider):
    """
    Lightweight built-in crawler that fetches HTML directly and extracts readable text.
    Acts as the default content provider when no external crawler (e.g. Firecrawl) is
    configured.

    On a bot-challenge response (see `is_bot_challenge`), falls back to a
    one-shot headless-browser fetch via `playwright_fetch`. Controlled by the
    `OPEN_URL_PLAYWRIGHT_FALLBACK_ENABLED` flag.
    """

    def __init__(
        self,
        *,
        timeout_seconds: int = DEFAULT_READ_TIMEOUT_SECONDS,
        connect_timeout_seconds: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
        max_pdf_size_bytes: int | None = None,
        max_html_size_bytes: int | None = None,
        playwright_fallback_enabled: bool = OPEN_URL_PLAYWRIGHT_FALLBACK_ENABLED,
        validate_ssrf: bool | None = None,
        body_deadline_seconds: float | None = None,
    ) -> None:
        self._read_timeout_seconds = timeout_seconds
        self._connect_timeout_seconds = connect_timeout_seconds
        self._max_pdf_size_bytes = max_pdf_size_bytes
        self._max_html_size_bytes = max_html_size_bytes
        self._playwright_fallback_enabled = playwright_fallback_enabled
        self._body_deadline_seconds = (
            body_deadline_seconds
            if body_deadline_seconds is not None
            else OPEN_URL_BODY_DEADLINE_SECONDS
        )
        # Per-type caps are applied after sniffing; the read itself is always
        # bounded by the larger of them.
        self._max_body_bytes = max(
            max_pdf_size_bytes or DEFAULT_MAX_PDF_SIZE_BYTES,
            max_html_size_bytes or DEFAULT_MAX_HTML_SIZE_BYTES,
        )
        # None => resolve from the admin SSRF Protection setting per fetch (see
        # _should_validate_ssrf); a non-None caller value pins it.
        self._validate_ssrf_override = validate_ssrf
        self._headers = {
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }

    def _should_validate_ssrf(self) -> bool:
        """Whether to enforce SSRF validation for this fetch. Resolved per
        request (like the MCP transport guard) so an admin SSRF Protection
        change takes effect on an already-constructed crawler. Validated on
        every level except DISABLED; the open_url path keeps its loopback floor
        even when disabled (it is LLM-controlled)."""
        if self._validate_ssrf_override is not None:
            return self._validate_ssrf_override
        return not outbound_allow_private_network(
            get_security_settings().ssrf_protection_level
        )

    def contents(self, urls: Sequence[str]) -> list[WebContent]:
        if not urls:
            return []

        max_workers = min(DEFAULT_MAX_WORKERS, len(urls))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            return list(executor.map(self._fetch_url_safe, urls))

    def iter_contents(self, urls: Sequence[str]) -> Iterator[WebContent]:
        if not urls:
            return

        max_workers = min(DEFAULT_MAX_WORKERS, len(urls))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(self._fetch_url_safe, url) for url in urls]
            for future in as_completed(futures):
                yield future.result()

    def _fetch_url_safe(self, url: str) -> WebContent:
        """Wrapper that catches all exceptions so one bad URL doesn't kill the batch."""
        try:
            return self._fetch_url(url)
        except Exception as exc:
            logger.warning(
                "Onyx crawler unexpected error for %s (%s)",
                url,
                exc.__class__.__name__,
            )
            return _failed_result(url, FailureReason.NETWORK_ERROR)

    def _fetch_url(self, url: str) -> WebContent:
        try:
            response = ssrf_safe_get(
                url,
                headers=self._headers,
                timeout=(self._connect_timeout_seconds, self._read_timeout_seconds),
                allow_private_network=not self._should_validate_ssrf(),
                stream=True,
            )
        except SSRFException as exc:
            logger.error(
                "SSRF protection blocked request to %s (%s)",
                url,
                exc.__class__.__name__,
            )
            return _failed_result(url, FailureReason.SSRF_BLOCKED)
        except Exception as exc:
            logger.warning(
                "Onyx crawler failed to fetch %s (%s)",
                url,
                exc.__class__.__name__,
            )
            return _failed_result(url, FailureReason.NETWORK_ERROR)

        with response:
            return self._handle_response(url, response)

    def _handle_response(self, url: str, response: requests.Response) -> WebContent:
        if response.status_code >= 400:
            # Decide separately:
            #   - whether to attempt the Playwright fallback (broad, any 403
            #     is cheap insurance — some sites serve JS interstitials
            #     without CF-specific headers)
            #   - what failure reason to surface when nothing works (strict;
            #     only claim "Cloudflare" for a challenge with CF evidence,
            #     either headers or a CF body returned by the render. A bare
            #     403 from e.g. a private GitHub repo or expired presigned
            #     S3 URL gets the generic-403 reason instead).
            challenged = is_bot_challenge(
                response.status_code, response.headers.get(CLOUDFLARE_MITIGATED_HEADER)
            )

            if challenged and self._playwright_fallback_enabled:
                logger.info(
                    "Onyx crawler got %s for %s; retrying via Playwright",
                    response.status_code,
                    url,
                )
                fallback = self._fetch_via_playwright(url)
                if fallback is not None:
                    # Either a successful render OR a definitive CF-challenge
                    # signal from the rendered body itself. Either way the
                    # fallback's own result is the truth.
                    return fallback

            logger.warning("Onyx crawler received %s for %s", response.status_code, url)
            return _failed_result(url, _failure_reason_for_status(response, challenged))

        content_type = response.headers.get("Content-Type", "")
        try:
            content = read_bounded_body(
                response,
                max_bytes=self._max_body_bytes,
                deadline_seconds=self._body_deadline_seconds,
            ).content
        except BodyReadError as exc:
            logger.warning("Onyx crawler rejected body of %s: %s", url, exc)
            return _failed_result(url, _BODY_READ_FAILURE_REASONS[exc.failure])
        except (requests.RequestException, urllib3.exceptions.HTTPError) as exc:
            logger.warning(
                "Onyx crawler failed to read %s (%s)", url, exc.__class__.__name__
            )
            return _failed_result(url, FailureReason.NETWORK_ERROR)

        content_sniff = content[:1024] if content else None
        if is_pdf_resource(url, content_type, content_sniff):
            return self._handle_pdf_response(url, content)

        if (
            self._max_html_size_bytes is not None
            and len(content) > self._max_html_size_bytes
        ):
            logger.warning(
                "HTML content too large (%d bytes) for %s, max is %d",
                len(content),
                url,
                self._max_html_size_bytes,
            )
            return _failed_result(url, FailureReason.OVERSIZED_HTML)

        try:
            decoded_html = decode_html_bytes(
                content,
                content_type=content_type,
                fallback_encoding=response.apparent_encoding or response.encoding,
            )
        except Exception as exc:
            logger.warning(
                "Onyx crawler failed to decode %s (%s)", url, exc.__class__.__name__
            )
            return _failed_result(url, FailureReason.DECODE_ERROR)

        return _parse_html_to_web_content(url, decoded_html)

    def _handle_pdf_response(self, url: str, content: bytes) -> WebContent:
        if (
            self._max_pdf_size_bytes is not None
            and len(content) > self._max_pdf_size_bytes
        ):
            logger.warning(
                "PDF content too large (%d bytes) for %s, max is %d",
                len(content),
                url,
                self._max_pdf_size_bytes,
            )
            return _failed_result(url, FailureReason.OVERSIZED_PDF)
        text_content, metadata = extract_pdf_text(content)
        title = title_from_pdf_metadata(metadata) or title_from_url(url)
        if not text_content.strip():
            return _failed_result(url, FailureReason.EMPTY_OR_UNPARSEABLE)
        return WebContent(
            title=title,
            link=url,
            full_content=text_content,
            published_date=None,
            scrape_successful=True,
        )

    def _fetch_via_playwright(self, url: str) -> WebContent | None:
        """Try a one-shot headless render.

        Returns:
            - Successful `WebContent` on success.
            - Failed `WebContent` with `failure_reason=CLOUDFLARE_CHALLENGE`
              when the render came back as the CF challenge interstitial
              itself (a definitive signal we can pass up regardless of what
              headers the original response carried).
            - `None` when the fallback gave us no new information (Chromium
              failed to launch, navigation hard-errored, content oversized,
              or rendered HTML didn't parse to anything). Caller should fall
              back to its own status-based failure reason.
        """
        rendered: RenderedPage | None = fetch_rendered_html(
            url, allow_private_network=not self._should_validate_ssrf()
        )
        if rendered is None:
            return None

        if (
            self._max_html_size_bytes is not None
            and len(rendered.html) > self._max_html_size_bytes
        ):
            logger.warning(
                "Rendered HTML too large (%d chars) for %s, max is %d",
                len(rendered.html),
                url,
                self._max_html_size_bytes,
            )
            return None

        # If the render came back as a CF challenge interstitial, surface
        # that as a definitive CF failure (parsing it would just leak
        # "Just a moment..." text to the LLM). This is the one case where
        # Playwright actually adds information vs. the original 4xx.
        if looks_like_cloudflare_challenge(rendered.html):
            logger.info(
                "Playwright fallback rendered the Cloudflare challenge page "
                "itself for %s; treating as Cloudflare failure",
                url,
            )
            return _failed_result(url, FailureReason.CLOUDFLARE_CHALLENGE)

        result = _parse_html_to_web_content(url, rendered.html)
        if not result.scrape_successful:
            return None
        logger.info("Playwright fallback succeeded for %s", url)
        return result
