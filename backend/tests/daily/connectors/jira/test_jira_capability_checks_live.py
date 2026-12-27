"""Runs the Jira capability checks against the live Cloud test site, with the
classic and the scoped API token. Read only."""

from typing import Any

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CapabilityCheckResult,
    CapabilityCheckStatus,
    CapabilityVerdict,
    CheckNotRunReason,
    CredentialCapability,
    compute_capability_verdicts,
)
from onyx.connectors.capability_checks.runner import run_capability_checks
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.jira.capability_checks import (
    build_jira_doc_permission_sync_checks,
    build_jira_group_sync_checks,
    build_jira_indexing_checks,
)
from onyx.connectors.jira.source_operations import JiraSourceOperations
from onyx.db.enums import AccessType
from tests.daily.connectors.jira.issue_grant_fixture import (
    PROJECT_KEY as ISSUE_GRANT_PROJECT_KEY,
)
from tests.utils.secret_names import TestSecret

pytestmark = pytest.mark.secrets(
    TestSecret.JIRA_USER_EMAIL,
    TestSecret.JIRA_API_TOKEN,
    TestSecret.JIRA_API_TOKEN_SCOPED,
)

_SITE = "https://danswerai.atlassian.net"
_PROJECT = "AS"


def _form(scoped_token: bool, **scope: Any) -> dict[str, Any]:
    """The config the create form sends, with "" for empty tab fields."""
    return {
        "jira_base_url": _SITE,
        "scoped_token": scoped_token,
        "project_key": "",
        "jql_query": "",
        **scope,
    }


def _credential(
    test_secrets: dict[TestSecret, str], scoped_token: bool
) -> dict[str, Any]:
    secret: TestSecret = (
        TestSecret.JIRA_API_TOKEN_SCOPED if scoped_token else TestSecret.JIRA_API_TOKEN
    )
    return {
        "jira_user_email": test_secrets[TestSecret.JIRA_USER_EMAIL],
        "jira_api_token": test_secrets[secret].strip(),
    }


def _results(
    credential_json: dict[str, Any],
    config: dict[str, Any],
    perm_sync: bool = False,
) -> dict[str, CapabilityCheckResult]:
    context: CapabilityCheckContext = CapabilityCheckContext(
        source=DocumentSource.JIRA,
        credential_json=credential_json,
        connector_specific_config=config,
        access_type=AccessType.SYNC if perm_sync else None,
        source_operations=JiraSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.JIRA.value, credential_json
            ),
            connector_specific_config=config,
        ),
    )
    checks: list[CapabilityCheck] = (
        build_jira_doc_permission_sync_checks() + build_jira_group_sync_checks()
        if perm_sync
        else build_jira_indexing_checks()
    )
    results: list[CapabilityCheckResult] = run_capability_checks(checks, context)
    return {result.check_id: result for result in results}


@pytest.mark.parametrize("scoped_token", [False, True], ids=["classic", "scoped"])
@pytest.mark.parametrize(
    "scope,mode_check_id",
    [
        ({"project_key": _PROJECT}, "jira_configured_project"),
        ({"jql_query": f'project = "{_PROJECT}"'}, "jira_jql_query"),
        ({}, None),
    ],
    ids=["project", "jql", "everything"],
)
def test_indexing_checks_pass_on_the_test_site(
    test_secrets: dict[TestSecret, str],
    scoped_token: bool,
    scope: dict[str, Any],
    mode_check_id: str | None,
) -> None:
    by_id: dict[str, CapabilityCheckResult] = _results(
        _credential(test_secrets, scoped_token), _form(scoped_token, **scope)
    )

    failures: dict[str, str] = {
        check_id: result.message
        for check_id, result in by_id.items()
        if result.applicable and result.status != CapabilityCheckStatus.PASSED
    }
    assert not failures, failures
    if mode_check_id is not None:
        assert by_id[mode_check_id].status == CapabilityCheckStatus.PASSED
    auth_check_id = "jira_scoped_token_auth" if scoped_token else "jira_auth"
    assert by_id[auth_check_id].status == CapabilityCheckStatus.PASSED
    verdicts: dict[CredentialCapability, CapabilityVerdict] = (
        compute_capability_verdicts(
            {CredentialCapability.INDEXING}, list(by_id.values())
        )
    )
    assert verdicts[CredentialCapability.INDEXING] == CapabilityVerdict.PASSED


