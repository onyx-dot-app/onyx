"""An email is laid out from the templates with every style inlined, keeps its
dark-mode block, and has a matching plain-text part."""

import io
import re
from collections.abc import Iterator
from unittest.mock import patch

import pytest
from PIL import Image

from onyx.server.features.email_layout import blocks
from onyx.server.features.email_layout import footer as footer_module
from onyx.server.features.email_layout.blocks import Button, Paragraph
from onyx.server.features.email_layout.branding import onyx_branding
from onyx.server.features.email_layout.layout import render_email
from onyx.server.features.email_layout.models import Branding, Footer, RenderedEmail

DOMAIN = "https://app.example.com"
FOOTER = Footer(recipient="ada@example.com", reason="Sent to {recipient}.")


@pytest.fixture(autouse=True)
def settings() -> Iterator[None]:
    with (
        patch.object(blocks, "WEB_DOMAIN", DOMAIN),
        patch.object(footer_module, "EMAIL_HELP_URL", "https://example.com/help"),
        patch.object(footer_module, "EMAIL_PRIVACY_URL", ""),
        patch.object(footer_module, "EMAIL_SENDER_IDENTITY", "Acme, Inc."),
    ):
        yield


def _render(branding: Branding | None = None) -> RenderedEmail:
    return render_email(
        branding or onyx_branding(),
        subject="Hello {name}",
        heading="Hi {name}",
        blocks=[Paragraph(text="First."), Button(label="Open", path="/app")],
        fields={"name": "Ada"},
        footer=FOOTER,
        preheader="A look at {name}",
    )


def _tag(html: str, opening: str) -> str:
    """The whole opening tag that starts with ``opening``."""
    return html[html.index(opening) : html.index(">", html.index(opening)) + 1]


def test_placeholders_fill_the_subject_heading_and_preheader() -> None:
    rendered = _render()

    assert rendered.subject == "Hello Ada"
    assert ">Hi Ada</h1>" in rendered.html
    assert "A look at Ada" in rendered.html


def test_the_stylesheet_is_inlined_and_removed() -> None:
    html = _render().html

    card = _tag(html, '<td class="card"')
    heading = _tag(html, '<h1 class="h1"')
    assert "background: #ffffff;" in card and "border-radius: 16px;" in card
    assert "font-size: 24px;" in heading and "color: #1a1a1a;" in heading
    # Autoescaping would turn the quotes into &#39; and break the declaration.
    assert "font-family: 'Hanken Grotesk'," in heading
    assert ".card {" not in html.split("data-css-inline")[0]


def test_the_dark_mode_block_is_kept() -> None:
    html = _render().html

    kept = re.findall(r'<style data-css-inline="keep">(.*?)</style>', html, re.DOTALL)
    assert len(kept) == 1
    assert "prefers-color-scheme: dark" in kept[0]
    assert "#19191e" in kept[0]
    assert "[data-ogsc] .h1" in kept[0]
    assert "a[x-apple-data-detectors]" in kept[0]


def test_outlook_gets_its_button_shape_and_never_the_dark_logo() -> None:
    html = _render().html

    assert "<!--[if mso]><v:roundrect" in html
    dark_logo = html.index('class="logo logo-dark"')
    assert html.rindex("<!--[if !mso]><!-->", 0, dark_logo) > html.rindex(
        "<![endif]-->", 0, dark_logo
    )


def test_the_blocks_come_in_order_after_the_heading() -> None:
    html = _render().html

    heading = html.index('<h1 class="h1"')
    first = html.index(">First.</p>")
    button = html.index('<td class="btn"')
    footer = html.index(">Sent to ada@example.com.</p>")
    assert heading < first < button < footer


def test_the_wordmark_shows_in_both_schemes_at_its_size() -> None:
    rendered = _render()

    light = _tag(rendered.html, '<img class="logo logo-light"')
    assert 'src="cid:logo-light.png"' in light
    assert 'width="84" height="24"' in light
    assert 'src="cid:logo-dark.png"' in rendered.html
    assert [cid for cid, _ in rendered.images] == ["logo-light.png", "logo-dark.png"]


def test_a_custom_brand_shows_its_logo_beside_its_name() -> None:
    logo = io.BytesIO()
    Image.new("RGBA", (100, 50)).save(logo, format="PNG")
    branding = Branding(name="Acme <Co>", logo_light=logo.getvalue())

    rendered = _render(branding)

    assert 'width="80" height="40"' in rendered.html
    assert ">Acme &lt;Co&gt;</td>" in rendered.html
    assert "logo-dark" not in rendered.html.split("</head>")[1]
    assert [cid for cid, _ in rendered.images] == ["logo-light.png"]


def test_the_text_part_has_the_heading_blocks_and_footer() -> None:
    assert _render().text == (
        "Hi Ada\n\n"
        "First.\n\n"
        f"Open: {DOMAIN}/app\n\n"
        "Sent to ada@example.com.\n"
        "Help: https://example.com/help\n"
        "Acme, Inc.\n"
    )


def test_a_missing_placeholder_raises() -> None:
    with pytest.raises(KeyError):
        render_email(
            onyx_branding(),
            subject="s",
            heading="Hi {name}",
            blocks=[],
            fields={},
            footer=FOOTER,
        )


@pytest.mark.parametrize(
    ("size", "shown"),
    [((100, 50), (80, 40)), ((1, 512), (1, 40)), ((512, 32), (200, 12))],
    ids=["ordinary", "tall", "wide"],
)
def test_a_custom_logo_fits_its_box(
    size: tuple[int, int], shown: tuple[int, int]
) -> None:
    logo = io.BytesIO()
    Image.new("RGBA", size).save(logo, format="PNG")

    assert Branding(name="Acme", logo_light=logo.getvalue()).logo_size == shown
