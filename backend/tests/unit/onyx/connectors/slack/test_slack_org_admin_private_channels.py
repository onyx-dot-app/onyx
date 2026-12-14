"""With an Org Admin token, the crawl adds the bot to the private channels in
scope that it is not in, then reads them as it reads any channel. A channel
that Slack refuses is skipped, and a rejected token stops the adds for the
attempt. Without the token, the crawl does not change."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.error import URLError

import pytest

from onyx.access.models import ExternalAccess
from onyx.connectors.models import ConnectorFailure, Document, HierarchyNode
from onyx.connectors.slack.connector import (
    SlackCheckpoint,
    SlackConnector,
    _WorkspaceMetadata,
)
from onyx.connectors.slack.source_operations import (
    SlackApiError,
    SlackAuthTestResponse,
    SlackChannelInfoResponse,
    SlackChannelsPage,
    SlackHistoryPage,
    SlackOrgChannelsPage,
    SlackSourceOperations,
)

_BOT_USER_ID = "UBOT"
_END = 2_000_000_000.0

_Yielded = Document | ConnectorFailure | HierarchyNode


def _channel(channel_id: str, name: str, **fields: Any) -> dict[str, Any]:
    return {
        "id": channel_id,
        "name": name,
        "is_member": True,
        "is_private": False,
        "is_archived": False,
        "created": 1,
        **fields,
    }


def _gateway(
    public: list[dict[str, Any]],
    private: list[dict[str, Any]],
    org_private: list[dict[str, Any]],
) -> MagicMock:
    """A gateway whose bot lists ``public`` and ``private`` channels, whose
    Org Admin search finds ``org_private``, and whose channels hold no
    message."""
    gateway = MagicMock(spec=SlackSourceOperations)

    def list_channels(**kwargs: Any) -> Iterator[SlackChannelsPage]:
        channels = [
            *(public if "public_channel" in kwargs["channel_types"] else []),
            *(private if "private_channel" in kwargs["channel_types"] else []),
        ]
        return iter([SlackChannelsPage(channels=channels)])

    gateway.list_channels.side_effect = list_channels
    gateway.search_org_private_channels.side_effect = lambda **_kwargs: iter(
        [SlackOrgChannelsPage(conversations=org_private)]
    )
    gateway.fetch_channel_history.side_effect = lambda **_kwargs: iter(
        [SlackHistoryPage(messages=[])]
    )
    gateway.fetch_channel_info.side_effect = lambda channel_id: (
        SlackChannelInfoResponse(
            channel=_channel(channel_id, f"name-{channel_id}", is_private=True)
        )
    )
    return gateway


def _connector(
    gateway: MagicMock,
    org_admin_bot_user_id: str | None = _BOT_USER_ID,
    team_ids: list[str] | None = None,
    **config: Any,
) -> SlackConnector:
    connector = SlackConnector(use_redis=False, **config)
    connector.slack_client = gateway
    connector.text_cleaner = MagicMock()
    connector._workspace_metadata = _WorkspaceMetadata(
        url="https://acme.slack.com",
        is_grid=True,
        team_ids=["T1"] if team_ids is None else team_ids,
        org_admin_bot_user_id=org_admin_bot_user_id,
    )
    return connector


def _step(
    connector: SlackConnector, checkpoint: SlackCheckpoint
) -> tuple[list[_Yielded], SlackCheckpoint]:
    generator = connector.load_from_checkpoint(0, _END, checkpoint)
    yielded: list[_Yielded] = []
    while True:
        try:
            yielded.append(next(generator))
        except StopIteration as stop:
            return yielded, stop.value


def _crawl(connector: SlackConnector) -> SlackCheckpoint:
    """Runs every step of an attempt and returns the last checkpoint."""
    _, checkpoint = _step(connector, connector.build_dummy_checkpoint())
    while checkpoint.has_more:
        _, checkpoint = _step(connector, checkpoint)
    return checkpoint


def _slack_error(error: str, **fields: Any) -> SlackApiError:
    return SlackApiError("slack api error", {"ok": False, "error": error, **fields})


def test_first_step_queues_private_channels_in_scope_that_the_bot_is_not_in() -> None:
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[_channel("G1", "known", is_private=True)],
        org_private=[
            {"id": "G1", "name": "known"},
            {"id": "G2", "name": "secret"},
            {"id": "G3", "name": "tmp-scratch"},
        ],
    )
    connector = _connector(
        gateway, exclude_channels=["tmp-.*"], exclude_channel_regex_enabled=True
    )

    _, checkpoint = _step(connector, connector.build_dummy_checkpoint())

    gateway.search_org_private_channels.assert_called_once_with(team_ids=["T1"])
    assert checkpoint.channel_ids == ["C1", "G1", "G2"]
    assert checkpoint.channels_to_join == ["G2"]
    # The first channel came from the listing, so it is not read again.
    assert checkpoint.current_channel is not None
    assert checkpoint.current_channel["id"] == "C1"
    gateway.fetch_channel_info.assert_not_called()
    gateway.add_user_to_org_channel.assert_not_called()


def test_an_exact_include_entry_can_name_a_private_channel_the_bot_is_not_in() -> None:
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    connector = _connector(gateway, channels=["secret"])

    _, checkpoint = _step(connector, connector.build_dummy_checkpoint())

    assert checkpoint.channel_ids == ["G2"]
    gateway.add_user_to_org_channel.assert_called_once_with(
        channel_id="G2", user_id=_BOT_USER_ID
    )
    assert checkpoint.current_channel is not None
    assert checkpoint.current_channel["id"] == "G2"


def test_the_crawl_adds_the_bot_then_reads_the_channel() -> None:
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    connector = _connector(gateway)

    checkpoint = _crawl(connector)

    gateway.add_user_to_org_channel.assert_called_once_with(
        channel_id="G2", user_id=_BOT_USER_ID
    )
    read_ids = [
        call.kwargs["channel_id"] for call in gateway.fetch_channel_history.mock_calls
    ]
    assert read_ids == ["C1", "G2"]
    assert set(checkpoint.channel_completion_map) == {"C1", "G2"}


def test_a_channel_slack_refuses_is_skipped_and_the_crawl_goes_on() -> None:
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "shared"}, {"id": "G3", "name": "secret"}],
    )

    def add(channel_id: str, user_id: str) -> None:
        del user_id
        if channel_id == "G2":
            raise _slack_error("restricted_action")

    gateway.add_user_to_org_channel.side_effect = add
    connector = _connector(gateway)

    checkpoint = _crawl(connector)

    read_ids = [
        call.kwargs["channel_id"] for call in gateway.fetch_channel_history.mock_calls
    ]
    assert read_ids == ["C1", "G3"]
    # The refused channel counts as crawled, so the attempt ends.
    assert set(checkpoint.channel_completion_map) == {"C1", "G2", "G3"}
    assert not checkpoint.has_more


@pytest.mark.parametrize(
    "error",
    [
        _slack_error("token_revoked"),
        URLError("Slack is unreachable"),
        TimeoutError("The read operation timed out"),
    ],
)
def test_a_rejected_admin_token_stops_the_adds_for_the_attempt(
    error: Exception,
) -> None:
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "a"}, {"id": "G3", "name": "b"}],
    )
    gateway.add_user_to_org_channel.side_effect = error
    connector = _connector(gateway)

    checkpoint = _crawl(connector)

    gateway.add_user_to_org_channel.assert_called_once()
    assert connector.org_admin_bot_user_id is None
    read_ids = [
        call.kwargs["channel_id"] for call in gateway.fetch_channel_history.mock_calls
    ]
    assert read_ids == ["C1"]
    assert not checkpoint.has_more


@pytest.mark.parametrize(
    "error",
    [
        _slack_error("already_in_channel"),
        _slack_error(
            "failed_for_some_users",
            failed_user_ids={_BOT_USER_ID: "already_in_channel"},
        ),
    ],
)
def test_a_bot_already_in_the_channel_counts_as_added(error: SlackApiError) -> None:
    gateway = _gateway(
        public=[],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    gateway.add_user_to_org_channel.side_effect = error
    connector = _connector(gateway)

    _crawl(connector)

    read_ids = [
        call.kwargs["channel_id"] for call in gateway.fetch_channel_history.mock_calls
    ]
    assert read_ids == ["G2"]


def test_without_an_org_admin_token_the_crawl_reads_only_the_bots_channels() -> None:
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[_channel("G1", "known", is_private=True)],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    connector = _connector(gateway, org_admin_bot_user_id=None)

    checkpoint = _crawl(connector)

    gateway.search_org_private_channels.assert_not_called()
    gateway.add_user_to_org_channel.assert_not_called()
    assert checkpoint.channel_ids == ["C1", "G1"]
    assert checkpoint.channels_to_join == []


def test_without_a_listed_workspace_the_search_does_not_cover_the_whole_org() -> None:
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    connector = _connector(gateway, team_ids=[])

    checkpoint = _crawl(connector)

    gateway.search_org_private_channels.assert_not_called()
    gateway.add_user_to_org_channel.assert_not_called()
    assert checkpoint.channel_ids == ["C1"]


@pytest.mark.parametrize(
    "error",
    [
        _slack_error("ratelimited"),
        URLError("Slack is unreachable"),
        TimeoutError("The read operation timed out"),
    ],
)
def test_a_failed_search_keeps_the_channels_listed_before_the_error(
    error: Exception,
) -> None:
    gateway = _gateway(public=[_channel("C1", "general")], private=[], org_private=[])

    def search(**_kwargs: Any) -> Iterator[SlackOrgChannelsPage]:
        yield SlackOrgChannelsPage(conversations=[{"id": "G2", "name": "secret"}])
        raise error

    gateway.search_org_private_channels.side_effect = search
    connector = _connector(gateway)

    _, checkpoint = _step(connector, connector.build_dummy_checkpoint())

    assert checkpoint.channel_ids == ["C1", "G2"]
    assert checkpoint.channels_to_join == ["G2"]


def test_a_failed_access_read_keeps_each_channel_with_its_own_access() -> None:
    """If reading the next channel's access fails, the checkpoint keeps the
    channel before it with that channel's access. It never pairs the private
    channel with the public channel's access."""
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    public_access = ExternalAccess(
        external_user_emails=set(), external_user_group_ids=set(), is_public=True
    )

    def channel_access(channel: dict[str, Any], **_kwargs: Any) -> ExternalAccess:
        if channel["id"] == "G2":
            raise _slack_error("ratelimited")
        return public_access

    connector = _connector(gateway)
    with patch(
        "onyx.connectors.slack.connector.get_channel_access",
        side_effect=channel_access,
    ):
        checkpoint = connector.build_dummy_checkpoint()
        for _ in range(2):
            generator = connector.load_from_checkpoint_with_perm_sync(
                0, _END, checkpoint
            )
            yielded: list[_Yielded] = []
            while True:
                try:
                    yielded.append(next(generator))
                except StopIteration as stop:
                    checkpoint = stop.value
                    break

    assert any(isinstance(item, ConnectorFailure) for item in yielded)
    assert checkpoint.current_channel is not None
    assert checkpoint.current_channel["id"] == "C1"
    assert checkpoint.current_channel_access == public_access


