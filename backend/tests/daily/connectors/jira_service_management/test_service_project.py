import time

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)
from onyx.connectors.load_all import load_all_from_connector
from onyx.connectors.models import SlimDocument
from tests.utils.secret_names import TestSecret


@pytest.mark.secrets(
    TestSecret.JIRA_BASE_URL,
    TestSecret.JIRA_USER_EMAIL,
    TestSecret.JIRA_API_TOKEN_SCOPED,
    TestSecret.JSM_PROJECT_KEY,
)
def test_service_project(test_secrets: dict[TestSecret, str]) -> None:
    key = test_secrets[TestSecret.JSM_PROJECT_KEY]
    connector = JiraServiceManagementConnector(
        test_secrets[TestSecret.JIRA_BASE_URL], key, scoped_token=True
    )
    connector.load_credentials(
        {
            "jira_user_email": test_secrets[TestSecret.JIRA_USER_EMAIL],
            "jira_api_token": test_secrets[TestSecret.JIRA_API_TOKEN_SCOPED],
        }
    )
    connector.validate_connector_settings()
    end = time.time()
    docs = load_all_from_connector(connector, 0, end).documents
    assert docs
    assert all(d.source == DocumentSource.JIRA_SERVICE_MANAGEMENT for d in docs)
    assert all(d.metadata["project"] == key for d in docs)
    ids = {
        d.id
        for batch in connector.retrieve_all_slim_docs(0, end)
        for d in batch
        if isinstance(d, SlimDocument)
    }
    assert ids == {d.id for d in docs}
