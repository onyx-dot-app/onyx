"""The archive copies: hidden, never twice, and never for an email that is a
credential or carries an unsubscribe link."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.email import transport


def _send(**kwargs: Any) -> None:
    transport.send_email(
        "to@example.com", "s", "<p>x</p>", "x", "from@example.com", **kwargs
    )


def test_sendgrid_bccs_each_archive_address_once(
    monkeypatch: pytest.MonkeyPatch, sendgrid_post: MagicMock
) -> None:
    monkeypatch.setattr(
        transport,
        "EMAIL_ARCHIVE_BCC_ADDRESSES",
        ("archive@example.com", "to@example.com", "ARCHIVE@example.com"),
    )

    _send()

    request_body = sendgrid_post.call_args.kwargs["request_body"]
    assert request_body["personalizations"][0]["bcc"] == [
        {"email": "archive@example.com"}
    ]


def test_an_email_kept_out_of_the_archive_has_no_bcc(
    monkeypatch: pytest.MonkeyPatch, sendgrid_post: MagicMock
) -> None:
    monkeypatch.setattr(
        transport, "EMAIL_ARCHIVE_BCC_ADDRESSES", ("archive@example.com",)
    )

    _send(archive=False)

    request_body = sendgrid_post.call_args.kwargs["request_body"]
    assert "bcc" not in request_body["personalizations"][0]


def test_smtp_sends_archive_copies_without_a_header(
    monkeypatch: pytest.MonkeyPatch, smtp: MagicMock
) -> None:
    monkeypatch.setattr(
        transport,
        "EMAIL_ARCHIVE_BCC_ADDRESSES",
        ("archive@example.com", "to@example.com", "ARCHIVE@example.com"),
    )

    _send()

    message = smtp.send_message.call_args.args[0]
    assert message["Cc"] is None
    assert message["Bcc"] is None
    assert smtp.send_message.call_args.kwargs["to_addrs"] == [
        "to@example.com",
        "archive@example.com",
    ]


@pytest.mark.parametrize(
    "kept_out",
    [
        {"archive": False},
        # An archive reader could otherwise unsubscribe the person.
        {"unsubscribe_url": "https://app.example.com/api/email/unsubscribe?token=a"},
    ],
)
def test_smtp_sends_no_archive_copy_of_an_email_kept_out(
    monkeypatch: pytest.MonkeyPatch, smtp: MagicMock, kept_out: dict[str, Any]
) -> None:
    monkeypatch.setattr(
        transport, "EMAIL_ARCHIVE_BCC_ADDRESSES", ("archive@example.com",)
    )

    _send(**kept_out)

    assert smtp.send_message.call_args.kwargs["to_addrs"] == ["to@example.com"]
