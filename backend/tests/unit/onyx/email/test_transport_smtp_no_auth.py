"""Regression coverage for #10682: SMTP without auth / without STARTTLS.

`send_with_smtp` must not call `starttls()` when STARTTLS is disabled
and must not call `login()` when credentials are not configured — internal
IP-whitelisted relays don't support either.
"""

from unittest.mock import MagicMock

import pytest

from onyx.email import transport


def _call_send(
    monkeypatch: pytest.MonkeyPatch, smtp: MagicMock, **overrides: object
) -> MagicMock:
    """Sets the SMTP settings, sends one email and returns the session, so the
    test can check which methods ran."""
    settings: dict[str, object] = {
        "SMTP_SERVER": "smtp.example.com",
        "SMTP_PORT": 587,
        "SMTP_USER": "u",
        "SMTP_PASS": "p",
        "SMTP_STARTTLS": True,
        **overrides,
    }
    for name, value in settings.items():
        monkeypatch.setattr(transport, name, value, raising=True)
    transport.send_email("to@example.com", "s", "<p>x</p>", "x", "from@example.com")
    return smtp


def test_default_config_calls_starttls_and_login(
    monkeypatch: pytest.MonkeyPatch, smtp: MagicMock
) -> None:
    session = _call_send(monkeypatch, smtp)
    session.starttls.assert_called_once()
    session.login.assert_called_once_with("u", "p")
    session.send_message.assert_called_once()


def test_starttls_disabled_skips_starttls(
    monkeypatch: pytest.MonkeyPatch, smtp: MagicMock
) -> None:
    session = _call_send(monkeypatch, smtp, SMTP_STARTTLS=False)
    session.starttls.assert_not_called()
    session.login.assert_called_once_with("u", "p")
    session.send_message.assert_called_once()


def test_empty_credentials_skip_login(
    monkeypatch: pytest.MonkeyPatch, smtp: MagicMock
) -> None:
    session = _call_send(monkeypatch, smtp, SMTP_USER="", SMTP_PASS="")
    session.starttls.assert_called_once()
    session.login.assert_not_called()
    session.send_message.assert_called_once()


def test_unauthenticated_relay_skips_both(
    monkeypatch: pytest.MonkeyPatch, smtp: MagicMock
) -> None:
    session = _call_send(
        monkeypatch, smtp, SMTP_USER="", SMTP_PASS="", SMTP_STARTTLS=False
    )
    session.starttls.assert_not_called()
    session.login.assert_not_called()
    session.send_message.assert_called_once()
