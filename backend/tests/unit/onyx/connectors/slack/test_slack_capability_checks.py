"""Behavior tests for the Slack capability checks.

Checks compose gateway operations, so every test runs a check against an
autospecced ``SlackSourceOperations`` whose operations return the gateway's
typed page models; probe reach (which operations each check exercises) is
enforced separately by the auto-discovering coverage harness.
"""

from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.models import (
    MAX_FINDING_OPTIONS,
    CapabilityCheckContext,
    CapabilityCheckResult,
    CapabilityCheckStatus,
    CapabilityVerdict,
    CheckFinding,
    CheckFindingKey,
    CheckNotApplicableError,
    CheckNotRunReason,
    CheckOutput,
    CredentialCapability,
    FindingOption,
    OptionsFinding,
    compute_capability_verdicts,
)
from onyx.connectors.capability_checks.registry import get_capability_checks
from onyx.connectors.capability_checks.runner import run_capability_checks
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    CredentialInvalidError,
    InconclusiveValidationError,
    InsufficientPermissionsError,
    NothingToCheckError,
    RateLimitedValidationError,
    UnexpectedValidationError,
)
from onyx.connectors.slack.capability_checks import (
    _CHANNEL_SCAN_PAGE_LIMIT,
    _CHANNEL_SCAN_PAGE_SIZE,
    _SCAN_SCOPE,
    _TEAM_COUNT_PAGE_LIMIT,
    build_slack_doc_permission_sync_checks,
    build_slack_indexing_checks,
)
from onyx.connectors.slack.source_operations import (
    SlackApiError,
    SlackChannelMembersPage,
    SlackChannelsPage,
    SlackChannelVariant,
    SlackHistoryPage,
    SlackResponseMetadata,
    SlackTeamsPage,
    SlackUsersPage,
)
from tests.unit.onyx.connectors.slack.slack_check_helpers import (
    ALL_INDEXING_SCOPES,
    auth_response,
    autospec_gateway,
    coherent_gateway,
    page_side_effect,
    slack_error,
    tracked_pages,
)

_CHECKS_BY_ID = {
    check.check_id: check
    for check in build_slack_indexing_checks()
    + build_slack_doc_permission_sync_checks()
}


def _findings(output: CheckOutput | None) -> list[CheckFinding]:
    assert output is not None
    return output.findings


def _advisory_messages(output: CheckOutput | None) -> list[str]:
    assert output is not None
    return [advisory.message for advisory in output.advisories]


def _context(
    gateway: MagicMock,
    credential_json: dict[str, Any] | None = None,
    connector_specific_config: dict[str, Any] | None = None,
) -> CapabilityCheckContext:
    return CapabilityCheckContext(
        source=DocumentSource.SLACK,
        credential_json=(
            {"slack_bot_token": "xoxb-test-token"}
            if credential_json is None
            else credential_json
        ),
        connector_specific_config=connector_specific_config,
        source_operations=gateway,
    )


def _run(check_id: str, context: CapabilityCheckContext) -> CheckOutput | None:
    return _CHECKS_BY_ID[check_id].run(context)


def test_token_auth_missing_token() -> None:
    """
    Verifies that an absent ``slack_bot_token`` key is a credential failure.
    """
    with pytest.raises(CredentialInvalidError, match="slack_bot_token"):
        _run("slack_token_auth", _context(autospec_gateway(), credential_json={}))


def test_token_auth_rejects_user_token() -> None:
    """Verifies that non-bot tokens (no ``xoxb-`` prefix) are rejected."""
    with pytest.raises(CredentialInvalidError, match="xoxb"):
        _run(
            "slack_token_auth",
            _context(
                autospec_gateway(), credential_json={"slack_bot_token": "xoxp-user"}
            ),
        )


def test_token_auth_maps_invalid_auth_to_expired() -> None:
    """Verifies that ``invalid_auth`` from ``auth.test`` maps to expiry."""
    gateway = autospec_gateway()
    gateway.check_auth.side_effect = slack_error("invalid_auth")

    with pytest.raises(CredentialExpiredError, match="invalid_auth"):
        _run("slack_token_auth", _context(gateway))


def test_token_auth_maps_token_expired_to_expired() -> None:
    """Verifies ``token_expired`` (apps with token rotation) maps to expiry."""
    gateway = autospec_gateway()
    gateway.check_auth.side_effect = slack_error("token_expired")

    with pytest.raises(CredentialExpiredError, match="token_expired"):
        _run("slack_token_auth", _context(gateway))


def test_token_auth_passes_for_valid_bot_token() -> None:
    """Verifies the happy path for token validation."""
    _run("slack_token_auth", _context(autospec_gateway()))


def test_invalid_unrelated_setting_does_not_stop_sign_in() -> None:
    """Verifies an invalid setting stops only the checks that read settings."""
    gateway = autospec_gateway()
    context = _context(
        gateway,
        connector_specific_config={
            "batch_size": "not-a-number",
            "channels": ["gen.*"],
            "channel_regex_enabled": True,
        },
    )

    auth, patterns = run_capability_checks(
        [_CHECKS_BY_ID["slack_token_auth"], _CHECKS_BY_ID["slack_channel_patterns"]],
        context,
    )

    assert auth.status == CapabilityCheckStatus.PASSED
    gateway.check_auth.assert_called_once()
    assert patterns.status == CapabilityCheckStatus.FAILED
    assert "batch_size" in patterns.message


def test_public_channel_listing_missing_scope() -> None:
    """Verifies the ``channels:read`` probe shape and its failure mapping."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = slack_error(
        "missing_scope", needed="channels:read"
    )

    with pytest.raises(InsufficientPermissionsError, match="channels:read"):
        _run("slack_public_channel_listing", _context(gateway))
    gateway.list_channels.assert_called_once_with(
        variant=SlackChannelVariant.PUBLIC,
        channel_types=["public_channel"],
        exclude_archived=None,
        team_id=None,
        limit=_CHANNEL_SCAN_PAGE_SIZE,
    )


def test_public_channel_listing_probes_channel_info() -> None:
    """Verifies the net-new ``conversations.info`` probe on a listed channel."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C1", "name": "general"}])
    )
    gateway.fetch_channel_info.side_effect = slack_error(
        "missing_scope", needed="channels:read"
    )

    with pytest.raises(InsufficientPermissionsError, match="conversations.info"):
        _run("slack_public_channel_listing", _context(gateway))
    gateway.fetch_channel_info.assert_called_once_with(channel_id="C1")


