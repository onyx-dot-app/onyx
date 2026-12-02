from typing import Any
from unittest.mock import MagicMock, create_autospec, patch

import pytest
import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.credential_families import (
    is_credential_usable_for_source,
    to_source_credential_json,
    to_stored_credential_json,
)
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
)
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
    JsmCheckpoint,
)
from onyx.connectors.jira_service_management.models import (
    JsmComment,
    JsmCustomerRequest,
    JsmServiceDesk,
)
from onyx.connectors.jira_service_management.source_operations import (
    JsmApiError,
    JsmSourceOperations,
    JsmTimeoutError,
)
from onyx.connectors.models import (
    ConnectorFailure,
    Document,
    HierarchyNode,
    SlimDocument,
    TextSection,
)

_BASE_URL = "https://acme.atlassian.net"
_CLOUD_CREDS = {
    "jsm_user_email": "agent@acme.com",
    "jsm_api_token": "secret-token",
}
_DC_CREDS = {
    "jsm_api_token": "pat-token",
}


def _desk(
    desk_id: str = "1", key: str = "ITSM", name: str = "IT Help Desk"
) -> JsmServiceDesk:
    return JsmServiceDesk.model_validate(
        {
            "id": desk_id,
            "projectId": f"100{desk_id}",
            "projectKey": key,
            "projectName": name,
            "_links": {"web": f"{_BASE_URL}/servicedesk/customer/portal/{desk_id}"},
        }
    )


def _request(
    issue_key: str = "ITSM-10",
    desk_id: str = "1",
    summary: str = "VPN drops every 10 minutes",
    description: Any = "Whenever I switch Wi-Fi, VPN disconnects.",
    created_ms: int = 1_700_000_000_000,
    status_ms: int = 1_700_010_000_000,
) -> JsmCustomerRequest:
    return JsmCustomerRequest.model_validate(
        {
            "issueId": "5001",
            "issueKey": issue_key,
            "serviceDeskId": desk_id,
            "requestTypeId": "101",
            "createdDate": {"epochMillis": created_ms},
            "currentStatus": {
                "status": "Waiting for support",
                "statusCategory": "INDETERMINATE",
                "statusDate": {"epochMillis": status_ms},
            },
            "reporter": {
                "displayName": "Alice Requester",
                "emailAddress": "alice@acme.com",
            },
            "participants": [
                {"displayName": "Bob Watcher", "emailAddress": "bob@acme.com"}
            ],
            "requestType": {"id": "101", "name": "Get IT help"},
            "requestFieldValues": [
                {"fieldId": "summary", "label": "Summary", "value": summary},
                {
                    "fieldId": "description",
                    "label": "Description",
                    "value": description,
                },
                {
                    "fieldId": "priority",
                    "label": "Priority",
                    "value": {"name": "High"},
                },
            ],
            "_links": {
                "web": f"{_BASE_URL}/servicedesk/customer/portal/{desk_id}/{issue_key}",
                "agent": f"{_BASE_URL}/browse/{issue_key}",
            },
        }
    )


def test_config_normalizes_fields() -> None:
    cfg = JiraServiceManagementConnectorConfig(
        jsm_base_url="https://acme.atlassian.net/ ",
        service_desk_project_key="   ",
        comment_email_blacklist=[" Bot@Acme.com ", ""],
    )
    assert cfg.jsm_base_url == "https://acme.atlassian.net"
    assert cfg.service_desk_project_key is None
    assert cfg.comment_email_blacklist == ["bot@acme.com"]


def test_atlassian_credential_family_sharing() -> None:
    stored = to_stored_credential_json(
        DocumentSource.JIRA_SERVICE_MANAGEMENT, _CLOUD_CREDS, None
    )
    assert is_credential_usable_for_source(
        DocumentSource.JIRA_SERVICE_MANAGEMENT, stored, DocumentSource.JIRA
    )
    assert to_source_credential_json(DocumentSource.JIRA, stored) == {
        "jira_user_email": "agent@acme.com",
        "jira_api_token": "secret-token",
    }

    dc_stored = to_stored_credential_json(
        DocumentSource.JIRA_SERVICE_MANAGEMENT, _DC_CREDS, None
    )
    assert to_source_credential_json(
        DocumentSource.JIRA_SERVICE_MANAGEMENT, dc_stored
    ) == {"jsm_api_token": "pat-token"}


