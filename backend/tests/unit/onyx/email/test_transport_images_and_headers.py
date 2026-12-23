"""What each mail provider gets: inline images, attached files, the Cc
addresses and the one-click unsubscribe headers."""

import base64
from email.message import Message
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from onyx.email import transport
from onyx.email.models import EmailAttachment

UNSUBSCRIBE = "https://app.example.com/api/email/unsubscribe?token=abc"
IMAGES = [("logo-light.png", b"\x89PNG-light"), ("logo-dark.png", b"\x89PNG-dark")]
LICENSE = EmailAttachment(filename="onyx-license.lic", content=b"-----BEGIN-----\n")


def _send(**kwargs: Any) -> None:
    transport.send_email(
        "ada@example.com", "s", "<p>x</p>", "x", "from@example.com", **kwargs
    )


def _message(smtp: MagicMock) -> Message:
    return smtp.send_message.call_args.args[0]


def _parts(message: Message) -> list[Message]:
    payload = message.get_payload()
    assert isinstance(payload, list)
    return [part for part in payload if isinstance(part, Message)]


def _body(sendgrid_post: MagicMock) -> dict:
    return sendgrid_post.call_args.kwargs["request_body"]


def test_smtp_attaches_each_image_under_its_content_id(smtp: MagicMock) -> None:
    _send(inline_images=IMAGES)

    images = [
        part for part in _message(smtp).walk() if part.get_content_type() == "image/png"
    ]
    assert [part["Content-ID"] for part in images] == [
        "<logo-light.png>",
        "<logo-dark.png>",
    ]
    assert [part.get_payload(decode=True) for part in images] == [
        data for _, data in IMAGES
    ]


def test_sendgrid_attaches_each_image_under_its_content_id(
    sendgrid_post: MagicMock,
) -> None:
    _send(inline_images=IMAGES)

    attachments = _body(sendgrid_post)["attachments"]
    assert {a["content_id"] for a in attachments} == {"logo-light.png", "logo-dark.png"}
    assert {a["disposition"] for a in attachments} == {"inline"}


def test_smtp_keeps_the_tree_when_nothing_is_attached(smtp: MagicMock) -> None:
    _send(inline_images=IMAGES)

    message = _message(smtp)
    assert message.get_content_type() == "multipart/alternative"
    assert [part.get_content_type() for part in _parts(message)] == [
        "text/plain",
        "multipart/related",
    ]


def test_smtp_puts_the_file_after_the_body_with_the_headers_on_top(
    smtp: MagicMock,
) -> None:
    _send(inline_images=IMAGES, attachments=[LICENSE], reply_to="sam@example.com")

    message = _message(smtp)
    body, file = _parts(message)
    assert message.get_content_type() == "multipart/mixed"
    assert body.get_content_type() == "multipart/alternative"
    assert file.get_content_type() == "application/octet-stream"
    assert file.get_content_disposition() == "attachment"
    assert file.get_filename() == "onyx-license.lic"
    assert file.get_payload(decode=True) == LICENSE.content
    assert (message["Subject"], message["To"], message["Reply-To"]) == (
        "s",
        "ada@example.com",
        "sam@example.com",
    )
    assert body["Subject"] is None


def test_sendgrid_attaches_the_file_for_download(sendgrid_post: MagicMock) -> None:
    _send(attachments=[LICENSE])

    (attachment,) = _body(sendgrid_post)["attachments"]
    assert attachment == {
        "content": base64.b64encode(LICENSE.content).decode(),
        "type": "application/octet-stream",
        "filename": "onyx-license.lic",
        "disposition": "attachment",
    }


def test_smtp_sends_a_copy_to_each_cc_address(smtp: MagicMock) -> None:
    _send(cc=["sam@example.com", " ADA@example.com ", "Sam@Example.com"])

    assert _message(smtp)["Cc"] == "sam@example.com"
    assert smtp.send_message.call_args.kwargs["to_addrs"] == [
        "ada@example.com",
        "sam@example.com",
    ]


def test_a_cc_on_a_different_domain_is_kept(smtp: MagicMock) -> None:
    """faß.de and fass.de are different domains; casefold() would merge them."""
    transport.send_email(
        "bob@fass.de", "s", "<p>x</p>", "x", "from@example.com", cc=["bob@faß.de"]
    )

    assert smtp.send_message.call_args.kwargs["to_addrs"] == [
        "bob@fass.de",
        "bob@xn--fa-hia.de",
    ]


