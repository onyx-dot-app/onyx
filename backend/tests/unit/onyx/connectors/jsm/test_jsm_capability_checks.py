"""The five JSM indexing checks, run one at a time against a mocked gateway:
what passes, what each API refusal becomes, which mode checks apply, and the
request-types advisories."""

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
)
from onyx.connectors.capability_checks.runner import run_capability_checks
from onyx.connectors.jira.models import JiraIssueIdPage, JiraSampledIssue
from onyx.connectors.jsm.capability_checks import build_jsm_indexing_checks
from onyx.connectors.jsm.models import (
    JsmAttachmentPage,
    JsmCommentPage,
    JsmServiceDeskPage,
)
from onyx.connectors.jsm.source_operations import (
    JsmApiError,
    JsmSourceOperations,
    JsmUnencryptedSiteError,
)

_CLOUD_URL = "https://example.atlassian.net"
_CLOUD_CREDENTIAL = {"jira_user_email": "bot@example.com", "jira_api_token": "t"}
_DC_CREDENTIAL = {"jira_api_token": "pat"}
_ISSUE = {
    "id": "1",
    "key": "IT-1",
    "fields": {"summary": "s", "project": {"key": "IT"}},
}


def _gateway(*, is_cloud: bool) -> MagicMock:
    gateway: MagicMock = create_autospec(JsmSourceOperations, instance=True)
    gateway.is_cloud.return_value = is_cloud
    gateway.list_projects.return_value = [{"key": "IT"}]
    gateway.list_service_desks.return_value = JsmServiceDeskPage(
        desks=[{"id": "1", "projectKey": "IT"}], is_last_page=True
    )
    gateway.list_service_desk_project_keys.return_value = ["IT"]
    gateway.get_project.return_value = {"key": "IT", "name": "IT Help"}
    gateway.search_issue_ids.return_value = JiraIssueIdPage(
        issue_ids=["1"], next_page_token=None
    )
    gateway.bulk_fetch_issues.return_value = [_ISSUE]
    gateway.search_issues.return_value = [_ISSUE]
    gateway.sample_issue.return_value = JiraSampledIssue(
        issue=_ISSUE, issue_ids=["IT-1"]
    )
    gateway.list_request_comments.return_value = JsmCommentPage(
        comments=[{"id": "1", "body": "c"}], is_last_page=True
    )
    gateway.list_request_attachments.return_value = JsmAttachmentPage(
        attachments=[], is_last_page=True
    )
    gateway.list_request_types.return_value = [{"id": "t"}]
    return gateway


def _config(**overrides: Any) -> dict[str, Any]:
    """The config the create form sends, with "" for empty tab fields."""
    return {
        "jsm_base_url": _CLOUD_URL,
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
        check for check in build_jsm_indexing_checks() if check.check_id == check_id
    ]
    context: CapabilityCheckContext = CapabilityCheckContext(
        source=DocumentSource.JSM,
        credential_json=credential_json or _CLOUD_CREDENTIAL,
        connector_specific_config=config if config is not None else _config(),
        source_operations=gateway,
    )
    (result,) = run_capability_checks(checks, context)
    return result


def _api_error(status: int, text: str | None = None) -> JsmApiError:
    return JsmApiError(f"HTTP {status}", status_code=status, body=text)


def _advisories(result: CapabilityCheckResult) -> list[str]:
    return [advisory.message for advisory in result.advisories]


# --- jsm_auth ------------------------------------------------------------------


def test_auth_passes() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)

    result: CapabilityCheckResult = _run("jsm_auth", gateway)

    assert result.status == CapabilityCheckStatus.PASSED
    assert result.summary == "Signed in to Jira Cloud"
    gateway.list_projects.assert_called_once_with(fast=True)


def test_auth_passes_on_data_center() -> None:
    gateway: MagicMock = _gateway(is_cloud=False)

    result: CapabilityCheckResult = _run(
        "jsm_auth", gateway, _config(jsm_base_url="https://jsm.example.com")
    )

    assert result.status == CapabilityCheckStatus.PASSED
    assert result.summary == "Signed in to Jira"