# No issue in the project is older than the site.
_EMPTY_JQL = f'project = "{_PROJECT}" AND created < "1990-01-01"'


def test_jql_check_fails_when_the_jql_matches_nothing(
    test_secrets: dict[TestSecret, str],
) -> None:
    credential_json: dict[str, Any] = _credential(test_secrets, False)
    config: dict[str, Any] = _form(False, jql_query=_EMPTY_JQL)
    by_id: dict[str, CapabilityCheckResult] = {
        **_results(credential_json, config),
        **_results(credential_json, config, perm_sync=True),
    }

    jql: CapabilityCheckResult = by_id["jira_jql_query"]
    assert jql.status == CapabilityCheckStatus.FAILED, jql
    assert jql.summary == "Query matches no issues", jql
    # The failed scope stops the issue read on the same run.
    issue_read: CapabilityCheckResult = by_id["jira_issue_read"]
    assert issue_read.status == CapabilityCheckStatus.SKIPPED, issue_read
    assert issue_read.blocked_by == "jira_jql_query", issue_read
    scheme_read: CapabilityCheckResult = by_id["jira_permission_scheme_read"]
    assert scheme_read.status == CapabilityCheckStatus.SKIPPED, scheme_read
    assert "matched no issue" in scheme_read.message, scheme_read


@pytest.mark.parametrize(
    "credential_override,scope,check_id,message",
    [
        (
            {"jira_api_token": "not-a-real-token"},
            {"project_key": _PROJECT},
            "jira_auth",
            "HTTP 401",
        ),
        (
            {"jira_user_email": None},
            {"project_key": _PROJECT},
            "jira_auth",
            "has no email",
        ),
        ({}, {"project_key": "NOPE"}, "jira_configured_project", "`NOPE`"),
        (
            {},
            {"project_key": "DailyConnectorTestProject"},
            "jira_configured_project",
            "Did you mean the key `AS`?",
        ),
        ({}, {"jql_query": "project = AS"}, "jira_jql_query", "reserved JQL word"),
        ({}, {"jql_query": "project = ("}, "jira_jql_query", "HTTP 400"),
    ],
    ids=[
        "bad-token",
        "no-email-on-cloud",
        "unknown-project",
        "project-name-not-key",
        "reserved-word",
        "bad-syntax",
    ],
)
def test_invalid_configs_fail(
    test_secrets: dict[TestSecret, str],
    credential_override: dict[str, Any],
    scope: dict[str, Any],
    check_id: str,
    message: str,
) -> None:
    credential_json: dict[str, Any] = {
        key: value
        for key, value in {
            **_credential(test_secrets, False),
            **credential_override,
        }.items()
        if value is not None
    }

    by_id: dict[str, CapabilityCheckResult] = _results(
        credential_json, _form(False, **scope)
    )

    result: CapabilityCheckResult = by_id[check_id]
    assert result.status == CapabilityCheckStatus.FAILED, result
    assert message in result.message, result.message


def test_scoped_sign_in_fails_for_a_bad_token(
    test_secrets: dict[TestSecret, str],
) -> None:
    credential_json: dict[str, Any] = {
        **_credential(test_secrets, True),
        "jira_api_token": "not-a-real-token",
    }

    by_id: dict[str, CapabilityCheckResult] = _results(
        credential_json, _form(True, project_key=_PROJECT)
    )

    result: CapabilityCheckResult = by_id["jira_scoped_token_auth"]
    assert result.status == CapabilityCheckStatus.FAILED, result


