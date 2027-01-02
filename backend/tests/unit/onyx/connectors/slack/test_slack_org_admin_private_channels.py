"""With an Org Admin token, the crawl adds the bot to the private channels in
scope that it is not in, then reads them as it reads any channel. A channel
that Slack refuses is skipped, and a rejected token stops the adds for the
attempt. Without the token, the crawl does not change.

The slim listing, which pruning reads, lists the same channels. An Org Admin
error that a retry can fix stops it, so pruning never reads a listing that
misses a channel."""

from collections.abc import Callable, Iterator
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.error import URLError

import pytest
from slack_sdk.web.slack_response import SlackResponse

from ee.onyx.background.celery.tasks.doc_permission_syncing.tasks import (
    PermissionSyncCallback,
)
from onyx.access.models import ExternalAccess
from onyx.connectors.models import (
    ConnectorFailure,
    Document,
    HierarchyNode,
    SlimDocument,
)
from onyx.connectors.slack.connector import (
    SlackCheckpoint,
    SlackConnector,
    _OrgAdminState,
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
    SlackTeamsPage,
)
from onyx.db.permission_sync_attempt import DocPermissionSyncProgress

_BOT_USER_ID = "UBOT"
_USABLE_ORG_ADMIN = _OrgAdminState(configured=True, bot_user_id=_BOT_USER_ID)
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
    names = {
        channel["id"]: channel["name"]
        for channel in [*public, *private, *org_private]
        if "name" in channel
    }
    gateway.fetch_channel_info.side_effect = lambda channel_id: (
        SlackChannelInfoResponse(
            channel=_channel(
                channel_id,
                names.get(channel_id, f"name-{channel_id}"),
                is_private=True,
            )
        )
    )
    return gateway


def _bot_not_in(gateway: MagicMock, *channel_ids: str) -> None:
    """``conversations.info`` hides these private channels from the bot, as
    Slack does for a channel that the bot is not in."""
    read_channel = gateway.fetch_channel_info.side_effect

    def channel_info(channel_id: str) -> SlackChannelInfoResponse:
        if channel_id in channel_ids:
            raise _slack_error("channel_not_found")
        return read_channel(channel_id)

    gateway.fetch_channel_info.side_effect = channel_info


def _connector(
    gateway: MagicMock,
    org_admin: _OrgAdminState = _USABLE_ORG_ADMIN,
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
        org_admin=org_admin,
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


def _slack_http_error(status_code: int, error: str) -> SlackApiError:
    """A non-200 response, as the Slack SDK raises it."""
    return SlackApiError(
        "slack api error",
        SlackResponse(
            client=None,
            http_verb="POST",
            api_url="https://slack.com/api/",
            req_args={},
            data={"ok": False, "error": error},
            headers={},
            status_code=status_code,
        ),
    )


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
    _bot_not_in(gateway, "G2")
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
    _bot_not_in(gateway, "G2", "G3")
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
    connector = _connector(gateway, org_admin=_OrgAdminState())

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


def _one_message_per_channel(gateway: MagicMock) -> None:
    gateway.fetch_channel_history.side_effect = lambda **_kwargs: iter(
        [SlackHistoryPage(messages=[{"user": "U1", "text": "hi", "ts": "1.5"}])]
    )


def _slim_doc_ids(connector: SlackConnector) -> list[str]:
    return [
        item.id
        for batch in connector.retrieve_all_slim_docs_perm_sync()
        for item in batch
        if isinstance(item, SlimDocument)
    ]


def test_the_slim_listing_adds_the_bot_to_private_channels_it_is_not_in() -> None:
    """A private channel that someone removed the bot from is listed again, so
    pruning keeps its documents."""
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}, {"id": "G3", "name": "hidden"}],
    )
    _one_message_per_channel(gateway)
    connector = _connector(gateway, exclude_channels=["hidden"])

    assert _slim_doc_ids(connector) == ["C1__1.5", "G2__1.5"]
    gateway.add_user_to_org_channel.assert_called_once_with(
        channel_id="G2", user_id=_BOT_USER_ID
    )