def test_public_channel_listing_empty_workspace_skips_info_probe() -> None:
    """Verifies an empty listing still proves the listing scope."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(SlackChannelsPage(channels=[]))

    output = _run("slack_public_channel_listing", _context(gateway))

    gateway.fetch_channel_info.assert_not_called()
    assert output is not None
    assert output.summary == "No public channel in first 200 scanned"
    (message,) = _advisory_messages(output)
    assert "details read" in message


def test_private_channel_listing_missing_scope_mentions_silent_skip() -> None:
    """
    Verifies the ``groups:read`` probe explains the silent-fallback hazard.
    """
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = slack_error(
        "missing_scope", needed="groups:read"
    )

    with pytest.raises(InsufficientPermissionsError, match="silently"):
        _run("slack_private_channel_listing", _context(gateway))
    gateway.list_channels.assert_called_once_with(
        variant=SlackChannelVariant.PRIVATE,
        channel_types=["private_channel"],
        exclude_archived=None,
        team_id=None,
        limit=_CHANNEL_SCAN_PAGE_SIZE,
    )


@pytest.mark.parametrize(
    "check_id",
    ["slack_private_channel_listing", "slack_perm_sync_private_channel_listing"],
)
def test_private_channel_listing_without_channels_adds_advisory(
    check_id: str,
) -> None:
    """
    Verifies an empty private listing passes, but says no private channel was
    found to read.
    """
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(SlackChannelsPage(channels=[]))

    output = _run(check_id, _context(gateway))

    (message,) = _advisory_messages(output)
    assert "no private channel" in message


@pytest.mark.parametrize(
    "check_id",
    ["slack_private_channel_listing", "slack_perm_sync_private_channel_listing"],
)
def test_private_channel_listing_with_a_channel_has_no_advisory(
    check_id: str,
) -> None:
    """Verifies a private listing that returns a channel passes without a
    caveat and names the channel."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C_PRIV", "name": "secret"}])
    )

    output = _run(check_id, _context(gateway))

    assert output is not None
    assert output.summary == "Found private channel #secret"
    assert output.advisories == []


@pytest.mark.parametrize(
    "check_id",
    ["slack_private_channel_listing", "slack_perm_sync_private_channel_listing"],
)
def test_private_channel_listing_finds_a_channel_on_a_later_page(
    check_id: str,
) -> None:
    """
    Verifies the search follows the cursor past an empty page: Slack applies
    ``limit`` before it filters by type.
    """
    gateway = autospec_gateway()
    consumed: list[Any] = []
    gateway.list_channels.side_effect = tracked_pages(
        [
            SlackChannelsPage(channels=[]),
            SlackChannelsPage(channels=[{"id": "C_PRIV", "name": "secret"}]),
        ],
        consumed,
    )

    output = _run(check_id, _context(gateway))

    assert _advisory_messages(output) == []
    assert len(consumed) == 2


def test_private_channel_search_stops_at_the_bound() -> None:
    """
    Verifies the search reads no more than the page limit and then reports the
    existing advisory, even when a later page has a private channel.
    """
    gateway = autospec_gateway()
    consumed: list[Any] = []
    gateway.list_channels.side_effect = tracked_pages(
        [SlackChannelsPage(channels=[]) for _ in range(_CHANNEL_SCAN_PAGE_LIMIT)]
        + [SlackChannelsPage(channels=[{"id": "C_PRIV", "name": "secret"}])],
        consumed,
    )

    output = _run("slack_private_channel_listing", _context(gateway))

    assert len(consumed) == _CHANNEL_SCAN_PAGE_LIMIT
    (message,) = _advisory_messages(output)
    assert "no private channel" in message
    assert _SCAN_SCOPE in message


def test_private_history_finds_a_private_channel_on_a_later_page() -> None:
    """Verifies the private history probe uses the bounded search."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = tracked_pages(
        [
            SlackChannelsPage(channels=[]),
            SlackChannelsPage(channels=[{"id": "C_PRIV", "name": "secret"}]),
        ],
        [],
    )
    gateway.fetch_channel_history.side_effect = page_side_effect(
        SlackHistoryPage(messages=[{"ts": "333.444"}])
    )
    gateway.fetch_thread_replies.side_effect = page_side_effect(SlackHistoryPage())

    output = _run("slack_private_message_history_read", _context(gateway))

    assert output is not None
    assert output.summary == "Read a thread in #secret"
    gateway.list_channels.assert_called_once_with(
        variant=SlackChannelVariant.PRIVATE,
        channel_types=["private_channel"],
        exclude_archived=True,
        team_id=None,
        limit=_CHANNEL_SCAN_PAGE_SIZE,
    )
    gateway.fetch_channel_history.assert_called_once_with(
        variant=SlackChannelVariant.PRIVATE, channel_id="C_PRIV", limit=1
    )


def test_message_history_prefers_member_channel() -> None:
    """Verifies the history probe targets a channel the bot is a member of."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(
            channels=[
                {"id": "C_NOT_MEMBER", "name": "a", "is_member": False},
                {"id": "C_MEMBER", "name": "b", "is_member": True},
            ]
        )
    )
    gateway.fetch_channel_history.side_effect = page_side_effect(
        SlackHistoryPage(messages=[])
    )

    _run("slack_message_history_read", _context(gateway))

    gateway.fetch_channel_history.assert_called_once_with(
        variant=SlackChannelVariant.PUBLIC, channel_id="C_MEMBER", limit=1
    )


def test_message_history_not_in_channel_counts_as_scope_proof() -> None:
    """Verifies ``not_in_channel`` passes: membership is fixed by auto-join."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C1", "name": "a", "is_member": False}])
    )
    gateway.fetch_channel_history.side_effect = slack_error("not_in_channel")

    output = _run("slack_message_history_read", _context(gateway))

    assert output is not None
    assert output.summary == "Scope accepted; bot not in #a"
    (message,) = _advisory_messages(output)
    assert "the bot is not in the channel" in message
    gateway.fetch_thread_replies.assert_not_called()


def test_message_history_missing_scope() -> None:
    """Verifies a missing history scope is a real failure."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C1", "name": "a", "is_member": True}])
    )
    gateway.fetch_channel_history.side_effect = slack_error(
        "missing_scope", needed="channels:history"
    )

    with pytest.raises(InsufficientPermissionsError, match="channels:history"):
        _run("slack_message_history_read", _context(gateway))


def test_message_history_no_visible_channels_is_incomplete() -> None:
    """Verifies an unprobeable workspace is inconclusive, not a failure."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(SlackChannelsPage(channels=[]))

    with pytest.raises(InconclusiveValidationError, match="[Nn]o public channels"):
        _run("slack_message_history_read", _context(gateway))


def test_message_history_probes_a_thread() -> None:
    """Verifies the net-new ``conversations.replies`` probe uses a real ts."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C1", "name": "a", "is_member": True}])
    )
    gateway.fetch_channel_history.side_effect = page_side_effect(
        SlackHistoryPage(messages=[{"ts": "111.222"}])
    )
    gateway.fetch_thread_replies.side_effect = slack_error(
        "missing_scope", needed="channels:history"
    )

    with pytest.raises(InsufficientPermissionsError, match="conversations.replies"):
        _run("slack_message_history_read", _context(gateway))
    gateway.fetch_thread_replies.assert_called_once_with(
        variant=SlackChannelVariant.PUBLIC, channel_id="C1", thread_ts="111.222"
    )


def test_message_history_read_thread_has_no_advisory() -> None:
    """Verifies a full history and thread read passes without an advisory."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C1", "name": "a", "is_member": True}])
    )
    gateway.fetch_channel_history.side_effect = page_side_effect(
        SlackHistoryPage(messages=[{"ts": "111.222"}])
    )
    gateway.fetch_thread_replies.side_effect = page_side_effect(SlackHistoryPage())

    output = _run("slack_message_history_read", _context(gateway))

    assert output is not None
    assert output.summary == "Read a thread in #a"
    assert output.advisories == []


def test_message_history_empty_channel_skips_thread_probe() -> None:
    """Verifies an empty channel proves history access without a thread."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C1", "name": "a", "is_member": True}])
    )
    gateway.fetch_channel_history.side_effect = page_side_effect(
        SlackHistoryPage(messages=[])
    )

    output = _run("slack_message_history_read", _context(gateway))

    gateway.fetch_thread_replies.assert_not_called()
    assert output is not None
    assert output.summary == "Read #a; it has no messages"
    (message,) = _advisory_messages(output)
    assert "thread reads were not tested" in message


