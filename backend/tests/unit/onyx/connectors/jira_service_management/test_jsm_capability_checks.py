"""Unit tests for Jira Service Management capability checks."""

from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CapabilityCheckStatus,
)
from onyx.connectors.capability_checks.runner import run_capability_checks
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InconclusiveValidationError,
    InsufficientPermissionsError,
    NothingToCheckError,
    RateLimitedValidationError,
    TimedOutValidationError,
    UnexpectedValidationError,
    UnreachableValidationError,
)
from onyx.connectors.jira_service_management.capability_checks import (
    build_jira_service_management_indexing_checks,
)
from onyx.connectors.jira_service_management.models import (
    JsmCommentPage,
    JsmCustomerRequest,
    JsmProjectIssue,
    JsmProjectIssuePage,
    JsmServiceDesk,
    JsmServiceDeskPage,
    JsmSlaPage,
)
from onyx.connectors.jira_service_management.source_operations import (
    JiraServiceManagementSourceOperations,
    JsmApiError,
    JsmCloudIdError,
    JsmConnectionError,
    JsmTimeoutError,
)


def _check_by_id(check_id: str) -> CapabilityCheck[Any]:
    return next(
        check
        for check in build_jira_service_management_indexing_checks()
        if check.check_id == check_id
    )


def _context(
    ops: MagicMock, config: dict[str, Any] | None = None
) -> CapabilityCheckContext:
    return CapabilityCheckContext(
        source=DocumentSource.JIRA_SERVICE_MANAGEMENT,
        credential_json={},
        connector_specific_config=config
        or {
            "jira_base_url": "https://acme.atlassian.net",
            "project_key": "ITSD",
        },
        source_operations=ops,
    )


def _ops() -> MagicMock:
    ops = create_autospec(JiraServiceManagementSourceOperations, instance=True)
    desk = JsmServiceDesk(
        id="10",
        project_id="10001",
        project_name="IT Help Desk",
        project_key="ITSD",
    )
    ops._is_cloud.return_value = True
    ops.list_service_desks.return_value = JsmServiceDeskPage(
        values=[desk], start=0, limit=1, is_last_page=True
    )
    ops.get_service_desk.return_value = desk
    ops.search_project_issues.return_value = JsmProjectIssuePage(
        issues=[JsmProjectIssue(id="100", key="ITSD-1")],
        is_last=True,
    )
    ops.get_request.return_value = JsmCustomerRequest(
        issue_id="100", issue_key="ITSD-1", service_desk_id="10"
    )
    ops.list_request_comments.return_value = JsmCommentPage(
        values=[], start=0, limit=1, is_last_page=True
    )
    ops.list_request_slas.return_value = JsmSlaPage(
        values=[], start=0, limit=1, is_last_page=True
    )
    return ops


def test_sign_in_check_passes_and_validates_binding() -> None:
    check = _check_by_id("jsm_auth")
    assert check.validates_binding is True
    assert check.fails_when_unreachable is True

    ops = _ops()
    output = check.run(_context(ops, {"jira_base_url": "https://acme.atlassian.net"}))
    assert output is not None
    assert output.summary == "Signed in"
    ops.list_service_desks.assert_called_once_with(limit=1, fast=True)


def test_sign_in_check_maps_auth_scope_timeout_non_api_html_and_cloud_errors() -> None:
    check = _check_by_id("jsm_auth")
    scoped_check = _check_by_id("jsm_scoped_token_auth")
    ops = _ops()

    ops.list_service_desks.side_effect = JsmApiError("HTTP 401", status_code=401)
    with pytest.raises(CredentialExpiredError):
        check.run(_context(ops))

    ops.list_service_desks.side_effect = JsmApiError(
        "HTTP 401", status_code=401, body="scope does not match"
    )
    with pytest.raises(InsufficientPermissionsError):
        scoped_check.run(
            _context(
                ops,
                {
                    "jira_base_url": "https://acme.atlassian.net",
                    "scoped_token": True,
                },
            )
        )

    ops.list_service_desks.side_effect = JsmApiError("HTTP 429", status_code=429)
    with pytest.raises(RateLimitedValidationError):
        check.run(_context(ops))

    ops.list_service_desks.side_effect = JsmApiError("HTTP 503", status_code=503)
    with pytest.raises(UnexpectedValidationError):
        check.run(_context(ops))

    # HTTP 200 HTML login page must classify as UnreachableValidationError and
    # produce FAILED (not INCOMPLETE) for form sign-in.
    ops.list_service_desks.side_effect = JsmApiError(
        "Jira Service Management returned a non-JSON response",
        status_code=200,
        body="<html><body>Sign in</body></html>",
    )
    with pytest.raises(UnreachableValidationError):
        check.run(_context(ops))

    (form_result,) = run_capability_checks(
        [check],
        _context(ops, {"jira_base_url": "https://not-jsm.example.com"}),
        form_run=True,
    )
    assert form_result.status == CapabilityCheckStatus.FAILED

    # Rate limits and 5xx remain INCOMPLETE on form sign-in.
    ops.list_service_desks.side_effect = JsmApiError("HTTP 503", status_code=503)
    (server_err_result,) = run_capability_checks(
        [check],
        _context(ops, {"jira_base_url": "https://acme.atlassian.net"}),
        form_run=True,
    )
    assert server_err_result.status == CapabilityCheckStatus.INCOMPLETE

    ops.list_service_desks.side_effect = JsmTimeoutError("timed out", status_code=None)
    with pytest.raises(TimedOutValidationError):
        check.run(_context(ops))

    ops.list_service_desks.side_effect = JsmConnectionError("refused", status_code=None)
    with pytest.raises(UnreachableValidationError):
        check.run(_context(ops))

    ops.list_service_desks.side_effect = JsmCloudIdError("no cloud id")
    with pytest.raises(ConnectorValidationError):
        scoped_check.run(
            _context(
                ops,
                {
                    "jira_base_url": "https://jsm.selfhosted.local",
                    "scoped_token": True,
                },
            )
        )

    # Cloud site with missing email raises helpful ConnectorValidationError
    ops._is_cloud.return_value = False
    ops.list_service_desks.side_effect = JsmApiError("HTTP 401", status_code=401)
    with pytest.raises(ConnectorValidationError, match="account email"):
        check.run(_context(ops))


