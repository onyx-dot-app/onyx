from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from onyx.auth import email_utils
from onyx.db.models import User


@pytest.mark.parametrize("multi_tenant", [True, False])
def test_the_invite_email_names_the_inviter_and_links_to_sign_up(
    monkeypatch: pytest.MonkeyPatch, multi_tenant: bool
) -> None:
    send_email = MagicMock()
    monkeypatch.setattr(email_utils, "send_email", send_email)
    monkeypatch.setattr(email_utils, "MULTI_TENANT", multi_tenant)
    monkeypatch.setattr(email_utils, "WEB_DOMAIN", "https://onyx.example.com")
    monkeypatch.setattr(email_utils, "_load_application_name", lambda: "Acme")
    monkeypatch.setattr(
        email_utils.OnyxRuntime,
        "get_emailable_logo",
        lambda: SimpleNamespace(data=b"png"),
    )

    email_utils.send_user_email_invite(
        "new@example.com", User(email="admin@example.com")
    )

    send_email.assert_called_once()
    recipient, subject, html, text = send_email.call_args.args
    assert recipient == "new@example.com"
    assert subject == "Invitation to Join Acme Organization"
    for body in (html, text):
        assert "invited by admin@example.com" in body
        assert "https://onyx.example.com/auth/signup?email=new@example.com" in body
        assert ("login with Google" in body) is multi_tenant
    assert send_email.call_args.kwargs["inline_images"] == [("logo.png", b"png")]
