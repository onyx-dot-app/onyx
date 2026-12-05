import time
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.jira.connector import JiraConnectorCheckpoint, process_jira_issue
from onyx.connectors.jira.models import JiraIssueIdPage
from onyx.connectors.jira.source_operations import JiraApiError, JiraSourceOperations
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
    jira_service_management_planning_rule,
)
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
    build_jsm_document_id,
    build_jsm_jql_query,
    extract_jsm_metadata,
    parse_jsm_document_id,
    process_jsm_issue,
    resolve_request_participants_field_ids,
)
from onyx.connectors.models import (
    ConnectorFailure,
    Document,
    DocumentFailure,
    HierarchyNode,
    SlimDocument,
    TextSection,
)
from onyx.connectors.planning_rule import ScopeDirection

_PARTICIPANTS_FIELD_META = [
    {
        "id": "customfield_10008",
        "name": "Approvers",
        "custom": True,
        "schema": {
            "type": "array",
            "items": "user",
            "custom": "com.atlassian.jira.plugin.system.customfieldtypes:multiuserpicker",
        },
    },
    {
        "id": "customfield_10013",
        "name": "Request participants",
        "custom": True,
        "schema": {
            "type": "array",
            "items": "user",
            "custom": "com.atlassian.servicedesk:sd-request-participants",
        },
    },
]


def _make_mock_jsm_issue(
    key: str = "SD-101",
    summary: str = "VPN connection failing",
    project_key: str = "SD",
    project_name: str = "IT Service Desk",
    labels: list[str] | None = None,
    description: str = "User cannot connect to corporate VPN.",
) -> dict[str, Any]:
    """Build a synthetic Jira Service Management issue payload for unit tests."""
    return {
        "key": key,
        "names": {
            "customfield_10010": "Customer Request Type",
            "customfield_10011": "Time to resolution",
            "customfield_10012": "Organizations",
            "customfield_10013": "Request participants",
        },
        "fields": {
            "summary": summary,
            "description": description,
            "created": "2025-05-01T10:00:00.000+0000",
            "updated": "2025-05-02T12:00:00.000+0000",
            "priority": {"name": "High"},
            "status": {"name": "Waiting for support"},
            "issuetype": {"name": "Service Request"},
            "labels": labels or [],
            "project": {
                "key": project_key,
                "name": project_name,
                "projectTypeKey": "service_desk",
            },
            "reporter": {
                "displayName": "Alice Requester",
                "emailAddress": "alice@example.com",
            },
            "assignee": {
                "displayName": "Bob Agent",
                "emailAddress": "bob@example.com",
            },
            "comment": {
                "comments": [
                    {
                        "author": {"emailAddress": "bob@example.com"},
                        "body": "Investigating VPN gateway logs.",
                    }
                ]
            },
            "customfield_10010": {
                "serviceDeskId": "4",
                "requestType": {
                    "id": "17",
                    "name": "Get IT help",
                    "serviceDeskId": "4",
                },
            },
            "customfield_10011": {
                "ongoingCycle": {
                    "breached": False,
                }
            },
            "customfield_10012": [
                {
                    "id": "1",
                    "name": "Acme Corp",
                    "_links": {
                        "self": "https://jira.example.com/rest/servicedeskapi/organization/1"
                    },
                }
            ],
            "customfield_10013": [
                {
                    "accountId": "u-2",
                    "displayName": "Carol Watcher",
                    "emailAddress": "carol@example.com",
                }
            ],
        },
    }


def test_build_jsm_jql_query_defaults_to_service_desk_project_type() -> None:
    """Verify JQL scoping defaults to service_desk and honors project or custom JQL."""
    start = datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp()
    end = datetime(2025, 1, 2, tzinfo=timezone.utc).timestamp()

    q_all = build_jsm_jql_query(project_key=None, jql_query=None, start=start, end=end)
    assert q_all.startswith('projectType = "service_desk" AND updated >=')

    q_proj = build_jsm_jql_query(project_key="SD", jql_query=None, start=start, end=end)
    assert q_proj.startswith('project = "SD" AND updated >=')

    q_custom = build_jsm_jql_query(
        project_key="SD",
        jql_query='project = "SD" AND status = "Open"',
        start=start,
        end=end,
    )
    assert q_custom.startswith('(project = "SD" AND status = "Open") AND updated >=')


