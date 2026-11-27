"""Live test of the Jira Service Management connector.

Set up the source once:

1. On the Jira Cloud site in ``JIRA_BASE_URL``, create a service project with
   the key ``JSMDESK`` (any service project template). Use the Jira UI. A
   project that you create with ``POST /rest/api/3/project`` gets no service
   desk, and the request API then returns 404 for it.
2. Add the ``JIRA_USER_EMAIL`` account to the project as an agent.
3. Open the customer portal and raise one request (for example "Get IT help").
4. On that request, add one "Reply to customer" comment and one
   "Add internal note" comment.
"""

import time

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.jira.utils import INTERNAL_COMMENT_PREFIX, PUBLIC_COMMENT_PREFIX
from onyx.connectors.jira_service_management.connector import (
    REQUEST_TYPE_KEY,
    JiraServiceManagementConnector,
)
from onyx.connectors.load_all import load_all_from_connector
from onyx.connectors.models import Document
from tests.utils.secret_names import TestSecret

pytestmark = pytest.mark.secrets(
    TestSecret.JIRA_BASE_URL,
    TestSecret.JIRA_USER_EMAIL,
    TestSecret.JIRA_API_TOKEN,
)

_PROJECT_KEY = "JSMDESK"


def _make_connector(
    test_secrets: dict[TestSecret, str], include_internal_comments: bool = True
) -> JiraServiceManagementConnector:
    connector = JiraServiceManagementConnector(
        jira_base_url=test_secrets[TestSecret.JIRA_BASE_URL],
        project_key=_PROJECT_KEY,
        include_internal_comments=include_internal_comments,
    )
    connector.load_credentials(
        {
            "jira_user_email": test_secrets[TestSecret.JIRA_USER_EMAIL],
            "jira_api_token": test_secrets[TestSecret.JIRA_API_TOKEN],
        }
    )
    return connector


def _load_documents(connector: JiraServiceManagementConnector) -> list[Document]:
    return load_all_from_connector(
        connector=connector, start=0, end=time.time()
    ).documents


def _text(document: Document) -> str:
    return "\n".join(section.text or "" for section in document.sections)


def test_jsm_connector_indexes_service_desk_requests(
    test_secrets: dict[TestSecret, str],
) -> None:
    """Verifies validation, the document source and ids, the request type and
    the comment labels against a live service project."""
    # Precondition.
    connector = _make_connector(test_secrets)
    connector.validate_connector_settings()
    base_url = test_secrets[TestSecret.JIRA_BASE_URL].rstrip("/")

    # Under test.
    documents = _load_documents(connector)

    # Postcondition.
    assert documents
    for document in documents:
        assert document.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
        assert document.id.startswith(f"{base_url}/browse/{_PROJECT_KEY}-")
        assert document.metadata["project"] == _PROJECT_KEY
    assert any(REQUEST_TYPE_KEY in document.metadata for document in documents)
    all_text = "\n".join(_text(document) for document in documents)
    assert PUBLIC_COMMENT_PREFIX in all_text
    assert INTERNAL_COMMENT_PREFIX in all_text


def test_jsm_connector_can_leave_out_internal_notes(
    test_secrets: dict[TestSecret, str],
) -> None:
    """Verifies include_internal_comments=False keeps the replies to the
    customer and drops the internal notes."""
    # Precondition.
    connector = _make_connector(test_secrets, include_internal_comments=False)

    # Under test.
    documents = _load_documents(connector)

    # Postcondition.
    all_text = "\n".join(_text(document) for document in documents)
    assert PUBLIC_COMMENT_PREFIX in all_text
    assert INTERNAL_COMMENT_PREFIX not in all_text
