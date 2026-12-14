import inspect
import json
import typing
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.config_diff import (
    classify_config_change,
    source_change_override,
)
from onyx.connectors.credential_families import (
    FAMILY_CREDENTIAL_CODECS,
    to_source_credential_json,
    to_stored_credential_json,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.field_policy import ScopeDirection
from onyx.connectors.interfaces import (
    CheckpointedConnector,
    LoadConnector,
    PollConnector,
    SlimConnector,
)
from onyx.connectors.jira_service_management.client import (
    _RETRY,
    JSM_API_TOKEN_KEY,
    JSM_USER_EMAIL_KEY,
    JsmApiError,
    JsmClient,
)
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
    JiraServiceManagementCredentialBinding,
)
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementCheckpoint,
    JiraServiceManagementConnector,
)
from onyx.connectors.models import (
    ConnectorFailure,
    ConnectorMissingCredentialError,
    Document,
    HierarchyNode,
    SlimDocument,
)
from onyx.connectors.registry import CONNECTOR_CLASS_MAP
from onyx.db.enums import HierarchyNodeType
from onyx.utils.url import _SSRFGuardAdapter

BASE_URL = "https://acme.atlassian.net"
OTHER_BASE_URL = "https://beta.atlassian.net"


def _make_response(
    status_code: int = 200,
    json_body: Any = None,
    text_body: str = "",
    headers: dict[str, str] | None = None,
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.headers = headers or {}
    resp.text = text_body or (json.dumps(json_body) if json_body is not None else "")
    if json_body is not None:
        resp.json.return_value = json_body
    else:
        resp.json.side_effect = ValueError("No JSON body")
    return resp


def _sample_service_desks(base_url: str = BASE_URL) -> dict[str, Any]:
    return {
        "size": 2,
        "start": 0,
        "limit": 50,
        "isLastPage": True,
        "values": [
            {
                "id": "10",
                "projectId": "10010",
                "projectKey": "IT",
                "projectName": "IT Help Desk",
                "_links": {"self": f"{base_url}/rest/servicedeskapi/servicedesk/10"},
            },
            {
                "id": "20",
                "projectId": "10020",
                "projectKey": "HR",
                "projectName": "HR Service Desk",
                "_links": {"self": f"{base_url}/rest/servicedeskapi/servicedesk/20"},
            },
        ],
    }


def _sample_request_types(sd_id: str = "10") -> dict[str, Any]:
    return {
        "size": 2,
        "start": 0,
        "limit": 50,
        "isLastPage": True,
        "values": [
            {
                "id": "101",
                "serviceDeskId": sd_id,
                "name": "Get IT help",
                "description": "General IT support requests",
                "issueTypeId": "10001",
            },
            {
                "id": "102",
                "serviceDeskId": sd_id,
                "name": "VPN Access",
                "description": "Request VPN credentials",
                "issueTypeId": "10002",
            },
        ],
    }


def _sample_jira_search_issue(
    *,
    issue_key: str = "IT-42",
    issue_id: str = "50042",
    created_iso: str = "2025-01-01T00:00:00.000+0000",
    updated_iso: str = "2025-01-02T00:00:00.000+0000",
    summary: str = "Cannot connect to corporate VPN",
) -> dict[str, Any]:
    return {
        "id": issue_id,
        "key": issue_key,
        "fields": {
            "summary": summary,
            "created": created_iso,
            "updated": updated_iso,
        },
    }


def _sample_request(
    *,
    base_url: str = BASE_URL,
    issue_key: str = "IT-42",
    issue_id: str = "50042",
    sd_id: str = "10",
    rt_id: str = "101",
    summary: str = "Cannot connect to corporate VPN",
    description: Any = "Getting TLS handshake timeout since Monday.",
    created_ms: int = 1_735_689_600_000,  # 2025-01-01T00:00:00Z
    status_ms: int = 1_735_776_000_000,  # 2025-01-02T00:00:00Z
    status: str = "Waiting for support",
    status_category: str = "INDETERMINATE",
) -> dict[str, Any]:
    return {
        "issueId": issue_id,
        "issueKey": issue_key,
        "requestTypeId": rt_id,
        "serviceDeskId": sd_id,
        "createdDate": {
            "iso8601": datetime.fromtimestamp(
                created_ms / 1000, tz=timezone.utc
            ).isoformat(),
            "epochMillis": created_ms,
        },
        "reporter": {
            "accountId": "acc-1",
            "emailAddress": "alice@acme.com",
            "displayName": "Alice Requester",
        },
        "requestFieldValues": [
            {"fieldId": "summary", "label": "Summary", "value": summary},
            {"fieldId": "description", "label": "Description", "value": description},
            {
                "fieldId": "customfield_10050",
                "label": "Impact",
                "value": {"value": "High"},
            },
            {"fieldId": "customfield_empty", "label": "Empty Field", "value": None},
        ],
        "currentStatus": {
            "status": status,
            "statusCategory": status_category,
            "statusDate": {
                "iso8601": datetime.fromtimestamp(
                    status_ms / 1000, tz=timezone.utc
                ).isoformat(),
                "epochMillis": status_ms,
            },
        },
        "_links": {
            "web": f"{base_url}/servicedesk/customer/portal/{sd_id}/{issue_key}",
            "agent": f"{base_url}/browse/{issue_key}",
            "self": f"{base_url}/rest/servicedeskapi/request/{issue_key}",
        },
    }


def _sample_comments(
    *,
    public_ms: int = 1_735_862_400_000,  # 2025-01-03T00:00:00Z
    internal_ms: int = 1_735_948_800_000,  # 2025-01-04T00:00:00Z
) -> dict[str, Any]:
    return {
        "size": 3,
        "start": 0,
        "limit": 50,
        "isLastPage": True,
        "values": [
            {
                "id": "c-1",
                "body": "Please reset your WireGuard profile and retry.",
                "public": True,
                "author": {
                    "displayName": "Bob Agent",
                    "emailAddress": "bob@acme.com",
                },
                "created": {
                    "iso8601": datetime.fromtimestamp(
                        public_ms / 1000, tz=timezone.utc
                    ).isoformat(),
                    "epochMillis": public_ms,
                },
            },
            {
                "id": "c-2",
                "body": "INTERNAL: Suspect firewall rule misconfiguration on gw-eu-2.",
                "public": False,
                "author": {
                    "displayName": "Carol SecOps",
                    "emailAddress": "carol@acme.com",
                },
                "created": {
                    "iso8601": datetime.fromtimestamp(
                        internal_ms / 1000, tz=timezone.utc
                    ).isoformat(),
                    "epochMillis": internal_ms,
                },
            },
            {
                "id": "c-3",
                "body": "Automated SLA reminder.",
                "public": True,
                "author": {
                    "displayName": "Automation Bot",
                    "emailAddress": "bot@acme.com",
                },
                "created": {
                    "iso8601": datetime.fromtimestamp(
                        public_ms / 1000, tz=timezone.utc
                    ).isoformat(),
                    "epochMillis": public_ms,
                },
            },
        ],
    }


def _drain_checkpoint(
    connector: JiraServiceManagementConnector,
    start: float,
    end: float,
) -> tuple[
    list[Document],
    list[HierarchyNode],
    list[ConnectorFailure],
    list[JiraServiceManagementCheckpoint],
]:
    docs: list[Document] = []
    nodes: list[HierarchyNode] = []
    failures: list[ConnectorFailure] = []
    checkpoints: list[JiraServiceManagementCheckpoint] = []

    checkpoint = connector.build_dummy_checkpoint()
    while checkpoint.has_more:
        gen = connector.load_from_checkpoint(start, end, checkpoint)
        try:
            while True:
                item = next(gen)
                if isinstance(item, Document):
                    docs.append(item)
                elif isinstance(item, HierarchyNode):
                    nodes.append(item)
                elif isinstance(item, ConnectorFailure):
                    failures.append(item)
        except StopIteration as stop:
            checkpoint = connector.validate_checkpoint_json(
                stop.value.model_dump_json()
            )
            checkpoints.append(checkpoint)

    return docs, nodes, failures, checkpoints


def test_connector_interfaces_and_registry() -> None:
    assert DocumentSource.JIRA_SERVICE_MANAGEMENT.value == "jira_service_management"
    assert DocumentSource.JIRA_SERVICE_MANAGEMENT in CONNECTOR_CLASS_MAP

    mapping = CONNECTOR_CLASS_MAP[DocumentSource.JIRA_SERVICE_MANAGEMENT]
    assert mapping.class_name == "JiraServiceManagementConnector"
    assert mapping.config_class is JiraServiceManagementConnectorConfig

    assert issubclass(JiraServiceManagementConnector, CheckpointedConnector)
    assert issubclass(JiraServiceManagementConnector, LoadConnector)
    assert issubclass(JiraServiceManagementConnector, PollConnector)
    assert issubclass(JiraServiceManagementConnector, SlimConnector)
    assert JiraServiceManagementConnector.slim_listing_honors_indexing_start is False

    # Mirror Onyx's test_connector_config_models invariant strictly.
    params = {
        p.name: p
        for p in inspect.signature(
            JiraServiceManagementConnector.__init__
        ).parameters.values()
        if p.name != "self"
    }
    fields = JiraServiceManagementConnectorConfig.model_fields
    type_hints = typing.get_type_hints(JiraServiceManagementConnector.__init__)
    assert fields.keys() == params.keys()
    for name, param in params.items():
        assert fields[name].annotation == type_hints[name], name
        if param.default is param.empty:
            assert fields[name].is_required(), name
        else:
            assert not fields[name].is_required(), name
            assert (
                fields[name].get_default(call_default_factory=True) == param.default
            ), name

    assert (
        JiraServiceManagementConnectorConfig.credential_binding_class()
        is JiraServiceManagementCredentialBinding
    )


def test_atlassian_credential_family_codec() -> None:
    assert DocumentSource.JIRA_SERVICE_MANAGEMENT in FAMILY_CREDENTIAL_CODECS
    source_creds = {
        JSM_USER_EMAIL_KEY: "agent@acme.com",
        JSM_API_TOKEN_KEY: "secret-token-123",
    }
    stored = to_stored_credential_json(
        DocumentSource.JIRA_SERVICE_MANAGEMENT, source_creds, None
    )
    round_tripped = to_source_credential_json(
        DocumentSource.JIRA_SERVICE_MANAGEMENT, stored
    )
    assert round_tripped == source_creds

    # Also verify cross-source sharing from a Jira credential.
    from_jira = to_stored_credential_json(
        DocumentSource.JIRA,
        {"jira_user_email": "agent@acme.com", "jira_api_token": "secret-token-123"},
        None,
    )
    assert (
        to_source_credential_json(DocumentSource.JIRA_SERVICE_MANAGEMENT, from_jira)
        == source_creds
    )


def test_client_enforces_https_and_ssrf_adapter_ordering() -> None:
    # Plaintext HTTP must be rejected because Basic / Bearer credentials are sent.
    with pytest.raises(ConnectorValidationError, match="https"):
        JsmClient(
            base_url="http://acme.atlassian.net",
            api_token="tok-plain",
            user_email="agent@acme.com",
        )

    # Verify mount_ssrf_guard runs AFTER session.mount(api_base, ...) so the
    # resolved adapter for api_base is _SSRFGuardAdapter preserving _RETRY.
    with patch(
        "onyx.connectors.jira_service_management.client.validate_connector_url"
    ) as mock_val:
        client = JsmClient(
            base_url=BASE_URL,
            api_token="tok-cloud",
            user_email="agent@acme.com",
        )
        mock_val.assert_called_once_with(BASE_URL, https_only=True)

        adapter = client._session.get_adapter(f"{BASE_URL}/rest/servicedeskapi/info")
        assert isinstance(adapter, _SSRFGuardAdapter)
        assert adapter.max_retries is _RETRY

    # Scoped token lookup must pass an SSRF-guarded session to scoped_url.
    with (
        patch("onyx.connectors.jira_service_management.client.validate_connector_url"),
        patch(
            "onyx.connectors.jira_service_management.client.scoped_url",
            return_value="https://api.atlassian.com/ex/jira/cloud-123",
        ) as mock_scoped,
    ):
        scoped_client = JsmClient(
            base_url=BASE_URL,
            api_token="tok-scoped",
            user_email="agent@acme.com",
            scoped_token=True,
        )
        assert mock_scoped.call_count == 1
        passed_session = mock_scoped.call_args[0][2]
        assert isinstance(
            passed_session.get_adapter(f"{BASE_URL}/_edge/tenant_info"),
            _SSRFGuardAdapter,
        )
        assert (
            scoped_client.api_root
            == "https://api.atlassian.com/ex/jira/cloud-123/rest/servicedeskapi"
        )
        scoped_adapter = scoped_client._session.get_adapter(scoped_client.api_root)
        assert isinstance(scoped_adapter, _SSRFGuardAdapter)
        assert scoped_adapter.max_retries is _RETRY


def test_client_auth_modes_and_error_translation_including_429() -> None:
    assert _RETRY.raise_on_status is False

    with patch("onyx.connectors.jira_service_management.client.validate_connector_url"):
        cloud_client = JsmClient(
            base_url=BASE_URL,
            api_token="tok-cloud",
            user_email="agent@acme.com",
        )
        assert cloud_client._session.auth == ("agent@acme.com", "tok-cloud")
        assert "Authorization" not in cloud_client._session.headers
        assert cloud_client.jira_api_root == f"{BASE_URL}/rest/api/3"

        # Server/DC Bearer PAT
        dc_client = JsmClient(
            base_url=BASE_URL,
            api_token="tok-dc",
            user_email=None,
        )
        assert dc_client._session.auth is None
        assert dc_client._session.headers["Authorization"] == "Bearer tok-dc"
        assert dc_client.jira_api_root == f"{BASE_URL}/rest/api/2"

        # 401 -> CredentialExpiredError
        with patch.object(
            dc_client._session,
            "get",
            return_value=_make_response(401, {"errorMessage": "Unauthorized"}),
        ):
            with pytest.raises(CredentialExpiredError):
                dc_client.get_info()

        # 403 -> InsufficientPermissionsError
        with patch.object(
            dc_client._session,
            "get",
            return_value=_make_response(403, {"errorMessage": "Forbidden"}),
        ):
            with pytest.raises(InsufficientPermissionsError):
                dc_client.get_info()

        # 429 response after retry exhaustion preserves status_code=429
        with patch.object(
            dc_client._session,
            "get",
            return_value=_make_response(429, {"errorMessage": "Rate limit exceeded"}),
        ):
            with pytest.raises(JsmApiError) as exc_info:
                dc_client.get_info()
            assert exc_info.value.status_code == 429

        # RetryError carrying 429 text also preserves status_code=429
        with patch.object(
            dc_client._session,
            "get",
            side_effect=requests.exceptions.RetryError(
                "Max retries exceeded: too many 429 error responses"
            ),
        ):
            with pytest.raises(JsmApiError) as retry_exc:
                dc_client.get_info()
            assert retry_exc.value.status_code == 429

        # Timeout -> JsmApiError
        with patch.object(
            dc_client._session, "get", side_effect=requests.Timeout("timed out")
        ):
            with pytest.raises(JsmApiError, match="timed out"):
                dc_client.get_info()

        # Malformed JSON -> JsmApiError
        with patch.object(
            dc_client._session,
            "get",
            return_value=_make_response(200, json_body=None, text_body="not-json"),
        ):
            with pytest.raises(JsmApiError, match="invalid JSON"):
                dc_client.get_info()


def test_checkpointed_load_public_comments_and_site_qualified_hierarchy() -> None:
    connector = JiraServiceManagementConnector(
        jsm_base_url=BASE_URL,
        project_keys=["IT"],
        comment_email_blacklist=["bot@acme.com"],
        include_internal_comments=False,
    )

    with patch("onyx.connectors.jira_service_management.client.validate_connector_url"):
        connector.load_credentials(
            {JSM_USER_EMAIL_KEY: "agent@acme.com", JSM_API_TOKEN_KEY: "tok"}
        )

    assert connector._client is not None
    req_it_42 = _sample_request(
        issue_key="IT-42",
        description={
            "type": "doc",
            "version": 1,
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": "VPN fails with TLS error."}],
                }
            ],
        },
    )

    comment_params_seen: list[dict[str, Any]] = []

    def fake_get(
        url: str, params: dict[str, Any] | None = None, **_kwargs: Any
    ) -> MagicMock:
        params = params or {}
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, _sample_service_desks())
        if url.endswith("/rest/servicedeskapi/servicedesk/10/requesttype"):
            return _make_response(200, _sample_request_types("10"))
        if url.endswith("/rest/api/3/search/jql"):
            assert 'project = "IT"' in str(params.get("jql"))
            return _make_response(
                200,
                {
                    "issues": [
                        _sample_jira_search_issue(issue_key="IT-42", issue_id="50042"),
                        _sample_jira_search_issue(issue_key="IT-99", issue_id="50099"),
                    ],
                    "isLast": True,
                },
            )
        if url.endswith("/rest/servicedeskapi/request/IT-42"):
            return _make_response(200, req_it_42)
        if url.endswith("/rest/servicedeskapi/request/IT-99"):
            # Internal non-customer-request issue inside the JSM project
            return _make_response(404, {"errorMessage": "Not a customer request"})
        if url.endswith("/rest/servicedeskapi/request/IT-42/comment"):
            comment_params_seen.append(dict(params))
            return _make_response(200, _sample_comments())
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(connector._client._session, "get", side_effect=fake_get):
        docs, nodes, failures, checkpoints = _drain_checkpoint(
            connector, start=0.0, end=2_000_000_000.0
        )

    assert not failures
    assert len(checkpoints) >= 1
    assert checkpoints[-1].has_more is False
    assert len(docs) == 1

    # Hierarchy nodes are site-qualified so separate JSM sites cannot collide.
    expected_sd_node = "jsm:https://acme.atlassian.net:servicedesk:10"
    expected_rt_node = "jsm:https://acme.atlassian.net:requesttype:10:101"
    node_types = {n.raw_node_id: (n.node_type, n.raw_parent_id) for n in nodes}
    assert node_types[expected_sd_node] == (HierarchyNodeType.PROJECT, None)
    assert node_types[expected_rt_node] == (HierarchyNodeType.FOLDER, expected_sd_node)

    # Confirm a different JSM site yields distinct node IDs for the same desk ID.
    other_connector = JiraServiceManagementConnector(jsm_base_url=OTHER_BASE_URL)
    other_nodes = list(
        other_connector._yield_service_desk_node(
            connector._get_service_desk("10"), set()
        )
    )
    assert other_nodes[0].raw_node_id == "jsm:https://beta.atlassian.net:servicedesk:10"
    assert other_nodes[0].raw_node_id != expected_sd_node

    doc = docs[0]
    assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert doc.id == f"{BASE_URL}/browse/IT-42"
    assert doc.semantic_identifier == "IT-42: Cannot connect to corporate VPN"
    assert doc.parent_hierarchy_raw_node_id == expected_rt_node
    assert doc.metadata["project"] == "IT"
    assert doc.metadata["project_name"] == "IT Help Desk"
    assert doc.metadata["service_desk_id"] == "10"
    assert doc.metadata["request_type"] == "Get IT help"
    assert doc.metadata["status"] == "Waiting for support"
    assert doc.metadata["reporter_email"] == "alice@acme.com"
    assert (
        doc.metadata["portal_url"] == f"{BASE_URL}/servicedesk/customer/portal/10/IT-42"
    )

    # Public-only comment enforcement & blacklist
    assert comment_params_seen
    assert comment_params_seen[0]["public"] == "true"
    assert comment_params_seen[0]["internal"] == "false"
    body_text = doc.sections[0].text
    assert body_text is not None
    assert "VPN fails with TLS error." in body_text
    assert "Impact: High" in body_text
    assert "Please reset your WireGuard profile and retry." in body_text
    assert "INTERNAL: Suspect firewall rule" not in body_text
    assert "Automated SLA reminder." not in body_text


