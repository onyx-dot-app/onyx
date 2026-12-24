"""Connects to the Slack Enterprise Grid test org in each supported setup, and
checks validation, the capability checks, a full index and the permission
sync listing.

Read only: the bots are already in every channel that these tests read, and
the Org Admin setups only sign in and search (no channel matches that the bot
is not in). So runs can overlap, and these tests run when the Slack connector
changes.
"""

import time
from collections import defaultdict

import pytest

from onyx.access.models import ExternalAccess
from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.models import (
    CapabilityCheckContext,
    CapabilityCheckResult,
    CapabilityCheckStatus,
)
from onyx.connectors.capability_checks.runner import run_capability_checks
from onyx.connectors.models import HierarchyNode
from onyx.connectors.slack.capability_checks import (
    build_slack_doc_permission_sync_checks,
    build_slack_indexing_checks,
)
from onyx.db.enums import AccessType
from tests.daily.connectors.slack_grid.conftest import (
    ALL_SETUPS,
    GRID_SECRETS,
    GRID_TEST_TEAM_ID,
    PRIVATE_CHANNEL,
    PUBLIC_CHANNEL,
    READ_ONLY_CHANNEL_REGEX,
    SHARED_CHANNEL,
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

_SETUP_PARAMS = [pytest.param(setup, id=setup.name) for setup in ALL_SETUPS]


def _channel_id(document_id: str) -> str:
    return document_id.split("__", 1)[0]


def _expected_access(
    setup: GridSetup, slack_facts: SlackFacts
) -> dict[str, ExternalAccess]:
    """Channel id to the access of its documents, for every channel that
    the setup reads."""
    public_ids = [
        slack_facts.channel_id(team_id, PUBLIC_CHANNEL)
        for team_id in sorted(setup.bot_team_ids)
    ]
    public_ids.append(slack_facts.channel_id(GRID_TEST_TEAM_ID, SHARED_CHANNEL))
    expected = {
        channel_id: slack_facts.public_channel_access(channel_id, setup.bot_team_ids)
        for channel_id in public_ids
    }
    private_id = slack_facts.channel_id(
        GRID_TEST_TEAM_ID, PRIVATE_CHANNEL, private=True
    )
    expected[private_id] = slack_facts.private_channel_access(private_id)
    return expected


def _assert_bot_in_fixture_channels(
    setup: GridSetup,
    test_secrets: dict[TestSecret, str],
    expected_access: dict[str, ExternalAccess],
) -> None:
    SlackFacts(test_secrets[setup.bot_secret]).assert_bot_in(list(expected_access))


def _assert_access(actual: ExternalAccess | None, expected: ExternalAccess) -> None:
    assert actual is not None
    assert actual.is_public == expected.is_public
    assert actual.external_user_emails == expected.external_user_emails
    assert actual.external_user_group_ids == expected.external_user_group_ids


@pytest.mark.parametrize("setup", _SETUP_PARAMS)
def test_checks_pass(
    setup: GridSetup,
    test_secrets: dict[TestSecret, str],
    slack_facts: SlackFacts,
) -> None:
    _assert_bot_in_fixture_channels(
        setup, test_secrets, _expected_access(setup, slack_facts)
    )
    connector = build_connector(setup, test_secrets, READ_ONLY_CHANNEL_REGEX)
    connector.validate_connector_settings()

    context = CapabilityCheckContext(
        source=DocumentSource.SLACK,
        credential_json=setup.credential_json(test_secrets),
        connector_specific_config={
            "channels": [READ_ONLY_CHANNEL_REGEX],
            "channel_regex_enabled": True,
        },
        access_type=AccessType.SYNC,
        source_operations=connector.slack_client,
    )
    results: list[CapabilityCheckResult] = run_capability_checks(
        build_slack_indexing_checks() + build_slack_doc_permission_sync_checks(),
        context,
    )
    by_id = {result.check_id: result for result in results}

    failures = {
        result.check_id: result.message
        for result in results
        if result.applicable and result.status != CapabilityCheckStatus.PASSED
    }
    assert not failures, failures
    assert by_id["slack_grid_workspace_listing"].status == (
        CapabilityCheckStatus.PASSED
    )
    assert (by_id["slack_grid_workspace_listing"].summary or "").startswith(
        f"{len(setup.bot_team_ids)} workspace"
    )
    org_admin_ids = ("slack_org_admin_token_auth", "slack_org_private_channel_listing")
    for check_id in org_admin_ids:
        if setup.with_org_admin:
            assert by_id[check_id].status == CapabilityCheckStatus.PASSED, check_id
        else:
            assert not by_id[check_id].applicable, check_id


@pytest.mark.parametrize("setup", _SETUP_PARAMS)
def test_index_and_permission_sync_listing(
    setup: GridSetup,
    test_secrets: dict[TestSecret, str],
    slack_facts: SlackFacts,
) -> None:
    expected_access = _expected_access(setup, slack_facts)
    _assert_bot_in_fixture_channels(setup, test_secrets, expected_access)

    output = load_all_from_connector(
        connector=build_connector(setup, test_secrets, READ_ONLY_CHANNEL_REGEX),
        start=0.0,
        end=time.time(),
        include_permissions=True,
    )
    assert not output.failures
    documents_by_channel: dict[str, list[str]] = defaultdict(list)
    for document in output.documents:
        channel_id = _channel_id(document.id)
        assert channel_id in expected_access, document.id
        _assert_access(document.external_access, expected_access[channel_id])
        documents_by_channel[channel_id].append(document.id)
    # Every fixture channel has messages, so each one gives documents.
    assert set(documents_by_channel) == set(expected_access)

    slim_ids: set[str] = set()
    slim_connector = build_connector(setup, test_secrets, READ_ONLY_CHANNEL_REGEX)
    for batch in slim_connector.retrieve_all_slim_docs_perm_sync(
        start=None, end=time.time()
    ):
        for slim in batch:
            if isinstance(slim, HierarchyNode):
                continue
            _assert_access(slim.external_access, expected_access[_channel_id(slim.id)])
            slim_ids.add(slim.id)
    assert slim_ids == {document.id for document in output.documents}
