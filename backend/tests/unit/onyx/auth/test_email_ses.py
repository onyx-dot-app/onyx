from collections.abc import Iterator
from email import message_from_bytes
from typing import Any
from unittest.mock import patch

import boto3
import pytest
from botocore.stub import ANY, Stubber

from onyx.auth import email_utils


@pytest.fixture
def ses_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    client = boto3.client(
        "sesv2",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    monkeypatch.setattr(email_utils, "_ses_client", client)
    monkeypatch.setattr(email_utils, "EMAIL_ARCHIVE_BCC_ADDRESSES", ())
    yield client


def _send(**kwargs: Any) -> None:
    email_utils.send_email_with_ses(
        user_email="user@example.com",
        subject="Welcome",
        html_body='<p>Hi</p><img src="cid:logo.png">',
        text_body="Hi",
        mail_from="noreply@example.com",
        **kwargs,
    )


def test_ses_request_shape_without_configuration_set(
    ses_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(email_utils, "SES_CONFIGURATION_SET", None)
    with Stubber(ses_client) as stubber:
        stubber.add_response(
            "send_email",
            {"MessageId": "id-1"},
            {
                "FromEmailAddress": "noreply@example.com",
                "Destination": {"ToAddresses": ["user@example.com"]},
                "Content": {"Raw": {"Data": ANY}},
            },
        )
        captured: dict[str, Any] = {}
        original = ses_client.send_email

        def capture(**request: Any) -> Any:
            captured.update(request)
            return original(**request)

        with patch.object(ses_client, "send_email", side_effect=capture):
            _send(inline_png=("logo.png", b"\x89PNG"), reply_to="sam@example.com")
        stubber.assert_no_pending_responses()

    message = message_from_bytes(captured["Content"]["Raw"]["Data"])
    assert message["From"] == "noreply@example.com"
    assert message["To"] == "user@example.com"
    assert message["Reply-To"] == "sam@example.com"
    content_types = {part.get_content_type() for part in message.walk()}
    assert {"text/plain", "text/html", "image/png"} <= content_types


def test_ses_request_has_configuration_set_and_archive_bcc(
    ses_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(email_utils, "SES_CONFIGURATION_SET", "onyx-events")
    monkeypatch.setattr(
        email_utils, "EMAIL_ARCHIVE_BCC_ADDRESSES", ("archive@example.com",)
    )
    with Stubber(ses_client) as stubber:
        stubber.add_response(
            "send_email",
            {"MessageId": "id-2"},
            {
                "FromEmailAddress": "noreply@example.com",
                "Destination": {
                    "ToAddresses": ["user@example.com"],
                    "BccAddresses": ["archive@example.com"],
                },
                "Content": {"Raw": {"Data": ANY}},
                "ConfigurationSetName": "onyx-events",
            },
        )
        _send()
        stubber.assert_no_pending_responses()


def test_ses_request_omits_archive_bcc_when_archive_is_false(
    ses_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(email_utils, "SES_CONFIGURATION_SET", None)
    monkeypatch.setattr(
        email_utils, "EMAIL_ARCHIVE_BCC_ADDRESSES", ("archive@example.com",)
    )
    with Stubber(ses_client) as stubber:
        stubber.add_response(
            "send_email",
            {"MessageId": "id-3"},
            {
                "FromEmailAddress": "noreply@example.com",
                "Destination": {"ToAddresses": ["user@example.com"]},
                "Content": {"Raw": {"Data": ANY}},
            },
        )
        _send(archive=False)
        stubber.assert_no_pending_responses()


def test_ses_request_uses_punycode_for_non_ascii_domains(
    ses_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(email_utils, "SES_CONFIGURATION_SET", None)
    monkeypatch.setattr(
        email_utils, "EMAIL_ARCHIVE_BCC_ADDRESSES", ("archive@bücher.de",)
    )
    with Stubber(ses_client) as stubber:
        stubber.add_response(
            "send_email",
            {"MessageId": "id-4"},
            {
                "FromEmailAddress": "Onyx <noreply@xn--mnchen-3ya.de>",
                "Destination": {
                    "ToAddresses": ["user@xn--bcher-kva.de"],
                    "BccAddresses": ["archive@xn--bcher-kva.de"],
                },
                "Content": {"Raw": {"Data": ANY}},
            },
        )
        captured: dict[str, Any] = {}
        original = ses_client.send_email

        def capture(**request: Any) -> Any:
            captured.update(request)
            return original(**request)

        with patch.object(ses_client, "send_email", side_effect=capture):
            email_utils.send_email_with_ses(
                user_email="user@bücher.de",
                subject="Welcome",
                html_body="<p>Hi</p>",
                text_body="Hi",
                mail_from="Onyx <noreply@münchen.de>",
                reply_to="sam@bücher.de",
            )
        stubber.assert_no_pending_responses()

    message = message_from_bytes(captured["Content"]["Raw"]["Data"])
    assert message["To"] == "user@xn--bcher-kva.de"
    assert message["Reply-To"] == "sam@xn--bcher-kva.de"


def test_ses_error_is_raised(ses_client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(email_utils, "SES_CONFIGURATION_SET", None)
    with Stubber(ses_client) as stubber:
        stubber.add_client_error(
            "send_email",
            service_error_code="MessageRejected",
            service_message="Email address is not verified.",
        )
        with pytest.raises(ses_client.exceptions.MessageRejected):
            _send()


@pytest.mark.parametrize(
    ("provider", "sendgrid_key", "expected"),
    [
        ("ses", "key", "send_email_with_ses"),
        (None, "key", "send_email_with_sendgrid"),
        (None, "", "send_email_with_smtplib"),
    ],
)
def test_send_email_selects_backend(
    monkeypatch: pytest.MonkeyPatch,
    provider: str | None,
    sendgrid_key: str,
    expected: str,
) -> None:
    monkeypatch.setattr(email_utils, "EMAIL_CONFIGURED", True)
    monkeypatch.setattr(email_utils, "EMAIL_PROVIDER", provider)
    monkeypatch.setattr(email_utils, "SENDGRID_API_KEY", sendgrid_key)
    backends = {
        name: patch.object(email_utils, name)
        for name in (
            "send_email_with_ses",
            "send_email_with_sendgrid",
            "send_email_with_smtplib",
        )
    }
    mocks = {name: p.start() for name, p in backends.items()}
    try:
        email_utils.send_email("user@example.com", "s", "<p>x</p>", "x")
    finally:
        for p in backends.values():
            p.stop()
    for name, mock in mocks.items():
        assert mock.called is (name == expected)