def test_auth_fails_for_a_rejected_token() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_projects.side_effect = _api_error(401)

    result: CapabilityCheckResult = _run("jsm_auth", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.error_type == "CredentialExpiredError"


def test_auth_fails_for_a_cloud_site_without_an_email() -> None:
    """A token without an email on a Cloud site: the check blames the
    missing email, not the token."""
    gateway: MagicMock = _gateway(is_cloud=False)
    gateway.list_projects.side_effect = _api_error(401)

    result: CapabilityCheckResult = _run("jsm_auth", gateway, _config(), _DC_CREDENTIAL)

    assert result.status == CapabilityCheckStatus.FAILED
    assert "needs the email" in result.message


def test_auth_fails_for_a_site_without_https() -> None:
    """The gateway refuses a non-HTTPS site before it sends the credential:
    the check tells the admin to fix the URL, not to re-run the checks."""
    gateway: MagicMock = _gateway(is_cloud=False)
    gateway.list_projects.side_effect = JsmUnencryptedSiteError(
        "not HTTPS", status_code=None, url="http://jsm.example.com"
    )

    result: CapabilityCheckResult = _run(
        "jsm_auth", gateway, _config(jsm_base_url="http://jsm.example.com")
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.error_type == "ConnectorValidationError"
    assert "https://" in result.message


def test_auth_fails_for_a_cloud_credential_on_data_center() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_projects.side_effect = _api_error(404)

    result: CapabilityCheckResult = _run(
        "jsm_auth", gateway, _config(jsm_base_url="https://jsm.example.com")
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert "no Jira Cloud REST API" in result.message


def test_auth_is_incomplete_when_the_site_is_unreachable() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_projects.side_effect = requests.ConnectionError("refused")

    result: CapabilityCheckResult = _run("jsm_auth", gateway)

    assert result.status == CapabilityCheckStatus.INCOMPLETE
    assert result.error_type == "UnreachableValidationError"


def test_auth_is_incomplete_when_the_site_is_slow() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_projects.side_effect = requests.Timeout("slow")

    result: CapabilityCheckResult = _run("jsm_auth", gateway)

    assert result.status == CapabilityCheckStatus.INCOMPLETE
    assert result.error_type == "TimedOutValidationError"


def test_auth_fails_for_a_site_that_is_not_jira() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_projects.side_effect = ValueError("not JSON")

    result: CapabilityCheckResult = _run("jsm_auth", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert "did not answer like Jira" in result.message


# --- jsm_desks -------------------------------------------------------------------


def test_desks_pass() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)

    result: CapabilityCheckResult = _run("jsm_desks", gateway)

    assert result.status == CapabilityCheckStatus.PASSED
    assert "1 project" in (result.summary or "")


def test_desks_fail_without_a_visible_desk() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_service_desk_project_keys.return_value = []

    result: CapabilityCheckResult = _run("jsm_desks", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert "No service desk is visible" in result.message


def test_desks_fail_for_a_refused_listing() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_service_desks.side_effect = _api_error(403)

    result: CapabilityCheckResult = _run("jsm_desks", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.error_type == "InsufficientPermissionsError"
    assert "service desks" in result.message


# --- jsm_project -------------------------------------------------------------------


def test_project_applies_only_in_project_mode() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    assert not _run("jsm_project", gateway).applicable
    assert not _run(
        "jsm_project", gateway, _config(project_key="IT", jql_query="project = IT")
    ).applicable


def test_project_passes() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)

    result: CapabilityCheckResult = _run(
        "jsm_project", gateway, _config(project_key="IT")
    )

    assert result.status == CapabilityCheckStatus.PASSED
    assert "IT Help" in (result.summary or "")
    gateway.get_project.assert_called_once_with(project_key="IT", fast=True)


def test_project_suggests_the_key_for_a_name() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.get_project.side_effect = _api_error(404)

    result: CapabilityCheckResult = _run(
        "jsm_project", gateway, _config(project_key="IT Help")
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert "No project with the key" in result.message


# --- jsm_jql_query ------------------------------------------------------------------


def test_jql_query_does_not_apply_without_a_query() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)

    assert not _run("jsm_jql_query", gateway).applicable


@pytest.mark.parametrize("is_cloud", [True, False], ids=["cloud", "server"])
def test_jql_query_runs_the_indexing_query(is_cloud: bool) -> None:
    gateway: MagicMock = _gateway(is_cloud=is_cloud)

    result: CapabilityCheckResult = _run(
        "jsm_jql_query", gateway, _config(jql_query='project = "IT"')
    )

    assert result.status == CapabilityCheckStatus.PASSED
    search = gateway.search_issue_ids if is_cloud else gateway.search_issues
    jql = search.call_args.kwargs["jql"]
    assert jql.startswith('(project = "IT") AND updated >= 0')


def test_jql_query_fails_when_nothing_matches() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.search_issue_ids.return_value = JiraIssueIdPage(
        issue_ids=[], next_page_token=None
    )
    gateway.search_issues.return_value = []

    result: CapabilityCheckResult = _run(
        "jsm_jql_query", gateway, _config(jql_query="project = IT")
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert "matched no issue" in result.message


def test_jql_query_fails_for_a_rejected_query() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.search_issue_ids.side_effect = _api_error(
        400, '{"errorMessages":["Unknown project"]}'
    )

    result: CapabilityCheckResult = _run(
        "jsm_jql_query", gateway, _config(jql_query="project = ZZ")
    )

    assert result.status == CapabilityCheckStatus.FAILED
    assert "rejected the JQL query" in result.message


# --- jsm_request_content ---------------------------------------------------------------


def test_request_content_passes() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)

    result: CapabilityCheckResult = _run("jsm_request_content", gateway)

    assert result.status == CapabilityCheckStatus.PASSED
    assert result.summary == "Read request IT-1"
    assert result.description == "1 comment"
    gateway.list_request_comments.assert_called_once_with(
        request_key="IT-1", start=0, limit=1, fast=True
    )
    gateway.list_request_types.assert_called_once_with(service_desk_id="1", fast=True)


def test_request_content_probes_the_attachment_endpoint_only_when_enabled() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_request_attachments.side_effect = _api_error(403)

    result: CapabilityCheckResult = _run("jsm_request_content", gateway)

    assert result.status == CapabilityCheckStatus.PASSED
    gateway.list_request_attachments.assert_not_called()

    gateway.list_request_attachments.reset_mock()
    gateway.list_request_attachments.side_effect = None
    result = _run("jsm_request_content", gateway, _config(include_attachments=True))

    assert result.status == CapabilityCheckStatus.PASSED
    assert result.description == "1 comment, 0 attachments"
    gateway.list_request_attachments.assert_called_once_with(
        request_key="IT-1", start=0, limit=1, fast=True
    )


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        (["IT"], 'project = "IT" AND updated >= 0'),
        (["IT", "DEV"], 'project in ("IT", "DEV") AND updated >= 0'),
    ],
    ids=["one-desk", "many-desks"],
)
def test_request_content_probes_the_desk_scope(keys: list[str], expected: str) -> None:
    """An empty scope probes the projects the service desks resolve, the
    same scope indexing searches -- not the whole site."""
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_service_desk_project_keys.return_value = keys

    result: CapabilityCheckResult = _run("jsm_request_content", gateway)

    assert result.status == CapabilityCheckStatus.PASSED
    jql = gateway.sample_issue.call_args.kwargs["jql"]
    assert jql.startswith(expected)


def test_request_content_fails_without_an_issue_in_scope() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.sample_issue.return_value = JiraSampledIssue(issue=None, issue_ids=[])

    result: CapabilityCheckResult = _run("jsm_request_content", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert "no issue that this credential can read" in result.message


def test_request_content_names_ids_the_fetch_dropped() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.sample_issue.return_value = JiraSampledIssue(
        issue=None, issue_ids=["1", "2"]
    )

    result: CapabilityCheckResult = _run("jsm_request_content", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert "1, 2" in result.message


def test_request_content_fails_for_a_request_without_fields() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.sample_issue.return_value = JiraSampledIssue(
        issue={"key": "IT-1", "fields": {}}, issue_ids=["IT-1"]
    )

    result: CapabilityCheckResult = _run("jsm_request_content", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.error_type == "InsufficientPermissionsError"
    assert "without its fields" in result.message


def test_request_content_fails_for_refused_comments() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_request_comments.side_effect = _api_error(403)

    result: CapabilityCheckResult = _run("jsm_request_content", gateway)

    assert result.status == CapabilityCheckStatus.FAILED
    assert result.error_type == "InsufficientPermissionsError"
    assert "comments and attachments" in result.message


def test_request_content_advises_when_the_desk_listing_fails() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_service_desks.side_effect = _api_error(500)

    result: CapabilityCheckResult = _run("jsm_request_content", gateway)

    assert result.status == CapabilityCheckStatus.PASSED
    assert any(
        "could not list the service desks" in text for text in _advisories(result)
    )
    gateway.list_request_types.assert_not_called()


def test_request_content_advises_when_request_types_are_refused() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_request_types.side_effect = _api_error(403)

    result: CapabilityCheckResult = _run("jsm_request_content", gateway)

    assert result.status == CapabilityCheckStatus.PASSED
    assert any("went unverified" in text for text in _advisories(result))


def test_request_content_advises_when_the_project_has_no_desk() -> None:
    gateway: MagicMock = _gateway(is_cloud=True)
    gateway.list_service_desks.return_value = JsmServiceDeskPage(
        desks=[], is_last_page=True
    )

    result: CapabilityCheckResult = _run("jsm_request_content", gateway)

    assert result.status == CapabilityCheckStatus.PASSED
    assert any(
        "No service desk was found for project IT" in text
        for text in _advisories(result)
    )
