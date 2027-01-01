from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pydantic
import pytest
import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    RateLimitedValidationError,
    SourceApiError,
    TimedOutValidationError,
    UnexpectedValidationError,
    UnreachableValidationError,
)
from onyx.connectors.interfaces import Resolver
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
)
from onyx.connectors.jira_service_management.connector import (
    JSM_API_TOKEN_KEY,
    JSM_USER_EMAIL_KEY,
    JiraServiceManagementApiError,
    JiraServiceManagementConnector,
)
from onyx.connectors.models import (
    ConnectorFailure,
    ConnectorMissingCredentialError,
    Document,
    DocumentFailure,
    HierarchyNode,
    SlimDocument,
    TextSection,
)
from onyx.connectors.registry import CONNECTOR_CLASS_MAP
from onyx.utils.url import SSRFException

_BASE_URL = "https://acme.atlassian.net"

_DESK_SUP = {
    "id": "1",
    "projectId": "10001",
    "projectKey": "SUP",
    "projectName": "IT Support",
}
_DESK_HR = {
    "id": "2",
    "projectId": "10002",
    "projectKey": "HR",
    "projectName": "People Ops",
}

_REQUEST_SUP_1: dict[str, Any] = {
    "issueId": "20001",
    "issueKey": "SUP-101",
    "serviceDeskId": "1",
    "requestTypeId": "10",
    "requestType": {"id": "10", "name": "Get IT help"},
    "createdDate": {
        "epochMillis": int(
            datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc).timestamp() * 1000
        ),
        "iso8601": "2026-12-01T10:00:00+0000",
    },
    "reporter": {
        "displayName": "Alice Customer",
        "emailAddress": "alice@example.com",
    },
    "participant": {
        "values": [
            {"displayName": "Bob Collaborator", "emailAddress": "bob@example.com"}
        ]
    },
    "currentStatus": {
        "status": "Waiting for support",
        "statusCategory": "INDETERMINATE",
        "statusDate": {
            "epochMillis": int(
                datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc).timestamp() * 1000
            ),
            "iso8601": "2026-12-05T12:00:00+0000",
        },
    },
    "requestFieldValues": [
        {
            "fieldId": "summary",
            "label": "Summary",
            "value": "VPN disconnects every hour",
        },
        {
            "fieldId": "description",
            "label": "Description",
            "value": {
                "type": "doc",
                "version": 1,
                "content": [
                    {
                        "type": "paragraph",
                        "content": [
                            {
                                "type": "text",
                                "text": "WireGuard tunnel drops after 60m.",
                            }
                        ],
                    }
                ],
            },
        },
        {
            "fieldId": "customfield_10042",
            "label": "Urgency",
            "value": {"value": "High"},
        },
    ],
    "sla": {
        "values": [
            {
                "name": "Time to first response",
                "ongoingCycle": {"breached": False},
                "completedCycles": [],
            },
            {
                "name": "Time to resolution",
                "ongoingCycle": {"breached": True},
                "completedCycles": [],
            },
        ]
    },
    "_links": {
        "agent": f"{_BASE_URL}/browse/SUP-101",
        "web": f"{_BASE_URL}/servicedesk/customer/portal/1/SUP-101",
    },
}

_REQUEST_SUP_2: dict[str, Any] = {
    "issueId": "20002",
    "issueKey": "SUP-102",
    "serviceDeskId": "1",
    "createdDate": {
        "epochMillis": int(
            datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc).timestamp() * 1000
        ),
    },
    "currentStatus": {
        "status": "Done",
        "statusCategory": "DONE",
        "statusDate": {
            "epochMillis": int(
                datetime(2026, 11, 2, 9, 0, tzinfo=timezone.utc).timestamp() * 1000
            ),
        },
    },
    "requestFieldValues": [
        {"fieldId": "summary", "label": "Summary", "value": "Old closed ticket"},
        {
            "fieldId": "description",
            "label": "Description",
            "value": "Already resolved.",
        },
    ],
    "_links": {"web": f"{_BASE_URL}/servicedesk/customer/portal/1/SUP-102"},
}

_COMMENTS_SUP_1: list[dict[str, Any]] = [
    {
        "id": "501",
        "body": "We are investigating the VPN timeout now.",
        "public": True,
        "author": {"displayName": "Support Agent", "emailAddress": "agent@acme.com"},
        "created": {
            "epochMillis": int(
                datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc).timestamp() * 1000
            ),
        },
    },
    {
        "id": "502",
        "body": "Internal note: check firewall rekey interval.",
        "public": False,
        "author": {"displayName": "NetOps", "emailAddress": "netops@acme.com"},
        "created": {
            "epochMillis": int(
                datetime(2026, 12, 6, 15, 30, tzinfo=timezone.utc).timestamp() * 1000
            ),
        },
    },
    {
        "id": "503",
        "body": "Automated triage notice.",
        "public": True,
        "author": {"displayName": "Bot", "emailAddress": "bot@acme.com"},
        "created": {
            "epochMillis": int(
                datetime(2026, 12, 6, 16, 0, tzinfo=timezone.utc).timestamp() * 1000
            ),
        },
    },
]

_ATTACHMENTS_SUP_1: list[dict[str, Any]] = [
    {
        "id": "9001",
        "filename": "vpn.log.txt",
        "mimeType": "text/plain",
        "size": 42,
        "created": {
            "epochMillis": int(
                datetime(2026, 12, 6, 14, 5, tzinfo=timezone.utc).timestamp() * 1000
            ),
        },
        "_links": {
            "content": f"{_BASE_URL}/rest/servicedeskapi/request/SUP-101/attachment/9001"
        },
    }
]

# Documented JSM attachment payloads omit top-level "id" and supply unique _links.
_ATTACHMENTS_NO_ID_DUPLICATE_NAMES: list[dict[str, Any]] = [
    {
        "filename": "logs.txt",
        "mimeType": "text/plain",
        "size": 16,
        "created": {
            "epochMillis": int(
                datetime(2026, 12, 6, 14, 5, tzinfo=timezone.utc).timestamp() * 1000
            ),
        },
        "_links": {
            "jiraRest": f"{_BASE_URL}/rest/api/2/attachment/10001",
            "content": f"{_BASE_URL}/servicedesk/customershim/secure/attachment/10001/logs.txt",
        },
    },
    {
        "filename": "logs.txt",
        "mimeType": "text/plain",
        "size": 18,
        "created": {
            "epochMillis": int(
                datetime(2026, 12, 6, 14, 10, tzinfo=timezone.utc).timestamp() * 1000
            ),
        },
        "_links": {
            "jiraRest": f"{_BASE_URL}/rest/api/2/attachment/10002",
            "content": f"{_BASE_URL}/servicedesk/customershim/secure/attachment/10002/logs.txt",
        },
    },
]


