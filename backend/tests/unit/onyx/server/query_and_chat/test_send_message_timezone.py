from onyx.server.query_and_chat.models import SendMessageRequest


def test_a_send_keeps_a_known_timezone_and_drops_an_unknown_one() -> None:
    """A name that the server does not know counts as no time zone (UTC), so a
    client's unusual zone never fails the chat."""
    assert (
        SendMessageRequest(message="hi", timezone="America/Los_Angeles").timezone
        == "America/Los_Angeles"
    )
    assert SendMessageRequest(message="hi", timezone="Mars/Base").timezone is None
    assert SendMessageRequest(message="hi").timezone is None
