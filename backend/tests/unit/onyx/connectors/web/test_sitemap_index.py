"""A sitemap connector pointed at a sitemap index must index the pages its
child sitemaps list, not the child sitemap files themselves."""

from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from onyx.connectors.web import connector as web_connector
from onyx.connectors.web.connector import extract_urls_from_sitemap
from onyx.server.security.models import SSRFProtectionLevel
from onyx.utils import sitemap
from onyx.utils.playwright_fetch import DEFAULT_HEADERS

_RESPONSES = {
    "https://example.com/sitemap_index.xml": (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<sitemap><loc>https://example.com/post-sitemap.xml</loc></sitemap>"
        b"<sitemap><loc>https://example.com/page-sitemap.xml</loc></sitemap>"
        b"</sitemapindex>"
    ),
    "https://example.com/post-sitemap.xml": (
        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<url><loc>https://example.com/blog/first-post</loc></url>"
        b"</urlset>"
    ),
    "https://example.com/page-sitemap.xml": (
        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<url><loc>https://example.com/about</loc></url>"
        b"<url><loc>https://example.com/contact</loc></url>"
        b"</urlset>"
    ),
}

_INDEX_URL = "https://example.com/sitemap_index.xml"
_PAGES = [
    "https://example.com/about",
    "https://example.com/blog/first-post",
    "https://example.com/contact",
]


@pytest.fixture
def fetch() -> Iterator[MagicMock]:
    """Serves `_RESPONSES` for every sitemap request and records the calls."""

    def respond(url: str, **_: object) -> MagicMock:
        content = _RESPONSES.get(url)
        response = MagicMock(status_code=200 if content else 404, text="")
        response.content = content or b""
        return response

    safe_get = MagicMock(side_effect=respond)
    with (
        patch.object(web_connector, "protected_url_check"),
        patch.object(
            web_connector,
            "get_security_settings",
            return_value=SimpleNamespace(
                ssrf_protection_level=SSRFProtectionLevel.VALIDATE_ALL
            ),
        ),
        patch.object(web_connector, "ssrf_safe_get", safe_get),
        patch.object(sitemap, "ssrf_safe_get", safe_get),
    ):
        yield safe_get


def test_sitemap_index_yields_pages_from_child_sitemaps(fetch: MagicMock) -> None:
    assert sorted(extract_urls_from_sitemap(_INDEX_URL)) == _PAGES

    # The index is fetched once, and every request sends the connector's headers.
    assert [call.args[0] for call in fetch.call_args_list] == list(_RESPONSES)
    assert all(
        call.kwargs["headers"] == DEFAULT_HEADERS for call in fetch.call_args_list
    )


def test_namespace_prefixed_sitemap_index(
    fetch: MagicMock,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A path that site discovery does not guess
    index_url = "https://example.com/wp-sitemap.xml"
    monkeypatch.delitem(_RESPONSES, _INDEX_URL)
    monkeypatch.setitem(
        _RESPONSES,
        index_url,
        b'<s:sitemapindex xmlns:s="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<s:sitemap><s:loc>https://example.com/post-sitemap.xml</s:loc></s:sitemap>"
        b"<s:sitemap><s:loc>https://example.com/page-sitemap.xml</s:loc></s:sitemap>"
        b"</s:sitemapindex>",
    )
    assert sorted(extract_urls_from_sitemap(index_url)) == _PAGES


def test_sitemap_index_without_pages_does_not_use_site_discovery(
    fetch: MagicMock,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.delitem(_RESPONSES, "https://example.com/post-sitemap.xml")
    monkeypatch.delitem(_RESPONSES, "https://example.com/page-sitemap.xml")
    monkeypatch.setitem(
        _RESPONSES,
        "https://example.com/sitemap.xml",
        b"<urlset><url><loc>https://example.com/unrelated</loc></url></urlset>",
    )
    with pytest.raises(RuntimeError, match="No URLs found"):
        extract_urls_from_sitemap(_INDEX_URL)
    assert (
        "Skipping sitemap https://example.com/post-sitemap.xml: HTTP 404" in caplog.text
    )
