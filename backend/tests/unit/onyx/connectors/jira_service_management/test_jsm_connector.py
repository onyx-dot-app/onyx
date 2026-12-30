"""Unit tests for JiraServiceManagementConnector."""

from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, create_autospec, patch

import pytest
from pydantic import ValidationError

from onyx.configs.constants import DocumentSource
from onyx.connectors.credential_families import (
    is_credential_usable_for_source,
    to_source_credential_json,
    to_stored_credential_json,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    UnexpectedValidationError,
)
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
)
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
    build_jsm_document,
)
from onyx.connectors.jira_service_management.models import (
    JsmCheckpoint,
    JsmComment,
    JsmCommentPage,
    JsmCustomerRequest,
    JsmDateValue,
    JsmRequestFieldValue,
    JsmRequestLinks,
    JsmRequestPage,
    JsmRequestStatus,
    JsmRequestType,
    JsmServiceDesk,
    JsmSlaCycle,
    JsmSlaMetric,
    JsmSlaPage,
    JsmUser,
)
from onyx.connectors.jira_service_management.source_operations import (
    JiraServiceManagementSourceOperations,
    JsmApiError,
)
from onyx.connectors.models import (
    ConnectorFailure,
    ConnectorMissingCredentialError,
    Document,
    HierarchyNode,
    SlimDocument,
)
from onyx.db.enums import HierarchyNodeType
from onyx.utils.url import SSRFException


def _sample_desk() -> JsmServiceDesk:
    return JsmServiceDesk(
        id="10",
        project_id="10001",
        project_name="IT Help Desk",
        project_key="ITSD",
        portal_url="https://acme.atlassian.net/servicedesk/customer/portal/10",
    )


def _sample_request(
    issue_key: str = "ITSD-42",
    *,
    summary: str = "Laptop cannot join Wi-Fi",
    description: Any = "Tried rebooting, still fails.",
    created_ms: int = 1735516800000,
    status_ms: int = 1735520400000,
) -> JsmCustomerRequest:
    return JsmCustomerRequest(
        issue_id=issue_key.split("-")[-1],
        issue_key=issue_key,
        service_desk_id="10",
        request_type_id="1",
        request_type=JsmRequestType(id="1", name="IT Help"),
        created_date=JsmDateValue(epoch_millis=created_ms),
        reporter=JsmUser(
            account_id="u-1",
            display_name="Alice Customer",
            email_address="alice@example.com",
        ),
        participants=[
            JsmUser(
                account_id="u-2",
                display_name="Bob Manager",
                email_address="bob@example.com",
            )
        ],
        current_status=JsmRequestStatus(
            status="Waiting for support",
            status_category="NEW",
            status_date=JsmDateValue(epoch_millis=status_ms),
        ),
        request_field_values=[
            JsmRequestFieldValue(field_id="summary", label="Summary", value=summary),
            JsmRequestFieldValue(
                field_id="description", label="Description", value=description
            ),
            JsmRequestFieldValue(
                field_id="customfield_10010",
                label="Urgency",
                value={"value": "High"},
            ),
            JsmRequestFieldValue(
                field_id="customfield_10011",
                label="Affected Systems",
                value=[{"name": "Office Wi-Fi"}, {"name": "RADIUS"}],
            ),
        ],
        links=JsmRequestLinks(
            web=f"https://acme.atlassian.net/servicedesk/customer/portal/10/{issue_key}",
            agent=f"https://acme.atlassian.net/browse/{issue_key}",
        ),
    )


def _run_checkpoint_step(
    connector: JiraServiceManagementConnector,
    start: float,
    end: float,
    checkpoint: JsmCheckpoint,
) -> tuple[list[Document | HierarchyNode | ConnectorFailure], JsmCheckpoint]:
    gen = connector.load_from_checkpoint(start=start, end=end, checkpoint=checkpoint)
    items: list[Document | HierarchyNode | ConnectorFailure] = []
    while True:
        try:
            items.append(next(gen))
        except StopIteration as stop:
            return items, stop.value


