"""Which responses get the bot-challenge wait in a one-shot browser render."""

from unittest.mock import patch

import pytest

from onyx.utils import playwright_fetch

CLOUDFLARE_HEADERS = {"cf-ray": "9f4994882a46eb36-SJC", "server": "cloudflare"}


@pytest.mark.parametrize(
    ("status", "headers", "waits"),
    [
        (200, CLOUDFLARE_HEADERS, False),
        (404, CLOUDFLARE_HEADERS, False),
        (429, CLOUDFLARE_HEADERS, False),
        (503, CLOUDFLARE_HEADERS, False),
        (403, {}, True),
        (403, CLOUDFLARE_HEADERS, True),
        (429, {"cf-mitigated": "challenge"}, True),
        (503, {"cf-mitigated": "challenge"}, True),
    ],
)
def test_render_waits_only_for_a_challenge(
    status: int, headers: dict[str, str], waits: bool
) -> None:
    with (
        patch.object(playwright_fetch, "playwright_session") as session,
        patch.object(playwright_fetch, "_ssrf_allows", return_value=True),
        patch.object(
            playwright_fetch, "read_bounded_page_html", return_value="<html></html>"
        ),
    ):
        page = session.return_value.__enter__.return_value.new_page.return_value
        page.url = "https://example.com/"
        page.goto.return_value.status = status
        page.goto.return_value.header_value.side_effect = headers.get

        rendered = playwright_fetch.fetch_rendered_html("https://example.com/")

    assert rendered is not None
    assert page.wait_for_timeout.called == waits
