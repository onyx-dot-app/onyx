"""Unit tests for the playground's limit on the pages a sitemap may list."""

from unittest.mock import patch

import pytest

from onyx.connectors.exceptions import PlaygroundLimitValidationError
from onyx.connectors.web.connector import WebConnector

SITEMAP_URL = "https://example.com/sitemap.xml"


def _connector(pages: list[str], limit: int | None) -> WebConnector:
    with (
        patch("onyx.connectors.web.connector.SITEMAP_PAGE_LIMIT", limit),
        patch(
            "onyx.connectors.web.connector.extract_urls_from_sitemap",
            return_value=pages,
        ),
    ):
        return WebConnector(base_url=SITEMAP_URL, web_connector_type="sitemap")


def _pages(count: int) -> list[str]:
    return [f"https://example.com/{i}" for i in range(count)]


def test_a_sitemap_over_the_limit_is_refused() -> None:
    with pytest.raises(PlaygroundLimitValidationError, match="lists 3 pages") as raised:
        _connector(_pages(3), limit=2)
    assert "up to 2 pages" in str(raised.value)


def test_a_sitemap_at_the_limit_is_accepted() -> None:
    assert _connector(_pages(2), limit=2).to_visit_list == _pages(2)


def test_repeated_entries_count_once() -> None:
    pages = _pages(2) + _pages(2)
    assert _connector(pages, limit=2).to_visit_list == pages


def test_no_limit_off_the_playground() -> None:
    assert len(_connector(_pages(500), limit=None).to_visit_list) == 500
