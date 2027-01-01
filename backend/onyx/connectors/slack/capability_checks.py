"""Capability checks for the Slack connector.

Each check probes one permission assumption the connector makes at indexing or
doc-permission-sync time by composing the same gateway operations production
code calls (``limit=1`` where possible). Checks need no connector instance: the
runner constructs the registered ``SlackSourceOperations`` gateway from the
credential and hands it to every check via the context, so checks run
config-less at credential-creation time (except the config-reading checks,
which are skipped until a config exists).

Slack registers no EXTERNAL_GROUP_SYNC checks: group sync is unregistered for
Slack by design (``sync_params.py``), so that capability stays NOT_APPLICABLE.

Scope-to-capability mapping (see also the OAuth scope list in
``ee/onyx/server/oauth/slack.py``):

- ``channels:read``    -> INDEXING (public channel listing and metadata),
  DOC_PERMISSION_SYNC (channel enumeration for ACLs)
- ``groups:read``      -> INDEXING (private channels), DOC_PERMISSION_SYNC
  (private member ACLs); both silently fall back to public-only without it
- ``channels:history`` / ``groups:history`` -> INDEXING (message and thread
  reads)
- ``channels:join``    -> INDEXING (self-join public channels)
- ``team:read``        -> INDEXING and DOC_PERMISSION_SYNC on Enterprise Grid
  (workspace enumeration)
- ``users:read``       -> INDEXING (author names; degrades to raw ids),
  DOC_PERMISSION_SYNC (member-to-profile resolution)
- ``users:read.email`` -> DOC_PERMISSION_SYNC (member-to-email resolution)

With the Org Admin method, the credential also holds an Org Admin user token.
Its user scopes ``admin.conversations:read`` and ``admin.conversations:write``
-> INDEXING (find every private channel and add the bot to it). The Org Admin
checks do not apply to a bot-only credential.
"""

from collections.abc import Iterator
from itertools import chain, islice
from typing import Any, NoReturn, cast

from pydantic import BaseModel

from onyx.configs.slack_configs import SLACK_DOMAIN
from onyx.connectors.capability_checks.findings import bounded_options
from onyx.connectors.capability_checks.form_state import FormState
from onyx.connectors.capability_checks.models import (
    MAX_FINDING_OPTIONS,
    CapabilityCheck,
    CapabilityCheckContext,
    CheckAdvisory,
    CheckFindingKey,
    CheckNotApplicableError,
    CheckOutput,
    CheckStep,
    CredentialCapability,
    OptionsFinding,
    form_config,
    sign_in_timeout_text,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    CredentialInvalidError,
    InconclusiveValidationError,
    InsufficientPermissionsError,
    NothingToCheckError,
    RateLimitedValidationError,
    UnexpectedValidationError,
    UnreachableValidationError,
    ValidationError,
)
from onyx.connectors.models import CheckRowText, counted
from onyx.connectors.slack.config import SlackConnectorConfig
from onyx.connectors.slack.connector import (
    channel_in_scope,
    channel_keys,
    get_channels,
    get_channels_across_teams,
    list_grid_team_ids,
    list_token_teams,
    normalize_channel_entries,
    validate_channel_regexes,
)
from onyx.connectors.slack.models import (
    ChannelPattern,
    ChannelType,
    GridTeam,
    HistoryRows,
    Rejection,
)
from onyx.connectors.slack.source_operations import (
    SLACK_AUTH_METHOD_KEY,
    SLACK_CONNECTION_ERRORS,
    SlackApiError,
    SlackAuthMethod,
    SlackAuthTestResponse,
    SlackChannelVariant,
    SlackSourceOperations,
    SlackTeamsPage,
    org_admin_token,
    slack_api_error_detail,
)
from onyx.connectors.source_operations import SourceOperations
from onyx.db.enums import AccessType
from onyx.utils.logger import setup_logger

logger = setup_logger()

_SLACK_DOCS_LINK = (
    "https://docs.onyx.app/admins/connectors/official/slack/slack_indexed"
)
_TIMEOUT_TEXT = CheckRowText(
    summary="Timed out",
    description=(
        "The check stopped after {time_limit}.\nRe-run the checks when no Slack "
        "indexing job is running."
    ),
)

_ADD_SCOPE_REMEDIATION = (
    "Add the `{scope}` bot scope under OAuth & Permissions in the Slack app "
    "settings and reinstall the app to the workspace."
)

# Page size when sampling users for email visibility. Workspaces commonly have
# many bot/deactivated users, so sample enough to nearly always include a human
# member.
_EMAIL_PROBE_PAGE_SIZE = 100

# Hang guard for the full-workspace channel enumeration, the one multi-page
# probe: triple the 600s ``CAPABILITY_CHECK_TIMEOUT_SECONDS`` default, since the
# gateway's redis-coordinated client also serves any concurrently running
# indexing job's rate-limit backoff.
_CHANNEL_ENUMERATION_TIMEOUT_SECONDS = 1800.0

# Bound on the search for one channel of a type. Slack applies ``limit`` before
# it filters by type, so a page can be empty and still have a cursor; the
# search follows the cursor across this many pages, about 200 channels in all.
# Two requests stay well inside the check timeout.
_CHANNEL_SCAN_PAGE_SIZE = 100
_CHANNEL_SCAN_PAGE_LIMIT = 2
_CHANNEL_SCAN_BOUND = _CHANNEL_SCAN_PAGE_SIZE * _CHANNEL_SCAN_PAGE_LIMIT

_TEAM_COUNT_PAGE_LIMIT = 5

# On Grid, the bounded search scans this many workspaces in turn, so a bot that
# is in a private channel of a later workspace only is still found.
_GRID_SCAN_TEAM_LIMIT = 5
_SCAN_SCOPE = (
    f"the first {_CHANNEL_SCAN_BOUND} channels of each workspace scanned "
    f"(up to {_GRID_SCAN_TEAM_LIMIT} workspaces)"
)

# The picker lists up to this many private channels before the public ones, so
# an org with many public channels still shows its private channels.
_PRIVATE_OPTION_RESERVE = 200

_NOT_ON_GRID_MESSAGE = "The workspace is not on Enterprise Grid."

_CHANNELS_FIELD = "channels"
_BOT_TOKEN_KEY = "slack_bot_token"
_BOT_TOKEN_PREFIX = "xoxb-"
_USER_TOKEN_PREFIX = "xoxp-"
_ORG_ADMIN_SCOPES = ("admin.conversations:read", "admin.conversations:write")
# The bot scopes that reading a private channel needs.
_BOT_PRIVATE_SCOPES = ("groups:read", "groups:history")
_NO_ORG_ADMIN_MESSAGE = "The account has no Org Admin token."

_AUTH_CHECK_ID = "slack_token_auth"
_ORG_ADMIN_AUTH_CHECK_ID = "slack_org_admin_token_auth"
_ORG_PRIVATE_LISTING_CHECK_ID = "slack_org_private_channel_listing"
_GRID_LISTING_CHECK_ID = "slack_grid_workspace_listing"
_PUBLIC_LISTING_CHECK_ID = "slack_public_channel_listing"
_PRIVATE_LISTING_CHECK_ID = "slack_private_channel_listing"
_PERM_SYNC_PRIVATE_LISTING_CHECK_ID = "slack_perm_sync_private_channel_listing"
# check_id to the checks it runs after, in run order.
_DEPENDS_ON: dict[str, tuple[str, ...]] = {
    _ORG_ADMIN_AUTH_CHECK_ID: (_AUTH_CHECK_ID,),
    _ORG_PRIVATE_LISTING_CHECK_ID: (_ORG_ADMIN_AUTH_CHECK_ID, _GRID_LISTING_CHECK_ID),
    _GRID_LISTING_CHECK_ID: (_AUTH_CHECK_ID,),
    _PUBLIC_LISTING_CHECK_ID: (_AUTH_CHECK_ID,),
    "slack_readable_channel_listing": (_PUBLIC_LISTING_CHECK_ID,),
    "slack_perm_sync_channel_listing": (_AUTH_CHECK_ID,),
    "slack_message_history_read": (_PUBLIC_LISTING_CHECK_ID,),
    "slack_channel_join_scope": (_AUTH_CHECK_ID,),
    "slack_configured_channels_visible": (_PUBLIC_LISTING_CHECK_ID,),
    _PRIVATE_LISTING_CHECK_ID: (_AUTH_CHECK_ID,),
    _PERM_SYNC_PRIVATE_LISTING_CHECK_ID: (_AUTH_CHECK_ID,),
    "slack_private_message_history_read": (_PRIVATE_LISTING_CHECK_ID,),
    "slack_private_channel_member_listing": (_PERM_SYNC_PRIVATE_LISTING_CHECK_ID,),
    "slack_user_profile_read": (_AUTH_CHECK_ID,),
    "slack_user_email_visibility": (_AUTH_CHECK_ID,),
    "slack_grid_public_channel_scoping": (_GRID_LISTING_CHECK_ID,),
}
_ROW_IDS: dict[str, str] = {
    "slack_readable_channel_listing": _PUBLIC_LISTING_CHECK_ID,
    "slack_perm_sync_channel_listing": _PUBLIC_LISTING_CHECK_ID,
    _PERM_SYNC_PRIVATE_LISTING_CHECK_ID: _PRIVATE_LISTING_CHECK_ID,
}


def _need(scope: str) -> str:
    """The line that says what the bot token needs."""
    return f"Add the `{scope}` bot scope, then reinstall the app."


def _channel_name(channel: dict[str, Any]) -> str:
    return str(channel.get("name") or channel["id"])