def test_service_desk_check_passes_and_maps_404_and_403() -> None:
    check = _check_by_id("jsm_service_desk")
    ops = _ops()

    output = check.run(_context(ops))
    assert output is not None
    assert "IT Help Desk (ITSD)" in (output.summary or "")

    ops.get_service_desk.side_effect = JsmApiError("Not found", status_code=404)
    with pytest.raises(ConnectorValidationError, match="was not found"):
        check.run(_context(ops))

    ops.get_service_desk.side_effect = JsmApiError("Forbidden", status_code=403)
    with pytest.raises(InsufficientPermissionsError):
        check.run(_context(ops))


def test_tickets_check_probes_search_request_comments_slas_and_skips_non_jsm_404() -> (
    None
):
    check = _check_by_id("jsm_tickets")
    ops = _ops()
    ops.search_project_issues.return_value = JsmProjectIssuePage(
        issues=[
            JsmProjectIssue(id="100", key="ITSD-1"),
            JsmProjectIssue(id="101", key="ITSD-2"),
        ],
        is_last=True,
    )
    ops.get_request.side_effect = [
        JsmApiError("Not a customer request", status_code=404),
        JsmCustomerRequest(issue_id="101", issue_key="ITSD-2", service_desk_id="10"),
    ]

    output = check.run(_context(ops))
    assert output is not None
    assert "ITSD-2" in (output.summary or "")
    ops.search_project_issues.assert_called_once()
    assert ops.get_request.call_count == 2
    ops.list_request_comments.assert_called_once()
    ops.list_request_slas.assert_called_once()

    # Respects include_sla=False
    ops2 = _ops()
    check.run(
        _context(
            ops2,
            {
                "jira_base_url": "https://acme.atlassian.net",
                "project_key": "ITSD",
                "include_sla": False,
            },
        )
    )
    ops2.list_request_slas.assert_not_called()

    # Empty project raises NothingToCheckError
    ops3 = _ops()
    ops3.search_project_issues.return_value = JsmProjectIssuePage(
        issues=[], is_last=True
    )
    with pytest.raises(NothingToCheckError):
        check.run(_context(ops3))

    # Exhausted project with only non-JSM issues (all 404) raises NothingToCheckError
    ops4 = _ops()
    ops4.get_request.side_effect = JsmApiError(
        "Not a customer request", status_code=404
    )
    with pytest.raises(NothingToCheckError):
        check.run(_context(ops4))

    # Bounded sample where all 5 sampled issues return 404 but more pages remain
    # must raise InconclusiveValidationError (INCOMPLETE), not NothingToCheckError.
    sampled_five = [JsmProjectIssue(id=str(i), key=f"ITSD-{i}") for i in range(1, 6)]

    ops_cloud_more = _ops()
    ops_cloud_more.search_project_issues.return_value = JsmProjectIssuePage(
        issues=sampled_five,
        is_last=False,
        next_page_token="tok-next",
    )
    ops_cloud_more.get_request.side_effect = JsmApiError(
        "Not a customer request", status_code=404
    )
    with pytest.raises(InconclusiveValidationError):
        check.run(_context(ops_cloud_more))

    (cloud_outcome,) = run_capability_checks([check], _context(ops_cloud_more))
    assert cloud_outcome.status == CapabilityCheckStatus.INCOMPLETE

    ops_dc_more = _ops()
    ops_dc_more._is_cloud.return_value = False
    ops_dc_more.search_project_issues.return_value = JsmProjectIssuePage(
        issues=sampled_five,
        start_at=0,
        max_results=5,
        total=12,
    )
    ops_dc_more.get_request.side_effect = JsmApiError(
        "Not a customer request", status_code=404
    )
    with pytest.raises(InconclusiveValidationError):
        check.run(_context(ops_dc_more))

    (dc_outcome,) = run_capability_checks([check], _context(ops_dc_more))
    assert dc_outcome.status == CapabilityCheckStatus.INCOMPLETE