def _make_response(
    status_code: int = 200,
    json_body: Any = None,
    content: bytes = b"",
    headers: dict[str, str] | None = None,
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.content = content
    resp.text = content.decode("utf-8", errors="replace") if content else ""
    if json_body is not None:
        resp.json.return_value = json_body
    else:
        resp.json.side_effect = ValueError("not json")
    return resp


def _drain_checkpoints(
    connector: JiraServiceManagementConnector,
    start: float = 0.0,
    end: float | None = None,
) -> list[Document | HierarchyNode | ConnectorFailure]:
    end_ts = (
        end
        if end is not None
        else datetime(2026, 12, 31, tzinfo=timezone.utc).timestamp()
    )
    checkpoint = connector.build_dummy_checkpoint()
    items: list[Document | HierarchyNode | ConnectorFailure] = []
    while checkpoint.has_more:
        gen = connector.load_from_checkpoint(start, end_ts, checkpoint)
        while True:
            try:
                items.append(next(gen))
            except StopIteration as stop:
                checkpoint = stop.value
                # Verify checkpoint round-trips cleanly through JSON serialization
                checkpoint = connector.validate_checkpoint_json(
                    checkpoint.model_dump_json()
                )
                break
    return items


def _make_connector(**kwargs: Any) -> JiraServiceManagementConnector:
    defaults: dict[str, Any] = {
        "jsm_base_url": _BASE_URL,
        "project_key": "SUP",
    }
    defaults.update(kwargs)
    conn = JiraServiceManagementConnector(**defaults)
    conn.load_credentials(
        {
            JSM_USER_EMAIL_KEY: "admin@acme.com",
            JSM_API_TOKEN_KEY: "secret-token",
        }
    )
    return conn


def test_registry_and_config_validation() -> None:
    assert DocumentSource.JIRA_SERVICE_MANAGEMENT in CONNECTOR_CLASS_MAP
    mapping = CONNECTOR_CLASS_MAP[DocumentSource.JIRA_SERVICE_MANAGEMENT]
    assert mapping.class_name == "JiraServiceManagementConnector"
    assert mapping.config_class is JiraServiceManagementConnectorConfig

    cfg = JiraServiceManagementConnectorConfig(
        jsm_base_url="  https://acme.atlassian.net/  ",
        project_key="  SUP ",
        service_desk_id="   ",
    )
    assert cfg.jsm_base_url == "https://acme.atlassian.net"
    assert cfg.project_key == "SUP"
    assert cfg.service_desk_id is None
    assert cfg.include_attachments is False
    assert cfg.include_internal_comments is False

    # Reject non-HTTPS and malformed URLs
    with pytest.raises(pydantic.ValidationError):
        JiraServiceManagementConnectorConfig(jsm_base_url="not-a-url")
    with pytest.raises(pydantic.ValidationError):
        JiraServiceManagementConnectorConfig(jsm_base_url="http://acme.atlassian.net")


def test_missing_credentials_raises() -> None:
    conn = JiraServiceManagementConnector(jsm_base_url=_BASE_URL)
    assert conn.include_internal_comments is False
    with pytest.raises(ConnectorMissingCredentialError):
        conn.load_credentials({JSM_USER_EMAIL_KEY: "admin@acme.com"})
    with pytest.raises(ConnectorMissingCredentialError):
        conn.validate_connector_settings()


def test_full_sync_extracts_rich_ticket_comments_metadata_and_hierarchy() -> None:
    conn = _make_connector(
        project_key="sup",  # case-insensitive match
        include_internal_comments=True,
        comment_email_blacklist=["bot@acme.com"],
    )

    def fake_get(url: str, **kwargs: Any) -> MagicMock:
        assert kwargs["auth"] == ("admin@acme.com", "secret-token")
        assert kwargs["headers"]["X-ExperimentalApi"] == "opt-in"
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(
                200, {"values": [_DESK_SUP, _DESK_HR], "isLastPage": True}
            )
        if url.endswith("/rest/servicedeskapi/request"):
            assert kwargs["params"]["serviceDeskId"] == "1"
            return _make_response(
                200, {"values": [_REQUEST_SUP_1, _REQUEST_SUP_2], "isLastPage": True}
            )
        if url.endswith("/rest/servicedeskapi/request/SUP-101/comment"):
            return _make_response(200, {"values": _COMMENTS_SUP_1, "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request/SUP-102/comment"):
            return _make_response(200, {"values": [], "isLastPage": True})
        if url.endswith("/rest/api/2/issue/SUP-101"):
            return _make_response(
                200, {"fields": {"updated": "2026-12-07T09:30:00.000+0000"}}
            )
        if url.endswith("/rest/api/2/issue/SUP-102"):
            return _make_response(
                200, {"fields": {"updated": "2026-11-02T09:00:00.000+0000"}}
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(conn._session, "get", side_effect=fake_get):  # type: ignore[union-attr]
        items = _drain_checkpoints(conn)

    hierarchy_nodes = [i for i in items if isinstance(i, HierarchyNode)]
    docs = [i for i in items if isinstance(i, Document)]
    assert len(hierarchy_nodes) == 1
    assert hierarchy_nodes[0].raw_node_id == "SUP"
    assert hierarchy_nodes[0].display_name == "IT Support"
    assert isinstance(items[0], HierarchyNode)  # parent-before-child

    assert len(docs) == 2
    doc1 = docs[0]
    # Namespaced doc ID prevents collision with classic Jira connector browse URLs
    assert doc1.id == f"jsm:{_BASE_URL}/browse/SUP-101"
    assert doc1.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert doc1.title == "SUP-101: VPN disconnects every hour"
    assert doc1.parent_hierarchy_raw_node_id == "SUP"
    assert doc1.primary_owners is not None
    assert doc1.primary_owners[0].email == "alice@example.com"
    assert doc1.secondary_owners is not None
    assert doc1.secondary_owners[0].email == "bob@example.com"

    assert isinstance(doc1.sections[0], TextSection)
    # Human-facing section link stays a clickable HTTPS URL
    assert doc1.sections[0].link == f"{_BASE_URL}/browse/SUP-101"
    text = doc1.sections[0].text
    assert "WireGuard tunnel drops after 60m." in text
    assert "Urgency: High" in text
    assert "[Public] Support Agent: We are investigating the VPN timeout now." in text
    assert "[Internal] NetOps: Internal note: check firewall rekey interval." in text
    assert "Automated triage notice." not in text  # blacklisted

    assert doc1.metadata["issue_key"] == "SUP-101"
    assert doc1.metadata["request_type"] == "Get IT help"
    assert doc1.metadata["status"] == "Waiting for support"
    assert doc1.metadata["sla_breached"] == "true"
    assert doc1.metadata["sla_names"] == [
        "Time to first response",
        "Time to resolution",
    ]
    # Authoritative Jira fields.updated reflects description/field edits on Dec 7
    assert doc1.doc_updated_at == datetime(2026, 12, 7, 9, 30, tzinfo=timezone.utc)


def test_default_excludes_internal_comments_and_datacenter_bearer_auth() -> None:
    conn = JiraServiceManagementConnector(
        jsm_base_url=_BASE_URL,
        project_key="SUP",
    )
    conn.load_credentials({JSM_API_TOKEN_KEY: "dc-pat-token"})

    def fake_get(url: str, **kwargs: Any) -> MagicMock:
        assert kwargs["auth"] is None
        assert kwargs["headers"]["Authorization"] == "Bearer dc-pat-token"
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            return _make_response(200, {"values": [_REQUEST_SUP_1], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request/SUP-101/comment"):
            assert kwargs["params"]["internal"] == "false"
            return _make_response(200, {"values": _COMMENTS_SUP_1, "isLastPage": True})
        if url.endswith("/rest/api/2/issue/SUP-101"):
            return _make_response(
                200, {"fields": {"updated": "2026-12-06T16:00:00.000+0000"}}
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(conn._session, "get", side_effect=fake_get):  # type: ignore[union-attr]
        items = _drain_checkpoints(conn)

    docs = [i for i in items if isinstance(i, Document)]
    assert len(docs) == 1
    assert isinstance(docs[0].sections[0], TextSection)
    assert "Internal note:" not in docs[0].sections[0].text
    assert "We are investigating the VPN timeout now." in docs[0].sections[0].text


def test_incremental_poll_uses_authoritative_issue_updated_for_description_edits() -> (
    None
):
    """Editing only description on Dec 7 advances Jira fields.updated even when
    createdDate (Dec 1), statusDate (Dec 5), and comments (Dec 6) did not move."""
    conn = _make_connector(project_key="SUP")
    start = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc).timestamp()
    end = datetime(2026, 12, 8, 0, 0, tzinfo=timezone.utc).timestamp()

    comment_calls: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            return _make_response(
                200, {"values": [_REQUEST_SUP_1, _REQUEST_SUP_2], "isLastPage": True}
            )
        if url.endswith("/rest/servicedeskapi/request/SUP-101/comment"):
            comment_calls.append("SUP-101")
            return _make_response(200, {"values": _COMMENTS_SUP_1, "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request/SUP-102/comment"):
            comment_calls.append("SUP-102")
            return _make_response(200, {"values": [], "isLastPage": True})
        if url.endswith("/rest/api/2/issue/SUP-101"):
            return _make_response(
                200, {"fields": {"updated": "2026-12-07T11:15:00.000+0000"}}
            )
        if url.endswith("/rest/api/2/issue/SUP-102"):
            return _make_response(
                200, {"fields": {"updated": "2026-11-02T09:00:00.000+0000"}}
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(conn._session, "get", side_effect=fake_get):  # type: ignore[union-attr]
        items = _drain_checkpoints(conn, start=start, end=end)

    docs = [i for i in items if isinstance(i, Document)]
    assert [d.metadata["issue_key"] for d in docs] == ["SUP-101"]
    assert comment_calls == ["SUP-101"]
    assert docs[0].doc_updated_at == datetime(2026, 12, 7, 11, 15, tzinfo=timezone.utc)


def test_missing_authoritative_timestamp_falls_back_to_content_hash_without_dropping() -> (
    None
):
    """When Jira /rest/api/2/issue is unavailable (403 on JSM-only token), do not
    populate doc_updated_at or drop tickets in poll window so Onyx content hashing
    catches edits, and stop querying the unsupported endpoint after the first 403."""
    conn = _make_connector(project_key="SUP")
    start = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc).timestamp()
    end = datetime(2026, 12, 8, 0, 0, tzinfo=timezone.utc).timestamp()
    issue_api_calls = 0

    def fake_get(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        nonlocal issue_api_calls
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            return _make_response(
                200, {"values": [_REQUEST_SUP_1, _REQUEST_SUP_2], "isLastPage": True}
            )
        if "/comment" in url:
            return _make_response(200, {"values": [], "isLastPage": True})
        if "/rest/api/2/issue/" in url:
            issue_api_calls += 1
            return _make_response(403, content=b"Forbidden")
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(conn._session, "get", side_effect=fake_get):  # type: ignore[union-attr]
        items = _drain_checkpoints(conn, start=start, end=end)

    docs = [i for i in items if isinstance(i, Document)]
    assert [d.metadata["issue_key"] for d in docs] == ["SUP-101", "SUP-102"]
    assert all(d.doc_updated_at is None for d in docs)
    assert issue_api_calls == 1


def test_content_hash_detects_status_request_type_and_sla_changes_in_fallback() -> None:
    """When doc_updated_at is None, status/request-type/SLA-only changes must still
    change content_hash() so Onyx's indexing pipeline re-indexes updated metadata."""
    import copy

    conn = _make_connector(project_key="SUP")
    desk = MagicMock(id="1", project_key="SUP", project_name="IT Support")

    base_doc, _ = conn._build_ticket_document(
        copy.deepcopy(_REQUEST_SUP_1), desk, [], authoritative_updated_at=None
    )

    status_changed_req = copy.deepcopy(_REQUEST_SUP_1)
    status_changed_req["currentStatus"]["status"] = "Resolved"
    status_doc, _ = conn._build_ticket_document(
        status_changed_req, desk, [], authoritative_updated_at=None
    )
    assert status_doc.content_hash() != base_doc.content_hash()

    type_changed_req = copy.deepcopy(_REQUEST_SUP_1)
    type_changed_req["requestType"]["name"] = "Report a system problem"
    type_doc, _ = conn._build_ticket_document(
        type_changed_req, desk, [], authoritative_updated_at=None
    )
    assert type_doc.content_hash() != base_doc.content_hash()

    sla_changed_req = copy.deepcopy(_REQUEST_SUP_1)
    sla_changed_req["sla"]["values"][1]["ongoingCycle"]["breached"] = False
    sla_doc, _ = conn._build_ticket_document(
        sla_changed_req, desk, [], authoritative_updated_at=None
    )
    assert sla_doc.content_hash() != base_doc.content_hash()


def test_multipage_pagination_across_multiple_service_desks() -> None:
    conn = _make_connector(project_key=None)  # all desks
    req_hr = {
        "issueId": "30001",
        "issueKey": "HR-1",
        "serviceDeskId": "2",
        "createdDate": {"epochMillis": 1796000000000},
        "requestFieldValues": [
            {"fieldId": "summary", "label": "Summary", "value": "New hire laptop"}
        ],
    }

    def fake_get(url: str, **kwargs: Any) -> MagicMock:
        params = kwargs.get("params") or {}
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            if params.get("start") == 0:
                return _make_response(200, {"values": [_DESK_SUP], "isLastPage": False})
            return _make_response(200, {"values": [_DESK_HR], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            if params.get("serviceDeskId") == "1":
                if params.get("start") == 0:
                    return _make_response(
                        200, {"values": [_REQUEST_SUP_1], "isLastPage": False}
                    )
                return _make_response(
                    200, {"values": [_REQUEST_SUP_2], "isLastPage": True}
                )
            return _make_response(200, {"values": [req_hr], "isLastPage": True})
        if "/comment" in url:
            return _make_response(200, {"values": [], "isLastPage": True})
        if "/rest/api/2/issue/" in url:
            return _make_response(
                200, {"fields": {"updated": "2026-12-06T12:00:00.000+0000"}}
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(conn._session, "get", side_effect=fake_get):  # type: ignore[union-attr]
        items = _drain_checkpoints(conn)

    docs = [i for i in items if isinstance(i, Document)]
    nodes = [i for i in items if isinstance(i, HierarchyNode)]
    assert [n.raw_node_id for n in nodes] == ["SUP", "HR"]
    assert [d.metadata["issue_key"] for d in docs] == ["SUP-101", "SUP-102", "HR-1"]


def test_attachments_gated_and_parity_with_slim_docs() -> None:
    def make_fake_get(allow_attachments: bool) -> Any:
        def fake_get(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
            if url.endswith("/rest/servicedeskapi/servicedesk"):
                return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
            if url.endswith("/rest/servicedeskapi/request"):
                return _make_response(
                    200, {"values": [_REQUEST_SUP_1], "isLastPage": True}
                )
            if url.endswith("/rest/servicedeskapi/request/SUP-101/comment"):
                return _make_response(200, {"values": [], "isLastPage": True})
            if url.endswith("/rest/api/2/issue/SUP-101"):
                return _make_response(
                    200, {"fields": {"updated": "2026-12-06T14:05:00.000+0000"}}
                )
            if url.endswith("/rest/servicedeskapi/request/SUP-101/attachment"):
                assert allow_attachments, "Attachment endpoint called when disabled"
                return _make_response(
                    200, {"values": _ATTACHMENTS_SUP_1, "isLastPage": True}
                )
            if url.endswith("/attachment/9001"):
                assert allow_attachments
                return _make_response(200, content=b"handshake timeout at 3600s")
            raise AssertionError(f"Unexpected URL: {url}")

        return fake_get

    # 1. Default include_attachments=False: neither full nor slim emits attachment docs
    conn_off = _make_connector(include_attachments=False)
    with patch.object(conn_off._session, "get", side_effect=make_fake_get(False)):  # type: ignore[union-attr]
        full_off = [i for i in _drain_checkpoints(conn_off) if isinstance(i, Document)]
        slim_off = [
            item
            for batch in conn_off.retrieve_all_slim_docs()
            for item in batch
            if isinstance(item, SlimDocument)
        ]
    assert [d.id for d in full_off] == [f"jsm:{_BASE_URL}/browse/SUP-101"]
    assert [s.id for s in slim_off] == [d.id for d in full_off]

    # 2. include_attachments=True: BOTH full and slim emit exact same ticket + attachment IDs
    conn_on = _make_connector(include_attachments=True)
    with (
        patch.object(conn_on._session, "get", side_effect=make_fake_get(True)),  # type: ignore[union-attr]
        patch(
            "onyx.file_processing.extract_file_text.get_unstructured_api_key",
            return_value=None,
        ),
    ):
        full_on = [i for i in _drain_checkpoints(conn_on) if isinstance(i, Document)]
        slim_on = [
            item
            for batch in conn_on.retrieve_all_slim_docs()
            for item in batch
            if isinstance(item, SlimDocument)
        ]
    assert [d.id for d in full_on] == [
        f"jsm:{_BASE_URL}/browse/SUP-101",
        f"jsm:{_BASE_URL}/browse/SUP-101#attachment:9001",
    ]
    assert [s.id for s in slim_on] == [d.id for d in full_on]
    assert isinstance(full_on[1].sections[0], TextSection)
    assert "handshake timeout at 3600s" in full_on[1].sections[0].text


def test_attachments_without_id_and_duplicate_filenames_get_distinct_ids() -> None:
    """Two same-named attachments omitting top-level 'id' must derive distinct IDs
    from _links.jiraRest across full docs, slim docs, and failure records."""
    conn = _make_connector(include_attachments=True)

    def fake_get(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            return _make_response(200, {"values": [_REQUEST_SUP_1], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request/SUP-101/comment"):
            return _make_response(200, {"values": [], "isLastPage": True})
        if url.endswith("/rest/api/2/issue/SUP-101"):
            return _make_response(
                200, {"fields": {"updated": "2026-12-06T14:10:00.000+0000"}}
            )
        if url.endswith("/rest/servicedeskapi/request/SUP-101/attachment"):
            return _make_response(
                200,
                {"values": _ATTACHMENTS_NO_ID_DUPLICATE_NAMES, "isLastPage": True},
            )
        if url.endswith("/10001/logs.txt"):
            return _make_response(200, content=b"first log file")
        if url.endswith("/10002/logs.txt"):
            return _make_response(200, content=b"second log file")
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        patch.object(conn._session, "get", side_effect=fake_get),  # type: ignore[union-attr]
        patch(
            "onyx.file_processing.extract_file_text.get_unstructured_api_key",
            return_value=None,
        ),
    ):
        full_docs = [i for i in _drain_checkpoints(conn) if isinstance(i, Document)]
        slim_docs = [
            item
            for batch in conn.retrieve_all_slim_docs()
            for item in batch
            if isinstance(item, SlimDocument)
        ]

    expected_ids = [
        f"jsm:{_BASE_URL}/browse/SUP-101",
        f"jsm:{_BASE_URL}/browse/SUP-101#attachment:10001",
        f"jsm:{_BASE_URL}/browse/SUP-101#attachment:10002",
    ]
    assert [d.id for d in full_docs] == expected_ids
    assert [s.id for s in slim_docs] == expected_ids


def test_credential_requests_require_https_and_trusted_origin() -> None:
    # 1. Non-HTTPS base URL rejected before any outbound HTTP call
    conn_http = JiraServiceManagementConnector(
        jsm_base_url="http://acme.atlassian.net",
        project_key="SUP",
    )
    conn_http.load_credentials(
        {JSM_USER_EMAIL_KEY: "admin@acme.com", JSM_API_TOKEN_KEY: "secret-token"}
    )
    with (
        patch.object(conn_http._session, "get") as mock_get,  # type: ignore[union-attr]
        pytest.raises(ConnectorValidationError, match="HTTPS"),
    ):
        conn_http.validate_connector_settings()
    mock_get.assert_not_called()

    # 2. Off-origin or HTTP attachment URLs are refused BEFORE sending credentials
    conn = _make_connector(include_attachments=True)
    evil_attachments = [
        {
            "id": "evil-1",
            "filename": "a.txt",
            "_links": {"content": "https://attacker.example.com/steal/a.txt"},
        },
        {
            "id": "http-2",
            "filename": "b.txt",
            "_links": {"content": "http://acme.atlassian.net/insecure/b.txt"},
        },
    ]
    seen_urls: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        seen_urls.append(url)
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            return _make_response(200, {"values": [_REQUEST_SUP_1], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request/SUP-101/comment"):
            return _make_response(200, {"values": [], "isLastPage": True})
        if url.endswith("/rest/api/2/issue/SUP-101"):
            return _make_response(
                200, {"fields": {"updated": "2026-12-06T14:00:00.000+0000"}}
            )
        if url.endswith("/rest/servicedeskapi/request/SUP-101/attachment"):
            return _make_response(200, {"values": evil_attachments, "isLastPage": True})
        raise AssertionError(f"Credentials leaked to untrusted URL: {url}")

    with patch.object(conn._session, "get", side_effect=fake_get):  # type: ignore[union-attr]
        items = _drain_checkpoints(conn)

    failures = [i for i in items if isinstance(i, ConnectorFailure)]
    assert len(failures) == 2
    assert not any(
        "attacker.example.com" in u or u.startswith("http://") for u in seen_urls
    )


def test_slim_docs_raises_on_stop_signal_instead_of_truncating_pruning() -> None:
    conn = _make_connector(project_key="SUP")
    callback = MagicMock()
    callback.should_stop.side_effect = [False, True]

    def fake_get(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        raise AssertionError(f"Should stop before fetching requests: {url}")

    with (
        patch.object(conn._session, "get", side_effect=fake_get),  # type: ignore[union-attr]
        pytest.raises(RuntimeError, match="stop signal detected"),
    ):
        list(conn.retrieve_all_slim_docs(callback=callback))


def test_per_ticket_failure_isolation_and_rate_limit_retry() -> None:
    conn = _make_connector(project_key="SUP")
    calls = {"sup101_comment": 0}

    def fake_get(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            return _make_response(
                200, {"values": [_REQUEST_SUP_1, _REQUEST_SUP_2], "isLastPage": True}
            )
        if url.endswith("/rest/servicedeskapi/request/SUP-101/comment"):
            calls["sup101_comment"] += 1
            if calls["sup101_comment"] == 1:
                return _make_response(429, headers={"Retry-After": "0"})
            return _make_response(200, {"values": [], "isLastPage": True})
        if url.endswith("/rest/api/2/issue/SUP-101"):
            return _make_response(
                200, {"fields": {"updated": "2026-12-06T12:00:00.000+0000"}}
            )
        if url.endswith("/rest/api/2/issue/SUP-102"):
            return _make_response(
                200, {"fields": {"updated": "2026-12-06T12:00:00.000+0000"}}
            )
        if url.endswith("/rest/servicedeskapi/request/SUP-102/comment"):
            return _make_response(404, content=b"Not Found")
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        patch.object(conn._session, "get", side_effect=fake_get),  # type: ignore[union-attr]
        patch("onyx.connectors.jira_service_management.connector.time.sleep"),
    ):
        items = _drain_checkpoints(conn)

    docs = [i for i in items if isinstance(i, Document)]
    failures = [i for i in items if isinstance(i, ConnectorFailure)]
    assert calls["sup101_comment"] == 2
    assert [d.metadata["issue_key"] for d in docs] == ["SUP-101"]
    assert len(failures) == 1
    assert failures[0].failed_document is not None
    assert failures[0].failed_document.document_id == f"jsm:{_BASE_URL}/browse/SUP-102"
    assert failures[0].failed_document.document_link == f"{_BASE_URL}/browse/SUP-102"
    assert isinstance(failures[0].exception, SourceApiError)
    assert isinstance(failures[0].exception, JiraServiceManagementApiError)
    assert failures[0].exception.status_code == 404


def test_validate_connector_settings_success_and_error_classification() -> None:
    conn = _make_connector(project_key="SUP")
    with patch.object(
        conn._session,  # type: ignore[union-attr]
        "get",
        return_value=_make_response(200, {"values": [_DESK_SUP], "isLastPage": True}),
    ):
        conn.validate_connector_settings()

    conn_missing = _make_connector(project_key="NOPE")
    with (
        patch.object(
            conn_missing._session,  # type: ignore[union-attr]
            "get",
            return_value=_make_response(
                200, {"values": [_DESK_SUP], "isLastPage": True}
            ),
        ),
        pytest.raises(ConnectorValidationError, match="NOPE"),
    ):
        conn_missing.validate_connector_settings()

    # Auth/permission failures stay permanent validation errors
    with (
        patch.object(
            conn._session,  # type: ignore[union-attr]
            "get",
            return_value=_make_response(401, content=b"Unauthorized"),
        ),
        pytest.raises(CredentialExpiredError),
    ):
        conn.validate_connector_settings()

    with (
        patch.object(
            conn._session,  # type: ignore[union-attr]
            "get",
            return_value=_make_response(403, content=b"Forbidden"),
        ),
        pytest.raises(InsufficientPermissionsError),
    ):
        conn.validate_connector_settings()

    # Transient failures (429, 5xx, timeout, network) preserve UnexpectedValidationError subtypes
    with (
        patch.object(
            conn._session,  # type: ignore[union-attr]
            "get",
            return_value=_make_response(429, headers={"Retry-After": "0"}),
        ),
        patch("onyx.connectors.jira_service_management.connector.time.sleep"),
        pytest.raises(RateLimitedValidationError),
    ):
        conn.validate_connector_settings()

    with (
        patch.object(
            conn._session,  # type: ignore[union-attr]
            "get",
            return_value=_make_response(503, content=b"Service Unavailable"),
        ),
        patch("onyx.connectors.jira_service_management.connector.time.sleep"),
        pytest.raises(UnexpectedValidationError),
    ):
        conn.validate_connector_settings()

    with (
        patch.object(
            conn._session,  # type: ignore[union-attr]
            "get",
            side_effect=requests.Timeout("read timed out"),
        ),
        patch("onyx.connectors.jira_service_management.connector.time.sleep"),
        pytest.raises(TimedOutValidationError),
    ):
        conn.validate_connector_settings()

    with (
        patch.object(
            conn._session,  # type: ignore[union-attr]
            "get",
            side_effect=requests.ConnectionError("dns failure"),
        ),
        patch("onyx.connectors.jira_service_management.connector.time.sleep"),
        pytest.raises(UnreachableValidationError),
    ):
        conn.validate_connector_settings()


def test_scoped_token_routes_requests_via_atlassian_gateway_keeping_canonical_ids() -> (
    None
):
    conn = _make_connector(project_key="SUP", scoped_token=True)
    seen_urls: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        seen_urls.append(url)
        if url.endswith("/_edge/tenant_info"):
            return _make_response(200, {"cloudId": "cloud-abc-123"})
        if url.endswith("/ex/jira/cloud-abc-123/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if (
            "/ex/jira/cloud-abc-123/rest/servicedeskapi/request" in url
            and "/comment" not in url
        ):
            return _make_response(200, {"values": [_REQUEST_SUP_1], "isLastPage": True})
        if "/ex/jira/cloud-abc-123/rest/servicedeskapi/request/SUP-101/comment" in url:
            return _make_response(200, {"values": [], "isLastPage": True})
        if "/ex/jira/cloud-abc-123/rest/api/2/issue/SUP-101" in url:
            return _make_response(
                200, {"fields": {"updated": "2026-12-06T12:00:00.000+0000"}}
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(conn._session, "get", side_effect=fake_get):  # type: ignore[union-attr]
        items = _drain_checkpoints(conn)

    docs = [i for i in items if isinstance(i, Document)]
    assert len(docs) == 1
    assert docs[0].id == f"jsm:{_BASE_URL}/browse/SUP-101"
    assert any("api.atlassian.com/ex/jira/cloud-abc-123" in u for u in seen_urls)


def test_ssrf_exception_propagates() -> None:
    conn = _make_connector(project_key="SUP")
    with (
        patch.object(
            conn._session,  # type: ignore[union-attr]
            "get",
            side_effect=SSRFException("blocked private IP"),
        ),
        pytest.raises(SSRFException),
    ):
        conn.validate_connector_settings()


def test_slim_docs_raises_on_non_final_empty_request_page() -> None:
    conn = _make_connector(project_key="SUP")

    def fake_get(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            return _make_response(200, {"values": [], "isLastPage": False})
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        patch.object(conn._session, "get", side_effect=fake_get),  # type: ignore[union-attr]
        pytest.raises(JiraServiceManagementApiError, match="non-final request page"),
    ):
        list(conn.retrieve_all_slim_docs())


def test_slim_docs_raises_on_non_final_empty_service_desk_page() -> None:
    conn = _make_connector()

    with (
        patch.object(
            conn._session,  # type: ignore[union-attr]
            "get",
            return_value=_make_response(200, {"values": [], "isLastPage": False}),
        ),
        pytest.raises(ConnectorValidationError, match="Empty non-final page"),
    ):
        list(conn.retrieve_all_slim_docs())


def test_slim_docs_rejects_non_object_records_but_allows_empty_final_page() -> None:
    conn = _make_connector(project_key="SUP")

    # Genuinely empty final page succeeds cleanly
    def fake_get_empty_final(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            return _make_response(200, {"values": [], "isLastPage": True})
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(conn._session, "get", side_effect=fake_get_empty_final):  # type: ignore[union-attr]
        batches = list(conn.retrieve_all_slim_docs())
    nodes = [
        item for batch in batches for item in batch if isinstance(item, HierarchyNode)
    ]
    slim_docs = [
        item for batch in batches for item in batch if isinstance(item, SlimDocument)
    ]
    assert len(nodes) == 1
    assert slim_docs == []

    # Final page with malformed null record raises instead of shrinking slim inventory
    def fake_get_null_record(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            return _make_response(200, {"values": [None], "isLastPage": True})
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        patch.object(conn._session, "get", side_effect=fake_get_null_record),  # type: ignore[union-attr]
        pytest.raises(JiraServiceManagementApiError, match="Unusable request record"),
    ):
        list(conn.retrieve_all_slim_docs())

    # Mixed page with valid and invalid entries also raises
    def fake_get_mixed_records(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            return _make_response(
                200, {"values": [_REQUEST_SUP_1, "corrupt"], "isLastPage": True}
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        patch.object(conn._session, "get", side_effect=fake_get_mixed_records),  # type: ignore[union-attr]
        pytest.raises(JiraServiceManagementApiError, match="Unusable request record"),
    ):
        list(conn.retrieve_all_slim_docs())

    # Non-object record in _paginate_values (e.g. /servicedesk) raises too
    with (
        patch.object(
            conn._session,  # type: ignore[union-attr]
            "get",
            return_value=_make_response(
                200, {"values": [_DESK_SUP, None], "isLastPage": True}
            ),
        ),
        pytest.raises(ConnectorValidationError, match="Unusable record"),
    ):
        list(conn.retrieve_all_slim_docs())


def test_reindex_recovers_failed_ticket_and_attachments_without_window_filter() -> None:
    conn = _make_connector(project_key="SUP", include_attachments=True)
    assert isinstance(conn, Resolver)

    att_url = f"{_BASE_URL}/rest/servicedeskapi/request/SUP-102/attachment/content/901"
    att_record = {
        "id": "901",
        "filename": "notes.txt",
        "mimeType": "text/plain",
        "size": 19,
        "created": {"iso8601": "2026-11-01T08:05:00+0000"},
        "_links": {"content": att_url},
    }

    def fake_get(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(
                200, {"values": [_DESK_SUP, _DESK_HR], "isLastPage": True}
            )
        if url.endswith("/rest/servicedeskapi/request/SUP-102"):
            return _make_response(200, _REQUEST_SUP_2)
        if url.endswith("/rest/servicedeskapi/request/SUP-102/comment"):
            return _make_response(200, {"values": [], "isLastPage": True})
        if url.endswith("/rest/api/2/issue/SUP-102"):
            return _make_response(
                200, {"fields": {"updated": "2026-11-01T09:00:00.000+0000"}}
            )
        if url.endswith("/rest/servicedeskapi/request/SUP-102/attachment"):
            return _make_response(200, {"values": [att_record], "isLastPage": True})
        if url == att_url:
            return _make_response(200, content=b"recovered logs text")
        if url.endswith("/rest/servicedeskapi/request/HR-500"):
            return _make_response(
                200,
                {**_REQUEST_SUP_2, "issueKey": "HR-500", "serviceDeskId": "2"},
            )
        raise AssertionError(f"Unexpected URL: {url}")

    ticket_doc_id = f"jsm:{_BASE_URL}/browse/SUP-102"
    att_doc_id = f"{ticket_doc_id}#attachment:901"
    out_of_scope_id = f"jsm:{_BASE_URL}/browse/HR-500"
    malformed_id = "https://other.example.com/browse/SUP-102"

    failures = [
        ConnectorFailure(
            failed_document=DocumentFailure(
                document_id=ticket_doc_id,
                document_link=f"{_BASE_URL}/browse/SUP-102",
            ),
            failure_message="transient comment failure",
        ),
        ConnectorFailure(
            failed_document=DocumentFailure(
                document_id=out_of_scope_id,
                document_link=f"{_BASE_URL}/browse/HR-500",
            ),
            failure_message="out of scope",
        ),
        ConnectorFailure(
            failed_document=DocumentFailure(
                document_id=malformed_id,
                document_link=malformed_id,
            ),
            failure_message="malformed",
        ),
    ]

    with (
        patch.object(conn._session, "get", side_effect=fake_get),  # type: ignore[union-attr]
        patch(
            "onyx.file_processing.extract_file_text.get_unstructured_api_key",
            return_value=None,
        ),
    ):
        items = list(conn.reindex(failures))

    docs = [item for item in items if isinstance(item, Document)]
    nodes = [item for item in items if isinstance(item, HierarchyNode)]
    reindex_failures = [item for item in items if isinstance(item, ConnectorFailure)]

    assert [n.raw_node_id for n in nodes] == ["SUP"]
    assert {d.id for d in docs} == {ticket_doc_id, att_doc_id}
    assert {
        f.failed_document.document_id
        for f in reindex_failures
        if f.failed_document is not None
    } == {out_of_scope_id, malformed_id}

    # Attachment-only failure recovery also works without re-emitting the ticket doc
    att_only_failure = [
        ConnectorFailure(
            failed_document=DocumentFailure(
                document_id=att_doc_id,
                document_link=f"{_BASE_URL}/browse/SUP-102",
            ),
            failure_message="attachment fetch failed",
        )
    ]
    with (
        patch.object(conn._session, "get", side_effect=fake_get),  # type: ignore[union-attr]
        patch(
            "onyx.file_processing.extract_file_text.get_unstructured_api_key",
            return_value=None,
        ),
    ):
        att_items = list(conn.reindex(att_only_failure))
    att_docs = [item for item in att_items if isinstance(item, Document)]
    assert [d.id for d in att_docs] == [att_doc_id]


def test_reindex_isolates_ticket_level_403_but_fails_credential_wide_403() -> None:
    conn = _make_connector(project_key="SUP")
    ticket_restricted = f"jsm:{_BASE_URL}/browse/SUP-403"
    ticket_ok = f"jsm:{_BASE_URL}/browse/SUP-102"
    failures = [
        ConnectorFailure(
            failed_document=DocumentFailure(
                document_id=ticket_restricted,
                document_link=f"{_BASE_URL}/browse/SUP-403",
            ),
            failure_message="prior failure",
        ),
        ConnectorFailure(
            failed_document=DocumentFailure(
                document_id=ticket_ok,
                document_link=f"{_BASE_URL}/browse/SUP-102",
            ),
            failure_message="prior failure",
        ),
    ]

    # 1. Ticket-level 403 (/servicedesk probe succeeds): records failure and continues to SUP-102
    def fake_get_ticket_403(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request/SUP-403"):
            return _make_response(
                403, content=b"You do not have permission to view this request"
            )
        if url.endswith("/rest/servicedeskapi/request/SUP-102"):
            return _make_response(200, _REQUEST_SUP_2)
        if url.endswith("/rest/servicedeskapi/request/SUP-102/comment"):
            return _make_response(200, {"values": [], "isLastPage": True})
        if url.endswith("/rest/api/2/issue/SUP-102"):
            return _make_response(
                200, {"fields": {"updated": "2026-11-01T09:00:00.000+0000"}}
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(conn._session, "get", side_effect=fake_get_ticket_403):  # type: ignore[union-attr]
        items = list(conn.reindex(failures))

    docs = [item for item in items if isinstance(item, Document)]
    reindex_failures = [item for item in items if isinstance(item, ConnectorFailure)]
    assert [d.id for d in docs] == [ticket_ok]
    assert [
        f.failed_document.document_id
        for f in reindex_failures
        if f.failed_document is not None
    ] == [ticket_restricted]

    # 2. Credential-wide 403 (/servicedesk probe also returns 403): aborts with InsufficientPermissionsError
    servicedesk_calls = 0

    def fake_get_cred_403(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        nonlocal servicedesk_calls
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            servicedesk_calls += 1
            if servicedesk_calls == 1:
                return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
            return _make_response(403, content=b"Token lacks JSM scope")
        if url.endswith("/rest/servicedeskapi/request/SUP-403"):
            return _make_response(403, content=b"Token lacks JSM scope")
        raise AssertionError(f"Should abort before fetching later tickets: {url}")

    with (
        patch.object(conn._session, "get", side_effect=fake_get_cred_403),  # type: ignore[union-attr]
        pytest.raises(InsufficientPermissionsError),
    ):
        list(conn.reindex(failures))


def test_scoped_token_routes_attachment_downloads_via_gateway_and_keeps_canonical_link() -> (
    None
):
    conn = _make_connector(
        project_key="SUP", scoped_token=True, include_attachments=True
    )
    canonical_att_url = f"{_BASE_URL}/rest/servicedeskapi/servicedesk/1/request/SUP-101/attachment/content/9001"
    gateway_att_url = (
        "https://api.atlassian.com/ex/jira/cloud-abc-123"
        "/rest/servicedeskapi/servicedesk/1/request/SUP-101/attachment/content/9001"
    )
    att_record = {
        "id": "9001",
        "filename": "trace.txt",
        "mimeType": "text/plain",
        "size": 24,
        "created": {"iso8601": "2026-12-06T12:00:00+0000"},
        "_links": {"content": canonical_att_url},
    }
    seen_urls: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> MagicMock:  # noqa: ARG001
        seen_urls.append(url)
        if url == gateway_att_url:
            return _make_response(200, content=b"scoped gateway attachment")
        if url.endswith("/_edge/tenant_info"):
            return _make_response(200, {"cloudId": "cloud-abc-123"})
        if url.endswith("/ex/jira/cloud-abc-123/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if (
            "/ex/jira/cloud-abc-123/rest/servicedeskapi/request" in url
            and "/comment" not in url
            and "/attachment" not in url
            and not url.endswith("/SUP-101")
        ):
            return _make_response(200, {"values": [_REQUEST_SUP_1], "isLastPage": True})
        if url.endswith("/ex/jira/cloud-abc-123/rest/servicedeskapi/request/SUP-101"):
            return _make_response(200, _REQUEST_SUP_1)
        if "/ex/jira/cloud-abc-123/rest/servicedeskapi/request/SUP-101/comment" in url:
            return _make_response(200, {"values": [], "isLastPage": True})
        if "/ex/jira/cloud-abc-123/rest/api/2/issue/SUP-101" in url:
            return _make_response(
                200, {"fields": {"updated": "2026-12-06T12:00:00.000+0000"}}
            )
        if (
            "/ex/jira/cloud-abc-123/rest/servicedeskapi/request/SUP-101/attachment"
            in url
        ):
            return _make_response(200, {"values": [att_record], "isLastPage": True})
        if url == gateway_att_url:
            return _make_response(200, content=b"scoped gateway attachment")
        raise AssertionError(f"Unexpected or unrewritten URL: {url}")

    with (
        patch.object(conn._session, "get", side_effect=fake_get),  # type: ignore[union-attr]
        patch(
            "onyx.file_processing.extract_file_text.get_unstructured_api_key",
            return_value=None,
        ),
    ):
        items = _drain_checkpoints(conn)
        att_doc_id = f"jsm:{_BASE_URL}/browse/SUP-101#attachment:9001"
        reindex_items = list(
            conn.reindex(
                [
                    ConnectorFailure(
                        failed_document=DocumentFailure(
                            document_id=att_doc_id,
                            document_link=f"{_BASE_URL}/browse/SUP-101",
                        ),
                        failure_message="retry attachment",
                    )
                ]
            )
        )

    att_docs = [d for d in items if isinstance(d, Document) and d.id == att_doc_id]
    reindex_att_docs = [
        d for d in reindex_items if isinstance(d, Document) and d.id == att_doc_id
    ]
    assert len(att_docs) == 1
    assert len(reindex_att_docs) == 1
    assert isinstance(att_docs[0].sections[0], TextSection)
    assert att_docs[0].sections[0].link == canonical_att_url
    assert isinstance(reindex_att_docs[0].sections[0], TextSection)
    assert reindex_att_docs[0].sections[0].link == canonical_att_url
    assert gateway_att_url in seen_urls
    assert canonical_att_url not in seen_urls


def test_slim_docs_detects_multipage_shift_and_absorbs_small_deletion_overlap() -> None:
    conn = _make_connector(project_key="SUP")

    def make_req(idx: int) -> dict[str, Any]:
        return {
            "issueId": str(30000 + idx),
            "issueKey": f"SUP-{idx}",
            "serviceDeskId": "1",
            "createdDate": {"epochMillis": 1796000000000},
        }

    all_reqs = [make_req(i) for i in range(1, 7)]

    # 1. Stable multi-page walk with boundary overlap emits every ticket once
    def fake_get_stable(url: str, **kwargs: Any) -> MagicMock:
        params = kwargs.get("params") or {}
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            start = int(params.get("start", 0))
            chunk = all_reqs[start : start + 4]
            return _make_response(
                200, {"values": chunk, "isLastPage": start + 4 >= len(all_reqs)}
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(conn._session, "get", side_effect=fake_get_stable):  # type: ignore[union-attr]
        slim_ids = [
            item.id
            for batch in conn.retrieve_all_slim_docs()
            for item in batch
            if isinstance(item, SlimDocument)
        ]
    assert slim_ids == [f"jsm:{_BASE_URL}/browse/SUP-{i}" for i in range(1, 7)]

    # 2. Activity reorders page 0 mid-walk -> raises RuntimeError so pruning aborts
    req_calls = 0

    def fake_get_activity_shift(url: str, **kwargs: Any) -> MagicMock:
        nonlocal req_calls
        params = kwargs.get("params") or {}
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            req_calls += 1
            start = int(params.get("start", 0))
            if req_calls == 1:
                return _make_response(
                    200, {"values": all_reqs[0:4], "isLastPage": False}
                )
            if start > 0:
                return _make_response(
                    200, {"values": all_reqs[start : start + 4], "isLastPage": True}
                )
            # Post-walk page-0 check sees SUP-6 moved to the top after activity
            reordered = [all_reqs[5], all_reqs[0], all_reqs[1], all_reqs[2]]
            return _make_response(200, {"values": reordered, "isLastPage": False})
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        patch.object(conn._session, "get", side_effect=fake_get_activity_shift),  # type: ignore[union-attr]
        pytest.raises(RuntimeError, match="request ordering shifted"),
    ):
        list(conn.retrieve_all_slim_docs())

    # 3. Large deletion shift breaks overlap anchor -> raises RuntimeError immediately
    def fake_get_large_shift(url: str, **kwargs: Any) -> MagicMock:
        params = kwargs.get("params") or {}
        if url.endswith("/rest/servicedeskapi/servicedesk"):
            return _make_response(200, {"values": [_DESK_SUP], "isLastPage": True})
        if url.endswith("/rest/servicedeskapi/request"):
            start = int(params.get("start", 0))
            if start == 0:
                return _make_response(
                    200, {"values": all_reqs[0:4], "isLastPage": False}
                )
            return _make_response(200, {"values": [make_req(99)], "isLastPage": True})
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        patch.object(conn._session, "get", side_effect=fake_get_large_shift),  # type: ignore[union-attr]
        pytest.raises(RuntimeError, match="pagination shift detected"),
    ):
        list(conn.retrieve_all_slim_docs())
