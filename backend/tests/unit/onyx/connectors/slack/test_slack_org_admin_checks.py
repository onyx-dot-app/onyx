"""The Org Admin checks: signing in with the Org Admin token, searching the
org's private channels, and the private channels that the channel checks add
to what the bot can index."""

from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import MagicMock
from urllib.error import URLError

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.models import (
    MAX_FINDING_OPTIONS,
    CapabilityCheckContext,
    CapabilityCheckStatus,
    CheckOutput,
    OptionsFinding,
)
from onyx.connectors.capability_checks.runner import run_capability_checks
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    CredentialInvalidError,
    InconclusiveValidationError,
    InsufficientPermissionsError,
    NothingToCheckError,
    UnexpectedValidationError,
    UnreachableValidationError,
)
from onyx.connectors.slack.capability_checks import (
    _PRIVATE_EXPOSURE_ADVISORY,
    build_slack_indexing_checks,
)
from onyx.connectors.slack.source_operations import (
    SlackApiError,
    SlackAuthTestResponse,
    SlackChannelsPage,
    SlackOrgChannelsPage,
    SlackTeamsPage,
    org_admin_token,
)
from onyx.db.enums import AccessType
from tests.unit.onyx.connectors.slack.slack_check_helpers import (
    ALL_INDEXING_SCOPES,
    auth_response,
    autospec_gateway,
    page_side_effect,
    slack_error,
    tracked_pages,
)

_AUTH_CHECK_ID = "slack_org_admin_token_auth"
_LISTING_CHECK_ID = "slack_org_private_channel_listing"
_ADMIN_SCOPES = ["admin.conversations:read", "admin.conversations:write"]
_ORG_ADMIN_CREDENTIAL = {
    "authentication_method": "org_admin",
    "slack_bot_token": "xoxb-test-token",
    "slack_admin_token": "xoxp-test-token",
}

_CHECKS_BY_ID = {check.check_id: check for check in build_slack_indexing_checks()}

# A failed Org Admin search: a Slack API error, a connection that fails, and an
# answer that does not come in time.
_SEARCH_ERRORS = [
    pytest.param(lambda: slack_error("ratelimited"), id="api_error"),
    pytest.param(lambda: URLError("connection refused"), id="connection_error"),
    pytest.param(lambda: TimeoutError("The read operation timed out"), id="timeout"),
]


def _admin_auth(
    enterprise_id: str | None = "E1",
    is_enterprise_install: bool = True,
    granted_scopes: list[str] | None = _ADMIN_SCOPES,
) -> SlackAuthTestResponse:
    return SlackAuthTestResponse(
        ok=True,
        user="org-admin",
        enterprise_id=enterprise_id,
        is_enterprise_install=is_enterprise_install,
        granted_scopes=granted_scopes,
    )


def _org_gateway(
    admin_auth: SlackAuthTestResponse | None = None,
    bot_enterprise_id: str = "E1",
) -> MagicMock:
    """A Grid gateway whose bot is deployed to one workspace, T1."""
    gateway = autospec_gateway()
    gateway.check_auth.return_value = auth_response(
        enterprise_id=bot_enterprise_id, granted_scopes=ALL_INDEXING_SCOPES
    )
    gateway.check_org_admin_auth.return_value = admin_auth or _admin_auth()
    gateway.list_teams.side_effect = page_side_effect(
        SlackTeamsPage(teams=[{"id": "T1", "name": "Acme"}])
    )
    return gateway


def _context(
    gateway: MagicMock,
    credential_json: dict[str, Any] | None = None,
    access_type: AccessType | None = None,
    connector_specific_config: dict[str, Any] | None = None,
) -> CapabilityCheckContext:
    return CapabilityCheckContext(
        source=DocumentSource.SLACK,
        credential_json=(
            _ORG_ADMIN_CREDENTIAL if credential_json is None else credential_json
        ),
        connector_specific_config=connector_specific_config,
        source_operations=gateway,
        access_type=access_type,
    )


def _run(check_id: str, context: CapabilityCheckContext) -> CheckOutput | None:
    return _CHECKS_BY_ID[check_id].run(context)


def _slug(error: Exception) -> str:
    """The error name that a check shows: Slack's error code, or the class of
    a connection error."""
    if isinstance(error, SlackApiError):
        return str(error.response["error"])
    return type(error).__name__