def test_config_strips_project_key_and_rejects_blank() -> None:
    cfg = JiraServiceManagementConnectorConfig(
        jira_base_url="https://acme.atlassian.net",
        project_key="  ITSD  ",
    )
    assert cfg.project_key == "ITSD"
    assert cfg.include_internal_comments is False
    assert cfg.include_sla is True

    with pytest.raises(
        ValidationError, match="Enter a Jira Service Management project key"
    ):
        JiraServiceManagementConnectorConfig(
            jira_base_url="https://acme.atlassian.net",
            project_key="   ",
        )


def test_build_jsm_document_includes_adf_fields_comments_blacklist_and_slas() -> None:
    adf_description = {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": "Wi-Fi drops every 5 minutes."}],
            }
        ],
    }
    req = _sample_request(description=adf_description)
    comments = [
        JsmComment(
            id="1",
            body="Resetting your certificate now.",
            public=True,
            author=JsmUser(
                display_name="Support Agent", email_address="agent@acme.com"
            ),
            created=JsmDateValue(epoch_millis=1735524000000),
        ),
        JsmComment(
            id="2",
            body="Automated bot noise.",
            public=True,
            author=JsmUser(display_name="Bot", email_address="bot@acme.com"),
            created=JsmDateValue(epoch_millis=1735525000000),
        ),
        JsmComment(
            id="3",
            body="Internal triage note for L2.",
            public=False,
            author=JsmUser(display_name="Lead Eng", email_address="lead@acme.com"),
            created=JsmDateValue(epoch_millis=1735526000000),
        ),
    ]
    slas = [
        JsmSlaMetric(
            id="501",
            name="Time to first response",
            ongoing_cycle=JsmSlaCycle(
                breached=True,
                paused=False,
                goal_duration_friendly="1h",
                elapsed_time_friendly="1h 30m",
                remaining_time_friendly="-30m",
            ),
        )
    ]

    doc = build_jsm_document(
        jira_base_url="https://acme.atlassian.net",
        project_key="ITSD",
        project_name="IT Help Desk",
        request=req,
        comments=comments,
        slas=slas,
        comment_email_blacklist=frozenset({"bot@acme.com"}),
    )

    assert doc is not None
    assert doc.id == "https://acme.atlassian.net/browse/ITSD-42"
    assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert doc.semantic_identifier == "ITSD-42: Laptop cannot join Wi-Fi"
    assert doc.title == "ITSD-42 Laptop cannot join Wi-Fi"
    assert doc.parent_hierarchy_raw_node_id == "ITSD"
    assert doc.sections[0].link == (
        "https://acme.atlassian.net/servicedesk/customer/portal/10/ITSD-42"
    )
    text = doc.sections[0].text or ""
    assert "Wi-Fi drops every 5 minutes." in text
    assert "Urgency: High" in text
    assert "Affected Systems: Office Wi-Fi, RADIUS" in text
    assert "SLA - Time to first response: ongoing, breached" in text
    assert "Public Comment (Support Agent): Resetting your certificate now." in text
    assert "Internal Comment (Lead Eng): Internal triage note for L2." in text
    assert "Automated bot noise." not in text
    assert doc.metadata["request_type"] == "IT Help"
    assert doc.metadata["status"] == "Waiting for support"
    assert doc.metadata["sla_breached"] == "true"
    assert doc.metadata["reporter"] == "Alice Customer"
    assert doc.metadata["participants"] == ["Bob Manager"]
    assert doc.doc_updated_at == datetime.fromtimestamp(1735526000, tz=timezone.utc)


def test_build_jsm_document_skips_oversized_ticket() -> None:
    req = _sample_request(description="x" * 200)
    with patch(
        "onyx.connectors.jira_service_management.connector.JIRA_CONNECTOR_MAX_TICKET_SIZE",
        50,
    ):
        doc = build_jsm_document(
            jira_base_url="https://acme.atlassian.net",
            project_key="ITSD",
            project_name="IT Help Desk",
            request=req,
            comments=[],
            slas=[],
        )
    assert doc is None


