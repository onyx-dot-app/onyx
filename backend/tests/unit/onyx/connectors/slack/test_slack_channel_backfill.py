"""A backfill of channels that are new on the pair reads only those channels,
opened by id with no channel listing and no Org Admin search. A channel that
left the scope after the request is skipped, so one closed channel cannot fail
every retry. The channel node, whose first link to a pair queues that
backfill, goes out only for a channel that the bot reads."""

from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest

from onyx.access.models import ExternalAccess
from onyx.configs.constants import DocumentSource
from onyx.connectors.factory import source_new_parent_backfill
from onyx.connectors.models import ConnectorFailure, Document, HierarchyNode
from onyx.connectors.slack.connector import (
    SlackCheckpoint,
    SlackConnector,
    _channel_to_hierarchy_node,
    _OrgAdminState,
    _WorkspaceMetadata,
)
from onyx.connectors.slack.models import ChannelType
from onyx.connectors.slack.source_operations import (
    SlackApiError,
    SlackChannelInfoResponse,
    SlackHistoryPage,
    SlackResponseMetadata,
    SlackSourceOperations,
)
from onyx.db.enums import HierarchyNodeType

_START = 1_700_000_000.0
_END = 2_000_000_000.0
_MAX_STEPS = 20

_Yielded = Document | ConnectorFailure | HierarchyNode


def _channel(channel_id: str, name: str, **fields: Any) -> dict[str, Any]:
    return {
        "id": channel_id,
        "name": name,
        "is_member": True,
        "is_private": True,
        "is_archived": False,
        "created": 1_600_000_000,
        **fields,
    }


def _slack_error(error: str) -> SlackApiError:
    return SlackApiError("slack api error", {"ok": False, "error": error})


def _gateway(*channels: dict[str, Any]) -> MagicMock:
    """A gateway whose ``conversations.info`` shows ``channels`` and hides
    every other channel, as Slack hides a private channel from a bot that is
    not in it. The channels hold no message."""
    by_id = {channel["id"]: channel for channel in channels}
    gateway = MagicMock(spec=SlackSourceOperations)

    def channel_info(channel_id: str) -> SlackChannelInfoResponse:
        if channel_id not in by_id:
            raise _slack_error("channel_not_found")
        return SlackChannelInfoResponse(channel=by_id[channel_id])

    gateway.fetch_channel_info.side_effect = channel_info
    gateway.fetch_channel_history.side_effect = lambda **_kwargs: iter(
        [SlackHistoryPage(messages=[])]
    )
    return gateway


def _connector(gateway: MagicMock, **config: Any) -> SlackConnector:
    connector = SlackConnector(use_redis=False, **config)
    connector.slack_client = gateway
    connector.text_cleaner = MagicMock()
    connector._workspace_metadata = _WorkspaceMetadata(
        url="https://acme.slack.com",
        is_grid=True,
        team_ids=["T1"],
        org_admin=_OrgAdminState(configured=True, bot_user_id="UBOT"),
    )
    return connector


def _step(
    connector: SlackConnector, checkpoint: SlackCheckpoint, perm_sync: bool = False
) -> tuple[list[_Yielded], SlackCheckpoint]:
    load = (
        connector.load_from_checkpoint_with_perm_sync
        if perm_sync
        else connector.load_from_checkpoint
    )
    generator = load(_START, _END, checkpoint)
    yielded: list[_Yielded] = []
    while True:
        try:
            yielded.append(next(generator))
        except StopIteration as stop:
            return yielded, stop.value


def _run(
    connector: SlackConnector, checkpoint: SlackCheckpoint, perm_sync: bool = False
) -> tuple[list[_Yielded], SlackCheckpoint]:
    """Runs every step of an attempt from ``checkpoint``."""
    yielded, checkpoint = _step(connector, checkpoint, perm_sync)
    for _ in range(_MAX_STEPS):
        if not checkpoint.has_more:
            return yielded, checkpoint
        more, checkpoint = _step(connector, checkpoint, perm_sync)
        yielded.extend(more)
    raise AssertionError("The run did not end.")