class TestOrgAdminToken:
    """The method decides whether the Org Admin token is used, so a token kept
    from an earlier edit does nothing after the admin picks Bot Token."""

    @pytest.mark.parametrize(
        ("credential_json", "expected"),
        [
            ({**_ORG_ADMIN_CREDENTIAL}, "xoxp-test-token"),
            # A credential saved without a method.
            ({"slack_admin_token": "xoxp-test-token"}, "xoxp-test-token"),
            ({**_ORG_ADMIN_CREDENTIAL, "authentication_method": "bot_token"}, None),
            ({**_ORG_ADMIN_CREDENTIAL, "slack_admin_token": ""}, None),
            ({"slack_bot_token": "xoxb-test-token"}, None),
        ],
    )
    def test_method_decides(
        self, credential_json: dict[str, Any], expected: str | None
    ) -> None:
        assert org_admin_token(credential_json) == expected


class TestSignInAsOrgAdmin:
    def test_does_not_apply_to_a_bot_only_credential(self) -> None:
        gateway = autospec_gateway()
        context = _context(gateway, credential_json={"slack_bot_token": "xoxb-t"})

        (result,) = run_capability_checks([_CHECKS_BY_ID[_AUTH_CHECK_ID]], context)

        assert result.applicable is False

    def test_org_admin_method_without_a_token_fails(self) -> None:
        context = _context(
            autospec_gateway(),
            credential_json={**_ORG_ADMIN_CREDENTIAL, "slack_admin_token": ""},
        )

        with pytest.raises(CredentialInvalidError, match="no Org"):
            _run(_AUTH_CHECK_ID, context)

    def test_a_token_that_is_not_a_user_token_fails(self) -> None:
        context = _context(
            _org_gateway(),
            credential_json={**_ORG_ADMIN_CREDENTIAL, "slack_admin_token": "xoxb-t"},
        )

        with pytest.raises(CredentialInvalidError, match="xoxp-"):
            _run(_AUTH_CHECK_ID, context)

    @pytest.mark.parametrize(
        "sign_in",
        [
            pytest.param(lambda gateway: gateway.check_org_admin_auth, id="org_admin"),
            pytest.param(lambda gateway: gateway.check_auth, id="bot"),
        ],
    )
    def test_a_sign_in_that_cannot_reach_slack_is_unreachable(
        self, sign_in: Callable[[MagicMock], MagicMock]
    ) -> None:
        """The check signs in with both tokens. A connection error in either
        sign-in fails the check as unreachable."""
        gateway = _org_gateway()
        sign_in(gateway).side_effect = URLError("connection refused")

        with pytest.raises(UnreachableValidationError):
            _run(_AUTH_CHECK_ID, _context(gateway))

    def test_a_rejected_token_is_expired(self) -> None:
        gateway = _org_gateway()
        gateway.check_org_admin_auth.side_effect = slack_error("invalid_auth")

        with pytest.raises(CredentialExpiredError, match="Org Admin"):
            _run(_AUTH_CHECK_ID, _context(gateway))

    @pytest.mark.parametrize(
        "admin_auth",
        [
            _admin_auth(is_enterprise_install=False),
            _admin_auth(enterprise_id=None),
        ],
    )
    def test_a_workspace_install_fails(self, admin_auth: SlackAuthTestResponse) -> None:
        gateway = _org_gateway(admin_auth)

        with pytest.raises(InsufficientPermissionsError, match="org-wide install"):
            _run(_AUTH_CHECK_ID, _context(gateway))

    def test_a_workspace_off_grid_fails_and_names_enterprise_grid(self) -> None:
        gateway = _org_gateway(
            _admin_auth(enterprise_id=None, is_enterprise_install=False)
        )
        gateway.check_auth.return_value = auth_response(enterprise_id=None)

        with pytest.raises(ConnectorValidationError, match="Enterprise Grid"):
            _run(_AUTH_CHECK_ID, _context(gateway))

    def test_tokens_from_different_orgs_fail(self) -> None:
        gateway = _org_gateway(bot_enterprise_id="E2")

        with pytest.raises(CredentialInvalidError, match="E2"):
            _run(_AUTH_CHECK_ID, _context(gateway))

    def test_missing_scopes_are_named(self) -> None:
        gateway = _org_gateway(_admin_auth(granted_scopes=["admin.conversations:read"]))

        with pytest.raises(
            InsufficientPermissionsError, match="admin.conversations:write"
        ) as raised:
            _run(_AUTH_CHECK_ID, _context(gateway))
        assert "admin.conversations:read`" not in str(raised.value)

    def test_no_scope_header_is_partial(self) -> None:
        gateway = _org_gateway(_admin_auth(granted_scopes=None))

        output = _run(_AUTH_CHECK_ID, _context(gateway))

        assert output is not None
        assert output.partial
        assert output.description is not None
        assert "Org Admin token" in output.description
        assert "bot token" not in output.description

    def test_passes(self) -> None:
        output = _run(_AUTH_CHECK_ID, _context(_org_gateway()))

        assert output is not None
        assert output.summary == "Signed in as Org Admin @org-admin"

    @pytest.mark.parametrize("scope", ["groups:read", "groups:history"])
    def test_a_bot_without_a_private_channel_scope_fails(self, scope: str) -> None:
        """Onyx adds the bot to private channels, so the bot must read them.
        The private listing check is optional, so this required check checks
        the scopes."""
        gateway = _org_gateway()
        gateway.check_auth.return_value = auth_response(
            enterprise_id="E1",
            granted_scopes=[s for s in ALL_INDEXING_SCOPES if s != scope],
        )

        with pytest.raises(InsufficientPermissionsError, match=scope):
            _run(_AUTH_CHECK_ID, _context(gateway))

    def test_no_bot_scope_header_is_partial(self) -> None:
        gateway = _org_gateway()
        gateway.check_auth.return_value = auth_response(enterprise_id="E1")

        output = _run(_AUTH_CHECK_ID, _context(gateway))

        assert output is not None
        assert output.partial
        assert output.description is not None
        assert "bot token" in output.description
        assert "Org Admin token" not in output.description

    @pytest.mark.parametrize("header_missing_for", ["org_admin", "bot"])
    def test_a_missing_scope_header_keeps_the_access_advisory(
        self, header_missing_for: str
    ) -> None:
        """Slack not reporting the scopes makes the sign-in partial, and the
        warning that every user can read the private messages stays. The
        search after it still runs."""
        gateway = _org_gateway(
            _admin_auth(granted_scopes=None)
            if header_missing_for == "org_admin"
            else None
        )
        if header_missing_for == "bot":
            gateway.check_auth.return_value = auth_response(enterprise_id="E1")
        gateway.search_org_private_channels.side_effect = page_side_effect(
            SlackOrgChannelsPage(conversations=[], total_count=0)
        )

        sign_in, search = run_capability_checks(
            [_CHECKS_BY_ID[_AUTH_CHECK_ID], _CHECKS_BY_ID[_LISTING_CHECK_ID]],
            _context(gateway, access_type=AccessType.PUBLIC),
        )

        assert sign_in.status == CapabilityCheckStatus.INCOMPLETE
        assert [advisory.message for advisory in sign_in.advisories] == [
            _PRIVATE_EXPOSURE_ADVISORY
        ]
        assert search.status == CapabilityCheckStatus.PASSED

    @pytest.mark.parametrize(
        ("access_type", "warns"),
        [
            (AccessType.PUBLIC, True),
            (AccessType.PRIVATE, True),
            (AccessType.SYNC, False),
            (AccessType.SYNC_RESTRICTED, False),
            # Before the admin picks a document access.
            (None, False),
        ],
    )
    def test_warns_when_access_does_not_follow_channel_membership(
        self, access_type: AccessType | None, warns: bool
    ) -> None:
        output = _run(_AUTH_CHECK_ID, _context(_org_gateway(), access_type=access_type))

        assert output is not None
        assert bool(output.advisories) is warns

    def test_warns_also_when_the_search_fails(self) -> None:
        """Indexing uses a token that signs in to add the bot, also after a
        search that failed during setup."""
        gateway = _org_gateway()
        gateway.search_org_private_channels.side_effect = slack_error("internal_error")

        sign_in, search = run_capability_checks(
            [_CHECKS_BY_ID[_AUTH_CHECK_ID], _CHECKS_BY_ID[_LISTING_CHECK_ID]],
            _context(gateway, access_type=AccessType.PUBLIC),
        )

        gateway.search_org_private_channels.assert_called()
        assert search.status == CapabilityCheckStatus.INCOMPLETE
        assert search.error_type == UnexpectedValidationError.__name__
        assert [advisory.message for advisory in sign_in.advisories] == [
            _PRIVATE_EXPOSURE_ADVISORY
        ]

    def test_does_not_warn_for_a_bot_only_credential(self) -> None:
        context = _context(
            autospec_gateway(),
            credential_json={"slack_bot_token": "xoxb-t"},
            access_type=AccessType.PUBLIC,
        )

        results = run_capability_checks(
            [_CHECKS_BY_ID[_AUTH_CHECK_ID], _CHECKS_BY_ID[_LISTING_CHECK_ID]], context
        )

        assert all(not result.advisories for result in results)


