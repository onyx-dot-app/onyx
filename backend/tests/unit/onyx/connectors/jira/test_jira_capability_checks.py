from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest
import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CapabilityCheckResult,
    CapabilityCheckStatus,
    CheckErrorKind,
)
from onyx.connectors.capability_checks.runner import run_capability_checks
from onyx.connectors.jira.capability_checks import build_jira_indexing_checks
from onyx.connectors.jira.config import JQL_ORDER_BY_ERROR
from onyx.connectors.jira.models import JiraIssueIdPage
from onyx.connectors.jira.source_operations import (
    JiraApiError,
    JiraCloudIdError,
    JiraSourceOperations,
)

_CLOUD_URL = "https://example.atlassian.net"
_DC_URL = "https://jira.example.com"
_CLOUD_CREDENTIAL = {"jira_user_email": "bot@example.com", "jira_api_token": "t"}
_DC_CREDENTIAL = {"jira_api_token": "pat"}
_ISSUE = {"id": "1", "key": "AS-1", "fields": {"summary": "An issue"}}


def _gateway(*, is_cloud: bool) -> MagicMock:
    gateway: MagicMock = create_autospec(JiraSourceOperations, instance=True)
    gateway._is_cloud.return_value = is_cloud
    gateway.list_projects.return_value = [{"key": "AS", "name": "Onyx Support"}]
    gateway.search_issue_ids.return_value = JiraIssueIdPage(
        issue_ids=["1"], next_page_token=None
    )
    gateway.bulk_fetch_issues.return_value = [_ISSUE]
    gateway.search_issues.return_value = [_ISSUE]
    return gateway


def _config(**overrides: Any) -> dict[str, Any]:
    """The config the create form sends, with "" for empty tab fields."""
    return {
        "jira_base_url": _CLOUD_URL,
        "scoped_token": False,
        "project_key": "",
        "jql_query": "",
        **overrides,
    }


def _run(
    check_id: str,
    gateway: MagicMock,
    config: dict[str, Any] | None = None,
    credential_json: dict[str, Any] | None = None,
) -> CapabilityCheckResult:
    checks: list[CapabilityCheck] = [
        check for check in build_jira_indexing_checks() if check.check_id == check_id
    ]
    context: CapabilityCheckContext = CapabilityCheckContext(
        source=DocumentSource.JIRA,
        credential_json=credential_json or _CLOUD_CREDENTIAL,
        connector_specific_config=config if config is not None else _config(),
        source_operations=gateway,
    )
    (result,) = run_capability_checks(checks, context)
    return result


def _api_error(status: int, text: str | None = None) -> JiraApiError:
    return JiraApiError(f"HTTP {status}", status_code=status, body=text)


def _advisories(result: CapabilityCheckResult) -> list[str]:
    return [advisory.message for advisory in result.advisories]


def _match_nothing(gateway: MagicMock) -> None:
    gateway.search_issue_ids.return_value = JiraIssueIdPage(
        issue_ids=[], next_page_token=None
    )
    gateway.search_issues.return_value = []


def test_auth_passes() -> None:
    result: CapabilityCheckResult = _run("jira_auth", _gateway(is_cloud=True))
    assert result.status == CapabilityCheckStatus.PASSED


def test_auth_check_matches_the_token_type() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    assert not _run("jira_scoped_token_auth", gateway).applicable
    assert not _run("jira_auth", gateway, _config(scoped_token=True)).applicable