def test_private_history_skips_when_no_private_channels_in_scope() -> None:
    """Verifies a bot in no private channels has nothing to probe."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(SlackChannelsPage(channels=[]))

    with pytest.raises(NothingToCheckError, match="no private channel"):
        _run("slack_private_message_history_read", _context(gateway))
    gateway.fetch_channel_history.assert_not_called()


def test_private_history_leaves_listing_scope_failures_to_the_listing_check() -> None:
    """
    Verifies a listing scope failure does not double-report here: without
    ``groups:read``, no private channels are in scope at all.
    """
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = slack_error(
        "missing_scope", needed="groups:read"
    )
    checks = [
        _CHECKS_BY_ID["slack_private_channel_listing"],
        _CHECKS_BY_ID["slack_private_message_history_read"],
    ]

    listing, history = run_capability_checks(checks, _context(gateway))

    assert listing.status == CapabilityCheckStatus.FAILED
    assert history.status == CapabilityCheckStatus.SKIPPED
    assert history.blocked_by == "slack_private_channel_listing"
    gateway.fetch_channel_history.assert_not_called()


def test_private_history_rate_limited_listing_is_incomplete() -> None:
    """
    Verifies the listing gate passes only scope failures: a rate-limited listing
    must not turn into a false pass of a required check.
    """
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = slack_error("ratelimited")

    with pytest.raises(RateLimitedValidationError, match="rate limited"):
        _run("slack_private_message_history_read", _context(gateway))


def test_private_history_missing_groups_history_fails() -> None:
    """
    Verifies the review P1 regression: a token that lists private channels but
    cannot read them (``channels:history`` without ``groups:history``) must not
    pass.
    """
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C_PRIV", "name": "secret"}])
    )
    gateway.fetch_channel_history.side_effect = slack_error(
        "missing_scope", needed="groups:history"
    )

    with pytest.raises(InsufficientPermissionsError, match="groups:history"):
        _run("slack_private_message_history_read", _context(gateway))
    gateway.fetch_channel_history.assert_called_once_with(
        variant=SlackChannelVariant.PRIVATE, channel_id="C_PRIV", limit=1
    )


def test_private_history_probes_a_private_thread() -> None:
    """Verifies the thread probe carries the private variant."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C_PRIV", "name": "secret"}])
    )
    gateway.fetch_channel_history.side_effect = page_side_effect(
        SlackHistoryPage(messages=[{"ts": "333.444"}])
    )
    gateway.fetch_thread_replies.side_effect = page_side_effect(SlackHistoryPage())

    output = _run("slack_private_message_history_read", _context(gateway))

    gateway.fetch_thread_replies.assert_called_once_with(
        variant=SlackChannelVariant.PRIVATE, channel_id="C_PRIV", thread_ts="333.444"
    )
    assert output is not None
    assert output.summary == "Read a thread in #secret"


def test_channel_join_scope_present_passes() -> None:
    """Verifies the granted-scopes check accepts a granted ``channels:join``."""
    gateway = autospec_gateway()
    gateway.check_auth.return_value = auth_response(granted_scopes=ALL_INDEXING_SCOPES)

    _run("slack_channel_join_scope", _context(gateway))


def test_channel_join_scope_missing_fails() -> None:
    """Verifies a missing ``channels:join`` scope is a real failure."""
    gateway = autospec_gateway()
    gateway.check_auth.return_value = auth_response(
        granted_scopes=["channels:read", "users:read"]
    )

    with pytest.raises(InsufficientPermissionsError, match="channels:join"):
        _run("slack_channel_join_scope", _context(gateway))


def test_channel_join_scope_absent_header_is_incomplete() -> None:
    """Verifies that a missing scopes header cannot fail the credential."""
    gateway = autospec_gateway()
    gateway.check_auth.return_value = auth_response(granted_scopes=None)

    with pytest.raises(InconclusiveValidationError, match="X-OAuth-Scopes"):
        _run("slack_channel_join_scope", _context(gateway))


@pytest.mark.parametrize(
    "check_id",
    ["slack_grid_workspace_listing", "slack_grid_public_channel_scoping"],
)
def test_grid_checks_do_not_apply_off_grid(check_id: str) -> None:
    """Verifies the Grid-only checks are SKIPPED and not applicable off Grid."""
    gateway = autospec_gateway()

    (result,) = run_capability_checks([_CHECKS_BY_ID[check_id]], _context(gateway))

    assert result.status == CapabilityCheckStatus.SKIPPED
    assert result.applicable is False
    assert result.error_type == CheckNotApplicableError.__name__
    assert "Enterprise Grid" in result.message
    gateway.list_teams.assert_not_called()
    gateway.list_users.assert_not_called()


def test_grid_workspace_listing_missing_team_read() -> None:
    """Verifies the Grid ``team:read`` requirement is surfaced."""
    gateway = autospec_gateway()
    gateway.check_auth.return_value = auth_response(enterprise_id="E123")
    gateway.list_teams.side_effect = slack_error("missing_scope", needed="team:read")

    with pytest.raises(InsufficientPermissionsError, match="team:read"):
        _run("slack_grid_workspace_listing", _context(gateway))


def test_user_profile_read_off_grid_omits_team_id() -> None:
    """Verifies the non-Grid ``users.list`` call shape."""
    gateway = autospec_gateway()
    gateway.list_users.side_effect = page_side_effect(
        SlackUsersPage(members=[{"id": "U1"}])
    )

    _run("slack_user_profile_read", _context(gateway))

    gateway.list_users.assert_called_once_with(limit=1, team_id=None)


def test_user_profile_read_on_grid_passes_team_id() -> None:
    """Verifies Grid installs mirror production and pass a ``team_id``."""
    gateway = autospec_gateway()
    gateway.check_auth.return_value = auth_response(enterprise_id="E123")
    gateway.list_teams.side_effect = page_side_effect(
        SlackTeamsPage(teams=[{"id": "T1"}])
    )
    gateway.list_users.side_effect = page_side_effect(
        SlackUsersPage(members=[{"id": "U1"}])
    )

    _run("slack_user_profile_read", _context(gateway))

    gateway.list_users.assert_called_once_with(limit=1, team_id="T1")


def _grid_workspace_install_gateway() -> MagicMock:
    """An app installed to one workspace of a Grid org: ``auth.teams.list``
    lists no workspace for its token."""
    gateway = autospec_gateway()
    gateway.check_auth.return_value = auth_response(
        enterprise_id="E123", is_enterprise_install=False, team_id="T1"
    )
    gateway.list_teams.side_effect = page_side_effect(SlackTeamsPage(teams=[]))
    gateway.list_users.side_effect = page_side_effect(
        SlackUsersPage(members=[{"id": "U1"}])
    )
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C1", "name": "general"}])
    )
    return gateway


