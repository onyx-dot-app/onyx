import os
import time

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)
from tests.daily.connectors.utils import load_all_from_connector


@pytest.mark.skipif(
    not os.environ.get("JSM_BASE_URL") or not os.environ.get("JSM_API_TOKEN"),
    reason="Live JSM credentials (JSM_BASE_URL, JSM_API_TOKEN) not set in environment",
)
def test_jsm_connector_basic() -> None:
    connector = JiraServiceManagementConnector(
        jsm_base_url=os.environ["JSM_BASE_URL"],
        service_desk_project_key=os.environ.get("JSM_PROJECT_KEY"),
        include_internal_comments=False,
    )
    credentials = {"jsm_api_token": os.environ["JSM_API_TOKEN"]}
    if user_email := os.environ.get("JSM_USER_EMAIL"):
        credentials["jsm_user_email"] = user_email
    connector.load_credentials(credentials)
    connector.validate_connector_settings()

    output = load_all_from_connector(
        connector=connector,
        start=0,
        end=time.time(),
    )
    assert output.documents
    assert all(
        doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT for doc in output.documents
    )