class TestSearchPrivateChannels:
    def test_an_admin_who_cannot_manage_private_channels_fails(self) -> None:
        gateway = _org_gateway()
        gateway.search_org_private_channels.side_effect = slack_error("not_allowed")

        with pytest.raises(InsufficientPermissionsError, match="Primary Owner"):
            _run(_LISTING_CHECK_ID, _context(gateway))

    @pytest.mark.parametrize("error", ["not_an_admin", "user_must_be_admin"])
    def test_a_token_user_who_is_not_an_admin_fails(self, error: str) -> None:
        gateway = _org_gateway()
        gateway.search_org_private_channels.side_effect = slack_error(error)

        with pytest.raises(InsufficientPermissionsError, match="not an Org Admin"):
            _run(_LISTING_CHECK_ID, _context(gateway))

    def test_a_missing_scope_fails(self) -> None:
        gateway = _org_gateway()
        gateway.search_org_private_channels.side_effect = slack_error(
            "missing_scope", needed="admin.conversations:read"
        )

        with pytest.raises(InsufficientPermissionsError, match="search channels"):
            _run(_LISTING_CHECK_ID, _context(gateway))

    def test_counts_the_private_channels(self) -> None:
        gateway = _org_gateway()
        gateway.search_org_private_channels.side_effect = page_side_effect(
            SlackOrgChannelsPage(conversations=[{"id": "G1"}], total_count=42)
        )

        output = _run(_LISTING_CHECK_ID, _context(gateway))

        assert output is not None
        assert output.summary == "42 private channels found"
        gateway.search_org_private_channels.assert_called_once_with(
            team_ids=["T1"], limit=1
        )

    def test_a_bot_in_no_workspace_has_nothing_to_search(self) -> None:
        gateway = _org_gateway()
        gateway.list_teams.side_effect = page_side_effect(SlackTeamsPage(teams=[]))

        with pytest.raises(NothingToCheckError, match="no workspace"):
            _run(_LISTING_CHECK_ID, _context(gateway))
        gateway.search_org_private_channels.assert_not_called()


