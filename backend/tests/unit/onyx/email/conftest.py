from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from onyx.email import transport
from tests.unit.fakes import FakeKvStore, fake_sent_records


@pytest.fixture
def kv(monkeypatch: pytest.MonkeyPatch) -> FakeKvStore:
    """Sent records in memory, with no lock."""
    return fake_sent_records(monkeypatch)


@pytest.fixture
def email_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Email is configured, with no archive copies and no default Reply-To.
    Each provider fixture picks its provider on top."""
    monkeypatch.setattr(transport, "EMAIL_CONFIGURED", True)
    monkeypatch.setattr(transport, "_SEND", transport.send_with_smtp)
    monkeypatch.setattr(transport, "EMAIL_ARCHIVE_BCC_ADDRESSES", ())
    monkeypatch.setattr(transport, "EMAIL_REPLY_TO", "")


@pytest.fixture
def smtp(email_on: None) -> Iterator[MagicMock]:  # noqa: ARG001
    """send_email goes through SMTP. The session is returned; its send_message
    accepts every address."""
    session = MagicMock(name="smtp_session")
    session.send_message.return_value = {}
    with patch.object(transport.smtplib, "SMTP") as smtp_cls:
        smtp_cls.return_value.__enter__.return_value = session
        yield session


@pytest.fixture
def sendgrid_post(
    email_on: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[MagicMock]:
    """send_email goes through SendGrid. The mock receives the request body."""
    monkeypatch.setattr(transport, "SENDGRID_API_KEY", "key")
    monkeypatch.setattr(transport, "_SEND", transport.send_with_sendgrid)
    post = MagicMock(return_value=SimpleNamespace(status_code=202))
    client = SimpleNamespace(
        client=SimpleNamespace(mail=SimpleNamespace(send=SimpleNamespace(post=post)))
    )
    with patch.object(transport.sendgrid, "SendGridAPIClient", return_value=client):
        yield post