def _caveat_output(summary: str, caveat: str) -> CheckOutput:
    """A passing result that says what the check did not verify."""
    return CheckOutput(summary=summary, advisories=[CheckAdvisory(message=caveat)])


def _slack_client(context: CapabilityCheckContext) -> SlackSourceOperations:
    gateway: SourceOperations | None = context.source_operations
    if not isinstance(gateway, SlackSourceOperations):
        raise TypeError(
            "Bug: The runner constructs the registered gateway for migrated sources."
        )
    return gateway


_TOKEN_REJECTED_ROW = CheckRowText(
    summary="Slack rejected the bot token",
    description=(
        "Slack does not accept this token.\nIn Slack, open the app's OAuth & "
        "Permissions page and copy the Bot User OAuth Token."
    ),
)
_REJECTIONS: dict[str, Rejection] = {
    "invalid_auth": Rejection(
        message="Invalid or expired Slack bot token (invalid_auth).",
        row=_TOKEN_REJECTED_ROW,
    ),
    "not_authed": Rejection(
        message="Invalid or expired Slack bot token (not_authed).",
        row=_TOKEN_REJECTED_ROW,
    ),
    "account_inactive": Rejection(
        message="Slack workspace or bot user is deactivated (account_inactive).",
        row=CheckRowText(
            summary="Workspace or bot user is deactivated",
            description=(
                "Slack deactivated the workspace or the bot user.\nInstall the "
                "Slack app to an active workspace."
            ),
        ),
    ),
    "token_revoked": Rejection(
        message="Slack bot token has been revoked (token_revoked).",
        row=CheckRowText(
            summary="Bot token was revoked",
            description=(
                "Someone revoked the token or uninstalled the app.\nReinstall the "
                "Slack app to the workspace."
            ),
        ),
    ),
    "token_expired": Rejection(
        message="Slack bot token has expired (token_expired).",
        row=CheckRowText(
            summary="Bot token expired",
            description=(
                "The token expired.\nReinstall the Slack app and copy the new Bot "
                "User OAuth Token."
            ),
        ),
    ),
}


_ORG_ADMIN_TOKEN_REJECTED_ROW = CheckRowText(
    summary="Slack rejected the Org Admin token",
    description=(
        "Slack does not accept this token.\nIn Slack, open the app's OAuth & "
        "Permissions page and copy the User OAuth Token."
    ),
)
_ORG_ADMIN_REINSTALL_ROW = CheckRowText(
    summary="Org Admin token no longer works",
    description=(
        "The token was revoked or expired, or the app was removed.\nInstall the "
        "app on the org again and copy the new User OAuth Token."
    ),
)
_ORG_ADMIN_REJECTIONS: dict[str, Rejection] = {
    "invalid_auth": Rejection(
        message="Invalid or expired Slack Org Admin token (invalid_auth).",
        row=_ORG_ADMIN_TOKEN_REJECTED_ROW,
    ),
    "not_authed": Rejection(
        message="Invalid or expired Slack Org Admin token (not_authed).",
        row=_ORG_ADMIN_TOKEN_REJECTED_ROW,
    ),
    "account_inactive": Rejection(
        message="The Slack user of the Org Admin token is deactivated "
        "(account_inactive).",
        row=CheckRowText(
            summary="Org Admin is deactivated",
            description=(
                "Slack deactivated the user who installed the app.\nInstall the "
                "app on the org as an active Org Admin or Owner."
            ),
        ),
    ),
    "token_revoked": Rejection(
        message="Slack Org Admin token has been revoked (token_revoked).",
        row=_ORG_ADMIN_REINSTALL_ROW,
    ),
    "token_expired": Rejection(
        message="Slack Org Admin token has expired (token_expired).",
        row=_ORG_ADMIN_REINSTALL_ROW,
    ),
}


def _error_slug(e: Exception) -> str:
    """Slack's error code for an API error, or the class of a connection error."""
    if not isinstance(e, SlackApiError):
        return type(e).__name__
    return str(e.response.get("error", "")) if e.response is not None else ""


# The errors that end a private channel search part way: the Slack calls, and
# the validation errors that the check helpers (``_auth_test``,
# ``_grid_workspaces``) raise for a failed bot call.
_SEARCH_ERRORS = (SlackApiError, ValidationError, *SLACK_CONNECTION_ERRORS)


def _search_error_name(e: Exception) -> str:
    """The Slack error code or connection error class behind ``e``, also when
    a check helper raised it as a validation error."""
    cause: BaseException | None = e
    while cause is not None:
        if isinstance(cause, (SlackApiError, *SLACK_CONNECTION_ERRORS)):
            return _error_slug(cause)
        cause = cause.__cause__
    return type(e).__name__


def _raise_for_slack_api_error(
    e: SlackApiError,
    *,
    denied: str,
    denied_row: CheckRowText | None = None,
    rejections: dict[str, Rejection] = _REJECTIONS,
) -> NoReturn:
    """Maps a Slack API error onto the validation-exception family.
    ``denied`` explains a ``missing_scope`` for this probe; ``denied_row`` is
    what the check's row shows for it. ``rejections`` explain the token
    errors of the token that the probe used. The request and response go to
    the error's details."""
    cause: Exception = slack_api_error_detail(e) or e
    error = _error_slug(e)
    if error == "missing_scope":
        needed = e.response.get("needed", "")
        message = denied
        if needed:
            message += f" (Slack reported the missing scope as `{needed}`.)"
        raise InsufficientPermissionsError(
            message,
            summary=denied_row.summary if denied_row else None,
            description=denied_row.description if denied_row else None,
        ) from cause
    if rejection := rejections.get(error):
        raise CredentialExpiredError(
            rejection.message,
            summary=rejection.row.summary,
            description=rejection.row.description,
        ) from cause
    if error == "ratelimited":
        raise RateLimitedValidationError(
            "Slack rate limited the check; re-run the checks in a minute.",
            summary="Rate limited by Slack",
            description=(
                "Slack kept refusing requests after several retries.\nWait a "
                "minute, then re-run."
            ),
        ) from cause
    raise UnexpectedValidationError(
        f"Unexpected Slack error `{error}`.",
        summary="Unexpected response from Slack",
        description=(
            "Slack answered with an error that this check does not know.\nRe-run "
            "the checks."
        ),
    ) from cause


def _auth_test(slack_client: SlackSourceOperations) -> SlackAuthTestResponse:
    try:
        return slack_client.check_auth()
    except SlackApiError as e:
        _raise_for_slack_api_error(e, denied="Slack bot token failed `auth.test`.")


_GRID_DENIED = (
    "On Enterprise Grid, listing users requires enumerating workspaces "
    "first (`auth.teams.list`), which needs the `team:read` scope."
)
_GRID_DENIED_ROW = CheckRowText(
    summary="Bot cannot list Grid workspaces",
    description=(
        "On Enterprise Grid, users are listed per workspace, and the bot cannot "
        f"list workspaces.\n{_need('team:read')}"
    ),
)


def _no_grid_workspaces_error() -> InconclusiveValidationError:
    return InconclusiveValidationError(
        "`auth.teams.list` returned no workspaces for this Enterprise Grid org.",
        summary="Grid org returned no workspaces",
        description=(
            "Slack listed no workspace for the org.\nCheck that the app is "
            "installed to a workspace in the org."
        ),
    )


def _no_workspace_found_error(more: bool) -> InconclusiveValidationError:
    """The error for a workspace lookup that found no workspace. The last
    page's cursor (``more``) tells an org with no workspace from one whose
    workspaces come after the page bound."""
    if not more:
        return _no_grid_workspaces_error()
    return InconclusiveValidationError(
        f"`auth.teams.list` returned no workspace in its first "
        f"{_TEAM_COUNT_PAGE_LIMIT} pages, and has more pages.",
        summary="No workspace found to test",
        description=(
            f"Slack listed no workspace in the first {_TEAM_COUNT_PAGE_LIMIT} "
            "pages.\nRe-run the checks."
        ),
    )


def _grid_teams(
    slack_client: SlackSourceOperations, limit: int
) -> list[GridTeam] | None:
    """The first ``limit`` workspaces of an Enterprise Grid org, None off-Grid.

    On Grid org installs ``users.list`` and ``conversations.list`` require a
    ``team_id``, so the user and channel checks call this to mirror the
    production call shape.
    """
    if not _auth_test(slack_client).enterprise_id:
        return None
    teams: list[GridTeam] = []
    page: SlackTeamsPage | None = None
    try:
        # A page can hold fewer workspaces than ``limit``, or none, and still
        # point to a next page.
        pages = list_token_teams(slack_client, limit=limit)
        for page in islice(pages, _TEAM_COUNT_PAGE_LIMIT):
            for team in page.teams:
                team_id = team.get("id")
                if isinstance(team_id, str) and team_id.strip():
                    teams.append(GridTeam(id=team_id, name=team.get("name")))
            if len(teams) >= limit:
                break
    except SlackApiError as e:
        _raise_for_slack_api_error(e, denied=_GRID_DENIED, denied_row=_GRID_DENIED_ROW)
    if not teams:
        raise _no_workspace_found_error(
            more=page is not None and bool(page.response_metadata.next_cursor)
        )
    return teams[:limit]


def _first_grid_team(slack_client: SlackSourceOperations) -> GridTeam | None:
    """The first workspace of an Enterprise Grid org, None off-Grid."""
    teams = _grid_teams(slack_client, limit=1)
    return teams[0] if teams else None