class TestChannelChecksWithOrgAdmin:
    """Indexing adds the bot to the org's private channels, so the channel
    checks count them as channels the bot can index."""

    @staticmethod
    def _gateway() -> MagicMock:
        gateway = _org_gateway()
        gateway.list_channels.side_effect = page_side_effect(
            SlackChannelsPage(channels=[{"id": "C1", "name": "general"}])
        )
        gateway.search_org_private_channels.side_effect = page_side_effect(
            SlackOrgChannelsPage(conversations=[{"id": "G2", "name": "secret"}])
        )
        return gateway

    def test_a_configured_private_channel_is_visible(self) -> None:
        context = _context(
            self._gateway(), connector_specific_config={"channels": ["secret"]}
        )

        output = _run("slack_configured_channels_visible", context)

        assert output is not None
        assert output.summary == "All 1 selected channel found"

    def test_private_channels_are_channel_options(self) -> None:
        gateway = self._gateway()

        output = _run("slack_readable_channel_listing", _context(gateway))

        gateway.search_org_private_channels.assert_called_once_with(team_ids=["T1"])
        assert output is not None
        (finding,) = output.findings
        assert isinstance(finding, OptionsFinding)
        assert [(o.value, o.detail) for o in finding.options] == [
            ("G2", "Private"),
            ("C1", "Acme"),
        ]
        assert output.advisories == []

    def test_public_channels_do_not_push_the_private_channels_out(self) -> None:
        gateway = self._gateway()
        gateway.list_channels.side_effect = page_side_effect(
            SlackChannelsPage(
                channels=[
                    {"id": f"C{i}", "name": f"public-{i}"}
                    for i in range(MAX_FINDING_OPTIONS + 5)
                ]
            )
        )

        output = _run("slack_readable_channel_listing", _context(gateway))

        assert output is not None
        (finding,) = output.findings
        assert isinstance(finding, OptionsFinding)
        assert finding.truncated
        assert "G2" in [o.value for o in finding.options]

    def test_an_admin_token_from_another_org_adds_no_private_channel(self) -> None:
        gateway = self._gateway()
        gateway.check_org_admin_auth.return_value = _admin_auth(enterprise_id="E2")

        output = _run("slack_readable_channel_listing", _context(gateway))

        gateway.search_org_private_channels.assert_not_called()
        assert output is not None
        (finding,) = output.findings
        assert isinstance(finding, OptionsFinding)
        assert [o.value for o in finding.options] == ["C1"]

    def test_selected_channels_that_the_bot_lists_need_no_search(self) -> None:
        gateway = self._gateway()
        context = _context(gateway, connector_specific_config={"channels": ["general"]})

        output = _run("slack_configured_channels_visible", context)

        gateway.search_org_private_channels.assert_not_called()
        assert output is not None
        assert output.summary == "All 1 selected channel found"

    def test_the_search_stops_when_it_finds_every_missing_channel(self) -> None:
        gateway = self._gateway()
        first = SlackOrgChannelsPage(
            conversations=[{"id": "G2", "name": "secret"}], next_cursor="next"
        )
        consumed: list[SlackOrgChannelsPage] = []
        gateway.search_org_private_channels.side_effect = tracked_pages(
            [first, SlackOrgChannelsPage(conversations=[{"id": "G3", "name": "b"}])],
            consumed,
        )
        context = _context(
            gateway, connector_specific_config={"channels": ["general", "secret"]}
        )

        output = _run("slack_configured_channels_visible", context)

        assert output is not None
        assert output.summary == "All 2 selected channels found"
        assert consumed == [first]

    @staticmethod
    def _search_fails_after_first_page(
        gateway: MagicMock, error: Callable[[], Exception]
    ) -> None:
        def pages(**kwargs: Any) -> Iterator[SlackOrgChannelsPage]:
            del kwargs
            yield SlackOrgChannelsPage(
                conversations=[{"id": "G2", "name": "secret"}], next_cursor="next"
            )
            raise error()

        gateway.search_org_private_channels.side_effect = pages

    @pytest.mark.parametrize("error", _SEARCH_ERRORS)
    def test_a_search_error_leaves_only_the_missing_channels_unverified(
        self, error: Callable[[], Exception]
    ) -> None:
        """The search finds ``secret`` on its first page and fails on the
        next one, so only ``later`` is not verified."""
        gateway = self._gateway()
        self._search_fails_after_first_page(gateway, error)
        context = _context(
            gateway, connector_specific_config={"channels": ["secret", "later"]}
        )

        with pytest.raises(InconclusiveValidationError) as raised:
            _run("slack_configured_channels_visible", context)
        # The Org Admin rows read only the first search page and can pass, so
        # this row names the error itself.
        assert raised.value.description is not None
        assert f"(`{_slug(error())}`)" in raised.value.description
        assert raised.value.description.endswith(
            "Not verified: later. Re-run the checks."
        )

    @pytest.mark.parametrize("error", _SEARCH_ERRORS)
    def test_a_failed_search_keeps_the_public_channels(
        self, error: Callable[[], Exception]
    ) -> None:
        gateway = self._gateway()
        gateway.search_org_private_channels.side_effect = error()

        output = _run("slack_readable_channel_listing", _context(gateway))

        assert output is not None
        (finding,) = output.findings
        assert isinstance(finding, OptionsFinding)
        assert [o.value for o in finding.options] == ["C1"]
        (advisory,) = output.advisories
        assert f"(`{_slug(error())}`)" in advisory.message

    @staticmethod
    def _bot_sign_in_fails_in_the_search(gateway: MagicMock, error: str) -> None:
        """The bot sign-in passes, then fails when the search reads it again.
        The check helper raises that failure as a validation error."""
        bot_auth = gateway.check_auth.return_value

        def check_auth(fast: bool = False) -> SlackAuthTestResponse:  # noqa: ARG001
            if gateway.check_org_admin_auth.called:
                raise slack_error(error)
            return bot_auth

        gateway.check_auth.side_effect = check_auth

    @pytest.mark.parametrize("error", ["ratelimited", "internal_error"])
    def test_a_failed_bot_sign_in_in_the_search_leaves_the_channels_unverified(
        self, error: str
    ) -> None:
        gateway = self._gateway()
        self._bot_sign_in_fails_in_the_search(gateway, error)
        context = _context(
            gateway, connector_specific_config={"channels": ["general", "secret"]}
        )

        with pytest.raises(InconclusiveValidationError) as raised:
            _run("slack_configured_channels_visible", context)
        assert raised.value.description is not None
        assert f"(`{error}`)" in raised.value.description
        assert raised.value.description.endswith(
            "Not verified: secret. Re-run the checks."
        )

    @pytest.mark.parametrize("error", ["ratelimited", "internal_error"])
    def test_a_failed_bot_sign_in_in_the_search_keeps_the_public_channels(
        self, error: str
    ) -> None:
        gateway = self._gateway()
        self._bot_sign_in_fails_in_the_search(gateway, error)

        output = _run("slack_readable_channel_listing", _context(gateway))

        assert output is not None
        (finding,) = output.findings
        assert isinstance(finding, OptionsFinding)
        assert [o.value for o in finding.options] == ["C1"]
        (advisory,) = output.advisories
        assert f"(`{error}`)" in advisory.message

    @pytest.mark.parametrize("error", _SEARCH_ERRORS)
    def test_a_search_that_stops_part_way_says_the_list_can_miss_channels(
        self, error: Callable[[], Exception]
    ) -> None:
        """The channels found before the error stay as options, and the row
        says that the search did not finish."""
        gateway = self._gateway()
        self._search_fails_after_first_page(gateway, error)

        output = _run("slack_readable_channel_listing", _context(gateway))

        assert output is not None
        (finding,) = output.findings
        assert isinstance(finding, OptionsFinding)
        assert [o.value for o in finding.options] == ["G2", "C1"]
        (advisory,) = output.advisories
        assert "can miss private channels" in advisory.message

    def test_an_unreachable_admin_sign_in_keeps_the_public_channels(self) -> None:
        gateway = self._gateway()
        gateway.check_org_admin_auth.side_effect = URLError("connection refused")

        output = _run("slack_readable_channel_listing", _context(gateway))

        assert output is not None
        (finding,) = output.findings
        assert isinstance(finding, OptionsFinding)
        assert [o.value for o in finding.options] == ["C1"]


