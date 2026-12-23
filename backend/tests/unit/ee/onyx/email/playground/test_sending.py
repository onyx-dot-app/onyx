"""A playground email sent from a request never fails the request, and nothing
is sent while playground emails are off."""

from unittest.mock import MagicMock

import pytest

from ee.onyx.email.playground import sending
from ee.onyx.email.playground.catalog import READY
from ee.onyx.email.playground.sending import send_quietly


@pytest.fixture
def send(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    send = MagicMock()
    monkeypatch.setattr(sending, "send_required_email", send)
    monkeypatch.setattr(sending, "PLAYGROUND_EMAILS_ON", True)
    return send


@pytest.mark.asyncio
async def test_sends_the_email(send: MagicMock) -> None:
    await send_quietly("a@acme.com", READY)

    send.assert_called_once_with("a@acme.com", READY, {})


@pytest.mark.asyncio
async def test_a_failed_send_is_swallowed(send: MagicMock) -> None:
    send.side_effect = ConnectionError("smtp down")

    await send_quietly("a@acme.com", READY)


@pytest.mark.asyncio
async def test_nothing_is_sent_while_emails_are_off(
    send: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sending, "PLAYGROUND_EMAILS_ON", False)

    await send_quietly("a@acme.com", READY)

    send.assert_not_called()