def _channel_matches_scope(
    channel: dict[str, Any], scope: SlackConnectorConfig | None
) -> bool:
    if scope is None:
        return True
    # The connector strips a leading # from includes before matching regexes.
    includes = (
        [pattern.removeprefix("#") for pattern in scope.channels]
        if scope.channels
        else None
    )
    return channel_in_scope(
        cast(ChannelType, channel),
        channels_to_include=includes,
        include_regex_enabled=scope.channel_regex_enabled,
        channels_to_exclude=scope.exclude_channels,
        exclude_regex_enabled=scope.exclude_channel_regex_enabled,
    )


def _find_channel(
    slack_client: SlackSourceOperations,
    variant: SlackChannelVariant,
    exclude_archived: bool | None,
    *,
    require_complete_sample: bool = False,
    scope: SlackConnectorConfig | None = None,
) -> dict[str, Any] | None:
    """Returns the first in-scope channel of the variant that the bot sees,
    None when the bounded search finds none. Raises ``SlackApiError`` for the
    caller to map."""
    teams = _grid_teams(slack_client, limit=_GRID_SCAN_TEAM_LIMIT + 1)
    truncated = teams is not None and len(teams) > _GRID_SCAN_TEAM_LIMIT
    team_ids: list[str | None] = (
        [team.id for team in teams[:_GRID_SCAN_TEAM_LIMIT]]
        if teams is not None
        else [None]
    )
    for team_id in team_ids:
        pages = slack_client.list_channels(
            variant=variant,
            channel_types=[f"{variant.value}_channel"],
            exclude_archived=exclude_archived,
            team_id=team_id,
            limit=_CHANNEL_SCAN_PAGE_SIZE,
        )
        has_more = False
        for page in islice(pages, _CHANNEL_SCAN_PAGE_LIMIT):
            has_more = bool(page.response_metadata.next_cursor)
            for channel in page.channels:
                if _channel_matches_scope(channel, scope):
                    return channel
        truncated = truncated or has_more
    if require_complete_sample and truncated:
        raise InconclusiveValidationError(
            "The bounded check could not sample an in-scope private channel.",
            summary="No in-scope private channel found in the sample",
            description=(
                "The bounded sample did not find a private channel in the configured "
                "indexing scope. Access outside the sample was not verified."
            ),
        )
    return None


_PUBLIC_LISTING_DENIED = (
    "The bot token cannot list public channels (`conversations.list`), which "
    "indexing requires to enumerate what to index."
)
_PUBLIC_LISTING_DENIED_ROW = CheckRowText(
    summary="Bot cannot list public channels",
    description=(
        "Indexing cannot find any channel to index without listing public "
        f"channels.\n{_need('channels:read')}"
    ),
)
_PRIVATE_LISTING_DENIED_ROW = CheckRowText(
    summary="Bot cannot list private channels",
    description=(f"Private messages would stay out of search.\n{_need('groups:read')}"),
)


def _first_private_channel(
    context: CapabilityCheckContext, nothing_to_test: str
) -> dict[str, Any]:
    """One private channel the bot is in. None found is nothing to test: the
    bot sees a private channel only once someone invites it, or once indexing
    adds it with the Org Admin token. ``nothing_to_test`` says what the check
    would test."""
    scope = form_config(context, SlackConnectorConfig)
    try:
        channel = _find_channel(
            _slack_client(context),
            SlackChannelVariant.PRIVATE,
            exclude_archived=True,
            require_complete_sample=True,
            scope=scope,
        )
    except SlackApiError as e:
        _raise_for_slack_api_error(
            e,
            denied="The bot token cannot list private channels.",
            denied_row=_PRIVATE_LISTING_DENIED_ROW,
        )
    except InconclusiveValidationError:
        # With an Org Admin token, indexing adds the bot to private channels.
        # The history check still verifies the read scope, and the member check
        # has nothing to test until a private channel is in the sample.
        if org_admin_token(context.credential_json) is None or (
            scope.channels or scope.exclude_channels
        ):
            raise
        channel = None
    if channel is None:
        if scope.channels or scope.exclude_channels:
            raise NothingToCheckError(
                "The bounded sample found no private channel in the configured indexing scope.",
                summary="No in-scope private channel found",
                description=(f"{nothing_to_test}\n{_how_bot_gets_in(context)}"),
            )
        raise NothingToCheckError(
            f"The check found no private channel for the bot in {_SCAN_SCOPE}.",
            summary="Bot is in no private channel",
            description=f"{nothing_to_test}\n{_how_bot_gets_in(context)}",
        )
    return channel


_INVITE_LINE = "In the channel, type `/invite @<bot>`."
_ORG_ADMIN_ADDS_LINE = "Onyx adds the bot to private channels when it indexes."


def _how_bot_gets_in(context: CapabilityCheckContext) -> str:
    """How the bot gets into a private channel with this credential."""
    if org_admin_token(context.credential_json) is not None:
        return _ORG_ADMIN_ADDS_LINE
    return _INVITE_LINE


def _no_private_channel_output(context: CapabilityCheckContext) -> CheckOutput:
    if org_admin_token(context.credential_json) is not None:
        return _caveat_output(
            "Bot is in no private channel yet",
            "Private channel listing works, but the bot is in no private channel "
            f"in {_SCAN_SCOPE}. Onyx adds the bot to the private channels in scope "
            "when it indexes.",
        )
    return _caveat_output(
        "Bot is in no private channel",
        "Private channel listing works, but the bot is in no private channel "
        f"in {_SCAN_SCOPE}. The bot sees a private channel only after someone "
        "invites it.",
    )


def _org_admin_auth(slack_client: SlackSourceOperations) -> SlackAuthTestResponse:
    """``auth.test`` with the Org Admin token. Does not apply without one."""
    try:
        admin_auth = slack_client.check_org_admin_auth()
    except SlackApiError as e:
        _raise_for_slack_api_error(
            e,
            denied="The Slack Org Admin token failed `auth.test`.",
            rejections=_ORG_ADMIN_REJECTIONS,
        )
    if admin_auth is None:
        raise CheckNotApplicableError(_NO_ORG_ADMIN_MESSAGE)
    return admin_auth


def _bot_team_ids(slack_client: SlackSourceOperations) -> list[str]:
    """The Grid workspaces that the bot is deployed to. Indexing adds the bot
    only to the private channels of these workspaces. Empty off Grid."""
    if not _auth_test(slack_client).enterprise_id:
        return []
    return list(_grid_workspaces(slack_client))


def _org_private_channels(
    slack_client: SlackSourceOperations, team_ids: list[str]
) -> Iterator[dict[str, Any]]:
    """Every unarchived private channel of the ``team_ids`` workspaces, from
    the Org Admin token. Yields nothing without the token or a workspace (a
    search without workspaces covers the whole org), or when the token is from
    another Enterprise org than the bot, as indexing does."""
    if not team_ids:
        return
    admin_auth = slack_client.check_org_admin_auth()
    if (
        admin_auth is None
        or admin_auth.enterprise_id != _auth_test(slack_client).enterprise_id
    ):
        return
    for page in slack_client.search_org_private_channels(team_ids=team_ids):
        yield from page.conversations


def _probe_channel_history(
    slack_client: SlackSourceOperations,
    variant: SlackChannelVariant,
    channel: dict[str, Any],
    rows: HistoryRows,
) -> CheckOutput:
    """Reads one message page, then one thread, from the channel.

    ``not_in_channel`` passes with a caveat: Slack checks scope before
    membership, and indexing self-joins public channels. An empty channel
    passes with a caveat: the history read worked, but no thread was read.
    """
    name = _channel_name(channel)
    try:
        history_page = next(
            slack_client.fetch_channel_history(
                variant=variant, channel_id=channel["id"], limit=1
            )
        )
    except SlackApiError as e:
        if _error_slug(e) == "not_in_channel":
            return _caveat_output(
                f"Scope accepted; bot not in #{name}",
                "Slack accepted the history scope, but the bot is not in the "
                "channel, so no message or thread was read.",
            )
        _raise_for_slack_api_error(
            e, denied=rows.history_denied, denied_row=rows.history_denied_row
        )
    messages = history_page.messages
    thread_ts = messages[0].get("ts") if messages else None
    if not thread_ts:
        return _caveat_output(
            f"Read #{name}; it has no messages",
            "Message reads work, but the channel is empty, so thread reads were "
            "not tested.",
        )
    try:
        next(
            slack_client.fetch_thread_replies(
                variant=variant, channel_id=channel["id"], thread_ts=thread_ts
            )
        )
    except SlackApiError as e:
        _raise_for_slack_api_error(
            e, denied=rows.replies_denied, denied_row=rows.replies_denied_row
        )
    return CheckOutput(summary=f"Read a thread in #{name}")


class _SlackCheck(CapabilityCheck[SlackConnectorConfig]):
    def __init__(
        self,
        *,
        check_id: str,
        display_name: str,
        remediation: str,
        capability: CredentialCapability = CredentialCapability.INDEXING,
        required: bool = True,
        requires_connector_config: bool = False,
        timeout_seconds: float | None = None,
        validates_binding: bool = False,
        discovery: bool = False,
        fails_when_unreachable: bool = False,
        step: CheckStep | None = None,
        timeout_text: CheckRowText = _TIMEOUT_TEXT,
    ) -> None:
        super().__init__(
            capability=capability,
            check_id=check_id,
            display_name=display_name,
            row_id=_ROW_IDS.get(check_id),
            depends_on=_DEPENDS_ON.get(check_id, ()),
            required=required,
            requires_connector_instance=False,
            requires_connector_config=requires_connector_config,
            timeout_seconds=timeout_seconds,
            remediation=remediation,
            docs_link=_SLACK_DOCS_LINK,
            validates_binding=validates_binding,
            discovery=discovery,
            fails_when_unreachable=fails_when_unreachable,
            step=step,
            timeout_text=timeout_text,
        )


