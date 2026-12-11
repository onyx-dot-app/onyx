from typing import Any, cast
from unittest.mock import MagicMock

from onyx.connectors.cross_connector_utils.miscellaneous_utils import (
    get_experts_stores_representations,
)
from onyx.connectors.models import BasicExpertInfo
from onyx.connectors.slack.connector import thread_to_doc
from onyx.connectors.slack.models import ChannelType, MessageType, ThreadType
from onyx.connectors.slack.source_operations import SlackUserInfoResponse
from onyx.connectors.slack.utils import SlackTextCleaner

_USERS: dict[str, dict[str, Any]] = {
    "U1": {
        "real_name": "Chris Weaver",
        "profile": {
            "first_name": "Chris",
            "last_name": "Weaver",
            "email": "chris@example.com",
        },
    },
    "U2": {
        "real_name": "Pat Doe",
        "profile": {"first_name": "Pat", "email": "pat@example.com"},
    },
}


def _fetch_user_info(user_id: str) -> SlackUserInfoResponse:
    user = _USERS.get(user_id)
    if user is None:
        return SlackUserInfoResponse(ok=False)
    return SlackUserInfoResponse(ok=True, user=user)


def _msg(ts: str, user: str | None) -> MessageType:
    data: dict[str, Any] = {"type": "message", "text": "hello", "ts": ts}
    if user is not None:
        data["user"] = user
    return cast(MessageType, data)


def _thread_doc_owners(thread: ThreadType) -> list[BasicExpertInfo] | None:
    slack_client = MagicMock()
    slack_client.fetch_user_info = _fetch_user_info
    channel = cast(ChannelType, {"id": "C1", "name": "random", "team": "T1"})
    doc = thread_to_doc(
        channel=channel,
        thread=thread,
        slack_cleaner=SlackTextCleaner(fetch_user_info=_fetch_user_info),
        slack_client=slack_client,
        user_cache={},
        channel_access=None,
        team_id_to_url={"T1": "https://ws.slack.com"},
    )
    return doc.primary_owners


def test_thread_starter_is_primary_owner() -> None:
    owners = _thread_doc_owners(
        [_msg("1700000000.000100", "U1"), _msg("1700000001.000100", "U2")]
    )
    assert owners is not None
    assert [o.email for o in owners] == ["chris@example.com"]
    assert get_experts_stores_representations(owners) == ["Chris Weaver"]


def test_no_owner_when_thread_starter_is_unknown() -> None:
    owners = _thread_doc_owners(
        [_msg("1700000000.000100", None), _msg("1700000001.000100", "U2")]
    )
    assert owners is None