def test_load_from_checkpoint_paginates_and_filters_time_window() -> None:
    ops = create_autospec(JiraServiceManagementSourceOperations, instance=True)
    ops.get_service_desk.return_value = _sample_desk()

    # Ticket 1 is inside [start, end]; Ticket 2 is older than start (filtered out);
    # Ticket 3 was created early but has a fresh comment inside [start, end].
    t1 = _sample_request("ITSD-1", created_ms=1735516800000, status_ms=1735520400000)
    t2 = _sample_request("ITSD-2", created_ms=1700000000000, status_ms=1700001000000)
    t3 = _sample_request("ITSD-3", created_ms=1700000000000, status_ms=1700001000000)

    ops.list_requests.side_effect = [
        JsmRequestPage(values=[t1, t2], start=0, limit=50, is_last_page=False),
        JsmRequestPage(values=[t3], start=2, limit=50, is_last_page=True),
    ]
    ops.list_request_comments.side_effect = [
        JsmCommentPage(values=[], is_last_page=True),
        JsmCommentPage(values=[], is_last_page=True),
        JsmCommentPage(
            values=[
                JsmComment(
                    id="c3",
                    body="Recent follow-up",
                    public=True,
                    created=JsmDateValue(epoch_millis=1735525000000),
                )
            ],
            is_last_page=True,
        ),
    ]
    ops.list_request_slas.return_value = JsmSlaPage(values=[], is_last_page=True)

    connector = JiraServiceManagementConnector(
        jira_base_url="https://acme.atlassian.net/",
        project_key="ITSD",
        include_internal_comments=False,
        include_sla=True,
    )
    connector._source_operations = ops

    start = 1735500000.0
    end = 1735600000.0
    cp = connector.build_dummy_checkpoint()

    items1, cp1 = _run_checkpoint_step(connector, start, end, cp)
    assert cp1.has_more is True
    assert cp1.start_at == 2
    assert cp1.yielded_hierarchy_node is True
    # Round-trip checkpoint through JSON
    cp1 = connector.validate_checkpoint_json(cp1.model_dump_json())

    items2, cp2 = _run_checkpoint_step(connector, start, end, cp1)
    assert cp2.has_more is False
    assert cp2.start_at == 3

    hierarchy_nodes = [i for i in items1 + items2 if isinstance(i, HierarchyNode)]
    docs = [i for i in items1 + items2 if isinstance(i, Document)]
    assert len(hierarchy_nodes) == 1
    assert hierarchy_nodes[0].raw_node_id == "ITSD"
    assert hierarchy_nodes[0].node_type == HierarchyNodeType.PROJECT
    assert [d.metadata["key"] for d in docs] == ["ITSD-1", "ITSD-3"]
    # Service desk lookup happened only once across both checkpoint calls
    ops.get_service_desk.assert_called_once()


