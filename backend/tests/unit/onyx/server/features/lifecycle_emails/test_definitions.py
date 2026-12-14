"""A lifecycle email renders each body block, in order, to plain text and HTML."""

from collections.abc import Iterator
from unittest.mock import patch

import pytest

from onyx.server.features.lifecycle_emails import definitions
from onyx.server.features.lifecycle_emails.definitions import (
    Button,
    EmailDefinition,
    Paragraph,
    RenderedEmail,
)

DOMAIN = "https://app.example.com"


@pytest.fixture(autouse=True)
def web_domain() -> Iterator[None]:
    with patch.object(definitions, "WEB_DOMAIN", DOMAIN):
        yield


def _email(*body: Paragraph | Button) -> EmailDefinition:
    return EmailDefinition(key="test", subject="Hello", heading="Hi", body=body)


@pytest.fixture
def three_blocks() -> RenderedEmail:
    return _email(
        Paragraph(text="First."),
        Button(label="Open", path="/app"),
        Paragraph(text="Last."),
    ).render()


def test_text_holds_the_heading_and_each_block_in_order(
    three_blocks: RenderedEmail,
) -> None:
    assert three_blocks.text == f"Hi\n\nFirst.\n\nOpen: {DOMAIN}/app\n\nLast.\n"


def test_html_holds_each_block_in_order_inside_the_layout(
    three_blocks: RenderedEmail,
) -> None:
    html = three_blocks.html
    first, button, last = (
        html.index("<p>First.</p>"),
        html.index(f'<a class="cta-button" href="{DOMAIN}/app">Open</a>'),
        html.index("<p>Last.</p>"),
    )
    assert first < button < last
    assert '<h1 class="title">Hi</h1>' in html


def test_an_email_can_have_several_buttons() -> None:
    html = (
        _email(Button(label="One", path="/one"), Button(label="Two", path="/two"))
        .render()
        .html
    )

    assert f'<a class="cta-button" href="{DOMAIN}/one">One</a>' in html
    assert f'<a class="cta-button" href="{DOMAIN}/two">Two</a>' in html


def test_fields_fill_the_subject_heading_and_text() -> None:
    rendered = EmailDefinition(
        key="test",
        subject="Hello {name}",
        heading="Hi {name}",
        body=(Paragraph(text="From {name}."),),
    ).render({"name": "Ada"})

    assert rendered.subject == "Hello Ada"
    assert rendered.text == "Hi Ada\n\nFrom Ada.\n"


def test_field_values_are_escaped_in_html() -> None:
    rendered = _email(Paragraph(text="From {name}.")).render({"name": "<b>Ada</b>"})

    assert "From &lt;b&gt;Ada&lt;/b&gt;." in rendered.html
    assert "<b>Ada</b>" not in rendered.html
    assert "From <b>Ada</b>." in rendered.text


def test_field_values_are_url_encoded_in_a_button_path() -> None:
    rendered = _email(Button(label="Ask", path="/app?user-prompt={prompt}")).render(
        {"prompt": "Make a PDF & more"}
    )

    assert f"{DOMAIN}/app?user-prompt=Make%20a%20PDF%20%26%20more" in rendered.text


def test_the_application_name_names_the_logo() -> None:
    html = _email(Paragraph(text="x")).render(application_name="Acme").html

    assert 'alt="Acme Logo"' in html