def _read_channel_ids(gateway: MagicMock) -> list[str]:
    return [
        call.kwargs["channel_id"] for call in gateway.fetch_channel_history.mock_calls
    ]


def _node_ids(yielded: list[_Yielded]) -> list[str]:
    return [item.raw_node_id for item in yielded if isinstance(item, HierarchyNode)]


def test_slack_asks_for_a_backfill_of_new_channels() -> None:
    backfill = source_new_parent_backfill(DocumentSource.SLACK, covered_from=None)

    assert backfill is not None
    assert backfill.node_type == HierarchyNodeType.CHANNEL


def test_a_backfill_reads_only_its_channels_from_the_window_start() -> None:
    gateway = _gateway(_channel("G1", "secret"), _channel("G2", "plans"))
    connector = _connector(gateway)

    yielded, checkpoint = _run(
        connector, connector.build_parent_backfill_checkpoint(["G1", "G2"])
    )

    gateway.list_channels.assert_not_called()
    gateway.search_org_private_channels.assert_not_called()
    gateway.add_user_to_org_channel.assert_not_called()
    assert _read_channel_ids(gateway) == ["G1", "G2"]
    assert {
        (call.kwargs["oldest"], call.kwargs["latest"])
        for call in gateway.fetch_channel_history.mock_calls
    } == {(str(_START), str(_END))}
    assert _node_ids(yielded) == ["G1", "G2"]
    assert set(checkpoint.channel_completion_map) == {"G1", "G2"}


@pytest.mark.parametrize(
    ("closed_channel", "config"),
    [
        pytest.param(None, {}, id="hidden-from-the-bot"),
        pytest.param(_channel("G1", "secret", is_archived=True), {}, id="archived"),
        pytest.param(
            _channel("G1", "secret", is_member=False), {}, id="bot-not-a-member"
        ),
        pytest.param(
            _channel("G1", "secret"), {"exclude_channels": ["secret"]}, id="excluded"
        ),
        pytest.param(
            _channel("G1", "secret"), {"channels": ["plans"]}, id="not-included"
        ),
    ],
)
def test_a_backfill_skips_a_channel_that_left_the_scope(
    closed_channel: dict[str, Any] | None, config: dict[str, Any]
) -> None:
    channels = [_channel("G2", "plans")]
    if closed_channel is not None:
        channels.append(closed_channel)
    gateway = _gateway(*channels)
    connector = _connector(gateway, **config)

    yielded, checkpoint = _run(
        connector, connector.build_parent_backfill_checkpoint(["G1", "G2"])
    )

    assert _read_channel_ids(gateway) == ["G2"]
    assert _node_ids(yielded) == ["G2"]
    assert set(checkpoint.channel_completion_map) == {"G1", "G2"}
    assert not any(isinstance(item, ConnectorFailure) for item in yielded)


def test_a_backfill_asks_slack_for_each_channel_one_time() -> None:
    """A backfill can have a hundred channels. It reads each one when it gets
    to it, so its first step is one request and not one for each channel."""
    channel_ids = ["G1", "G2", "G3"]
    gateway = _gateway(
        *(_channel(channel_id, channel_id.lower()) for channel_id in channel_ids)
    )
    connector = _connector(gateway)

    _, checkpoint = _step(
        connector, connector.build_parent_backfill_checkpoint(channel_ids)
    )
    assert gateway.fetch_channel_info.call_count == 1

    _run(connector, checkpoint)
    assert [
        call.kwargs.get("channel_id") or call.args[0]
        for call in gateway.fetch_channel_info.mock_calls
    ] == channel_ids