def test_grid_workspace_install_lists_its_own_workspace() -> None:
    gateway = _grid_workspace_install_gateway()

    output = _run("slack_grid_workspace_listing", _context(gateway))

    assert output is not None
    assert output.summary is not None
    assert output.summary.startswith("1 workspace")
    gateway.list_teams.assert_not_called()


def test_grid_workspace_install_lists_users_of_its_workspace() -> None:
    gateway = _grid_workspace_install_gateway()

    _run("slack_user_profile_read", _context(gateway))

    gateway.list_users.assert_called_once_with(limit=1, team_id="T1")
    gateway.list_teams.assert_not_called()


def test_grid_workspace_install_lists_channels_of_its_workspace() -> None:
    gateway = _grid_workspace_install_gateway()

    _run("slack_public_channel_listing", _context(gateway))

    assert gateway.list_channels.call_args_list
    assert {
        call.kwargs["team_id"] for call in gateway.list_channels.call_args_list
    } == {"T1"}
    gateway.list_teams.assert_not_called()


def _grid_gateway() -> MagicMock:
    """A Grid org gateway whose ``conversations.list`` fails without a
    ``team_id``, as Slack does for an org-wide token."""
    gateway = autospec_gateway()
    gateway.check_auth.return_value = auth_response(enterprise_id="E123")
    gateway.list_teams.side_effect = page_side_effect(
        SlackTeamsPage(teams=[{"id": "T1"}])
    )

    def list_channels(**kwargs: Any) -> Any:
        if kwargs.get("team_id") is None:
            raise slack_error("missing_argument")
        return iter([SlackChannelsPage(channels=[{"id": "C1", "name": "general"}])])

    gateway.list_channels.side_effect = list_channels
    return gateway


@pytest.mark.parametrize(
    "check_id",
    [
        "slack_public_channel_listing",
        "slack_private_channel_listing",
        "slack_message_history_read",
    ],
)
def test_channel_checks_on_grid_pass_team_id(check_id: str) -> None:
    """Verifies the channel checks list a workspace's channels on Grid, as
    indexing does."""
    gateway = _grid_gateway()
    gateway.fetch_channel_history.side_effect = page_side_effect(
        SlackHistoryPage(messages=[])
    )

    _run(check_id, _context(gateway))

    assert gateway.list_channels.call_args.kwargs["team_id"] == "T1"


def test_private_channel_listing_on_grid_scans_the_next_workspaces() -> None:
    """Verifies that the bot's private channel in a later Grid workspace is
    found when the first workspace has none."""
    gateway = _grid_gateway()
    gateway.list_teams.side_effect = page_side_effect(
        SlackTeamsPage(teams=[{"id": "T1"}, {"id": "T2"}])
    )

    def list_channels(**kwargs: Any) -> Any:
        channels = (
            [{"id": "G2", "name": "secret"}] if kwargs.get("team_id") == "T2" else []
        )
        return iter([SlackChannelsPage(channels=channels)])

    gateway.list_channels.side_effect = list_channels

    output = _run("slack_private_channel_listing", _context(gateway))

    assert output is not None
    assert output.summary is not None
    assert "secret" in output.summary
    assert [
        call.kwargs["team_id"] for call in gateway.list_channels.call_args_list
    ] == [
        "T1",
        "T2",
    ]


def test_grid_workspace_lookup_follows_the_cursor_past_an_empty_page() -> None:
    """Verifies that a workspace on a later ``auth.teams.list`` page is
    scanned: an empty page can still point to a next page."""
    gateway = _grid_gateway()
    gateway.list_teams.side_effect = tracked_pages(
        [
            _empty_teams_page(next_cursor="next"),
            SlackTeamsPage(teams=[{"id": "T2"}]),
        ],
        [],
    )

    def list_channels(**kwargs: Any) -> Any:
        channels = (
            [{"id": "G2", "name": "secret"}] if kwargs.get("team_id") == "T2" else []
        )
        return iter([SlackChannelsPage(channels=channels)])

    gateway.list_channels.side_effect = list_channels

    output = _run("slack_private_channel_listing", _context(gateway))

    assert output is not None
    assert output.summary == "Found private channel #secret"


def _empty_teams_page(next_cursor: str = "") -> SlackTeamsPage:
    return SlackTeamsPage(
        teams=[], response_metadata=SlackResponseMetadata(next_cursor=next_cursor)
    )


# The checks that look up the Grid workspaces: a check that needs one
# workspace, and the check that counts them.
_WORKSPACE_LOOKUP_CHECK_IDS = [
    "slack_private_channel_listing",
    "slack_grid_workspace_listing",
]


@pytest.mark.parametrize("check_id", _WORKSPACE_LOOKUP_CHECK_IDS)
def test_grid_workspace_lookup_beyond_its_page_bound_is_inconclusive(
    check_id: str,
) -> None:
    """Verifies that a bounded lookup that found no workspace, while the last
    page it read points to a next page, is not reported as an org without
    workspaces, and does not read a page past its bound."""
    gateway = _grid_gateway()
    consumed: list[Any] = []
    gateway.list_teams.side_effect = tracked_pages(
        [_empty_teams_page(next_cursor="next") for _ in range(_TEAM_COUNT_PAGE_LIMIT)]
        + [SlackTeamsPage(teams=[{"id": "T9"}])],
        consumed,
    )

    with pytest.raises(InconclusiveValidationError, match="has more pages"):
        _run(check_id, _context(gateway))
    assert len(consumed) == _TEAM_COUNT_PAGE_LIMIT


@pytest.mark.parametrize("check_id", _WORKSPACE_LOOKUP_CHECK_IDS)
def test_grid_workspace_lookup_ending_on_an_empty_page_finds_no_workspace(
    check_id: str,
) -> None:
    """Verifies that an empty last page without a cursor means that Slack
    lists no workspace for the org."""
    gateway = _grid_gateway()
    gateway.list_teams.side_effect = tracked_pages(
        [_empty_teams_page(next_cursor="next"), _empty_teams_page()], []
    )

    with pytest.raises(InconclusiveValidationError, match="no workspaces"):
        _run(check_id, _context(gateway))


def test_message_history_on_grid_samples_the_next_workspaces() -> None:
    """Verifies that the public message sample scans the same Grid workspaces
    as the listing check when the first workspace has no public channel."""
    gateway = _grid_gateway()
    gateway.list_teams.side_effect = page_side_effect(
        SlackTeamsPage(teams=[{"id": "T1"}, {"id": "T2"}])
    )

    def list_channels(**kwargs: Any) -> Any:
        channels = (
            [{"id": "C2", "name": "later", "is_member": True}]
            if kwargs.get("team_id") == "T2"
            else []
        )
        return iter([SlackChannelsPage(channels=channels)])

    gateway.list_channels.side_effect = list_channels
    gateway.fetch_channel_history.side_effect = page_side_effect(
        SlackHistoryPage(messages=[])
    )

    output = _run("slack_message_history_read", _context(gateway))

    assert output is not None
    assert output.summary == "Read #later; it has no messages"
    gateway.fetch_channel_history.assert_called_once_with(
        variant=SlackChannelVariant.PUBLIC, channel_id="C2", limit=1
    )


