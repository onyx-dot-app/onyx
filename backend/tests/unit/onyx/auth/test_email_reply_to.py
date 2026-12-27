from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from onyx.auth import email_utils


def _sendgrid_post(reply_to: str | None) -> dict:
    post = MagicMock(return_value=SimpleNamespace(status_code=202))
    client = SimpleNamespace(
        client=SimpleNamespace(mail=SimpleNamespace(send=SimpleNamespace(post=post)))
    )
    with patch.object(email_utils.sendgrid, "SendGridAPIClient", return_value=client):
        email_utils.send_email_with_sendgrid(
            user_email="sales@example.com",
            subject="s",
            html_body="<p>x</p>",
            text_body="x",
            mail_from="from@example.com",
            reply_to=reply_to,
        )
    return post.call_args.kwargs["request_body"]


def _smtp_message(reply_to: str | None) -> MagicMock:
    smtp = MagicMock()
    with patch.object(email_utils.smtplib, "SMTP") as smtp_cls:
        smtp_cls.return_value.__enter__.return_value = smtp
        email_utils.send_email_with_smtplib(
            user_email="sales@example.com",
            subject="s",
            html_body="<p>x</p>",
            text_body="x",
            mail_from="from@example.com",
            reply_to=reply_to,
        )
    return smtp.send_message.call_args.args[0]


def test_sendgrid_sets_reply_to() -> None:
    assert _sendgrid_post("sam@acme.com")["reply_to"] == {"email": "sam@acme.com"}


def test_sendgrid_without_reply_to_has_none() -> None:
    assert "reply_to" not in _sendgrid_post(None)


def test_smtp_sets_reply_to() -> None:
    assert _smtp_message("sam@acme.com")["Reply-To"] == "sam@acme.com"


def test_smtp_without_reply_to_has_none() -> None:
    assert _smtp_message(None)["Reply-To"] is None


@pytest.mark.parametrize("sendgrid", [True, False])
def test_send_email_passes_reply_to_on(
    monkeypatch: pytest.MonkeyPatch, sendgrid: bool
) -> None:
    monkeypatch.setattr(email_utils, "EMAIL_CONFIGURED", True)
    monkeypatch.setattr(email_utils, "SENDGRID_API_KEY", "key" if sendgrid else "")
    sender = MagicMock()
    name = "send_email_with_sendgrid" if sendgrid else "send_email_with_smtplib"
    monkeypatch.setattr(email_utils, name, sender)

    email_utils.send_email(
        "sales@example.com", "s", "<p>x</p>", "x", reply_to="sam@acme.com"
    )

    assert sender.call_args.kwargs["reply_to"] == "sam@acme.com"
