"""JSMConnector: JQL scoping and its precedence, the document build from a
request, the servicedeskapi comment/attachment fetch, both API families'
paging, slim retrieval, checkpoint updates, and validation."""

import time
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.configs.app_configs import JIRA_CONNECTOR_MAX_TICKET_SIZE
from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    UnexpectedValidationError,
)
from onyx.connectors.jira.models import JiraIssueIdPage
from onyx.connectors.jsm.connector import (
    JSMConnector,
    JsmConnectorCheckpoint,
    build_jql_query,
    process_jsm_issue,
    scope_jql,
)
from onyx.connectors.jsm.models import JsmAttachmentPage, JsmCommentPage
from onyx.connectors.jsm.source_operations import JsmApiError
from onyx.connectors.models import (
    ConnectorFailure,
    ConnectorMissingCredentialError,
    Document,
    SlimDocument,
)
from tests.unit.onyx.connectors.utils import (
    load_everything_from_checkpoint_connector,
    load_everything_from_checkpoint_connector_from_checkpoint,
)

RawIssueFactory = Callable[..., dict[str, Any]]


# --- JQL scoping --------------------------------------------------------------


def test_scope_jql_precedence() -> None:
    assert scope_jql(project_key=None, jql_query=None, clause="c") == "c"
    assert scope_jql(project_key="IT", jql_query=None, clause="c") == (
        'project = "IT" AND c'
    )
    assert scope_jql(project_key="IT", jql_query="q", clause="c") == "(q) AND c"


def test_build_jql_query_uses_unquoted_epoch_ms() -> None:
    jql = build_jql_query(project_key="IT", jql_query=None, start=0, end=100)
    assert jql == 'project = "IT" AND updated >= 0 AND updated <= 100000'


def test_get_jql_query_with_project(jsm_connector: JSMConnector) -> None:
    jql = jsm_connector._get_jql_query(0, 100)
    assert jql == 'project = "TEST" AND updated >= 0 AND updated <= 100000'


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        (["IT"], 'project = "IT"'),
        (["IT", "HR"], 'project in ("IT", "HR")'),
        ([], None),
    ],
    ids=["one-desk", "many-desks", "no-desks"],
)
def test_get_jql_query_without_project_resolves_service_desks(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
    keys: list[str],
    expected: str | None,
) -> None:
    jsm_connector.jsm_project = None
    mock_source_operations.list_service_desk_project_keys.return_value = keys

    jql = jsm_connector._get_jql_query(0, 100)

    if expected is None:
        # No desk is visible: the scope is empty, and JQL cannot express
        # it as a project list.
        assert jql is None
    else:
        assert jql is not None
        assert jql.startswith(expected)
        assert "updated >= 0" in jql


def test_jql_query_overrides_the_project(jsm_connector: JSMConnector) -> None:
    jsm_connector.jql_query = "project = IT AND status = Open"

    jql = jsm_connector._get_jql_query(0, 100)

    assert (
        jql == "(project = IT AND status = Open) AND updated >= 0 AND updated <= 100000"
    )


def test_load_credentials_builds_the_gateway(
    jsm_base_url: str,
) -> None:
    connector = JSMConnector(jsm_base_url=jsm_base_url + "/")
    credentials = {"jira_user_email": "bot@example.com", "jira_api_token": "tok"}

    connector.load_credentials(credentials)

    gateway = connector._source_operations
    assert gateway is not None
    assert gateway.connector_specific_config == {
        "jsm_base_url": jsm_base_url,
        "scoped_token": False,
    }
    assert gateway.credentials_provider.get_credentials() == credentials


# --- loading ------------------------------------------------------------------