class TestPrivateHistoryWithOrgAdmin:
    """Indexing adds the bot to private channels and then reads them. With no
    private channel to read, the check reads the bot's scopes."""

    _CHECK_ID = "slack_private_message_history_read"

    @staticmethod
    def _gateway(granted_scopes: list[str] | None) -> MagicMock:
        gateway = _org_gateway()
        gateway.check_auth.return_value = auth_response(
            enterprise_id="E1", granted_scopes=granted_scopes
        )
        gateway.list_channels.side_effect = page_side_effect(
            SlackChannelsPage(channels=[])
        )
        return gateway

    def test_a_bot_without_groups_history_fails(self) -> None:
        context = _context(self._gateway(["groups:read"]))

        with pytest.raises(InsufficientPermissionsError, match="groups:history"):
            _run(self._CHECK_ID, context)

    def test_a_bot_with_groups_history_passes_with_a_caveat(self) -> None:
        context = _context(self._gateway(["groups:read", "groups:history"]))

        output = _run(self._CHECK_ID, context)

        assert output is not None
        assert output.summary == "Has the groups:history scope"
        assert len(output.advisories) == 1

    def test_no_scope_header_is_inconclusive(self) -> None:
        context = _context(self._gateway(None))

        with pytest.raises(InconclusiveValidationError, match="groups:history"):
            _run(self._CHECK_ID, context)

    def test_a_bot_token_credential_has_nothing_to_check(self) -> None:
        context = _context(
            self._gateway(["groups:read"]),
            credential_json={"slack_bot_token": "xoxb-test-token"},
        )

        with pytest.raises(NothingToCheckError):
            _run(self._CHECK_ID, context)