_RETRY_LATER_ERRORS = [
    _slack_error("ratelimited"),
    _slack_error("internal_error"),
    # A Slack server error whose body has no error code that Onyx knows.
    _slack_http_error(503, "unexpected_body"),
    _slack_http_error(429, "unexpected_body"),
    # A body that is not JSON: the SDK raises with its raw response dict.
    SlackApiError(
        "unexpected body",
        {"status": 503, "headers": {}, "body": "<html>Unavailable</html>"},
    ),
    # The workspace is in an Enterprise migration.
    _slack_error("org_login_required"),
    _slack_error("team_added_to_org"),
    URLError("Slack is unreachable"),
    TimeoutError("The read operation timed out"),
]


@pytest.mark.parametrize(
    "error",
    # A search cursor that expired: the search can start again.
    [*_RETRY_LATER_ERRORS, _slack_error("invalid_cursor")],
)
def test_a_search_error_that_a_retry_can_fix_stops_the_slim_listing(
    error: Exception,
) -> None:
    gateway = _gateway(public=[_channel("C1", "general")], private=[], org_private=[])

    def search(**_kwargs: Any) -> Iterator[SlackOrgChannelsPage]:
        yield SlackOrgChannelsPage(conversations=[{"id": "G2", "name": "secret"}])
        raise error

    gateway.search_org_private_channels.side_effect = search

    with pytest.raises(type(error)):
        _slim_doc_ids(_connector(gateway))


@pytest.mark.parametrize("error", _RETRY_LATER_ERRORS)
def test_an_add_error_that_a_retry_can_fix_stops_the_slim_listing(
    error: Exception,
) -> None:
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    gateway.add_user_to_org_channel.side_effect = error

    with pytest.raises(type(error)):
        _slim_doc_ids(_connector(gateway))


@pytest.mark.parametrize("error", _RETRY_LATER_ERRORS)
def test_an_admin_sign_in_error_that_a_retry_can_fix_stops_the_slim_listing(
    error: Exception,
) -> None:
    """The sign-in error goes through the workspace metadata, as at run time."""
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    gateway.check_auth.return_value = SlackAuthTestResponse(
        ok=True,
        url="https://acme.slack.com",
        enterprise_id="E1",
        is_enterprise_install=True,
        user_id="UBOT",
    )
    gateway.list_teams.side_effect = lambda **_kwargs: iter(
        [SlackTeamsPage(teams=[{"id": "T1"}])]
    )
    gateway.check_org_admin_auth.side_effect = error
    connector = _connector(gateway)
    connector._workspace_metadata = None

    with pytest.raises(RuntimeError, match="Org Admin sign-in"):
        _slim_doc_ids(connector)
    gateway.add_user_to_org_channel.assert_not_called()


def test_a_stop_request_stops_the_slim_listing_before_an_add() -> None:
    """An add cannot be undone, and Slack tells the channel about it."""
    gateway = _gateway(
        public=[], private=[], org_private=[{"id": "G2", "name": "secret"}]
    )
    callback = MagicMock()
    # No stop request during the search, then one before the add.
    callback.should_stop.side_effect = [False, True]
    connector = _connector(gateway)

    with pytest.raises(RuntimeError, match="slim listing: Stop signal"):
        list(connector.retrieve_all_slim_docs_perm_sync(callback=callback))
    gateway.add_user_to_org_channel.assert_not_called()


def test_a_stop_request_stops_the_search_of_the_slim_listing() -> None:
    gateway = _gateway(
        public=[], private=[], org_private=[{"id": "G2", "name": "secret"}]
    )
    callback = MagicMock()
    callback.should_stop.return_value = True
    connector = _connector(gateway)

    with pytest.raises(RuntimeError, match="private channel search: Stop signal"):
        list(connector.retrieve_all_slim_docs_perm_sync(callback=callback))
    gateway.add_user_to_org_channel.assert_not_called()


