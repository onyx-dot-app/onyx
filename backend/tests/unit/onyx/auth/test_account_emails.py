"""The account emails use the email layout: each has its subject, a button to
the right page, the link in the plain text, and a footer that says why it
was sent."""

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.utils import license_notifications
from ee.onyx.utils.license_expiry import ExpiryWarningStage
from onyx.auth import email_utils
from onyx.server.features.email_layout import blocks, branding
from onyx.server.features.email_layout.branding import onyx_branding

DOMAIN = "https://app.example.com"
ACME = onyx_branding().model_copy(update={"name": "Acme"})


@pytest.fixture
def sent() -> Iterator[MagicMock]:
    with (
        patch.object(blocks, "WEB_DOMAIN", DOMAIN),
        patch.object(email_utils, "load_branding", return_value=ACME),
        patch.object(email_utils, "send_email") as send_email,
    ):
        yield send_email


def _parts(send_email: MagicMock) -> tuple[str, str, str]:
    _to, subject, html, text, *_ = send_email.call_args.args
    assert send_email.call_args.kwargs["inline_images"] == ACME.images()
    return subject, html, text


@pytest.mark.parametrize(
    ("send", "subject", "link", "reason"),
    [
        (
            lambda: email_utils.send_user_email_invite(
                "ada+new@example.com", MagicMock(email="sam@example.com")
            ),
            "Invitation to join Acme",
            f"{DOMAIN}/auth/signup?email=ada%2Bnew%40example.com",
            "Sent to ada+new@example.com because someone invited this address.",
        ),
        (
            lambda: email_utils.send_forgot_password_email("ada@example.com", "tok"),
            "Reset your Acme password",
            f"{DOMAIN}/auth/reset-password?token=tok",
            "a password reset was requested for this address",
        ),
        (
            lambda: email_utils.send_user_verification_email(
                "ada@example.com", "tok", new_organization=True
            ),
            "Acme email verification",
            f"{DOMAIN}/auth/verify-email?token=tok&first_user=true",
            "this address was used to sign up",
        ),
        (
            lambda: email_utils.send_subscription_cancellation_email("ada@example.com"),
            "Your Acme subscription has been canceled",
            "https://www.onyx.app/pricing",
            "the subscription for this address was canceled",
        ),
    ],
    ids=["invite", "reset", "verify", "cancel"],
)
def test_each_account_email_links_and_says_why(
    sent: MagicMock,
    send: Callable[[], Any],
    subject: str,
    link: str,
    reason: str,
) -> None:
    send()

    got_subject, html, text = _parts(sent)
    assert got_subject == subject
    assert link in text
    assert f'href="{link.replace("&", "&amp;")}"' in html
    assert reason in text
    assert '<td class="btn"' in html


def test_the_reset_link_names_no_workspace_and_skips_the_archive(
    sent: MagicMock,
) -> None:
    """The token finds the account's workspace, and the link is a credential."""
    with patch.object(email_utils, "MULTI_TENANT", True):
        email_utils.send_forgot_password_email("ada@example.com", "tok")

    _subject, _html, text = _parts(sent)
    assert "tenant=" not in text
    assert sent.call_args.kwargs["archive"] is False


def test_the_verification_email_shows_the_link_under_the_button(
    sent: MagicMock,
) -> None:
    email_utils.send_user_verification_email("ada@example.com", "tok")

    _subject, html, text = _parts(sent)
    link = f"{DOMAIN}/auth/verify-email?token=tok"
    assert f'>Or open this link: <a class="link" href="{link}"' in html
    assert text.count(link) == 1


def test_the_licence_email_uses_the_layout_and_the_onyx_wordmark() -> None:
    """It reads no workspace branding, so a failed read cannot stop it."""
    with (
        patch.object(license_notifications, "EMAIL_CONFIGURED", True),
        patch.object(license_notifications, "send_rendered_email") as send,
    ):
        license_notifications._send_email_for_stage(
            "admin@example.com",
            "Onyx license expires tomorrow",
            "Your license expires tomorrow",
            "Renew now.",
        )

    recipient, rendered = send.call_args.args
    assert recipient == "admin@example.com"
    assert rendered.subject == "Onyx license expires tomorrow"
    assert ">Renew now.</p>" in rendered.html
    assert "you are an admin of this Onyx deployment" in rendered.text
    assert 'alt="Onyx"' in rendered.html


def test_a_failed_branding_read_does_not_stop_the_licence_emails() -> None:
    """The warnings are stored before the emails go, so an email that does not
    go is not sent again."""
    admin = MagicMock(id=1, email="admin@example.com")
    with (
        patch.object(license_notifications, "EMAIL_CONFIGURED", True),
        patch.object(
            license_notifications, "get_active_admin_users", return_value=[admin]
        ),
        patch.object(
            license_notifications, "_lock_warning_to_stored_license", return_value=True
        ),
        patch.object(
            license_notifications, "batch_create_notifications", return_value=[1]
        ),
        patch.object(
            branding,
            "_workspace_name_and_custom_logo",
            side_effect=RuntimeError("settings unavailable"),
        ),
        patch.object(license_notifications, "send_rendered_email") as send,
    ):
        license_notifications.notify_admins_for_stage(
            MagicMock(),
            ExpiryWarningStage.T_1D,
            datetime.now(timezone.utc) + timedelta(days=1),
        )

    assert send.call_args.args[0] == "admin@example.com"
