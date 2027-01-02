import contextvars
import copy
import hashlib
import itertools
import json
import re
import threading
import time
from collections.abc import Callable, Generator
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from enum import Enum
from typing import Any, NamedTuple, cast
from urllib.parse import urlparse

import regex
from pydantic import BaseModel, ConfigDict
from typing_extensions import override

from onyx.access.models import ExternalAccess
from onyx.cache.factory import get_cache_backend
from onyx.configs.app_configs import (
    ENABLE_EXPENSIVE_EXPERT_CALLS,
    INDEX_BATCH_SIZE,
    SLACK_NUM_THREADS,
)
from onyx.configs.constants import DocumentSource
from onyx.configs.slack_configs import is_slack_host
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InconclusiveValidationError,
    InsufficientPermissionsError,
    UnexpectedValidationError,
)
from onyx.connectors.interfaces import (
    CheckpointedConnectorWithPermSync,
    CheckpointOutput,
    CredentialsConnector,
    CredentialsProviderInterface,
    GenerateSlimDocumentOutput,
    NewParentBackfillConnector,
    NormalizationResult,
    Resolver,
    SecondsSinceUnixEpoch,
    SlimConnectorWithPermSync,
)
from onyx.connectors.models import (
    BasicExpertInfo,
    ConnectorCheckpoint,
    ConnectorFailure,
    ConnectorMissingCredentialError,
    Document,
    DocumentFailure,
    EntityFailure,
    HierarchyNode,
    SlimDocument,
    TextSection,
)
from onyx.connectors.slack.access import get_channel_access
from onyx.connectors.slack.models import ChannelType, MessageType, ThreadType
from onyx.connectors.slack.source_operations import (
    SLACK_CONNECTION_ERRORS,
    SlackApiError,
    SlackAuthTestResponse,
    SlackChannelVariant,
    SlackSourceOperations,
    SlackTeamsPage,
    slack_api_error_status,
)
from onyx.connectors.slack.utils import (
    SlackTextCleaner,
    expert_info_from_slack_id,
    fetch_team_user_emails,
    get_message_link,
)
from onyx.db.enums import HierarchyNodeType
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger
from onyx.utils.retry_after import parse_retry_after_seconds

logger = setup_logger()

_SLACK_LIMIT = 900


class SlackCheckpoint(ConnectorCheckpoint):
    channel_ids: list[str] | None  # e.g. C8E6WHE2X

    # channel id mapped to the timestamp we want to retrieve messages up to
    # NOTE: this is usually the earliest timestamp of all the messages we have
    # since we walk backwards
    channel_completion_map: dict[str, str]
    current_channel: ChannelType | None
    current_channel_access: ExternalAccess | None

    seen_thread_ts: list[
        str
    ]  # apparently we identify threads/messages uniquely by timestamp?

    # Private channels in scope that the bot is not in. With an Org Admin
    # token, the crawl adds the bot to each one when it reaches it.
    channels_to_join: list[str] = []

    # Set for a backfill of channels that are new on the pair: the run reads
    # only these channels, and opens each by id with no channel listing.
    only_channel_ids: list[str] | None = None


def _collect_paginated_channels(
    slack_client: SlackSourceOperations,
    exclude_archived: bool,
    channel_types: list[str],
    team_id: str | None = None,
) -> list[ChannelType]:
    channels: list[ChannelType] = []
    # The variant names the permission class of the call: any request that
    # includes private channels needs ``groups:read``.
    variant = (
        SlackChannelVariant.PRIVATE
        if "private_channel" in channel_types
        else SlackChannelVariant.PUBLIC
    )
    for result in slack_client.list_channels(
        variant=variant,
        channel_types=channel_types,
        exclude_archived=exclude_archived,
        team_id=team_id,
    ):
        channels.extend(cast(list[ChannelType], result.channels))

    return channels


def get_channels(
    slack_client: SlackSourceOperations,
    exclude_archived: bool = True,
    get_public: bool = True,
    get_private: bool = True,
    team_id: str | None = None,
) -> list[ChannelType]:
    """Get all channels in the workspace. Pass team_id to scope to one Grid workspace."""
    channels: list[ChannelType] = []
    channel_types = []
    if get_public:
        channel_types.append("public_channel")
    if get_private:
        channel_types.append("private_channel")
    # Try fetching both public and private channels first:
    try:
        channels = _collect_paginated_channels(
            slack_client=slack_client,
            exclude_archived=exclude_archived,
            channel_types=channel_types,
            team_id=team_id,
        )
    except SlackApiError as e:
        msg = f"Unable to fetch private channels due to: {e}."
        if not get_public:
            logger.warning(msg + " Public channels are not enabled.")
            return []

        logger.warning(msg + " Trying again with public channels only.")
        channel_types = ["public_channel"]
        channels = _collect_paginated_channels(
            slack_client=slack_client,
            exclude_archived=exclude_archived,
            channel_types=channel_types,
            team_id=team_id,
        )
    return channels


def list_token_teams(
    slack_client: SlackSourceOperations,
    *,
    limit: int | None = None,
    fast: bool = False,
) -> Generator[SlackTeamsPage, None, None]:
    """The Grid workspaces that the bot token reaches, as ``auth.teams.list``
    pages. Only an install on the whole org gets its workspaces from
    ``auth.teams.list``, which lists none for an app installed to one workspace
    of the org. Such a token reaches only its own workspace, which ``auth.test``
    names."""
    auth = slack_client.check_auth(fast=fast)
    if auth.enterprise_id and not auth.is_enterprise_install:
        if auth.team_id:
            yield SlackTeamsPage(
                ok=True, teams=[{"id": auth.team_id, "name": auth.team}]
            )
        return
    yield from slack_client.list_teams(limit=limit, fast=fast)


def list_grid_team_ids(slack_client: SlackSourceOperations) -> list[str]:
    """Return the Grid team IDs that the bot token reaches (needs ``team:read``
    on an org-wide install)."""
    team_ids: list[str] = []
    for result in list_token_teams(slack_client):
        for team in result.teams:
            team_id = team.get("id")
            if team_id:
                team_ids.append(team_id)
    return team_ids


# Bound on the ``auth.teams.list`` pages read to find one workspace.
_TEAM_LOOKUP_PAGE_LIMIT = 5


def first_grid_team_id(
    slack_client: SlackSourceOperations, fast: bool = False
) -> str | None:
    """The first workspace that the bot token reaches in a Grid org. A page can
    be empty and still point to a next page, so this follows the cursor, up to
    ``_TEAM_LOOKUP_PAGE_LIMIT`` pages. None when Slack lists no workspace.
    Raises ``InconclusiveValidationError`` when the page bound stops the lookup
    before Slack's last page."""
    pages = list_token_teams(slack_client, limit=100, fast=fast)
    page: SlackTeamsPage | None = None
    for page in itertools.islice(pages, _TEAM_LOOKUP_PAGE_LIMIT):
        for team in page.teams:
            if team.get("id"):
                return str(team["id"])
    if page is not None and page.response_metadata.next_cursor:
        raise InconclusiveValidationError(
            f"`auth.teams.list` returned no workspace in its first "
            f"{_TEAM_LOOKUP_PAGE_LIMIT} pages, and has more pages."
        )
    return None


def fetch_team_url(slack_client: SlackSourceOperations, team_id: str) -> str | None:
    """Fetch a workspace URL for a given Grid team id via ``team.info``."""
    try:
        response = slack_client.fetch_team_info(team_id=team_id)
    except SlackApiError as e:
        logger.warning(
            "team_info failed for team_id=%s: %s", team_id, e.response.get("error", "")
        )
        return None
    team = response.team
    url = team.get("url")
    return cast(str, url) if isinstance(url, str) else None


def get_channels_across_teams(
    slack_client: SlackSourceOperations,
    team_ids: list[str],
    exclude_archived: bool = True,
    get_public: bool = True,
    get_private: bool = True,
) -> list[ChannelType]:
    """Enumerate Grid org channels across teams; dedupe by id, stamp team_id."""
    seen: set[str] = set()
    merged: list[ChannelType] = []
    for team_id in team_ids:
        per_team = get_channels(
            slack_client=slack_client,
            exclude_archived=exclude_archived,
            get_public=get_public,
            get_private=get_private,
            team_id=team_id,
        )
        for channel in per_team:
            channel_id = channel.get("id")
            if not channel_id or channel_id in seen:
                continue
            seen.add(channel_id)
            if not channel.get("team"):
                channel["team"] = team_id
            merged.append(channel)
    return merged


def _channel_history_variant(channel: ChannelType) -> SlackChannelVariant:
    """The permission class of history/replies calls for this channel."""
    return (
        SlackChannelVariant.PRIVATE
        if channel["is_private"]
        else SlackChannelVariant.PUBLIC
    )


_CHANNEL_JOIN_REFUSALS = frozenset(
    {
        "is_archived",
        "channel_not_found",
        "method_not_supported_for_channel_type",
        "restricted_action",
        "user_is_restricted",
        "user_is_ultra_restricted",
    }
)


# Slack errors about the token or the whole workspace. Targeted reindex stops
# on these; any other error fails only the target that caused it. A missing
# scope is per target: the crawl also reads public channels without
# ``groups:*``.
_RUN_LEVEL_SLACK_ERRORS = frozenset(
    {
        "invalid_auth",
        "not_authed",
        "account_inactive",
        "token_revoked",
        "token_expired",
        "ratelimited",
    }
)


def _backfill_channel_is_hidden(
    checkpoint: SlackCheckpoint, error: SlackApiError
) -> bool:
    """True when Slack hides a channel from a backfill of new channels: the
    channel was deleted, or the bot left it. The backfill skips the channel
    and does not fail, because its request retries until a run succeeds. An
    update run fails, and its next attempt lists the channels again."""
    return (
        checkpoint.only_channel_ids is not None
        and error.response.get("error", "") == "channel_not_found"
    )


def _join_channel(slack_client: SlackSourceOperations, channel: ChannelType) -> None:
    """Join the channel when the bot is not a member."""
    if channel["is_member"]:
        return
    slack_client.join_channel(channel_id=channel["id"])
    logger.info("Successfully joined '%s'", channel["name"])


def _join_channel_or_skip(
    slack_client: SlackSourceOperations, channel: ChannelType
) -> bool:
    """Indexing variant of `_join_channel`: False when Slack refuses this channel.

    A refused channel is skipped so one channel does not fail the run. Only
    full indexing may skip: the slim listing feeds pruning, where a missing
    channel reads as deleted history.
    """
    try:
        _join_channel(slack_client, channel)
    except SlackApiError as e:
        error = e.response["error"]
        if error not in _CHANNEL_JOIN_REFUSALS:
            raise
        logger.warning("Cannot join channel %s (%s). Skipping.", channel["name"], error)
        return False
    return True


