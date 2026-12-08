import ipaddress
import random
import socket
import time
from typing import Any, cast
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import BrowserContext, Playwright, TimeoutError
from playwright.sync_api import Error as PlaywrightError
from pydantic import TypeAdapter
from typing_extensions import override
from urllib3.exceptions import MaxRetryError

from onyx.configs.app_configs import INDEX_BATCH_SIZE, REQUEST_TIMEOUT_SECONDS
from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    UnexpectedValidationError,
)
from onyx.connectors.interfaces import (
    GenerateDocumentsOutput,
    GenerateSlimDocumentOutput,
    LoadConnector,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.models import Document, HierarchyNode, SlimDocument, TextSection
from onyx.connectors.web.config import (
    RECURSIVE_MODE_PLAYGROUND_MESSAGE,
    SITEMAP_PAGE_LIMIT,
    UPLOAD_MODE_REMOVED_MESSAGE,
    WEB_CONNECTOR_VALID_SETTINGS,
    UrlRewriteRule,
    is_recursive_crawl_refused,
    sitemap_too_large_message,
)
from onyx.file_processing.html_utils import web_html_cleanup
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.server.security.models import SSRFProtectionLevel, connector_ssrf_enforced
from onyx.server.security.store import get_security_settings
from onyx.utils.logger import setup_logger
from onyx.utils.os_reaper import reap_zombie_children

# Re-exported for backwards compatibility with existing tests/callers that
# patch these names on `onyx.connectors.web.connector`.
from onyx.utils.playwright_fetch import (
    DEFAULT_HEADERS,
    DEFAULT_USER_AGENT,  # noqa: F401
    get_connector_oauth_header,
    install_ssrf_guard,
    read_bounded_page_html,
    start_playwright,
)
from onyx.utils.sitemap import list_pages_for_site
from onyx.utils.url import HostnameResolutionError, ssrf_safe_get
from onyx.utils.web_content import extract_pdf_text, is_pdf_resource

logger = setup_logger()


_URL_REWRITES_ADAPTER = TypeAdapter(list[UrlRewriteRule])


def _parse_url_rewrites(
    raw_rewrites: list[UrlRewriteRule],
) -> dict[str, str]:
    """Collapse rewrite rules into a {source_prefix: target_prefix} dict.

    Rules with an empty source or target (e.g. blank rows from the admin form)
    are dropped; an empty source would otherwise match every URL.
    """
    rewrites: dict[str, str] = {}
    for rule in raw_rewrites:
        source, target = rule.source.strip(), rule.target.strip()
        if source and target:
            rewrites[source] = target
    return rewrites


def _rewrite_url(url: str, rewrites: dict[str, str]) -> str:
    """Apply URL prefix rewrites. First matching prefix wins."""
    for src_prefix, dst_prefix in rewrites.items():
        if url.startswith(src_prefix):
            return url.replace(src_prefix, dst_prefix, 1)
    return url


class ScrapeSessionContext:
    """Session level context for scraping"""

    def __init__(
        self,
        base_url: str,
        to_visit: list[str],
        url_rewrites: dict[str, str] | None = None,
    ):
        self.base_url = base_url
        self.to_visit = to_visit
        self.url_rewrites = url_rewrites or {}
        self.visited_links: set[str] = set()
        # Ids already emitted this run. Rewrite rules can map two fetched URLs
        # onto the same storage id; only the first one wins (a duplicate id
        # would overwrite the earlier document in the index).
        self.emitted_doc_ids: set[str] = set()
        self.content_hashes: set[int] = set()

        self.at_least_one_doc: bool = False
        self.last_error: str | None = None
        self.needs_retry: bool = False

        self.playwright: Playwright | None = None
        self.playwright_context: BrowserContext | None = None
        self.authorization_header: str | None = None

    def initialize(self) -> None:
        self.stop()
        self.authorization_header = get_connector_oauth_header()
        self.playwright, self.playwright_context = start_playwright()

    def stop(self) -> None:
        if self.playwright_context:
            self.playwright_context.close()
            self.playwright_context = None

        if self.playwright:
            self.playwright.stop()
            self.playwright = None

        # Teardown orphans Chromium helpers onto the docfetching subreaper;
        # drain them now instead of letting zombies pile up until the run ends
        reap_zombie_children()


def _is_download_error(e: Exception) -> bool:
    """page.goto() on a file link (ZIP, DOCX, ...) fails this way, every time."""
    return isinstance(e, PlaywrightError) and "Download is starting" in str(e)


def _is_temporary_status(status: int) -> bool:
    return status in (408, 429) or status >= 500


def _is_temporary_fetch_error(e: Exception) -> bool:
    """True when the page can still exist, so a crawl must not report it as gone."""
    if isinstance(e, PlaywrightError):
        # These fail the same way every time: a download link, a redirect loop,
        # and a page that the guard blocks (its address or its size).
        permanent = ("ERR_TOO_MANY_REDIRECTS", "ERR_BLOCKED_BY_CLIENT")
        return not (_is_download_error(e) or any(code in str(e) for code in permanent))
    return isinstance(
        e,
        (
            ConnectionError,
            HostnameResolutionError,
            requests.ConnectionError,
            requests.Timeout,
        ),
    )


class ScrapeResult:
    doc: Document | None = None
    retry: bool = False
    temporary_failure: bool = False


WEB_CONNECTOR_MAX_SCROLL_ATTEMPTS = 20
# Threshold for determining when to replace vs append iframe content
IFRAME_TEXT_LENGTH_THRESHOLD = 700
# Message indicating JavaScript is disabled, which often appears when scraping fails
JAVASCRIPT_DISABLED_MESSAGE = "You have JavaScript disabled in your browser"
# Grace period after page navigation to allow bot-detection challenges
# and SPA content rendering to complete
PAGE_RENDER_TIMEOUT_MS = 5000


def protected_url_check(url: str) -> None:
    """Couple considerations:
    - DNS mapping changes over time so we don't want to cache the results
    - Fetching this is assumed to be relatively fast compared to other bottlenecks like reading
      the page or embedding the contents
    - To be extra safe, all IPs associated with the URL must be global
    - This is to prevent misuse and not explicit attacks
    """
    # The web connector is only guarded at the most restrictive SSRF level; at
    # VALIDATE_LLM / DISABLED admin-configured connectors may reach private IPs.
    if not connector_ssrf_enforced(get_security_settings().ssrf_protection_level):
        return

    parse = urlparse(url)
    if parse.scheme != "http" and parse.scheme != "https":
        raise ValueError("URL must be of scheme https?://")

    if not parse.hostname:
        raise ValueError("URL must include a hostname")

    try:
        # This may give a large list of IP addresses for domains with extensive DNS configurations
        # such as large distributed systems of CDNs
        info = socket.getaddrinfo(parse.hostname, None)
    except socket.gaierror as e:
        raise ConnectionError(f"DNS resolution failed for {parse.hostname}: {e}")

    for address in info:
        ip = address[4][0]
        if not ipaddress.ip_address(ip).is_global:
            raise ValueError(
                f"Non-global IP address detected: {ip}, skipping page {url}. "
                f"The Web Connector is not allowed to read loopback, link-local, or private ranges"
            )


class WebPageHTTPError(Exception):
    """An HTTP error status from the connectivity probe."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


def check_internet_connection(url: str) -> None:
    # SSRF guard on the fetch primitive itself, so no call site can reach an
    # internal target. No-op unless SSRF protection is at its strictest level.
    protected_url_check(url)

    try:
        # Use a more realistic browser-like request
        session = requests.Session()
        session.headers.update(DEFAULT_HEADERS)

        response = session.get(url, timeout=5, allow_redirects=True)

        response.raise_for_status()
    except requests.exceptions.HTTPError as e:
        # Extract status code from the response, defaulting to -1 if response is None
        status_code = e.response.status_code if e.response is not None else -1

        # For 403 errors, we do have internet connection, but the request is blocked by the server
        # this is usually due to bot detection. Future calls (via Playwright) will usually get
        # around this.
        if status_code == 403:
            logger.warning(
                "Received 403 Forbidden for %s, will retry with browser automation", url
            )
            return

        error_msg = {
            400: "Bad Request",
            401: "Unauthorized",
            403: "Forbidden",
            404: "Not Found",
            500: "Internal Server Error",
            502: "Bad Gateway",
            503: "Service Unavailable",
            504: "Gateway Timeout",
        }.get(status_code, "HTTP Error")
        raise WebPageHTTPError(
            f"{error_msg} ({status_code}) for {url} - {e}", status_code
        ) from e
    except requests.exceptions.SSLError as e:
        cause = (
            e.args[0].reason
            if isinstance(e.args, tuple) and isinstance(e.args[0], MaxRetryError)
            else e.args
        )
        raise Exception(f"SSL error {str(cause)}")
    except (requests.RequestException, ValueError) as e:
        raise Exception(f"Unable to reach {url} - check your internet connection: {e}")


def is_valid_url(url: str) -> bool:
    try:
        result = urlparse(url)
        return all([result.scheme, result.netloc])
    except ValueError:
        return False


def _same_site(base_url: str, candidate_url: str) -> bool:
    base, candidate = urlparse(base_url), urlparse(candidate_url)
    base_netloc = base.netloc.lower().removeprefix("www.")
    candidate_netloc = candidate.netloc.lower().removeprefix("www.")
    if base_netloc != candidate_netloc:
        return False

    base_path = (base.path or "/").rstrip("/")
    if base_path in ("", "/"):
        return True

    candidate_path = candidate.path or "/"
    if candidate_path == base_path:
        return True

    boundary = f"{base_path}/"
    return candidate_path.startswith(boundary)


def get_internal_links(
    base_url: str, url: str, soup: BeautifulSoup, should_ignore_pound: bool = True
) -> set[str]:
    internal_links = set()
    for link in cast(list[dict[str, Any]], soup.find_all("a")):
        href = cast(str | None, link.get("href"))
        if not href:
            continue

        # Account for malformed backslashes in URLs
        href = href.replace("\\", "/")

        # "#!" indicates the page is using a hashbang URL, which is a client-side routing technique
        if should_ignore_pound and "#" in href and "#!" not in href:
            href = href.split("#")[0]

        if not is_valid_url(href):
            # Relative path handling
            href = urljoin(url, href)

        if _same_site(base_url, href):
            internal_links.add(href)
    return internal_links


def extract_urls_from_sitemap(sitemap_url: str) -> list[str]:
    # SSRF guard. This fetch runs in __init__, before validation, so the check
    # must live here. Placed before the try so it surfaces as the SSRF error
    # rather than a wrapped sitemap-parse failure.
    protected_url_check(sitemap_url)
    level = get_security_settings().ssrf_protection_level
    allow_private_network = not connector_ssrf_enforced(level)
    allow_loopback = level == SSRFProtectionLevel.DISABLED

    # Note: brotli compression is handled automatically by the requests library
    # as long as the brotli package is installed in the venv.
    try:
        response = ssrf_safe_get(
            sitemap_url,
            headers=DEFAULT_HEADERS,
            timeout=REQUEST_TIMEOUT_SECONDS,
            allow_private_network=allow_private_network,
            block_loopback_and_link_local=not allow_loopback,
            block_link_local_only=True,
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.content, "html.parser")
        urls = [
            _ensure_absolute_url(sitemap_url, loc_tag.text)
            for loc_tag in soup.find_all("loc")
        ]

        if len(urls) == 0 and len(soup.find_all("urlset")) == 0:
            # the given url doesn't look like a sitemap, let's try to find one
            urls = list_pages_for_site(
                sitemap_url, allow_private_network, allow_loopback
            )

        if len(urls) == 0:
            raise ValueError(
                f"No URLs found in sitemap {sitemap_url}. Try using the 'single' or 'recursive' scraping options instead."
            )

        return urls
    except requests.RequestException as e:
        raise RuntimeError(f"Failed to fetch sitemap from {sitemap_url}: {e}")
    except ValueError as e:
        raise RuntimeError(f"Error processing sitemap {sitemap_url}: {e}")
    except Exception as e:
        raise RuntimeError(
            f"Unexpected error while processing sitemap {sitemap_url}: {e}"
        )


def _ensure_absolute_url(source_url: str, maybe_relative_url: str) -> str:
    if not urlparse(maybe_relative_url).netloc:
        return urljoin(source_url, maybe_relative_url)
    return maybe_relative_url


def _ensure_valid_url(url: str) -> str:
    if "://" not in url:
        return "https://" + url
    return url


def _handle_cookies(context: BrowserContext, url: str) -> None:
    """Handle cookies for the given URL to help with bot detection"""
    try:
        # Parse the URL to get the domain
        parsed_url = urlparse(url)
        domain = parsed_url.netloc

        # Add some common cookies that might help with bot detection
        cookies: list[dict[str, str]] = [
            {
                "name": "cookieconsent",
                "value": "accepted",
                "domain": domain,
                "path": "/",
            },
            {
                "name": "consent",
                "value": "true",
                "domain": domain,
                "path": "/",
            },
            {
                "name": "session",
                "value": "random_session_id",
                "domain": domain,
                "path": "/",
            },
        ]

        # Add cookies to the context
        for cookie in cookies:
            try:
                context.add_cookies([cookie])  # ty: ignore[invalid-argument-type]
            except Exception as e:
                logger.debug(
                    "Failed to add cookie %s for %s: %s", cookie["name"], domain, e
                )
    except Exception:
        logger.exception(
            "Unexpected error while handling cookies for Web Connector with URL %s", url
        )


class WebConnector(LoadConnector, SlimConnector):
    MAX_RETRIES = 3

    def __init__(
        self,
        base_url: str,  # Can't change this without disrupting existing users
        web_connector_type: str = WEB_CONNECTOR_VALID_SETTINGS.RECURSIVE.value,
        mintlify_cleanup: bool = True,  # Mostly ok to apply to other websites as well
        batch_size: int = INDEX_BATCH_SIZE,
        scroll_before_scraping: bool = False,
        url_rewrites: list[UrlRewriteRule] | None = None,
        **kwargs: Any,  # noqa: ARG002
    ) -> None:
        self.mintlify_cleanup = mintlify_cleanup
        self.batch_size = batch_size
        self.recursive = False
        self.scroll_before_scraping = scroll_before_scraping
        self.web_connector_type = web_connector_type
        if web_connector_type == WEB_CONNECTOR_VALID_SETTINGS.UPLOAD:
            raise ConnectorValidationError(UPLOAD_MODE_REMOVED_MESSAGE)
        if is_recursive_crawl_refused(web_connector_type):
            raise ConnectorValidationError(RECURSIVE_MODE_PLAYGROUND_MESSAGE)
        self.authorization_url: str = _ensure_valid_url(base_url)
        # Config arrives as raw JSON (list[dict]); validate into rule models.
        rules = _URL_REWRITES_ADAPTER.validate_python(url_rewrites or [])
        self.url_rewrites = _parse_url_rewrites(rules)
        if web_connector_type == WEB_CONNECTOR_VALID_SETTINGS.RECURSIVE.value:
            self.recursive = True
            self.to_visit_list = [_ensure_valid_url(base_url)]
            return

        elif web_connector_type == WEB_CONNECTOR_VALID_SETTINGS.SINGLE.value:
            self.to_visit_list = [_ensure_valid_url(base_url)]

        elif web_connector_type == WEB_CONNECTOR_VALID_SETTINGS.SITEMAP:
            self.to_visit_list = extract_urls_from_sitemap(_ensure_valid_url(base_url))
            pages = len(set(self.to_visit_list))
            if SITEMAP_PAGE_LIMIT is not None and pages > SITEMAP_PAGE_LIMIT:
                raise ConnectorValidationError(
                    sitemap_too_large_message(pages, SITEMAP_PAGE_LIMIT)
                )

        else:
            raise ValueError(
                "Invalid Web Connector Config, must choose a valid type between: "
            )

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        if credentials:
            logger.warning("Unexpected credentials provided for Web Connector")
        return None

    def _do_scrape(
        self,
        index: int,
        initial_url: str,
        session_ctx: ScrapeSessionContext,
        slim: bool = False,
    ) -> ScrapeResult:
        """Returns a ScrapeResult object with a doc and retry flag.

        When slim=True, skips scroll, PDF content download, and content extraction.
        The bot-detection render wait (5s) fires on CF/403 responses regardless of slim.
        networkidle is always awaited so JS-rendered links are discovered correctly.
        """

        if session_ctx.playwright is None:
            raise RuntimeError("scrape_context.playwright is None")

        if session_ctx.playwright_context is None:
            raise RuntimeError("scrape_context.playwright_context is None")

        result = ScrapeResult()

        # The URL used for the stored document (id, link, semantic id). Fetching
        # still uses initial_url; only what gets persisted is rewritten. Slim
        # docs must use the same rewritten id or pruning would delete the docs.
        # Recomputed after redirect resolution below so redirected pages persist
        # under their canonical (final) URL.
        storage_url = _rewrite_url(initial_url, session_ctx.url_rewrites)

        # Handle cookies for the URL
        _handle_cookies(session_ctx.playwright_context, initial_url)

        level = get_security_settings().ssrf_protection_level
        with ssrf_safe_get(
            initial_url,
            headers=DEFAULT_HEADERS,
            timeout=REQUEST_TIMEOUT_SECONDS,
            allow_private_network=not connector_ssrf_enforced(level),
            block_loopback_and_link_local=level != SSRFProtectionLevel.DISABLED,
            block_link_local_only=True,
            stream=True,
        ) as response:
            is_pdf = is_pdf_resource(initial_url, response.headers.get("content-type"))
            if is_pdf:
                if slim:
                    result.doc = Document(
                        id=storage_url,
                        sections=[],
                        source=DocumentSource.WEB,
                        semantic_identifier=storage_url,
                        metadata={},
                    )
                    return result
                page_text, metadata = extract_pdf_text(response.content)
                # Last-Modified may change without content changes; leave doc_updated_at unset.
                result.doc = Document(
                    id=storage_url,
                    sections=[TextSection(link=storage_url, text=page_text)],
                    source=DocumentSource.WEB,
                    semantic_identifier=storage_url.rstrip("/").split("/")[-1]
                    or storage_url,
                    metadata=metadata,
                )
                return result

        page = session_ctx.playwright_context.new_page()
        unresolved_urls: list[str] = []
        install_ssrf_guard(
            page,
            allow_private_network=not connector_ssrf_enforced(level),
            allow_loopback=level == SSRFProtectionLevel.DISABLED,
            authorization_header=session_ctx.authorization_header,
            authorization_url=self.authorization_url,
            on_unresolved_host=unresolved_urls.append,
        )
        try:
            # Use "commit" instead of "domcontentloaded" to avoid hanging on bot-detection pages
            # that may never fire domcontentloaded. "commit" waits only for navigation to be
            # committed (response received), then we add a short wait for initial rendering.
            try:
                page_response = page.goto(
                    initial_url,
                    timeout=30000,  # 30 seconds
                    wait_until="commit",  # Wait for navigation to commit
                )
            except PlaywrightError as e:
                # The guard fails a lookup error as it fails a blocked page.
                if unresolved_urls:
                    raise HostnameResolutionError(
                        f"Could not resolve {unresolved_urls[-1]}"
                    ) from e
                raise

            # Bot-detection JS challenges (CloudFlare, Imperva, etc.) need a moment
            # to start network activity after commit before networkidle is meaningful.
            # We detect this via the cf-ray header (CloudFlare) or a 403 response,
            # which is the common entry point for JS-challenge-based bot detection.
            is_bot_challenge = page_response is not None and (
                page_response.header_value("cf-ray") is not None
                or page_response.status == 403
            )
            if is_bot_challenge:
                page.wait_for_timeout(PAGE_RENDER_TIMEOUT_MS)

            # Wait for network activity to settle (handles SPAs, CF challenges, etc.)
            try:
                page.wait_for_load_state("networkidle", timeout=PAGE_RENDER_TIMEOUT_MS)
            except TimeoutError:
                pass

            final_url = page.url
            redirected = final_url != initial_url
            if redirected:
                protected_url_check(final_url)
                initial_url = final_url
                storage_url = _rewrite_url(initial_url, session_ctx.url_rewrites)
                if initial_url in session_ctx.visited_links:
                    logger.info(
                        "%s: %s redirected to %s - already indexed",
                        index,
                        initial_url,
                        final_url,
                    )
                    page.close()
                    return result

                logger.info("%s: %s redirected to %s", index, initial_url, final_url)

            # If we got here, the request was successful
            if not slim and self.scroll_before_scraping:
                try:
                    # document.body can be null for non-HTML responses,
                    # transient frame-nav states, or pages rendered without
                    # a body (e.g. pure XML, some SPAs mid-navigation). That
                    # surfaces as "Page.evaluate: TypeError: Cannot read
                    # properties of null (reading 'scrollHeight')"
                    # (ONYX-BACKEND-H6G5). Skip auto-scroll in that case and
                    # fall back to whatever content the initial load gave us.
                    scroll_attempts = 0
                    previous_height = page.evaluate("document.body.scrollHeight")
                    while scroll_attempts < WEB_CONNECTOR_MAX_SCROLL_ATTEMPTS:
                        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                        # Wait for content to load, but catch timeout if page never reaches networkidle
                        # (e.g., CloudFlare protection keeps making requests)
                        try:
                            page.wait_for_load_state(
                                "networkidle", timeout=PAGE_RENDER_TIMEOUT_MS
                            )
                        except TimeoutError:
                            # If networkidle times out, just give it a moment for content to render
                            time.sleep(1)
                        time.sleep(0.5)  # let javascript run

                        new_height = page.evaluate("document.body.scrollHeight")
                        if new_height == previous_height:
                            break  # Stop scrolling when no more content is loaded
                        previous_height = new_height
                        scroll_attempts += 1
                except Exception as scroll_err:
                    logger.warning(
                        "%s: auto-scroll skipped for %s: %s",
                        index,
                        initial_url,
                        scroll_err,
                    )

            content = read_bounded_page_html(page)
            if content is None:
                raise ValueError("Rendered document exceeds the size limit")
            soup = BeautifulSoup(content, "html.parser")

            if self.recursive:
                internal_links = get_internal_links(
                    session_ctx.base_url, initial_url, soup
                )
                for link in internal_links:
                    if link not in session_ctx.visited_links:
                        session_ctx.to_visit.append(link)

            if page_response and str(page_response.status)[0] in ("4", "5"):
                session_ctx.last_error = f"Skipped indexing {initial_url} due to HTTP {page_response.status} response"
                logger.info(session_ctx.last_error)
                result.retry = True
                result.temporary_failure = _is_temporary_status(page_response.status)
                return result

            # Only after a good read: a retry that finds its own target here
            # would take the page as already read.
            if redirected:
                session_ctx.visited_links.add(initial_url)

            if slim:
                result.doc = Document(
                    id=storage_url,
                    sections=[],
                    source=DocumentSource.WEB,
                    semantic_identifier=storage_url,
                    metadata={},
                )
                return result

            # after this point, we don't need the caller to retry
            parsed_html = web_html_cleanup(soup, self.mintlify_cleanup)

            """For websites containing iframes that need to be scraped,
            the code below can extract text from within these iframes.
            """
            logger.debug(
                "%s: Length of cleaned text %s", index, len(parsed_html.cleaned_text)
            )
            if JAVASCRIPT_DISABLED_MESSAGE in parsed_html.cleaned_text:
                iframe_count = page.frame_locator("iframe").locator("html").count()
                if iframe_count > 0:
                    iframe_texts = (
                        page.frame_locator("iframe").locator("html").all_inner_texts()
                    )
                    document_text = "\n".join(iframe_texts)
                    """ 700 is the threshold value for the length of the text extracted
                    from the iframe based on the issue faced """
                    if len(parsed_html.cleaned_text) < IFRAME_TEXT_LENGTH_THRESHOLD:
                        parsed_html.cleaned_text = document_text
                    else:
                        parsed_html.cleaned_text += "\n" + document_text

            # Sometimes pages with #! will serve duplicate content
            # There are also just other ways this can happen
            hashed_text = hash((parsed_html.title, parsed_html.cleaned_text))
            if hashed_text in session_ctx.content_hashes:
                logger.info(
                    "%s: Skipping duplicate title + content for %s", index, initial_url
                )
                return result

            session_ctx.content_hashes.add(hashed_text)

            # doc_updated_at is intentionally left unset — see the comment in the PDF
            # branch above. The HTTP Last-Modified header is an unreliable change
            # signal for web content, so we rely on the content hash for dedup.
            result.doc = Document(
                id=storage_url,
                sections=[TextSection(link=storage_url, text=parsed_html.cleaned_text)],
                source=DocumentSource.WEB,
                semantic_identifier=parsed_html.title or storage_url,
                metadata={},
            )
        finally:
            page.close()

        return result

    def load_from_state(self, slim: bool = False) -> GenerateDocumentsOutput:
        """Traverses through all pages found on the website and converts them into
        documents.

        When slim=True, yields SlimDocument objects (URL id only, no content).
        Playwright is used in all modes — slim skips content extraction only.

        A slim crawl raises at the end if a page failed with a temporary error.
        Pruning deletes every page that the crawl does not list.
        """

        if not self.to_visit_list:
            raise ValueError("No URLs to visit")

        base_url = self.to_visit_list[0]  # For the recursive case
        check_internet_connection(base_url)  # make sure we can connect to the base url

        session_ctx = ScrapeSessionContext(
            base_url, self.to_visit_list, self.url_rewrites
        )
        session_ctx.initialize()

        batch: list[Document | SlimDocument | HierarchyNode] = []
        unread_urls: list[str] = []

        while session_ctx.to_visit:
            initial_url = session_ctx.to_visit.pop()
            if initial_url in session_ctx.visited_links:
                continue
            session_ctx.visited_links.add(initial_url)

            try:
                protected_url_check(initial_url)
            except Exception as e:
                session_ctx.last_error = f"Invalid URL {initial_url} due to {e}"
                logger.warning(session_ctx.last_error)
                if _is_temporary_fetch_error(e):
                    unread_urls.append(initial_url)
                continue

            index = len(session_ctx.visited_links)
            logger.info(
                "%s: %s %s", index, "Slim-visiting" if slim else "Visiting", initial_url
            )

            # Add retry mechanism with exponential backoff
            retry_count = 0
            unread = False

            while retry_count < self.MAX_RETRIES:
                if retry_count > 0:
                    # Add a random delay between retries (exponential backoff)
                    delay = min(2**retry_count + random.uniform(0, 1), 10)
                    logger.info(
                        "Retry %s/%s for %s after %ss delay",
                        retry_count,
                        self.MAX_RETRIES,
                        initial_url,
                        format(delay, ".2f"),
                    )
                    time.sleep(delay)

                try:
                    result = self._do_scrape(index, initial_url, session_ctx, slim=slim)
                    unread = result.temporary_failure
                    if result.retry:
                        continue

                    if result.doc:
                        if result.doc.id in session_ctx.emitted_doc_ids:
                            logger.warning(
                                "Skipping %s: rewritten document id %s was "
                                "already emitted by another URL this run",
                                initial_url,
                                result.doc.id,
                            )
                            # Skip-and-move-on, not a transient failure: don't
                            # burn the remaining retries re-scraping this URL.
                            break
                        session_ctx.emitted_doc_ids.add(result.doc.id)
                        batch.append(
                            SlimDocument(id=result.doc.id) if slim else result.doc
                        )
                except Exception as e:
                    unread = _is_temporary_fetch_error(e)
                    if _is_download_error(e):
                        # A download link, not a page: deterministic, so neither
                        # retry nor relaunch the browser (the context is fine)
                        session_ctx.last_error = (
                            f"Skipped '{initial_url}': not a renderable page"
                        )
                        logger.warning(session_ctx.last_error)
                        break
                    session_ctx.last_error = f"Failed to fetch '{initial_url}': {e}"
                    logger.exception(session_ctx.last_error)
                    session_ctx.initialize()
                    continue
                finally:
                    retry_count += 1

                break  # success / don't retry

            if unread:
                unread_urls.append(initial_url)

            if len(batch) >= self.batch_size:
                session_ctx.initialize()
                session_ctx.at_least_one_doc = True
                yield batch  # ty: ignore[invalid-yield]
                batch = []

        if batch:
            session_ctx.stop()
            session_ctx.at_least_one_doc = True
            yield batch  # ty: ignore[invalid-yield]

        if slim and unread_urls:
            session_ctx.stop()
            raise RuntimeError(
                f"The crawl is incomplete: {len(unread_urls)} page(s) failed with "
                f"a temporary error, for example {unread_urls[0]}"
            )

        if not session_ctx.at_least_one_doc:
            if session_ctx.last_error:
                raise RuntimeError(session_ctx.last_error)
            raise RuntimeError("No valid pages found.")

        session_ctx.stop()

    @override
    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        """Yields SlimDocuments for all pages reachable from the configured URLs.

        Uses the same Playwright crawl as full indexing but skips content extraction,
        scroll, and PDF downloads. The 5s render wait fires only on bot-detection
        responses (CloudFlare cf-ray header or HTTP 403).
        The start/end parameters are ignored — WEB connector has no incremental path.
        """
        yield from self.load_from_state(slim=True)  # ty: ignore[invalid-yield]

    def validate_connector_settings(self) -> None:
        # Make sure we have at least one valid URL to check
        if not self.to_visit_list:
            raise ConnectorValidationError(
                "No URL configured. Please provide at least one valid URL."
            )

        # We'll just test the first URL for connectivity and correctness
        test_url = self.to_visit_list[0]

        # SSRF check runs for every connector type so an internal target is
        # rejected at creation rather than at index time.
        try:
            protected_url_check(test_url)
        except ValueError as e:
            raise ConnectorValidationError(
                f"Protected URL check failed for '{test_url}': {e}"
            )
        except ConnectionError as e:
            # Typically DNS or other network issues
            raise ConnectorValidationError(str(e))

        # Recursive/sitemap defer page fetches to index time; skip the connectivity
        # probe for them (the SSRF check above still ran).
        if (
            self.web_connector_type == WEB_CONNECTOR_VALID_SETTINGS.SITEMAP.value
            or self.web_connector_type == WEB_CONNECTOR_VALID_SETTINGS.RECURSIVE.value
        ):
            return None

        # Make a quick request to see if we get a valid response. This re-runs the
        # SSRF check internally (intentional, cheap defense-in-depth). Classify by
        # status code, not message text: the message holds the URL, whose digits
        # can look like a status code (e.g. port 33403).
        try:
            check_internet_connection(test_url)
        except WebPageHTTPError as e:
            if e.status_code == 401:
                raise CredentialExpiredError(
                    f"Unauthorized access to '{test_url}': {e}"
                ) from e
            if e.status_code == 404:
                raise ConnectorValidationError(
                    f"Page not found for '{test_url}': {e}"
                ) from e
            # Could be a 5xx or another error, treat as unexpected
            raise UnexpectedValidationError(
                f"Unexpected error validating '{test_url}': {e}"
            ) from e
        except Exception as e:
            err_str = str(e)
            if "Max retries exceeded" in err_str and "NameResolutionError" in err_str:
                raise ConnectorValidationError(
                    f"Unable to resolve hostname for '{test_url}'. Please check the URL and your internet connection."
                ) from e
            raise UnexpectedValidationError(
                f"Unexpected error validating '{test_url}': {e}"
            ) from e


if __name__ == "__main__":
    connector = WebConnector("https://docs.onyx.app/")
    document_batches = connector.load_from_state()
    print(next(document_batches))