class _TokenAuthCheck(_SlackCheck):
    """Rejects non-bot token shapes, then probes ``auth.test``."""

    def __init__(self) -> None:
        super().__init__(
            check_id=_AUTH_CHECK_ID,
            display_name="Sign in to Slack",
            remediation=(
                "Create a bot token (`xoxb-...`) for the Slack app and paste "
                "it into the credential."
            ),
            validates_binding=True,
            fails_when_unreachable=True,
            timeout_text=sign_in_timeout_text("Slack"),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        token = context.credential_json.get(_BOT_TOKEN_KEY)
        if not token or not isinstance(token, str):
            raise CredentialInvalidError(
                "Slack credential is missing the `slack_bot_token` field.",
                summary="Account has no bot token",
                description=(
                    "The account has no Slack bot token.\nPaste the Bot User OAuth "
                    "Token into the Slack Bot Token field of the account."
                ),
            )
        if not token.startswith(_BOT_TOKEN_PREFIX):
            raise CredentialInvalidError(
                "The Slack credential does not look like a bot token (expected "
                "an `xoxb-` prefix). User and app-level tokens cannot join and "
                "read channels the way indexing requires.",
                summary="Token is not a bot token",
                description=(
                    "The token does not start with xoxb-.\nCopy the Bot User OAuth "
                    "Token from the app's OAuth & Permissions page."
                ),
            )
        try:
            auth = _auth_test(_slack_client(context))
        except SLACK_CONNECTION_ERRORS as e:
            raise UnreachableValidationError(
                f"Onyx cannot connect to Slack: {e}",
                summary="Cannot reach Slack",
                description=(
                    "The connection to Slack failed.\nCheck that the server can "
                    f"reach {SLACK_DOMAIN}."
                ),
            ) from e
        if auth.user and auth.team:
            return CheckOutput(summary=f"Signed in as @{auth.user} in {auth.team}")
        return CheckOutput(summary="Signed in to Slack")


_PERM_SYNCED_ACCESS_TYPES = frozenset(AccessType.perm_synced_types())
_PRIVATE_EXPOSURE_ADVISORY = (
    "Onyx adds the bot to every private channel in scope. With this document "
    "access, every user who can search this connector can read those private "
    "messages. To limit each message to the members of its channel, set "
    "Document Access to Sync with Slack."
)


class _OrgAdminTokenAuthCheck(_SlackCheck):
    """Signs in with the Org Admin token, then verifies what adding the bot to
    private channels needs: an install on the bot's Enterprise org, and both
    admin scopes. ``admin.conversations:write`` is read from the
    ``X-OAuth-Scopes`` header, since a functional probe would add a member to
    a channel. Does not apply to a bot-only credential.

    With a document access that does not sync permissions, it warns that the
    private messages become readable to everyone who can search the connector.
    The warning is here, not on the search: a token that signs in is a token
    that indexing uses to add the bot, also when a search fails, and a sign-in
    that cannot reach Slack fails the check.
    """

    def __init__(self) -> None:
        super().__init__(
            check_id=_ORG_ADMIN_AUTH_CHECK_ID,
            display_name="Sign in as Org Admin",
            # Not applicable to a bot-only credential, so it holds the form
            # only for the Org Admin method.
            validates_binding=True,
            remediation=(
                "Slack Enterprise Grid only. Install the Slack app on the whole "
                "Enterprise Grid org as an Org Admin or Owner, with the "
                "`admin.conversations:read` and `admin.conversations:write` user "
                "scopes. Paste its User OAuth Token (`xoxp-...`) into the "
                "credential."
            ),
            fails_when_unreachable=True,
            timeout_text=sign_in_timeout_text("Slack"),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        uses_org_admin = (
            context.credential_json.get(SLACK_AUTH_METHOD_KEY)
            == SlackAuthMethod.ORG_ADMIN
        )
        token = org_admin_token(context.credential_json)
        if uses_org_admin and token is None:
            raise CredentialInvalidError(
                "The Slack credential uses the Org Admin method but has no Org "
                "Admin token.",
                summary="Account has no Org Admin token",
                description=(
                    "The account has no Org Admin token.\nPaste the User OAuth "
                    "Token of the org-wide app into the Org Admin Token field."
                ),
            )
        if token is not None and not token.startswith(_USER_TOKEN_PREFIX):
            raise CredentialInvalidError(
                "The Slack Org Admin token does not look like a user token "
                "(expected an `xoxp-` prefix). Admin methods accept only user "
                "tokens.",
                summary="Org Admin token is not a user token",
                description=(
                    "The token does not start with xoxp-.\nCopy the User OAuth "
                    "Token from the app's OAuth & Permissions page."
                ),
            )
        slack_client = _slack_client(context)
        try:
            admin_auth = _org_admin_auth(slack_client)
            bot_auth = _auth_test(slack_client)
        except SLACK_CONNECTION_ERRORS as e:
            raise UnreachableValidationError(
                f"Onyx cannot connect to Slack: {e}",
                summary="Cannot reach Slack",
                description=(
                    "The connection to Slack failed.\nCheck that the server can "
                    f"reach {SLACK_DOMAIN}."
                ),
            ) from e
        if not bot_auth.enterprise_id:
            raise ConnectorValidationError(
                "Bot and Org Admin Tokens works only on Slack Enterprise Grid, "
                "and the bot's workspace is not on Enterprise Grid. Slack's admin "
                "methods exist only on Enterprise Grid.",
                summary="Workspace is not on Enterprise Grid",
                description=(
                    "Bot and Org Admin Tokens needs a Slack Enterprise Grid org.\n"
                    "Use Bot Token, and invite the bot to each private channel."
                ),
            )
        if not admin_auth.enterprise_id or not admin_auth.is_enterprise_install:
            raise InsufficientPermissionsError(
                "The Org Admin token does not come from an install on a whole "
                "Enterprise org. Slack's admin methods need an org-wide install.",
                summary="App is not installed on the org",
                description=(
                    "Admin methods need an app installed on the whole Enterprise "
                    "org.\nIn the app settings, click Install to Organization as "
                    "an Org Admin or Owner."
                ),
            )
        if bot_auth.enterprise_id != admin_auth.enterprise_id:
            raise CredentialInvalidError(
                f"The bot token is for Enterprise org `{bot_auth.enterprise_id}`, "
                f"but the Org Admin token is for `{admin_auth.enterprise_id}`.",
                summary="Tokens are for different orgs",
                description=(
                    "The bot and the Org Admin token must be from the same "
                    "Enterprise org.\nCopy both tokens from apps installed on that "
                    "org."
                ),
            )
        admin_scopes = admin_auth.granted_scopes
        missing = [
            scope for scope in _ORG_ADMIN_SCOPES if scope not in (admin_scopes or [])
        ]
        if admin_scopes is not None and missing:
            named = " and ".join(f"`{scope}`" for scope in missing)
            raise InsufficientPermissionsError(
                f"The Org Admin token lacks {named}, which Onyx needs to find "
                "private channels and add the bot to them.",
                summary="Org Admin token lacks admin scopes",
                description=(
                    "Onyx cannot add the bot to private channels.\nAdd the "
                    f"{named} user scopes, then install the app on the org again."
                ),
            )
        unreported = [
            token
            for token, reported in (
                ("Org Admin token", admin_scopes is not None),
                ("bot token", _require_bot_private_scopes(bot_auth)),
            )
            if not reported
        ]
        summary = (
            f"Signed in as Org Admin @{admin_auth.user}"
            if admin_auth.user
            else "Signed in as Org Admin"
        )
        advisories: list[CheckAdvisory] = []
        if (
            context.access_type is not None
            and context.access_type not in _PERM_SYNCED_ACCESS_TYPES
        ):
            advisories.append(CheckAdvisory(message=_PRIVATE_EXPOSURE_ADVISORY))
        if unreported:
            # Partial, not inconclusive: the sign-in worked, so the checks
            # after this one still run.
            return CheckOutput(
                summary=summary,
                description=(
                    "Slack did not report the scopes of the "
                    f"{' and the '.join(unreported)} (no `X-OAuth-Scopes` "
                    "header), so Onyx could not verify them.\nRe-run the checks."
                ),
                partial=True,
                advisories=advisories,
            )
        return CheckOutput(summary=summary, advisories=advisories)


def _require_bot_private_scopes(bot_auth: SlackAuthTestResponse) -> bool:
    """With the Org Admin method, Onyx adds the bot to private channels, so the
    bot must be able to read them. The optional private listing check cannot
    enforce this, so this required check reads the bot's scopes. False when
    Slack did not report them."""
    granted_scopes = bot_auth.granted_scopes
    if granted_scopes is None:
        return False
    missing = [scope for scope in _BOT_PRIVATE_SCOPES if scope not in granted_scopes]
    if missing:
        named = " and ".join(f"`{scope}`" for scope in missing)
        raise InsufficientPermissionsError(
            f"The bot token lacks {named}. Onyx adds the bot to private "
            "channels, but the bot cannot read them without these scopes.",
            summary="Bot lacks private channel scopes",
            description=(
                "Onyx cannot read the private channels that it adds the bot "
                f"to.\nAdd the {named} bot scopes, then install the app on the "
                "org again."
            ),
        )
    return True


class _OrgPrivateChannelListingCheck(_SlackCheck):
    """Searches the private channels of the bot's workspaces with the Org
    Admin token, as indexing does to find the channels to add the bot to. Slack refuses an
    admin without the permission to manage private channels.
    """

    def __init__(self) -> None:
        super().__init__(
            check_id=_ORG_PRIVATE_LISTING_CHECK_ID,
            display_name="Search private channels",
            remediation=(
                "Give the Org Admin the 'Manage private channels at the org "
                "level' and 'Manage public channels at the org level' "
                "permissions (Roles & permissions > Account types), or install "
                "the app as the Org Primary Owner. Grant the "
                "`admin.conversations:read` user scope."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        slack_client = _slack_client(context)
        _org_admin_auth(slack_client)
        try:
            team_ids = _bot_team_ids(slack_client)
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "The bot token cannot list the org's workspaces "
                    "(`auth.teams.list`), so the private channels in scope are "
                    "unknown."
                ),
                denied_row=CheckRowText(
                    summary="Bot cannot list workspaces",
                    description=(
                        "The check cannot find the bot's workspaces.\n"
                        + _need("team:read")
                    ),
                ),
            )
        if not team_ids:
            raise NothingToCheckError(
                "Slack lists no workspace for the bot, so Onyx adds the bot to "
                "no private channel.",
                summary="Bot is in no workspace",
                description=(
                    "Onyx adds the bot only to private channels of its "
                    "workspaces.\nDeploy the app to workspaces in the org admin "
                    "settings."
                ),
            )
        try:
            page = next(
                slack_client.search_org_private_channels(team_ids=team_ids, limit=1)
            )
        except SlackApiError as e:
            if _error_slug(e) in ("not_an_admin", "user_must_be_admin"):
                raise InsufficientPermissionsError(
                    "The user of the Org Admin token is not an Org Admin or Owner "
                    f"(`{_error_slug(e)}`).",
                    summary="Token user is not an Org Admin",
                    description=(
                        "Only an Org Admin or Owner can search channels.\nInstall "
                        "the app on the org as an Org Admin or Owner."
                    ),
                ) from (slack_api_error_detail(e) or e)
            if _error_slug(e) == "not_allowed":
                raise InsufficientPermissionsError(
                    "The Org Admin cannot search private channels "
                    "(`admin.conversations.search` returned `not_allowed`). The "
                    "admin needs the 'Manage private channels at the org level' "
                    "permission. By default, only the Org Primary Owner has it.",
                    summary="Admin cannot manage private channels",
                    description=(
                        "Only an admin who can manage private channels can find "
                        "them.\nGive the admin the 'Manage private channels at "
                        "the org level' permission, or install the app as the "
                        "Primary Owner."
                    ),
                ) from (slack_api_error_detail(e) or e)
            _raise_for_slack_api_error(
                e,
                denied=(
                    "The Org Admin token cannot search channels "
                    "(`admin.conversations.search`), so Onyx cannot find the "
                    "private channels to add the bot to."
                ),
                denied_row=CheckRowText(
                    summary="Org Admin token cannot search channels",
                    description=(
                        "Onyx cannot find private channels.\nAdd the "
                        "`admin.conversations:read` user scope, then install the "
                        "app on the org again."
                    ),
                ),
                rejections=_ORG_ADMIN_REJECTIONS,
            )
        if page.total_count is None:
            summary = "Private channel search works"
        else:
            summary = (
                f"{counted(page.total_count, 'private channel', 'private channels')} "
                "found"
            )
        return CheckOutput(summary=summary)


class _ChannelPatternsCheck(_SlackCheck):
    """Verifies the channel include and exclude regexes compile. Indexing
    cannot filter channels with a malformed regex."""

    config_class = SlackConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            check_id="slack_channel_patterns",
            display_name="Compile channel patterns",
            remediation="Fix the channel regex in the connector settings.",
            requires_connector_config=True,
        )

    def applies(self, form_state: FormState[SlackConnectorConfig]) -> bool:
        return bool(_patterns(form_state.config))

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        patterns = _patterns(self.config(context))
        for pattern in patterns:
            try:
                validate_channel_regexes([pattern.pattern], pattern.label)
            except ConnectorValidationError as e:
                raise ConnectorValidationError(
                    e.message,
                    summary=pattern.line,
                    description=(
                        "Indexing cannot filter channels with a pattern that does "
                        "not compile."
                    ),
                ) from e
        if len(patterns) == 1:
            return CheckOutput(summary="1 pattern is valid")
        return CheckOutput(summary=f"All {len(patterns)} patterns are valid")


def _patterns(config: SlackConnectorConfig) -> list[ChannelPattern]:
    """The regex-mode patterns: the channels, then the excluded channels."""
    patterns: list[ChannelPattern] = []
    if config.channel_regex_enabled:
        patterns += [
            ChannelPattern(
                pattern=pattern,
                label="channel",
                line=f"Invalid channel pattern: {pattern}",
            )
            for pattern in config.channels or []
        ]
    if config.exclude_channel_regex_enabled:
        patterns += [
            ChannelPattern(
                pattern=pattern,
                label="excluded channel",
                line=f"Invalid exclude pattern: {pattern}",
            )
            for pattern in config.exclude_channels or []
        ]
    return patterns


class _GridWorkspaceListingCheck(_SlackCheck):
    """Counts the Grid org's workspaces. Does not apply off Grid."""

    def __init__(self) -> None:
        super().__init__(
            check_id=_GRID_LISTING_CHECK_ID,
            display_name="List Grid workspaces",
            remediation=_ADD_SCOPE_REMEDIATION.format(scope="team:read"),
            validates_binding=True,
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        slack_client = _slack_client(context)
        if not _auth_test(slack_client).enterprise_id:
            raise CheckNotApplicableError(_NOT_ON_GRID_MESSAGE)
        count = 0
        more = False
        try:
            for page in islice(list_token_teams(slack_client), _TEAM_COUNT_PAGE_LIMIT):
                count += len(page.teams)
                more = bool(page.response_metadata.next_cursor)
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "Slack Enterprise Grid org detected, but the bot token cannot "
                    "list workspaces (`auth.teams.list`). Channel enumeration is "
                    "per-workspace on Grid, so indexing coverage would be "
                    "incomplete."
                ),
                denied_row=CheckRowText(
                    summary="Bot cannot list Grid workspaces",
                    description=(
                        "Indexing would miss channels in other workspaces.\n"
                        + _need("team:read")
                    ),
                ),
            )
        if count == 0:
            raise _no_workspace_found_error(more)
        shown = f"{count}+" if more else count
        return CheckOutput(
            summary=f"{counted(shown, 'workspace', 'workspaces')} in the org"
        )