def test_a_checkpoint_stored_before_the_field_resumes() -> None:
    """Checkpoints stored before ``channels_to_join`` existed still load."""
    stored = (
        '{"has_more": true, "channel_ids": ["C1"], "channel_completion_map": {},'
        ' "current_channel": null, "current_channel_access": null,'
        ' "seen_thread_ts": []}'
    )

    checkpoint = SlackConnector().validate_checkpoint_json(stored)

    assert checkpoint.channels_to_join == []


class TestWorkspaceMetadata:
    """The bot's user id is kept only when the Org Admin token works for the
    bot's org."""

    @staticmethod
    def _resolve(admin_auth: SlackAuthTestResponse | Exception | None) -> str | None:
        gateway = MagicMock(spec=SlackSourceOperations)
        gateway.check_auth.return_value = SlackAuthTestResponse(
            ok=True, url="https://acme.slack.com", enterprise_id="E1", user_id="UBOT"
        )
        gateway.list_teams.side_effect = lambda **_kwargs: iter([])
        if isinstance(admin_auth, Exception):
            gateway.check_org_admin_auth.side_effect = admin_auth
        else:
            gateway.check_org_admin_auth.return_value = admin_auth
        metadata = SlackConnector()._resolve_workspace_metadata(gateway)
        return metadata.org_admin_bot_user_id

    def test_same_org(self) -> None:
        assert (
            self._resolve(SlackAuthTestResponse(ok=True, enterprise_id="E1")) == "UBOT"
        )

    def test_other_org(self) -> None:
        assert self._resolve(SlackAuthTestResponse(ok=True, enterprise_id="E2")) is None

    def test_rejected_token(self) -> None:
        assert self._resolve(_slack_error("invalid_auth")) is None

    def test_unreachable_slack(self) -> None:
        assert self._resolve(URLError("Slack is unreachable")) is None

    def test_slack_times_out(self) -> None:
        assert self._resolve(TimeoutError("The read operation timed out")) is None

    def test_no_token(self) -> None:
        assert self._resolve(None) is None