def test_connector_indexes_requests_filters_internal_and_blacklisted_comments() -> None:
    connector = JiraServiceManagementConnector(
        jsm_base_url=_BASE_URL,
        service_desk_project_key="itsm",
        include_internal_comments=False,
        comment_email_blacklist=["bot@acme.com"],
    )
    connector.load_credentials(_CLOUD_CREDS)

    ops = create_autospec(JsmSourceOperations, instance=True)
    ops.list_service_desks.return_value = [_desk("1", "ITSM", "IT Help Desk")]
    ops.iterate_requests.return_value = iter([[_request()]])
    ops.list_request_comments.return_value = [
        JsmComment.model_validate(
            {
                "id": "1",
                "body": "Public agent reply",
                "public": True,
                "author": {"displayName": "Agent", "emailAddress": "agent@acme.com"},
            }
        ),
        JsmComment.model_validate(
            {
                "id": "2",
                "body": "Confidential internal note",
                "public": False,
                "author": {"displayName": "Agent", "emailAddress": "agent@acme.com"},
            }
        ),
        JsmComment.model_validate(
            {
                "id": "3",
                "body": "Automated SLA warning",
                "public": True,
                "author": {"displayName": "SLA Bot", "emailAddress": "bot@acme.com"},
            }
        ),
    ]
    connector._ops = ops

    gen = connector.load_from_checkpoint(
        start=0,
        end=2_000_000_000,
        checkpoint=JsmCheckpoint(has_more=True),
    )
    emitted: list[Any] = []
    try:
        while True:
            emitted.append(next(gen))
    except StopIteration as stop:
        final_cp = stop.value

    assert not final_cp.has_more
    assert isinstance(emitted[0], HierarchyNode)
    assert emitted[0].display_name == "IT Help Desk"

    doc = emitted[1]
    assert isinstance(doc, Document)
    assert doc.id == f"{_BASE_URL}/browse/ITSM-10"
    assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert doc.semantic_identifier == "ITSM-10: VPN drops every 10 minutes"
    assert doc.metadata["project_key"] == "ITSM"
    assert doc.metadata["request_type"] == "Get IT help"
    assert doc.metadata["status"] == "Waiting for support"
    assert doc.primary_owners is not None
    assert doc.primary_owners[0].email == "alice@acme.com"
    assert doc.secondary_owners is not None
    assert doc.secondary_owners[0].email == "bob@acme.com"

    combined_text = "\n".join(s.text for s in doc.sections)
    assert "Whenever I switch Wi-Fi, VPN disconnects." in combined_text
    assert "Priority: High" in combined_text
    assert "Public agent reply" in combined_text
    assert "Confidential internal note" not in combined_text
    assert "Automated SLA warning" not in combined_text


def test_connector_includes_internal_comments_and_adf_body_when_enabled() -> None:
    connector = JiraServiceManagementConnector(
        jsm_base_url=_BASE_URL,
        include_internal_comments=True,
    )
    connector.load_credentials(_CLOUD_CREDS)

    adf_desc = {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": "Laptop cannot boot"}],
            }
        ],
    }

    ops = create_autospec(JsmSourceOperations, instance=True)
    ops.list_service_desks.return_value = [_desk()]
    ops.iterate_requests.return_value = iter([[_request(description=adf_desc)]])
    ops.list_request_comments.return_value = [
        JsmComment.model_validate(
            {
                "id": "2",
                "body": "Escalated to Tier 2 hardware team",
                "public": False,
                "author": {"displayName": "Tier1", "emailAddress": "t1@acme.com"},
            }
        )
    ]
    connector._ops = ops

    docs = [
        item
        for item in connector.load_from_checkpoint(
            0, 2_000_000_000, JsmCheckpoint(has_more=True)
        )
        if isinstance(item, Document)
    ]
    assert len(docs) == 1
    combined = "\n".join(
        s.text for s in docs[0].sections if isinstance(s, TextSection) and s.text
    )
    assert "Laptop cannot boot" in combined
    assert "Escalated to Tier 2 hardware team" in combined


def test_connector_checkpoints_across_multiple_service_desks() -> None:
    connector = JiraServiceManagementConnector(jsm_base_url=_BASE_URL)
    connector.load_credentials(_CLOUD_CREDS)

    ops = create_autospec(JsmSourceOperations, instance=True)
    ops.list_service_desks.return_value = [
        _desk("1", "ITSM", "IT"),
        _desk("2", "HR", "HR Help"),
    ]
    ops.iterate_requests.side_effect = [
        iter([[_request("ITSM-1", "1")]]),
        iter([[_request("HR-1", "2")]]),
    ]
    ops.list_request_comments.return_value = []
    connector._ops = ops

    gen1 = connector.load_from_checkpoint(
        0, 2_000_000_000, JsmCheckpoint(has_more=True)
    )
    batch1 = []
    try:
        while True:
            batch1.append(next(gen1))
    except StopIteration as stop:
        cp1 = stop.value

    assert cp1.has_more
    assert cp1.service_desk_ids == ["2"]
    assert any(isinstance(x, Document) and x.id.endswith("ITSM-1") for x in batch1)

    gen2 = connector.load_from_checkpoint(0, 2_000_000_000, cp1)
    batch2 = []
    try:
        while True:
            batch2.append(next(gen2))
    except StopIteration as stop:
        cp2 = stop.value

    assert not cp2.has_more
    assert any(isinstance(x, Document) and x.id.endswith("HR-1") for x in batch2)