# The project `AS` is open to all users: these checks find no role or user to
# read, so they skip with nothing in scope.
_NOTHING_IN_SCOPE_CHECK_IDS: frozenset[str] = frozenset(
    {"jira_project_roles_read", "jira_permission_user_emails"}
)


def _skipped_for_nothing_in_scope(
    result: CapabilityCheckResult, by_id: dict[str, CapabilityCheckResult]
) -> bool:
    """True for a skip with nothing in scope, or a skip that such a skip caused."""
    if result.status != CapabilityCheckStatus.SKIPPED:
        return False
    if result.not_run_reason == CheckNotRunReason.NOTHING_IN_SCOPE:
        return True
    return (
        result.not_run_reason == CheckNotRunReason.DEPENDENCY_SKIPPED
        and result.blocked_by is not None
        and _skipped_for_nothing_in_scope(by_id[result.blocked_by], by_id)
    )


def test_perm_sync_checks_pass_with_the_classic_token(
    test_secrets: dict[TestSecret, str],
) -> None:
    """The test account is a Jira admin, so every permission-sync and
    group-sync check passes, except the checks that find nothing in scope on
    the open project."""
    by_id = _results(
        _credential(test_secrets, False),
        _form(False, project_key=_PROJECT),
        perm_sync=True,
    )

    not_passed: dict[str, CapabilityCheckResult] = {
        check_id: result
        for check_id, result in by_id.items()
        if result.status != CapabilityCheckStatus.PASSED
    }
    unexpected: dict[str, str] = {
        check_id: f"{result.status}: {result.message}"
        for check_id, result in not_passed.items()
        if check_id not in _NOTHING_IN_SCOPE_CHECK_IDS
        or not _skipped_for_nothing_in_scope(result, by_id)
    }
    assert not unexpected, unexpected
    capabilities: set[CredentialCapability] = {
        CredentialCapability.DOC_PERMISSION_SYNC,
        CredentialCapability.EXTERNAL_GROUP_SYNC,
    }
    verdicts = compute_capability_verdicts(capabilities, list(by_id.values()))
    for capability in capabilities:
        expected: CapabilityVerdict = (
            CapabilityVerdict.SKIPPED
            if any(
                result.capability == capability
                and result.required
                and result.applicable
                for result in not_passed.values()
            )
            else CapabilityVerdict.PASSED
        )
        assert verdicts[capability] == expected, (capability, verdicts[capability])


def test_ci_scoped_token_cannot_read_group_members(
    test_secrets: dict[TestSecret, str],
) -> None:
    """The CI scoped token reads permission schemes and project roles but lacks
    a scope that ``group/member`` needs (HTTP 401: scope does not match), so
    group sync cannot work with it."""
    by_id = _results(
        _credential(test_secrets, True),
        _form(True, project_key=_PROJECT),
        perm_sync=True,
    )

    assert by_id["jira_permission_scheme_read"].status == CapabilityCheckStatus.PASSED
    membership = by_id["jira_group_membership"]
    assert membership.status == CapabilityCheckStatus.FAILED, membership
    assert "read:jira-user" in membership.message


def test_issue_field_grants_map_to_users(
    test_secrets: dict[TestSecret, str],
) -> None:
    """The OIG project grants Browse Projects through Reporter, Assignee and
    picker fields (see ``issue_grant_fixture.py``). Onyx maps them per issue."""
    by_id = _results(
        _credential(test_secrets, False),
        _form(False, project_key=ISSUE_GRANT_PROJECT_KEY),
        perm_sync=True,
    )

    result = by_id["jira_project_access_mappable"]
    assert result.status == CapabilityCheckStatus.PASSED, result.message
    # Jira also adds its own project-role grants to a new scheme.
    assert result.summary is not None
    assert result.summary.endswith("(4 per issue)")
