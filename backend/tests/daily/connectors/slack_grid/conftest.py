"""Shared setup for the Slack Enterprise Grid tests.

The test org ("Onyx AI") has two workspaces and two apps:

- OnyxGridTest is installed to the workspace "Grid Test" only.
- OnyxGridOrgTest is installed to the whole org and deployed to both
  workspaces. Its Org Admin user token holds the admin.conversations scopes.

Fixture channels:

- ``#grid-test-public``: one in each workspace. Both bots are members.
- ``#grid-test-private`` (Grid Test): both bots are members.
- ``#grid-test-shared``: a public channel shared into both workspaces. Both
  bots are members.
- ``#grid-test-uninvited`` (Grid Test) and ``#super-secret`` (Grid Test 2):
  private channels that no bot is in. Only the daily Org Admin add tests use
  them.

The bots are already members of every channel that the read-only tests read,
so those tests change nothing in Slack.
"""

from dataclasses import dataclass
from typing import Any

import pytest
from slack_sdk import WebClient
from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler

from onyx.access.models import ExternalAccess
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.slack.connector import SlackConnector
from onyx.connectors.slack.source_operations import (
    SLACK_ADMIN_TOKEN_KEY,
    SLACK_AUTH_METHOD_KEY,
    SLACK_BOT_TOKEN_KEY,
    SlackAuthMethod,
)
from tests.utils.secret_names import TestSecret

GRID_TEST_TEAM_ID = "T0CVD3DFE3E"
GRID_TEST_2_TEAM_ID = "T0CV99QSQTC"

PUBLIC_CHANNEL = "grid-test-public"
PRIVATE_CHANNEL = "grid-test-private"
SHARED_CHANNEL = "grid-test-shared"
# Matches only the channels that both bots are already in.
READ_ONLY_CHANNEL_REGEX = f"^({PUBLIC_CHANNEL}|{PRIVATE_CHANNEL}|{SHARED_CHANNEL})$"

GRID_SECRETS = (
    TestSecret.SLACK_GRID_WORKSPACE_BOT_TOKEN,
    TestSecret.SLACK_GRID_ORG_BOT_TOKEN,
    TestSecret.SLACK_GRID_ORG_ADMIN_TOKEN,
)


@dataclass(frozen=True)
class GridSetup:
    """One way to connect Onyx to the Grid org."""

    name: str
    bot_secret: TestSecret
    with_org_admin: bool
    # The workspaces that the bot is deployed to.
    bot_team_ids: frozenset[str]

    def credential_json(self, test_secrets: dict[TestSecret, str]) -> dict[str, Any]:
        credential: dict[str, Any] = {
            SLACK_BOT_TOKEN_KEY: test_secrets[self.bot_secret],
            SLACK_AUTH_METHOD_KEY: SlackAuthMethod.BOT_TOKEN.value,
        }
        if self.with_org_admin:
            credential[SLACK_AUTH_METHOD_KEY] = SlackAuthMethod.ORG_ADMIN.value
            credential[SLACK_ADMIN_TOKEN_KEY] = test_secrets[
                TestSecret.SLACK_GRID_ORG_ADMIN_TOKEN
            ]
        return credential


WORKSPACE_INSTALL = GridSetup(
    name="workspace_install",
    bot_secret=TestSecret.SLACK_GRID_WORKSPACE_BOT_TOKEN,
    with_org_admin=False,
    bot_team_ids=frozenset({GRID_TEST_TEAM_ID}),
)
ORG_INSTALL = GridSetup(
    name="org_install",
    bot_secret=TestSecret.SLACK_GRID_ORG_BOT_TOKEN,
    with_org_admin=False,
    bot_team_ids=frozenset({GRID_TEST_TEAM_ID, GRID_TEST_2_TEAM_ID}),
)
ORG_INSTALL_WITH_ORG_ADMIN = GridSetup(
    name="org_install_with_org_admin",
    bot_secret=TestSecret.SLACK_GRID_ORG_BOT_TOKEN,
    with_org_admin=True,
    bot_team_ids=frozenset({GRID_TEST_TEAM_ID, GRID_TEST_2_TEAM_ID}),
)
WORKSPACE_INSTALL_WITH_ORG_ADMIN = GridSetup(
    name="workspace_install_with_org_admin",
    bot_secret=TestSecret.SLACK_GRID_WORKSPACE_BOT_TOKEN,
    with_org_admin=True,
    bot_team_ids=frozenset({GRID_TEST_TEAM_ID}),
)
ALL_SETUPS = (
    WORKSPACE_INSTALL,
    ORG_INSTALL,
    ORG_INSTALL_WITH_ORG_ADMIN,
    WORKSPACE_INSTALL_WITH_ORG_ADMIN,
)


