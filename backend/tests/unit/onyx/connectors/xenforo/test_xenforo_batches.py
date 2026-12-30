"""The XenForo connector yields one batch per thread, and a batch holds only the
posts of its thread."""

import pytest
from bs4 import BeautifulSoup

from onyx.connectors.models import Document
from onyx.connectors.xenforo.connector import XenforoConnector

_SITE = "https://forum.example.com"
_BOARD_URL = f"{_SITE}/forums/general/"
_THREADS = {
    "/threads/first.1/": ("First thread", ["first post", "first reply"]),
    "/threads/second.2/": ("Second thread", ["second post"]),
    "/threads/third.3/": ("Third thread", ["third post"]),
}


def _board_page() -> str:
    return "".join(
        f'<div class="structItem-title"><a href="{path}">{title}</a></div>'
        for path, (title, _) in _THREADS.items()
    )


def _thread_page(title: str, posts: list[str]) -> str:
    messages = "".join(
        '<div class="message-inner">'
        '<a class="username">Ada</a>'
        f'<time datetime="2024-01-0{day}T10:00:00+0000"></time>'
        f'<div class="bbWrapper">{text}</div>'
        "</div>"
        for day, text in enumerate(posts, start=1)
    )
    return f'<h1 class="p-title-value">{title}</h1>{messages}'


def _request_site(_self: XenforoConnector, url: str) -> BeautifulSoup:
    for path, (title, posts) in _THREADS.items():
        if url.startswith(_SITE + path):
            return BeautifulSoup(_thread_page(title, posts), "html.parser")
    return BeautifulSoup(_board_page(), "html.parser")


@pytest.fixture
def connector(monkeypatch: pytest.MonkeyPatch) -> XenforoConnector:
    monkeypatch.setattr(XenforoConnector, "requestsite", _request_site)
    # A run sets this class attribute. Restore it after the test.
    monkeypatch.setattr(
        XenforoConnector,
        "has_been_run_before",
        XenforoConnector.has_been_run_before,
    )
    return XenforoConnector(base_url=_BOARD_URL)


def test_each_batch_holds_the_posts_of_one_thread(
    connector: XenforoConnector,
) -> None:
    batches = [
        [
            section.text
            for doc in batch
            if isinstance(doc, Document)
            for section in doc.sections
        ]
        for batch in connector.load_from_state()
    ]

    assert batches == [
        ["first post\n", "first reply\n"],
        ["second post\n"],
        ["third post\n"],
    ]
