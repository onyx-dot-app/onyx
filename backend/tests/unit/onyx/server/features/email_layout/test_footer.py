"""The footer says why the person got the email, links to help, and names the
sender."""

from collections.abc import Iterator
from unittest.mock import patch

import pytest
from markupsafe import Markup

from onyx.server.features.email_layout import footer as footer_module
from onyx.server.features.email_layout.footer import footer_lines, footer_text
from onyx.server.features.email_layout.models import Footer

HELP = "https://example.com/help"
PRIVACY = "https://example.com/privacy"
IDENTITY = "Acme · Acme, Inc. · 1 Main St"
FOOTER = Footer(recipient="ada@example.com", reason="Sent to {recipient}.")


@pytest.fixture(autouse=True)
def settings() -> Iterator[None]:
    with (
        patch.object(footer_module, "EMAIL_HELP_URL", HELP),
        patch.object(footer_module, "EMAIL_PRIVACY_URL", PRIVACY),
        patch.object(footer_module, "EMAIL_SENDER_IDENTITY", IDENTITY),
    ):
        yield


def test_the_footer_has_the_reason_links_and_sender() -> None:
    lines = footer_lines(FOOTER)

    assert all(isinstance(line, Markup) for line in lines)
    assert lines == [
        "Sent to ada@example.com.",
        f'<a href="{HELP}">Help</a>&nbsp;&nbsp;·&nbsp;&nbsp;'
        f'<a href="{PRIVACY}">Privacy</a>',
        IDENTITY,
    ]


def test_text_holds_the_same_lines_with_each_link_as_label_and_url() -> None:
    assert footer_text(FOOTER) == (
        f"Sent to ada@example.com.\nHelp: {HELP}\nPrivacy: {PRIVACY}\n{IDENTITY}"
    )


def test_an_empty_setting_or_reason_leaves_its_line_or_link_out() -> None:
    with (
        patch.object(footer_module, "EMAIL_SENDER_IDENTITY", ""),
        patch.object(footer_module, "EMAIL_HELP_URL", ""),
    ):
        lines = footer_lines(Footer(recipient="ada@example.com", reason=""))
        text = footer_text(Footer(recipient="ada@example.com", reason=""))

    assert lines == [f'<a href="{PRIVACY}">Privacy</a>']
    assert text == f"Privacy: {PRIVACY}"


def test_the_recipient_and_reason_are_escaped() -> None:
    footer = Footer(recipient="<x>@example.com", reason="To {recipient} & you.")

    assert footer_lines(footer)[0] == "To &lt;x&gt;@example.com &amp; you."


def test_an_unsubscribe_link_comes_first() -> None:
    footer = FOOTER.model_copy(update={"unsubscribe_url": "https://example.com/u"})

    assert footer_lines(footer)[1].startswith(
        '<a href="https://example.com/u">Unsubscribe</a>'
    )
    assert footer_text(footer).split("\n")[1] == "Unsubscribe: https://example.com/u"
