from typing import Any

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.config_diff import (
    classify_config_change,
    source_change_override,
)
from onyx.connectors.credential_families import (
    credential_family_for_source,
    is_credential_usable_for_source,
    to_source_credential_json,
    to_stored_credential_json,
)
from onyx.connectors.credential_family_base import CredentialFamily
from onyx.connectors.field_policy import ScopeDirection
from onyx.connectors.jira.config import JiraConnectorConfig
from onyx.connectors.jira.connector import JiraConnector, process_jira_issue
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)


@pytest.fixture
def issue_fixture() -> dict[str, Any]:
    """A raw issue as the Jira REST API returns it."""
    return {
        "id": "1",
        "key": "JSM-1",
        "fields": {
            "summary": "Test summary",
            "description": "Test description",
            "labels": [],
            "created": "2024-01-01T00:00:00.000+0000",
            "updated": "2024-01-01T00:00:00.000+0000",
            "project": {"key": "JSM", "name": "Jira Service Management"},
            "comment": {"comments": []},
        },
    }


def test_jsm_connector_source() -> None:
    connector = JiraServiceManagementConnector(
        jira_base_url="https://example.atlassian.net",
    )
    assert connector.document_source == DocumentSource.JIRA_SERVICE_MANAGEMENT


def test_jsm_process_issue_emits_jsm_source(issue_fixture: dict[str, Any]) -> None:
    connector = JiraServiceManagementConnector(
        jira_base_url="https://example.atlassian.net",
    )

    doc = process_jira_issue(
        jira_base_url=connector.jira_base,
        issue=issue_fixture,
        document_source=connector.document_source,
    )

    assert doc is not None
    assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT


def test_jsm_jql_restricts_unscoped_runs_to_service_desk() -> None:
    jsm = JiraServiceManagementConnector(
        jira_base_url="https://example.atlassian.net",
    )
    assert (
        jsm._get_jql_query(0, 10)
        == 'projectType = "service_desk" AND updated >= 0 AND updated <= 10000'
    )

    jira = JiraConnector(jira_base_url="https://example.atlassian.net")
    assert jira._get_jql_query(0, 10) == "updated >= 0 AND updated <= 10000"


def test_jsm_jql_preserves_explicit_project_or_jql_scope() -> None:
    by_project = JiraServiceManagementConnector(
        jira_base_url="https://example.atlassian.net",
        project_key="ITSD",
    )
    assert (
        by_project._get_jql_query(0, 10)
        == 'project = "ITSD" AND updated >= 0 AND updated <= 10000'
    )

    by_jql = JiraServiceManagementConnector(
        jira_base_url="https://example.atlassian.net",
        jql_query="project = ITSD AND priority = High",
    )
    assert (
        by_jql._get_jql_query(0, 10)
        == "(project = ITSD AND priority = High) AND updated >= 0 AND updated <= 10000"
    )


def test_jsm_shares_atlassian_credential_family_with_jira() -> None:
    assert (
        credential_family_for_source(DocumentSource.JIRA_SERVICE_MANAGEMENT)
        == CredentialFamily.ATLASSIAN
    )

    stored = to_stored_credential_json(
        DocumentSource.JIRA,
        {"jira_user_email": "agent@example.com", "jira_api_token": "tok"},
        None,
    )
    assert is_credential_usable_for_source(
        DocumentSource.JIRA, stored, DocumentSource.JIRA_SERVICE_MANAGEMENT
    )
    assert to_source_credential_json(
        DocumentSource.JIRA_SERVICE_MANAGEMENT, stored
    ) == {
        "jira_user_email": "agent@example.com",
        "jira_api_token": "tok",
    }


def test_jsm_planning_rule_schedules_both_for_unscoped_vs_project_replacement() -> None:
    base = {"jira_base_url": "https://example.atlassian.net"}

    unscoped_to_project = classify_config_change(
        JiraConnectorConfig,
        base,
        base | {"project_key": "SOFT"},
        source_change_override(
            DocumentSource.JIRA_SERVICE_MANAGEMENT,
            base,
            base | {"project_key": "SOFT"},
        ),
    )
    assert [(c.field_name, c.scope_direction) for c in unscoped_to_project] == [
        ("project_key", ScopeDirection.BOTH)
    ]

    project_to_unscoped = classify_config_change(
        JiraConnectorConfig,
        base | {"project_key": "SOFT"},
        base,
        source_change_override(
            DocumentSource.JIRA_SERVICE_MANAGEMENT,
            base | {"project_key": "SOFT"},
            base,
        ),
    )
    assert [(c.field_name, c.scope_direction) for c in project_to_unscoped] == [
        ("project_key", ScopeDirection.BOTH)
    ]

    jql_precedence = classify_config_change(
        JiraConnectorConfig,
        base | {"jql_query": "project = ITSD", "project_key": "A"},
        base | {"jql_query": "project = ITSD", "project_key": "B"},
        source_change_override(
            DocumentSource.JIRA_SERVICE_MANAGEMENT,
            base | {"jql_query": "project = ITSD", "project_key": "A"},
            base | {"jql_query": "project = ITSD", "project_key": "B"},
        ),
    )
    assert jql_precedence == []

    whitespace_jql = classify_config_change(
        JiraConnectorConfig,
        base | {"jql_query": "   "},
        base | {"jql_query": "   ", "project_key": "SOFT"},
        source_change_override(
            DocumentSource.JIRA_SERVICE_MANAGEMENT,
            base | {"jql_query": "   "},
            base | {"jql_query": "   ", "project_key": "SOFT"},
        ),
    )
    assert ("project_key", ScopeDirection.BOTH) in [
        (c.field_name, c.scope_direction) for c in whitespace_jql
    ]