def test_extract_jsm_metadata_and_process_jsm_issue() -> None:
    """Verify JSM metadata extraction, SLA aggregation, and separate document ID namespace."""
    raw_issue = _make_mock_jsm_issue()
    raw_issue["fields"]["watches"] = [
        {"accountId": "w-1", "displayName": "Non Custom Watcher"}
    ]
    participant_ids = resolve_request_participants_field_ids(_PARTICIPANTS_FIELD_META)
    assert participant_ids == frozenset({"customfield_10013"})

    meta = extract_jsm_metadata(
        raw_issue, request_participants_field_ids=participant_ids
    )
    assert meta == {
        "request_type": "Get IT help",
        "service_desk_id": "4",
        "sla_breached": "False",
        "organizations": ["Acme Corp"],
        "request_participants": ["Carol Watcher"],
    }

    # Verify a breached SLA field is not overwritten by a subsequent non-breached SLA field
    multi_sla_issue = _make_mock_jsm_issue()
    multi_sla_issue["fields"]["customfield_10011"] = {
        "ongoingCycle": {"breached": True}
    }
    multi_sla_issue["fields"]["customfield_10009"] = {
        "ongoingCycle": {"breached": False}
    }
    assert extract_jsm_metadata(multi_sla_issue)["sla_breached"] == "True"

    jira_doc = process_jira_issue("https://jira.example.com", raw_issue)
    jsm_doc = process_jsm_issue(
        "https://jira.example.com",
        raw_issue,
        request_participants_field_ids=participant_ids,
    )
    assert jira_doc is not None
    assert jsm_doc is not None
    assert jira_doc.id == "https://jira.example.com/browse/SD-101"
    assert (
        jsm_doc.id == "jira_service_management:https://jira.example.com/browse/SD-101"
    )
    assert jsm_doc.id != jira_doc.id
    assert jsm_doc.sections[0].link == "https://jira.example.com/browse/SD-101"
    assert jsm_doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert jsm_doc.semantic_identifier == "SD-101: VPN connection failing"
    assert jsm_doc.metadata["request_type"] == "Get IT help"
    assert jsm_doc.metadata["service_desk_id"] == "4"
    assert jsm_doc.metadata["sla_breached"] == "False"
    assert jsm_doc.metadata["organizations"] == ["Acme Corp"]
    assert jsm_doc.metadata["request_participants"] == ["Carol Watcher"]
    assert parse_jsm_document_id("https://jira.example.com", jsm_doc.id) == "SD-101"
    assert parse_jsm_document_id("https://jira.example.com", jira_doc.id) is None


def test_request_participants_identified_by_field_id_in_both_orders() -> None:
    """Verify Approvers cannot be recorded as request_participants regardless of field order."""
    participant_ids = resolve_request_participants_field_ids(_PARTICIPANTS_FIELD_META)
    approvers = [
        {
            "accountId": "approver-1",
            "displayName": "Dave Approver",
            "emailAddress": "dave@example.com",
        }
    ]
    participants = [
        {
            "accountId": "u-2",
            "displayName": "Carol Watcher",
            "emailAddress": "carol@example.com",
        }
    ]

    # Order 1: Approvers appears before Request participants
    issue_approvers_first = {
        "key": "SD-201",
        "fields": {
            "customfield_10008": approvers,
            "customfield_10013": participants,
        },
    }
    # Order 2: Request participants appears before Approvers
    issue_participants_first = {
        "key": "SD-201",
        "fields": {
            "customfield_10013": participants,
            "customfield_10008": approvers,
        },
    }
    # Approvers only (no Request participants populated)
    issue_approvers_only = {
        "key": "SD-202",
        "fields": {
            "customfield_10008": approvers,
        },
    }

    assert extract_jsm_metadata(
        issue_approvers_first, request_participants_field_ids=participant_ids
    )["request_participants"] == ["Carol Watcher"]
    assert extract_jsm_metadata(
        issue_participants_first, request_participants_field_ids=participant_ids
    )["request_participants"] == ["Carol Watcher"]
    assert "request_participants" not in extract_jsm_metadata(
        issue_approvers_only, request_participants_field_ids=participant_ids
    )