def _search_of_three_pages(gateway: MagicMock, on_page: Callable[[], None]) -> None:
    def search(**_kwargs: Any) -> Iterator[SlackOrgChannelsPage]:
        for number in (2, 3, 4):
            on_page()
            yield SlackOrgChannelsPage(
                conversations=[{"id": f"G{number}", "name": f"team-{number}"}]
            )

    gateway.search_org_private_channels.side_effect = search


def test_a_long_search_keeps_the_lock_of_the_slim_listing() -> None:
    """A prune holds its lock for one hour, and each progress call renews it.
    The search of a large org takes longer, so it reports progress for each
    page."""
    gateway = _gateway(public=[_channel("C1", "general")], private=[], org_private=[])
    events: list[str] = []
    _search_of_three_pages(gateway, lambda: events.append("page"))
    callback = MagicMock()
    callback.should_stop.return_value = False
    callback.progress.side_effect = lambda tag, _amount: events.append(tag)
    connector = _connector(gateway, channels=["general"])

    list(connector.retrieve_all_slim_docs_perm_sync(callback=callback))

    assert events[:6] == ["page", "slack_org_private_channels"] * 3


def test_a_long_search_is_progress_for_the_permission_sync() -> None:
    """A permission sync fails after one hour with no progress, and its
    callback does not count an amount of 0. So each page of the search has a
    positive amount."""
    gateway = _gateway(public=[_channel("C1", "general")], private=[], org_private=[])
    redis_connector = MagicMock()
    redis_connector.stop.fenced = False
    sync_progress = DocPermissionSyncProgress()
    callback = PermissionSyncCallback(redis_connector, sync_progress=sync_progress)
    progress_times: list[datetime | None] = []
    _search_of_three_pages(
        gateway, lambda: progress_times.append(sync_progress.last_progress_at)
    )
    connector = _connector(gateway, channels=["general"])

    list(connector.retrieve_all_slim_docs_perm_sync(callback=callback))

    # No slim document comes before the search, so only the search can set it.
    assert progress_times[0] is None
    assert progress_times[1] is not None
    assert progress_times[2] is not None


@pytest.mark.parametrize(
    "error", [_slack_error("restricted_action"), _slack_error("token_revoked")]
)
def test_a_refused_add_leaves_the_channel_out_of_the_slim_listing(
    error: SlackApiError,
) -> None:
    """The crawl cannot read the channel either."""
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    _one_message_per_channel(gateway)
    gateway.add_user_to_org_channel.side_effect = error
    _bot_not_in(gateway, "G2")

    assert _slim_doc_ids(_connector(gateway)) == ["C1__1.5"]


@pytest.mark.parametrize(
    "error", [_slack_error("restricted_action"), _slack_error("token_revoked")]
)
def test_a_refused_add_to_an_exact_selected_channel_stops_the_slim_listing(
    error: SlackApiError,
) -> None:
    """Pruning would remove the documents of a selected channel that the slim
    listing leaves out, as when the listing cannot find the channel. The crawl
    skips the channel."""
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    _one_message_per_channel(gateway)
    gateway.add_user_to_org_channel.side_effect = error
    _bot_not_in(gateway, "G2")
    selection = ["general", "secret"]

    checkpoint = _crawl(_connector(gateway, channels=selection))

    assert set(checkpoint.channel_completion_map) == {"C1", "G2"}
    with pytest.raises(RuntimeError, match="'secret'"):
        _slim_doc_ids(_connector(gateway, channels=selection))


@pytest.mark.parametrize(
    "read_error",
    [_slack_error("internal_error"), TimeoutError("The read operation timed out")],
)
def test_a_failed_read_after_a_failed_add_does_not_skip_the_channel(
    read_error: Exception,
) -> None:
    """Only ``channel_not_found`` or ``is_member`` false says that the bot is
    not in the channel. Another read error must not count the channel as
    crawled, or leave it out of the slim listing."""
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    gateway.add_user_to_org_channel.side_effect = _slack_error("restricted_action")
    gateway.fetch_channel_info.side_effect = read_error
    connector = _connector(gateway)

    _, checkpoint = _step(connector, connector.build_dummy_checkpoint())
    yielded, checkpoint = _step(connector, checkpoint)

    assert "C1" in checkpoint.channel_completion_map
    assert "G2" not in checkpoint.channel_completion_map
    assert any(isinstance(item, ConnectorFailure) for item in yielded)
    with pytest.raises(type(read_error)):
        _slim_doc_ids(_connector(gateway))


