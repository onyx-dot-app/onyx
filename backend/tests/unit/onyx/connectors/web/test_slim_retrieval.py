"""Unit tests for WebConnector.retrieve_all_slim_docs (slim pruning path)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from onyx.connectors.models import SlimDocument
from onyx.connectors.web.config import WEB_CONNECTOR_VALID_SETTINGS
from onyx.connectors.web.connector import WebConnector

BASE_URL = "http://example.com"


@pytest.fixture(autouse=True)
def _skip_web_connector_ssrf_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests crawl example.com and don't exercise SSRF. The default SSRF
    level is VALIDATE_ALL, at which the web connector does a real DNS lookup per
    fetch; neutralize the gate so the tests stay hermetic (no network)."""
    monkeypatch.setattr(
        "onyx.connectors.web.connector.protected_url_check", lambda _url: None
    )


SINGLE_PAGE_HTML = (
    "<html><body><p>Content that should not appear in slim output</p></body></html>"
)

RECURSIVE_ROOT_HTML = """
<html><body>
  <a href="/page2">Page 2</a>
  <a href="/page3">Page 3</a>
</body></html>
"""

PAGE2_HTML = "<html><body><p>page 2</p></body></html>"
PAGE3_HTML = "<html><body><p>page 3</p></body></html>"