@pytest.mark.parametrize(
    "later_state",
    [
        pytest.param(None, id="hidden-from-the-bot"),
        pytest.param({"is_archived": True}, id="archived"),
        pytest.param({"is_member": False}, id="bot-not-a-member"),
        pytest.param({"name": "closed"}, id="renamed-out-of-the-filters"),
    ],
)
def test_a_backfill_skips_a_channel_that_left_the_scope_after_the_run_started(
    later_state: dict[str, Any] | None,
) -> None:
    """G2 changed while the run read G1. A backfill can read for hours before
    it opens a channel."""
    channels = {
        channel_id: _channel(channel_id, channel_id.lower())
        for channel_id in ("G1", "G2", "G3")
    }
    gateway = _gateway(*channels.values())
    connector = _connector(gateway, exclude_channels=["closed"])
    _, checkpoint = _step(
        connector, connector.build_parent_backfill_checkpoint(["G1", "G2", "G3"])
    )
    assert checkpoint.channel_ids == ["G1", "G2", "G3"]
    if later_state is None:
        del channels["G2"]
    else:
        channels["G2"] = {**channels["G2"], **later_state}

    def channel_info(channel_id: str) -> SlackChannelInfoResponse:
        if channel_id not in channels:
            raise _slack_error("channel_not_found")
        return SlackChannelInfoResponse(channel=channels[channel_id])

    gateway.fetch_channel_info.side_effect = channel_info

    yielded, checkpoint = _run(connector, checkpoint)

    assert [item for item in yielded if isinstance(item, ConnectorFailure)] == []
    assert _read_channel_ids(gateway) == ["G1", "G3"]
    assert _node_ids(yielded) == ["G1", "G3"]
    assert checkpoint.has_more is False


def _hide_after_the_first_page(gateway: MagicMock, channel_id: str) -> None:
    """Slack shows one page of ``channel_id`` that has a next page, and then
    hides the channel: it was deleted, or the bot left it."""
    pages_read: list[str] = []

    def history(**kwargs: Any) -> Iterator[SlackHistoryPage]:
        if kwargs["channel_id"] != channel_id:
            return iter([SlackHistoryPage(messages=[])])
        if pages_read:
            raise _slack_error("channel_not_found")
        pages_read.append(channel_id)
        return iter(
            [
                SlackHistoryPage(
                    messages=[{"ts": "1700000001.000100", "subtype": "channel_join"}],
                    response_metadata=SlackResponseMetadata(next_cursor="more"),
                )
            ]
        )

    gateway.fetch_channel_history.side_effect = history


def test_a_backfill_skips_the_rest_of_a_channel_that_slack_hides_between_pages() -> (
    None
):
    gateway = _gateway(_channel("G1", "secret"), _channel("G2", "plans"))
    _hide_after_the_first_page(gateway, "G1")
    connector = _connector(gateway)

    yielded, checkpoint = _run(
        connector, connector.build_parent_backfill_checkpoint(["G1", "G2"])
    )

    assert [item for item in yielded if isinstance(item, ConnectorFailure)] == []
    assert _read_channel_ids(gateway) == ["G1", "G1", "G2"]
    assert _node_ids(yielded) == ["G1", "G2"]
    assert checkpoint.has_more is False


def test_an_update_run_fails_on_a_channel_that_slack_hides_between_pages() -> None:
    """Only a backfill of new channels skips it."""
    channels = [_channel("G1", "secret"), _channel("G2", "plans")]
    gateway = _gateway(*channels)
    _hide_after_the_first_page(gateway, "G1")
    connector = _connector(gateway)
    checkpoint = connector.build_dummy_checkpoint()
    checkpoint.channel_ids = ["G1", "G2"]
    checkpoint.current_channel = cast(ChannelType, channels[0])
    first_page, checkpoint = _step(connector, checkpoint)
    assert [type(item) for item in first_page] == [HierarchyNode]

    yielded, checkpoint = _step(connector, checkpoint)

    assert [type(item) for item in yielded] == [ConnectorFailure]
    assert checkpoint.current_channel is not None
    assert checkpoint.current_channel["id"] == "G1"


def _access_read_that_fails_for(channel_id: str, error: str) -> Any:
    """Patches the access read of a channel. For ``channel_id`` Slack answers
    ``error``, as it does when the channel closes after the run opened it."""

    def channel_access(channel: dict[str, Any], **_kwargs: Any) -> ExternalAccess:
        if channel["id"] == channel_id:
            raise _slack_error(error)
        return ExternalAccess(
            external_user_emails={"member@example.com"},
            external_user_group_ids=set(),
            is_public=False,
        )

    return patch(
        "onyx.connectors.slack.connector.get_channel_access",
        side_effect=channel_access,
    )