@pytest.mark.parametrize(
    "error", [_slack_error("restricted_action"), _slack_error("token_revoked")]
)
def test_a_queued_channel_that_the_bot_is_in_is_read_after_a_failed_add(
    error: SlackApiError,
) -> None:
    """Someone can invite the bot after the search. The crawl and the slim
    listing read the channel when the bot is in it."""
    gateway = _gateway(
        public=[],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    _one_message_per_channel(gateway)
    gateway.add_user_to_org_channel.side_effect = error

    _crawl(_connector(gateway))
    read_ids = [
        call.kwargs["channel_id"] for call in gateway.fetch_channel_history.mock_calls
    ]

    assert read_ids == ["G2"]
    assert _slim_doc_ids(_connector(gateway)) == ["G2__1.5"]


@pytest.mark.parametrize(
    ("org_admin", "search_error"),
    [
        pytest.param(_OrgAdminState(configured=True), None, id="unusable_token"),
        pytest.param(_USABLE_ORG_ADMIN, _slack_error("not_allowed"), id="refused"),
    ],
)
def test_an_incomplete_search_does_not_fail_an_exact_channel_selection(
    org_admin: _OrgAdminState, search_error: SlackApiError | None
) -> None:
    """The selected private channel can exist. The crawl reads the selected
    channels that the bot can read, and logs the other entry. The slim listing
    fails: it cannot verify the entry, and pruning would delete that channel's
    documents."""
    gateway = _gateway(public=[_channel("C1", "general")], private=[], org_private=[])
    if search_error is not None:
        gateway.search_org_private_channels.side_effect = search_error
    connector = _connector(gateway, org_admin=org_admin, channels=["general", "secret"])

    assert _crawl(connector).channel_ids == ["C1"]
    with pytest.raises(ValueError, match="secret"):
        _slim_doc_ids(connector)


def test_a_complete_search_still_fails_an_unknown_exact_channel() -> None:
    gateway = _gateway(public=[_channel("C1", "general")], private=[], org_private=[])
    connector = _connector(gateway, channels=["general", "typo"])

    with pytest.raises(ValueError, match="typo"):
        _crawl(connector)


_PUBLIC_ID = "C00000001"
_PRIVATE_ID = "G00000002"


def test_ids_that_the_bot_lists_need_no_search() -> None:
    """The picker stores ids. When the bot lists each selected id, no private
    channel is missing, so the run does not search the org, also when the Org
    Admin sign-in did not complete."""
    gateway = _gateway(
        public=[_channel(_PUBLIC_ID, "general")],
        private=[_channel(_PRIVATE_ID, "secret", is_private=True)],
        org_private=[{"id": "G00000003", "name": "other"}],
    )
    connector = _connector(
        gateway,
        org_admin=_OrgAdminState(configured=True, retry_later=True),
        channels=[_PUBLIC_ID, _PRIVATE_ID],
    )

    assert _crawl(connector).channel_ids == [_PUBLIC_ID, _PRIVATE_ID]
    _slim_doc_ids(connector)
    gateway.search_org_private_channels.assert_not_called()


def test_an_id_that_the_bot_does_not_list_needs_the_search() -> None:
    gateway = _gateway(
        public=[_channel(_PUBLIC_ID, "general")],
        private=[],
        org_private=[{"id": _PRIVATE_ID, "name": "secret"}],
    )
    connector = _connector(gateway, channels=[_PUBLIC_ID, _PRIVATE_ID])

    _, checkpoint = _step(connector, connector.build_dummy_checkpoint())

    gateway.search_org_private_channels.assert_called_once_with(team_ids=["T1"])
    assert checkpoint.channels_to_join == [_PRIVATE_ID]


def test_a_name_that_the_bot_lists_still_needs_the_search() -> None:
    """A name can match a channel in each workspace of the org."""
    gateway = _gateway(
        public=[_channel(_PUBLIC_ID, "general")],
        private=[],
        org_private=[{"id": _PRIVATE_ID, "name": "general"}],
    )
    connector = _connector(gateway, channels=["general"])

    _, checkpoint = _step(connector, connector.build_dummy_checkpoint())

    assert checkpoint.channel_ids == [_PUBLIC_ID, _PRIVATE_ID]


class _Cache:
    """The two cache operations that the stored search uses."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    def get(self, key: str) -> bytes | None:
        value = self.values.get(key)
        return None if value is None else value.encode()

    def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.values[key] = value
        self.ttls[key] = ex


@pytest.fixture
def cache() -> Iterator[_Cache]:
    stored = _Cache()
    with patch(
        "onyx.connectors.slack.connector.get_cache_backend", return_value=stored
    ):
        yield stored


def _connector_with_cache(gateway: MagicMock, **config: Any) -> SlackConnector:
    connector = _connector(gateway, **config)
    connector.use_redis = True
    return connector


def _first_step(connector: SlackConnector) -> tuple[list[_Yielded], SlackCheckpoint]:
    return _step(connector, connector.build_dummy_checkpoint())


def test_a_complete_search_serves_the_runs_after_it(cache: _Cache) -> None:
    """Index attempts, pruning and the permission sync share one search. The
    stored list has every private channel of the workspaces, so a run with
    another channel filter can use it, and a channel that the bot joined
    since is not added again."""
    org_private = [
        {"id": "G2", "name": "secret", "created": 5},
        {"id": "G3", "name": "tmp-scratch"},
    ]
    gateway = _gateway(
        public=[_channel("C1", "general")], private=[], org_private=org_private
    )

    _, first = _first_step(_connector_with_cache(gateway, channels=["secret"]))
    assert first.channels_to_join == ["G2"]
    assert list(cache.ttls.values()) == [60 * 60]

    joined = _gateway(
        public=[_channel("C1", "general")],
        private=[_channel("G2", "secret", is_private=True)],
        org_private=org_private,
    )
    _one_message_per_channel(joined)
    connector = _connector_with_cache(joined)
    _, second = _first_step(connector)
    assert second.channel_ids == ["C1", "G2", "G3"]
    assert second.channels_to_join == ["G3"]
    assert len(_slim_doc_ids(connector)) == 3

    gateway.search_org_private_channels.assert_called_once()
    joined.search_org_private_channels.assert_not_called()


def test_a_search_for_other_workspaces_is_not_reused(cache: _Cache) -> None:
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    for team_ids in (["T1"], ["T1", "T2"], ["T2", "T1"]):
        _first_step(_connector_with_cache(gateway, team_ids=team_ids))

    assert gateway.search_org_private_channels.call_count == 2
    assert len(cache.values) == 2


def test_a_failed_search_is_not_stored(cache: _Cache) -> None:
    gateway = _gateway(public=[_channel("C1", "general")], private=[], org_private=[])

    def search(**_kwargs: Any) -> Iterator[SlackOrgChannelsPage]:
        yield SlackOrgChannelsPage(conversations=[{"id": "G2", "name": "secret"}])
        raise _slack_error("ratelimited")

    gateway.search_org_private_channels.side_effect = search

    _, checkpoint = _first_step(_connector_with_cache(gateway))

    assert checkpoint.channels_to_join == ["G2"]
    assert cache.values == {}


@pytest.mark.parametrize(
    ("search_seconds", "stored_seconds"),
    [
        (5, 60 * 60),
        # About 20,000 private channels.
        (50 * 60, 500 * 60),
        (5 * 60 * 60, 24 * 60 * 60),
    ],
)
def test_a_long_search_is_stored_for_longer(
    cache: _Cache, search_seconds: int, stored_seconds: int
) -> None:
    """With one hour for each list, an org whose search takes 50 minutes would
    search again as soon as the list ends, for about half of the time."""
    gateway = _gateway(
        public=[_channel("C1", "general")],
        private=[],
        org_private=[{"id": "G2", "name": "secret"}],
    )
    clock = iter([100.0, 100.0 + search_seconds])
    with patch(
        "onyx.connectors.slack.connector.time",
        SimpleNamespace(monotonic=lambda: next(clock)),
    ):
        _first_step(_connector_with_cache(gateway))

    assert list(cache.ttls.values()) == [stored_seconds]


def _changed(gateway: MagicMock, changed_id: str, name: str, **fields: Any) -> None:
    """Slack now has ``name`` and ``fields`` for the channel: someone changed
    it after the search."""
    read_channel = gateway.fetch_channel_info.side_effect

    def channel_info(channel_id: str) -> SlackChannelInfoResponse:
        if channel_id == changed_id:
            return SlackChannelInfoResponse(
                channel=_channel(channel_id, name, is_private=True, **fields)
            )
        return read_channel(channel_id)

    gateway.fetch_channel_info.side_effect = channel_info


def _renamed(gateway: MagicMock, renamed_id: str, name: str) -> None:
    _changed(gateway, renamed_id, name)


def _history_channel_ids(gateway: MagicMock) -> set[str]:
    return {
        call.kwargs["channel_id"]
        for call in gateway.fetch_channel_history.call_args_list
    }


def test_a_channel_renamed_into_the_exclusions_is_not_read(cache: _Cache) -> None:
    """The filters see the name from the search, and a stored search can be
    hours old. A private channel that got an excluded name since then must
    not be read, so the crawl and the slim listing check the name that Slack
    has after the add."""
    org_private = [{"id": "G2", "name": "plans"}, {"id": "G3", "name": "notes"}]
    gateway = _gateway(
        public=[_channel("C1", "general")], private=[], org_private=org_private
    )
    _first_step(_connector_with_cache(gateway, channels=["general"]))
    assert len(cache.values) == 1

    renamed = _gateway(
        public=[_channel("C1", "general")], private=[], org_private=org_private
    )
    _renamed(renamed, "G2", "hr-cases")
    connector = _connector_with_cache(renamed, exclude_channels=["hr-cases"])
    checkpoint = _crawl(connector)

    renamed.search_org_private_channels.assert_not_called()
    assert checkpoint.channels_to_join == ["G2", "G3"]
    assert _history_channel_ids(renamed) == {"C1", "G3"}

    _one_message_per_channel(renamed)
    assert _slim_doc_ids(connector) == ["C1__1.5", "G3__1.5"]


@pytest.mark.parametrize(
    "add_error", [None, _slack_error("already_in_channel"), _slack_error("is_archived")]
)
def test_a_channel_archived_after_the_search_is_not_read(
    cache: _Cache, add_error: SlackApiError | None
) -> None:
    """The search leaves out archived channels, and a stored search can be
    hours old. The bot stays a member of a channel that someone archived since
    then, and the bot's listing leaves the channel out. So the crawl and the
    slim listing check the channel that Slack has after the add, for each
    answer that Slack can give to the add."""
    org_private = [{"id": "G2", "name": "plans"}, {"id": "G3", "name": "notes"}]
    gateway = _gateway(
        public=[_channel("C1", "general")], private=[], org_private=org_private
    )
    _first_step(_connector_with_cache(gateway, channels=["general"]))
    assert len(cache.values) == 1

    archived = _gateway(
        public=[_channel("C1", "general")], private=[], org_private=org_private
    )
    _changed(archived, "G2", "plans", is_archived=True)

    def add(channel_id: str, **_kwargs: Any) -> None:
        if channel_id == "G2" and add_error is not None:
            raise add_error

    archived.add_user_to_org_channel.side_effect = add
    connector = _connector_with_cache(archived)
    checkpoint = _crawl(connector)

    archived.search_org_private_channels.assert_not_called()
    assert checkpoint.channels_to_join == ["G2", "G3"]
    assert "G2" in checkpoint.channel_completion_map
    assert _history_channel_ids(archived) == {"C1", "G3"}

    _one_message_per_channel(archived)
    assert _slim_doc_ids(connector) == ["C1__1.5", "G3__1.5"]


@pytest.mark.parametrize(
    "name_now, fields_now",
    [("plans", {"is_archived": True}), ("plans-old", {})],
)
def test_a_changed_channel_of_an_exact_selection_stops_the_slim_listing(
    cache: _Cache, name_now: str, fields_now: dict[str, Any]
) -> None:
    """An exact selection names each channel, so the slim listing raises for
    a selected channel that it cannot read, as when it cannot find the channel
    or cannot add the bot. This includes a channel that someone archived or
    renamed after the stored search. The crawl skips the channel."""
    org_private = [{"id": "G2", "name": "plans"}]
    gateway = _gateway(
        public=[_channel("C1", "general")], private=[], org_private=org_private
    )
    _first_step(_connector_with_cache(gateway))
    assert len(cache.values) == 1

    changed = _gateway(
        public=[_channel("C1", "general")], private=[], org_private=org_private
    )
    _changed(changed, "G2", name_now, **fields_now)
    connector = _connector_with_cache(changed, channels=["general", "plans"])
    checkpoint = _crawl(connector)

    changed.search_org_private_channels.assert_not_called()
    assert set(checkpoint.channel_completion_map) == {"C1", "G2"}
    assert _history_channel_ids(changed) == {"C1"}

    _one_message_per_channel(changed)
    with pytest.raises(RuntimeError, match="'plans'.*archived or has a new name"):
        _slim_doc_ids(connector)


def test_a_channel_renamed_out_of_the_selection_is_not_read() -> None:
    """Without a stored list too: the crawl can reach a channel hours after
    its search."""
    gateway = _gateway(
        public=[_channel("C1", "eng-general")],
        private=[],
        org_private=[{"id": "G2", "name": "eng-plans"}],
    )
    _renamed(gateway, "G2", "plans-old")
    connector = _connector(gateway, channels=["eng-.*"], channel_regex_enabled=True)
    checkpoint = _crawl(connector)

    gateway.add_user_to_org_channel.assert_called_once_with(
        channel_id="G2", user_id=_BOT_USER_ID
    )
    assert "G2" in checkpoint.channel_completion_map
    assert _history_channel_ids(gateway) == {"C1"}

    _one_message_per_channel(gateway)
    assert _slim_doc_ids(connector) == ["C1__1.5"]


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
    def _resolve(
        admin_auth: SlackAuthTestResponse | Exception | None,
    ) -> _OrgAdminState:
        gateway = MagicMock(spec=SlackSourceOperations)
        gateway.check_auth.return_value = SlackAuthTestResponse(
            ok=True,
            url="https://acme.slack.com",
            enterprise_id="E1",
            is_enterprise_install=True,
            user_id="UBOT",
        )
        gateway.list_teams.side_effect = lambda **_kwargs: iter([])
        if isinstance(admin_auth, Exception):
            gateway.check_org_admin_auth.side_effect = admin_auth
        else:
            gateway.check_org_admin_auth.return_value = admin_auth
        metadata = SlackConnector()._resolve_workspace_metadata(gateway)
        return metadata.org_admin

    def test_same_org(self) -> None:
        assert (
            self._resolve(
                SlackAuthTestResponse(
                    ok=True, enterprise_id="E1", is_enterprise_install=True
                )
            )
            == _USABLE_ORG_ADMIN
        )

    def test_other_org(self) -> None:
        assert self._resolve(
            SlackAuthTestResponse(
                ok=True, enterprise_id="E2", is_enterprise_install=True
            )
        ) == _OrgAdminState(configured=True)

    def test_rejected_token(self) -> None:
        assert self._resolve(_slack_error("invalid_auth")) == _OrgAdminState(
            configured=True
        )

    @pytest.mark.parametrize("error", _RETRY_LATER_ERRORS)
    def test_an_error_that_a_retry_can_fix(self, error: Exception) -> None:
        assert self._resolve(error) == _OrgAdminState(configured=True, retry_later=True)

    def test_no_token(self) -> None:
        assert self._resolve(None) == _OrgAdminState()