def _grid_private_history_gateway(*, second_has_channel: bool) -> MagicMock:
    gateway = coherent_gateway()
    gateway.check_auth.return_value = auth_response(enterprise_id="E123")
    gateway.list_teams.side_effect = page_side_effect(
        SlackTeamsPage(teams=[{"id": "T1"}, {"id": "T2"}])
    )

    def channels(*, team_id: str | None = None, **kwargs: Any) -> Any:
        assert kwargs["variant"] is SlackChannelVariant.PRIVATE
        if team_id == "T1":
            yield SlackChannelsPage(channels=[])
        else:
            assert team_id == "T2"
            channel = {"id": "C2", "name": "example", "is_member": True}
            yield SlackChannelsPage(channels=[channel] if second_has_channel else [])

    gateway.list_channels.side_effect = channels
    return gateway


def test_grid_private_history_samples_second_workspace() -> None:
    gateway = _grid_private_history_gateway(second_has_channel=True)

    _run("slack_private_message_history_read", _context(gateway))

    gateway.fetch_channel_history.assert_called_once_with(
        variant=SlackChannelVariant.PRIVATE, channel_id="C2", limit=1
    )


def test_grid_private_history_empty_sample_is_inconclusive() -> None:
    gateway = _grid_private_history_gateway(second_has_channel=False)
    gateway.list_teams.side_effect = page_side_effect(
        SlackTeamsPage(teams=[{"id": f"T{i}"} for i in range(6)])
    )

    def channels(*, team_id: str | None = None, **kwargs: Any) -> Any:
        assert kwargs["variant"] is SlackChannelVariant.PRIVATE
        assert team_id is not None
        yield SlackChannelsPage(channels=[])

    gateway.list_channels.side_effect = channels

    with pytest.raises(InconclusiveValidationError, match="could not sample"):
        _run("slack_private_message_history_read", _context(gateway))

    gateway.fetch_channel_history.assert_not_called()


def test_grid_private_history_complete_empty_sample_has_nothing_to_check() -> None:
    gateway = _grid_private_history_gateway(second_has_channel=False)

    with pytest.raises(NothingToCheckError, match="no private channel"):
        _run("slack_private_message_history_read", _context(gateway))

    gateway.fetch_channel_history.assert_not_called()


@pytest.mark.parametrize(
    "config",
    [
        {"channels": ["#included"]},
        {"exclude_channels": ["#excluded"]},
        {"exclude_channels": ["excluded.*"], "exclude_channel_regex_enabled": True},
    ],
)
def test_grid_private_history_samples_only_configured_channels(
    config: dict[str, Any],
) -> None:
    gateway = _grid_private_history_gateway(second_has_channel=True)

    def channels(*, team_id: str | None = None, **kwargs: Any) -> Any:
        assert kwargs["variant"] is SlackChannelVariant.PRIVATE
        if team_id == "T1":
            yield SlackChannelsPage(channels=[{"id": "G1", "name": "excluded"}])
        else:
            assert team_id == "T2"
            yield SlackChannelsPage(channels=[{"id": "G2", "name": "included"}])

    gateway.list_channels.side_effect = channels

    _run(
        "slack_private_message_history_read",
        _context(gateway, connector_specific_config=config),
    )

    gateway.fetch_channel_history.assert_called_once_with(
        variant=SlackChannelVariant.PRIVATE, channel_id="G2", limit=1
    )


def test_grid_private_history_does_not_call_history_outside_configured_scope() -> None:
    gateway = _grid_private_history_gateway(second_has_channel=True)
    config = {"channels": ["#public-only"]}

    with pytest.raises(NothingToCheckError, match="configured indexing scope"):
        _run(
            "slack_private_message_history_read",
            _context(gateway, connector_specific_config=config),
        )

    gateway.fetch_channel_history.assert_not_called()


@pytest.mark.parametrize(
    ("pattern", "regex_enabled"),
    [("#included", False), ("#included", True), ("included", True)],
)
def test_public_history_samples_second_grid_workspace(
    pattern: str, regex_enabled: bool
) -> None:
    gateway = coherent_gateway()
    gateway.check_auth.return_value = auth_response(enterprise_id="E123")
    gateway.list_teams.side_effect = page_side_effect(
        SlackTeamsPage(teams=[{"id": "T1"}, {"id": "T2"}])
    )

    def list_channels(*, team_id: str | None = None, **kwargs: Any) -> Any:
        assert kwargs["variant"] is SlackChannelVariant.PUBLIC
        channels = (
            [{"id": "C1", "name": "other", "is_member": True}]
            if team_id == "T1"
            else [{"id": "C2", "name": "included", "is_member": True}]
        )
        yield SlackChannelsPage(channels=channels)

    gateway.list_channels.side_effect = list_channels

    _run(
        "slack_message_history_read",
        _context(
            gateway,
            connector_specific_config={
                "channels": [pattern],
                "channel_regex_enabled": regex_enabled,
            },
        ),
    )

    gateway.fetch_channel_history.assert_called_once_with(
        variant=SlackChannelVariant.PUBLIC, channel_id="C2", limit=1
    )


@pytest.mark.parametrize("pattern", ["#example", "example"])
@pytest.mark.parametrize(
    "check_id",
    ["slack_private_message_history_read", "slack_private_channel_member_listing"],
)
def test_private_probes_match_configured_include_regex(
    pattern: str, check_id: str
) -> None:
    gateway = _grid_private_history_gateway(second_has_channel=True)

    def channels(*, team_id: str | None = None, **kwargs: Any) -> Any:
        assert kwargs["variant"] is SlackChannelVariant.PRIVATE
        if team_id == "T1":
            yield SlackChannelsPage(channels=[{"id": "G1", "name": "other"}])
        else:
            assert team_id == "T2"
            yield SlackChannelsPage(channels=[{"id": "C2", "name": "example"}])

    gateway.list_channels.side_effect = channels
    config = {"channels": [pattern], "channel_regex_enabled": True}

    _run(check_id, _context(gateway, connector_specific_config=config))

    if check_id == "slack_private_message_history_read":
        gateway.fetch_channel_history.assert_called_once_with(
            variant=SlackChannelVariant.PRIVATE, channel_id="C2", limit=1
        )
    else:
        gateway.list_channel_members.assert_called_once_with(channel_id="C2")


def test_private_member_probe_respects_configured_scope() -> None:
    gateway = _grid_private_history_gateway(second_has_channel=True)

    with pytest.raises(NothingToCheckError, match="configured indexing scope"):
        _run(
            "slack_private_channel_member_listing",
            _context(
                gateway, connector_specific_config={"exclude_channels": ["#example"]}
            ),
        )

    gateway.list_channel_members.assert_not_called()
    gateway.fetch_user_info.assert_not_called()


def test_truncated_workspace_private_sample_is_inconclusive() -> None:
    gateway = coherent_gateway()

    def channels(**kwargs: Any) -> Any:
        assert kwargs["variant"] is SlackChannelVariant.PRIVATE
        for cursor in ("next", "more"):
            yield SlackChannelsPage(
                channels=[],
                response_metadata=SlackResponseMetadata(next_cursor=cursor),
            )

    gateway.list_channels.side_effect = channels

    with pytest.raises(InconclusiveValidationError, match="could not sample"):
        _run(
            "slack_private_message_history_read",
            _context(gateway, connector_specific_config={"channels": ["#target"]}),
        )

    gateway.fetch_channel_history.assert_not_called()