def test_load_from_checkpoint_cloud(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
    create_mock_issue: RawIssueFactory,
) -> None:
    """Cloud: enhanced JQL search pages ids, bulk fetch reads them."""
    mock_source_operations.is_cloud.return_value = True
    mock_source_operations.search_issue_ids.side_effect = [
        JiraIssueIdPage(issue_ids=["TEST-1", "TEST-2"], next_page_token="t1"),
        JiraIssueIdPage(issue_ids=["TEST-3"], next_page_token=None),
    ]
    mock_source_operations.bulk_fetch_issues.side_effect = [
        [
            create_mock_issue(key="TEST-1", summary="Issue 1"),
            create_mock_issue(key="TEST-2", summary="Issue 2"),
        ],
        [create_mock_issue(key="TEST-3", summary="Issue 3")],
    ]

    outputs = load_everything_from_checkpoint_connector(jsm_connector, 0, time.time())

    docs = [
        item
        for output in outputs
        for item in output.items
        if isinstance(item, Document)
    ]
    assert [doc.id for doc in docs] == [
        f"{jsm_connector.jsm_base}/browse/TEST-1",
        f"{jsm_connector.jsm_base}/browse/TEST-2",
        f"{jsm_connector.jsm_base}/browse/TEST-3",
    ]
    assert all(doc.source == DocumentSource.JSM for doc in docs)
    assert outputs[-1].next_checkpoint.ids_done is True


def test_load_from_checkpoint_cloud_pages_ids(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
    create_mock_issue: RawIssueFactory,
) -> None:
    """The second run resumes at the cursor and does not re-search."""
    mock_source_operations.is_cloud.return_value = True
    mock_source_operations.search_issue_ids.side_effect = [
        JiraIssueIdPage(issue_ids=["TEST-2"], next_page_token="t2"),
        JiraIssueIdPage(issue_ids=["TEST-3"], next_page_token=None),
    ]
    mock_source_operations.bulk_fetch_issues.return_value = [
        create_mock_issue(key="TEST-1")
    ]

    checkpoint = JsmConnectorCheckpoint(
        has_more=True,
        all_issue_ids=[["TEST-1"]],
        cursor="t1",
        ids_done=False,
    )
    outputs = load_everything_from_checkpoint_connector_from_checkpoint(
        jsm_connector, 0, time.time(), checkpoint
    )

    assert (
        mock_source_operations.search_issue_ids.call_args_list[0].kwargs[
            "next_page_token"
        ]
        == "t1"
    )
    assert outputs[-1].next_checkpoint.ids_done is True


def test_load_from_checkpoint_server(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
    create_mock_issue: RawIssueFactory,
) -> None:
    """Server / Data Center: the v2 search pages by offset."""
    mock_source_operations.search_issues.side_effect = [
        [create_mock_issue(key="TEST-1"), create_mock_issue(key="TEST-2")],
        [create_mock_issue(key="TEST-3")],
        [],
    ]

    outputs = load_everything_from_checkpoint_connector(jsm_connector, 0, time.time())

    docs = [
        item
        for output in outputs
        for item in output.items
        if isinstance(item, Document)
    ]
    assert len(docs) == 3
    assert [
        call.kwargs["start_at"]
        for call in mock_source_operations.search_issues.call_args_list
    ] == [
        0,
        2,
    ]


def test_load_retries_a_window_start_jira_rejects(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
    create_mock_issue: RawIssueFactory,
) -> None:
    """A date the time filter rejects retries once with the start one hour
    earlier."""
    mock_source_operations.search_issues.side_effect = [
        ValueError("field 'updated' is invalid for this operation"),
        [create_mock_issue(key="TEST-1")],
    ]

    outputs = load_everything_from_checkpoint_connector(
        jsm_connector, 1_700_000_000, 1_700_003_600
    )

    docs = [
        item
        for output in outputs
        for item in output.items
        if isinstance(item, Document)
    ]
    assert len(docs) == 1
    first_jql = mock_source_operations.search_issues.call_args_list[0].kwargs["jql"]
    retry_jql = mock_source_operations.search_issues.call_args_list[1].kwargs["jql"]
    assert f"updated >= {(1_700_000_000 - 3600) * 1000}" in retry_jql
    assert f"updated >= {1_700_000_000 * 1000}" in first_jql


