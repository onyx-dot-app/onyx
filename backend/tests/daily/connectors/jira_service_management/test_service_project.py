"""Use a dedicated service project with at least one customer request."""

import time

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)
from tests.daily.connectors.utils import load_all_from_connector
from tests.utils.secret_names import TestSecret


@pytest.mark.secrets(
    TestSecret.JIRA_BASE_URL,
    TestSecret.JIRA_SERVICE_PROJECT_KEY,
    TestSecret.JIRA_USER_EMAIL,
    TestSecret.JIRA_API_TOKEN,
)
def test_service_project(test_secrets: dict[TestSecret, str]) -> None:
    project = test_secrets[TestSecret.JIRA_SERVICE_PROJECT_KEY]
    connector = JiraServiceManagementConnector(
        jira_base_url=test_secrets[TestSecret.JIRA_BASE_URL], project_key=project
    )
    connector.load_credentials(
        {
            "jira_user_email": test_secrets[TestSecret.JIRA_USER_EMAIL],
            "jira_api_token": test_secrets[TestSecret.JIRA_API_TOKEN],
        }
    )
    connector.validate_connector_settings()
    result = load_all_from_connector(connector=connector, start=0, end=time.time())
    assert not result.failures
    assert result.documents
    assert len({doc.id for doc in result.documents}) == len(result.documents)
    for doc in result.documents:
        assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
        assert doc.metadata["project"] == project.upper()