@pytest.mark.parametrize("teams", [[], [{"name": "missing id"}]])
def test_grid_channel_probe_requires_a_valid_workspace(
    teams: list[dict[str, str]],
) -> None:
    gateway = autospec_gateway()
    gateway.check_auth.return_value = auth_response(enterprise_id="E123")
    gateway.list_teams.side_effect = page_side_effect(SlackTeamsPage(teams=teams))

    with pytest.raises(InconclusiveValidationError, match="returned no workspaces"):
        _run("slack_public_channel_listing", _context(gateway))

    gateway.list_channels.assert_not_called()
    gateway.fetch_channel_info.assert_not_called()


def test_grid_channel_probe_does_not_pass_without_team_read() -> None:
    gateway = autospec_gateway()
    gateway.check_auth.return_value = auth_response(enterprise_id="E123")
    gateway.list_teams.side_effect = slack_error("missing_scope", needed="team:read")

    with pytest.raises(InsufficientPermissionsError, match="team:read"):
        _run("slack_public_channel_listing", _context(gateway))

    gateway.list_channels.assert_not_called()


def test_channel_probe_maps_another_missing_argument() -> None:
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = SlackApiError(
        "slack api error", {"ok": False, "error": "missing_argument", "arg": "types"}
    )

    with pytest.raises(UnexpectedValidationError, match="missing_argument"):
        _run("slack_public_channel_listing", _context(gateway))

    gateway.list_channels.assert_called_once()
    gateway.list_teams.assert_not_called()


def test_user_profile_read_without_users_is_inconclusive() -> None:
    """Verifies an empty user page cannot pass: no profile was read."""
    gateway = autospec_gateway()
    gateway.list_users.side_effect = page_side_effect(SlackUsersPage(members=[]))

    with pytest.raises(InconclusiveValidationError, match="users.info"):
        _run("slack_user_profile_read", _context(gateway))
    gateway.fetch_user_info.assert_not_called()


def test_user_profile_read_missing_scope() -> None:
    """Verifies a missing ``users:read`` scope is a real failure."""
    gateway = autospec_gateway()
    gateway.list_users.side_effect = slack_error("missing_scope", needed="users:read")

    with pytest.raises(InsufficientPermissionsError, match="users:read"):
        _run("slack_user_profile_read", _context(gateway))


def test_user_profile_read_resolves_a_single_profile() -> None:
    """Verifies the net-new ``users.info`` probe mirrors author resolution."""
    gateway = autospec_gateway()
    gateway.list_users.side_effect = page_side_effect(
        SlackUsersPage(members=[{"id": "U1"}])
    )
    gateway.fetch_user_info.side_effect = slack_error(
        "missing_scope", needed="users:read"
    )

    with pytest.raises(InsufficientPermissionsError, match="users.info"):
        _run("slack_user_profile_read", _context(gateway))
    gateway.fetch_user_info.assert_called_once_with("U1")


def test_email_visibility_passes_when_emails_present() -> None:
    """Verifies the happy path: at least one human member exposes an email."""
    gateway = autospec_gateway()
    gateway.list_users.side_effect = page_side_effect(
        SlackUsersPage(
            members=[
                {"id": "B1", "is_bot": True, "deleted": False, "profile": {}},
                {
                    "id": "U1",
                    "is_bot": False,
                    "deleted": False,
                    "profile": {"email": "user@example.com"},
                },
            ]
        )
    )

    _run("slack_user_email_visibility", _context(gateway))


def test_email_visibility_fails_when_emails_absent() -> None:
    """Verifies the content-based detection of a missing ``users:read.email``.

    Slack omits email fields rather than raising ``missing_scope``, so the check
    must fail on successful-but-emailless responses.
    """
    gateway = autospec_gateway()
    gateway.list_users.side_effect = page_side_effect(
        SlackUsersPage(
            members=[
                {"id": "U1", "is_bot": False, "deleted": False, "profile": {}},
                {"id": "U2", "is_bot": False, "deleted": False, "profile": {}},
            ]
        )
    )

    with pytest.raises(InsufficientPermissionsError, match="users:read.email"):
        _run("slack_user_email_visibility", _context(gateway))


def test_email_visibility_incomplete_without_human_sample() -> None:
    """
    Verifies bots, deleted users, and Slackbot are excluded from the sample.
    """
    gateway = autospec_gateway()
    gateway.list_users.side_effect = page_side_effect(
        SlackUsersPage(
            members=[
                {"id": "B1", "is_bot": True, "deleted": False, "profile": {}},
                {"id": "U1", "is_bot": False, "deleted": True, "profile": {}},
                {"id": "USLACKBOT", "is_bot": False, "deleted": False, "profile": {}},
            ]
        )
    )

    with pytest.raises(InconclusiveValidationError, match="human members"):
        _run("slack_user_email_visibility", _context(gateway))


def test_perm_sync_channel_listing_missing_scope() -> None:
    """Verifies the perm-sync enumeration probe and its failure mapping."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = slack_error(
        "missing_scope", needed="channels:read"
    )

    with pytest.raises(InsufficientPermissionsError, match="permission sync"):
        _run("slack_perm_sync_channel_listing", _context(gateway))
    gateway.list_channels.assert_called_once_with(
        variant=SlackChannelVariant.PUBLIC,
        channel_types=["public_channel"],
        exclude_archived=None,
        team_id=None,
        limit=_CHANNEL_SCAN_PAGE_SIZE,
    )


def test_perm_sync_private_listing_warning_names_stale_access_lists() -> None:
    """Verifies the warning states the silent degradation and its hazard."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = slack_error(
        "missing_scope", needed="groups:read"
    )

    with pytest.raises(InsufficientPermissionsError, match="stale"):
        _run("slack_perm_sync_private_channel_listing", _context(gateway))


def test_private_member_listing_does_not_run_after_a_failed_listing() -> None:
    """
    Verifies a listing scope failure is reported once, by the perm-sync
    private listing: doc sync silently degrades to public-only, and the member
    check does not run.
    """
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = slack_error(
        "missing_scope", needed="groups:read"
    )
    checks = [
        _CHECKS_BY_ID["slack_perm_sync_private_channel_listing"],
        _CHECKS_BY_ID["slack_private_channel_member_listing"],
    ]

    listing, members = run_capability_checks(checks, _context(gateway))

    assert listing.status == CapabilityCheckStatus.FAILED
    assert members.status == CapabilityCheckStatus.SKIPPED
    assert members.not_run_reason == CheckNotRunReason.DEPENDENCY_FAILED
    gateway.list_channel_members.assert_not_called()


def test_private_member_listing_skips_without_private_channels() -> None:
    """Verifies a bot in no private channels has nothing to probe."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(SlackChannelsPage(channels=[]))

    with pytest.raises(NothingToCheckError):
        _run("slack_private_channel_member_listing", _context(gateway))
    gateway.list_channel_members.assert_not_called()


def test_private_member_listing_without_members_is_inconclusive() -> None:
    """Verifies an empty member page cannot pass: no profile was read."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C_PRIV", "name": "secret"}])
    )
    gateway.list_channel_members.side_effect = page_side_effect(
        SlackChannelMembersPage(members=[])
    )

    with pytest.raises(InconclusiveValidationError, match="users.info"):
        _run("slack_private_channel_member_listing", _context(gateway))
    gateway.fetch_user_info.assert_not_called()


