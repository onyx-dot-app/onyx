from collections.abc import Iterator
from email import message_from_bytes
from typing import Any
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.stub import ANY, Stubber

from onyx.email import transport
from onyx.email.models import EmailAttachment


@pytest.fixture
def ses_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    client = boto3.client(
        "sesv2",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    monkeypatch.setattr(transport, "_ses_client", client)
    monkeypatch.setattr(transport, "EMAIL_CONFIGURED", True)
    monkeypatch.setattr(transport, "EMAIL_PROVIDER", "ses")
    monkeypatch.setattr(transport, "EMAIL_REPLY_TO", "")
    monkeypatch.setattr(transport, "EMAIL_ARCHIVE_BCC_ADDRESSES", ())
    yield client


def _send(**kwargs: Any) -> None:
    transport.send_email(
        "user@example.com",
        "Welcome",
        '<p>Hi</p><img src="cid:logo.png">',
        "Hi",
        "noreply@example.com",
        **kwargs,
    )


def test_ses_request_shape_without_configuration_set(
    ses_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transport, "SES_CONFIGURATION_SET", None)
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
            _send(inline_images=[("logo.png", b"\x89PNG")], reply_to="sam@example.com")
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
    monkeypatch.setattr(transport, "SES_CONFIGURATION_SET", "onyx-events")
    monkeypatch.setattr(
        transport, "EMAIL_ARCHIVE_BCC_ADDRESSES", ("archive@example.com",)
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
    monkeypatch.setattr(transport, "SES_CONFIGURATION_SET", None)
    monkeypatch.setattr(
        transport, "EMAIL_ARCHIVE_BCC_ADDRESSES", ("archive@example.com",)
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
    monkeypatch.setattr(transport, "SES_CONFIGURATION_SET", None)
    monkeypatch.setattr(transport, "EMAIL_ARCHIVE_BCC_ADDRESSES", ("archive@faß.de",))
    with Stubber(ses_client) as stubber:
        stubber.add_response(
            "send_email",
            {"MessageId": "id-4"},
            {
                "FromEmailAddress": "Onyx <noreply@xn--mnchen-3ya.de>",
                "Destination": {
                    "ToAddresses": ["user@xn--bcher-kva.de"],
                    "CcAddresses": ["owner@xn--bcher-kva.de"],
                    "BccAddresses": ["archive@xn--fa-hia.de"],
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
            transport.send_email(
                "user@bücher.de",
                "Welcome",
                "<p>Hi</p>",
                "Hi",
                "Onyx <noreply@münchen.de>",
                reply_to="sam@bücher.de",
                cc=["owner@bücher.de"],
            )
        stubber.assert_no_pending_responses()

    message = message_from_bytes(captured["Content"]["Raw"]["Data"])
    assert message["To"] == "user@xn--bcher-kva.de"
    assert message["Cc"] == "owner@xn--bcher-kva.de"
    assert message["Reply-To"] == "sam@xn--bcher-kva.de"


def test_ses_error_is_raised(ses_client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transport, "SES_CONFIGURATION_SET", None)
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
        ("ses", "key", "send_with_ses"),
        (None, "key", "send_with_sendgrid"),
        (None, "", "send_with_smtp"),
    ],
)
def test_send_email_selects_backend(
    monkeypatch: pytest.MonkeyPatch,
    provider: str | None,
    sendgrid_key: str,
    expected: str,
) -> None:
    monkeypatch.setattr(transport, "EMAIL_CONFIGURED", True)
    monkeypatch.setattr(transport, "EMAIL_PROVIDER", provider)
    monkeypatch.setattr(transport, "SENDGRID_API_KEY", sendgrid_key)
    mocks = {
        name: MagicMock()
        for name in ("send_with_ses", "send_with_sendgrid", "send_with_smtp")
    }
    for name, mock in mocks.items():
        monkeypatch.setattr(transport, name, mock)

    transport.send_email("user@example.com", "s", "<p>x</p>", "x")

    for name, mock in mocks.items():
        assert mock.called is (name == expected)


def test_ses_sends_the_attached_file_in_the_raw_message(
    ses_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transport, "SES_CONFIGURATION_SET", None)
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        ses_client, "send_email", lambda **request: captured.update(request)
    )

    _send(attachments=[EmailAttachment(filename="onyx-license.lic", content=b"lic")])

    message = message_from_bytes(captured["Content"]["Raw"]["Data"])
    (file,) = [part for part in message.walk() if part.get_filename()]
    assert file.get_filename() == "onyx-license.lic"
    assert file.get_payload(decode=True) == b"lic"
