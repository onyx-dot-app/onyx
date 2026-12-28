from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import MagicMock, create_autospec, patch

import pytest

from onyx.connectors.jsm.connector import JSMConnector
from onyx.connectors.jsm.models import JsmAttachmentPage, JsmCommentPage
from onyx.connectors.jsm.source_operations import JsmSourceOperations


@pytest.fixture
def jsm_base_url() -> str:
    return "https://jsm.example.com"


@pytest.fixture
def project_key() -> str:
    return "TEST"


@pytest.fixture
def mock_source_operations() -> MagicMock:
    """A Server / Data Center gateway. Set ``is_cloud.return_value`` to True
    for the Cloud search path. The servicedeskapi listings default to one
    empty last page."""
    gateway = create_autospec(JsmSourceOperations, instance=True)
    gateway.is_cloud.return_value = False
    gateway.list_request_comments.return_value = JsmCommentPage(
        comments=[], is_last_page=True
    )
    gateway.list_request_attachments.return_value = JsmAttachmentPage(
        attachments=[], is_last_page=True
    )
    gateway.list_service_desk_project_keys.return_value = ["TEST"]
    return gateway


@pytest.fixture
def jsm_connector(
    jsm_base_url: str, project_key: str, mock_source_operations: MagicMock
) -> Generator[JSMConnector, None, None]:
    connector = JSMConnector(
        jsm_base_url=jsm_base_url,
        project_key=project_key,
        comment_email_blacklist=["blacklist@example.com"],
        labels_to_skip=["secret", "sensitive"],
    )
    connector._source_operations = mock_source_operations
    with patch("onyx.connectors.jsm.connector._JSM_FULL_PAGE_SIZE", 2):
        yield connector


@pytest.fixture
def create_mock_issue() -> Callable[..., dict[str, Any]]:
    def _create_mock_issue(
        key: str = "TEST-123",
        summary: str = "Test Issue",
        updated: str = "2023-01-01T12:00:00.000+0000",
        created: str = "2023-01-01T12:00:00.000+0000",
        description: Any = "Test Description",
        labels: list[str] | None = None,
        project_key: str = "TEST",
        project_name: str = "Test Project",
        issuetype_name: str = "Story",
        parent_key: str | None = None,
    ) -> dict[str, Any]:
        """A raw issue as the Jira REST API returns it."""
        fields: dict[str, Any] = {
            "summary": summary,
            "updated": updated,
            "created": created,
            "description": description,
            "labels": labels or [],
            "reporter": {
                "displayName": "Test Creator",
                "emailAddress": "creator@example.com",
            },
            "assignee": {
                "displayName": "Test Assignee",
                "emailAddress": "assignee@example.com",
            },
            "priority": {"name": "High"},
            "status": {"name": "In Progress"},
            "resolution": {"name": "Fixed"},
            "project": {"key": project_key, "name": project_name},
            "issuetype": {"name": issuetype_name},
            "parent": {"key": parent_key} if parent_key else None,
        }
        return {"id": key.split("-")[-1], "key": key, "fields": fields}

    return _create_mock_issue