def test_dc_project_wide_enumeration_and_internal_comments_opt_in() -> None:
    connector = JiraServiceManagementConnector(
        jsm_base_url=BASE_URL,
        service_desk_ids=["10"],
        request_type_names=["VPN Access"],
        include_internal_comments=True,
    )

    with patch("onyx.connectors.jira_service_management.client.validate_connector_url"):
        connector.load_credentials({JSM_API_TOKEN_KEY: "pat-only-dc"})

    assert connector._client is not None
    req_other = _sample_request(
        issue_key="IT-1", issue_id="1", rt_id="101", summary="Other"
    )
    req_vpn = _sample_request(
        issue_key="IT-2", issue_id="2", rt_id="102", summary="Need VPN"
    )

    def fake_get(
        url: str, params: dict[str, Any] | None = None, **_kwargs: Any
    ) -> MagicMock:
        params = params or {}
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, _sample_service_desks())
        if url.endswith("/rest/servicedeskapi/servicedesk/10/requesttype"):
            return _make_response(200, _sample_request_types("10"))
        if url.endswith("/rest/api/2/search"):
            # Data Center uses project-wide v2 JQL search, not user-scoped /request.
            assert 'project = "IT"' in str(params.get("jql"))
            return _make_response(
                200,
                {
                    "startAt": 0,
                    "maxResults": 50,
                    "total": 2,
                    "issues": [
                        _sample_jira_search_issue(issue_key="IT-1", issue_id="1"),
                        _sample_jira_search_issue(issue_key="IT-2", issue_id="2"),
                    ],
                },
            )
        if url.endswith("/rest/servicedeskapi/request/IT-1"):
            return _make_response(200, req_other)
        if url.endswith("/rest/servicedeskapi/request/IT-2"):
            return _make_response(200, req_vpn)
        if url.endswith("/rest/servicedeskapi/request/IT-2/comment"):
            assert params.get("internal") == "true"
            return _make_response(200, _sample_comments())
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(connector._client._session, "get", side_effect=fake_get):
        batches = list(connector.load_from_state())
    docs = [item for batch in batches for item in batch if isinstance(item, Document)]
    assert len(docs) == 1
    assert docs[0].metadata["key"] == "IT-2"
    assert docs[0].metadata["request_type"] == "VPN Access"
    vpn_text = docs[0].sections[0].text
    assert vpn_text is not None
    assert "INTERNAL: Suspect firewall rule" in vpn_text
    assert "[Internal Note]" in vpn_text


