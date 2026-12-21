"""send_email attaches every inline image, falls back to the configured
Reply-To, and adds the one-click unsubscribe headers only when asked, with no
archive copy."""

import smtplib
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.auth import email_utils

UNSUBSCRIBE = "https://app.example.com/api/email/unsubscribe?token=abc"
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


@pytest.mark.parametrize(
    ("unsubscribe_url", "recipients"),
    [
        (None, ["ada@example.com", "archive@example.com"]),
        (UNSUBSCRIBE, ["ada@example.com"]),
    ],
)
def test_an_email_with_an_unsubscribe_link_gets_no_archive_copy(
    monkeypatch: pytest.MonkeyPatch,
    unsubscribe_url: str | None,
    recipients: list[str],
) -> None:
    """An archive reader could otherwise unsubscribe the person."""
    monkeypatch.setattr(email_utils, "EMAIL_CONFIGURED", True)
    monkeypatch.setattr(email_utils, "EMAIL_PROVIDER", None)
    monkeypatch.setattr(email_utils, "SENDGRID_API_KEY", "")
    monkeypatch.setattr(
        email_utils, "EMAIL_ARCHIVE_BCC_ADDRESSES", ("archive@example.com",)
    )
    smtp = MagicMock()
    with patch.object(email_utils.smtplib, "SMTP") as smtp_cls:
        smtp_cls.return_value.__enter__.return_value = smtp
        email_utils.send_email(
            "ada@example.com",
            "s",
            "<p>x</p>",
            "x",
            "from@example.com",
            unsubscribe_url=unsubscribe_url,
        )

    assert smtp.send_message.call_args.kwargs["to_addrs"] == recipients


class TestSmtpAnswer:
    """The send fails only when the person's own address is not accepted."""

    @pytest.fixture
    def smtp(self, monkeypatch: pytest.MonkeyPatch) -> Any:
        monkeypatch.setattr(
            email_utils, "EMAIL_ARCHIVE_BCC_ADDRESSES", ("archive@example.com",)
        )
        with patch.object(email_utils.smtplib, "SMTP") as smtp_cls:
            # A real connection lets an exception from the send through.
            smtp_cls.return_value.__exit__.return_value = False
            yield smtp_cls

    def _send(self) -> None:
        email_utils.send_email_with_smtplib(
            user_email="ada@example.com",
            subject="s",
            html_body="<p>x</p>",
            text_body="x",
            mail_from="from@example.com",
        )

    def _server(self, smtp: Any) -> MagicMock:
        return smtp.return_value.__enter__.return_value

    def test_a_refused_address_fails_the_send(self, smtp: Any) -> None:
        self._server(smtp).send_message.return_value = {
            "ada@example.com": (550, b"no such user")
        }

        with pytest.raises(smtplib.SMTPRecipientsRefused):
            self._send()

    def test_a_refused_archive_copy_does_not(self, smtp: Any) -> None:
        self._server(smtp).send_message.return_value = {
            "archive@example.com": (550, b"mailbox full")
        }

        self._send()

    @pytest.mark.parametrize(
        "close_error",
        [smtplib.SMTPResponseException(421, b"closing"), OSError("socket closed")],
        ids=["quit-refused", "socket-error"],
    )
    def test_a_failed_goodbye_after_delivery_does_not(
        self, smtp: Any, close_error: OSError
    ) -> None:
        self._server(smtp).send_message.return_value = {}
        smtp.return_value.__exit__.side_effect = close_error

        self._send()

    def test_a_failure_before_delivery_is_raised(self, smtp: Any) -> None:
        self._server(smtp).send_message.side_effect = smtplib.SMTPDataError(
            554, b"rejected"
        )

        with pytest.raises(smtplib.SMTPDataError):
            self._send()