def test_smtp_sends_non_ascii_domains_in_punycode(smtp: MagicMock) -> None:
    """A server without SMTPUTF8 refuses the whole email for one non-ASCII
    address, so the envelope and the headers use Punycode."""
    transport.send_email(
        "user@bücher.de", "s", "<p>x</p>", "x", "from@example.com", cc=["bob@faß.de"]
    )

    message = _message(smtp)
    assert smtp.send_message.call_args.kwargs["to_addrs"] == [
        "user@xn--bcher-kva.de",
        "bob@xn--fa-hia.de",
    ]
    assert (message["To"], message["Cc"]) == (
        "user@xn--bcher-kva.de",
        "bob@xn--fa-hia.de",
    )


def test_a_cc_in_punycode_is_the_recipient_again(smtp: MagicMock) -> None:
    transport.send_email(
        "alice@bücher.de",
        "s",
        "<p>x</p>",
        "x",
        "from@example.com",
        cc=["alice@xn--bcher-kva.de"],
    )

    assert smtp.send_message.call_args.kwargs["to_addrs"] == ["alice@xn--bcher-kva.de"]


def test_a_cc_address_is_not_archived_twice(
    monkeypatch: pytest.MonkeyPatch, smtp: MagicMock
) -> None:
    monkeypatch.setattr(
        transport, "EMAIL_ARCHIVE_BCC_ADDRESSES", ("sam@example.com", "a@example.com")
    )

    _send(cc=["sam@example.com"])

    assert smtp.send_message.call_args.kwargs["to_addrs"] == [
        "ada@example.com",
        "sam@example.com",
        "a@example.com",
    ]


def test_sendgrid_names_each_cc_address(sendgrid_post: MagicMock) -> None:
    _send(cc=["sam@example.com", "ada@example.com"])

    assert _body(sendgrid_post)["personalizations"][0]["cc"] == [
        {"email": "sam@example.com"}
    ]


def test_smtp_adds_the_unsubscribe_headers_only_when_asked(smtp: MagicMock) -> None:
    _send(unsubscribe_url=UNSUBSCRIBE)
    with_url = _message(smtp)
    _send()
    without = _message(smtp)

    assert with_url["List-Unsubscribe"] == f"<{UNSUBSCRIBE}>"
    assert with_url["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert without["List-Unsubscribe"] is None
    assert without["List-Unsubscribe-Post"] is None


def test_sendgrid_adds_the_unsubscribe_headers_only_when_asked(
    sendgrid_post: MagicMock,
) -> None:
    _send(unsubscribe_url=UNSUBSCRIBE)
    with_url = _body(sendgrid_post)
    _send()

    assert with_url["headers"] == {
        "List-Unsubscribe": f"<{UNSUBSCRIBE}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }
    assert "headers" not in _body(sendgrid_post)


class TestSmtpAnswer:
    """The send fails only when the person's own address is refused."""

    def test_a_refused_recipient_fails_the_send(self, smtp: MagicMock) -> None:
        smtp.send_message.return_value = {"ada@example.com": (550, b"no")}

        with pytest.raises(transport.smtplib.SMTPRecipientsRefused):
            _send(cc=["sam@example.com"])

    def test_a_refused_cc_does_not(self, smtp: MagicMock) -> None:
        smtp.send_message.return_value = {"sam@example.com": (550, b"no")}

        _send(cc=["sam@example.com"])

    def test_a_refused_archive_copy_does_not(
        self, monkeypatch: pytest.MonkeyPatch, smtp: MagicMock
    ) -> None:
        monkeypatch.setattr(
            transport, "EMAIL_ARCHIVE_BCC_ADDRESSES", ("archive@example.com",)
        )
        smtp.send_message.return_value = {"archive@example.com": (550, b"no")}

        _send()

    def test_a_failed_close_after_delivery_does_not(self, smtp: MagicMock) -> None:
        connection = cast(MagicMock, transport.smtplib.SMTP).return_value
        connection.__exit__.side_effect = transport.smtplib.SMTPServerDisconnected(
            "gone"
        )

        _send()

        smtp.send_message.assert_called_once()

    def test_a_failure_before_delivery_is_raised(self, smtp: MagicMock) -> None:
        smtp.send_message.side_effect = transport.smtplib.SMTPServerDisconnected("gone")

        with pytest.raises(transport.smtplib.SMTPServerDisconnected):
            _send()
