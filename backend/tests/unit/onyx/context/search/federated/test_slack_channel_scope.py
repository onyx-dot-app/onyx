"""The connector's channel config decides which Slack results come back, with or
without the workspace channel list. Chat searches run without it."""

from collections import Counter
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from slack_sdk.errors import SlackApiError

from onyx.context.search.federated import slack_search
from onyx.context.search.models import ChunkIndexRequest, IndexFilters

_LISTED = {"search_all_channels": False, "include_dm": False}
_CHANNELS: list[dict[str, Any]] = [
    {"id": "C1", "name": "eng"},
    {"id": "C2", "name": "eng-infra"},
    {"id": "C3", "name": "hr"},
    {"id": "C4", "name": "secret", "is_private": True},
    {"id": "D1", "name": "U123"},
    {"id": "G1", "name": "mpdm-a--b-1", "is_mpim": True},
]


def _slack_client() -> MagicMock:
    """Slack returns a message from every channel, whatever the query says."""
    timestamp = str(datetime.now(UTC).timestamp())
    response = MagicMock()
    response.get.return_value = {
        "matches": [
            {
                "text": "hello",
                "permalink": f"https://acme.slack.com/archives/{channel['id']}/p1",
                "ts": timestamp,
                "channel": channel,
                "username": "alice",
                "score": 1.0,
            }
            for channel in _CHANNELS
        ]
    }
    client = MagicMock()
    client.search_messages.return_value = response
    return client


def _search(entities: dict[str, Any], available: list[str] | None) -> list[str]:
    with patch.object(slack_search, "WebClient", return_value=_slack_client()):
        result = slack_search.query_slack(
            "hello", "xoxp-test", entities=entities, available_channels=available
        )
    return [str(message.metadata["channel"]) for message in result.messages]


_ALL = [channel["name"] for channel in _CHANNELS]


@pytest.mark.parametrize("available", [None, _ALL])
@pytest.mark.parametrize(
    "entities, expected",
    [
        ({"search_all_channels": True}, _ALL),
        (
            {"search_all_channels": True, "exclude_channels": ["#ENG*", "hr"]},
            ["secret", "U123", "mpdm-a--b-1"],
        ),
        ({**_LISTED, "channels": ["#Eng"]}, ["eng"]),
        ({**_LISTED, "channels": ["eng*"]}, ["eng", "eng-infra"]),
        (
            {**_LISTED, "channels": ["eng*"], "exclude_channels": ["*-infra"]},
            ["eng"],
        ),
        ({**_LISTED, "channels": ["renamed"]}, []),
        ({**_LISTED, "channels": ["hr"], "exclude_channels": ["hr"]}, []),
        ({**_LISTED, "channels": []}, []),
    ],
)
def test_results_stay_in_the_configured_channels(
    entities: dict[str, Any], expected: list[str], available: list[str] | None
) -> None:
    assert _search(entities, available) == expected


@pytest.mark.parametrize(
    "message_types, expected",
    [
        ({}, {"eng"}),
        ({"include_dm": True}, {"eng", "U123"}),
        ({"include_group_dm": True}, {"eng", "mpdm-a--b-1"}),
        (
            {"include_dm": True, "include_group_dm": True},
            {"eng", "U123", "mpdm-a--b-1"},
        ),
        ({"include_dm": "false", "include_group_dm": "false"}, {"eng"}),
    ],
)
def test_direct_message_search_adds_no_other_channel(
    message_types: dict[str, Any], expected: set[str]
) -> None:
    """With a channel list and direct messages on, a second search runs without
    a channel filter."""
    entities = {"search_all_channels": False, "channels": ["eng"], **message_types}
    kept: list[str] = []

    def stop_after_merge(results: list[slack_search.SlackQueryResult]) -> tuple:
        for result in results:
            kept.extend(str(m.metadata["channel"]) for m in result.messages)
        return [], {}, set()

    client = _slack_client()
    with (
        patch.object(slack_search, "WebClient", return_value=client),
        patch.object(slack_search, "build_slack_queries", return_value=["hello"]),
        patch.object(
            slack_search, "merge_slack_messages", side_effect=stop_after_merge
        ),
    ):
        slack_search.slack_retrieval(
            ChunkIndexRequest(
                query="hello", filters=IndexFilters(access_control_list=None)
            ),
            "xoxp-test",
            entities=entities,
            llm=MagicMock(),
        )

    assert set(kept) == expected
    queries = {call.kwargs["query"] for call in client.search_messages.call_args_list}
    assert queries == {"hello in:#eng"} | ({"hello"} if len(expected) > 1 else set())


def test_bot_search_looks_up_each_channel_once() -> None:
    """The bot searches without the workspace channel list. Private channels and
    channels whose lookup fails stay hidden."""
    client = _slack_client()
    matches = client.search_messages.return_value.get.return_value["matches"]
    client.search_messages.return_value.get.return_value = {"matches": matches * 3}
    channels = {channel["id"]: channel for channel in _CHANNELS}

    def conversations_info(channel: str) -> MagicMock:
        if channel == "C3":
            raise SlackApiError("ratelimited", {"error": "ratelimited"})
        return MagicMock(data={"channel": {"is_channel": True, **channels[channel]}})

    client.conversations_info.side_effect = conversations_info
    with patch.object(slack_search, "WebClient", return_value=client):
        result = slack_search.query_slack("hello", "xoxp-test", bot_token="xoxb-test")

    kept = [message.metadata["channel"] for message in result.messages]
    assert "secret" not in kept and "hr" not in kept and "mpdm-a--b-1" not in kept
    assert kept[:2] == ["eng", "eng-infra"]
    assert len(kept) + len(result.filtered_channels) == 3 * len(_CHANNELS)
    lookups = Counter(
        call.kwargs["channel"] for call in client.conversations_info.mock_calls
    )
    assert lookups == dict.fromkeys(channels, 1)
