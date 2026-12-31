"""Unit tests for JiraServiceManagementSourceOperations."""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.jira_service_management.models import JsmCustomerRequest
from onyx.connectors.jira_service_management.source_operations import (
    JiraServiceManagementSourceOperations,
    JsmApiError,
    JsmCloudIdError,
    JsmConnectionError,
    JsmTimeoutError,
    is_cloud_gateway,
    jsm_error_message,
)
from onyx.connectors.models import ConnectorMissingCredentialError
from onyx.utils.url import OutboundSSRFParams, SSRFException


def _make_gateway(
    credentials: dict[str, Any],
    *,
    jira_base_url: str = "https://acme.atlassian.net",
    scoped_token: bool = False,
) -> JiraServiceManagementSourceOperations:
    provider = OnyxStaticCredentialsProvider(
        None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, credentials
    )
    return JiraServiceManagementSourceOperations(
        credentials_provider=provider,
        connector_specific_config={
            "jira_base_url": jira_base_url,
            "scoped_token": scoped_token,
        },
    )


def _mock_response(
    status_code: int = 200,
    json_data: Any = None,
    text: str = "",
    headers: dict[str, str] | None = None,
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.text = text
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("not json")
    return resp


def test_cloud_basic_auth_and_list_service_desks() -> None:
    gateway = _make_gateway(
        {"jira_user_email": "agent@acme.com", "jira_api_token": "secret-token"}
    )
    assert is_cloud_gateway(gateway) is True

    resp = _mock_response(
        200,
        {
            "start": 0,
            "limit": 50,
            "isLastPage": True,
            "values": [
                {
                    "id": 12,
                    "projectId": 10042,
                    "projectName": "IT Help Desk",
                    "projectKey": "ITSD",
                    "_links": {
                        "portal": "https://acme.atlassian.net/servicedesk/customer/portal/12"
                    },
                }
            ],
        },
    )
    with patch(
        "onyx.connectors.jira_service_management.source_operations.ssrf_safe_request",
        return_value=resp,
    ) as mock_req:
        page = gateway.list_service_desks(start=0, limit=50, fast=True)

    assert len(page.values) == 1
    assert page.values[0].id == "12"
    assert page.values[0].project_key == "ITSD"
    assert (
        page.values[0].portal_url
        == "https://acme.atlassian.net/servicedesk/customer/portal/12"
    )
    assert page.is_last_page is True

    args, kwargs = mock_req.call_args
    assert args[0] == "https://acme.atlassian.net/rest/servicedeskapi/servicedesk"
    assert kwargs["auth"] == ("agent@acme.com", "secret-token")
    assert kwargs["https_only"] is True
    assert "Authorization" not in kwargs["headers"]
    assert kwargs["headers"]["X-ExperimentalApi"] == "opt-in"
    assert kwargs["timeout"] == (5, 10)


def test_server_bearer_auth_and_get_service_desk() -> None:
    gateway = _make_gateway(
        {"jira_api_token": "dc-pat-token"},
        jira_base_url="https://jsm.internal.example.com/jira/",
    )
    assert is_cloud_gateway(gateway) is False

    resp = _mock_response(
        200,
        {
            "id": "5",
            "projectId": "10100",
            "projectName": "Support Desk",
            "projectKey": "SUP",
        },
    )
    with patch(
        "onyx.connectors.jira_service_management.source_operations.ssrf_safe_request",
        return_value=resp,
    ) as mock_req:
        desk = gateway.get_service_desk(project_key_or_id="SUP")

    assert desk.id == "5"
    assert desk.project_name == "Support Desk"
    args, kwargs = mock_req.call_args
    assert (
        args[0]
        == "https://jsm.internal.example.com/jira/rest/servicedeskapi/servicedesk/SUP"
    )
    assert kwargs["auth"] is None
    assert kwargs["https_only"] is False
    assert kwargs["headers"]["Authorization"] == "Bearer dc-pat-token"
    assert kwargs["timeout"] == (10, 60)


def test_cloud_basic_auth_requires_https_before_sending_credentials() -> None:
    cloud_http_gateway = _make_gateway(
        {"jira_user_email": "agent@acme.com", "jira_api_token": "secret-token"},
        jira_base_url="http://acme.atlassian.net",
        scoped_token=False,
    )
    with (
        patch(
            "onyx.connectors.jira_service_management.source_operations.connector_outbound_params",
            return_value=OutboundSSRFParams(
                allow_private_network=False,
                block_loopback_and_link_local=True,
                block_link_local_only=False,
            ),
        ),
        patch("onyx.utils.url._pinned_request") as mock_pinned,
        pytest.raises(SSRFException, match="Only https is allowed"),
    ):
        cloud_http_gateway.list_service_desks(fast=True)

    mock_pinned.assert_not_called()


def test_scoped_token_resolves_cloud_url_once_and_caches() -> None:
    gateway = _make_gateway(
        {"jira_user_email": "agent@acme.com", "jira_api_token": "scoped-secret"},
        scoped_token=True,
    )
    resp = _mock_response(
        200, {"values": [], "start": 0, "limit": 1, "isLastPage": True}
    )
    with (
        patch(
            "onyx.connectors.jira_service_management.source_operations.scoped_url",
            return_value="https://api.atlassian.com/ex/jira/cloud-uuid-123",
        ) as mock_scoped,
        patch(
            "onyx.connectors.jira_service_management.source_operations.ssrf_safe_request",
            return_value=resp,
        ) as mock_req,
    ):
        gateway.list_service_desks(limit=1, fast=True)
        gateway.list_service_desks(limit=1, fast=True)

    mock_scoped.assert_called_once()
    assert mock_req.call_args[0][0] == (
        "https://api.atlassian.com/ex/jira/cloud-uuid-123/rest/servicedeskapi/servicedesk"
    )


def test_scoped_token_missing_cloud_id_raises_jsm_cloud_id_error() -> None:
    gateway = _make_gateway(
        {"jira_user_email": "agent@acme.com", "jira_api_token": "scoped-secret"},
        scoped_token=True,
    )
    with (
        patch(
            "onyx.connectors.jira_service_management.source_operations.scoped_url",
            side_effect=KeyError("cloudId"),
        ),
        pytest.raises(JsmCloudIdError),
    ):
        gateway.list_service_desks(fast=True)


def test_missing_api_token_raises_missing_credential_error() -> None:
    gateway = _make_gateway({"jira_user_email": "agent@acme.com"})
    with pytest.raises(ConnectorMissingCredentialError):
        gateway.list_service_desks(fast=True)


def test_search_project_issues_cloud_and_server_and_get_request_comments_slas() -> None:
    gateway = _make_gateway(
        {"jira_user_email": "agent@acme.com", "jira_api_token": "tok"}
    )
    cloud_search_resp = _mock_response(
        200,
        {
            "issues": [
                {
                    "id": 2001,
                    "key": "ITSD-101",
                    "fields": {
                        "created": "2024-12-30T00:00:00.000+0000",
                        "updated": "2024-12-30T03:30:00.000+0000",
                    },
                }
            ],
            "isLast": False,
            "nextPageToken": "tok-page-2",
        },
    )
    req_resp = _mock_response(
        200,
        {
            "issueId": 2001,
            "issueKey": "ITSD-101",
            "serviceDeskId": 12,
            "requestTypeId": 3,
            "requestType": {"id": 3, "name": "Get IT Help"},
            "createdDate": {"epochMillis": 1735516800000},
            "reporter": {
                "accountId": "acc-1",
                "displayName": "Alice Customer",
                "emailAddress": "alice@example.com",
            },
            # Documented Cloud expanded shape: plural `participants` paged object.
            "participants": {
                "size": 1,
                "values": [
                    {
                        "displayName": "Bob Watcher",
                        "emailAddress": "bob@example.com",
                    }
                ],
            },
            "currentStatus": {
                "status": "Waiting for support",
                "statusCategory": "NEW",
                "statusDate": {"epochMillis": 1735520400000},
            },
            "requestFieldValues": [
                {
                    "fieldId": "summary",
                    "label": "Summary",
                    "value": "VPN broken",
                },
                {
                    "fieldId": "description",
                    "label": "Description",
                    "value": "Cannot connect to VPN.",
                },
            ],
            "_links": {
                "web": "https://acme.atlassian.net/servicedesk/customer/portal/12/ITSD-101",
                "agent": "https://acme.atlassian.net/browse/ITSD-101",
            },
        },
    )
    comment_resp = _mock_response(
        200,
        {
            "start": 0,
            "limit": 50,
            "isLastPage": True,
            "values": [
                {
                    "id": 9001,
                    "body": "We are investigating your VPN issue.",
                    "public": True,
                    "author": {
                        "displayName": "Support Agent",
                        "emailAddress": "agent@acme.com",
                    },
                    "created": {"epochMillis": 1735524000000},
                }
            ],
        },
    )
    sla_resp = _mock_response(
        200,
        {
            "start": 0,
            "limit": 50,
            "isLastPage": True,
            "values": [
                {
                    "id": 501,
                    "name": "Time to first response",
                    "ongoingCycle": {
                        "breached": False,
                        "paused": False,
                        "goalDuration": {"friendly": "4h"},
                        "elapsedTime": {"friendly": "1h"},
                        "remainingTime": {"friendly": "3h"},
                    },
                }
            ],
        },
    )

    with patch(
        "onyx.connectors.jira_service_management.source_operations.ssrf_safe_request",
        side_effect=[cloud_search_resp, req_resp, comment_resp, sla_resp],
    ) as mock_req:
        issues_page = gateway.search_project_issues(
            jql='project = "ITSD" ORDER BY created ASC, id ASC',
            next_page_token="tok-page-1",
            max_results=50,
        )
        request_obj = gateway.get_request(issue_key="ITSD-101")
        comments_page = gateway.list_request_comments(
            issue_key="ITSD-101", include_internal=True
        )
        slas_page = gateway.list_request_slas(issue_key="ITSD-101")

    assert len(issues_page.issues) == 1
    assert issues_page.issues[0].id == "2001"
    assert issues_page.issues[0].key == "ITSD-101"
    assert issues_page.issues[0].updated is not None
    assert issues_page.next_page_token == "tok-page-2"
    assert issues_page.is_last is False
    assert (
        mock_req.call_args_list[0].args[0]
        == "https://acme.atlassian.net/rest/api/3/search/jql"
    )
    assert mock_req.call_args_list[0].kwargs["params"]["nextPageToken"] == "tok-page-1"
    assert "X-ExperimentalApi" not in mock_req.call_args_list[0].kwargs["headers"]

    assert request_obj.issue_key == "ITSD-101"
    assert len(request_obj.participants) == 1
    assert request_obj.participants[0].display_name == "Bob Watcher"
    assert (
        mock_req.call_args_list[1].args[0]
        == "https://acme.atlassian.net/rest/servicedeskapi/request/ITSD-101"
    )
    assert (
        mock_req.call_args_list[1].kwargs["params"]["expand"]
        == "requestType,status,participant"
    )
    assert comments_page.values[0].id == "9001"
    assert comments_page.values[0].public is True
    assert mock_req.call_args_list[2].kwargs["params"]["internal"] == "true"
    assert slas_page.values[0].name == "Time to first response"
    assert slas_page.values[0].ongoing_cycle is not None
    assert slas_page.values[0].ongoing_cycle.remaining_time_friendly == "3h"

    # Server / Data Center uses v2 search with startAt.
    dc_gateway = _make_gateway(
        {"jira_api_token": "dc-pat"},
        jira_base_url="https://jsm.internal.example.com/jira",
    )
    dc_search_resp = _mock_response(
        200,
        {
            "startAt": 50,
            "maxResults": 50,
            "total": 75,
            "issues": [{"id": "3001", "key": "SUP-51", "fields": {}}],
        },
    )
    with patch(
        "onyx.connectors.jira_service_management.source_operations.ssrf_safe_request",
        return_value=dc_search_resp,
    ) as dc_mock:
        dc_page = dc_gateway.search_project_issues(
            jql='project = "SUP" ORDER BY created ASC, id ASC',
            start_at=50,
            max_results=50,
        )
    assert dc_page.total == 75
    assert dc_page.issues[0].key == "SUP-51"
    assert (
        dc_mock.call_args.args[0]
        == "https://jsm.internal.example.com/jira/rest/api/2/search"
    )
    assert dc_mock.call_args.kwargs["params"]["startAt"] == 50


def test_customer_request_normalizes_all_participant_shapes() -> None:
    base = {"issueId": "1", "issueKey": "ITSD-1", "serviceDeskId": "10"}

    # Cloud documented shape: plural `participants` paged object.
    cloud_paged = JsmCustomerRequest.model_validate(
        {
            **base,
            "participants": {
                "size": 1,
                "values": [{"displayName": "Cloud User", "emailAddress": "c@acme.com"}],
            },
        }
    )
    assert [p.display_name for p in cloud_paged.participants] == ["Cloud User"]

    # Singular `participant` paged object.
    singular_paged = JsmCustomerRequest.model_validate(
        {
            **base,
            "participant": {"values": [{"displayName": "Singular User"}]},
        }
    )
    assert [p.display_name for p in singular_paged.participants] == ["Singular User"]

    # Already-normalized list.
    already_list = JsmCustomerRequest.model_validate(
        {**base, "participants": [{"displayName": "List User"}]}
    )
    assert [p.display_name for p in already_list.participants] == ["List User"]

    # Explicit null participants.
    null_participants = JsmCustomerRequest.model_validate(
        {**base, "participants": None}
    )
    assert null_participants.participants == []


def test_http_error_does_not_leak_secret_and_fast_mode_does_not_retry() -> None:
    secret = "super-secret-api-token-xyz"
    gateway = _make_gateway({"jira_api_token": secret})
    resp = _mock_response(
        503, text='{"errorMessage": "Service temporarily unavailable"}'
    )
    with (
        patch(
            "onyx.connectors.jira_service_management.source_operations.ssrf_safe_request",
            return_value=resp,
        ) as mock_req,
        pytest.raises(JsmApiError) as exc_info,
    ):
        gateway.list_service_desks(fast=True)

    assert mock_req.call_count == 1
    assert exc_info.value.status_code == 503
    assert secret not in str(exc_info.value)


def test_indexing_mode_retries_429_and_500() -> None:
    gateway = _make_gateway({"jira_api_token": "tok"})
    rate_limited = _mock_response(429, headers={"Retry-After": "1"}, text="Slow down")
    server_err = _mock_response(502, text="Bad gateway")
    ok = _mock_response(
        200, {"values": [], "start": 0, "limit": 50, "isLastPage": True}
    )

    with (
        patch(
            "onyx.connectors.jira_service_management.source_operations.ssrf_safe_request",
            side_effect=[rate_limited, server_err, ok],
        ) as mock_req,
        patch(
            "onyx.connectors.jira_service_management.source_operations.time.sleep"
        ) as mock_sleep,
    ):
        page = gateway.list_service_desks(fast=False)

    assert page.values == []
    assert mock_req.call_count == 3
    assert mock_sleep.call_count == 2


def test_timeout_and_connection_errors_translate() -> None:
    gateway = _make_gateway({"jira_api_token": "tok"})
    with (
        patch(
            "onyx.connectors.jira_service_management.source_operations.ssrf_safe_request",
            side_effect=requests.Timeout("read timed out"),
        ),
        pytest.raises(JsmTimeoutError),
    ):
        gateway.list_service_desks(fast=True)

    with (
        patch(
            "onyx.connectors.jira_service_management.source_operations.ssrf_safe_request",
            side_effect=requests.ConnectionError("refused"),
        ),
        pytest.raises(JsmConnectionError),
    ):
        gateway.list_service_desks(fast=True)


def test_jsm_error_message_extracts_all_atlassian_formats() -> None:
    assert jsm_error_message('{"errorMessage": "Not found"}') == "Not found"
    assert (
        jsm_error_message('{"errorMessages": ["Bad project", "No access"]}')
        == "Bad project; No access"
    )
    assert jsm_error_message('{"message": "Unauthorized"}') == "Unauthorized"
    assert jsm_error_message("plain text") is None
    assert jsm_error_message(None) is None
