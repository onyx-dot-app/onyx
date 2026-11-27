from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest
from pydantic import ValidationError

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.jira.connector import process_jira_issue
from onyx.connectors.jira.source_operations import JiraSourceOperations
from onyx.connectors.jira.utils import (
    INTERNAL_COMMENT_PREFIX,
    PUBLIC_COMMENT_PREFIX,
)
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
)
from onyx.connectors.jira_service_management.connector import (
    CUSTOMER_STATUS_KEY,
    REQUEST_TYPE_KEY,
    SLA_BREACHED_KEY,
    JiraServiceManagementConnector,
)
from onyx.connectors.load_all import load_all_from_connector
from onyx.connectors.models import Document

_BASE_URL = "https://example.atlassian.net"
_PROJECT_KEY = "SD"


def _issue(
    comments: list[dict[str, Any]] | None = None,
    custom_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A raw request as the Jira REST API returns it for a JSM project."""
    fields: dict[str, Any] = {
        "summary": "VPN does not connect",
        "updated": "2026-11-20T12:00:00.000+0000",
        "created": "2026-11-19T09:00:00.000+0000",
        "description": "I cannot connect to the VPN from home.",
        "labels": [],
        "reporter": {"displayName": "Customer", "emailAddress": "c@example.com"},
        "status": {"name": "Waiting for support"},
        "project": {"key": _PROJECT_KEY, "name": "IT Service Desk"},
        "issuetype": {"name": "IT help"},
        "comment": {"comments": comments or []},
    }
    fields.update(custom_fields or {})
    return {"id": "10001", "key": f"{_PROJECT_KEY}-1", "fields": fields}


_CUSTOMER_REQUEST = {
    "customfield_10010": {
        "requestType": {"id": "7", "name": "Get IT help"},
        "currentStatus": {"status": "Waiting for support"},
    }
}

_SLAS = {
    "customfield_10031": {
        "id": "1",
        "name": "Time to first response",
        "completedCycles": [{"breached": False}],
    },
    "customfield_10032": {
        "id": "2",
        "name": "Time to resolution",
        "ongoingCycle": {"breached": True},
    },
}

_COMMENTS = [
    {"body": "Please restart the client.", "jsdPublic": True},
    {"body": "Customer is on the old VPN profile.", "jsdPublic": False},
]


@pytest.fixture
def source_operations() -> MagicMock:
    """A Server / Data Center gateway, so the search is one paged call."""
    gateway = create_autospec(JiraSourceOperations, instance=True)
    gateway._is_cloud.return_value = False
    return gateway


def _connector(
    source_operations: MagicMock, include_internal_comments: bool = True
) -> JiraServiceManagementConnector:
    connector = JiraServiceManagementConnector(
        jira_base_url=_BASE_URL,
        project_key=_PROJECT_KEY,
        include_internal_comments=include_internal_comments,
    )
    connector._source_operations = source_operations
    return connector


def _index_one(
    source_operations: MagicMock,
    issue: dict[str, Any],
    include_internal_comments: bool = True,
) -> Document:
    source_operations.search_issues.side_effect = [[issue], []]
    connector = _connector(source_operations, include_internal_comments)
    documents = load_all_from_connector(
        connector=connector, start=0, end=2_000_000_000
    ).documents
    assert len(documents) == 1
    return documents[0]


def test_document_has_the_service_desk_source_and_metadata(
    source_operations: MagicMock,
) -> None:
    """Verifies the request type, customer status and breached SLAs reach the
    metadata, and the document is a JSM document."""
    # Precondition.
    issue = _issue(custom_fields={**_CUSTOMER_REQUEST, **_SLAS})

    # Under test.
    document = _index_one(source_operations, issue)

    # Postcondition.
    assert document.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert document.metadata[REQUEST_TYPE_KEY] == "Get IT help"
    assert document.metadata[CUSTOMER_STATUS_KEY] == "Waiting for support"
    assert document.metadata[SLA_BREACHED_KEY] == ["Time to resolution"]
    assert document.id == f"{_BASE_URL}/browse/{_PROJECT_KEY}-1"


def test_request_without_service_desk_fields_has_no_extra_metadata(
    source_operations: MagicMock,
) -> None:
    """Verifies a request with no JSM custom fields still indexes."""
    # Under test.
    document = _index_one(source_operations, _issue())

    # Postcondition.
    assert REQUEST_TYPE_KEY not in document.metadata
    assert SLA_BREACHED_KEY not in document.metadata


def test_comments_show_who_can_see_them(source_operations: MagicMock) -> None:
    """Verifies replies to the customer and internal notes are labeled."""
    # Under test.
    document = _index_one(source_operations, _issue(comments=_COMMENTS))

    # Postcondition.
    text = document.sections[0].text or ""
    assert f"{PUBLIC_COMMENT_PREFIX}Please restart the client." in text
    assert f"{INTERNAL_COMMENT_PREFIX}Customer is on the old VPN profile." in text


def test_internal_notes_are_left_out_when_disabled(
    source_operations: MagicMock,
) -> None:
    """Verifies include_internal_comments=False drops agent-only notes."""
    # Under test.
    document = _index_one(
        source_operations,
        _issue(comments=_COMMENTS),
        include_internal_comments=False,
    )

    # Postcondition.
    text = document.sections[0].text or ""
    assert "Please restart the client." in text
    assert "old VPN profile" not in text


def test_jira_documents_do_not_change() -> None:
    """Verifies the Jira connector keeps its source and unlabeled comments."""
    # Under test.
    document = process_jira_issue(_BASE_URL, _issue(comments=_COMMENTS))

    # Postcondition.
    assert document is not None
    assert document.source == DocumentSource.JIRA
    text = document.sections[0].text or ""
    assert INTERNAL_COMMENT_PREFIX not in text
    assert "Customer is on the old VPN profile." in text


def test_validation_accepts_a_service_desk_project(
    source_operations: MagicMock,
) -> None:
    """Verifies a project of the service_desk type passes validation."""
    # Precondition.
    source_operations.get_project.return_value = {
        "key": _PROJECT_KEY,
        "projectTypeKey": "service_desk",
    }

    # Under test and postcondition.
    _connector(source_operations).validate_connector_settings()
    source_operations.get_project.assert_called_once_with(project_key=_PROJECT_KEY)


def test_validation_rejects_a_software_project(source_operations: MagicMock) -> None:
    """Verifies a project that is not a service desk fails validation."""
    # Precondition.
    source_operations.get_project.return_value = {
        "key": _PROJECT_KEY,
        "projectTypeKey": "software",
    }

    # Under test and postcondition.
    with pytest.raises(ConnectorValidationError, match="not a Jira Service"):
        _connector(source_operations).validate_connector_settings()


def test_config_requires_a_project_key() -> None:
    """Verifies the config rejects a blank project key."""
    # Under test and postcondition.
    with pytest.raises(ValidationError):
        JiraServiceManagementConnectorConfig(jira_base_url=_BASE_URL, project_key=" ")