@pytest.mark.parametrize("hidden_channel", ["G1", "G2"])
def test_a_backfill_skips_a_channel_that_slack_hides_before_the_access_read(
    hidden_channel: str,
) -> None:
    """G1 is the first open of the run, and G2 is a later one."""
    channel_ids = ["G1", "G2", "G3"]
    gateway = _gateway(*(_channel(cid, cid.lower()) for cid in channel_ids))
    connector = _connector(gateway)

    with _access_read_that_fails_for(hidden_channel, "channel_not_found"):
        yielded, checkpoint = _run(
            connector,
            connector.build_parent_backfill_checkpoint(channel_ids),
            perm_sync=True,
        )

    read = [cid for cid in channel_ids if cid != hidden_channel]
    assert [item for item in yielded if isinstance(item, ConnectorFailure)] == []
    assert _read_channel_ids(gateway) == read
    assert _node_ids(yielded) == read
    assert checkpoint.has_more is False


def test_a_backfill_fails_on_another_error_of_the_access_read() -> None:
    gateway = _gateway(_channel("G1", "g1"), _channel("G2", "g2"))
    connector = _connector(gateway)

    with _access_read_that_fails_for("G2", "internal_error"):
        first, checkpoint = _step(
            connector,
            connector.build_parent_backfill_checkpoint(["G1", "G2"]),
            perm_sync=True,
        )
        yielded, checkpoint = _step(connector, checkpoint, perm_sync=True)

    assert first == []
    assert [type(item) for item in yielded] == [HierarchyNode, ConnectorFailure]
    assert "G2" not in checkpoint.channel_completion_map


def test_an_update_run_fails_on_a_channel_that_slack_hides_before_the_access_read() -> (
    None
):
    """Only a backfill of new channels skips it."""
    channels = [_channel("G1", "g1"), _channel("G2", "g2")]
    gateway = _gateway(*channels)
    connector = _connector(gateway)
    checkpoint = connector.build_dummy_checkpoint()
    checkpoint.channel_ids = ["G1", "G2"]
    checkpoint.current_channel = cast(ChannelType, channels[0])

    with _access_read_that_fails_for("G2", "channel_not_found"):
        yielded, checkpoint = _step(connector, checkpoint, perm_sync=True)

    assert [type(item) for item in yielded] == [HierarchyNode, ConnectorFailure]
    assert "G2" not in checkpoint.channel_completion_map


def test_an_update_run_fails_on_a_channel_that_slack_hides_after_its_start() -> None:
    """Only a backfill of new channels skips it. An update run lists the
    channels again in its next attempt."""
    channels = [_channel("G1", "g1"), _channel("G2", "g2")]
    gateway = _gateway(*channels)
    connector = _connector(gateway)
    checkpoint = connector.build_dummy_checkpoint()
    checkpoint.channel_ids = ["G1", "G2"]
    checkpoint.current_channel = cast(ChannelType, channels[0])
    gateway.fetch_channel_info.side_effect = _slack_error("channel_not_found")

    yielded, _ = _step(connector, checkpoint)

    assert [type(item) for item in yielded] == [HierarchyNode, ConnectorFailure]


def test_a_backfill_joins_a_public_channel_that_the_bot_is_not_in() -> None:
    """An update run joins it too. A skip here would leave the channel's
    older messages unread for good, because its node is linked."""
    gateway = _gateway(_channel("C1", "general", is_private=False, is_member=False))
    connector = _connector(gateway)

    yielded, _ = _run(connector, connector.build_parent_backfill_checkpoint(["C1"]))

    gateway.join_channel.assert_called_once_with(channel_id="C1")
    assert _read_channel_ids(gateway) == ["C1"]
    assert _node_ids(yielded) == ["C1"]


def test_a_backfill_with_no_open_channel_ends_with_nothing_read() -> None:
    gateway = _gateway()
    connector = _connector(gateway)

    yielded, checkpoint = _step(
        connector, connector.build_parent_backfill_checkpoint(["G1"])
    )

    assert yielded == []
    assert checkpoint.has_more is False
    gateway.fetch_channel_history.assert_not_called()