def test_process_jsm_issue_indexes_oversized_tickets() -> None:
    """Verify oversized JSM tickets are indexed rather than skipped."""
    large_description = "Incident log line\n" * 8000  # > 100 KB default Jira cap
    oversized_issue = _make_mock_jsm_issue(
        key="SD-999",
        summary="Major production outage",
        description=large_description,
    )

    # Traditional Jira processor still skips oversized issues by default
    assert process_jira_issue("https://jira.example.com", oversized_issue) is None

    # JSM processor indexes oversized service desk tickets instead of dropping them
    jsm_doc = process_jsm_issue("https://jira.example.com", oversized_issue)
    assert jsm_doc is not None
    assert jsm_doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert (
        jsm_doc.id == "jira_service_management:https://jira.example.com/browse/SD-999"
    )
    assert jsm_doc.sections[0].link == "https://jira.example.com/browse/SD-999"
    assert isinstance(jsm_doc.sections[0], TextSection)
    assert large_description in jsm_doc.sections[0].text

    with patch("onyx.connectors.jira.connector.JIRA_CONNECTOR_MAX_TICKET_SIZE", 50):
        small_issue = _make_mock_jsm_issue(key="SD-1000")
        assert process_jira_issue("https://jira.example.com", small_issue) is None
        indexed = process_jsm_issue("https://jira.example.com", small_issue)
        assert indexed is not None
        assert (
            indexed.id
            == "jira_service_management:https://jira.example.com/browse/SD-1000"
        )


def test_jsm_connector_load_credentials_checkpoint_slim_and_reindex() -> None:
    """Verify JSM document IDs across checkpointed indexing, slim docs, and reindex."""
    connector = JiraServiceManagementConnector(
        jira_base_url="https://jira.example.com/",
        project_key="SD",
    )
    credentials = {
        "jira_user_email": "agent@example.com",
        "jira_api_token": "secret-token",
    }
    connector.load_credentials(credentials)
    assert isinstance(connector.source_operations, JiraSourceOperations)

    mock_ops = MagicMock(spec=JiraSourceOperations)
    mock_ops._is_cloud.return_value = False
    mock_ops.list_fields.return_value = _PARTICIPANTS_FIELD_META
    mock_ops.search_issues.side_effect = [
        [_make_mock_jsm_issue("SD-101"), _make_mock_jsm_issue("SD-102")],
        [],
    ]
    connector._source_operations = mock_ops

    checkpoint = connector.build_dummy_checkpoint()
    gen = connector.load_from_checkpoint(0, time.time(), checkpoint)
    yielded: list[Any] = []
    try:
        while True:
            yielded.append(next(gen))
    except StopIteration as stop:
        next_cp = stop.value

    docs = [item for item in yielded if isinstance(item, Document)]
    nodes = [item for item in yielded if isinstance(item, HierarchyNode)]
    assert len(docs) == 2
    assert len(nodes) == 1
    assert [d.id for d in docs] == [
        "jira_service_management:https://jira.example.com/browse/SD-101",
        "jira_service_management:https://jira.example.com/browse/SD-102",
    ]
    assert [d.sections[0].link for d in docs] == [
        "https://jira.example.com/browse/SD-101",
        "https://jira.example.com/browse/SD-102",
    ]
    assert all(d.source == DocumentSource.JIRA_SERVICE_MANAGEMENT for d in docs)
    assert all(d.metadata["request_participants"] == ["Carol Watcher"] for d in docs)
    assert next_cp.has_more is False

    mock_ops.search_issues.side_effect = None
    mock_ops.search_issues.return_value = [
        _make_mock_jsm_issue("SD-101"),
        _make_mock_jsm_issue("SD-102"),
    ]
    slim_batches = list(connector.retrieve_all_slim_docs(0, time.time()))
    slim_docs = [
        item
        for batch in slim_batches
        for item in batch
        if isinstance(item, SlimDocument)
    ]
    assert [s.id for s in slim_docs] == [
        "jira_service_management:https://jira.example.com/browse/SD-101",
        "jira_service_management:https://jira.example.com/browse/SD-102",
    ]

    # Reindex accepts JSM-namespaced IDs, rejects bare Jira URLs, and preserves browse links
    mock_ops.search_issues.side_effect = [[_make_mock_jsm_issue("SD-101")], []]
    reindex_results = list(
        connector.reindex(
            [
                ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=build_jsm_document_id(
                            "https://jira.example.com", "SD-101"
                        ),
                        document_link="https://jira.example.com/browse/SD-101",
                    ),
                    failure_message="transient failure",
                ),
                ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=build_jsm_document_id(
                            "https://jira.example.com", "SD-404"
                        ),
                        document_link="https://jira.example.com/browse/SD-404",
                    ),
                    failure_message="missing ticket",
                ),
                ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id="https://jira.example.com/browse/SD-102",
                        document_link="https://jira.example.com/browse/SD-102",
                    ),
                    failure_message="wrong namespace",
                ),
            ]
        )
    )
    reindexed_docs = [r for r in reindex_results if isinstance(r, Document)]
    reindex_failures = {
        r.failed_document.document_id: r
        for r in reindex_results
        if isinstance(r, ConnectorFailure) and r.failed_document is not None
    }
    assert [d.id for d in reindexed_docs] == [
        "jira_service_management:https://jira.example.com/browse/SD-101"
    ]
    assert (
        "not a Jira Service Management document ID"
        in reindex_failures["https://jira.example.com/browse/SD-102"].failure_message
    )
    missing_failure = reindex_failures[
        "jira_service_management:https://jira.example.com/browse/SD-404"
    ]
    assert missing_failure.failed_document is not None
    assert (
        missing_failure.failed_document.document_link
        == "https://jira.example.com/browse/SD-404"
    )