def test_poll_captures_issue_field_edits_comment_updates_and_yields_empty_batches() -> (
    None
):
    connector = JiraServiceManagementConnector(
        jsm_base_url=BASE_URL,
        service_desk_ids=["10"],
        include_internal_comments=False,
    )

    with patch("onyx.connectors.jira_service_management.client.validate_connector_url"):
        connector.load_credentials(
            {JSM_USER_EMAIL_KEY: "agent@acme.com", JSM_API_TOKEN_KEY: "tok"}
        )

    assert connector._client is not None
    old_ms = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    in_window_comment_ms = int(
        datetime(2025, 1, 3, 12, 0, tzinfo=timezone.utc).timestamp() * 1000
    )

    # Page 1: untouched old ticket -> produces 0 matching docs in window -> triggers yield []
    req_old = _sample_request(
        issue_key="IT-10", issue_id="10", created_ms=old_ms, status_ms=old_ms
    )
    # Page 2: IT-11 updated via comment; IT-12 updated ONLY via Jira issue `updated` field
    req_commented = _sample_request(
        issue_key="IT-11", issue_id="11", created_ms=old_ms, status_ms=old_ms
    )
    req_field_edited = _sample_request(
        issue_key="IT-12", issue_id="12", created_ms=old_ms, status_ms=old_ms
    )

    def fake_get(
        url: str, params: dict[str, Any] | None = None, **_kwargs: Any
    ) -> MagicMock:
        params = params or {}
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, _sample_service_desks())
        if url.endswith("/rest/servicedeskapi/servicedesk/10/requesttype"):
            return _make_response(200, _sample_request_types("10"))
        if url.endswith("/rest/api/3/search/jql"):
            if not params.get("nextPageToken"):
                return _make_response(
                    200,
                    {
                        "issues": [
                            _sample_jira_search_issue(
                                issue_key="IT-10",
                                issue_id="10",
                                created_iso="2024-01-01T00:00:00.000+0000",
                                updated_iso="2024-01-01T00:00:00.000+0000",
                            )
                        ],
                        "nextPageToken": "page-2-tok",
                        "isLast": False,
                    },
                )
            return _make_response(
                200,
                {
                    "issues": [
                        _sample_jira_search_issue(
                            issue_key="IT-11",
                            issue_id="11",
                            created_iso="2024-01-01T00:00:00.000+0000",
                            updated_iso="2024-01-01T00:00:00.000+0000",
                        ),
                        _sample_jira_search_issue(
                            issue_key="IT-12",
                            issue_id="12",
                            created_iso="2024-01-01T00:00:00.000+0000",
                            # Field edit inside window with no status change or comment!
                            updated_iso="2025-01-04T09:00:00.000+0000",
                        ),
                    ],
                    "isLast": True,
                },
            )
        if url.endswith("/rest/servicedeskapi/request/IT-10"):
            return _make_response(200, req_old)
        if url.endswith("/rest/servicedeskapi/request/IT-11"):
            return _make_response(200, req_commented)
        if url.endswith("/rest/servicedeskapi/request/IT-12"):
            return _make_response(200, req_field_edited)
        if url.endswith("/rest/servicedeskapi/request/IT-10/comment"):
            return _make_response(
                200,
                {"size": 0, "start": 0, "limit": 50, "isLastPage": True, "values": []},
            )
        if url.endswith("/rest/servicedeskapi/request/IT-11/comment"):
            return _make_response(200, _sample_comments(public_ms=in_window_comment_ms))
        if url.endswith("/rest/servicedeskapi/request/IT-12/comment"):
            return _make_response(
                200,
                {"size": 0, "start": 0, "limit": 50, "isLastPage": True, "values": []},
            )
        raise AssertionError(f"Unexpected URL: {url}")

    window_start = datetime(2025, 1, 2, tzinfo=timezone.utc).timestamp()
    window_end = datetime(2025, 1, 5, tzinfo=timezone.utc).timestamp()

    with patch.object(connector._client._session, "get", side_effect=fake_get):
        batches = list(connector.poll_source(window_start, window_end))
        # Page 1 yielded an empty batch so callers can check stop signals.
        assert batches[0] == []
        docs = [
            item for batch in batches for item in batch if isinstance(item, Document)
        ]
        assert [d.metadata["key"] for d in docs] == ["IT-11", "IT-12"]

        # Slim listing returns all live requests in scope (ignoring start/end so
        # comment-updated tickets like IT-11 are never dropped during pruning).
        slim_batches = list(
            connector.retrieve_all_slim_docs(start=window_start, end=window_end)
        )
        slim_ids = [
            item.id
            for batch in slim_batches
            for item in batch
            if isinstance(item, SlimDocument)
        ]
        assert slim_ids == [
            f"{BASE_URL}/browse/IT-10",
            f"{BASE_URL}/browse/IT-11",
            f"{BASE_URL}/browse/IT-12",
        ]
        slim_parents = {
            item.parent_hierarchy_raw_node_id
            for batch in slim_batches
            for item in batch
            if isinstance(item, SlimDocument)
        }
        assert slim_parents == {"jsm:https://acme.atlassian.net:requesttype:10:101"}


