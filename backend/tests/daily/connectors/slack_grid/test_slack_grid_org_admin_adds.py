"""Checks that an Org Admin token makes Onyx add the bot to a private channel
that nobody invited it to, and that without the token Onyx does not read
that channel.

These tests change Slack: Onyx adds the bot, and the test makes the bot leave
again so that the next run starts the same way. Two runs at the same time
would see each other's adds, so CI runs this file on the daily schedule
only, never on pull requests.
"""

import time
from dataclasses import dataclass

import pytest
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from tests.daily.connectors.slack_grid.conftest import (
    GRID_SECRETS,
    GRID_TEST_2_TEAM_ID,
    GRID_TEST_TEAM_ID,
    ORG_INSTALL,
    ORG_INSTALL_WITH_ORG_ADMIN,
    WORKSPACE_INSTALL,
    WORKSPACE_INSTALL_WITH_ORG_ADMIN,
    GridSetup,
    SlackFacts,
    build_connector,
)
from tests.daily.connectors.utils import load_all_from_connector
from tests.utils.secret_names import TestSecret

pytestmark = [
    pytest.mark.usefixtures("enable_ee"),
    pytest.mark.secrets(*GRID_SECRETS),
]


@dataclass(frozen=True)
class _AddCase:
    without_org_admin: GridSetup
    with_org_admin: GridSetup
    team_id: str
    channel_name: str


_CASES = [
    pytest.param(
        _AddCase(
            without_org_admin=ORG_INSTALL,
            with_org_admin=ORG_INSTALL_WITH_ORG_ADMIN,
            team_id=GRID_TEST_2_TEAM_ID,
            channel_name="super-secret",
        ),
        id="org_install",
    ),
    pytest.param(
        _AddCase(
            without_org_admin=WORKSPACE_INSTALL,
            with_org_admin=WORKSPACE_INSTALL_WITH_ORG_ADMIN,
            team_id=GRID_TEST_TEAM_ID,
            channel_name="grid-test-uninvited",
        ),
        id="workspace_install",
    ),
]


def _org_admin_channel_id(admin: WebClient, team_id: str, name: str) -> str:
    """Finds the channel with the Org Admin token: the bot cannot see it."""
    response = admin.api_call(
        "admin.conversations.search",
        params={
            "team_ids": team_id,
            "search_channel_types": "private_exclude_archived",
            "query": name,
            "limit": 20,
        },
    )
    for conversation in response["conversations"]:
        if conversation["name"] == name:
            return conversation["id"]
    raise AssertionError(f"Workspace {team_id} has no private #{name}.")


def _leave(bot: WebClient, channel_id: str) -> None:
    try:
        bot.conversations_leave(channel=channel_id)
    except SlackApiError as e:
        # The bot is not in the channel, so it cannot see it.
        if e.response["error"] not in ("channel_not_found", "not_in_channel"):
            raise


@pytest.mark.parametrize("case", _CASES)
def test_org_admin_adds_the_bot_to_an_uninvited_private_channel(
    case: _AddCase, test_secrets: dict[TestSecret, str]
) -> None:
    channel_regex = f"^{case.channel_name}$"
    bot = WebClient(token=test_secrets[case.with_org_admin.bot_secret])
    admin = WebClient(token=test_secrets[TestSecret.SLACK_GRID_ORG_ADMIN_TOKEN])
    channel_id = _org_admin_channel_id(admin, case.team_id, case.channel_name)

    # A run that failed before its cleanup leaves the bot in the channel.
    _leave(bot, channel_id)

    try:
        without_admin = load_all_from_connector(
            connector=build_connector(
                case.without_org_admin, test_secrets, channel_regex
            ),
            start=0.0,
            end=time.time(),
            include_permissions=True,
        )
        assert without_admin.documents == []

        with_admin = load_all_from_connector(
            connector=build_connector(case.with_org_admin, test_secrets, channel_regex),
            start=0.0,
            end=time.time(),
            include_permissions=True,
        )
        assert not with_admin.failures
        assert with_admin.documents
        assert bot.conversations_info(channel=channel_id)["channel"]["is_member"]
        expected_emails = SlackFacts(
            test_secrets[case.with_org_admin.bot_secret]
        ).member_emails(channel_id)
        for document in with_admin.documents:
            assert document.id.startswith(f"{channel_id}__"), document.id
            assert document.external_access is not None
            assert document.external_access.is_public is False
            assert document.external_access.external_user_emails == expected_emails
    finally:
        _leave(bot, channel_id)
