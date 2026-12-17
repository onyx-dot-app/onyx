"""send_email attaches every inline image, falls back to the configured
Reply-To, and adds the one-click unsubscribe headers only when asked."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.auth import email_utils

UNSUBSCRIBE = "https://app.example.com/api/email/unsubscribe/token"
IMAGES = [("logo-light.png", b"\x89PNG-light"), ("logo-dark.png", b"\x89PNG-dark")]


def _smtp_message(**kwargs: Any) -> Any:
    smtp = MagicMock()
    with patch.object(email_utils.smtplib, "SMTP") as smtp_cls:
        smtp_cls.return_value.__enter__.return_value = smtp
        email_utils.send_email_with_smtplib(
            user_email="ada@example.com",
            subject="s",
            html_body="<p>x</p>",
            text_body="x",
            mail_from="from@example.com",
            **kwargs,
        )
    return smtp.send_message.call_args.args[0]


def _sendgrid_body(**kwargs: Any) -> dict:
    post = MagicMock(return_value=SimpleNamespace(status_code=202))
    client = SimpleNamespace(
        client=SimpleNamespace(mail=SimpleNamespace(send=SimpleNamespace(post=post)))
    )
    with patch.object(email_utils.sendgrid, "SendGridAPIClient", return_value=client):
        email_utils.send_email_with_sendgrid(
            user_email="ada@example.com",
            subject="s",
            html_body="<p>x</p>",
            text_body="x",
            mail_from="from@example.com",
            **kwargs,
        )
    return post.call_args.kwargs["request_body"]


def test_smtp_attaches_each_image_under_its_content_id() -> None:
    message = _smtp_message(inline_images=IMAGES)

    images = [part for part in message.walk() if part.get_content_type() == "image/png"]
    assert [part["Content-ID"] for part in images] == [
        "<logo-light.png>",
        "<logo-dark.png>",
    ]
    assert [part.get_payload(decode=True) for part in images] == [
        data for _, data in IMAGES
    ]


def test_sendgrid_attaches_each_image_under_its_content_id() -> None:
    attachments = _sendgrid_body(inline_images=IMAGES)["attachments"]

    assert {a["content_id"] for a in attachments} == {"logo-light.png", "logo-dark.png"}
    assert {a["disposition"] for a in attachments} == {"inline"}


def test_smtp_adds_the_unsubscribe_headers_only_when_asked() -> None:
    with_url = _smtp_message(unsubscribe_url=UNSUBSCRIBE)
    without = _smtp_message()

    assert with_url["List-Unsubscribe"] == f"<{UNSUBSCRIBE}>"
    assert with_url["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert without["List-Unsubscribe"] is None
    assert without["List-Unsubscribe-Post"] is None


def test_sendgrid_adds_the_unsubscribe_headers_only_when_asked() -> None:
    assert _sendgrid_body(unsubscribe_url=UNSUBSCRIBE)["headers"] == {
        "List-Unsubscribe": f"<{UNSUBSCRIBE}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }
    assert "headers" not in _sendgrid_body()


@pytest.mark.parametrize(
    ("given", "configured", "expected"),
    [
        (None, "hello@example.com", "hello@example.com"),
        ("sam@example.com", "hello@example.com", "sam@example.com"),
        (None, "", None),
    ],
)
def test_send_email_falls_back_to_the_configured_reply_to(
    monkeypatch: pytest.MonkeyPatch,
    given: str | None,
    configured: str,
    expected: str | None,
) -> None:
    monkeypatch.setattr(email_utils, "EMAIL_CONFIGURED", True)
    monkeypatch.setattr(email_utils, "EMAIL_PROVIDER", None)
    monkeypatch.setattr(email_utils, "SENDGRID_API_KEY", "")
    monkeypatch.setattr(email_utils, "EMAIL_REPLY_TO", configured)
    smtp = MagicMock()
    monkeypatch.setattr(email_utils, "send_email_with_smtplib", smtp)

    email_utils.send_email("ada@example.com", "s", "<p>x</p>", "x", reply_to=given)

    assert smtp.call_args.kwargs["reply_to"] == expected