class _PublicChannelListingCheck(_SlackCheck):
    """Lists one public channel, then reads its metadata.

    The ``conversations.info`` probe mirrors checkpoint resume, which
    re-resolves channels by id.
    """

    def __init__(self) -> None:
        super().__init__(
            check_id=_PUBLIC_LISTING_CHECK_ID,
            display_name="List public channels",
            remediation=_ADD_SCOPE_REMEDIATION.format(scope="channels:read"),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        slack_client = _slack_client(context)
        try:
            channel = _find_channel(
                slack_client, SlackChannelVariant.PUBLIC, exclude_archived=None
            )
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e, denied=_PUBLIC_LISTING_DENIED, denied_row=_PUBLIC_LISTING_DENIED_ROW
            )
        if channel is None:
            return _caveat_output(
                f"No public channel in first {_CHANNEL_SCAN_BOUND} scanned",
                "Channel listing works, but the check found no public channel, so "
                "it did not test the details read that indexing uses when it "
                "resumes.",
            )
        try:
            slack_client.fetch_channel_info(channel_id=channel["id"])
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "The bot token cannot read channel metadata "
                    "(`conversations.info`), which indexing uses to resolve "
                    "channels when resuming from a checkpoint."
                ),
                denied_row=CheckRowText(
                    summary="Bot cannot read channel details",
                    description=(
                        f"Resumed indexing runs would fail.\n{_need('channels:read')}"
                    ),
                ),
            )
        return CheckOutput(
            summary=f"Found #{_channel_name(channel)} and read its details"
        )


class _PrivateChannelListingCheck(_SlackCheck):
    """Searches for one private channel.

    Not required: indexing does not fail without ``groups:read``, it silently
    falls back to public channels only.
    """

    def __init__(self) -> None:
        super().__init__(
            check_id=_PRIVATE_LISTING_CHECK_ID,
            display_name="List private channels",
            required=False,
            remediation=_ADD_SCOPE_REMEDIATION.format(scope="groups:read"),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        try:
            private_channel = _find_channel(
                _slack_client(context),
                SlackChannelVariant.PRIVATE,
                exclude_archived=None,
            )
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "The bot token cannot list private channels. Indexing does "
                    "NOT fail on this: it silently falls back to public channels "
                    "only, so private channels would be skipped without any error."
                ),
                denied_row=_PRIVATE_LISTING_DENIED_ROW,
            )
        if private_channel is None:
            return _no_private_channel_output(context)
        return CheckOutput(
            summary=f"Found private channel #{_channel_name(private_channel)}"
        )


