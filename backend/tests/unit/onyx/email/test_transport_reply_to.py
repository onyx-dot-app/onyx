"""Reply-To: the caller's address, else EMAIL_REPLY_TO, else none."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.email import transport


def _send(**kwargs: Any) -> None:
    transport.send_email(
        "sales@example.com", "s", "<p>x</p>", "x", "from@example.com", **kwargs
    )


def test_sendgrid_sets_reply_to(sendgrid_post: MagicMock) -> None:
    _send(reply_to="sam@acme.com")

    body = sendgrid_post.call_args.kwargs["request_body"]
    assert body["reply_to"] == {"email": "sam@acme.com"}


def test_sendgrid_without_reply_to_has_none(sendgrid_post: MagicMock) -> None:
    _send()

    assert "reply_to" not in sendgrid_post.call_args.kwargs["request_body"]


def test_smtp_sets_reply_to(smtp: MagicMock) -> None:
    _send(reply_to="sam@acme.com")

    assert smtp.send_message.call_args.args[0]["Reply-To"] == "sam@acme.com"


def test_smtp_without_reply_to_has_none(smtp: MagicMock) -> None:
    _send()

    assert smtp.send_message.call_args.args[0]["Reply-To"] is None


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
    smtp: MagicMock,
    given: str | None,
    configured: str,
    expected: str | None,
) -> None:
    monkeypatch.setattr(transport, "EMAIL_REPLY_TO", configured)

    _send(reply_to=given)

    assert smtp.send_message.call_args.args[0]["Reply-To"] == expected
