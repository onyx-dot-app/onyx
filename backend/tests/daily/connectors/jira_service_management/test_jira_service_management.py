import os

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)
from onyx.connectors.models import Document, SlimDocument
from tests.utils.secret_names import TestSecret

pytestmark = pytest.mark.secrets(TestSecret.JIRA_USER_EMAIL, TestSecret.JIRA_API_TOKEN)


def test_service_project(test_secrets: dict[TestSecret, str]) -> None:
    """Use a stable project with at least one open and one closed request."""
    site = os.environ.get("JSM_SITE_URL")
    project = os.environ.get("JSM_PROJECT_KEY")
    expected = os.environ.get("JSM_EXPECTED_KEYS")
    if site is None or project is None or expected is None:
        pytest.skip("Set JSM_SITE_URL, JSM_PROJECT_KEY and JSM_EXPECTED_KEYS")

    connector = JiraServiceManagementConnector(site, project, batch_size=1)
    connector.load_credentials(
        {
            "jira_user_email": test_secrets[TestSecret.JIRA_USER_EMAIL],
            "jira_api_token": test_secrets[TestSecret.JIRA_API_TOKEN],
        }
    )
    connector.validate_connector_settings()
    ids: set[str] = set()
    for batch in connector.load_from_state():
        [doc] = batch
        assert isinstance(doc, Document)
        assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
        assert doc.id not in ids
        ids.add(doc.id)
    assert {url.rsplit("/", 1)[-1] for url in ids} == {
        key.strip() for key in expected.split(",")
    }
    assert ids == {
        doc.id
        for batch in connector.retrieve_all_slim_docs()
        for doc in batch
        if isinstance(doc, SlimDocument)
    }
