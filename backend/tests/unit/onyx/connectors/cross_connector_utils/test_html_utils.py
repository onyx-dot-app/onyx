import pathlib

import bs4
import pytest

import onyx.file_processing.html_utils as html_utils
from onyx.configs.constants import HtmlBasedConnectorTransformLinksStrategy
from onyx.file_processing.html_utils import parse_html_page_basic


def test_parse_table() -> None:
    dir_path = pathlib.Path(__file__).parent.resolve()
    with open(f"{dir_path}/test_table.html", "r") as file:
        content = file.read()

    parsed = parse_html_page_basic(content)
    expected = "\n\thello\tthere\tgeneral\n\tkenobi\ta\tb\n\tc\td\te"
    assert expected in parsed


def test_content_after_table_uses_normal_block_formatting() -> None:
    html = (
        "<p>before</p>"
        "<table><tr><td>cell</td></tr></table>"
        "<h2>after heading</h2>"
        "<p>after paragraph</p>"
        "<ul><li>one</li><li>two</li></ul>"
    )

    assert parse_html_page_basic(html) == (
        "before\n\tcell\nafter heading\nafter paragraph\n- one\n- two"
    )


def test_markdown_link_ends_at_anchor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        html_utils,
        "HTML_BASED_CONNECTOR_TRANSFORM_LINKS_STRATEGY",
        HtmlBasedConnectorTransformLinksStrategy.MARKDOWN,
    )
    html = (
        '<p>See <a href="https://example.com">this link</a> now.</p>'
        "<p>Next paragraph.</p>"
    )

    assert parse_html_page_basic(html) == (
        "See [this link](https://example.com) now.\nNext paragraph."
    )


def test_pre_preserves_newlines_including_nested_tags() -> None:
    html = (
        "<p>Intro</p>"
        "<pre>line 1\nline 2</pre>"
        "<pre><code>a = 1\nb = 2</code></pre>"
        "<pre><code><span>def f():</span>\n<span>return 1</span></code></pre>"
        "<p>After\nparagraph</p>"
    )

    assert parse_html_page_basic(html) == (
        "Intro\nline 1\nline 2\na = 1\nb = 2\ndef f():\nreturn 1\nAfter paragraph"
    )


def test_pre_inside_table_strips_newlines() -> None:
    html = "<table><tr><td><pre>cell 1\ncell 2</pre></td></tr></table>"
    assert parse_html_page_basic(html) == "cell 1 cell 2"

    cr_html = "<table><tr><td><pre>a\rb</pre></td><td>c</td></tr></table>"
    soup = bs4.BeautifulSoup(cr_html, "html.parser")
    assert html_utils.format_document_soup(soup) == "a b\tc"


def test_pre_preserves_markdown_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        html_utils,
        "HTML_BASED_CONNECTOR_TRANSFORM_LINKS_STRATEGY",
        HtmlBasedConnectorTransformLinksStrategy.MARKDOWN,
    )
    html = '<pre><a href="https://example.com">link</a></pre>'
    assert parse_html_page_basic(html) == "[link](https://example.com)"

    multiline_html = '<pre><a href="https://example.com">line 1\nline 2</a></pre>'
    assert parse_html_page_basic(multiline_html) == (
        "[line 1\nline 2](https://example.com)"
    )


def test_pre_preserves_whitespace_and_adjacent_inline_nodes() -> None:
    indented = "<pre>  def f():\n\n      return 1</pre>"
    assert parse_html_page_basic(indented) == "  def f():\n\n      return 1"

    adjacent = "<pre><span>a</span><span>b</span></pre>"
    assert parse_html_page_basic(adjacent) == "ab"

    br_lines = "<pre>a<br><br>b</pre>"
    assert parse_html_page_basic(br_lines) == "a\n\nb"