def test_connector_time_window_filters_stale_requests() -> None:
    connector = JiraServiceManagementConnector(jsm_base_url=_BASE_URL)
    connector.load_credentials(_CLOUD_CREDS)

    ops = create_autospec(JsmSourceOperations, instance=True)
    ops.list_service_desks.return_value = [_desk()]
    ops.iterate_requests.return_value = iter(
        [
            [
                _request(
                    "ITSM-OLD",
                    created_ms=1_600_000_000_000,
                    status_ms=1_600_000_000_000,
                ),
                _request(
                    "ITSM-NEW",
                    created_ms=1_700_000_000_000,
                    status_ms=1_700_010_000_000,
                ),
            ]
        ]
    )
    ops.list_request_comments.return_value = []
    connector._ops = ops

    docs = [
        item
        for item in connector.load_from_checkpoint(
            1_650_000_000, 1_750_000_000, JsmCheckpoint(has_more=True)
        )
        if isinstance(item, Document)
    ]
    assert [d.id for d in docs] == [f"{_BASE_URL}/browse/ITSM-NEW"]


def test_connector_missing_project_key_raises_validation_error() -> None:
    connector = JiraServiceManagementConnector(
        jsm_base_url=_BASE_URL,
        service_desk_project_key="MISSING",
    )
    connector.load_credentials(_CLOUD_CREDS)

    ops = create_autospec(JsmSourceOperations, instance=True)
    ops.verify_auth.return_value = [_desk("1", "ITSM", "IT")]
    ops.list_service_desks.return_value = [_desk("1", "ITSM", "IT")]
    connector._ops = ops

    with pytest.raises(ConnectorValidationError, match="MISSING"):
        connector.validate_connector_settings()


def test_connector_catches_comment_activity_when_status_date_is_stale() -> None:
    connector = JiraServiceManagementConnector(jsm_base_url=_BASE_URL)
    connector.load_credentials(_CLOUD_CREDS)

    ops = create_autospec(JsmSourceOperations, instance=True)
    ops.list_service_desks.return_value = [_desk()]
    ops.iterate_requests.return_value = iter(
        [
            [
                _request(
                    "ITSM-COMMENTED",
                    created_ms=1_600_000_000_000,
                    status_ms=1_600_000_000_000,
                )
            ]
        ]
    )
    ops.list_request_comments.return_value = [
        JsmComment.model_validate(
            {
                "id": "c-new",
                "body": "Fresh update without status change",
                "public": True,
                "created": {"epochMillis": 1_700_000_000_000},
            }
        )
    ]
    connector._ops = ops

    docs = [
        item
        for item in connector.load_from_checkpoint(
            1_650_000_000, 1_750_000_000, JsmCheckpoint(has_more=True)
        )
        if isinstance(item, Document)
    ]
    assert len(docs) == 1
    assert docs[0].id == f"{_BASE_URL}/browse/ITSM-COMMENTED"
    assert docs[0].doc_updated_at is not None
    assert int(docs[0].doc_updated_at.timestamp()) == 1_700_000_000


def test_connector_yields_connector_failure_on_ticket_error() -> None:
    connector = JiraServiceManagementConnector(jsm_base_url=_BASE_URL)
    connector.load_credentials(_CLOUD_CREDS)

    ops = create_autospec(JsmSourceOperations, instance=True)
    ops.list_service_desks.return_value = [_desk()]
    ops.iterate_requests.return_value = iter([[_request("ITSM-BAD")]])
    ops.list_request_comments.side_effect = RuntimeError("transient comment failure")
    connector._ops = ops

    items = list(
        connector.load_from_checkpoint(0, 2_000_000_000, JsmCheckpoint(has_more=True))
    )
    failures = [i for i in items if isinstance(i, ConnectorFailure)]
    assert len(failures) == 1
    assert failures[0].failed_document is not None
    assert failures[0].failed_document.document_id == f"{_BASE_URL}/browse/ITSM-BAD"


