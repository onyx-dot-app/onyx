from unittest.mock import MagicMock

import pytest

from onyx.email import sender


@pytest.fixture
def send(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Every rendered email the senders hand to the transport."""
    send = MagicMock()
    monkeypatch.setattr(sender, "send_rendered_email", send)
    return send
