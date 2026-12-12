"""The playground's sign-up emails: each one links to the sign-in page."""

from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.server.tenants import playground_emails
from ee.onyx.server.tenants.models import PlaygroundEmail
from ee.onyx.server.tenants.playground_emails import (
    PLAYGROUND_READY_EMAIL,
    PLAYGROUND_SIGNUP_FULL_EMAIL,
    PLAYGROUND_SIGNUPS_OPEN_EMAIL,
    build_playground_email,
    send_playground_email,
)


@pytest.mark.parametrize(
    "email",
    [
        PLAYGROUND_READY_EMAIL,
        PLAYGROUND_SIGNUP_FULL_EMAIL,
        PLAYGROUND_SIGNUPS_OPEN_EMAIL,
    ],
    ids=lambda email: email.subject,
)
def test_both_bodies_carry_the_text_and_the_link(email: PlaygroundEmail) -> None:
    link = "https://playground.example.com/auth/login"

    text, html = build_playground_email(email, link)

    for body in (text, html):
        assert email.body in body
        assert link in body
        assert "If you did not sign up for the Onyx Playground" in body
    assert f'<a class="cta-button" href="{link}">{email.button}</a>' in html


def test_send_links_to_the_sign_in_page_with_the_default_logo() -> None:
    logo = MagicMock()
    logo.data = b"png"
    with (
        patch.object(playground_emails, "WEB_DOMAIN", "https://pg.example.com"),
        patch.object(
            playground_emails.OnyxRuntime, "get_emailable_logo", return_value=logo
        ) as get_logo,
        patch.object(playground_emails, "send_email") as send_email,
    ):
        send_playground_email("someone@example.com", PLAYGROUND_READY_EMAIL)

    recipient, subject, html, text = send_email.call_args.args
    assert recipient == "someone@example.com"
    assert subject == "Your Onyx Playground is ready"
    assert "https://pg.example.com/auth/login" in html
    assert "https://pg.example.com/auth/login" in text
    assert send_email.call_args.kwargs["inline_png"] == ("logo.png", b"png")
    get_logo.assert_called_once_with(workspace_branding=False)