def test_load_propagates_a_second_date_rejection(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    """Jira rejects the original window and the shifted one: the date error
    propagates instead of shifting the window back hour after hour."""
    mock_source_operations.search_issues.side_effect = ValueError(
        "field 'updated' is invalid for this operation"
    )

    with pytest.raises(ValueError, match="field 'updated' is invalid"):
        load_everything_from_checkpoint_connector(
            jsm_connector, 1_700_000_000, 1_700_003_600
        )

    assert mock_source_operations.search_issues.call_count == 2
    retry_jql = mock_source_operations.search_issues.call_args_list[1].kwargs["jql"]
    assert f"updated >= {(1_700_000_000 - 3600) * 1000}" in retry_jql


def test_load_without_visible_desks_completes_empty(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    """No project key, no JQL, and no service desk visible: the checkpoint
    completes without a search."""
    jsm_connector.jsm_project = None
    mock_source_operations.list_service_desk_project_keys.return_value = []

    outputs = load_everything_from_checkpoint_connector(jsm_connector, 0, time.time())

    items = [item for output in outputs for item in output.items]
    assert items == []
    checkpoint = outputs[-1].next_checkpoint
    assert isinstance(checkpoint, JsmConnectorCheckpoint)
    assert not checkpoint.has_more
    assert checkpoint.ids_done
    assert checkpoint.all_issue_ids == []
    mock_source_operations.search_issue_ids.assert_not_called()
    mock_source_operations.search_issues.assert_not_called()


def test_slim_without_visible_desks_yields_no_batches(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    """The slim listing has the same empty scope and yields no batches."""
    jsm_connector.jsm_project = None
    mock_source_operations.list_service_desk_project_keys.return_value = []

    batches = list(jsm_connector.retrieve_all_slim_docs(0, time.time()))

    assert batches == []
    mock_source_operations.search_issue_ids.assert_not_called()
    mock_source_operations.search_issues.assert_not_called()


# --- servicedeskapi content ----------------------------------------------------


def test_request_comments_join_the_document(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
    create_mock_issue: RawIssueFactory,
) -> None:
    """Servicedeskapi comments carry the internal comments, and the
    blacklist drops an author's comments."""
    mock_source_operations.search_issues.return_value = [
        create_mock_issue(key="TEST-123")
    ]
    mock_source_operations.list_request_comments.return_value = JsmCommentPage(
        comments=[
            {
                "id": "1",
                "body": "Public note",
                "author": {"emailAddress": "agent@example.com"},
            },
            {
                "id": "2",
                "body": "Internal note",
                "author": {"emailAddress": "blacklist@example.com"},
            },
        ],
        is_last_page=True,
    )

    outputs = load_everything_from_checkpoint_connector(jsm_connector, 0, time.time())
    (doc,) = [
        item
        for output in outputs
        for item in output.items
        if isinstance(item, Document)
    ]

    mock_source_operations.list_request_comments.assert_called_once_with(
        request_key="TEST-123", start=0
    )
    text = doc.sections[0].text or ""
    assert "Comment: Public note" in text
    assert "Internal note" not in text


def test_attachments_are_gated_on_include_attachments(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
    create_mock_issue: RawIssueFactory,
) -> None:
    mock_source_operations.search_issues.return_value = [
        create_mock_issue(key="TEST-123")
    ]
    mock_source_operations.list_request_attachments.return_value = JsmAttachmentPage(
        attachments=[{"id": "1", "filename": "shot.png"}], is_last_page=True
    )

    outputs = load_everything_from_checkpoint_connector(jsm_connector, 0, time.time())
    (doc,) = [
        item
        for output in outputs
        for item in output.items
        if isinstance(item, Document)
    ]
    assert "Attachment:" not in (doc.sections[0].text or "")
    mock_source_operations.list_request_attachments.assert_not_called()

    jsm_connector.include_attachments = True
    outputs = load_everything_from_checkpoint_connector(jsm_connector, 0, time.time())
    (doc,) = [
        item
        for output in outputs
        for item in output.items
        if isinstance(item, Document)
    ]
    assert "Attachment: shot.png" in (doc.sections[0].text or "")
    mock_source_operations.list_request_attachments.assert_called_once_with(
        request_key="TEST-123", start=0
    )


def test_servicedeskapi_failure_fails_one_request(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
    create_mock_issue: RawIssueFactory,
) -> None:
    """A refused comment listing fails that request as a ConnectorFailure;
    the document no longer indexes silently without its comments."""
    mock_source_operations.search_issues.return_value = [
        create_mock_issue(key="TEST-123")
    ]
    mock_source_operations.list_request_comments.side_effect = JsmApiError(
        "forbidden", status_code=403, body=None
    )

    outputs = load_everything_from_checkpoint_connector(jsm_connector, 0, time.time())

    items = [item for output in outputs for item in output.items]
    (failure,) = [item for item in items if isinstance(item, ConnectorFailure)]
    assert failure.failed_document is not None
    assert failure.failed_document.document_id == (
        f"{jsm_connector.jsm_base}/browse/TEST-123"
    )
    assert "Failed to process Jira issue" in failure.failure_message


def test_issue_processing_error_fails_one_document(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    """A parent without a key breaks the document build; the run reports one
    failure and keeps going."""
    bad_issue = {
        "id": "1",
        "key": "TEST-123",
        "fields": {
            "summary": "s",
            "project": {"key": "TEST", "name": "Test Project"},
            "parent": {"fields": {}},
        },
    }
    mock_source_operations.search_issues.return_value = [bad_issue]

    outputs = load_everything_from_checkpoint_connector(jsm_connector, 0, time.time())

    items = [item for output in outputs for item in output.items]
    (failure,) = [item for item in items if isinstance(item, ConnectorFailure)]
    assert failure.failed_document is not None
    assert failure.failed_document.document_id == (
        f"{jsm_connector.jsm_base}/browse/TEST-123"
    )
    assert "Failed to process Jira issue" in failure.failure_message


# --- process_jsm_issue ----------------------------------------------------------


def test_process_jsm_issue_builds_the_document(
    create_mock_issue: RawIssueFactory,
) -> None:
    issue = create_mock_issue(key="TEST-123", summary="Test Issue")

    doc = process_jsm_issue(
        jsm_base_url="https://jsm.example.com",
        issue=issue,
        comment_strs=["Comment: a note"],
        attachment_lines=["Attachment: shot.png"],
    )

    assert doc is not None
    assert doc.id == "https://jsm.example.com/browse/TEST-123"
    assert doc.source == DocumentSource.JSM
    assert doc.semantic_identifier == "TEST-123: Test Issue"
    assert doc.title == "TEST-123 Test Issue"
    assert doc.metadata["key"] == "TEST-123"
    assert doc.metadata["project"] == "TEST"
    assert doc.metadata["project_name"] == "Test Project"
    assert doc.metadata["priority"] == "High"
    assert doc.metadata["status"] == "In Progress"
    assert doc.metadata["reporter"] == "Test Creator"
    assert doc.metadata["reporter_email"] == "creator@example.com"
    assert doc.metadata["assignee"] == "Test Assignee"
    assert doc.metadata["assignee_email"] == "assignee@example.com"
    text = doc.sections[0].text or ""
    assert text.startswith("Test Description\n")
    assert "Comment: a note" in text
    assert "Attachment: shot.png" in text


def test_process_jsm_issue_skips_a_label(
    create_mock_issue: RawIssueFactory,
) -> None:
    issue = create_mock_issue(key="TEST-123", labels=["secret"])

    assert (
        process_jsm_issue(
            jsm_base_url="https://jsm.example.com",
            issue=issue,
            comment_strs=[],
            attachment_lines=[],
            labels_to_skip={"secret"},
        )
        is None
    )


def test_process_jsm_issue_skips_an_oversized_request(
    create_mock_issue: RawIssueFactory,
) -> None:
    issue = create_mock_issue(
        key="TEST-123", description="a" * (JIRA_CONNECTOR_MAX_TICKET_SIZE + 1)
    )

    assert (
        process_jsm_issue(
            jsm_base_url="https://jsm.example.com",
            issue=issue,
            comment_strs=[],
            attachment_lines=[],
        )
        is None
    )


# --- slim retrieval ---------------------------------------------------------------


def test_retrieve_all_slim_docs(
    jsm_connector: JSMConnector,
    create_mock_issue: RawIssueFactory,
) -> None:
    issues = [
        create_mock_issue(key="TEST-1"),
        create_mock_issue(key="TEST-2"),
    ]
    with patch(
        "onyx.connectors.jsm.connector._perform_jsm_search",
        return_value=issues,
    ):
        batches = list(jsm_connector.retrieve_all_slim_docs(0, time.time()))

    docs: list[SlimDocument] = [
        doc for batch in batches for doc in batch if isinstance(doc, SlimDocument)
    ]
    assert [doc.id for doc in docs] == [
        f"{jsm_connector.jsm_base}/browse/TEST-1",
        f"{jsm_connector.jsm_base}/browse/TEST-2",
    ]


# --- checkpoints --------------------------------------------------------------------


def test_update_checkpoint_cloud(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    mock_source_operations.is_cloud.return_value = True

    checkpoint = JsmConnectorCheckpoint(
        has_more=True, all_issue_ids=[["TEST-1"]], ids_done=False
    )
    jsm_connector.update_checkpoint_for_next_run(checkpoint, 0, 0, 50)
    assert checkpoint.has_more

    checkpoint.all_issue_ids = []
    checkpoint.ids_done = True
    jsm_connector.update_checkpoint_for_next_run(checkpoint, 0, 0, 50)
    assert not checkpoint.has_more


def test_update_checkpoint_server(
    jsm_connector: JSMConnector,
) -> None:
    checkpoint = JsmConnectorCheckpoint(has_more=True)
    jsm_connector.update_checkpoint_for_next_run(checkpoint, 50, 0, 50)
    assert checkpoint.offset == 50
    assert checkpoint.has_more

    jsm_connector.update_checkpoint_for_next_run(checkpoint, 51, 0, 50)
    assert not checkpoint.has_more


# --- validation ----------------------------------------------------------------------


def test_validate_without_credentials(jsm_base_url: str) -> None:
    connector = JSMConnector(jsm_base_url=jsm_base_url)

    with pytest.raises(ConnectorMissingCredentialError):
        connector.validate_connector_settings()


def test_validate_jql_query_probe(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
    create_mock_issue: RawIssueFactory,
) -> None:
    jsm_connector.jql_query = "project = TEST"
    mock_source_operations.search_issues.return_value = [
        create_mock_issue(key="TEST-123")
    ]

    jsm_connector.validate_connector_settings()


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (401, CredentialExpiredError),
        (403, InsufficientPermissionsError),
        (429, ConnectorValidationError),
        (400, ConnectorValidationError),
    ],
    ids=["401", "403", "429", "400"],
)
def test_validate_maps_search_errors(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
    status_code: int,
    expected: type[Exception],
) -> None:
    jsm_connector.jql_query = "project = TEST"
    mock_source_operations.search_issues.side_effect = JsmApiError(
        "error", status_code=status_code, body='{"errorMessages":["nope"]}'
    )

    with pytest.raises(expected):
        jsm_connector.validate_connector_settings()


def test_validate_wraps_an_unexpected_error(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    jsm_connector.jql_query = "project = TEST"
    mock_source_operations.search_issues.side_effect = ValueError("a login page")

    with pytest.raises(UnexpectedValidationError):
        jsm_connector.validate_connector_settings()


def test_validate_project_probe(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    mock_source_operations.get_project.return_value = {"key": "TEST", "name": "Test"}

    jsm_connector.validate_connector_settings()

    mock_source_operations.get_project.assert_called_once_with(project_key="TEST")


def test_validate_without_project_resolves_desks(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    jsm_connector.jsm_project = None
    mock_source_operations.list_service_desk_project_keys.return_value = ["IT"]

    jsm_connector.validate_connector_settings()

    jsm_connector.jsm_project = None
    mock_source_operations.list_service_desk_project_keys.return_value = []

    with pytest.raises(ConnectorValidationError) as excinfo:
        jsm_connector.validate_connector_settings()
    assert "No service desks found" in str(excinfo.value)
