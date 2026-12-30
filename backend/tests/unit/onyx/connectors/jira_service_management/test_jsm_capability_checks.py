"""Unit tests for Jira Service Management capability checks."""

from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    NothingToCheckError,
    RateLimitedValidationError,
    TimedOutValidationError,
    UnreachableValidationError,
)
from onyx.connectors.jira_service_management.capability_checks import (
    build_jira_service_management_indexing_checks,
)
from onyx.connectors.jira_service_management.models import (
    JsmCommentPage,
    JsmCustomerRequest,
    JsmRequestPage,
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
    ops.list_requests.return_value = JsmRequestPage(
        values=[
            JsmCustomerRequest(issue_id="100", issue_key="ITSD-1", service_desk_id="10")
        ],
        start=0,
        limit=1,
        is_last_page=True,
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


def test_sign_in_check_maps_auth_scope_timeout_and_cloud_errors() -> None:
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


def test_tickets_check_probes_comments_slas_and_empty_desk() -> None:
    check = _check_by_id("jsm_tickets")
    ops = _ops()

    output = check.run(_context(ops))
    assert output is not None
    assert "ITSD-1" in (output.summary or "")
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

    # Empty desk raises NothingToCheckError
    ops3 = _ops()
    ops3.list_requests.return_value = JsmRequestPage(
        values=[], start=0, limit=1, is_last_page=True
    )
    with pytest.raises(NothingToCheckError):
        check.run(_context(ops3))