def test_private_member_listing_missing_scope() -> None:
    """Verifies ``conversations.members`` failures surface for perm sync."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C_PRIV", "name": "secret"}])
    )
    gateway.list_channel_members.side_effect = slack_error(
        "missing_scope", needed="groups:read"
    )

    with pytest.raises(InsufficientPermissionsError, match="groups:read"):
        _run("slack_private_channel_member_listing", _context(gateway))
    gateway.list_channel_members.assert_called_once_with(channel_id="C_PRIV")


def test_private_member_listing_resolves_one_member() -> None:
    """
    Verifies the ``users.info`` step mirrors doc sync's external-user fallback.
    """
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C_PRIV", "name": "secret"}])
    )
    gateway.list_channel_members.side_effect = page_side_effect(
        SlackChannelMembersPage(members=["U_EXT"])
    )
    gateway.fetch_user_info.side_effect = slack_error(
        "missing_scope", needed="users:read"
    )

    with pytest.raises(InsufficientPermissionsError, match="users.info"):
        _run("slack_private_channel_member_listing", _context(gateway))
    gateway.fetch_user_info.assert_called_once_with("U_EXT")


def test_grid_public_scoping_failure_explains_over_sharing() -> None:
    """Verifies the over-sharing degradation is named on failure."""
    gateway = autospec_gateway()
    gateway.check_auth.return_value = auth_response(enterprise_id="E123")
    gateway.list_teams.side_effect = page_side_effect(
        SlackTeamsPage(teams=[{"id": "T1"}])
    )
    gateway.list_users.side_effect = slack_error("missing_scope", needed="users:read")

    with pytest.raises(InsufficientPermissionsError, match="org-wide"):
        _run("slack_grid_public_channel_scoping", _context(gateway))
    gateway.list_users.assert_called_once_with(limit=1, team_id="T1")


def test_configured_channels_all_visible_passes() -> None:
    """Verifies the config check accepts channels present in the listing."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C1", "name": "general"}])
    )
    # A typed name is matched without its ``#`` and in any case, as the
    # connector normalizes it.
    context = _context(gateway, connector_specific_config={"channels": ["#General"]})

    _run("slack_configured_channels_visible", context)


def test_configured_channels_by_id_pass_after_a_rename() -> None:
    """Verifies the config check accepts a channel id whose name changed."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C0GENERAL1", "name": "general-renamed"}])
    )
    context = _context(gateway, connector_specific_config={"channels": ["C0GENERAL1"]})

    _run("slack_configured_channels_visible", context)


def test_configured_channels_some_missing_is_a_partial_find() -> None:
    """Verifies invisible configured channels are named in a partial result."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C1", "name": "general"}])
    )
    context = _context(
        gateway, connector_specific_config={"channels": ["general", "not-a-channel"]}
    )

    output = _run("slack_configured_channels_visible", context)

    assert output is not None
    assert output.partial
    assert output.summary == "1 selected channel not visible"
    assert output.description is not None
    assert "not-a-channel" in output.description


def test_configured_channels_none_visible_fails() -> None:
    """Verifies the check fails when no configured channel is visible."""
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = page_side_effect(
        SlackChannelsPage(channels=[{"id": "C1", "name": "general"}])
    )
    context = _context(gateway, connector_specific_config={"channels": ["gone"]})

    with pytest.raises(ConnectorValidationError, match="gone"):
        _run("slack_configured_channels_visible", context)


@pytest.mark.parametrize(
    "config",
    [{"channels": ["gen.*"], "channel_regex_enabled": True}, {"channels": []}],
)
def test_configured_channels_without_exact_names_does_not_apply(
    config: dict[str, Any],
) -> None:
    """Verifies regex-mode and filter-less configs have no names to find."""
    gateway = autospec_gateway()
    context = _context(gateway, connector_specific_config=config)

    (result,) = run_capability_checks(
        [_CHECKS_BY_ID["slack_configured_channels_visible"]], context
    )

    assert result.applicable is False
    gateway.list_channels.assert_not_called()


def test_readable_channel_listing_finds_channel_ids_as_channel_options() -> None:
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = lambda **_: iter(
        [
            SlackChannelsPage(channels=[{"id": "C1", "name": "general"}]),
            SlackChannelsPage(channels=[{"id": "C2", "name": "random"}]),
        ]
    )

    findings: list[CheckFinding] = _findings(
        _CHECKS_BY_ID["slack_readable_channel_listing"].run(_context(gateway))
    )

    assert findings == [
        OptionsFinding(
            key=CheckFindingKey.READABLE_CHANNELS,
            field_name="channels",
            options=[
                FindingOption(value="C1", label="general"),
                FindingOption(value="C2", label="random"),
            ],
        )
    ]
    gateway.list_channels.assert_called_once_with(
        variant=SlackChannelVariant.PUBLIC,
        channel_types=["public_channel"],
        exclude_archived=True,
        team_id=None,
    )


def test_readable_channel_listing_lists_each_grid_workspace() -> None:
    gateway = autospec_gateway()
    gateway.check_auth.return_value = auth_response(enterprise_id="E1")
    gateway.list_teams.side_effect = page_side_effect(
        SlackTeamsPage(
            teams=[{"id": "T1", "name": "Acme"}, {"id": "T2", "name": "Labs"}]
        )
    )
    channels_by_team = {
        "T1": [{"id": "C1", "name": "general"}],
        "T2": [
            {"id": "C1", "name": "general"},
            {"id": "C3", "name": "general"},
            {"id": "C2", "name": "eng"},
        ],
    }
    gateway.list_channels.side_effect = lambda **kwargs: iter(
        [SlackChannelsPage(channels=channels_by_team[kwargs["team_id"]])]
    )

    findings: list[CheckFinding] = _findings(
        _CHECKS_BY_ID["slack_readable_channel_listing"].run(_context(gateway))
    )

    listing: CheckFinding = findings[0]
    assert isinstance(listing, OptionsFinding)
    assert [
        (option.value, option.label, option.detail) for option in listing.options
    ] == [
        ("C1", "general", "Acme"),
        ("C3", "general", "Labs"),
        ("C2", "eng", "Labs"),
    ]


def test_readable_channel_listing_stops_at_the_option_cap() -> None:
    gateway = autospec_gateway()
    pages_read: list[int] = []

    def list_channels(**kwargs: Any) -> Any:
        del kwargs
        for page_number in range(50):
            pages_read.append(page_number)
            yield SlackChannelsPage(
                channels=[
                    {"id": f"C{page_number}-{n}", "name": f"c{page_number}-{n}"}
                    for n in range(100)
                ]
            )

    gateway.list_channels.side_effect = list_channels

    findings: list[CheckFinding] = _findings(
        _CHECKS_BY_ID["slack_readable_channel_listing"].run(_context(gateway))
    )

    listing: CheckFinding = findings[0]
    assert isinstance(listing, OptionsFinding)
    assert len(listing.options) == MAX_FINDING_OPTIONS
    assert listing.truncated is True
    # The listing stops one page past the cap instead of reading every page.
    assert len(pages_read) == MAX_FINDING_OPTIONS // 100 + 1


