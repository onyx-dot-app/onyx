"""Issue-level Browse Projects grants against the live Cloud test site. The
project and its issues come from ``issue_grant_fixture.py``. Read only."""

from unittest.mock import MagicMock, patch

import pytest

from onyx.access.models import ExternalAccess
from onyx.connectors.jira.connector import JiraConnector
from onyx.connectors.models import (
    ConnectorFailure,
    Document,
    DocumentFailure,
    SlimDocument,
)
from tests.daily.connectors.jira.issue_grant_fixture import (
    ASSIGNEE_EMAIL,
    FIELD_GROUP_NAME,
    FIELD_USER_EMAIL,
    ISSUE_ASSIGNEE,
    ISSUE_GROUP_FIELD,
    ISSUE_NO_GRANT,
    ISSUE_USER_FIELD,
    PROJECT_KEY,
    SITE,
)
from tests.utils.secret_names import TestSecret

pytestmark = [
    pytest.mark.secrets(TestSecret.JIRA_USER_EMAIL, TestSecret.JIRA_API_TOKEN),
    pytest.mark.usefixtures("enable_ee"),
]


@pytest.fixture
def jira_connector(test_secrets: dict[TestSecret, str]) -> JiraConnector:
    connector = JiraConnector(jira_base_url=SITE, project_key=PROJECT_KEY)
    connector.load_credentials(
        {
            "jira_user_email": test_secrets[TestSecret.JIRA_USER_EMAIL],
            "jira_api_token": test_secrets[TestSecret.JIRA_API_TOKEN].strip(),
        }
    )
    return connector


def _summaries_by_doc_id(connector: JiraConnector) -> dict[str, str]:
    return {
        f"{SITE}/browse/{issue['key']}": issue["fields"]["summary"]
        for issue in connector._search_all_issues(f'project = "{PROJECT_KEY}"')
    }


def _check_grants(
    access_by_summary: dict[str, ExternalAccess], ci_account_email: str
) -> None:
    assert set(access_by_summary) == {
        ISSUE_USER_FIELD,
        ISSUE_GROUP_FIELD,
        ISSUE_ASSIGNEE,
        ISSUE_NO_GRANT,
    }
    for access in access_by_summary.values():
        assert access.is_public is False
        # The scheme grants the CI account, which also reports every issue.
        assert ci_account_email in access.external_user_emails

    assert access_by_summary[ISSUE_USER_FIELD].external_user_emails == {
        ci_account_email,
        FIELD_USER_EMAIL,
    }
    assert access_by_summary[ISSUE_GROUP_FIELD].external_user_group_ids == {
        FIELD_GROUP_NAME
    }
    assert access_by_summary[ISSUE_ASSIGNEE].external_user_emails == {
        ci_account_email,
        ASSIGNEE_EMAIL,
    }
    assert access_by_summary[ISSUE_NO_GRANT] == ExternalAccess(
        external_user_emails={ci_account_email},
        external_user_group_ids=set(),
        is_public=False,
    )


def test_perm_sync_grants_each_issue_its_field_users_and_groups(
    jira_connector: JiraConnector, test_secrets: dict[TestSecret, str]
) -> None:
    summaries = _summaries_by_doc_id(jira_connector)
    access_by_summary: dict[str, ExternalAccess] = {}
    for batch in jira_connector.retrieve_all_slim_docs_perm_sync():
        for item in batch:
            if isinstance(item, SlimDocument):
                assert item.external_access is not None
                access_by_summary[summaries[item.id]] = item.external_access

    _check_grants(access_by_summary, test_secrets[TestSecret.JIRA_USER_EMAIL])


@patch(
    "onyx.file_processing.extract_file_text.get_unstructured_api_key",
    return_value=None,
)
def test_indexing_grants_each_issue_its_field_users_and_groups(
    mock_api_key: MagicMock,  # noqa: ARG001
    jira_connector: JiraConnector,
    test_secrets: dict[TestSecret, str],
) -> None:
    summaries = _summaries_by_doc_id(jira_connector)
    failures = [
        ConnectorFailure(
            failed_document=DocumentFailure(document_id=doc_id, document_link=doc_id),
            failure_message="reindex",
        )
        for doc_id in summaries
    ]
    access_by_summary: dict[str, ExternalAccess] = {}
    for item in jira_connector.reindex(failures, include_permissions=True):
        assert not isinstance(item, ConnectorFailure), item.failure_message
        if isinstance(item, Document):
            assert item.external_access is not None
            access_by_summary[summaries[item.id]] = item.external_access

    _check_grants(access_by_summary, test_secrets[TestSecret.JIRA_USER_EMAIL])
