"""The sign-in link email: both bodies carry the link and its lifetime, and a
signed-out request on multi-tenant gets the Onyx wordmark."""

from unittest.mock import patch

from onyx.auth import email_utils
from onyx.auth.email_utils import build_magic_link_email, send_magic_link_email
from onyx.server.features.email_layout import branding
from onyx.server.features.email_layout.branding import onyx_branding

LINK = "https://playground.example.com/auth/magic-link?token=abc123"
ACME = onyx_branding().model_copy(update={"name": "Acme"})


def test_both_bodies_carry_the_link_the_lifetime_and_the_name() -> None:
    rendered = build_magic_link_email(ACME, "someone@example.com", LINK, 15)

    assert rendered.subject == "Sign in to Acme"
    for body in (rendered.text, rendered.html):
        assert LINK in body
        assert "15 minutes" in body
        assert "Acme" in body
        assert "once" in body
        assert "a sign-in link was requested for this address" in body
    assert f'<a href="{LINK}"' in rendered.html
    assert '<td class="btn"' in rendered.html


def test_send_skips_the_archive_and_reads_the_lifetime() -> None:
    with (
        patch.object(email_utils, "MAGIC_LINK_TTL_SECONDS", 600),
        patch.object(email_utils, "load_branding", return_value=ACME) as branding,
        patch.object(email_utils, "send_email") as send_email,
    ):
        send_magic_link_email("someone@example.com", LINK)

    branding.assert_called_once_with(signed_out=True)
    assert "10 minutes" in send_email.call_args.args[3]
    assert send_email.call_args.kwargs["inline_images"] == ACME.images()
    # The link is a credential, so it never goes to the archive copies.
    assert send_email.call_args.kwargs["archive"] is False


def test_multi_tenant_uses_the_onyx_wordmark() -> None:
    """A signed-out request has no workspace to read branding from."""
    with (
        patch.object(branding, "MULTI_TENANT", True),
        patch.object(email_utils, "send_email") as send_email,
    ):
        send_magic_link_email("someone@example.com", LINK)

    assert send_email.call_args.args[1] == "Sign in to Onyx"
    assert send_email.call_args.kwargs["inline_images"] == onyx_branding().images()