def _make_playwright_context_mock(url_to_html: dict[str, str]) -> MagicMock:
    """Return a BrowserContext mock whose pages respond based on goto URL."""
    context = MagicMock()

    def _new_page() -> MagicMock:
        page = MagicMock()
        visited: list[str] = []

        def _goto(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
            visited.append(url)
            page.url = url
            response = MagicMock()
            response.status = 200
            response.header_value.return_value = None  # no cf-ray
            return response

        def _content(_expression: str, _limit: int) -> str:
            return url_to_html.get(
                visited[-1] if visited else "", "<html><body></body></html>"
            )

        page.goto.side_effect = _goto
        page.evaluate.side_effect = _content
        return page

    context.new_page.side_effect = _new_page
    return context


def _make_playwright_mock() -> MagicMock:
    playwright = MagicMock()
    playwright.stop = MagicMock()
    return playwright


def _make_page_mock(
    html: str, cf_ray: str | None = None, status: int = 200
) -> MagicMock:
    """Return a Playwright page mock with configurable status and CF header."""
    page = MagicMock()
    page.url = BASE_URL + "/"
    response = MagicMock()
    response.status = status
    response.header_value.side_effect = lambda h: cf_ray if h == "cf-ray" else None
    page.goto.return_value = response
    page.evaluate.return_value = html
    return page


@patch("onyx.connectors.web.connector.check_internet_connection")
@patch("onyx.connectors.web.connector.ssrf_safe_get")
@patch("onyx.connectors.web.connector.start_playwright")
def test_slim_yields_slim_documents(
    mock_start_playwright: MagicMock,
    mock_fetch: MagicMock,
    _mock_check: MagicMock,
) -> None:
    """retrieve_all_slim_docs yields SlimDocuments with the correct URL as id."""
    context = _make_playwright_context_mock({BASE_URL + "/": SINGLE_PAGE_HTML})
    mock_start_playwright.return_value = (_make_playwright_mock(), context)
    mock_fetch.return_value.__enter__.return_value.headers = {
        "content-type": "text/html"
    }

    connector = WebConnector(
        base_url=BASE_URL + "/",
        web_connector_type=WEB_CONNECTOR_VALID_SETTINGS.SINGLE.value,
    )

    docs = [doc for batch in connector.retrieve_all_slim_docs() for doc in batch]

    assert len(docs) == 1
    assert isinstance(docs[0], SlimDocument)
    assert docs[0].id == BASE_URL + "/"


@patch("onyx.connectors.web.connector.check_internet_connection")
@patch("onyx.connectors.web.connector.ssrf_safe_get")
@patch("onyx.connectors.web.connector.start_playwright")
def test_slim_skips_content_extraction(
    mock_start_playwright: MagicMock,
    mock_fetch: MagicMock,
    _mock_check: MagicMock,
) -> None:
    """web_html_cleanup is never called in slim mode."""
    context = _make_playwright_context_mock({BASE_URL + "/": SINGLE_PAGE_HTML})
    mock_start_playwright.return_value = (_make_playwright_mock(), context)
    mock_fetch.return_value.__enter__.return_value.headers = {
        "content-type": "text/html"
    }

    connector = WebConnector(
        base_url=BASE_URL + "/",
        web_connector_type=WEB_CONNECTOR_VALID_SETTINGS.SINGLE.value,
    )

    with patch("onyx.connectors.web.connector.web_html_cleanup") as mock_cleanup:
        list(connector.retrieve_all_slim_docs())
        mock_cleanup.assert_not_called()


@patch("onyx.connectors.web.connector.check_internet_connection")
@patch("onyx.connectors.web.connector.ssrf_safe_get")
@patch("onyx.connectors.web.connector.start_playwright")
def test_slim_discovers_links_recursively(
    mock_start_playwright: MagicMock,
    mock_fetch: MagicMock,
    _mock_check: MagicMock,
) -> None:
    """In RECURSIVE mode, internal <a href> links are followed and all URLs yielded."""
    url_to_html = {
        BASE_URL + "/": RECURSIVE_ROOT_HTML,
        BASE_URL + "/page2": PAGE2_HTML,
        BASE_URL + "/page3": PAGE3_HTML,
    }
    context = _make_playwright_context_mock(url_to_html)
    mock_start_playwright.return_value = (_make_playwright_mock(), context)
    mock_fetch.return_value.__enter__.return_value.headers = {
        "content-type": "text/html"
    }

    connector = WebConnector(
        base_url=BASE_URL + "/",
        web_connector_type=WEB_CONNECTOR_VALID_SETTINGS.RECURSIVE.value,
    )

    ids = {
        doc.id
        for batch in connector.retrieve_all_slim_docs()
        for doc in batch
        if isinstance(doc, SlimDocument)
    }

    assert ids == {
        BASE_URL + "/",
        BASE_URL + "/page2",
        BASE_URL + "/page3",
    }


@patch("onyx.connectors.web.connector.check_internet_connection")
@patch("onyx.connectors.web.connector.ssrf_safe_get")
@patch("onyx.connectors.web.connector.start_playwright")
def test_normal_200_skips_5s_wait(
    mock_start_playwright: MagicMock,
    mock_fetch: MagicMock,
    _mock_check: MagicMock,
) -> None:
    """Normal 200 responses without bot-detection signals skip the 5s render wait."""
    page = _make_page_mock(SINGLE_PAGE_HTML, cf_ray=None, status=200)
    context = MagicMock()
    context.new_page.return_value = page
    mock_start_playwright.return_value = (_make_playwright_mock(), context)
    mock_fetch.return_value.__enter__.return_value.headers = {
        "content-type": "text/html"
    }

    connector = WebConnector(
        base_url=BASE_URL + "/",
        web_connector_type=WEB_CONNECTOR_VALID_SETTINGS.SINGLE.value,
    )

    list(connector.retrieve_all_slim_docs())

    page.wait_for_timeout.assert_not_called()


@patch("onyx.connectors.web.connector.check_internet_connection")
@patch("onyx.connectors.web.connector.ssrf_safe_get")
@patch("onyx.connectors.web.connector.start_playwright")
def test_cloudflare_applies_5s_wait(
    mock_start_playwright: MagicMock,
    mock_fetch: MagicMock,
    _mock_check: MagicMock,
) -> None:
    """Pages with a cf-ray header trigger the 5s wait before networkidle."""
    page = _make_page_mock(SINGLE_PAGE_HTML, cf_ray="abc123-LAX")
    context = MagicMock()
    context.new_page.return_value = page
    mock_start_playwright.return_value = (_make_playwright_mock(), context)
    mock_fetch.return_value.__enter__.return_value.headers = {
        "content-type": "text/html"
    }

    connector = WebConnector(
        base_url=BASE_URL + "/",
        web_connector_type=WEB_CONNECTOR_VALID_SETTINGS.SINGLE.value,
    )

    list(connector.retrieve_all_slim_docs())

    page.wait_for_timeout.assert_called_once_with(5000)


@patch("onyx.connectors.web.connector.time")
@patch("onyx.connectors.web.connector.check_internet_connection")
@patch("onyx.connectors.web.connector.ssrf_safe_get")
@patch("onyx.connectors.web.connector.start_playwright")
def test_403_applies_5s_wait(
    mock_start_playwright: MagicMock,
    mock_fetch: MagicMock,
    _mock_check: MagicMock,
    _mock_time: MagicMock,
) -> None:
    """A 403 response triggers the 5s wait (common bot-detection challenge entry point)."""
    page = _make_page_mock(SINGLE_PAGE_HTML, cf_ray=None, status=403)
    context = MagicMock()
    context.new_page.return_value = page
    mock_start_playwright.return_value = (_make_playwright_mock(), context)
    mock_fetch.return_value.__enter__.return_value.headers = {
        "content-type": "text/html"
    }

    connector = WebConnector(
        base_url=BASE_URL + "/",
        web_connector_type=WEB_CONNECTOR_VALID_SETTINGS.SINGLE.value,
    )

    # All retries return 403 so no docs are found — that's expected here.
    # We only care that the 5s wait fired.
    try:
        list(connector.retrieve_all_slim_docs())
    except RuntimeError:
        pass

    page.wait_for_timeout.assert_called_with(5000)


def _crawl_with_page2(
    page2_responses: list[int | Exception], redirect_to: str | None = None
) -> set[str]:
    """Slim-crawl a root page that links to /page2 and /page3. Each visit to
    /page2 takes the next status or error; the last one repeats. With
    ``redirect_to``, /page2 redirects there and the target takes them."""
    responses = list(page2_responses)
    html = {BASE_URL + "/": RECURSIVE_ROOT_HTML}
    context = MagicMock()

    def _new_page() -> MagicMock:
        page = MagicMock()

        def _goto(url: str, **_kwargs: Any) -> MagicMock:
            page.url = url
            outcome: int | Exception = 200
            if url == BASE_URL + "/page2":
                outcome = responses.pop(0) if len(responses) > 1 else responses[0]
                page.url = redirect_to or url
            if isinstance(outcome, Exception):
                raise outcome
            response = MagicMock()
            response.status = outcome
            response.header_value.return_value = None
            return response

        page.goto.side_effect = _goto
        page.evaluate.side_effect = lambda *_args: html.get(page.url, PAGE2_HTML)
        return page

    context.new_page.side_effect = _new_page
    with (
        patch("onyx.connectors.web.connector.time"),
        patch("onyx.connectors.web.connector.check_internet_connection"),
        patch("onyx.connectors.web.connector.ssrf_safe_get") as mock_fetch,
        patch(
            "onyx.connectors.web.connector.start_playwright",
            return_value=(_make_playwright_mock(), context),
        ),
    ):
        mock_fetch.return_value.__enter__.return_value.headers = {
            "content-type": "text/html"
        }
        connector = WebConnector(
            base_url=BASE_URL + "/",
            web_connector_type=WEB_CONNECTOR_VALID_SETTINGS.RECURSIVE.value,
        )
        return {
            doc.id
            for batch in connector.retrieve_all_slim_docs()
            for doc in batch
            if isinstance(doc, SlimDocument)
        }


@pytest.mark.parametrize(
    "failure",
    [
        408,
        429,
        500,
        503,
        PlaywrightTimeoutError("Timeout 30000ms exceeded"),
        PlaywrightError("net::ERR_CONNECTION_RESET"),
    ],
)
def test_slim_raises_when_a_page_fails_temporarily(failure: int | Exception) -> None:
    """A listing without the page would make pruning delete it."""
    with pytest.raises(RuntimeError, match="crawl is incomplete"):
        _crawl_with_page2([failure])


@pytest.mark.parametrize(
    "failure",
    [
        403,
        404,
        410,
        PlaywrightError("net::ERR_TOO_MANY_REDIRECTS"),
        PlaywrightError("net::ERR_BLOCKED_BY_CLIENT"),
    ],
)
def test_slim_omits_a_page_that_is_gone(failure: int | Exception) -> None:
    assert _crawl_with_page2([failure]) == {BASE_URL + "/", BASE_URL + "/page3"}


def test_slim_lists_a_page_that_recovers_on_retry() -> None:
    assert _crawl_with_page2([503, 200]) == {
        BASE_URL + "/",
        BASE_URL + "/page2",
        BASE_URL + "/page3",
    }


def test_slim_raises_when_a_redirect_target_fails_temporarily() -> None:
    with pytest.raises(RuntimeError, match="crawl is incomplete"):
        _crawl_with_page2([503], redirect_to=BASE_URL + "/current")


def test_slim_lists_a_redirect_target_that_recovers_on_retry() -> None:
    assert _crawl_with_page2([503, 200], redirect_to=BASE_URL + "/current") == {
        BASE_URL + "/",
        BASE_URL + "/current",
        BASE_URL + "/page3",
    }


def test_slim_raises_when_the_guard_cannot_resolve_a_page() -> None:
    """The browser reports it as it reports a blocked page."""
    pages: list[MagicMock] = []

    def _guard(page: MagicMock, **kwargs: Any) -> None:
        page.on_unresolved_host = kwargs["on_unresolved_host"]

    def _new_page() -> MagicMock:
        page = MagicMock()

        def _goto(url: str, **_kwargs: Any) -> MagicMock:
            page.url = url
            if url == BASE_URL + "/page2":
                page.on_unresolved_host(url)
                raise PlaywrightError("net::ERR_BLOCKED_BY_CLIENT")
            response = MagicMock()
            response.status = 200
            response.header_value.return_value = None
            return response

        page.goto.side_effect = _goto
        page.evaluate.side_effect = lambda *_args: RECURSIVE_ROOT_HTML
        pages.append(page)
        return page

    context = MagicMock()
    context.new_page.side_effect = _new_page
    with (
        patch("onyx.connectors.web.connector.time"),
        patch("onyx.connectors.web.connector.check_internet_connection"),
        patch("onyx.connectors.web.connector.install_ssrf_guard", _guard),
        patch("onyx.connectors.web.connector.ssrf_safe_get") as mock_fetch,
        patch(
            "onyx.connectors.web.connector.start_playwright",
            return_value=(_make_playwright_mock(), context),
        ),
    ):
        mock_fetch.return_value.__enter__.return_value.headers = {
            "content-type": "text/html"
        }
        connector = WebConnector(
            base_url=BASE_URL + "/",
            web_connector_type=WEB_CONNECTOR_VALID_SETTINGS.RECURSIVE.value,
        )
        with pytest.raises(RuntimeError, match="crawl is incomplete"):
            list(connector.retrieve_all_slim_docs())
