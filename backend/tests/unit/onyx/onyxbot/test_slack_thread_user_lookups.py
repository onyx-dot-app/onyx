"""read_slack_thread looks up each distinct Slack user one time per read."""

from collections import Counter
from typing import Any
from unittest.mock import MagicMock

import pytest
from slack_sdk.errors import SlackApiError
from slack_sdk.web import SlackResponse

from onyx.onyxbot.slack import utils
from onyx.onyxbot.slack.models import ThreadMessage

_USERS: dict[str, dict[str, Any]] = {
    "U1": {"real_name": "Ann"},
    "U2": {"real_name": "Bo"},
    "U_NO_NAME": {},
    "U_CI_BOT": {"real_name": "CI Bot"},
    "U_NO_NAME_BOT": {},
}


def _response(data: dict[str, Any]) -> SlackResponse:
    return SlackResponse(
        client=None,
        http_verb="POST",
        api_url="",
        req_args={},
        data=data,
        headers={},
        status_code=200,
    )


def _client(messages: list[dict[str, Any]]) -> MagicMock:
    client = MagicMock()
    client.conversations_replies.return_value = _response(
        {"ok": True, "messages": messages}
    )
    client.users_info.side_effect = lambda user: _response(
        {"ok": True, "user": _USERS[user]}
    )
    return client


def _read(client: MagicMock) -> list[ThreadMessage]:
    return utils.read_slack_thread("tenant", 1, "C1", "1.0", client)


@pytest.fixture(autouse=True)
def _bot_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        utils, "get_onyx_bot_auth_ids", lambda *_args, **_kwargs: ("U_ONYX", "B_ONYX")
    )


def test_each_user_is_looked_up_once_per_read() -> None:
    people = [{"user": user, "text": "hi"} for user in ("U1", "U2", "U_NO_NAME")]
    bots = [
        {"user": user, "bot_id": "B_OTHER", "text": "built"}
        for user in ("U_CI_BOT", "U_NO_NAME_BOT")
    ]
    client = _client((people + bots) * 3)

    senders = [message.sender for message in _read(client)]

    assert senders == ["Ann", "Bo", "Unknown User", "CI Bot", "Unknown Bot"] * 3
    lookups = Counter(call.kwargs["user"] for call in client.users_info.mock_calls)
    assert lookups == dict.fromkeys(_USERS, 1)

    _read(client)
    assert client.users_info.call_count == 2 * len(_USERS)


def test_user_on_two_pages_is_looked_up_once() -> None:
    page = {"ok": True, "messages": [{"user": "U1", "text": "hi"}]}
    client = _client([])
    client.conversations_replies.side_effect = [
        _response({**page, "response_metadata": {"next_cursor": "next"}}),
        _response(page),
    ]

    assert [message.sender for message in _read(client)] == ["Ann", "Ann"]
    assert client.users_info.call_count == 1


def test_failed_lookup_still_ends_the_read() -> None:
    client = _client([{"user": "U1", "text": "hi"}] * 3)
    client.users_info.side_effect = SlackApiError(
        "user_not_found", {"error": "user_not_found"}
    )

    with pytest.raises(SlackApiError):
        _read(client)
    assert client.users_info.call_count == 1