def _public_channel_to_sample(
    slack_client: SlackSourceOperations, scope: SlackConnectorConfig
) -> dict[str, Any]:
    """A public channel to read, preferring one the bot is in, from the
    bounded search. On Grid it scans the same workspaces as ``_find_channel``."""
    teams = _grid_teams(slack_client, limit=_GRID_SCAN_TEAM_LIMIT)
    team_ids: list[str | None] = (
        [team.id for team in teams] if teams is not None else [None]
    )
    channels: list[dict[str, Any]] = []
    try:
        for team_id in team_ids:
            pages = slack_client.list_channels(
                variant=SlackChannelVariant.PUBLIC,
                channel_types=["public_channel"],
                exclude_archived=True,
                team_id=team_id,
                limit=_CHANNEL_SCAN_PAGE_SIZE,
            )
            for page in islice(pages, _CHANNEL_SCAN_PAGE_LIMIT):
                page_channels = [
                    channel
                    for channel in page.channels
                    if _channel_matches_scope(channel, scope)
                ]
                channels += page_channels
                if any(channel.get("is_member") for channel in page_channels):
                    break
            if any(channel.get("is_member") for channel in channels):
                break
    except SlackApiError as e:
        _raise_for_slack_api_error(
            e, denied=_PUBLIC_LISTING_DENIED, denied_row=_PUBLIC_LISTING_DENIED_ROW
        )
    if not channels:
        raise InconclusiveValidationError(
            f"No public channels in scope are visible to the bot in {_SCAN_SCOPE}, "
            "so message-history access could not be probed.",
            summary="No public channel found to test",
            description=(
                f"Slack listed no in-scope public channel in {_SCAN_SCOPE}."
                "\nRe-run the checks."
            ),
        )
    # On a non-member channel the probe still proves the scope:
    # ``not_in_channel`` sorts after ``missing_scope``.
    return next(
        (channel for channel in channels if channel.get("is_member")), channels[0]
    )


class _MessageHistoryReadCheck(_SlackCheck):
    """Reads one message page and one thread from a public channel."""

    config_class = SlackConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            check_id="slack_message_history_read",
            display_name="Sample public messages",
            remediation=_ADD_SCOPE_REMEDIATION.format(scope="channels:history"),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        slack_client = _slack_client(context)
        return _probe_channel_history(
            slack_client,
            SlackChannelVariant.PUBLIC,
            _public_channel_to_sample(slack_client, self.config(context)),
            HistoryRows(
                history_denied=(
                    "The bot token cannot read channel messages "
                    "(`conversations.history`), which is the core indexing "
                    "operation. Grant `channels:history` (and `groups:history` if "
                    "private channels should be indexed)."
                ),
                history_denied_row=CheckRowText(
                    summary="Bot cannot read channel messages",
                    description=(
                        "Reading messages is the core of indexing.\n"
                        + _need("channels:history")
                    ),
                ),
                replies_denied=(
                    "The bot token cannot read thread replies "
                    "(`conversations.replies`), which indexing needs to capture "
                    "threads. Grant `channels:history` (and `groups:history` if "
                    "private channels should be indexed)."
                ),
                replies_denied_row=CheckRowText(
                    summary="Bot cannot read thread replies",
                    description=(
                        "Indexing would miss every reply in a thread.\n"
                        + _need("channels:history")
                    ),
                ),
            ),
        )


_PRIVATE_HISTORY_DENIED_ROW = CheckRowText(
    summary="Bot cannot read private messages",
    description=(
        "Indexing would try these channels and fail.\n" + _need("groups:history")
    ),
)


def _private_history_scope_output(slack_client: SlackSourceOperations) -> CheckOutput:
    """With no private channel to read, checks the bot's ``groups:history``
    scope from the ``X-OAuth-Scopes`` header."""
    granted_scopes = _auth_test(slack_client).granted_scopes
    if granted_scopes is None:
        raise InconclusiveValidationError(
            "The bot is in no private channel yet, and Slack did not return the "
            "`X-OAuth-Scopes` header, so the `groups:history` scope could not be "
            "verified.",
            summary="Slack did not report the token's scopes",
            description="Slack sent no scope list.\nRe-run the checks.",
        )
    if "groups:history" not in granted_scopes:
        raise InsufficientPermissionsError(
            "The bot token lacks the `groups:history` scope. Onyx adds the bot "
            "to private channels when it indexes, but then cannot read their "
            "messages. Grant `groups:history`.",
            summary=_PRIVATE_HISTORY_DENIED_ROW.summary,
            description=_PRIVATE_HISTORY_DENIED_ROW.description,
        )
    return _caveat_output(
        "Has the groups:history scope",
        f"The bot is in no private channel in {_SCAN_SCOPE}, so no private "
        f"message was read. {_ORG_ADMIN_ADDS_LINE}",
    )


class _PrivateMessageHistoryReadCheck(_SlackCheck):
    """Reads one message page and one thread from a private channel.

    A token with ``channels:history`` but not ``groups:history`` passes the
    public probe while every private channel the bot is in fails mid-indexing.
    It runs after the private listing, which reports a listing failure.
    """

    config_class = SlackConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            check_id="slack_private_message_history_read",
            display_name="Sample private messages",
            remediation=_ADD_SCOPE_REMEDIATION.format(scope="groups:history"),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        slack_client = _slack_client(context)
        try:
            channel = _first_private_channel(
                context,
                "The bot must be in a private channel to read its messages.",
            )
        except NothingToCheckError:
            if org_admin_token(context.credential_json) is None:
                raise
            # Indexing adds the bot to private channels, then reads them.
            return _private_history_scope_output(slack_client)
        return _probe_channel_history(
            slack_client,
            SlackChannelVariant.PRIVATE,
            channel,
            HistoryRows(
                history_denied=(
                    "The bot token cannot read private-channel messages "
                    "(`conversations.history`). Private channels ARE visible to "
                    "the bot, so indexing will attempt them and fail. Grant "
                    "`groups:history`."
                ),
                history_denied_row=_PRIVATE_HISTORY_DENIED_ROW,
                replies_denied=(
                    "The bot token cannot read private-channel thread replies "
                    "(`conversations.replies`), which indexing needs to capture "
                    "threads. Grant `groups:history`."
                ),
                replies_denied_row=CheckRowText(
                    summary="Bot cannot read private replies",
                    description=(
                        "Indexing would miss every reply in a thread.\n"
                        + _need("groups:history")
                    ),
                ),
            ),
        )


class _ChannelJoinScopeCheck(_SlackCheck):
    """Verifies the ``channels:join`` scope via the ``X-OAuth-Scopes`` header.

    Header-based instead of a functional probe: actually calling
    ``conversations.join`` would join a channel in the customer's workspace as a
    side effect (the operation carries a matching ``untested`` annotation). Not
    required: a bot manually invited to every configured channel indexes fine
    without the scope.
    """

    def __init__(self) -> None:
        super().__init__(
            check_id="slack_channel_join_scope",
            display_name="Join public channels",
            required=False,
            remediation=(
                _ADD_SCOPE_REMEDIATION.format(scope="channels:join")
                + " Alternatively, manually invite the bot (`/invite @<bot>`) "
                "to every channel that should be indexed. Do not dismiss this "
                "warning unless the bot is already a member of every such "
                "channel."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        granted_scopes = _auth_test(_slack_client(context)).granted_scopes
        if granted_scopes is None:
            raise InconclusiveValidationError(
                "Slack did not return the `X-OAuth-Scopes` header, so the "
                "`channels:join` scope could not be verified.",
                summary="Slack did not report the token's scopes",
                description="Slack sent no scope list.\nRe-run the checks.",
            )
        if "channels:join" not in granted_scopes:
            raise InsufficientPermissionsError(
                "The bot token lacks the `channels:join` scope, so Onyx cannot "
                "automatically join public channels. This is a warning, but it "
                "usually still requires action: every public channel the bot "
                "has not been invited to WILL fail to index. Either add the "
                "`channels:join` scope and reinstall the app, or manually "
                "invite the bot (`/invite @<bot>`) to every channel that "
                "should be indexed.",
                summary="Token lacks the channels:join scope",
                description=(
                    "Indexing fails on every public channel that the bot was not "
                    f"invited to.\n{_need('channels:join')}"
                ),
            )
        return CheckOutput(summary="Has the channels:join scope")


class _UserProfileReadCheck(_SlackCheck):
    """Lists one user, then reads one profile.

    Not required: indexing still works without ``users:read``, but message
    authors appear as raw Slack ids instead of names.
    """

    def __init__(self) -> None:
        super().__init__(
            check_id="slack_user_profile_read",
            display_name="Read user profiles",
            required=False,
            remediation=_ADD_SCOPE_REMEDIATION.format(scope="users:read"),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        slack_client = _slack_client(context)
        team = _first_grid_team(slack_client)
        try:
            users_page = next(
                slack_client.list_users(limit=1, team_id=team.id if team else None)
            )
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "The bot token cannot read user profiles (`users.list`). "
                    "Indexing still works, but message authors appear as raw Slack "
                    "ids instead of names."
                ),
                denied_row=CheckRowText(
                    summary="Bot cannot read user profiles",
                    description=(
                        "Indexing still works, but message authors show as Slack "
                        f"IDs instead of names.\n{_need('users:read')}"
                    ),
                ),
            )
        members = users_page.members
        if not members:
            raise InconclusiveValidationError(
                "Slack returned no user, so the check did not read a user "
                "profile (`users.info`).",
                summary="No users found to test",
                description="Slack returned no user.",
            )
        try:
            slack_client.fetch_user_info(members[0]["id"])
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "The bot token cannot read a single user profile "
                    "(`users.info`), which indexing uses to resolve message "
                    "authors. Authors would appear as raw Slack ids instead of "
                    "names."
                ),
                denied_row=CheckRowText(
                    summary="Bot cannot read a user profile",
                    description=(
                        "Message authors would show as Slack IDs.\n"
                        + _need("users:read")
                    ),
                ),
            )
        return CheckOutput(summary="User names readable")