def test_load_from_checkpoint_handles_per_ticket_failure_and_raises_auth_errors() -> (
    None
):
    ops = create_autospec(JiraServiceManagementSourceOperations, instance=True)
    ops.get_service_desk.return_value = _sample_desk()
    ops.list_requests.return_value = JsmRequestPage(
        values=[_sample_request("ITSD-10"), _sample_request("ITSD-11")],
        start=0,
        limit=50,
        is_last_page=True,
    )
    ops.list_request_comments.side_effect = [
        JsmApiError("Server error", status_code=500),
        JsmCommentPage(values=[], is_last_page=True),
    ]
    ops.list_request_slas.return_value = JsmSlaPage(values=[], is_last_page=True)

    connector = JiraServiceManagementConnector(
        jira_base_url="https://acme.atlassian.net",
        project_key="ITSD",
        include_sla=False,
    )
    connector._source_operations = ops

    items, cp = _run_checkpoint_step(
        connector, 0.0, 1800000000.0, connector.build_dummy_checkpoint()
    )
    assert cp.has_more is False
    failures = [i for i in items if isinstance(i, ConnectorFailure)]
    docs = [i for i in items if isinstance(i, Document)]
    assert len(failures) == 1
    assert failures[0].failed_document is not None
    assert (
        failures[0].failed_document.document_id
        == "https://acme.atlassian.net/browse/ITSD-10"
    )
    assert len(docs) == 1
    assert docs[0].metadata["key"] == "ITSD-11"
    ops.list_request_slas.assert_not_called()

    # Run-failing errors (401 / SSRFException) propagate immediately
    ops.list_request_comments.side_effect = JsmApiError("Unauthorized", status_code=401)
    with pytest.raises(JsmApiError):
        _run_checkpoint_step(
            connector, 0.0, 1800000000.0, connector.build_dummy_checkpoint()
        )

    ops.list_request_comments.side_effect = SSRFException("blocked")
    with pytest.raises(SSRFException):
        _run_checkpoint_step(
            connector, 0.0, 1800000000.0, connector.build_dummy_checkpoint()
        )


def test_retrieve_all_slim_docs_and_heartbeat_stop() -> None:
    ops = create_autospec(JiraServiceManagementSourceOperations, instance=True)
    ops.get_service_desk.return_value = _sample_desk()
    ops.list_requests.return_value = JsmRequestPage(
        values=[_sample_request("ITSD-1"), _sample_request("ITSD-2")],
        start=0,
        limit=50,
        is_last_page=True,
    )

    connector = JiraServiceManagementConnector(
        jira_base_url="https://acme.atlassian.net",
        project_key="ITSD",
    )
    connector._source_operations = ops

    batches = list(connector.retrieve_all_slim_docs())
    assert len(batches) == 2
    assert isinstance(batches[0][0], HierarchyNode)
    slim_docs = [item for item in batches[1] if isinstance(item, SlimDocument)]
    assert [d.id for d in slim_docs] == [
        "https://acme.atlassian.net/browse/ITSD-1",
        "https://acme.atlassian.net/browse/ITSD-2",
    ]

    callback = MagicMock()
    callback.should_stop.return_value = True
    with pytest.raises(RuntimeError, match="stop signal"):
        list(connector.retrieve_all_slim_docs(callback=callback))


@pytest.mark.parametrize(
    ("status_code", "expected_error"),
    [
        (401, CredentialExpiredError),
        (403, InsufficientPermissionsError),
        (404, ConnectorValidationError),
        (429, ConnectorValidationError),
        (500, UnexpectedValidationError),
    ],
)
def test_validate_connector_settings_maps_errors(
    status_code: int, expected_error: type[Exception]
) -> None:
    connector = JiraServiceManagementConnector(
        jira_base_url="https://acme.atlassian.net",
        project_key="ITSD",
    )
    with pytest.raises(ConnectorMissingCredentialError):
        connector.validate_connector_settings()

    ops = create_autospec(JiraServiceManagementSourceOperations, instance=True)
    ops.get_service_desk.side_effect = JsmApiError("error", status_code=status_code)
    connector._source_operations = ops

    with pytest.raises(expected_error):
        connector.validate_connector_settings()


def test_atlassian_credential_family_interoperates_with_jsm() -> None:
    stored = to_stored_credential_json(
        DocumentSource.JIRA,
        {"jira_user_email": "agent@acme.com", "jira_api_token": "tok"},
        None,
    )
    assert is_credential_usable_for_source(
        DocumentSource.JIRA, stored, DocumentSource.JIRA_SERVICE_MANAGEMENT
    )
    assert to_source_credential_json(
        DocumentSource.JIRA_SERVICE_MANAGEMENT, stored
    ) == {
        "jira_user_email": "agent@acme.com",
        "jira_api_token": "tok",
    }