def test_jsm_server_dc_resolves_service_desk_projects() -> None:
    """Verify Server/DC resolves missing projectTypeKey values and fails closed when unknown."""
    connector = JiraServiceManagementConnector(
        jira_base_url="https://jira.example.com",
    )
    mock_ops = MagicMock(spec=JiraSourceOperations)
    mock_ops._is_cloud.return_value = False
    mock_ops.list_projects.return_value = [
        {"key": "SD", "projectTypeKey": "service_desk"},
        {"key": "ENG", "projectTypeKey": "software"},
        {"key": "NO_TYPE_SW"},
        {"key": "NO_TYPE_SD"},
    ]
    mock_ops.get_project.side_effect = [
        {"key": "NO_TYPE_SW", "projectTypeKey": "software"},
        {"key": "NO_TYPE_SD", "projectTypeKey": "service_desk"},
    ]
    connector._source_operations = mock_ops

    jql = connector._get_jql_query(0, 100)
    assert jql.startswith('project in ("NO_TYPE_SD", "SD") AND updated >=')

    # Projects whose projectTypeKey still cannot be determined must fail closed
    unknown_type_connector = JiraServiceManagementConnector(
        jira_base_url="https://jira.example.com",
    )
    unknown_ops = MagicMock(spec=JiraSourceOperations)
    unknown_ops._is_cloud.return_value = False
    unknown_ops.list_projects.return_value = [
        {"key": "SD", "projectTypeKey": "service_desk"},
        {"key": "MYSTERY"},
    ]
    unknown_ops.get_project.return_value = {"key": "MYSTERY"}
    unknown_type_connector._source_operations = unknown_ops
    with pytest.raises(
        ConnectorValidationError, match="Could not determine projectTypeKey"
    ):
        unknown_type_connector.validate_connector_settings()

    # Verify list_projects() errors are converted to typed connector exceptions on Server/DC path
    failing_connector = JiraServiceManagementConnector(
        jira_base_url="https://jira.example.com",
    )
    failing_ops = MagicMock(spec=JiraSourceOperations)
    failing_ops._is_cloud.return_value = False
    failing_ops.list_projects.side_effect = JiraApiError("unauth", status_code=401)
    failing_connector._source_operations = failing_ops
    with pytest.raises(CredentialExpiredError):
        failing_connector._get_jql_query(0, 100)


