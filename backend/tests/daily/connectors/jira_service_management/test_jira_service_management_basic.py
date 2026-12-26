import os
import time

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.jira_service_management.connector import (
    JSM_API_TOKEN_KEY,
    JSM_USER_EMAIL_KEY,
    JiraServiceManagementConnector,
)
from onyx.connectors.load_all import load_all_from_connector


@pytest.fixture
def jsm_connector() -> JiraServiceManagementConnector:
    base_url = os.environ.get("JSM_BASE_URL")
    api_token = os.environ.get("JSM_API_TOKEN")
    if not base_url or not api_token:
        pytest.skip("JSM_BASE_URL and JSM_API_TOKEN environment variables are required")

    connector = JiraServiceManagementConnector(
        jsm_base_url=base_url,
        project_key=os.environ.get("JSM_PROJECT_KEY"),
    )
    credentials: dict[str, str] = {JSM_API_TOKEN_KEY: api_token}
    if user_email := os.environ.get("JSM_USER_EMAIL"):
        credentials[JSM_USER_EMAIL_KEY] = user_email
    connector.load_credentials(credentials)
    return connector


def test_jira_service_management_connector_basic(
    jsm_connector: JiraServiceManagementConnector,
) -> None:
    jsm_connector.validate_connector_settings()
    output = load_all_from_connector(
        connector=jsm_connector,
        start=0,
        end=time.time(),
    )
    assert len(output.documents) > 0
    for doc in output.documents:
        assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
        assert doc.id.startswith(jsm_connector.jsm_base_url)
