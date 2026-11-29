from typing import Any
from unittest.mock import MagicMock, create_autospec

from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CapabilityCheckResult,
    CapabilityCheckStatus,
)
from onyx.connectors.capability_checks.runner import run_capability_checks
from onyx.connectors.exceptions import CredentialExpiredError
from onyx.connectors.jira_service_management.capability_checks import (
    build_jsm_indexing_checks,
)
from onyx.connectors.jira_service_management.models import (
    JsmComment,
    JsmCustomerRequest,
    JsmInfo,
    JsmServiceDesk,
)
from onyx.connectors.jira_service_management.source_operations import (
    JsmApiError,
    JsmSourceOperations,
)

_BASE_URL = "https://acme.atlassian.net"
_CREDS = {"jsm_user_email": "agent@acme.com", "jsm_api_token": "token"}


def _gateway() -> MagicMock:
    gw = create_autospec(JsmSourceOperations, instance=True)
    gw.get_servicedesk_info.return_value = JsmInfo(version="5.12.0")
    gw.list_service_desks.return_value = [
        JsmServiceDesk.model_validate(
            {
                "id": "1",
                "projectId": "1001",
                "projectKey": "ITSM",
                "projectName": "IT Service Desk",
            }
        )
    ]
    gw.iterate_requests.side_effect = lambda **_kwargs: iter(
        [
            [
                JsmCustomerRequest.model_validate(
                    {"issueId": "10", "issueKey": "ITSM-1", "serviceDeskId": "1"}
                )
            ]
        ]
    )
    gw.list_request_comments.return_value = [
        JsmComment.model_validate({"id": "c1", "body": "Hello", "public": True})
    ]
    return gw


def _run(
    check_id: str,
    gateway: MagicMock,
    config: dict[str, Any] | None = None,
) -> CapabilityCheckResult:
    checks: list[CapabilityCheck[Any]] = [
        c for c in build_jsm_indexing_checks() if c.check_id == check_id
    ]
    ctx = CapabilityCheckContext(
        source=DocumentSource.JIRA_SERVICE_MANAGEMENT,
        credential_json=_CREDS,
        connector_specific_config=config
        if config is not None
        else {"jsm_base_url": _BASE_URL, "scoped_token": False},
        source_operations=gateway,
    )
    (result,) = run_capability_checks(checks, ctx)
    return result


def test_jsm_auth_checks_match_scoped_token_flag() -> None:
    gw = _gateway()
    assert _run("jsm_auth", gw).status == CapabilityCheckStatus.PASSED
    assert not _run("jsm_scoped_token_auth", gw).applicable

    scoped_cfg = {"jsm_base_url": _BASE_URL, "scoped_token": True}
    assert not _run("jsm_auth", gw, scoped_cfg).applicable
    assert (
        _run("jsm_scoped_token_auth", gw, scoped_cfg).status
        == CapabilityCheckStatus.PASSED
    )


def test_jsm_service_desk_check_validates_project_key() -> None:
    gw = _gateway()
    assert (
        _run(
            "jsm_service_desk",
            gw,
            {"jsm_base_url": _BASE_URL, "service_desk_project_key": "ITSM"},
        ).status
        == CapabilityCheckStatus.PASSED
    )
    failed = _run(
        "jsm_service_desk",
        gw,
        {"jsm_base_url": _BASE_URL, "service_desk_project_key": "NOPE"},
    )
    assert failed.status == CapabilityCheckStatus.FAILED
    assert "NOPE" in failed.message


def test_jsm_requests_check_passes_and_handles_empty_desk() -> None:
    gw = _gateway()
    assert _run("jsm_requests", gw).status == CapabilityCheckStatus.PASSED

    gw.iterate_requests.side_effect = lambda **_kwargs: iter([])
    res = _run("jsm_requests", gw)
    assert res.status == CapabilityCheckStatus.PASSED
    assert res.advisories


def test_jsm_auth_check_fails_on_api_error() -> None:
    gw = _gateway()
    gw.get_servicedesk_info.side_effect = CredentialExpiredError("Invalid credentials")
    res = _run("jsm_auth", gw)
    assert res.status == CapabilityCheckStatus.FAILED

    gw.get_servicedesk_info.side_effect = JsmApiError("HTTP 500", status_code=500)
    res_500 = _run("jsm_auth", gw)
    assert res_500.status == CapabilityCheckStatus.INCOMPLETE