class _ConfiguredChannelsVisibleCheck(_SlackCheck):
    """Verifies every configured channel id or name is visible to the bot.
    Composes the same enumeration the connector runs (``get_channels`` /
    ``get_channels_across_teams``). Some not visible is INCOMPLETE, since
    indexing skips them and indexes the rest; none visible FAILS."""

    config_class = SlackConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            check_id="slack_configured_channels_visible",
            display_name="Find selected channels",
            requires_connector_config=True,
            timeout_seconds=_CHANNEL_ENUMERATION_TIMEOUT_SECONDS,
            remediation=(
                "Fix the channel name, or invite the bot to the private "
                "channel (`/invite @<bot>` in Slack) and grant `groups:read`."
            ),
        )

    def applies(self, form_state: FormState[SlackConnectorConfig]) -> bool:
        # No channel filter indexes whatever is visible; patterns are compiled
        # by ``slack_channel_patterns``, not matched here.
        config = form_state.config
        return bool(config.channels) and not config.channel_regex_enabled

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        configured = sorted(
            set(normalize_channel_entries(self.config(context).channels or []))
        )
        slack_client = _slack_client(context)
        team_ids: list[str] | None = None
        if _auth_test(slack_client).enterprise_id:
            try:
                team_ids = list_grid_team_ids(slack_client)
            except SlackApiError as e:
                _raise_for_slack_api_error(
                    e,
                    denied=(
                        "On Enterprise Grid, listing channels requires enumerating "
                        "workspaces first (`auth.teams.list`), which needs the "
                        "`team:read` scope."
                    ),
                    denied_row=CheckRowText(
                        summary="Bot cannot list Grid workspaces",
                        description=(
                            "On Enterprise Grid, channels are listed per workspace, "
                            f"and the bot cannot list workspaces.\n{_need('team:read')}"
                        ),
                    ),
                )
        try:
            all_channels = (
                get_channels_across_teams(slack_client=slack_client, team_ids=team_ids)
                if team_ids is not None
                else get_channels(slack_client=slack_client)
            )
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "The bot token cannot enumerate channels "
                    "(`conversations.list`), so the configured channels could not "
                    "be verified."
                ),
                denied_row=CheckRowText(
                    summary="Bot cannot list channels",
                    description=(
                        "The check cannot list the workspace's channels.\n"
                        + _need("channels:read")
                    ),
                ),
            )
        visible_channels = channel_keys(all_channels)
        missing = [entry for entry in configured if entry not in visible_channels]
        search_error: str | None = None
        if missing and org_admin_token(context.credential_json) is not None:
            # Indexing adds the bot to these, so they are in scope too. The
            # search stops when it has found every missing entry.
            unresolved = set(missing)
            try:
                for channel in _org_private_channels(
                    slack_client, _bot_team_ids(slack_client)
                ):
                    unresolved.difference_update(
                        (channel.get("id"), channel.get("name"))
                    )
                    if not unresolved:
                        break
            except _SEARCH_ERRORS as e:
                search_error = _search_error_name(e)
                logger.warning(
                    "Org Admin channel search failed in the configured channels "
                    "check: %s",
                    search_error,
                )
            missing = [entry for entry in missing if entry in unresolved]
        if not missing:
            return CheckOutput(
                summary=f"All {counted(len(configured), 'selected channel', 'selected channels')} found"
            )
        names = ", ".join(missing)
        if search_error is not None:
            # The channels can be among the private channels that the search
            # did not get to. The Org Admin rows read only the first page of
            # the search, so this row names the error itself.
            raise InconclusiveValidationError(
                "The Org Admin search for private channels stopped before it "
                f"finished (`{search_error}`), so these configured channels are "
                f"not verified: {missing}.",
                summary="Selected channels not verified",
                description=(
                    "The private channel search stopped before it finished "
                    f"(`{search_error}`).\nNot verified: {names}. Re-run the checks."
                ),
            )
        message = (
            f"Configured channels are not visible to the bot: {missing}. Each may "
            "be a typo, an archived channel, or a private channel the bot has not "
            "been invited to (private channels also require the `groups:read` "
            "scope to be listed)."
        )
        if len(missing) == len(configured):
            raise ConnectorValidationError(
                message,
                summary="No selected channel found",
                description=(
                    "None of the selected channels is visible to the bot.\n"
                    f"Not visible: {names}."
                ),
            )
        return CheckOutput(
            summary=(
                f"{counted(len(missing), 'selected channel', 'selected channels')} "
                "not visible"
            ),
            description=(
                f"Indexing skips channels the bot cannot see: {names}.\nFor a "
                "private channel, invite the bot and add the `groups:read` bot "
                "scope."
            ),
            partial=True,
        )


class _ListedChannel(BaseModel):
    channel: dict[str, Any]
    workspace: str | None


def _grid_workspaces(slack_client: SlackSourceOperations) -> dict[str, str | None]:
    """Grid team id to workspace name, for the workspaces that the bot token
    reaches (``list_token_teams``)."""
    return {
        team["id"]: team.get("name")
        for page in list_token_teams(slack_client)
        for team in page.teams
        if team.get("id")
    }


_PRIVATE_CHANNEL_DETAIL = "Private"


def _iter_org_private_channels(
    slack_client: SlackSourceOperations, team_ids: list[str], search_errors: list[str]
) -> Iterator[_ListedChannel]:
    """The private channels of ``team_ids`` from the Org Admin token, as listed
    channels. A failed search ends the listing and adds its error to
    ``search_errors``; the list keeps the other channels."""
    try:
        for channel in _org_private_channels(slack_client, team_ids):
            if not channel.get("id"):
                continue
            yield _ListedChannel(
                channel={**channel, "name": channel.get("name") or channel["id"]},
                workspace=_PRIVATE_CHANNEL_DETAIL,
            )
    except _SEARCH_ERRORS as e:
        search_errors.append(_search_error_name(e))
        logger.warning(
            "Org Admin channel search failed in the channel listing: %s",
            search_errors[-1],
        )


def _iter_readable_channels(
    slack_client: SlackSourceOperations,
    include_org_private: bool,
    search_errors: list[str],
) -> Iterator[_ListedChannel]:
    """Every unarchived public channel, read page by page. On Enterprise Grid,
    lists each workspace in turn, as the connector does. A channel shared into
    several workspaces is listed once, by id.

    With ``include_org_private``, also every unarchived private channel of
    those workspaces, from the Org Admin token: indexing adds the bot to them.
    Up to ``_PRIVATE_OPTION_RESERVE`` of them come first, so that the options
    limit does not cut all of them off in an org with many public channels."""
    workspaces: dict[str | None, str | None] = (
        {**_grid_workspaces(slack_client)}
        if _auth_test(slack_client).enterprise_id
        else {None: None}
    )
    private: Iterator[_ListedChannel] = (
        _iter_org_private_channels(
            slack_client, [team_id for team_id in workspaces if team_id], search_errors
        )
        if include_org_private
        else iter(())
    )

    def public() -> Iterator[_ListedChannel]:
        for team_id, workspace in workspaces.items():
            for page in slack_client.list_channels(
                variant=SlackChannelVariant.PUBLIC,
                channel_types=["public_channel"],
                exclude_archived=True,
                team_id=team_id,
            ):
                for channel in page.channels:
                    yield _ListedChannel(channel=channel, workspace=workspace)

    seen_ids: set[str] = set()
    for listed in chain(islice(private, _PRIVATE_OPTION_RESERVE), public(), private):
        if listed.channel["id"] in seen_ids:
            continue
        seen_ids.add(listed.channel["id"])
        yield listed


class _ReadableChannelListingCheck(_SlackCheck):
    """Lists the public channels the bot can index, as options for the channels
    field: the discovery step of the public listing's row."""

    def __init__(self) -> None:
        super().__init__(
            check_id="slack_readable_channel_listing",
            display_name="List public channels",
            remediation=_ADD_SCOPE_REMEDIATION.format(scope="channels:read"),
            discovery=True,
            step=CheckStep(
                step_of=_PUBLIC_LISTING_CHECK_ID,
                running_summary="Channels visible, counting…",
                unfinished_caveat="Could not count every channel.",
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        include_org_private = org_admin_token(context.credential_json) is not None
        kind = "channel" if include_org_private else "public channel"
        search_errors: list[str] = []
        try:
            # The id survives a rename. The label is the name the admin reads.
            finding: OptionsFinding = bounded_options(
                _iter_readable_channels(
                    _slack_client(context), include_org_private, search_errors
                ),
                key=CheckFindingKey.READABLE_CHANNELS,
                field_name=_CHANNELS_FIELD,
                value=lambda listed: listed.channel["id"],
                label=lambda listed: listed.channel["name"],
                detail=lambda listed: listed.workspace,
            )
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied="The bot token cannot list public channels (`conversations.list`).",
                denied_row=_PUBLIC_LISTING_DENIED_ROW,
            )
        advisories = [
            CheckAdvisory(
                message=(
                    "The private channel search stopped before it finished "
                    f"(`{error}`), so the list can miss private channels. Re-run "
                    "the checks, or type the name of a channel that the list "
                    "does not show."
                )
            )
            for error in search_errors
        ]
        if finding.truncated:
            return CheckOutput(
                summary=f"{MAX_FINDING_OPTIONS}+ {kind}s found",
                findings=[finding],
                advisories=[
                    CheckAdvisory(
                        message=(
                            f"The list shows the first {MAX_FINDING_OPTIONS} "
                            f"{kind}s only. Type the name of a channel that "
                            "the list does not show."
                        )
                    ),
                    *advisories,
                ],
            )
        return CheckOutput(
            summary=f"{counted(len(finding.options), kind, f'{kind}s')} found",
            findings=[finding],
            advisories=advisories,
        )


class _PermSyncChannelListingCheck(_SlackCheck):
    """Lists public channels under the permission-sync capability.

    Doc sync enumerates every channel to build per-channel access lists and
    fails outright when it cannot; this is the same ``channels:read`` scope the
    INDEXING listing check probes, verified under the capability whose verdict
    depends on it.
    """

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.DOC_PERMISSION_SYNC,
            check_id="slack_perm_sync_channel_listing",
            display_name="List public channels",
            remediation=_ADD_SCOPE_REMEDIATION.format(scope="channels:read"),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        try:
            channel = _find_channel(
                _slack_client(context),
                SlackChannelVariant.PUBLIC,
                exclude_archived=None,
            )
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "The bot token cannot list channels (`conversations.list`), "
                    "which permission sync requires to enumerate channels and "
                    "build per-channel access lists."
                ),
                denied_row=CheckRowText(
                    summary="Bot cannot list public channels",
                    description=(
                        "Permission sync cannot build channel access without "
                        f"listing channels.\n{_need('channels:read')}"
                    ),
                ),
            )
        if channel is None:
            return _caveat_output(
                f"No public channel in first {_CHANNEL_SCAN_BOUND} scanned",
                "Channel listing works, but the check found no public channel to list.",
            )
        return CheckOutput(summary=f"Found #{_channel_name(channel)}")