def test_jsm_server_dc_checkpoint_restarts_when_service_desk_scope_changes() -> None:
    """Verify Server/DC checkpoint preserves offset when scope holds and restarts on scope drift."""
    first_connector = JiraServiceManagementConnector(
        jira_base_url="https://jira.example.com",
    )
    first_ops = MagicMock(spec=JiraSourceOperations)
    first_ops._is_cloud.return_value = False
    first_ops.list_fields.return_value = _PARTICIPANTS_FIELD_META
    first_ops.list_projects.return_value = [
        {"key": "SD1", "projectTypeKey": "service_desk"},
        {"key": "SD2", "projectTypeKey": "service_desk"},
    ]
    first_ops.search_issues.return_value = [
        _make_mock_jsm_issue(f"SD1-{i}", project_key="SD1") for i in range(50)
    ]
    first_connector._source_operations = first_ops

    gen1 = first_connector.load_from_checkpoint(
        0, 1000, first_connector.build_dummy_checkpoint()
    )
    try:
        while True:
            next(gen1)
    except StopIteration as stop:
        cp_after_page_1: JiraConnectorCheckpoint = stop.value

    assert cp_after_page_1.has_more is True
    assert cp_after_page_1.offset == 50
    assert cp_after_page_1.scope_clause == 'project in ("SD1", "SD2")'

    # Unchanged scope on a fresh connector instance resumes at offset=50
    same_scope_connector = JiraServiceManagementConnector(
        jira_base_url="https://jira.example.com",
    )
    same_ops = MagicMock(spec=JiraSourceOperations)
    same_ops._is_cloud.return_value = False
    same_ops.list_fields.return_value = _PARTICIPANTS_FIELD_META
    same_ops.list_projects.return_value = [
        {"key": "SD2", "projectTypeKey": "service_desk"},
        {"key": "SD1", "projectTypeKey": "service_desk"},
    ]
    same_ops.search_issues.return_value = [
        _make_mock_jsm_issue("SD2-1", project_key="SD2")
    ]
    same_scope_connector._source_operations = same_ops

    list(same_scope_connector.load_from_checkpoint(0, 1000, cp_after_page_1))
    assert same_ops.search_issues.call_args.kwargs["start_at"] == 50

    # Changed scope (SD1 removed/retyped) restarts pagination from start_at=0 so SD2 tickets are not skipped
    drifted_connector = JiraServiceManagementConnector(
        jira_base_url="https://jira.example.com",
    )
    drifted_ops = MagicMock(spec=JiraSourceOperations)
    drifted_ops._is_cloud.return_value = False
    drifted_ops.list_fields.return_value = _PARTICIPANTS_FIELD_META
    drifted_ops.list_projects.return_value = [
        {"key": "SD1", "projectTypeKey": "software"},
        {"key": "SD2", "projectTypeKey": "service_desk"},
    ]
    drifted_ops.search_issues.return_value = [
        _make_mock_jsm_issue("SD2-1", project_key="SD2"),
        _make_mock_jsm_issue("SD2-2", project_key="SD2"),
    ]
    drifted_connector._source_operations = drifted_ops

    gen_drifted = drifted_connector.load_from_checkpoint(0, 1000, cp_after_page_1)
    drifted_docs: list[Document] = []
    try:
        while True:
            item = next(gen_drifted)
            if isinstance(item, Document):
                drifted_docs.append(item)
    except StopIteration as stop:
        cp_after_drift: JiraConnectorCheckpoint = stop.value

    assert drifted_ops.search_issues.call_args.kwargs["start_at"] == 0
    assert len(drifted_docs) == 2
    assert cp_after_drift.scope_clause == 'project in ("SD2")'


def test_jsm_reindex_fails_run_when_no_service_desk_projects() -> None:
    """Verify reindex fails the run upfront when no service_desk projects exist."""
    connector = JiraServiceManagementConnector(
        jira_base_url="https://jira.example.com",
    )
    mock_ops = MagicMock(spec=JiraSourceOperations)
    mock_ops._is_cloud.return_value = False
    mock_ops.list_projects.return_value = [
        {"key": "ENG", "projectTypeKey": "software"},
    ]
    connector._source_operations = mock_ops

    failures = [
        ConnectorFailure(
            failed_document=DocumentFailure(
                document_id=build_jsm_document_id("https://jira.example.com", "SD-1"),
                document_link="https://jira.example.com/browse/SD-1",
            ),
            failure_message="previous failure",
        ),
        ConnectorFailure(
            failed_document=DocumentFailure(
                document_id=build_jsm_document_id("https://jira.example.com", "SD-2"),
                document_link="https://jira.example.com/browse/SD-2",
            ),
            failure_message="previous failure",
        ),
    ]
    with pytest.raises(ConnectorValidationError, match="No Jira Service Management"):
        list(connector.reindex(failures))