def get_channel_messages(
    slack_client: SlackSourceOperations,
    channel: ChannelType,
    oldest: str | None = None,
    latest: str | None = None,
    callback: IndexingHeartbeatInterface | None = None,
) -> Generator[list[MessageType], None, None]:
    """Get all messages in a channel"""
    # A refused join propagates: pruning must see every channel or none.
    _join_channel(slack_client, channel)

    for result in slack_client.fetch_channel_history(
        variant=_channel_history_variant(channel),
        channel_id=channel["id"],
        oldest=oldest,
        latest=latest,
    ):
        if callback:
            if callback.should_stop():
                raise RuntimeError("get_channel_messages: Stop signal detected")

            callback.progress("get_channel_messages", 0)
        yield cast(list[MessageType], result.messages)


def get_thread(
    slack_client: SlackSourceOperations, channel: ChannelType, thread_id: str
) -> ThreadType:
    """Get all messages in a thread"""
    threads: list[MessageType] = []
    for result in slack_client.fetch_thread_replies(
        variant=_channel_history_variant(channel),
        channel_id=channel["id"],
        thread_ts=thread_id,
    ):
        threads.extend(cast(list[MessageType], result.messages))
    return threads


def get_latest_message_time(thread: ThreadType) -> datetime:
    max_ts = max([float(msg.get("ts", 0)) for msg in thread])
    return datetime.fromtimestamp(max_ts, tz=timezone.utc)


def build_slack_doc_id(channel_id: str, thread_ts: str) -> str:
    """Id of the Onyx document made from a Slack thread."""
    return f"{channel_id}__{thread_ts}"


def _channel_team_id(channel: ChannelType) -> str | None:
    """Grid workspace id for a channel; ``conversations.info`` returns it as
    ``context_team_id`` while ``conversations.list`` returns it as ``team``."""
    return channel.get("team") or channel.get("context_team_id")


def channel_team_ids(channel: ChannelType) -> list[str]:
    """All Grid workspaces this channel is shared into. Falls back to the
    single home team id when ``shared_team_ids`` is absent."""
    shared = channel.get("shared_team_ids") or []
    if shared:
        return list(shared)
    single = _channel_team_id(channel)
    return [single] if single else []


def thread_to_doc(
    channel: ChannelType,
    thread: ThreadType,
    slack_cleaner: SlackTextCleaner,
    slack_client: SlackSourceOperations,
    user_cache: dict[str, BasicExpertInfo | None],
    channel_access: ExternalAccess | None,
    team_id_to_url: dict[str, str] | None = None,
) -> Document:
    channel_id = channel["id"]
    channel_team = _channel_team_id(channel)

    initial_sender_expert_info = expert_info_from_slack_id(
        user_id=thread[0].get("user"),
        fetch_user_info=slack_client.fetch_user_info,
        user_cache=user_cache,
    )
    initial_sender_name = (
        initial_sender_expert_info.get_semantic_name()
        if initial_sender_expert_info
        else "Unknown"
    )

    primary_owners = (
        [initial_sender_expert_info] if initial_sender_expert_info else None
    )
    if ENABLE_EXPENSIVE_EXPERT_CALLS:
        all_sender_ids = [m.get("user") for m in thread]
        experts = [
            expert_info_from_slack_id(
                user_id=sender_id,
                fetch_user_info=slack_client.fetch_user_info,
                user_cache=user_cache,
            )
            for sender_id in all_sender_ids
            if sender_id
        ]
        primary_owners = [expert for expert in experts if expert]

    first_message = slack_cleaner.index_clean(thread[0]["text"])
    snippet = (
        first_message[:50].rstrip() + "..."
        if len(first_message) > 50
        else first_message
    )

    doc_sem_id = f"{initial_sender_name} in #{channel['name']}: {snippet}".replace(
        "\n", " "
    )

    channel_name = channel["name"]

    return Document(
        id=build_slack_doc_id(channel_id=channel_id, thread_ts=thread[0]["ts"]),
        sections=[
            TextSection(
                link=get_message_link(
                    event=m,
                    slack_client=slack_client,
                    channel_id=channel_id,
                    team_id=channel_team,
                    team_id_to_url=team_id_to_url,
                ),
                text=slack_cleaner.index_clean(m["text"]),
            )
            for m in thread
        ],
        source=DocumentSource.SLACK,
        semantic_identifier=doc_sem_id,
        doc_updated_at=get_latest_message_time(thread),
        doc_created_at=datetime.fromtimestamp(float(thread[0]["ts"]), tz=timezone.utc),
        primary_owners=primary_owners,
        doc_metadata={
            "hierarchy": {
                "source_path": [channel_name],
                "channel_name": channel_name,
                "channel_id": channel_id,
            }
        },
        metadata={"Channel": channel_name},
        external_access=channel_access,
        parent_hierarchy_raw_node_id=channel_id,
    )


# list of subtypes can be found here: https://api.slack.com/events/message
_DISALLOWED_MSG_SUBTYPES = {
    "channel_join",
    "channel_leave",
    "channel_archive",
    "channel_unarchive",
    "pinned_item",
    "unpinned_item",
    "ekm_access_denied",
    "channel_posting_permissions",
    "group_join",
    "group_leave",
    "group_archive",
    "group_unarchive",
    "channel_name",
}


class SlackMessageFilterReason(str, Enum):
    BOT = "bot"
    DISALLOWED = "disallowed"


def default_msg_filter(message: MessageType) -> SlackMessageFilterReason | None:
    """Returns a filter reason if the message should be filtered out.
    Returns None if the message can be kept.
    """

    # Don't keep messages from bots
    if message.get("bot_id") or message.get("app_id"):
        bot_profile_name = message.get("bot_profile", {}).get("name")
        if bot_profile_name == "DanswerBot Testing":
            return None
        return SlackMessageFilterReason.BOT

    if message.get("subtype", "") in _DISALLOWED_MSG_SUBTYPES:
        return SlackMessageFilterReason.DISALLOWED

    return None


def _bot_inclusive_msg_filter(
    message: MessageType,
) -> SlackMessageFilterReason | None:
    """Like default_msg_filter but allows bot/app messages through.
    Only filters out disallowed subtypes (channel_join, channel_leave, etc.).
    """
    if message.get("subtype", "") in _DISALLOWED_MSG_SUBTYPES:
        return SlackMessageFilterReason.DISALLOWED

    return None


def filter_channels(
    all_channels: list[ChannelType],
    channels_to_include: list[str] | None,
    include_regex_enabled: bool,
    channels_to_exclude: list[str] | None = None,
    exclude_regex_enabled: bool = False,
    require_every_entry: bool = True,
) -> list[ChannelType]:
    """``require_every_entry`` makes an exact include entry that names no
    channel of ``all_channels`` an error. Without it, the entry is logged."""
    filtered_channels = all_channels

    if channels_to_include:
        if not include_regex_enabled:
            channels_to_include = normalize_channel_entries(channels_to_include)
            _validate_channels_exist(
                all_channels, channels_to_include, strict=require_every_entry
            )
        filtered_channels = [
            channel
            for channel in filtered_channels
            if _channel_matches(
                channel,
                channels_to_include,
                include_regex_enabled,
                match_on_timeout=False,
            )
        ]

    if channels_to_exclude:
        if not exclude_regex_enabled:
            channels_to_exclude = normalize_channel_entries(channels_to_exclude)
        filtered_channels = [
            channel
            for channel in filtered_channels
            if not _channel_matches(
                channel,
                channels_to_exclude,
                exclude_regex_enabled,
                match_on_timeout=True,
            )
        ]

    return filtered_channels


def channel_in_scope(
    channel: ChannelType,
    channels_to_include: list[str] | None,
    include_regex_enabled: bool,
    channels_to_exclude: list[str] | None = None,
    exclude_regex_enabled: bool = False,
) -> bool:
    """One-channel form of ``filter_channels``, without the check that every
    include entry names an existing channel."""
    if channels_to_include and not _channel_matches(
        channel,
        channels_to_include
        if include_regex_enabled
        else normalize_channel_entries(channels_to_include),
        include_regex_enabled,
        match_on_timeout=False,
    ):
        return False
    return not (
        channels_to_exclude
        and _channel_matches(
            channel,
            channels_to_exclude
            if exclude_regex_enabled
            else normalize_channel_entries(channels_to_exclude),
            exclude_regex_enabled,
            match_on_timeout=True,
        )
    )


# A channel id: a type letter, then uppercase letters and digits. A channel
# name is lowercase, so the two never collide.
_CHANNEL_ID_PATTERN = re.compile(r"[CGD][A-Z0-9]{8,}")

_DOC_ID_PATTERN = re.compile(
    rf"(?P<channel_id>{_CHANNEL_ID_PATTERN.pattern})__(?P<thread_ts>\d+\.\d+)"
)


def normalize_channel_entries(entries: list[str]) -> list[str]:
    """Exact config entries as Slack stores them: an id as given, a typed name
    lowercase without its leading ``#``."""
    return [
        entry
        if _CHANNEL_ID_PATTERN.fullmatch(entry)
        else entry.removeprefix("#").lower()
        for entry in entries
    ]


# Channel patterns come from the connector config; bound each match so a
# backtracking pattern cannot pin the worker.
_CHANNEL_REGEX_TIMEOUT_SECONDS = 0.05


def _channel_regex_matches(pattern: str, name: str, match_on_timeout: bool) -> bool:
    try:
        return (
            regex.fullmatch(
                pattern,
                name,
                concurrent=True,
                timeout=_CHANNEL_REGEX_TIMEOUT_SECONDS,
            )
            is not None
        )
    except TimeoutError:
        logger.warning(
            "Slack channel regex '%s' timed out on channel '%s'", pattern, name
        )
        return match_on_timeout


def _channel_matches(
    channel: ChannelType,
    patterns: list[str],
    regex_enabled: bool,
    match_on_timeout: bool,
) -> bool:
    """An exact entry names the channel by id, which survives a rename, or by
    name. A regex matches the name only. A regex that times out counts as
    ``match_on_timeout``, so a slow exclude still excludes."""
    if regex_enabled:
        return any(
            _channel_regex_matches(pattern, channel["name"], match_on_timeout)
            for pattern in patterns
        )
    return channel["id"] in patterns or channel["name"] in patterns


def channel_keys(channels: list[ChannelType]) -> set[str]:
    """Every string an exact config entry may use for one of ``channels``."""
    return {key for channel in channels for key in (channel["id"], channel["name"])}