def test_readable_channel_listing_missing_scope_fails_only_this_check() -> None:
    gateway = autospec_gateway()
    gateway.list_channels.side_effect = slack_error(
        "missing_scope", needed="channels:read"
    )

    with pytest.raises(InsufficientPermissionsError, match="channels:read"):
        _run("slack_readable_channel_listing", _context(gateway))
    check = _CHECKS_BY_ID["slack_readable_channel_listing"]
    assert check.discovery is True
    assert check.required is False


def test_channel_patterns_rejects_a_malformed_exclude_regex() -> None:
    context = _context(
        autospec_gateway(),
        connector_specific_config={
            "channels": ["[unclosed"],
            "exclude_channels": ["(open"],
            "exclude_channel_regex_enabled": True,
        },
    )

    # Under test and postcondition.
    # Include patterns are plain names here, so only the exclude regex fails.
    with pytest.raises(ConnectorValidationError, match="excluded channel regex"):
        _run("slack_channel_patterns", context)


def test_check_metadata_is_pinned() -> None:
    """Verifies builder metadata: ids, requiredness, and execution needs."""
    checks = build_slack_indexing_checks() + build_slack_doc_permission_sync_checks()

    check_ids = [check.check_id for check in checks]
    assert len(check_ids) == len(set(check_ids)), "Check ids must be unique."
    assert all(not check.requires_connector_instance for check in checks), (
        "Slack checks compose the gateway; none needs a connector instance."
    )
    config_requiring = {
        check.check_id for check in checks if check.requires_connector_config
    }
    assert config_requiring == {
        "slack_channel_patterns",
        "slack_configured_channels_visible",
    }
    optional = {
        check.check_id for check in checks if not check.required and not check.discovery
    }
    assert optional == {
        "slack_private_channel_listing",
        "slack_perm_sync_private_channel_listing",
        "slack_user_profile_read",
        "slack_grid_public_channel_scoping",
        # Not required (a fully invited bot works without ``channels:join``),
        # but the warning text demands action in most setups.
        "slack_channel_join_scope",
    }
    assert {check.check_id for check in checks if check.discovery} == {
        "slack_readable_channel_listing"
    }
    assert all(check.remediation for check in checks)
    assert all(check.docs_link for check in checks)
    # The full-workspace enumeration is the one probe with a raised hang guard.
    assert _CHECKS_BY_ID["slack_configured_channels_visible"].timeout_seconds == 1800


def test_slack_registers_named_indexing_checks() -> None:
    """
    Verifies the registry serves Slack's named INDEXING checks rather than
    synthesizing the ``validate_connector_settings`` fallback.
    """
    checks = get_capability_checks(DocumentSource.SLACK)

    indexing_ids = {
        check.check_id
        for check in checks
        if check.capability == CredentialCapability.INDEXING
    }
    assert indexing_ids == {check.check_id for check in build_slack_indexing_checks()}
    assert not any(check.is_fallback for check in checks)


_GRID_CHECK_IDS = ("slack_grid_workspace_listing", "slack_grid_public_channel_scoping")
_ORG_ADMIN_CHECK_IDS = (
    "slack_org_admin_token_auth",
    "slack_org_private_channel_listing",
)


def _pop_off_grid_checks(
    results: list[CapabilityCheckResult],
    status_by_id: dict[str, CapabilityCheckStatus],
) -> None:
    """Asserts the Grid-only checks and the Org Admin checks do not apply off
    Grid with a bot-only credential, then drops them."""
    not_applicable_ids = {
        result.check_id for result in results if not result.applicable
    }
    assert not_applicable_ids == {*_GRID_CHECK_IDS, *_ORG_ADMIN_CHECK_IDS}
    for check_id in (*_GRID_CHECK_IDS, *_ORG_ADMIN_CHECK_IDS):
        assert status_by_id.pop(check_id) == CapabilityCheckStatus.SKIPPED


def test_full_slack_check_run_happy_path() -> None:
    """Verifies an end-to-end run over all Slack checks with a healthy token."""
    checks = build_slack_indexing_checks() + build_slack_doc_permission_sync_checks()
    gateway = coherent_gateway()
    original_listing = gateway.list_channels.side_effect

    def list_channels(**kwargs: Any) -> Any:
        if set(kwargs["channel_types"]) == {"public_channel", "private_channel"}:
            return iter(
                [
                    SlackChannelsPage(
                        channels=[
                            {"id": "C1", "name": "general", "is_member": True},
                            {"id": "G1", "name": "secret", "is_member": True},
                        ]
                    )
                ]
            )
        return original_listing(**kwargs)

    gateway.list_channels.side_effect = list_channels
    context = _context(
        gateway,
        connector_specific_config={
            "channels": ["#general", "#secret"],
            "exclude_channels": ["^tmp-"],
            "exclude_channel_regex_enabled": True,
        },
    )

    results = run_capability_checks(checks, context)

    status_by_id = {result.check_id: result.status for result in results}
    _pop_off_grid_checks(results, status_by_id)
    assert all(
        status == CapabilityCheckStatus.PASSED for status in status_by_id.values()
    ), f"Expected every applicable check to pass, got {status_by_id}."
    verdicts = compute_capability_verdicts(
        {CredentialCapability.INDEXING, CredentialCapability.DOC_PERMISSION_SYNC},
        results,
    )
    assert verdicts == {
        CredentialCapability.INDEXING: CapabilityVerdict.PASSED,
        CredentialCapability.DOC_PERMISSION_SYNC: CapabilityVerdict.PASSED,
        CredentialCapability.EXTERNAL_GROUP_SYNC: CapabilityVerdict.NOT_APPLICABLE,
    }


def test_configless_run_gates_indexing_on_the_required_config_check() -> None:
    """
    Verifies the credential-time verdict semantics: every runnable check passes,
    but the required config-reading checks skip, which keeps INDEXING at SKIPPED
    (no pass-ish claim on a partially verified capability) until connector
    binding re-runs the checks.
    """
    checks = build_slack_indexing_checks() + build_slack_doc_permission_sync_checks()
    context = _context(coherent_gateway())

    results = run_capability_checks(checks, context)

    status_by_id = {result.check_id: result.status for result in results}
    _pop_off_grid_checks(results, status_by_id)
    for config_check_id in (
        "slack_channel_patterns",
        "slack_configured_channels_visible",
    ):
        assert status_by_id.pop(config_check_id) == CapabilityCheckStatus.SKIPPED
    assert all(
        status == CapabilityCheckStatus.PASSED for status in status_by_id.values()
    ), f"Expected all non-config checks to pass, got {status_by_id}."
    verdicts = compute_capability_verdicts(
        {CredentialCapability.INDEXING, CredentialCapability.DOC_PERMISSION_SYNC},
        results,
    )
    assert verdicts == {
        CredentialCapability.INDEXING: CapabilityVerdict.SKIPPED,
        CredentialCapability.DOC_PERMISSION_SYNC: CapabilityVerdict.PASSED,
        CredentialCapability.EXTERNAL_GROUP_SYNC: CapabilityVerdict.NOT_APPLICABLE,
    }
