import logging

import pytest

from onyx.server.query_and_chat.models import SendMessageRequest


def test_a_send_keeps_a_known_timezone_and_uses_utc_for_others() -> None:
    """A name that the server does not know, or no name, uses UTC, so a
    client's unusual zone never fails the chat and the date in the prompt is
    on the clock of the tasks that the chat creates."""
    assert (
        SendMessageRequest(message="hi", timezone="America/Los_Angeles").timezone
        == "America/Los_Angeles"
    )
    assert SendMessageRequest(message="hi", timezone="Mars/Base").timezone == "UTC"
    assert SendMessageRequest(message="hi", timezone=None).timezone == "UTC"
    assert SendMessageRequest(message="hi").timezone == "UTC"


def test_an_unknown_timezone_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        SendMessageRequest(message="hi", timezone="Mars/Base")
        SendMessageRequest(message="hi")
    assert [record.getMessage() for record in caplog.records] == [
        "Unknown chat time zone 'Mars/Base'; the chat uses UTC"
    ]
