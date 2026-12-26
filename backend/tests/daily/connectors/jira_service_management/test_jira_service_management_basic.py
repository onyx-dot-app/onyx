"""Live Jira Service Management connector check.

Set ``jira-user-email`` and ``jira-api-token`` as for the Jira daily test, and
``jsm-project-key`` to a service desk project the account can read. The site
is ``https://danswerai.atlassian.net``.
"""

import time

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)
from onyx.connectors.models import Document
from tests.daily.connectors.utils import load_all_from_connector
from tests.utils.secret_names import TestSecret

pytestmark = pytest.mark.secrets(
    TestSecret.JIRA_USER_EMAIL,
    TestSecret.JIRA_API_TOKEN,
)


@pytest.fixture
def jsm_connector(
    test_secrets: dict[TestSecret, str],
) -> JiraServiceManagementConnector:
    connector = JiraServiceManagementConnector(
        jira_base_url="https://danswerai.atlassian.net",
        project_key="ITH",
    )
    connector.set_credentials_provider(
        OnyxStaticCredentialsProvider(
            None,
            DocumentSource.JIRA_SERVICE_MANAGEMENT.value,
            {
                "jira_user_email": test_secrets[TestSecret.JIRA_USER_EMAIL],
                "jira_api_token": test_secrets[TestSecret.JIRA_API_TOKEN],
            },
        )
    )
    return connector


def test_jsm_connector_loads_requests(
    jsm_connector: JiraServiceManagementConnector,
) -> None:
    jsm_connector.validate_connector_settings()
    docs = [
        doc
        for doc in load_all_from_connector(jsm_connector, 0, time.time())
        if isinstance(doc, Document)
    ]
    assert docs
    assert all(doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT for doc in docs)
