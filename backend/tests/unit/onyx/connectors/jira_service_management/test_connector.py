from unittest.mock import Mock, call, patch

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.jira.connector import JiraIssue
from onyx.connectors.jira.models import JiraIssueIdPage
from onyx.connectors.jira.source_operations import JiraApiError, JiraSourceOperations
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)
from onyx.connectors.models import Document


@pytest.fixture
def operations() -> Mock:
    return Mock(spec=JiraSourceOperations)


@pytest.fixture
def connector(operations: Mock) -> JiraServiceManagementConnector:
    connector = JiraServiceManagementConnector("https://example.org", " it ")
    connector._source_operations = operations
    return connector


def issue(project: str = "IT", summary: str = "Printer") -> JiraIssue:
    return {
        "key": f"{project}-1",
        "fields": {
            "project": {"key": project, "name": "Support"},
            "summary": summary,
            "description": "Paper jam",
            "created": "2025-01-01T12:00:00.000+0000",
            "updated": "2025-01-02T12:00:00.000+0000",
            "comment": {"comments": [{"body": "PRIVATE from search"}]},
        },
    }


def test_public_replies_only(
    connector: JiraServiceManagementConnector, operations: Mock
) -> None:
    operations.get_request_comments_page.side_effect = [
        {
            "start": 0,
            "isLastPage": False,
            "values": [
                {"body": "first reply", "public": True},
                {"body": "PRIVATE note", "public": False},
                {"body": "PRIVATE unknown"},
                {"body": "PRIVATE invalid", "public": "true"},
            ],
        },
        {
            "start": 4,
            "isLastPage": True,
            "values": [
                {"body": "last reply", "public": True},
            ],
        },
    ]
    items = list(connector._issue_to_items(issue(), set(), False))
    doc = items[-1]
    assert isinstance(doc, Document)
    assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert "PRIVATE" not in doc.model_dump_json()
    assert "first reply" in doc.sections[0].text
    assert "last reply" in doc.sections[0].text
    assert operations.get_request_comments_page.call_args_list == [
        call(issue_key="IT-1", start=0),
        call(issue_key="IT-1", start=4),
    ]


@pytest.mark.parametrize("key", ["", " ", "IT,OP", 'IT" OR project = "HR'])
def test_single_project_required(key: str) -> None:
    with pytest.raises(ValueError):
        JiraServiceManagementConnector("https://example.org", key)


def test_scope(connector: JiraServiceManagementConnector, operations: Mock) -> None:
    operations.get_project.return_value = {"projectTypeKey": "software"}
    with pytest.raises(ConnectorValidationError):
        connector.validate_connector_settings()
    assert not list(connector._issue_to_items(issue("HR"), set(), False))
    operations.get_request_comments_page.assert_not_called()


@pytest.mark.parametrize("status", [403, 429])
def test_comment_error(
    connector: JiraServiceManagementConnector, operations: Mock, status: int
) -> None:
    operations.get_request_comments_page.side_effect = JiraApiError(
        "Failed", status_code=status
    )
    with pytest.raises(JiraApiError):
        list(connector._issue_to_items(issue(), set(), False))


def test_summary_edit(
    connector: JiraServiceManagementConnector, operations: Mock
) -> None:
    operations.get_request_comments_page.return_value = {
        "start": 0,
        "isLastPage": True,
        "values": [],
    }
    docs = []
    for summary in ["Printer", "Printer upstairs", "Printer upstairs"]:
        with patch(
            "onyx.connectors.jira.connector._perform_jql_search",
            return_value=[issue(summary=summary)],
        ) as search:
            docs.extend(
                item
                for item in connector.load_from_checkpoint(
                    100, 200, connector.build_dummy_checkpoint()
                )
                if isinstance(item, Document)
            )
            assert search.call_args.kwargs["jql"] == (
                'project = "IT" AND updated >= 100000 AND updated <= 200000'
            )
    assert len(docs) == 3
    assert len({doc.id for doc in docs}) == 1
    assert docs[0].title != docs[1].title == docs[2].title


def test_resume(connector: JiraServiceManagementConnector, operations: Mock) -> None:
    operations._is_cloud.return_value = True
    operations.search_issue_ids.return_value = JiraIssueIdPage(
        issue_ids=[], next_page_token=None
    )
    checkpoint = connector.build_dummy_checkpoint()
    checkpoint.cursor = "page-two"
    checkpoint.all_issue_ids = [["17"]]
    checkpoint.seen_hierarchy_node_ids = ["IT"]
    restored = connector.validate_checkpoint_json(checkpoint.model_dump_json())
    operations.bulk_fetch_issues.return_value = [issue()]
    operations.get_request_comments_page.return_value = {
        "start": 0,
        "isLastPage": True,
        "values": [],
    }
    items = list(connector.load_from_checkpoint(0, 100, restored))
    assert operations.search_issue_ids.call_args.kwargs["next_page_token"] == "page-two"
    assert operations.bulk_fetch_issues.call_args.kwargs["issue_ids"] == ["17"]
    assert len(items) == 1
    assert isinstance(items[0], Document)


def test_no_portal_request(
    connector: JiraServiceManagementConnector, operations: Mock
) -> None:
    operations.get_request_comments_page.side_effect = JiraApiError(
        "No portal request", status_code=404
    )
    doc = list(connector._issue_to_items(issue(), set(), False))[-1]
    assert isinstance(doc, Document)
    assert "Paper jam" in doc.model_dump_json()
    assert "PRIVATE" not in doc.model_dump_json()


def test_comment_request() -> None:
    connector = JiraServiceManagementConnector("https://example.org", "IT")
    connector.load_credentials(
        {"jira_user_email": "agent@example.org", "jira_api_token": "fake"}
    )
    with patch.object(JiraSourceOperations, "_client") as client:
        connector.source_operations.get_request_comments_page(
            issue_key="IT-1", start=50
        )
        request = client.return_value._get_json.call_args
        assert request.args == ("request/IT-1/comment",)
        assert request.kwargs["base"] == "{server}/rest/servicedeskapi/{path}"
        assert request.kwargs["params"] == {
            "start": 50,
            "limit": 50,
            "public": "true",
            "internal": "false",
        }
