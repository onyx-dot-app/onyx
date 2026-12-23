from unittest.mock import MagicMock

import pytest

from onyx.db.models import User
from onyx.email import account
from onyx.email.layout import blocks
from onyx.email.layout.branding import onyx_branding


@pytest.mark.parametrize("multi_tenant", [True, False])
def test_the_invite_email_names_the_inviter_and_links_to_sign_up(
    monkeypatch: pytest.MonkeyPatch, multi_tenant: bool
) -> None:
    send = MagicMock()
    monkeypatch.setattr(account, "send_rendered_email", send)
    monkeypatch.setattr(account, "MULTI_TENANT", multi_tenant)
    monkeypatch.setattr(account, "load_branding", onyx_branding)
    monkeypatch.setattr(blocks, "WEB_DOMAIN", "https://onyx.example.com")

    account.send_user_email_invite("new@example.com", User(email="admin@example.com"))

    send.assert_called_once()
    recipient, rendered = send.call_args.args
    assert recipient == "new@example.com"
    assert rendered.subject == "Invitation to join Onyx"
    for body in (rendered.html, rendered.text):
        assert "admin@example.com invited you" in body
        assert "https://onyx.example.com/auth/signup?email=new%40example.com" in body
        assert ("sign in with Google" in body) is multi_tenant
    assert rendered.images