@pytest.mark.parametrize("error", ["ratelimited", "internal_error", "invalid_auth"])
def test_a_backfill_fails_when_slack_cannot_say_if_the_channel_is_open(
    error: str,
) -> None:
    """Only ``channel_not_found`` means that the channel is closed to the
    bot. After another error, a retry of the request can read the channel."""
    gateway = _gateway(_channel("G1", "secret"))
    gateway.fetch_channel_info.side_effect = _slack_error(error)
    connector = _connector(gateway)

    with pytest.raises(SlackApiError):
        _step(connector, connector.build_parent_backfill_checkpoint(["G1"]))


def test_a_backfill_checkpoint_keeps_its_channels_in_storage() -> None:
    connector = SlackConnector(use_redis=False)
    checkpoint = connector.build_parent_backfill_checkpoint(["G1", "G2"])

    stored = connector.validate_checkpoint_json(checkpoint.model_dump_json())

    assert stored.only_channel_ids == ["G1", "G2"]
    assert stored.channel_ids is None
    assert stored.has_more is True


def test_a_checkpoint_stored_before_the_backfill_reads_every_channel() -> None:
    stored = (
        '{"has_more": true, "channel_ids": null, "channel_completion_map": {},'
        ' "current_channel": null, "current_channel_access": null,'
        ' "seen_thread_ts": [], "channels_to_join": []}'
    )

    checkpoint = SlackConnector(use_redis=False).validate_checkpoint_json(stored)

    assert checkpoint.only_channel_ids is None
    assert (
        SlackConnector(use_redis=False).build_dummy_checkpoint().only_channel_ids
        is None
    )


@pytest.mark.parametrize(
    ("created", "created_at"),
    [
        (1_600_000_000, datetime.fromtimestamp(1_600_000_000, tz=timezone.utc)),
        # The Org Admin search result of a channel can give no creation time.
        (0, None),
    ],
)
def test_the_channel_node_has_the_creation_time_of_the_channel(
    created: int, created_at: datetime | None
) -> None:
    channel = cast(ChannelType, _channel("C1", "general", created=created))

    node = _channel_to_hierarchy_node(channel, None)

    assert node.created_at == created_at


@pytest.mark.parametrize("join_error", ["is_archived", "restricted_action"])
def test_a_channel_that_refuses_the_join_gets_no_node(join_error: str) -> None:
    """Its node stays new for the run that reads the channel, which then
    queues the backfill of the older messages."""
    refused = _channel("C1", "restricted", is_private=False, is_member=False)
    gateway = _gateway(refused, _channel("G2", "plans"))
    gateway.join_channel.side_effect = _slack_error(join_error)
    connector = _connector(gateway)

    yielded, checkpoint = _run(
        connector, connector.build_parent_backfill_checkpoint(["C1", "G2"])
    )

    assert _node_ids(yielded) == ["G2"]
    assert _read_channel_ids(gateway) == ["G2"]
    assert set(checkpoint.channel_completion_map) == {"C1", "G2"}


def test_the_channel_node_goes_out_once_with_the_first_page() -> None:
    gateway = _gateway(_channel("G1", "secret"))
    pages = iter(
        [
            SlackHistoryPage(
                messages=[{"ts": "1700000001.000100", "subtype": "channel_join"}],
                response_metadata=SlackResponseMetadata(next_cursor="more"),
            ),
            SlackHistoryPage(messages=[]),
        ]
    )

    def history(**_kwargs: Any) -> Iterator[SlackHistoryPage]:
        return iter([next(pages)])

    gateway.fetch_channel_history.side_effect = history
    connector = _connector(gateway)

    yielded, checkpoint = _run(
        connector, connector.build_parent_backfill_checkpoint(["G1"])
    )

    assert len(gateway.fetch_channel_history.mock_calls) == 2
    assert _node_ids(yielded) == ["G1"]
    assert checkpoint.has_more is False