def test_retrieve_all_slim_docs_and_stop_signal() -> None:
    connector = JiraServiceManagementConnector(jsm_base_url=_BASE_URL)
    connector.load_credentials(_CLOUD_CREDS)

    ops = create_autospec(JsmSourceOperations, instance=True)
    ops.list_service_desks.return_value = [_desk()]
    ops.iterate_requests.return_value = iter([[_request("ITSM-1"), _request("ITSM-2")]])
    connector._ops = ops

    batches = list(connector.retrieve_all_slim_docs())
    assert len(batches) == 1
    slim_docs = [d for d in batches[0] if isinstance(d, SlimDocument)]
    assert len(slim_docs) == 2
    assert [d.id for d in slim_docs] == [
        f"{_BASE_URL}/browse/ITSM-1",
        f"{_BASE_URL}/browse/ITSM-2",
    ]

    ops.iterate_requests.return_value = iter([[_request("ITSM-1")]])
    callback = MagicMock()
    callback.should_stop.return_value = True
    with pytest.raises(RuntimeError, match="stop signal"):
        list(connector.retrieve_all_slim_docs(callback=callback))


def test_source_operations_cloud_auth_and_error_translation() -> None:
    provider = OnyxStaticCredentialsProvider(
        None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, _CLOUD_CREDS
    )
    ops = JsmSourceOperations(
        credentials_provider=provider,
        connector_specific_config={"jsm_base_url": _BASE_URL, "scoped_token": False},
    )

    mock_session = MagicMock()
    resp_ok = MagicMock(ok=True, is_redirect=False, status_code=200)
    resp_ok.json.return_value = {
        "values": [
            {
                "id": "1",
                "projectId": "1001",
                "projectKey": "ITSM",
                "projectName": "IT Help Desk",
            }
        ],
        "isLastPage": True,
    }
    mock_session.get.return_value = resp_ok

    with (
        patch(
            "onyx.connectors.jira_service_management.source_operations.validate_jsm_base_url"
        ),
        patch(
            "onyx.connectors.jira_service_management.source_operations.requests.Session",
            return_value=mock_session,
        ),
    ):
        desks = ops.verify_auth(fast=True)
        assert [d.project_key for d in desks] == ["ITSM"]
        assert mock_session.auth == ("agent@acme.com", "secret-token")

        resp_401 = MagicMock(ok=False, is_redirect=False, status_code=401)
        mock_session.get.return_value = resp_401
        with pytest.raises(CredentialExpiredError):
            ops.verify_auth(fast=True)

        resp_403 = MagicMock(ok=False, is_redirect=False, status_code=403)
        resp_403.json.return_value = {"errorMessage": "Forbidden"}
        mock_session.get.return_value = resp_403
        with pytest.raises(InsufficientPermissionsError):
            ops.verify_auth(fast=True)

        mock_session.get.side_effect = requests.Timeout("timed out")
        with pytest.raises(JsmTimeoutError):
            ops.verify_auth(fast=True)


def test_source_operations_iterate_requests_handles_reordering_and_desk_cap() -> None:
    provider = OnyxStaticCredentialsProvider(
        None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, _CLOUD_CREDS
    )
    ops = JsmSourceOperations(
        credentials_provider=provider,
        connector_specific_config={"jsm_base_url": _BASE_URL, "scoped_token": False},
    )

    # Simulate CodeRabbit's activity-reordering scenario at page_size=1:
    # start=0 -> [A] (list: A, B), then B gets a comment (list becomes: B, A),
    # start=1 -> [A], then head-sweep at start=0 -> [B], start=1 -> [A].
    calls: list[int] = []

    def fake_get(
        path: str, params: dict[str, Any] | None = None, *, fast: bool = False
    ) -> dict[str, Any]:
        del path, fast
        start = (params or {})["start"]
        calls.append(start)
        if len(calls) == 1:
            return {
                "values": [{"issueId": "1", "issueKey": "A", "serviceDeskId": "1"}],
                "isLastPage": False,
            }
        if start == 1:
            return {
                "values": [{"issueId": "1", "issueKey": "A", "serviceDeskId": "1"}],
                "isLastPage": True,
            }
        return {
            "values": [{"issueId": "2", "issueKey": "B", "serviceDeskId": "1"}],
            "isLastPage": False,
        }

    with patch.object(ops, "_get", side_effect=fake_get):
        keys = [
            req.issue_key
            for page in ops.iterate_requests(service_desk_id="1", page_size=1)
            for req in page
        ]
    assert keys == ["A", "B"]

    # Truncation cap should raise when isLastPage is False.
    truncated_payload = {
        "values": [
            {"id": str(i), "projectKey": f"P{i}", "projectName": f"Desk {i}"}
            for i in range(50)
        ],
        "isLastPage": False,
    }
    with (
        patch.object(ops, "_get", return_value=truncated_payload),
        patch(
            "onyx.connectors.jira_service_management.source_operations._MAX_SERVICE_DESKS",
            50,
        ),
        pytest.raises(JsmApiError, match="exceeded limit"),
    ):
        ops.list_service_desks()