def test_jsm_validate_connector_settings() -> None:
    """Verify settings validation across project, custom JQL, Cloud default, and auth errors."""
    connector = JiraServiceManagementConnector(
        jira_base_url="https://jira.example.com",
        project_key="SD",
    )
    mock_ops = MagicMock(spec=JiraSourceOperations)
    mock_ops._is_cloud.return_value = True
    connector._source_operations = mock_ops

    mock_ops.get_project.return_value = {"key": "SD", "projectTypeKey": "service_desk"}
    connector.validate_connector_settings()

    mock_ops.get_project.return_value = {"key": "ENG", "projectTypeKey": "software"}
    with pytest.raises(ConnectorValidationError, match="expected 'service_desk'"):
        connector.validate_connector_settings()

    mock_ops.get_project.return_value = {"key": "UNKNOWN"}
    with pytest.raises(ConnectorValidationError, match="expected 'service_desk'"):
        connector.validate_connector_settings()

    mock_ops.get_project.side_effect = JiraApiError("unauth", status_code=401)
    with pytest.raises(CredentialExpiredError):
        connector.validate_connector_settings()

    mock_ops.get_project.side_effect = JiraApiError("forbidden", status_code=403)
    with pytest.raises(InsufficientPermissionsError):
        connector.validate_connector_settings()

    # Custom JQL validation preserves typed auth/permission/JQL errors from _perform_jql_search
    jql_connector = JiraServiceManagementConnector(
        jira_base_url="https://jira.example.com",
        jql_query='project = "SD"',
    )
    jql_ops = MagicMock(spec=JiraSourceOperations)
    jql_ops._is_cloud.return_value = True
    jql_connector._source_operations = jql_ops

    jql_ops.search_issue_ids.return_value = JiraIssueIdPage(
        issue_ids=[], next_page_token=None
    )
    jql_connector.validate_connector_settings()

    jql_ops.search_issue_ids.side_effect = JiraApiError("unauth", status_code=401)
    with pytest.raises(CredentialExpiredError):
        jql_connector.validate_connector_settings()

    jql_ops.search_issue_ids.side_effect = JiraApiError("forbidden", status_code=403)
    with pytest.raises(InsufficientPermissionsError):
        jql_connector.validate_connector_settings()

    jql_ops.search_issue_ids.side_effect = JiraApiError(
        "bad jql",
        status_code=400,
        body='{"errorMessages": ["Error in the JQL Query"]}',
    )
    with pytest.raises(ConnectorValidationError, match="Invalid JQL query"):
        jql_connector.validate_connector_settings()

    jql_ops.search_issue_ids.side_effect = JiraApiError(
        "server error", status_code=500, body="Internal Server Error"
    )
    with pytest.raises(ConnectorValidationError, match="HTTP 500"):
        jql_connector.validate_connector_settings()

    # Cloud no-project validation path: list_projects() failures raise typed connector errors
    cloud_all_connector = JiraServiceManagementConnector(
        jira_base_url="https://jira.example.com",
    )
    cloud_ops = MagicMock(spec=JiraSourceOperations)
    cloud_ops._is_cloud.return_value = True
    cloud_ops.list_projects.side_effect = JiraApiError("unauth", status_code=401)
    cloud_all_connector._source_operations = cloud_ops
    with pytest.raises(CredentialExpiredError):
        cloud_all_connector.validate_connector_settings()

    cloud_ops.list_projects.side_effect = JiraApiError("forbidden", status_code=403)
    with pytest.raises(InsufficientPermissionsError):
        cloud_all_connector.validate_connector_settings()


def test_jsm_config_and_planning_rule() -> None:
    """Verify JSM planning rule ignores project_key only when non-blank JQL is set."""
    cfg1 = JiraServiceManagementConnectorConfig(
        jira_base_url="https://jira.example.com",
        project_key="SD",
        jql_query='project = "SD"',
    )
    cfg2 = JiraServiceManagementConnectorConfig(
        jira_base_url="https://jira.example.com",
        project_key="OTHER",
        jql_query='project = "SD"',
    )
    override = jira_service_management_planning_rule(cfg1, cfg2)
    assert override is not None
    assert override.scope_directions == {"project_key": ScopeDirection.NONE}

    # Whitespace-only jql_query is treated as unset
    cfg_blank = JiraServiceManagementConnectorConfig(
        jira_base_url="https://jira.example.com",
        project_key="OTHER",
        jql_query="   ",
    )
    assert jira_service_management_planning_rule(cfg1, cfg_blank) is None