def _validate_channels_exist(
    all_channels: list[ChannelType], channels_to_include: list[str], strict: bool
) -> None:
    # fail loudly on an unknown channel so the user knows one of the
    # channels they've specified is typo'd or private
    known_channels = channel_keys(all_channels)
    all_channel_names = {channel["name"] for channel in all_channels}
    for channel in channels_to_include:
        if channel in known_channels:
            continue
        if not strict:
            # The channel list may be incomplete: the entry can name a private
            # channel that the Org Admin search did not get to.
            logger.warning(
                "Cannot find channel '%s' in the channels that Onyx can read "
                "now. The private channel search did not complete, so Onyx "
                "cannot verify this entry.",
                channel,
            )
            continue
        raise ValueError(
            f"Channel '{channel}' not found in workspace. "
            f"Available channels (Showing {len(all_channel_names)} of "
            f"{min(len(all_channel_names), SlackConnector.MAX_CHANNELS_TO_LOG)}): "
            f"{list(itertools.islice(all_channel_names, SlackConnector.MAX_CHANNELS_TO_LOG))}"
        )


def validate_channel_regexes(patterns: list[str] | None, label: str) -> None:
    for pattern in patterns or []:
        try:
            regex.compile(pattern)
        except regex.error as e:
            raise ConnectorValidationError(
                f"Invalid {label} regex '{pattern}': {e}"
            ) from e


def _channel_to_hierarchy_node(
    channel: ChannelType,
    channel_access: ExternalAccess | None,
    workspace_url: str | None = None,
    team_id_to_url: dict[str, str] | None = None,
) -> HierarchyNode:
    """Convert a Slack channel to a HierarchyNode."""
    resolved_url: str | None = None
    channel_team = _channel_team_id(channel)
    if channel_team and team_id_to_url is not None:
        resolved_url = team_id_to_url.get(channel_team)
    if not resolved_url:
        resolved_url = workspace_url

    link = (
        f"{resolved_url.rstrip('/')}/archives/{channel['id']}" if resolved_url else None
    )

    created = channel.get("created")
    return HierarchyNode(
        raw_node_id=channel["id"],
        raw_parent_id=None,  # Direct child of SOURCE
        display_name=f"#{channel['name']}",
        link=link,
        node_type=HierarchyNodeType.CHANNEL,
        external_access=channel_access,
        created_at=(
            datetime.fromtimestamp(created, tz=timezone.utc) if created else None
        ),
    )


def _get_channel_by_id(
    slack_client: SlackSourceOperations, channel_id: str
) -> ChannelType:
    """Get a channel by its ID.

    Args:
        slack_client: The Slack source-operations gateway
        channel_id: The ID of the channel to fetch

    Returns:
        The channel information

    Raises:
        SlackApiError: If the channel cannot be fetched
    """
    response = slack_client.fetch_channel_info(channel_id=channel_id)
    return cast(ChannelType, response.channel)


def _get_messages(
    channel: ChannelType,
    slack_client: SlackSourceOperations,
    oldest: str | None = None,
    latest: str | None = None,
    limit: int = _SLACK_LIMIT,
) -> tuple[list[MessageType], bool] | None:
    """One page of messages and whether the channel has more, or None when
    Slack refuses the join. Slack goes from newest to oldest."""

    if not _join_channel_or_skip(slack_client, channel):
        return None

    # Single page: the gateway paginator is lazy, so taking one yield makes
    # exactly one request, and the page still carries the cursor metadata.
    response = next(
        slack_client.fetch_channel_history(
            variant=_channel_history_variant(channel),
            channel_id=channel["id"],
            oldest=oldest,
            latest=latest,
            limit=limit,
        )
    )

    messages = cast(list[MessageType], response.messages)

    cursor = response.response_metadata.next_cursor
    has_more = bool(cursor)
    return messages, has_more


def _message_to_doc(
    message: MessageType,
    slack_client: SlackSourceOperations,
    channel: ChannelType,
    slack_cleaner: SlackTextCleaner,
    user_cache: dict[str, BasicExpertInfo | None],
    seen_thread_ts: set[str],
    channel_access: ExternalAccess | None,
    msg_filter_func: Callable[
        [MessageType], SlackMessageFilterReason | None
    ] = default_msg_filter,
    team_id_to_url: dict[str, str] | None = None,
) -> tuple[Document | None, SlackMessageFilterReason | None]:
    """Returns a doc or None.
    If None is returned, the second element of the tuple may be a filter reason
    """
    thread_ts = message.get("thread_ts")
    if thread_ts:
        # NOTE: if thread_ts is present, there's a thread we need to process
        # ... otherwise, we can skip it

        # skip threads we've already seen, since we've already processed all
        # messages in that thread
        if thread_ts in seen_thread_ts:
            return None, None

        thread = get_thread(
            slack_client=slack_client, channel=channel, thread_id=thread_ts
        )
    else:
        thread = [message]

    return _thread_to_filtered_doc(
        thread=thread,
        slack_client=slack_client,
        channel=channel,
        slack_cleaner=slack_cleaner,
        user_cache=user_cache,
        channel_access=channel_access,
        msg_filter_func=msg_filter_func,
        team_id_to_url=team_id_to_url,
    )


def _thread_to_filtered_doc(
    thread: ThreadType,
    slack_client: SlackSourceOperations,
    channel: ChannelType,
    slack_cleaner: SlackTextCleaner,
    user_cache: dict[str, BasicExpertInfo | None],
    channel_access: ExternalAccess | None,
    msg_filter_func: Callable[[MessageType], SlackMessageFilterReason | None],
    team_id_to_url: dict[str, str] | None = None,
) -> tuple[Document | None, SlackMessageFilterReason | None]:
    """Drops filtered messages, then builds the doc. The doc id comes from the
    first kept message. With no kept message, returns the last filter reason."""
    filter_reason: SlackMessageFilterReason | None = None
    filtered_thread: ThreadType = []
    for thread_message in thread:
        filter_reason = msg_filter_func(thread_message)
        if filter_reason:
            continue
        filtered_thread.append(thread_message)

    if not filtered_thread:
        return None, filter_reason

    doc = thread_to_doc(
        channel=channel,
        thread=filtered_thread,
        slack_cleaner=slack_cleaner,
        slack_client=slack_client,
        user_cache=user_cache,
        channel_access=channel_access,
        team_id_to_url=team_id_to_url,
    )
    return doc, None


def _get_all_doc_ids(
    slack_client: SlackSourceOperations,
    channels: list[ChannelType],
    open_channel: Callable[[ChannelType], ChannelType | None],
    msg_filter_func: Callable[
        [MessageType], SlackMessageFilterReason | None
    ] = default_msg_filter,
    callback: IndexingHeartbeatInterface | None = None,
    workspace_url: str | None = None,
    start: SecondsSinceUnixEpoch | None = None,
    end: SecondsSinceUnixEpoch | None = None,
    team_id_to_url: dict[str, str] | None = None,
    team_id_to_user_emails: dict[str, set[str]] | None = None,
) -> GenerateSlimDocumentOutput:
    """
    Get all document ids in the workspace, channel by channel
    This is pretty identical to get_all_docs, but it returns a set of ids instead of documents
    This makes it an order of magnitude faster than get_all_docs

    ``channels`` are the channels in scope. ``open_channel`` returns the
    channel to read, or None for a channel that the crawl cannot read.
    """
    user_cache: dict[str, BasicExpertInfo | None] = {}

    for listed_channel in channels:
        channel = open_channel(listed_channel)
        if channel is None:
            continue
        channel_id = channel["id"]
        # NOTE: external_access is a frozen object, so it's okay to safe to use a single
        # instance for all documents in the channel
        external_access = get_channel_access(
            slack_client=slack_client,
            channel=channel,
            user_cache=user_cache,
            team_id_to_user_emails=team_id_to_user_emails,
        )

        # Yield the channel as a HierarchyNode first (before any documents)
        yield [
            _channel_to_hierarchy_node(
                channel,
                external_access,
                workspace_url,
                team_id_to_url=team_id_to_url,
            )
        ]

        channel_message_batches = get_channel_messages(
            slack_client=slack_client,
            channel=channel,
            callback=callback,
            oldest=str(start) if start else None,  # 0.0 -> None intentionally
            latest=str(end) if end is not None else None,
        )

        for message_batch in channel_message_batches:
            slim_doc_batch: list[SlimDocument | HierarchyNode] = []
            for message in message_batch:
                filter_reason = msg_filter_func(message)
                if filter_reason:
                    continue

                # The document id is the channel id and the ts of the first message in the thread
                # Since we already have the first message of the thread, we dont have to
                # fetch the thread for id retrieval, saving time and API calls

                slim_doc_batch.append(
                    SlimDocument(
                        id=build_slack_doc_id(
                            channel_id=channel_id, thread_ts=message["ts"]
                        ),
                        external_access=external_access,
                        parent_hierarchy_raw_node_id=channel_id,
                        doc_created_at=datetime.fromtimestamp(
                            float(message["ts"]), tz=timezone.utc
                        ),
                    )
                )

            yield slim_doc_batch


class ProcessedSlackMessage(BaseModel):
    doc: Document | None
    # if the message is part of a thread, this is the thread_ts
    # otherwise, this is the message_ts. Either way, will be a unique identifier.
    # In the future, if the message becomes a thread, then the thread_ts
    # will be set to the message_ts.
    thread_or_message_ts: str

    # if doc is None, filter_reason may be populated
    filter_reason: SlackMessageFilterReason | None
    failure: ConnectorFailure | None


def _process_message(
    message: MessageType,
    slack_client: SlackSourceOperations,
    channel: ChannelType,
    slack_cleaner: SlackTextCleaner,
    user_cache: dict[str, BasicExpertInfo | None],
    seen_thread_ts: set[str],
    channel_access: ExternalAccess | None,
    msg_filter_func: Callable[
        [MessageType], SlackMessageFilterReason | None
    ] = default_msg_filter,
    team_id_to_url: dict[str, str] | None = None,
) -> ProcessedSlackMessage:
    thread_ts = message.get("thread_ts")
    thread_or_message_ts = thread_ts or message["ts"]
    try:
        doc, filter_reason = _message_to_doc(
            message=message,
            slack_client=slack_client,
            channel=channel,
            slack_cleaner=slack_cleaner,
            user_cache=user_cache,
            seen_thread_ts=seen_thread_ts,
            channel_access=channel_access,
            msg_filter_func=msg_filter_func,
            team_id_to_url=team_id_to_url,
        )
        return ProcessedSlackMessage(
            doc=doc,
            thread_or_message_ts=thread_or_message_ts,
            filter_reason=filter_reason,
            failure=None,
        )
    except Exception as e:
        logger.exception("Error processing message %s", message["ts"])
        return ProcessedSlackMessage(
            doc=None,
            thread_or_message_ts=thread_or_message_ts,
            filter_reason=None,
            failure=ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=build_slack_doc_id(
                        channel_id=channel["id"], thread_ts=thread_or_message_ts
                    ),
                    document_link=get_message_link(
                        message,
                        slack_client,
                        channel["id"],
                        team_id=_channel_team_id(channel),
                        team_id_to_url=team_id_to_url,
                    ),
                ),
                failure_message=str(e),
                exception=e,
            ),
        )