class _PermSyncPrivateChannelListingCheck(_SlackCheck):
    """Searches for one private channel under the permission-sync capability.

    Not required: doc sync has the same silent public-only fallback indexing has
    when private channels cannot be listed, so the capability degrades rather
    than breaks.
    """

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.DOC_PERMISSION_SYNC,
            check_id=_PERM_SYNC_PRIVATE_LISTING_CHECK_ID,
            display_name="List private channels",
            required=False,
            remediation=_ADD_SCOPE_REMEDIATION.format(scope="groups:read"),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        try:
            private_channel = _find_channel(
                _slack_client(context),
                SlackChannelVariant.PRIVATE,
                exclude_archived=None,
            )
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "The bot token cannot list private channels. Permission sync "
                    "does NOT fail on this: it silently syncs public channels "
                    "only, so private-channel access lists are never created or "
                    "updated. Previously indexed private documents keep stale "
                    "access lists, so users removed from a private channel keep "
                    "access in Onyx."
                ),
                denied_row=CheckRowText(
                    summary="Bot cannot list private channels",
                    description=(
                        "Private channel access would not sync, and old access "
                        f"would stay.\n{_need('groups:read')}"
                    ),
                ),
            )
        if private_channel is None:
            return _no_private_channel_output(context)
        return CheckOutput(
            summary=f"Found private channel #{_channel_name(private_channel)}"
        )


class _UserEmailVisibilityCheck(_SlackCheck):
    """Samples users and requires at least one visible email address."""

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.DOC_PERMISSION_SYNC,
            check_id="slack_user_email_visibility",
            display_name="Read user emails",
            remediation=(
                _ADD_SCOPE_REMEDIATION.format(scope="users:read.email")
                + " Slack only returns email fields once the app is "
                "reinstalled."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        slack_client = _slack_client(context)
        team = _first_grid_team(slack_client)
        try:
            users_page = next(
                slack_client.list_users(
                    limit=_EMAIL_PROBE_PAGE_SIZE, team_id=team.id if team else None
                )
            )
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "The bot token cannot list users (`users.list`), which "
                    "permission sync requires to map Slack members to Onyx users "
                    "by email."
                ),
                denied_row=CheckRowText(
                    summary="Bot cannot list users",
                    description=(
                        "Permission sync cannot map Slack members to users.\n"
                        + _need("users:read")
                    ),
                ),
            )
        human_members = [
            member
            for member in users_page.members
            if not member.get("is_bot")
            and not member.get("deleted")
            and member.get("id") != "USLACKBOT"
        ]
        if not human_members:
            raise InconclusiveValidationError(
                "`users.list` returned no active human members to sample, so "
                "email visibility could not be verified.",
                summary=f"No active users in the first {_EMAIL_PROBE_PAGE_SIZE}",
                description=(
                    f"The first {_EMAIL_PROBE_PAGE_SIZE} users are all bots or "
                    "deactivated.\nRe-run the checks after people join the "
                    "workspace."
                ),
            )
        with_email = sum(
            1 for member in human_members if member.get("profile", {}).get("email")
        )
        if not with_email:
            raise InsufficientPermissionsError(
                "`users.list` succeeded but returned no email addresses, so "
                "permission sync cannot map Slack members to Onyx users. This "
                "is how a missing `users:read.email` scope manifests -- Slack "
                "omits the email field instead of raising a scope error.",
                summary="No user emails visible",
                description=(
                    "Permission sync maps Slack members to users by email.\n"
                    + _need("users:read.email")
                ),
            )
        return CheckOutput(
            summary=f"Emails visible for {with_email} of {len(human_members)} users"
        )


class _PrivateChannelMemberListingCheck(_SlackCheck):
    """Lists one private channel's members, then resolves one member.

    The ``users.info`` step mirrors doc sync's fallback for members missing from
    the workspace user list (external users). It runs after the private
    listing, which reports a listing failure.
    """

    config_class = SlackConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.DOC_PERMISSION_SYNC,
            check_id="slack_private_channel_member_listing",
            display_name="List channel members",
            remediation=(
                _ADD_SCOPE_REMEDIATION.format(scope="groups:read")
                + " Member-to-user resolution also needs `users:read`."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        slack_client = _slack_client(context)
        channel = _first_private_channel(
            context, "The bot must be in a private channel to list its members."
        )
        name = _channel_name(channel)
        try:
            members_page = next(
                slack_client.list_channel_members(channel_id=channel["id"])
            )
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "The bot token cannot list private-channel members "
                    "(`conversations.members`), which permission sync requires to "
                    "build per-channel member ACLs."
                ),
                denied_row=CheckRowText(
                    summary="Bot cannot list channel members",
                    description=(
                        "Permission sync cannot tell who is in a private channel.\n"
                        + _need("groups:read")
                    ),
                ),
            )
        members = members_page.members
        if not members:
            raise InconclusiveValidationError(
                "Slack returned no member for the private channel that the "
                "check selected, so the check did not read a member profile "
                "(`users.info`).",
                summary=f"No members found in #{name}",
                description="Slack returned no member for the channel.",
            )
        try:
            slack_client.fetch_user_info(members[0])
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "The bot token cannot resolve channel members to user "
                    "profiles (`users.info`), which permission sync uses for "
                    "members missing from the workspace user list."
                ),
                denied_row=CheckRowText(
                    summary="Bot cannot read member profiles",
                    description=(
                        "Permission sync cannot resolve members missing from the "
                        f"user list, such as external users.\n{_need('users:read')}"
                    ),
                ),
            )
        count = (
            f"{len(members)}+"
            if members_page.response_metadata.next_cursor
            else len(members)
        )
        return CheckOutput(
            summary=f"Listed {counted(count, 'member', 'members')} of #{name}"
        )


class _GridPublicChannelScopingCheck(_SlackCheck):
    """Verifies per-workspace user listing on Enterprise Grid.

    Not required: without it, permission sync still runs but silently marks
    every public channel visible org-wide in Onyx.
    """

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.DOC_PERMISSION_SYNC,
            check_id="slack_grid_public_channel_scoping",
            display_name="List users per workspace",
            required=False,
            remediation=(
                _ADD_SCOPE_REMEDIATION.format(scope="users:read")
                + " Also grant `users:read.email` and `team:read` so "
                "per-workspace user lists can be built."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        slack_client = _slack_client(context)
        team = _first_grid_team(slack_client)
        if team is None:
            raise CheckNotApplicableError(_NOT_ON_GRID_MESSAGE)
        try:
            next(slack_client.list_users(limit=1, team_id=team.id))
        except SlackApiError as e:
            _raise_for_slack_api_error(
                e,
                denied=(
                    "On Enterprise Grid, per-workspace user listing (`users.list` "
                    "with `team_id`) scopes public channels to their workspaces. "
                    "Without it, permission sync silently marks every public "
                    "channel visible org-wide in Onyx (over-sharing)."
                ),
                denied_row=CheckRowText(
                    summary="Bot cannot list users per workspace",
                    description=(
                        "Permission sync then shows every public channel to the "
                        f"whole org, not only to its workspace.\n{_need('users:read')}"
                    ),
                ),
            )
        return CheckOutput(summary=f"Listed users in workspace {team.name or team.id}")


def build_slack_indexing_checks() -> list[CapabilityCheck]:
    """Returns the INDEXING capability checks for Slack, in the design's row
    order."""
    return [
        _TokenAuthCheck(),
        _OrgAdminTokenAuthCheck(),
        _ChannelPatternsCheck(),
        _GridWorkspaceListingCheck(),
        _PublicChannelListingCheck(),
        _MessageHistoryReadCheck(),
        _ChannelJoinScopeCheck(),
        _ConfiguredChannelsVisibleCheck(),
        _PrivateChannelListingCheck(),
        _PrivateMessageHistoryReadCheck(),
        _OrgPrivateChannelListingCheck(),
        _UserProfileReadCheck(),
        _ReadableChannelListingCheck(),
    ]


def build_slack_doc_permission_sync_checks() -> list[CapabilityCheck]:
    """Returns the DOC_PERMISSION_SYNC capability checks for Slack.

    Registered via the EE capability-check hook; defined here so the probe
    logic and remediation text live with the connector.
    """
    return [
        _PermSyncChannelListingCheck(),
        _PermSyncPrivateChannelListingCheck(),
        _PrivateChannelMemberListingCheck(),
        _UserEmailVisibilityCheck(),
        _GridPublicChannelScopingCheck(),
    ]