def test_slim_listing_yields_empty_batch_when_page_has_no_matching_requests() -> None:
    connector = JiraServiceManagementConnector(
        jsm_base_url=BASE_URL,
        service_desk_ids=["10"],
        request_type_names=["VPN Access"],
    )

    with patch("onyx.connectors.jira_service_management.client.validate_connector_url"):
        connector.load_credentials(
            {JSM_USER_EMAIL_KEY: "agent@acme.com", JSM_API_TOKEN_KEY: "tok"}
        )

    assert connector._client is not None

    def fake_get(
        url: str, params: dict[str, Any] | None = None, **_kwargs: Any
    ) -> MagicMock:
        params = params or {}
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, _sample_service_desks())
        if url.endswith("/rest/servicedeskapi/servicedesk/10/requesttype"):
            return _make_response(200, _sample_request_types("10"))
        if url.endswith("/rest/api/3/search/jql"):
            return _make_response(
                200,
                {
                    "issues": [
                        _sample_jira_search_issue(issue_key="IT-50", issue_id="50")
                    ],
                    "isLast": True,
                },
            )
        if url.endswith("/rest/servicedeskapi/request/IT-50"):
            return _make_response(
                200, _sample_request(issue_key="IT-50", issue_id="50", rt_id="101")
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(connector._client._session, "get", side_effect=fake_get):
        slim_batches = list(connector.retrieve_all_slim_docs())
    assert slim_batches == [[]]


@pytest.mark.parametrize(
    "old, new, expected_directions",
    [
        # Both empty -> specific project keys narrows scope.
        (
            {"jsm_base_url": BASE_URL},
            {"jsm_base_url": BASE_URL, "project_keys": ["IT"]},
            {"project_keys": ScopeDirection.NARROW},
        ),
        # Specific service desk ID -> both empty widens to all desks.
        (
            {"jsm_base_url": BASE_URL, "service_desk_ids": ["10"]},
            {"jsm_base_url": BASE_URL},
            {"service_desk_ids": ScopeDirection.WIDEN},
        ),
        # Adding project_keys while service_desk_ids is already set WIDENS the union.
        (
            {"jsm_base_url": BASE_URL, "service_desk_ids": ["10"]},
            {
                "jsm_base_url": BASE_URL,
                "service_desk_ids": ["10"],
                "project_keys": ["HR"],
            },
            {"project_keys": ScopeDirection.WIDEN},
        ),
        # Removing project_keys while service_desk_ids stays set NARROWS the union.
        (
            {
                "jsm_base_url": BASE_URL,
                "service_desk_ids": ["10"],
                "project_keys": ["HR"],
            },
            {"jsm_base_url": BASE_URL, "service_desk_ids": ["10"]},
            {"project_keys": ScopeDirection.NARROW},
        ),
        # Switching from service_desk_ids to project_keys is BOTH (backfill + prune).
        (
            {"jsm_base_url": BASE_URL, "service_desk_ids": ["10"]},
            {"jsm_base_url": BASE_URL, "project_keys": ["IT"]},
            {
                "service_desk_ids": ScopeDirection.BOTH,
                "project_keys": ScopeDirection.BOTH,
            },
        ),
        # Adding another project key widens.
        (
            {"jsm_base_url": BASE_URL, "project_keys": ["IT"]},
            {"jsm_base_url": BASE_URL, "project_keys": ["IT", "HR"]},
            {"project_keys": ScopeDirection.WIDEN},
        ),
    ],
)
def test_combined_desk_scope_planning_rule(
    old: dict[str, Any],
    new: dict[str, Any],
    expected_directions: dict[str, ScopeDirection],
) -> None:
    changes = classify_config_change(
        JiraServiceManagementConnectorConfig,
        old,
        new,
        source_change_override(DocumentSource.JIRA_SERVICE_MANAGEMENT, old, new),
    )
    actual = {c.field_name: c.scope_direction for c in changes}
    assert actual == expected_directions


def test_validate_connector_settings_and_missing_credentials() -> None:
    connector = JiraServiceManagementConnector(
        jsm_base_url=BASE_URL,
        project_keys=["NONEXISTENT"],
    )
    with pytest.raises(ConnectorMissingCredentialError):
        connector.validate_connector_settings()

    with patch("onyx.connectors.jira_service_management.client.validate_connector_url"):
        connector.load_credentials(
            {JSM_USER_EMAIL_KEY: "agent@acme.com", JSM_API_TOKEN_KEY: "tok"}
        )

    assert connector._client is not None

    def fake_get(url: str, **_kwargs: Any) -> MagicMock:
        if url.endswith("/rest/servicedeskapi/info"):
            return _make_response(200, {"version": "5.12.0", "isLicensedForUse": True})
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, _sample_service_desks())
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(connector._client._session, "get", side_effect=fake_get):
        with pytest.raises(ConnectorValidationError, match="NONEXISTENT"):
            connector.validate_connector_settings()