def _raise_if_run_level_error(e: Exception) -> None:
    if (
        isinstance(e, SlackApiError)
        and e.response.get("error", "") in _RUN_LEVEL_SLACK_ERRORS
    ):
        raise e


def _reindex_failure(
    doc_id: str, message: str, exception: Exception | None = None
) -> ConnectorFailure:
    return ConnectorFailure(
        failed_document=DocumentFailure(document_id=doc_id),
        failure_message=message,
        exception=exception,
    )


class _OrgAdminState(BaseModel):
    """What the credential's Org Admin token can do in this attempt."""

    model_config = ConfigDict(frozen=True)

    # The credential has an Org Admin token for its method.
    configured: bool = False
    # Set when the token can add the bot to private channels: the bot's user
    # id, which the admin adds.
    bot_user_id: str | None = None
    # The token's sign-in failed with an error after which a retry can
    # succeed: a connection error, a rate limit or a Slack server error.
    retry_later: bool = False


class _WorkspaceMetadata(BaseModel):
    """Workspace URL and Enterprise Grid topology for a single bot token."""

    model_config = ConfigDict(frozen=True)

    url: str | None = None
    is_grid: bool = False
    team_ids: list[str] = []
    team_id_to_url: dict[str, str] = {}
    team_id_to_user_emails: dict[str, set[str]] = {}
    org_admin: _OrgAdminState = _OrgAdminState()


class _ChannelsInScope(NamedTuple):
    """The channels that the config selects, from the bot's listing and the
    Org Admin search. A tuple, not a model: a model would validate the
    channels, and a search result has only some of the channel fields."""

    channels: list[ChannelType]
    # The private channels that the bot must be added to before the crawl
    # reads them.
    ids_to_join: set[str]


# Slack errors after which a later request can succeed. The client already
# retried the request. ``org_login_required`` and ``team_added_to_org``: the
# workspace is in an Enterprise migration until the migration completes.
_SLACK_RETRY_LATER_ERRORS = frozenset(
    {
        "ratelimited",
        "internal_error",
        "fatal_error",
        "service_unavailable",
        "request_timeout",
        "org_login_required",
        "team_added_to_org",
        # A search cursor that expired: the search can start again.
        "invalid_cursor",
    }
)


def _retry_later(e: Exception) -> bool:
    """True when the error does not say that the request cannot succeed."""
    if not isinstance(e, SlackApiError):
        return isinstance(e, SLACK_CONNECTION_ERRORS)
    # A Slack server error can come with a body that has no error code.
    status = slack_api_error_status(e)
    if status is not None and (status == 429 or status >= 500):
        return True
    return e.response.get("error", "") in _SLACK_RETRY_LATER_ERRORS


# Org Admin token errors: every later add would fail the same way, so the
# attempt stops adding the bot after the first one.
_ORG_ADMIN_TOKEN_ERRORS = frozenset(
    {
        "invalid_auth",
        "not_authed",
        "account_inactive",
        "token_revoked",
        "token_expired",
        "missing_scope",
        "not_allowed",
        "not_allowed_token_type",
        "not_an_admin",
        "user_must_be_admin",
        "feature_not_enabled",
    }
)


def _added_or_already_member(error: SlackApiError) -> bool:
    """True when an ``admin.conversations.invite`` error only says the bot is
    already in the channel."""
    response = error.response
    if response.get("error") == "already_in_channel":
        return True
    if response.get("error") != "failed_for_some_users":
        return False
    failed = response.get("failed_user_ids") or {}
    return bool(failed) and all(
        reason == "already_in_channel" for reason in failed.values()
    )


def _org_channel_stub(conversation: dict[str, Any]) -> ChannelType:
    """An ``admin.conversations.search`` result in the shape of a listed
    channel. The channel filter reads its id and name; the crawl reads the
    full channel with ``conversations.info`` after it adds the bot."""
    return cast(
        ChannelType,
        {
            "id": conversation["id"],
            "name": conversation.get("name") or conversation["id"],
            "is_private": True,
            "is_member": False,
            "is_archived": False,
            "created": conversation.get("created", 0),
        },
    )


# One search of an org's private channels is 1 request for 20 channels, at
# about 20 requests a minute: 50 minutes for 20,000 channels. Index attempts,
# pruning and the permission sync all need the list, so a complete search
# serves all of them for one hour. A search that took more than 6 minutes is
# kept for 10 times as long as it took, up to one day, so the search uses at
# most about a tenth of the time. A private channel that is created while a
# list is stored is found by the first search after it.
_ORG_PRIVATE_CHANNELS_MIN_TTL_SECONDS = 60 * 60
_ORG_PRIVATE_CHANNELS_MAX_TTL_SECONDS = 24 * 60 * 60
_ORG_PRIVATE_CHANNELS_TTL_PER_SEARCH_SECOND = 10


def _org_private_channels_ttl_seconds(search_seconds: float) -> int:
    return int(
        min(
            _ORG_PRIVATE_CHANNELS_MAX_TTL_SECONDS,
            max(
                _ORG_PRIVATE_CHANNELS_MIN_TTL_SECONDS,
                _ORG_PRIVATE_CHANNELS_TTL_PER_SEARCH_SECOND * search_seconds,
            ),
        )
    )


def _org_private_channels_cache_key(team_ids: list[str]) -> str:
    workspaces = hashlib.sha256(",".join(sorted(team_ids)).encode()).hexdigest()
    return f"slack:org_private_channels:{workspaces}"


def _cached_org_private_channels(team_ids: list[str]) -> list[ChannelType] | None:
    """The last complete search of these workspaces' private channels, or None
    when there is none that is new enough."""
    raw = get_cache_backend().get(_org_private_channels_cache_key(team_ids))
    if raw is None:
        return None
    return [
        _org_channel_stub({"id": channel_id, "name": name, "created": created})
        for channel_id, name, created in json.loads(raw)
    ]


def _cache_org_private_channels(
    team_ids: list[str], channels: list[ChannelType], search_seconds: float
) -> None:
    get_cache_backend().set(
        _org_private_channels_cache_key(team_ids),
        json.dumps(
            [
                [channel["id"], channel["name"], channel["created"]]
                for channel in channels
            ]
        ),
        ex=_org_private_channels_ttl_seconds(search_seconds),
    )