def test_auth_fails_for_a_rejected_token() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.get_myself.side_effect = _api_error(401)

    result: CapabilityCheckResult = _run("jira_auth", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.error_type == "CredentialExpiredError"


def test_auth_fails_for_a_cloud_site_without_an_email() -> None:
    gateway: MagicMock = _gateway(is_cloud=False)
    gateway.get_myself.side_effect = _api_error(401)

    result: CapabilityCheckResult = _run(
        "jira_auth", gateway, credential_json=_DC_CREDENTIAL
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert "has no email" in result.message


def test_auth_fails_for_a_cloud_credential_on_data_center() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.get_myself.side_effect = _api_error(404)

    result: CapabilityCheckResult = _run(
        "jira_auth", gateway, _config(jira_base_url=_DC_URL)
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert "leave the email empty" in result.message


def test_auth_fails_for_a_bad_data_center_token() -> None:
    gateway: MagicMock = _gateway(is_cloud=False)
    gateway.get_myself.side_effect = _api_error(401)

    result: CapabilityCheckResult = _run(
        "jira_auth",
        gateway,
        _config(jira_base_url=_DC_URL),
        credential_json=_DC_CREDENTIAL,
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.error_type == "CredentialExpiredError"


def test_scoped_auth_fails_for_a_site_that_is_not_cloud() -> None:
    response = requests.Response()
    response.status_code = 404
    response.url = f"{_DC_URL}/_edge/tenant_info"
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_projects.side_effect = requests.HTTPError(response=response)

    result: CapabilityCheckResult = _run(
        "jira_scoped_token_auth",
        gateway,
        _config(jira_base_url=_DC_URL, scoped_token=True),
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert "cloud id" in result.message


def test_scoped_auth_signs_in_with_the_indexing_scope() -> None:
    """A scoped token signs in with a project listing, not ``myself``, whose
    user scope indexing does not need."""
    gateway: MagicMock = _gateway(is_cloud=True)

    result: CapabilityCheckResult = _run(
        "jira_scoped_token_auth", gateway, _config(scoped_token=True)
    )

    assert result.status == CapabilityCheckStatus.PASSED
    gateway.list_projects.assert_called_once()
    gateway.get_myself.assert_not_called()


def test_scoped_auth_fails_without_the_indexing_scope() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_projects.side_effect = _api_error(
        401, '{"code":401,"message":"Unauthorized; scope does not match"}'
    )

    result: CapabilityCheckResult = _run(
        "jira_scoped_token_auth", gateway, _config(scoped_token=True)
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.error_type == "InsufficientPermissionsError"


def test_scoped_auth_fails_when_tenant_info_has_no_cloud_id() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_projects.side_effect = JiraCloudIdError("No cloud id.")

    result: CapabilityCheckResult = _run(
        "jira_scoped_token_auth", gateway, _config(scoped_token=True)
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert "cloud id" in result.message
    assert result.summary == "Site returned no cloud ID"


def test_auth_does_not_blame_the_cloud_id_for_other_bad_json() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_projects.side_effect = requests.exceptions.JSONDecodeError(
        "Expecting value", "<html>", 0
    )

    result: CapabilityCheckResult = _run(
        "jira_scoped_token_auth", gateway, _config(scoped_token=True)
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.summary == "Site did not answer like Jira"


def test_auth_is_incomplete_when_the_site_is_unreachable() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.get_myself.side_effect = requests.ConnectionError("refused")

    result: CapabilityCheckResult = _run("jira_auth", gateway)

    assert result.status == CapabilityCheckStatus.INCOMPLETE


def test_projects_visible_fails_without_projects() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_projects.return_value = []

    result: CapabilityCheckResult = _run("jira_projects_visible", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert "Browse Projects" in result.message


def test_projects_visible_names_the_missing_scope() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_projects.side_effect = _api_error(
        401, '{"code":401,"message":"Unauthorized; scope does not match"}'
    )

    result: CapabilityCheckResult = _run(
        "jira_projects_visible", gateway, _config(scoped_token=True)
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.error_type == "InsufficientPermissionsError"
    assert "read:jira-work" in result.message


def test_configured_project_applies_only_in_project_mode() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    assert not _run("jira_configured_project", gateway).applicable
    assert not _run(
        "jira_configured_project",
        gateway,
        _config(project_key="AS", jql_query="project = AS"),
    ).applicable


def test_configured_project_passes() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)

    result: CapabilityCheckResult = _run(
        "jira_configured_project", gateway, _config(project_key="AS")
    )

    assert result.status == CapabilityCheckStatus.PASSED
    gateway.get_project.assert_called_once_with(project_key="AS", fast=True)


def test_configured_project_suggests_the_key_for_a_name() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.get_project.side_effect = _api_error(404)

    result: CapabilityCheckResult = _run(
        "jira_configured_project", gateway, _config(project_key="onyx support")
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert "Did you mean the key `AS`?" in result.message


def test_configured_project_strips_spaces_around_the_key() -> None:
    """The connector strips the key, so the check reads the stripped key."""
    gateway: MagicMock = _gateway(is_cloud=True)

    result: CapabilityCheckResult = _run(
        "jira_configured_project", gateway, _config(project_key=" AS ")
    )

    assert result.status == CapabilityCheckStatus.PASSED
    gateway.get_project.assert_called_once_with(project_key="AS", fast=True)


def test_whitespace_project_key_means_all_projects() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)

    assert not _run(
        "jira_configured_project", gateway, _config(project_key="   ")
    ).applicable
    _run("jira_issue_read", gateway, _config(project_key="   "))

    assert "project =" not in gateway.search_issue_ids.call_args.kwargs["jql"]


@pytest.mark.parametrize("is_cloud", [True, False], ids=["cloud", "server"])
def test_jql_query_runs_the_indexing_query(is_cloud: bool) -> None:
    gateway: MagicMock = _gateway(is_cloud=is_cloud)

    result: CapabilityCheckResult = _run(
        "jira_jql_query", gateway, _config(jql_query='project = "AS"')
    )

    assert result.status == CapabilityCheckStatus.PASSED
    search = gateway.search_issue_ids if is_cloud else gateway.search_issues
    jql = search.call_args.kwargs["jql"]
    assert jql.startswith('(project = "AS") AND updated >= 0')


def test_jql_query_with_order_by_fails_as_a_setting_without_a_request() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)

    result: CapabilityCheckResult = _run(
        "jira_jql_query", gateway, _config(jql_query="project = AS ORDER BY created")
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.error_kind == CheckErrorKind.INVALID
    assert f"jql_query: {JQL_ORDER_BY_ERROR}" in result.message
    gateway.search_issue_ids.assert_not_called()


def test_jql_query_allows_order_by_inside_a_quoted_value() -> None:
    result: CapabilityCheckResult = _run(
        "jira_jql_query",
        _gateway(is_cloud=True),
        _config(jql_query='summary ~ "order by"'),
    )

    assert result.status == CapabilityCheckStatus.PASSED


def test_jql_query_fails_with_the_jira_message() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.search_issue_ids.side_effect = _api_error(
        400,
        '{"errorMessages":["\'AS\' is a reserved JQL word. You must surround it '
        'in quotation marks."]}',
    )

    result: CapabilityCheckResult = _run(
        "jira_jql_query", gateway, _config(jql_query="project = AS")
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert "reserved JQL word" in result.message


@pytest.mark.parametrize("is_cloud", [True, False], ids=["cloud", "server"])
def test_jql_query_fails_when_it_matches_nothing(
    is_cloud: bool,
) -> None:
    """An empty scope fails the first check that reads it."""
    gateway: MagicMock = _gateway(is_cloud=is_cloud)
    _match_nothing(gateway)

    result: CapabilityCheckResult = _run(
        "jira_jql_query", gateway, _config(jql_query="project = EMPTY")
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.summary == "Query matches no issues"


def test_jql_query_passes_when_the_matched_issue_is_not_returned() -> None:
    """The query matched issues. The issue read check reports the fetch."""
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.bulk_fetch_issues.return_value = []

    result: CapabilityCheckResult = _run(
        "jira_jql_query", gateway, _config(jql_query="project = X")
    )

    assert result.status == CapabilityCheckStatus.PASSED


def test_jql_query_has_no_advisory_when_it_matches_an_issue() -> None:
    result: CapabilityCheckResult = _run(
        "jira_jql_query", _gateway(is_cloud=True), _config(jql_query="project = X")
    )

    assert result.status == CapabilityCheckStatus.PASSED
    assert _advisories(result) == []


def test_issue_read_reads_one_issue_on_cloud() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)

    result: CapabilityCheckResult = _run(
        "jira_issue_read", gateway, _config(project_key="AS")
    )

    assert result.status == CapabilityCheckStatus.PASSED
    assert gateway.search_issue_ids.call_args.kwargs["max_results"] == 5
    gateway.bulk_fetch_issues.assert_called_once_with(issue_ids=["1"], fast=True)
    gateway.search_issues.assert_not_called()


def test_issue_read_reads_one_issue_on_data_center() -> None:
    gateway: MagicMock = _gateway(is_cloud=False)

    result: CapabilityCheckResult = _run(
        "jira_issue_read",
        gateway,
        _config(jira_base_url=_DC_URL),
        credential_json=_DC_CREDENTIAL,
    )

    assert result.status == CapabilityCheckStatus.PASSED
    assert gateway.search_issues.call_args.kwargs["max_results"] == 1
    gateway.search_issue_ids.assert_not_called()


def test_issue_read_fails_when_issues_come_without_fields() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.bulk_fetch_issues.return_value = [{"id": "1", "key": "AS-7"}]

    result: CapabilityCheckResult = _run("jira_issue_read", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.summary == "Issue AS-7 came back without its content"
    assert "AS-7" in result.message


def test_issue_read_reads_the_first_issue_the_fetch_returns() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.search_issue_ids.return_value = JiraIssueIdPage(
        issue_ids=["1", "2"], next_page_token=None
    )
    gateway.bulk_fetch_issues.return_value = [_ISSUE]

    result: CapabilityCheckResult = _run("jira_issue_read", gateway)

    assert result.status == CapabilityCheckStatus.PASSED
    gateway.bulk_fetch_issues.assert_called_once_with(issue_ids=["1", "2"], fast=True)


def test_issue_read_names_the_issues_the_fetch_did_not_return() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.search_issue_ids.return_value = JiraIssueIdPage(
        issue_ids=["10", "11"], next_page_token=None
    )
    gateway.bulk_fetch_issues.return_value = []

    result: CapabilityCheckResult = _run("jira_issue_read", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.summary == "Matched issues could not be fetched"
    assert "10, 11" in result.message


def test_issue_read_fails_when_search_is_denied() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.search_issue_ids.side_effect = _api_error(403)

    result: CapabilityCheckResult = _run("jira_issue_read", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.error_type == "InsufficientPermissionsError"


def test_issue_read_leaves_a_bad_scope_to_the_scope_checks() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.search_issue_ids.side_effect = _api_error(
        400, '{"errorMessages":["Error in the JQL Query"]}'
    )

    result: CapabilityCheckResult = _run(
        "jira_issue_read", gateway, _config(jql_query="project = (")
    )

    assert result.status == CapabilityCheckStatus.INCOMPLETE


@pytest.mark.parametrize(
    "scoped_token,hint",
    [(False, "Browse Projects"), (True, "read:jira-work")],
    ids=["classic", "scoped"],
)
@pytest.mark.parametrize(
    "scope",
    [{"project_key": "AS"}, {"jql_query": "project = AS"}],
    ids=["project", "jql"],
)
def test_issue_read_fails_for_an_empty_scope(
    scope: dict[str, str], scoped_token: bool, hint: str
) -> None:
    """An empty scope fails the first check that reads it."""
    gateway: MagicMock = _gateway(is_cloud=True)
    _match_nothing(gateway)

    result: CapabilityCheckResult = _run(
        "jira_issue_read",
        gateway,
        _config(scoped_token=scoped_token, **scope),
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.summary == "No issues in the selected scope"
    assert hint in result.message
    gateway.bulk_fetch_issues.assert_not_called()


@pytest.mark.parametrize("is_cloud", [True, False], ids=["cloud", "server"])
def test_issue_read_fails_when_no_issue_is_readable_without_a_scope(
    is_cloud: bool,
) -> None:
    gateway: MagicMock = _gateway(is_cloud=is_cloud)
    _match_nothing(gateway)

    result: CapabilityCheckResult = _run(
        "jira_issue_read",
        gateway,
        _config(jira_base_url=_CLOUD_URL if is_cloud else _DC_URL),
        credential_json=_CLOUD_CREDENTIAL if is_cloud else _DC_CREDENTIAL,
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.error_type == "ConnectorValidationError"
    assert "indexing would add no documents" in result.message
    assert "Browse Projects" in result.message
    assert _advisories(result) == []
