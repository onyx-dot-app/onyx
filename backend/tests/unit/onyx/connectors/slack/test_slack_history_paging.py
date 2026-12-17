"""An index run reads every page of a channel's history in its window. Slack
returns the newest page of a time range first, so the next page ends at the
oldest message that the run has read."""

from collections.abc import Iterator
from typing import Any, cast
from unittest.mock import MagicMock

from onyx.connectors.models import ConnectorFailure, Document, HierarchyNode
from onyx.connectors.slack.connector import (
    SlackCheckpoint,
    SlackConnector,
    _WorkspaceMetadata,
)
from onyx.connectors.slack.models import ChannelType
from onyx.connectors.slack.source_operations import (
    SlackChannelInfoResponse,
    SlackChannelsPage,
    SlackHistoryPage,
    SlackResponseMetadata,
    SlackSourceOperations,
    SlackUserInfoResponse,
)

_START = 1_700_000_000.0
_END = 2_000_000_000.0
_PAGE_SIZE = 2
_MAX_STEPS = 20

_Yielded = Document | ConnectorFailure | HierarchyNode

_CHANNEL: dict[str, Any] = {
    "id": "C1",
    "name": "general",
    "is_member": True,
    "is_private": False,
    "is_archived": False,
    "created": 1_600_000_000,
}


def _ts(index: int) -> str:
    return f"{1_800_000_000 + index}.000100"


def _gateway(message_count: int) -> MagicMock:
    """A gateway with one channel of ``message_count`` messages. Its history
    call pages as Slack does: the newest messages between ``oldest`` and
    ``latest`` first, without the bounds, and a cursor when older ones are
    left."""
    messages = [
        {"user": "U1", "text": f"message {index}", "ts": _ts(index)}
        for index in range(message_count)
    ]
    gateway = MagicMock(spec=SlackSourceOperations)
    gateway.list_channels.side_effect = lambda **kwargs: iter(
        [
            SlackChannelsPage(
                channels=[_CHANNEL]
                if "public_channel" in kwargs["channel_types"]
                else []
            )
        ]
    )
    gateway.fetch_channel_info.return_value = SlackChannelInfoResponse(channel=_CHANNEL)

    def history(
        *, oldest: str | None, latest: str | None, **_kwargs: Any
    ) -> Iterator[SlackHistoryPage]:
        in_range = [
            message
            for message in messages
            if (oldest is None or float(message["ts"]) > float(oldest))
            and (latest is None or float(message["ts"]) < float(latest))
        ]
        newest_first = sorted(in_range, key=lambda m: float(m["ts"]), reverse=True)
        page = newest_first[:_PAGE_SIZE]
        yield SlackHistoryPage(
            messages=page,
            response_metadata=SlackResponseMetadata(
                next_cursor="more" if len(newest_first) > _PAGE_SIZE else ""
            ),
        )

    gateway.fetch_channel_history.side_effect = history
    gateway.fetch_user_info.return_value = SlackUserInfoResponse(
        ok=True, user={"real_name": "Ann", "profile": {"email": "ann@acme.test"}}
    )
    return gateway


def _connector(gateway: MagicMock) -> SlackConnector:
    connector = SlackConnector(use_redis=False)
    connector.slack_client = gateway
    connector.text_cleaner = MagicMock()
    connector.text_cleaner.index_clean.side_effect = lambda text: text
    connector._workspace_metadata = _WorkspaceMetadata(
        url="https://acme.slack.com", is_grid=False, team_ids=["T1"]
    )
    return connector


def _run(connector: SlackConnector, checkpoint: SlackCheckpoint) -> list[_Yielded]:
    yielded: list[_Yielded] = []
    for _ in range(_MAX_STEPS):
        if not checkpoint.has_more:
            return yielded
        generator = connector.load_from_checkpoint(_START, _END, checkpoint)
        while True:
            try:
                yielded.append(next(generator))
            except StopIteration as stop:
                checkpoint = stop.value
                break
    raise AssertionError("The run did not end.")


def _message_ts(yielded: list[_Yielded]) -> list[str]:
    return sorted(
        item.id.split("__")[-1] for item in yielded if isinstance(item, Document)
    )


def _history_bounds(gateway: MagicMock) -> list[tuple[str | None, str | None]]:
    return [
        (call.kwargs["oldest"], call.kwargs["latest"])
        for call in gateway.fetch_channel_history.mock_calls
    ]


def test_a_run_reads_every_page_of_a_channel() -> None:
    gateway = _gateway(message_count=5)
    connector = _connector(gateway)

    yielded = _run(connector, connector.build_dummy_checkpoint())

    assert [item for item in yielded if isinstance(item, ConnectorFailure)] == []
    assert _message_ts(yielded) == [_ts(index) for index in range(5)]
    # Each page ends at the oldest message of the page before it.
    assert _history_bounds(gateway) == [
        (str(_START), str(_END)),
        (str(_START), _ts(3)),
        (str(_START), _ts(1)),
    ]


def test_a_run_resumes_a_channel_below_the_oldest_message_that_it_read() -> None:
    gateway = _gateway(message_count=5)
    connector = _connector(gateway)
    checkpoint = connector.build_dummy_checkpoint()
    for _ in range(2):  # The channel list, then the first page.
        generator = connector.load_from_checkpoint(_START, _END, checkpoint)
        while True:
            try:
                next(generator)
            except StopIteration as stop:
                checkpoint = stop.value
                break
    assert checkpoint.channel_completion_map == {"C1": _ts(3)}

    yielded = _run(_connector(gateway), checkpoint)

    assert _message_ts(yielded) == [_ts(index) for index in range(3)]


def test_a_checkpoint_of_the_older_paging_loses_no_message() -> None:
    """Before this rule, the checkpoint held the newest message of the first
    page, and the next call asked for messages after it."""
    gateway = _gateway(message_count=5)
    connector = _connector(gateway)
    checkpoint = connector.build_dummy_checkpoint()
    checkpoint.channel_ids = ["C1"]
    checkpoint.current_channel = cast(ChannelType, _CHANNEL)
    checkpoint.channel_completion_map = {"C1": _ts(4)}

    yielded = _run(connector, checkpoint)

    assert _message_ts(yielded) == [_ts(index) for index in range(4)]
