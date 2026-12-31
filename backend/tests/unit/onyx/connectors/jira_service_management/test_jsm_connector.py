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
    UnreachableValidationError,
)
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
)
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
    build_jsm_document,
    build_jsm_document_id,
    build_jsm_jql,
)
from onyx.connectors.jira_service_management.models import (
    JsmCheckpoint,
    JsmComment,
    JsmCommentPage,
    JsmCustomerRequest,
    JsmDateValue,
    JsmProjectIssue,
    JsmProjectIssuePage,
    JsmRequestFieldValue,
    JsmRequestLinks,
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


def _sample_issue(
    issue_key: str,
    *,
    issue_id: str | None = None,
    created_ts: float = 1735516800.0,
    updated_ts: float = 1735520400.0,
) -> JsmProjectIssue:
    return JsmProjectIssue(
        id=issue_id or issue_key.split("-")[-1],
        key=issue_key,
        created=datetime.fromtimestamp(created_ts, tz=timezone.utc),
        updated=datetime.fromtimestamp(updated_ts, tz=timezone.utc),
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


def test_build_jsm_document_uses_source_specific_id_and_authoritative_updated() -> None:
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
    # Authoritative Jira issue updated time after a description edit (newer than comments).
    authoritative_updated = datetime.fromtimestamp(1735530000, tz=timezone.utc)

    doc = build_jsm_document(
        jira_base_url="https://acme.atlassian.net",
        project_key="ITSD",
        project_name="IT Help Desk",
        request=req,
        comments=comments,
        slas=slas,
        issue_updated_at=authoritative_updated,
        comment_email_blacklist=frozenset({"bot@acme.com"}),
    )

    assert doc is not None
    assert doc.id == "jsm:https://acme.atlassian.net/browse/ITSD-42"
    assert doc.id == build_jsm_document_id("https://acme.atlassian.net", "ITSD-42")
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
    assert doc.doc_updated_at == authoritative_updated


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


def test_build_jsm_jql_uses_project_scope_updated_bounds_and_stable_order() -> None:
    assert (
        build_jsm_jql(project_key="ITSD")
        == 'project = "ITSD" ORDER BY created ASC, key ASC'
    )
    assert (
        build_jsm_jql(project_key="ITSD", start=1735500000.0, end=1735600000.0)
        == 'project = "ITSD" AND updated >= 1735500000000 AND updated <= 1735600000000 '
        "ORDER BY created ASC, key ASC"
    )
    assert (
        build_jsm_jql(project_key="ITSD", start=0.0, end=1735600000.0)
        == 'project = "ITSD" AND updated <= 1735600000000 ORDER BY created ASC, key ASC'
    )


def test_load_from_checkpoint_cloud_uses_project_jql_skips_non_jsm_404_and_keeps_field_edits() -> (
    None
):
    ops = create_autospec(JiraServiceManagementSourceOperations, instance=True)
    ops._is_cloud.return_value = True
    ops.get_service_desk.return_value = _sample_desk()

    # ITSD-1 has an old created/status timestamp, zero new comments, but its
    # Jira `updated` timestamp is inside [start, end] (e.g. description edit).
    # ITSD-2 is an internal non-portal Jira issue in the same project (JSM 404).
    # ITSD-3 is on page 2 via nextPageToken.
    i1 = _sample_issue("ITSD-1", created_ts=1700000000.0, updated_ts=1735550000.0)
    i2 = _sample_issue("ITSD-2", created_ts=1700000100.0, updated_ts=1735550100.0)
    i3 = _sample_issue("ITSD-3", created_ts=1700000200.0, updated_ts=1735550200.0)

    ops.search_project_issues.side_effect = [
        JsmProjectIssuePage(issues=[i1, i2], next_page_token="tok-2", is_last=False),
        JsmProjectIssuePage(issues=[i3], next_page_token=None, is_last=True),
    ]
    ops.get_request.side_effect = [
        _sample_request("ITSD-1", created_ms=1700000000000, status_ms=1700001000000),
        JsmApiError("Not a customer request", status_code=404),
        _sample_request("ITSD-3", created_ms=1700000200000, status_ms=1700001000000),
    ]
    ops.list_request_comments.return_value = JsmCommentPage(
        values=[], is_last_page=True
    )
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
    assert cp1.next_page_token == "tok-2"
    assert cp1.yielded_hierarchy_node is True
    cp1 = connector.validate_checkpoint_json(cp1.model_dump_json())

    items2, cp2 = _run_checkpoint_step(connector, start, end, cp1)
    assert cp2.has_more is False
    assert cp2.next_page_token is None

    hierarchy_nodes = [i for i in items1 + items2 if isinstance(i, HierarchyNode)]
    docs = [i for i in items1 + items2 if isinstance(i, Document)]
    failures = [i for i in items1 + items2 if isinstance(i, ConnectorFailure)]
    assert len(hierarchy_nodes) == 1
    assert hierarchy_nodes[0].raw_node_id == "ITSD"
    assert hierarchy_nodes[0].node_type == HierarchyNodeType.PROJECT
    assert failures == []
    assert [d.metadata["key"] for d in docs] == ["ITSD-1", "ITSD-3"]
    assert docs[0].doc_updated_at == datetime.fromtimestamp(
        1735550000.0, tz=timezone.utc
    )
    assert docs[0].id == "jsm:https://acme.atlassian.net/browse/ITSD-1"
    ops.get_service_desk.assert_called_once()
    assert (
        ops.search_project_issues.call_args_list[0].kwargs["jql"]
        == 'project = "ITSD" AND updated >= 1735500000000 AND updated <= 1735600000000 '
        "ORDER BY created ASC, key ASC"
    )


def test_load_from_checkpoint_handles_per_ticket_failure_and_raises_auth_errors() -> (
    None
):
    ops = create_autospec(JiraServiceManagementSourceOperations, instance=True)
    ops._is_cloud.return_value = True
    ops.get_service_desk.return_value = _sample_desk()
    ops.search_project_issues.return_value = JsmProjectIssuePage(
        issues=[_sample_issue("ITSD-10"), _sample_issue("ITSD-11")],
        is_last=True,
    )
    ops.get_request.side_effect = [
        _sample_request("ITSD-10"),
        _sample_request("ITSD-11"),
    ]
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
        == "jsm:https://acme.atlassian.net/browse/ITSD-10"
    )
    assert (
        failures[0].failed_document.document_link
        == "https://acme.atlassian.net/browse/ITSD-10"
    )
    assert len(docs) == 1
    assert docs[0].metadata["key"] == "ITSD-11"
    ops.list_request_slas.assert_not_called()

    # Run-failing errors (401 / SSRFException) propagate immediately
    ops.get_request.side_effect = [_sample_request("ITSD-10")]
    ops.list_request_comments.side_effect = JsmApiError("Unauthorized", status_code=401)
    with pytest.raises(JsmApiError):
        _run_checkpoint_step(
            connector, 0.0, 1800000000.0, connector.build_dummy_checkpoint()
        )

    ops.get_request.side_effect = [_sample_request("ITSD-10")]
    ops.list_request_comments.side_effect = SSRFException("blocked")
    with pytest.raises(SSRFException):
        _run_checkpoint_step(
            connector, 0.0, 1800000000.0, connector.build_dummy_checkpoint()
        )


def test_retrieve_all_slim_docs_cloud_cursor_and_repeated_token_abort() -> None:
    ops = create_autospec(JiraServiceManagementSourceOperations, instance=True)
    ops._is_cloud.return_value = True
    ops.get_service_desk.return_value = _sample_desk()
    ops.search_project_issues.side_effect = [
        JsmProjectIssuePage(
            issues=[_sample_issue("ITSD-1"), _sample_issue("ITSD-2")],
            next_page_token="tok-2",
            is_last=False,
        ),
        JsmProjectIssuePage(
            issues=[_sample_issue("ITSD-3")],
            next_page_token=None,
            is_last=True,
        ),
    ]

    connector = JiraServiceManagementConnector(
        jira_base_url="https://acme.atlassian.net",
        project_key="ITSD",
    )
    connector._source_operations = ops

    batches = list(connector.retrieve_all_slim_docs())
    assert isinstance(batches[0][0], HierarchyNode)
    slim_docs = [
        item
        for batch in batches[1:]
        for item in batch
        if isinstance(item, SlimDocument)
    ]
    assert [d.id for d in slim_docs] == [
        "jsm:https://acme.atlassian.net/browse/ITSD-1",
        "jsm:https://acme.atlassian.net/browse/ITSD-2",
        "jsm:https://acme.atlassian.net/browse/ITSD-3",
    ]

    callback = MagicMock()
    callback.should_stop.return_value = True
    with pytest.raises(RuntimeError, match="stop signal"):
        list(connector.retrieve_all_slim_docs(callback=callback))

    # Repeated nextPageToken must fail rather than report an incomplete listing.
    ops.search_project_issues.side_effect = [
        JsmProjectIssuePage(
            issues=[_sample_issue("ITSD-1")], next_page_token="stuck", is_last=False
        ),
        JsmProjectIssuePage(
            issues=[_sample_issue("ITSD-2")], next_page_token="stuck", is_last=False
        ),
    ]
    with pytest.raises(RuntimeError, match="repeated nextPageToken"):
        list(connector.retrieve_all_slim_docs())


def test_retrieve_all_slim_docs_server_recovers_from_deletion_shift_and_aborts_if_unstable() -> (
    None
):
    ops = create_autospec(JiraServiceManagementSourceOperations, instance=True)
    ops._is_cloud.return_value = False
    ops.get_service_desk.return_value = _sample_desk()

    t1 = _sample_issue("ITSD-1", issue_id="1", created_ts=1735500001.0)
    t2 = _sample_issue("ITSD-2", issue_id="2", created_ts=1735500002.0)
    t3 = _sample_issue("ITSD-3", issue_id="3", created_ts=1735500003.0)
    t4 = _sample_issue("ITSD-4", issue_id="4", created_ts=1735500004.0)
    t5 = _sample_issue("ITSD-5", issue_id="5", created_ts=1735500005.0)

    # Simulate page_size=3:
    # 1. startAt=0 returns [t1, t2, t3] (total=5). Next request asks overlap startAt=2.
    # 2. Before page 2, t1 and t2 are deleted -> live list is [t3, t4, t5] (total=3).
    #    startAt=2 returns [t5] (t5 not in seen -> shift detected! t4 would have been dropped!).
    # 3. Connector rewinds to startAt=0 -> returns [t3, t4, t5] (total=3), recovering t4 and t5.
    ops.search_project_issues.side_effect = [
        JsmProjectIssuePage(issues=[t1, t2, t3], start_at=0, max_results=3, total=5),
        JsmProjectIssuePage(issues=[t5], start_at=2, max_results=3, total=3),
        JsmProjectIssuePage(issues=[t3, t4, t5], start_at=0, max_results=3, total=3),
    ]

    connector = JiraServiceManagementConnector(
        jira_base_url="https://jsm.internal.example.com",
        project_key="ITSD",
    )
    connector._source_operations = ops

    with patch(
        "onyx.connectors.jira_service_management.connector._JSM_PAGE_SIZE",
        3,
    ):
        batches = list(connector.retrieve_all_slim_docs())

    slim_docs = [
        item
        for batch in batches[1:]
        for item in batch
        if isinstance(item, SlimDocument)
    ]
    assert [d.id for d in slim_docs] == [
        "jsm:https://jsm.internal.example.com/browse/ITSD-1",
        "jsm:https://jsm.internal.example.com/browse/ITSD-2",
        "jsm:https://jsm.internal.example.com/browse/ITSD-3",
        "jsm:https://jsm.internal.example.com/browse/ITSD-4",
        "jsm:https://jsm.internal.example.com/browse/ITSD-5",
    ]

    # Repeated unrecoverable shifts abort so pruning never deletes live tickets.
    ops.search_project_issues.side_effect = [
        JsmProjectIssuePage(issues=[t1, t2, t3], start_at=0, max_results=3, total=20),
        JsmProjectIssuePage(
            issues=[_sample_issue("ITSD-99", issue_id="99")],
            start_at=2,
            max_results=3,
            total=20,
        ),
        JsmProjectIssuePage(
            issues=[_sample_issue("ITSD-100", issue_id="100")],
            start_at=0,
            max_results=3,
            total=20,
        ),
        JsmProjectIssuePage(
            issues=[_sample_issue("ITSD-101", issue_id="101")],
            start_at=0,
            max_results=3,
            total=20,
        ),
    ]
    with (
        patch(
            "onyx.connectors.jira_service_management.connector._JSM_PAGE_SIZE",
            3,
        ),
        patch(
            "onyx.connectors.jira_service_management.connector._MAX_OFFSET_SHIFT_RECOVERIES",
            0,
        ),
        pytest.raises(RuntimeError, match="shifted repeatedly"),
    ):
        list(connector.retrieve_all_slim_docs())


def test_load_from_checkpoint_server_recovers_from_deletion_shift() -> None:
    ops = create_autospec(JiraServiceManagementSourceOperations, instance=True)
    ops._is_cloud.return_value = False
    ops.get_service_desk.return_value = _sample_desk()

    t1 = _sample_issue("ITSD-1", issue_id="1", created_ts=1735500001.0)
    t2 = _sample_issue("ITSD-2", issue_id="2", created_ts=1735500002.0)
    t3 = _sample_issue("ITSD-3", issue_id="3", created_ts=1735500003.0)
    t4 = _sample_issue("ITSD-4", issue_id="4", created_ts=1735500004.0)
    t5 = _sample_issue("ITSD-5", issue_id="5", created_ts=1735500005.0)

    ops.search_project_issues.side_effect = [
        JsmProjectIssuePage(issues=[t1, t2, t3], start_at=0, max_results=3, total=5),
        # t1 and t2 deleted before step 2 -> offset=2 returns [t5] -> shift -> rewind to 0 -> [t3, t4, t5]
        JsmProjectIssuePage(issues=[t5], start_at=2, max_results=3, total=3),
        JsmProjectIssuePage(issues=[t3, t4, t5], start_at=0, max_results=3, total=3),
    ]
    ops.get_request.side_effect = lambda *, issue_key, **_kwargs: _sample_request(
        issue_key
    )
    ops.list_request_comments.return_value = JsmCommentPage(
        values=[], is_last_page=True
    )
    ops.list_request_slas.return_value = JsmSlaPage(values=[], is_last_page=True)

    connector = JiraServiceManagementConnector(
        jira_base_url="https://jsm.internal.example.com",
        project_key="ITSD",
    )
    connector._source_operations = ops

    with patch(
        "onyx.connectors.jira_service_management.connector._JSM_PAGE_SIZE",
        3,
    ):
        items1, cp1 = _run_checkpoint_step(
            connector, 0.0, 1800000000.0, connector.build_dummy_checkpoint()
        )
        assert cp1.has_more is True
        assert cp1.start_at == 2
        assert cp1.last_seen_issue_key == "ITSD-3"
        cp1 = connector.validate_checkpoint_json(cp1.model_dump_json())

        items2, cp2 = _run_checkpoint_step(connector, 0.0, 1800000000.0, cp1)
        assert cp2.has_more is False

    doc_keys = [d.metadata["key"] for d in items1 + items2 if isinstance(d, Document)]
    assert "ITSD-4" in doc_keys
    assert "ITSD-5" in doc_keys


def test_load_from_checkpoint_server_equal_timestamps_key_order_id_order_and_deleted_anchor() -> (
    None
):
    tied_ts = 1735500000.0

    def _make_server_connector(
        pages: list[JsmProjectIssuePage],
    ) -> tuple[JiraServiceManagementConnector, MagicMock]:
        ops = create_autospec(JiraServiceManagementSourceOperations, instance=True)
        ops._is_cloud.return_value = False
        ops.get_service_desk.return_value = _sample_desk()
        ops.search_project_issues.side_effect = pages
        ops.get_request.side_effect = lambda *, issue_key, **_kwargs: _sample_request(
            issue_key
        )
        ops.list_request_comments.return_value = JsmCommentPage(
            values=[], is_last_page=True
        )
        ops.list_request_slas.return_value = JsmSlaPage(values=[], is_last_page=True)
        connector = JiraServiceManagementConnector(
            jira_base_url="https://jsm.internal.example.com",
            project_key="ITSD",
        )
        connector._source_operations = ops
        return connector, ops

    def _crawl_all(connector: JiraServiceManagementConnector) -> list[str]:
        cp = connector.build_dummy_checkpoint()
        keys: list[str] = []
        with patch(
            "onyx.connectors.jira_service_management.connector._JSM_PAGE_SIZE",
            3,
        ):
            while cp.has_more:
                items, cp = _run_checkpoint_step(connector, 0.0, 1800000000.0, cp)
                cp = connector.validate_checkpoint_json(cp.model_dump_json())
                keys.extend(
                    str(item.metadata["key"])
                    for item in items
                    if isinstance(item, Document)
                )
        return keys

    # 1. Tied `created` returned in key order where a later ticket has a lower numeric REST id
    #    (e.g. an older issue moved into the service desk project).
    k1 = _sample_issue("ITSD-1", issue_id="1001", created_ts=tied_ts)
    k2 = _sample_issue("ITSD-2", issue_id="1002", created_ts=tied_ts)
    k3 = _sample_issue("ITSD-10", issue_id="9000", created_ts=tied_ts)
    k4 = _sample_issue("ITSD-20", issue_id="4000", created_ts=tied_ts)
    connector_key_order, _ = _make_server_connector(
        [
            JsmProjectIssuePage(
                issues=[k1, k2, k3], start_at=0, max_results=3, total=4
            ),
            JsmProjectIssuePage(issues=[k3, k4], start_at=2, max_results=3, total=4),
        ]
    )
    assert _crawl_all(connector_key_order) == [
        "ITSD-1",
        "ITSD-2",
        "ITSD-10",
        "ITSD-20",
    ]

    # 2. Tied `created` returned in numeric REST id order where issue keys differ in order.
    n1 = _sample_issue("ITSD-50", issue_id="5000", created_ts=tied_ts)
    n2 = _sample_issue("ITSD-2", issue_id="6000", created_ts=tied_ts)
    n3 = _sample_issue("ITSD-10", issue_id="7000", created_ts=tied_ts)
    n4 = _sample_issue("ITSD-3", issue_id="8000", created_ts=tied_ts)
    connector_id_order, _ = _make_server_connector(
        [
            JsmProjectIssuePage(
                issues=[n1, n2, n3], start_at=0, max_results=3, total=4
            ),
            JsmProjectIssuePage(issues=[n3, n4], start_at=2, max_results=3, total=4),
        ]
    )
    assert _crawl_all(connector_id_order) == [
        "ITSD-50",
        "ITSD-2",
        "ITSD-10",
        "ITSD-3",
    ]

    # 3. Anchor deleted before the next page while surviving post-anchor tickets tie on
    #    `created` and carry lower numeric REST ids than the deleted anchor.
    d1 = _sample_issue("ITSD-1", issue_id="1001", created_ts=tied_ts)
    d2 = _sample_issue("ITSD-2", issue_id="1002", created_ts=tied_ts)
    d3 = _sample_issue("ITSD-3", issue_id="1003", created_ts=tied_ts)
    d4 = _sample_issue("ITSD-4", issue_id="1004", created_ts=tied_ts)
    d5_anchor = _sample_issue("ITSD-10", issue_id="9000", created_ts=tied_ts)
    d6_after = _sample_issue("ITSD-20", issue_id="2000", created_ts=tied_ts)
    d7_after = _sample_issue("ITSD-30", issue_id="1500", created_ts=tied_ts)

    # Step 1 (startAt=0): [d1, d2, d3] (total=7) -> next startAt=2
    # Step 2 (startAt=2): [d3, d4, d5_anchor] (total=7) -> next startAt=4 (anchor=ITSD-10)
    # Before Step 3, d4 and d5_anchor are deleted -> live list is [d1, d2, d3, d6_after, d7_after] (total=5).
    # Step 3 tries startAt=4 -> [d7_after] -> not in seen -> rewinds to startAt=1 -> [d2, d3, d6_after] ->
    # emits d6_after and advances to startAt=3 -> Step 4 (startAt=3) -> [d6_after, d7_after] -> emits d7_after.
    connector_deleted_anchor, ops_deleted = _make_server_connector(
        [
            JsmProjectIssuePage(
                issues=[d1, d2, d3], start_at=0, max_results=3, total=7
            ),
            JsmProjectIssuePage(
                issues=[d3, d4, d5_anchor], start_at=2, max_results=3, total=7
            ),
            JsmProjectIssuePage(issues=[d7_after], start_at=4, max_results=3, total=5),
            JsmProjectIssuePage(
                issues=[d2, d3, d6_after], start_at=1, max_results=3, total=5
            ),
            JsmProjectIssuePage(
                issues=[d6_after, d7_after], start_at=3, max_results=3, total=5
            ),
        ]
    )
    assert _crawl_all(connector_deleted_anchor) == [
        "ITSD-1",
        "ITSD-2",
        "ITSD-3",
        "ITSD-4",
        "ITSD-10",
        "ITSD-20",
        "ITSD-30",
    ]
    assert ops_deleted.get_request.call_count == 7


@pytest.mark.parametrize(
    ("status_code", "expected_error"),
    [
        (200, UnreachableValidationError),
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

    ops.get_service_desk.side_effect = SSRFException("Only https is allowed.")
    with pytest.raises(ConnectorValidationError, match="Only https is allowed"):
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
