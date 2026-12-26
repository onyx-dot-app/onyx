"""Each block renders its own template and a plain-text line."""

from collections.abc import Iterator
from unittest.mock import patch

import pytest
from markupsafe import Markup

from onyx.server.features.email_layout import blocks
from onyx.server.features.email_layout.blocks import (
    Button,
    Chip,
    Chips,
    Facts,
    Link,
    Note,
    Paragraph,
    literal,
)

DOMAIN = "https://app.example.com"


@pytest.fixture(autouse=True)
def web_domain() -> Iterator[None]:
    with patch.object(blocks, "WEB_DOMAIN", DOMAIN):
        yield


def test_a_paragraph_escapes_its_text() -> None:
    html = Paragraph(text="From {name}.").as_html({"name": "<b>Ada</b>"})

    assert isinstance(html, Markup)
    assert html == '<p class="p">From &lt;b&gt;Ada&lt;/b&gt;.</p>'


def test_a_button_is_a_table_cell_holding_the_link() -> None:
    html = Button(label="Open", path="/app").as_html({})

    assert '<td class="btn">' in html
    assert f'<a href="{DOMAIN}/app">Open</a>' in html
    assert "cta-button" not in html


def test_chips_stack_in_one_block() -> None:
    chips = Chips(
        chips=(Chip(label="One", path="/one"), Chip(label="Two", path="/two"))
    )

    html = chips.as_html({})
    assert html.count('<td class="chip">') == 2
    assert html.index(f'href="{DOMAIN}/one"') < html.index(f'href="{DOMAIN}/two"')
    assert chips.as_text({}) == f"One: {DOMAIN}/one\n\nTwo: {DOMAIN}/two"


def test_a_button_carries_a_shape_for_outlook() -> None:
    html = Button(label="Open", path="/app").as_html({})

    assert "<!--[if mso]><v:roundrect" in html
    assert html.count(f'href="{DOMAIN}/app"') == 2


def test_a_link_sits_in_a_paragraph() -> None:
    html = Link(label="Read", path="/docs").as_html({})

    assert html == f'<p class="p"><a class="link" href="{DOMAIN}/docs">Read</a></p>'


def test_field_values_are_url_encoded_in_a_path() -> None:
    chip = Chip(label="{q}", path="/app?user-prompt={q}")

    assert chip.as_text({"q": "PDF & more"}) == (
        f"PDF & more: {DOMAIN}/app?user-prompt=PDF%20%26%20more"
    )
    assert "user-prompt=PDF%20%26%20more" in chip.as_html({"q": "PDF & more"})
    assert ">PDF &amp; more<" in chip.as_html({"q": "PDF & more"})


def test_a_note_is_a_quiet_paragraph() -> None:
    html = Note(text="Ignore this if it was not you.").as_html({})

    assert html == '<p class="note">Ignore this if it was not you.</p>'


def test_a_full_url_is_used_as_it_is() -> None:
    link = "https://other.example.com/x?token=a{b}"
    button = Button(label="Go", path=literal(link))

    assert button.href({}) == link


def test_a_paragraph_keeps_its_line_breaks() -> None:
    html = Paragraph(text="One <b>\nTwo").as_html({})

    assert html == '<p class="p">One &lt;b&gt;<br>Two</p>'


def test_facts_show_their_values_as_given() -> None:
    facts = Facts(rows=(("Company", "<Acme> {x}"), ("Users", "3")))

    assert facts.as_text({}) == "Company: <Acme> {x}\nUsers: 3"
    assert ">&lt;Acme&gt; {x}</td>" in facts.as_html({})