def build_connector(
    setup: GridSetup, test_secrets: dict[TestSecret, str], channel_regex: str
) -> SlackConnector:
    connector = SlackConnector(
        channels=[channel_regex],
        channel_regex_enabled=True,
        use_redis=False,
    )
    connector.set_credentials_provider(
        OnyxStaticCredentialsProvider(
            None, "slack", setup.credential_json(test_secrets)
        )
    )
    return connector


class SlackFacts:
    """What Slack itself says about the fixtures, read with ``slack_sdk``
    and not with Onyx code. The tests compare Onyx's results with it."""

    def __init__(self, token: str) -> None:
        self.client = WebClient(token=token)
        # Every CI run shares these bots, so wait out Slack's rate limits.
        self.client.retry_handlers.append(RateLimitErrorRetryHandler(max_retry_count=5))
        self._channel_ids: dict[tuple[str, str, bool], str] = {}

    def channel_id(self, team_id: str, name: str, private: bool = False) -> str:
        key = (team_id, name, private)
        if key not in self._channel_ids:
            self._list_channels(team_id, private)
        if key not in self._channel_ids:
            raise AssertionError(f"Workspace {team_id} has no #{name}.")
        return self._channel_ids[key]

    def _list_channels(self, team_id: str, private: bool) -> None:
        cursor: str | None = None
        while True:
            response = self.client.conversations_list(
                team_id=team_id,
                types="private_channel" if private else "public_channel",
                limit=200,
                cursor=cursor,
            )
            for channel in response["channels"]:
                self._channel_ids[(team_id, channel["name"], private)] = channel["id"]
            cursor = response.get("response_metadata", {}).get("next_cursor")
            if not cursor:
                return

    def channel_team_ids(self, channel_id: str) -> set[str]:
        channel = self.client.conversations_info(channel=channel_id)["channel"]
        return set(channel.get("shared_team_ids") or [channel["context_team_id"]])

    def workspace_emails(self, team_id: str) -> set[str]:
        emails: set[str] = set()
        cursor: str | None = None
        while True:
            response = self.client.users_list(team_id=team_id, limit=200, cursor=cursor)
            for user in response["members"]:
                email = user.get("profile", {}).get("email")
                if email:
                    emails.add(email)
            cursor = response.get("response_metadata", {}).get("next_cursor")
            if not cursor:
                return emails

    def member_ids(self, channel_id: str) -> set[str]:
        member_ids: set[str] = set()
        cursor: str | None = None
        while True:
            response = self.client.conversations_members(
                channel=channel_id, limit=200, cursor=cursor
            )
            member_ids.update(response["members"])
            cursor = response.get("response_metadata", {}).get("next_cursor")
            if not cursor:
                return member_ids

    def member_emails(self, channel_id: str) -> set[str]:
        emails: set[str] = set()
        for member_id in self.member_ids(channel_id):
            email = (
                self.client.users_info(user=member_id)["user"]
                .get("profile", {})
                .get("email")
            )
            if email:
                emails.add(email)
        return emails

    def assert_bot_in(self, channel_ids: list[str]) -> None:
        """Fails unless this token's bot is in each channel. Otherwise the
        connector would join a public channel, or the Org Admin token would
        add the bot to a private one, and the test would change Slack."""
        bot_user_id = self.client.auth_test()["user_id"]
        missing = [
            channel_id
            for channel_id in channel_ids
            if bot_user_id not in self.member_ids(channel_id)
        ]
        assert not missing, (
            f"The bot {bot_user_id} is not in the fixture channels {missing}. "
            "Invite it again; see this file's docstring."
        )

    def public_channel_access(
        self, channel_id: str, bot_team_ids: frozenset[str]
    ) -> ExternalAccess:
        """A Grid public channel: the users of the channel's workspaces that
        the bot is deployed to."""
        emails: set[str] = set()
        for team_id in self.channel_team_ids(channel_id) & bot_team_ids:
            emails |= self.workspace_emails(team_id)
        return ExternalAccess(
            external_user_emails=emails,
            external_user_group_ids=set(),
            is_public=False,
        )

    def private_channel_access(self, channel_id: str) -> ExternalAccess:
        return ExternalAccess(
            external_user_emails=self.member_emails(channel_id),
            external_user_group_ids=set(),
            is_public=False,
        )


@pytest.fixture(scope="session")
def slack_facts(test_secrets: dict[TestSecret, str]) -> SlackFacts:
    # The org bot is deployed to both workspaces and is in every read-only
    # fixture channel.
    return SlackFacts(test_secrets[TestSecret.SLACK_GRID_ORG_BOT_TOKEN])