class SlackConnector(
    SlimConnectorWithPermSync,
    CredentialsConnector,
    CheckpointedConnectorWithPermSync[SlackCheckpoint],
    NewParentBackfillConnector[SlackCheckpoint],
    Resolver,
):
    # A thread whose root is older than `start` is indexed through a newer
    # broadcast reply, but the slim listing lists only the reply.
    slim_listing_honors_indexing_start = False

    # An update run reads a channel only over its window, so a channel that
    # the bot joins later needs a backfill of its older messages.
    backfill_parent_node_type = HierarchyNodeType.CHANNEL

    MAX_CHANNELS_TO_LOG = 50

    # the number of messages in the batch must be greater than or equal to this number
    # to consider filtering the channel
    BOT_CHANNEL_MIN_BATCH_SIZE = 256

    BOT_CHANNEL_PERCENTAGE_THRESHOLD = 0.95

    def __init__(
        self,
        channels: list[str] | None = None,
        # if specified, will treat the specified channel strings as
        # regexes, and will only index channels that fully match the regexes
        channel_regex_enabled: bool = False,
        # channels to skip; applied after the include filter above
        exclude_channels: list[str] | None = None,
        exclude_channel_regex_enabled: bool = False,
        # if True, messages from bots/apps will be indexed instead of filtered out
        include_bot_messages: bool = False,
        batch_size: int = INDEX_BATCH_SIZE,
        num_threads: int = SLACK_NUM_THREADS,
        use_redis: bool = True,
    ) -> None:
        self.channels = channels
        self.channel_regex_enabled = channel_regex_enabled
        self.exclude_channels = exclude_channels
        self.exclude_channel_regex_enabled = exclude_channel_regex_enabled
        self.include_bot_messages = include_bot_messages
        self.msg_filter_func = (
            _bot_inclusive_msg_filter if include_bot_messages else default_msg_filter
        )
        self.batch_size = batch_size
        self.num_threads = num_threads
        self.slack_client: SlackSourceOperations | None = None
        self.text_cleaner: SlackTextCleaner | None = None
        self.user_cache: dict[str, BasicExpertInfo | None] = {}
        self.credentials_provider: CredentialsProviderInterface | None = None
        self.use_redis: bool = use_redis
        # None until _ensure_workspace_metadata() resolves it.
        self._workspace_metadata: _WorkspaceMetadata | None = None
        self._workspace_metadata_lock = threading.Lock()
        # Set when Slack rejects the Org Admin token during an attempt.
        self._org_admin_adds_stopped = False

    @property
    def workspace_url(self) -> str | None:
        metadata = self._workspace_metadata
        return metadata.url if metadata else None

    @property
    def grid_team_ids(self) -> list[str] | None:
        metadata = self._workspace_metadata
        return metadata.team_ids if metadata and metadata.is_grid else None

    @property
    def grid_team_id_to_url(self) -> dict[str, str] | None:
        metadata = self._workspace_metadata
        return metadata.team_id_to_url if metadata and metadata.is_grid else None

    @property
    def grid_team_id_to_user_emails(self) -> dict[str, set[str]] | None:
        metadata = self._workspace_metadata
        return (
            metadata.team_id_to_user_emails if metadata and metadata.is_grid else None
        )

    @property
    def org_admin_bot_user_id(self) -> str | None:
        """The bot's user id when the Org Admin token can add the bot to
        private channels, else None."""
        metadata = self._workspace_metadata
        if metadata is None or self._org_admin_adds_stopped:
            return None
        return metadata.org_admin.bot_user_id

    @classmethod
    @override
    def normalize_url(cls, url: str) -> NormalizationResult:
        """Normalize a Slack URL to extract channel_id__thread_ts format."""
        parsed = urlparse(url)
        if not is_slack_host(parsed.netloc):
            return NormalizationResult(normalized_url=None, use_default=False)

        path_parts = parsed.path.split("/")
        if "archives" not in path_parts:
            return NormalizationResult(normalized_url=None, use_default=False)

        archives_idx = path_parts.index("archives")
        if archives_idx + 1 >= len(path_parts):
            return NormalizationResult(normalized_url=None, use_default=False)

        channel_id = path_parts[archives_idx + 1]
        if archives_idx + 2 >= len(path_parts):
            return NormalizationResult(normalized_url=None, use_default=False)

        thread_part = path_parts[archives_idx + 2]
        if not thread_part.startswith("p"):
            return NormalizationResult(normalized_url=None, use_default=False)

        timestamp_str = thread_part[1:]  # Remove 'p' prefix
        if len(timestamp_str) == 16:
            thread_ts = f"{timestamp_str[:10]}.{timestamp_str[10:]}"
        else:
            thread_ts = timestamp_str

        normalized = f"{channel_id}__{thread_ts}"
        return NormalizationResult(normalized_url=normalized, use_default=False)

    @property
    def channels(self) -> list[str] | None:
        return self._channels

    @channels.setter
    def channels(self, channels: list[str] | None) -> None:
        self._channels = (
            [channel.removeprefix("#") for channel in channels] if channels else None
        )

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        raise NotImplementedError("Use set_credentials_provider with this connector.")

    def set_credentials_provider(
        self, credentials_provider: CredentialsProviderInterface
    ) -> None:
        # The gateway owns client construction (coordinated + fast) and builds
        # lazily on first operation, so the credential decrypt happens at first
        # remote call rather than here.
        self.slack_client = SlackSourceOperations(
            credentials_provider=credentials_provider,
            connector_specific_config={"use_redis": self.use_redis},
        )
        self.text_cleaner = SlackTextCleaner(
            fetch_user_info=self.slack_client.fetch_user_info
        )
        self.credentials_provider = credentials_provider

        with self._workspace_metadata_lock:
            self._workspace_metadata = None
            self._org_admin_adds_stopped = False

    def _ensure_workspace_metadata(self) -> None:
        """Resolves workspace metadata once, for the indexing paths.

        Deliberately not resolved in ``set_credentials_provider``: validation
        instantiates the connector but never reads this metadata, and the
        coordinated client serializes on a Redis lock shared with running
        indexing jobs, so resolving eagerly lets a rate-limited indexing job
        block connector creation for the length of its backoff.

        ``workspace_url`` and the ``grid_*`` properties are plain accessors, so
        every entry point that reads them must call this first.
        """
        if self._workspace_metadata is not None:
            return

        with self._workspace_metadata_lock:
            if self._workspace_metadata is not None or self.slack_client is None:
                return
            self._workspace_metadata = self._resolve_workspace_metadata(
                self.slack_client
            )

    def _resolve_workspace_metadata(
        self, slack_client: SlackSourceOperations
    ) -> _WorkspaceMetadata:
        """Fails closed: nothing is cached and the index attempt surfaces the error.

        Grid public-channel ACLs derive from ``team_id_to_user_emails``, and
        ``get_channel_access`` falls back to org-wide ``is_public=True`` when it
        is empty. Swallowing a failure here would silently widen
        workspace-scoped permissions, so only cosmetic lookups may degrade.
        """
        auth_response = slack_client.check_auth()

        url = auth_response.url
        if not auth_response.enterprise_id:
            # The admin API works only in an Enterprise org, so an Org Admin
            # token is not used here. Its sign-in check reports this.
            return _WorkspaceMetadata(url=url)

        team_ids = list_grid_team_ids(slack_client)
        team_id_to_url = (
            self._fetch_team_urls(slack_client, team_ids) if team_ids else {}
        )
        team_id_to_user_emails = (
            fetch_team_user_emails(slack_client, team_ids) if team_ids else {}
        )

        logger.info(
            "Slack Enterprise Grid detected: teams=%s urls_resolved=%s users_scoped=%s",
            len(team_ids),
            len(team_id_to_url),
            sum(len(v) for v in team_id_to_user_emails.values()),
        )
        return _WorkspaceMetadata(
            url=url,
            is_grid=True,
            team_ids=team_ids,
            team_id_to_url=team_id_to_url,
            team_id_to_user_emails=team_id_to_user_emails,
            org_admin=self._org_admin_state(slack_client, auth_response),
        )

    @staticmethod
    def _org_admin_state(
        slack_client: SlackSourceOperations, bot_auth: SlackAuthTestResponse
    ) -> _OrgAdminState:
        """Signs in with the Org Admin token. The token can add the bot when
        it works for the bot's org.

        A token that does not work only stops the adds: the crawl then reads
        the channels that the bot is in, as without the token. The capability
        checks report the cause.
        """
        not_usable = _OrgAdminState(configured=True)
        try:
            admin_auth = slack_client.check_org_admin_auth()
        except (SlackApiError, *SLACK_CONNECTION_ERRORS) as e:
            if _retry_later(e):
                logger.error(
                    "Slack did not complete the Org Admin sign-in (%r). Onyx "
                    "does not add the bot to private channels in this attempt.",
                    e,
                )
                return _OrgAdminState(configured=True, retry_later=True)
            logger.error(
                "Slack rejected the Org Admin token (%s). Onyx does not add the "
                "bot to private channels.",
                e.response.get("error", "") if isinstance(e, SlackApiError) else e,
            )
            return not_usable
        if admin_auth is None:
            return _OrgAdminState()
        if admin_auth.enterprise_id != bot_auth.enterprise_id:
            logger.error(
                "The Org Admin token is for Enterprise org %s, but the bot is in "
                "org %s. Onyx does not add the bot to private channels.",
                admin_auth.enterprise_id,
                bot_auth.enterprise_id,
            )
            return not_usable
        if not bot_auth.user_id:
            logger.error(
                "Slack returned no user id for the bot. Onyx does not add the "
                "bot to private channels."
            )
            return not_usable
        return _OrgAdminState(configured=True, bot_user_id=bot_auth.user_id)

    @staticmethod
    def _fetch_team_urls(
        slack_client: SlackSourceOperations, team_ids: list[str]
    ) -> dict[str, str]:
        team_id_to_url: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=min(8, len(team_ids))) as executor:
            futures = {
                executor.submit(fetch_team_url, slack_client, tid): tid
                for tid in team_ids
            }
            for future in as_completed(futures):
                tid = futures[future]
                try:
                    url = future.result()
                except Exception as e:
                    # one bad team.info must not abort the whole resolution
                    logger.warning("team.info failed for team_id=%s: %s", tid, e)
                    continue
                if url:
                    team_id_to_url[tid] = url
        return team_id_to_url

    def _channels_in_scope(
        self,
        slack_client: SlackSourceOperations,
        retry_later_raises: bool,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> _ChannelsInScope:
        """The channels that the config selects: the channels that the bot
        lists, and with an Org Admin token, the private channels that the bot
        is not in.

        ``retry_later_raises`` is for the slim listing, which pruning reads: a
        listing that misses a channel deletes that channel's documents. So an
        Org Admin error after which a retry can succeed raises there, and so
        does an exact channel entry that names no channel. Any other Org Admin
        error leaves out what the crawl also leaves out.
        """
        grid_team_ids = self.grid_team_ids
        if grid_team_ids:
            listed = get_channels_across_teams(
                slack_client=slack_client, team_ids=grid_team_ids
            )
        else:
            listed = get_channels(slack_client)
        to_join, search_complete = self._org_private_channels_to_join(
            slack_client, listed, retry_later_raises, callback
        )
        channels = filter_channels(
            listed + to_join,
            self.channels,
            self.channel_regex_enabled,
            self.exclude_channels,
            self.exclude_channel_regex_enabled,
            # The crawl reads the selected channels that it can find. The slim
            # listing must not drop a selected channel that it cannot verify.
            require_every_entry=search_complete or retry_later_raises,
        )
        logger.info(
            "Channels in scope: all=%s post_filtering=%s",
            len(listed) + len(to_join),
            len(channels),
        )
        join_ids = {c["id"] for c in to_join}
        return _ChannelsInScope(
            channels=channels,
            ids_to_join={c["id"] for c in channels if c["id"] in join_ids},
        )

    def _backfill_channel_in_scope(
        self, slack_client: SlackSourceOperations, channel_id: str
    ) -> ChannelType | None:
        """The channel of a backfill if an update run would read it now. If
        not, the channel is skipped and logged: Slack does not show it (it
        was deleted, or it is private and the bot left it), or it was archived
        or filtered out after the request. A skipped channel must not fail
        the run, because the request retries until a run succeeds.

        The run joins a public channel that the bot is not in, as an update
        run does. It does not add the bot to a private channel."""
        try:
            channel = _get_channel_by_id(slack_client, channel_id)
        except SlackApiError as e:
            # Slack hides a private channel that the bot is not in.
            if e.response.get("error", "") != "channel_not_found":
                raise
            reason = "Slack does not show it to the bot"
        else:
            if channel.get("is_archived"):
                reason = "it is archived"
            elif channel.get("is_private") and not channel.get("is_member"):
                reason = "the bot is not in it"
            elif not channel_in_scope(
                channel,
                self.channels,
                self.channel_regex_enabled,
                self.exclude_channels,
                self.exclude_channel_regex_enabled,
            ):
                reason = "it is outside the channel filters"
            else:
                return channel
        logger.info("Skipping the backfill of channel %s: %s.", channel_id, reason)
        return None

    def _org_private_channels_to_join(
        self,
        slack_client: SlackSourceOperations,
        listed: list[ChannelType],
        retry_later_raises: bool,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> tuple[list[ChannelType], bool]:
        """The unarchived private channels of the bot's workspaces that the bot
        is not in, read with the Org Admin token, and whether that list is
        complete. Empty and complete without an Org Admin token, and when the
        config selects only channels that the bot lists.

        A complete search is stored and serves each run of the next hour, or
        longer after a long search (``_org_private_channels_ttl_seconds``). A
        listing that fails part way keeps what it read: a channel it missed is
        only not added in this attempt, and the next attempt lists again.
        """
        metadata = self._workspace_metadata
        org_admin = metadata.org_admin if metadata else _OrgAdminState()
        if not org_admin.configured:
            return [], True
        if self._bot_lists_every_selected_channel(listed):
            return [], True
        if org_admin.retry_later and retry_later_raises:
            raise RuntimeError(
                "Slack did not complete the Org Admin sign-in, so Onyx cannot "
                "list the private channels that the bot is not in. A later "
                "run can succeed."
            )
        if self.org_admin_bot_user_id is None:
            return [], False
        team_ids = self.grid_team_ids
        if not team_ids:
            # Without team ids the search covers the whole org, including
            # workspaces that the bot is not deployed to.
            logger.warning(
                "Slack listed no workspace for the bot, so Onyx adds it to no "
                "private channel."
            )
            return [], False
        known_ids = {channel["id"] for channel in listed}

        def not_listed(org_channels: list[ChannelType]) -> list[ChannelType]:
            to_join: list[ChannelType] = []
            for channel in org_channels:
                if channel["id"] not in known_ids:
                    known_ids.add(channel["id"])
                    to_join.append(channel)
            return to_join

        # The slim listing reads the stored search too. It can miss a private
        # channel that opened after the search, but pruning loses documents
        # only if that channel also got them and lost the bot in that time.
        org_channels = (
            _cached_org_private_channels(team_ids) if self.use_redis else None
        )
        if org_channels is not None:
            to_join = not_listed(org_channels)
            logger.info(
                "Private channels that the bot is not in: %s (from the stored search)",
                len(to_join),
            )
            return to_join, True
        org_channels = []
        search_start = time.monotonic()
        try:
            for page in slack_client.search_org_private_channels(team_ids=team_ids):
                # The search of a large org takes more than one hour. A prune
                # holds its lock for one hour, and a permission sync fails
                # after one hour with no progress. A page is progress, and a
                # permission sync does not count an amount of 0.
                if callback is not None:
                    if callback.should_stop():
                        raise RuntimeError(
                            "Slack private channel search: Stop signal detected"
                        )
                    callback.progress("slack_org_private_channels", 1)
                org_channels.extend(
                    _org_channel_stub(conversation)
                    for conversation in page.conversations
                    if conversation.get("id")
                )
        except (SlackApiError, *SLACK_CONNECTION_ERRORS) as e:
            if retry_later_raises and _retry_later(e):
                raise
            to_join = not_listed(org_channels)
            logger.error(
                "Cannot list private channels with the Org Admin token (%s). "
                "Onyx adds the bot only to the %s private channels listed before "
                "the error.",
                e.response.get("error", "")
                if isinstance(e, SlackApiError)
                else repr(e),
                len(to_join),
            )
            return to_join, False
        if self.use_redis:
            _cache_org_private_channels(
                team_ids, org_channels, time.monotonic() - search_start
            )
        to_join = not_listed(org_channels)
        logger.info("Private channels that the bot is not in: %s", len(to_join))
        return to_join, True

    def _bot_lists_every_selected_channel(self, listed: list[ChannelType]) -> bool:
        """True when the config selects channels by id only, as the channel
        picker stores them, and the bot lists each one. An id names one
        channel, so the Org Admin search has nothing to add. A name can match
        a channel in each workspace, so a name entry still needs the search."""
        if not self.channels or self.channel_regex_enabled:
            return False
        listed_ids = {channel["id"] for channel in listed}
        return all(
            _CHANNEL_ID_PATTERN.fullmatch(entry) is not None and entry in listed_ids
            for entry in normalize_channel_entries(self.channels)
        )

    def _add_bot_to_private_channel(
        self,
        slack_client: SlackSourceOperations,
        channel_id: str,
        retry_later_raises: bool = False,
    ) -> bool:
        """Adds the bot to a private channel with the Org Admin token. False
        when Slack refuses; the crawl then skips the channel, as it skips a
        public channel that the bot cannot join. ``retry_later_raises``: see
        ``_channels_in_scope``."""
        bot_user_id = self.org_admin_bot_user_id
        if bot_user_id is None:
            return False
        try:
            slack_client.add_user_to_org_channel(
                channel_id=channel_id, user_id=bot_user_id
            )
        except SlackApiError as e:
            if _added_or_already_member(e):
                return True
            if retry_later_raises and _retry_later(e):
                raise
            error = e.response.get("error", "")
            if error in _ORG_ADMIN_TOKEN_ERRORS:
                logger.error(
                    "Slack rejected the Org Admin token (%s). Onyx stops adding "
                    "the bot to private channels for this attempt.",
                    error,
                )
                self._org_admin_adds_stopped = True
            else:
                logger.warning(
                    "Cannot add the bot to private channel %s (%s). Skipping.",
                    channel_id,
                    error,
                )
            return False
        except SLACK_CONNECTION_ERRORS as e:
            if retry_later_raises:
                raise
            # Every later add would wait out the same retries.
            logger.error(
                "Cannot reach Slack with the Org Admin token (%r). Onyx stops "
                "adding the bot to private channels for this attempt.",
                e,
            )
            self._org_admin_adds_stopped = True
            return False
        logger.info("Added the bot to private channel %s", channel_id)
        return True

    def _open_channel(
        self,
        slack_client: SlackSourceOperations,
        channel_id: str,
        checkpoint: SlackCheckpoint,
        listed: dict[str, ChannelType] | None,
    ) -> ChannelType | None:
        """The channel to crawl, or None when the bot cannot be added to it.

        Slack hides a private channel from the bot until the bot is a member,
        so the channel is read after the add.

        None also when a backfill of new channels opens a channel that left
        its scope after the request: the run skips it. A backfill reads its
        channels here and not at its start, so it reads each one a single
        time, just before it reads the channel's messages.
        """
        if channel_id in checkpoint.channels_to_join:
            return self._add_bot_and_read_channel(slack_client, channel_id)
        if listed is not None and channel_id in listed:
            return listed[channel_id]
        if checkpoint.only_channel_ids is not None:
            return self._backfill_channel_in_scope(slack_client, channel_id)
        return _get_channel_by_id(slack_client, channel_id)

    def _add_bot_and_read_channel(
        self,
        slack_client: SlackSourceOperations,
        channel_id: str,
        retry_later_raises: bool = False,
    ) -> ChannelType | None:
        """Slack hides a private channel from the bot until the bot is a
        member, so the channel is read after the add. When the add fails, the
        bot can still be a member: someone can invite it after the search.
        None when the bot is not in the channel. Another read error raises, as
        the read of a listed channel does.

        None also when someone archived the channel after the search, or its
        name left the channel filters. The search leaves out archived channels
        and the filters saw the name from the search, which can be as old as
        the stored list. So Onyx checks the channel that Slack has now before
        it reads a message. The bot stays in the channel: Slack tells the
        members about each add and each removal."""
        if self._add_bot_to_private_channel(
            slack_client, channel_id, retry_later_raises
        ):
            channel = _get_channel_by_id(slack_client, channel_id)
        else:
            try:
                channel = _get_channel_by_id(slack_client, channel_id)
            except SlackApiError as e:
                # Slack hides a private channel that the bot is not in.
                if e.response.get("error", "") == "channel_not_found":
                    return None
                raise
            if not channel.get("is_member"):
                return None
        if channel.get("is_archived"):
            logger.info(
                "Private channel %s is archived. Onyx does not read it.", channel_id
            )
            return None
        if not channel_in_scope(
            channel,
            self.channels,
            self.channel_regex_enabled,
            self.exclude_channels,
            self.exclude_channel_regex_enabled,
        ):
            logger.warning(
                "Private channel %s has a new name that the connector's channel "
                "filters leave out. Onyx does not read it.",
                channel_id,
            )
            return None
        return channel

    def _move_to_next_channel(
        self,
        slack_client: SlackSourceOperations,
        checkpoint: SlackCheckpoint,
        include_permissions: bool,
        end: SecondsSinceUnixEpoch,
        listed: dict[str, ChannelType] | None = None,
    ) -> None:
        """Opens the first channel that the attempt has not crawled. A channel
        that the bot cannot be added to counts as crawled: it has nothing to
        read. ``listed`` holds channels already read, by id."""
        for channel_id in checkpoint.channel_ids or []:
            if channel_id in checkpoint.channel_completion_map:
                continue
            channel = self._open_channel(slack_client, channel_id, checkpoint, listed)
            if channel is None:
                checkpoint.channel_completion_map[channel_id] = str(end)
                continue
            # The access is read first: if the read fails, the checkpoint keeps
            # the previous channel with its own access, and never pairs this
            # channel with the access of another one.
            if include_permissions:
                try:
                    access = get_channel_access(
                        slack_client=slack_client,
                        channel=channel,
                        user_cache=self.user_cache,
                        team_id_to_user_emails=self.grid_team_id_to_user_emails,
                    )
                except SlackApiError as e:
                    # A channel can close between its open and this read.
                    if not _backfill_channel_is_hidden(checkpoint, e):
                        raise
                    logger.info(
                        "Skipping the backfill of channel %s: Slack does not "
                        "show it to the bot any more.",
                        channel_id,
                    )
                    checkpoint.channel_completion_map[channel_id] = str(end)
                    continue
                checkpoint.current_channel_access = access
            checkpoint.current_channel = channel
            return
        checkpoint.current_channel = None

    def retrieve_all_slim_docs_perm_sync(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        if self.slack_client is None:
            raise ConnectorMissingCredentialError("Slack")

        self._ensure_workspace_metadata()

        return self._slim_docs(self.slack_client, start, end, callback)

    def _slim_docs(
        self,
        slack_client: SlackSourceOperations,
        start: SecondsSinceUnixEpoch | None,
        end: SecondsSinceUnixEpoch | None,
        callback: IndexingHeartbeatInterface | None,
    ) -> GenerateSlimDocumentOutput:
        """Lists the same channels as the crawl. With an Org Admin token, this
        adds the bot to each private channel that it is not in, so that a
        channel that someone removed the bot from is still listed and pruning
        keeps its documents."""
        scope = self._channels_in_scope(
            slack_client, retry_later_raises=True, callback=callback
        )
        # Every channel in scope is one that the config names.
        exact_selection = bool(self.channels) and not self.channel_regex_enabled

        def open_channel(channel: ChannelType) -> ChannelType | None:
            if channel["id"] not in scope.ids_to_join:
                return channel
            # An add cannot be undone, and Slack tells the channel about it.
            if callback is not None and callback.should_stop():
                raise RuntimeError("Slack slim listing: Stop signal detected")
            opened = self._add_bot_and_read_channel(
                slack_client, channel["id"], retry_later_raises=True
            )
            if opened is None and exact_selection:
                # As for a selected channel that the listing cannot find.
                raise RuntimeError(
                    f"Onyx cannot read the selected private channel "
                    f"'{channel['name']}': it cannot add the bot, or the channel "
                    "is archived or has a new name. So it cannot list the "
                    "channel's messages."
                )
            return opened

        yield from _get_all_doc_ids(
            slack_client=slack_client,
            channels=scope.channels,
            open_channel=open_channel,
            msg_filter_func=self.msg_filter_func,
            callback=callback,
            workspace_url=self.workspace_url,
            start=start,
            end=end,
            team_id_to_url=self.grid_team_id_to_url,
            team_id_to_user_emails=self.grid_team_id_to_user_emails,
        )

    def _load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: SlackCheckpoint,
        include_permissions: bool = False,
    ) -> CheckpointOutput[SlackCheckpoint]:
        """Rough outline:

        Step 1: Get all channels, yield back Checkpoint.
        Step 2: Loop through each channel. For each channel:
            Step 2.1: Get messages within the time range.
            Step 2.2: Process messages in parallel, yield back docs.
            Step 2.3: Update checkpoint with new_oldest, seen_thread_ts, and current_channel.
                      Slack returns messages from newest to oldest, so we need to keep track of
                      the latest message we've seen in each channel.
            Step 2.4: If there are no more messages in the channel, switch the current
                      channel to the next channel.
        """
        num_channels_remaining = 0

        if self.slack_client is None or self.text_cleaner is None:
            raise ConnectorMissingCredentialError("Slack")

        self._ensure_workspace_metadata()

        checkpoint = copy.deepcopy(checkpoint)

        # if this is the very first time we've called this, need to
        # get all relevant channels and save them into the checkpoint
        if checkpoint.channel_ids is None:
            if checkpoint.only_channel_ids is not None:
                # ``_open_channel`` reads each channel when the run gets to
                # it, and skips one that left the scope: one read for each
                # channel.
                checkpoint.channel_ids = list(checkpoint.only_channel_ids)
                self._move_to_next_channel(
                    self.slack_client, checkpoint, include_permissions, end
                )
                checkpoint.has_more = checkpoint.current_channel is not None
                return checkpoint

            scope = self._channels_in_scope(self.slack_client, retry_later_raises=False)
            filtered_channels = scope.channels
            ids_to_join = scope.ids_to_join
            checkpoint.channel_ids = [c["id"] for c in filtered_channels]
            checkpoint.channels_to_join = [
                c["id"] for c in filtered_channels if c["id"] in ids_to_join
            ]
            if len(filtered_channels) == 0:
                checkpoint.has_more = False
                return checkpoint

            self._move_to_next_channel(
                self.slack_client,
                checkpoint,
                include_permissions,
                end,
                listed={c["id"]: c for c in filtered_channels},
            )
            checkpoint.has_more = checkpoint.current_channel is not None
            return checkpoint

        final_channel_ids = checkpoint.channel_ids
        for channel_id in final_channel_ids:
            if channel_id not in checkpoint.channel_completion_map:
                num_channels_remaining += 1

        logger.info(
            "Channels - current status: processed=%s remaining=%s total=%s",
            len(final_channel_ids) - num_channels_remaining,
            num_channels_remaining,
            len(final_channel_ids),
        )

        channel = checkpoint.current_channel
        if channel is None:
            raise ValueError("current_channel key not set in checkpoint")

        channel_id = channel["id"]
        if channel_id not in final_channel_ids:
            raise ValueError(f"Channel {channel_id} not found in checkpoint")

        channel_created = channel["created"]

        seen_thread_ts = set(checkpoint.seen_thread_ts)

        try:
            num_bot_filtered_messages = 0
            num_other_filtered_messages = 0

            oldest = str(start) if start else None
            latest = str(end)

            channel_message_ts = checkpoint.channel_completion_map.get(channel_id)
            if channel_message_ts:
                oldest = channel_message_ts

            logger.debug(
                "Getting messages for channel %s within range %s - %s",
                channel,
                oldest,
                latest,
            )

            try:
                page = _get_messages(channel, self.slack_client, oldest, latest)
            except SlackApiError as e:
                # A channel can close between two pages.
                if not _backfill_channel_is_hidden(checkpoint, e):
                    raise
                logger.info(
                    "Skipping the rest of the backfill of channel %s: Slack "
                    "does not show it to the bot any more.",
                    channel_id,
                )
                page = None
            message_batch, has_more_in_channel = page or ([], False)
            # The node goes out on the first page, and only for a channel that
            # the bot reads. The first link of a node to a pair queues the
            # backfill of the channel's older messages, and a channel that
            # refuses the join must keep that for the run that reads it.
            if page is not None and not channel_message_ts:
                yield _channel_to_hierarchy_node(
                    channel,
                    checkpoint.current_channel_access,
                    self.workspace_url,
                    team_id_to_url=self.grid_team_id_to_url,
                )

            logger.info(
                "Retrieved messages: len(message_batch)=%r channel=%r oldest=%r latest=%r",
                len(message_batch),
                channel,
                oldest,
                latest,
            )

            new_oldest = message_batch[0]["ts"] if message_batch else latest

            num_threads_start = len(seen_thread_ts)

            with ThreadPoolExecutor(max_workers=self.num_threads) as executor:
                # NOTE(rkuo): this seems to be assuming the slack sdk is thread safe.
                # That's a very bold assumption! Haven't seen a direct issue with this
                # yet, but likely not correct to rely on.

                futures: list[Future[ProcessedSlackMessage]] = []
                for message in message_batch:
                    # Capture the current context so that the thread gets the current tenant ID
                    current_context = contextvars.copy_context()
                    futures.append(
                        executor.submit(  # ty: ignore[invalid-argument-type]
                            current_context.run,
                            _process_message,
                            message=message,
                            slack_client=self.slack_client,
                            channel=channel,
                            slack_cleaner=self.text_cleaner,
                            user_cache=self.user_cache,
                            seen_thread_ts=seen_thread_ts,
                            channel_access=checkpoint.current_channel_access,
                            msg_filter_func=self.msg_filter_func,
                            team_id_to_url=(self.grid_team_id_to_url),
                        )
                    )

                for future in as_completed(futures):
                    processed_slack_message = future.result()
                    doc = processed_slack_message.doc
                    thread_or_message_ts = processed_slack_message.thread_or_message_ts
                    failure = processed_slack_message.failure
                    if doc:
                        # handle race conditions here since this is single
                        # threaded. Multi-threaded _process_message reads from this
                        # but since this is single threaded, we won't run into simul
                        # writes. At worst, we can duplicate a thread, which will be
                        # deduped later on.
                        if thread_or_message_ts not in seen_thread_ts:
                            yield doc

                        seen_thread_ts.add(thread_or_message_ts)
                    elif processed_slack_message.filter_reason:
                        if (
                            processed_slack_message.filter_reason
                            == SlackMessageFilterReason.BOT
                        ):
                            num_bot_filtered_messages += 1
                        else:
                            num_other_filtered_messages += 1
                    elif failure:
                        yield failure

            num_threads_processed = len(seen_thread_ts) - num_threads_start

            # calculate a percentage progress for the current channel by determining
            # how much of the time range we've processed so far
            new_oldest_seconds_epoch = SecondsSinceUnixEpoch(new_oldest)
            range_start = start or max(0, channel_created)
            if new_oldest_seconds_epoch < range_start:
                range_complete = 0.0
            else:
                range_complete = new_oldest_seconds_epoch - range_start

            range_total = end - range_start
            if range_total <= 0:
                range_total = 1
            range_percent_complete = range_complete / range_total * 100.0

            num_filtered = num_bot_filtered_messages + num_other_filtered_messages
            log_func = logger.warning if num_bot_filtered_messages > 0 else logger.info
            log_func(
                f"Message processing stats: "
                f"batch_len={len(message_batch)} "
                f"batch_yielded={num_threads_processed} "
                f"filtered={num_filtered} "
                f"(bot={num_bot_filtered_messages} other={num_other_filtered_messages}) "
                f"total_threads_seen={len(seen_thread_ts)}"
            )

            logger.info(
                "Current channel processing stats: range_start=%r range_end=%s percent_complete=range_percent_complete=%s",
                range_start,
                end,
                format(range_percent_complete, ".2f"),
            )

            checkpoint.seen_thread_ts = list(seen_thread_ts)
            checkpoint.channel_completion_map[channel["id"]] = new_oldest

            # bypass channels where the first set of messages seen are all
            # filtered (bots + disallowed subtypes like channel_join)
            # check at least MIN_BOT_MESSAGE_THRESHOLD messages are in the batch
            # we shouldn't skip based on a small sampling of messages
            if (
                channel_message_ts is None
                and len(message_batch) > SlackConnector.BOT_CHANNEL_MIN_BATCH_SIZE
            ):
                if num_filtered > SlackConnector.BOT_CHANNEL_PERCENTAGE_THRESHOLD * len(
                    message_batch
                ):
                    logger.warning(
                        "Bypassing this channel since it appears to be mostly bot messages"
                    )
                    has_more_in_channel = False

            if not has_more_in_channel:
                num_channels_remaining -= 1
                self._move_to_next_channel(
                    self.slack_client, checkpoint, include_permissions, end
                )

            checkpoint.has_more = checkpoint.current_channel is not None

            channels_processed = len(final_channel_ids) - num_channels_remaining
            channels_percent_complete = (
                channels_processed / len(final_channel_ids) * 100.0
            )
            logger.info(
                "All channels processing stats: processed=%s remaining=%s total=%s percent_complete=%s",
                len(final_channel_ids) - num_channels_remaining,
                num_channels_remaining,
                len(final_channel_ids),
                format(channels_percent_complete, ".2f"),
            )
        except Exception as e:
            logger.exception("Error processing channel %s", channel["name"])
            yield ConnectorFailure(
                failed_entity=EntityFailure(
                    entity_id=channel["id"],
                    missed_time_range=(
                        datetime.fromtimestamp(start, tz=timezone.utc),
                        datetime.fromtimestamp(end, tz=timezone.utc),
                    ),
                ),
                failure_message=str(e),
                exception=e,
            )

        return checkpoint

    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: SlackCheckpoint,
    ) -> CheckpointOutput[SlackCheckpoint]:
        return self._load_from_checkpoint(
            start, end, checkpoint, include_permissions=False
        )

    def load_from_checkpoint_with_perm_sync(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: SlackCheckpoint,
    ) -> CheckpointOutput[SlackCheckpoint]:
        return self._load_from_checkpoint(
            start, end, checkpoint, include_permissions=True
        )

    @override
    def reindex(
        self,
        errors: list[ConnectorFailure],
        include_permissions: bool = False,
    ) -> Generator[Document | ConnectorFailure | HierarchyNode, None, None]:
        """Reads failed threads again by doc id, one channel at a time.
        Entity failures are skipped: they name a channel, not a document."""
        if self.slack_client is None or self.text_cleaner is None:
            raise ConnectorMissingCredentialError("Slack")

        targets_by_channel: dict[str, dict[str, str]] = {}
        for error in errors:
            if error.failed_document is None:
                continue
            doc_id = error.failed_document.document_id
            match = _DOC_ID_PATTERN.fullmatch(doc_id)
            if match is None:
                yield _reindex_failure(
                    doc_id,
                    f"Cannot parse Slack doc id '{doc_id}'; expected "
                    "'<channel_id>__<thread_ts>'.",
                )
                continue
            targets_by_channel.setdefault(match["channel_id"], {})[doc_id] = match[
                "thread_ts"
            ]

        if not targets_by_channel:
            return

        self._ensure_workspace_metadata()

        for channel_id, targets in targets_by_channel.items():
            opened = self._open_channel_for_reindex(
                self.slack_client, channel_id, include_permissions
            )
            if isinstance(opened, str):
                for doc_id in targets:
                    yield _reindex_failure(doc_id, opened)
                continue

            channel, channel_access = opened
            yield _channel_to_hierarchy_node(
                channel,
                channel_access,
                self.workspace_url,
                team_id_to_url=self.grid_team_id_to_url,
            )
            for doc_id, thread_ts in targets.items():
                yield self._reindex_thread(
                    slack_client=self.slack_client,
                    slack_cleaner=self.text_cleaner,
                    channel=channel,
                    channel_access=channel_access,
                    doc_id=doc_id,
                    thread_ts=thread_ts,
                )

    def _open_channel_for_reindex(
        self,
        slack_client: SlackSourceOperations,
        channel_id: str,
        include_permissions: bool,
    ) -> tuple[ChannelType, ExternalAccess | None] | str:
        """The channel and its access, or the reason its targets fail. Applies
        the same channel scope as the crawl."""
        try:
            channel = _get_channel_by_id(slack_client, channel_id)
        except Exception as e:
            _raise_if_run_level_error(e)
            return f"Cannot read Slack channel {channel_id}: {e}"

        if channel.get("is_im") or channel.get("is_mpim"):
            return f"Slack conversation {channel_id} is a direct message; the connector indexes channels only."
        if channel.get("is_archived"):
            return f"Slack channel #{channel['name']} is archived; the connector skips archived channels."
        if not channel_in_scope(
            channel,
            self.channels,
            self.channel_regex_enabled,
            self.exclude_channels,
            self.exclude_channel_regex_enabled,
        ):
            return f"Slack channel #{channel['name']} is outside the connector's channel filters."

        try:
            _join_channel(slack_client, channel)
            channel_access = (
                get_channel_access(
                    slack_client=slack_client,
                    channel=channel,
                    user_cache=self.user_cache,
                    team_id_to_user_emails=self.grid_team_id_to_user_emails,
                )
                if include_permissions
                else None
            )
        except Exception as e:
            _raise_if_run_level_error(e)
            return f"Cannot open Slack channel #{channel['name']}: {e}"
        return channel, channel_access

    def _reindex_thread(
        self,
        slack_client: SlackSourceOperations,
        slack_cleaner: SlackTextCleaner,
        channel: ChannelType,
        channel_access: ExternalAccess | None,
        doc_id: str,
        thread_ts: str,
    ) -> Document | ConnectorFailure:
        try:
            thread = get_thread(
                slack_client=slack_client, channel=channel, thread_id=thread_ts
            )
            # The crawl ids a thread by its first kept message, which is a
            # reply when the root is filtered. Read the whole thread then.
            root_ts = thread[0].get("thread_ts") if thread else None
            if root_ts and root_ts != thread[0]["ts"]:
                thread = get_thread(
                    slack_client=slack_client, channel=channel, thread_id=root_ts
                )
            doc, _ = _thread_to_filtered_doc(
                thread=thread,
                slack_client=slack_client,
                channel=channel,
                slack_cleaner=slack_cleaner,
                user_cache=self.user_cache,
                channel_access=channel_access,
                msg_filter_func=self.msg_filter_func,
                team_id_to_url=self.grid_team_id_to_url,
            )
        except Exception as e:
            _raise_if_run_level_error(e)
            logger.exception("Error reindexing Slack doc %s", doc_id)
            return _reindex_failure(
                doc_id, f"Cannot read Slack thread {doc_id}: {e}", e
            )

        if doc is None:
            return _reindex_failure(
                doc_id,
                f"Slack thread {doc_id} has no message the connector indexes "
                "(all are filtered, e.g. bot messages).",
            )
        if doc.id != doc_id:
            return _reindex_failure(
                doc_id,
                f"Slack message {doc_id} is now part of document {doc.id}.",
            )
        return doc

    def validate_connector_settings(self) -> None:
        """
        1. Verify any channel include/exclude regexes compile.
        2. Verify the bot token is valid for the workspace (via auth_test).
        3. Ensure the bot has enough scope to list channels.

        Channel existence (for non-regex includes) is validated during indexing
        via filter_channels, not here.
        """
        # Config-shape validation. Pairing creation runs the named capability
        # checks instead (``slack/capability_checks.py``), where
        # ``_ChannelPatternsCheck`` mirrors this.
        if self.channel_regex_enabled:
            validate_channel_regexes(self.channels, "channel")
        if self.exclude_channel_regex_enabled:
            validate_channel_regexes(self.exclude_channels, "excluded channel")

        if self.slack_client is None:
            raise ConnectorMissingCredentialError("Slack credentials not loaded.")

        try:
            # 1) Validate connection to workspace. ``fast=True``: validation is
            # a synchronous user-facing path, so it must not serialize on the
            # coordinated client's shared rate-limit lock.
            auth_response = self.slack_client.check_auth(fast=True)
            if not auth_response.ok:
                error_msg = auth_response.error or "Unknown error from Slack auth_test"
                raise ConnectorValidationError(f"Failed Slack auth_test: {error_msg}")

            # 2) Grid: an org-wide token lists channels and users one workspace
            # at a time, so this also verifies team:read.
            team_id: str | None = None
            if auth_response.enterprise_id:
                team_id = first_grid_team_id(self.slack_client, fast=True)
                if team_id is None:
                    # A request without a team_id fails on an org-wide token.
                    raise ConnectorValidationError(
                        "Slack listed no workspace for this Enterprise Grid org "
                        "(`auth.teams.list`), so Onyx cannot list its channels. "
                        "Check that the app is installed to a workspace in the org."
                    )

            test_resp = next(
                self.slack_client.list_channels(
                    variant=SlackChannelVariant.PUBLIC,
                    channel_types=["public_channel"],
                    team_id=team_id,
                    limit=1,
                    fast=True,
                )
            )
            if not test_resp.ok:
                error_msg = test_resp.error or "Unknown error from Slack"
                if error_msg == "invalid_auth":
                    raise ConnectorValidationError(
                        f"Invalid Slack bot token ({error_msg})."
                    )
                elif error_msg == "not_authed":
                    raise CredentialExpiredError(
                        f"Invalid or expired Slack bot token ({error_msg})."
                    )
                raise UnexpectedValidationError(
                    f"Slack API returned a failure: {error_msg}"
                )

            # 3) Grid: verify the users scopes that public-channel ACLs depend
            # on, so a missing scope fails here instead of at index time.
            if team_id:
                next(self.slack_client.list_users(team_id=team_id, limit=1, fast=True))

            # 4) If channels are specified and regex is not enabled, verify each is accessible
            # NOTE: removed this for now since it may be too slow for large workspaces which may
            # have some automations which create a lot of channels (100k+)

        except SlackApiError as e:
            slack_error = e.response.get("error", "")
            if slack_error == "ratelimited":
                # Handle rate limiting specifically
                retry_after = (
                    parse_retry_after_seconds(e.response.headers.get("Retry-After"))
                    or 1
                )
                logger.warning(
                    "Slack API rate limited during validation. Retry suggested after %s seconds. Proceeding with validation, but be aware that connector operations might be throttled.",
                    retry_after,
                )
                # Continue validation without failing - the connector is likely valid but just rate limited
                return
            elif slack_error == "missing_scope":
                needed_scope = e.response.get("needed", "")
                if needed_scope == "team:read" or needed_scope == "auth.teams:read":
                    raise InsufficientPermissionsError(
                        "Slack Enterprise Grid org detected but the bot token "
                        "lacks the `team:read` scope required to list workspaces "
                        "(auth.teams.list)."
                    )
                if needed_scope in ("users:read", "users:read.email"):
                    raise InsufficientPermissionsError(
                        "Slack Enterprise Grid org detected but the bot token "
                        f"lacks the `{needed_scope}` scope required to scope "
                        "public channels to workspace members (users.list)."
                    )
                raise InsufficientPermissionsError(
                    "Slack bot token lacks the necessary scope to list/access channels. "
                    "Please ensure your Slack app has 'channels:read' (and/or 'groups:read' for private channels)."
                )
            elif slack_error == "invalid_auth":
                raise CredentialExpiredError(
                    f"Invalid Slack bot token ({slack_error})."
                )
            elif slack_error == "not_authed":
                raise CredentialExpiredError(
                    f"Invalid or expired Slack bot token ({slack_error})."
                )
            elif slack_error == "account_inactive":
                raise CredentialExpiredError(
                    f"Slack workspace or bot user is deactivated ({slack_error})."
                )
            elif slack_error == "token_revoked":
                raise CredentialExpiredError(
                    f"Slack bot token has been revoked ({slack_error})."
                )
            raise UnexpectedValidationError(
                f"Unexpected Slack error '{slack_error}' during settings validation."
            )
        except (ConnectorValidationError, InconclusiveValidationError):
            raise
        except Exception as e:
            raise UnexpectedValidationError(
                f"Unexpected error during Slack settings validation: {e}"
            )

    @override
    def build_dummy_checkpoint(self) -> SlackCheckpoint:
        return SlackCheckpoint(
            channel_ids=None,
            channel_completion_map={},
            current_channel=None,
            current_channel_access=None,
            seen_thread_ts=[],
            channels_to_join=[],
            has_more=True,
        )

    @override
    def build_parent_backfill_checkpoint(
        self, parent_raw_node_ids: list[str]
    ) -> SlackCheckpoint:
        checkpoint = self.build_dummy_checkpoint()
        checkpoint.only_channel_ids = parent_raw_node_ids
        return checkpoint

    @override
    def validate_checkpoint_json(self, checkpoint_json: str) -> SlackCheckpoint:
        return SlackCheckpoint.model_validate_json(checkpoint_json)


if __name__ == "__main__":
    import os
    import time

    from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
    from shared_configs.contextvars import get_current_tenant_id

    slack_channel = os.environ.get("SLACK_CHANNEL")
    connector = SlackConnector(
        channels=[slack_channel] if slack_channel else None,
    )

    provider = OnyxStaticCredentialsProvider(
        tenant_id=get_current_tenant_id(),
        connector_name="slack",
        credential_json={
            "slack_bot_token": os.environ["SLACK_BOT_TOKEN"],
        },
    )
    connector.set_credentials_provider(provider)

    current = time.time()
    one_day_ago = current - 24 * 60 * 60  # 1 day

    checkpoint = connector.build_dummy_checkpoint()

    gen = connector.load_from_checkpoint(
        one_day_ago,
        current,
        checkpoint,
    )
    try:
        for document_or_failure in gen:
            if isinstance(document_or_failure, Document):
                print(document_or_failure)
            elif isinstance(document_or_failure, ConnectorFailure):
                print(document_or_failure)
    except StopIteration as e:
        checkpoint = e.value
        print("Next checkpoint:", checkpoint)

    print("Next checkpoint:", checkpoint)
