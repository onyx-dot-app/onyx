"""Daily smoke test for the Jira Service Management connector.

Needs a Jira Service Management project with at least one request. The
Jira credentials come from the JIRA_USER_EMAIL / JIRA_API_TOKEN test
secrets (the same Jira Cloud the Jira connector test runs against) and
the JSM project key from JSM_PROJECT_KEY.
"""

import time

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)
from onyx.connectors.models import Document
from tests.daily.connectors.utils import load_all_from_connector
from tests.utils.secret_names import TestSecret

pytestmark = pytest.mark.secrets(
    TestSecret.JIRA_USER_EMAIL, TestSecret.JIRA_API_TOKEN, TestSecret.JSM_PROJECT_KEY
)

JIRA_BASE_URL = "https://danswerai.atlassian.net"


def _make_connector(test_secrets: dict[TestSecret, str]) -> (
    JiraServiceManagementConnector
):
    connector = JiraServiceManagementConnector(
        jira_base_url=JIRA_BASE_URL,
        project_key=test_secrets[TestSecret.JSM_PROJECT_KEY],
        comment_email_blacklist=[],
    )
    connector.load_credentials(
        {
            "jira_user_email": test_secrets[TestSecret.JIRA_USER_EMAIL],
            "jira_api_token": test_secrets[TestSecret.JIRA_API_TOKEN],
        }
    )
    return connector


@pytest.fixture(scope="function")
def jira_service_management_connector(test_secrets) -> (
    JiraServiceManagementConnector
):
    return _make_connector(test_secrets)


def test_jira_service_management_connector(
    jira_service_management_connector,
    reset: None,
) -> None:
    connector = jira_service_management_connector
    connector.validate_connector_settings()

    docs = load_all_from_connector(
        connector=connector,
        start=0,
        end=time.time(),
    ).documents

    assert len(docs) > 0
    doc = docs[0]
    assert isinstance(doc, Document)
    assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert doc.id.startswith(f"{JIRA_BASE_URL}/browse/")
    assert doc.semantic_identifier.split(":")[0].startswith(
        connector.project_key
    )
    assert doc.title is not None
    assert doc.sections[0].text
    assert isinstance(doc.metadata, dict)
