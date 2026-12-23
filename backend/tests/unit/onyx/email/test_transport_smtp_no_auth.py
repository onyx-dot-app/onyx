"""Regression coverage for #10682: SMTP without auth / without STARTTLS.

`send_with_smtp` must not call `starttls()` when STARTTLS is disabled
and must not call `login()` when credentials are not configured — internal
IP-whitelisted relays don't support either.
"""

from unittest.mock import MagicMock, patch

import pytest

from onyx.email import transport
from onyx.email.models import OutgoingEmail


def _smtp_with_mock_session() -> tuple[MagicMock, MagicMock]:
    """Build a context-manager mock for smtplib.SMTP whose __enter__ returns a
    fresh MagicMock session — that session is what receives starttls / login /
    send_message calls inside the `with` block."""
    session = MagicMock(name="smtp_session")
    session.send_message.return_value = {}
    smtp_cls = MagicMock(name="smtp_cls")
    smtp_cls.return_value.__enter__.return_value = session
    return smtp_cls, session


def _call_send(monkeypatch: pytest.MonkeyPatch, **overrides: object) -> MagicMock:
    """Patch the module-level SMTP config knobs, mock smtplib.SMTP, invoke
    send_with_smtp, and return the session mock so the test can
    assert which methods fired."""
    defaults: dict[str, object] = {
        "SMTP_SERVER": "smtp.example.com",
        "SMTP_PORT": 587,
        "SMTP_USER": "u",
        "SMTP_PASS": "p",
        "SMTP_STARTTLS": True,
    }
    defaults.update(overrides)
    for name, value in defaults.items():
        monkeypatch.setattr(transport, name, value, raising=True)

    smtp_cls, session = _smtp_with_mock_session()
    with patch.object(transport.smtplib, "SMTP", smtp_cls):
        transport.send_with_smtp(
            OutgoingEmail(
                recipient="to@example.com",
                mail_from="from@example.com",
                subject="s",
                html="<p>x</p>",
                text="x",
            )
        )
    return session


def test_default_config_calls_starttls_and_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _call_send(monkeypatch)
    session.starttls.assert_called_once()
    session.login.assert_called_once_with("u", "p")
    session.send_message.assert_called_once()


def test_starttls_disabled_skips_starttls(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _call_send(monkeypatch, SMTP_STARTTLS=False)
    session.starttls.assert_not_called()
    session.login.assert_called_once_with("u", "p")
    session.send_message.assert_called_once()


def test_empty_credentials_skip_login(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _call_send(monkeypatch, SMTP_USER="", SMTP_PASS="")
    session.starttls.assert_called_once()
    session.login.assert_not_called()
    session.send_message.assert_called_once()


def test_unauthenticated_relay_skips_both(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _call_send(monkeypatch, SMTP_USER="", SMTP_PASS="", SMTP_STARTTLS=False)
    session.starttls.assert_not_called()
    session.login.assert_not_called()
    session.send_message.assert_called_once()
