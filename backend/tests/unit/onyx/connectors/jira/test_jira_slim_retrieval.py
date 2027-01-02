from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.access.models import ExternalAccess
from onyx.connectors.jira.connector import JiraConnector, JiraConnectorCheckpoint
from onyx.connectors.jira.models import JiraIssueIdPage
from onyx.connectors.models import HierarchyNode, SlimDocument


def _make_issue(key: str, project_key: str = "TEST") -> dict[str, Any]:
    return {
        "key": key,
        "fields": {
            "project": {"key": project_key, "name": "Test Project"},
            "parent": None,
            "created": "2023-01-01T12:00:00.000+0000",
        },
    }


def _stop_after_first_page(
    checkpoint: JiraConnectorCheckpoint, *_args: Any, **_kwargs: Any
) -> None:
    checkpoint.has_more = False


def _slim_docs(result: Any) -> list[SlimDocument]:
    docs: list[SlimDocument] = []
    for batch in result:
        docs.extend(d for d in batch if isinstance(d, SlimDocument))
    return docs


def test_retrieve_all_slim_docs_skips_permission_resolution(
    jira_connector: JiraConnector,
) -> None:
    """The ID-only path (used by pruning) must not call the admin-gated per-project
    permission endpoint, and must leave external_access unset."""
    with (
        patch(
            "onyx.connectors.jira.connector._perform_jql_search",
            return_value=[_make_issue("TEST-1"), _make_issue("TEST-2")],
        ),
        patch.object(JiraConnector, "_get_issue_permissions") as mock_get_permissions,
        patch.object(
            JiraConnector, "_yield_project_hierarchy_node", return_value=iter([])
        ),
        patch.object(
            JiraConnector,
            "_yield_parent_hierarchy_node_if_epic",
            return_value=iter([]),
        ),
        patch.object(
            JiraConnector, "_yield_epic_hierarchy_node", return_value=iter([])
        ),
        patch.object(JiraConnector, "_is_epic", return_value=False),
        patch.object(
            JiraConnector, "_get_parent_hierarchy_raw_node_id", return_value=None
        ),
        patch.object(
            JiraConnector,
            "update_checkpoint_for_next_run",
            side_effect=_stop_after_first_page,
        ),
    ):
        docs = _slim_docs(jira_connector.retrieve_all_slim_docs())

    assert [d.id for d in docs] == [
        "https://jira.example.com/browse/TEST-1",
        "https://jira.example.com/browse/TEST-2",
    ]
    assert all(d.external_access is None for d in docs)
    mock_get_permissions.assert_not_called()


def test_retrieve_all_slim_docs_perm_sync_resolves_permissions(
    jira_connector: JiraConnector,
) -> None:
    """The perm-sync path must still resolve external_access per document."""
    external_access = ExternalAccess(
        external_user_emails=set(),
        external_user_group_ids=set(),
        is_public=True,
    )
    with (
        patch(
            "onyx.connectors.jira.connector._perform_jql_search",
            return_value=[_make_issue("TEST-1")],
        ),
        patch.object(
            JiraConnector,
            "_get_issue_permissions",
            return_value=external_access,
        ) as mock_get_permissions,
        patch.object(
            JiraConnector, "_yield_project_hierarchy_node", return_value=iter([])
        ),
        patch.object(
            JiraConnector,
            "_yield_parent_hierarchy_node_if_epic",
            return_value=iter([]),
        ),
        patch.object(
            JiraConnector, "_yield_epic_hierarchy_node", return_value=iter([])
        ),
        patch.object(JiraConnector, "_is_epic", return_value=False),
        patch.object(
            JiraConnector, "_get_parent_hierarchy_raw_node_id", return_value=None
        ),
        patch.object(
            JiraConnector,
            "update_checkpoint_for_next_run",
            side_effect=_stop_after_first_page,
        ),
    ):
        docs = _slim_docs(jira_connector.retrieve_all_slim_docs_perm_sync())

    assert [d.id for d in docs] == ["https://jira.example.com/browse/TEST-1"]
    assert all(d.external_access is external_access for d in docs)
    mock_get_permissions.assert_called_once()
    assert mock_get_permissions.call_args.args[1] == "TEST"


@pytest.mark.parametrize("is_cloud", [True, False])
def test_pruning_requests_only_the_fields_it_reads(
    jira_connector: JiraConnector,
    mock_source_operations: MagicMock,
    create_mock_issue: Callable[..., dict[str, Any]],
    is_cloud: bool,
) -> None:
    """Pruning must not download comments and descriptions, and must still give
    the documents and hierarchy nodes that a listing with all fields gives."""
    issues = [
        create_mock_issue(key="TEST-1", summary="Big epic", issuetype_name="Epic"),
        create_mock_issue(
            key="TEST-2", parent_key="TEST-1", parent_issuetype_name="Epic"
        ),
        create_mock_issue(
            key="TEST-3", parent_key="TEST-9", parent_issuetype_name="Epic"
        ),
        create_mock_issue(key="TEST-4", parent_key="TEST-2"),
        create_mock_issue(key="TEST-5"),
    ]
    requested_fields: list[str | None] = []

    def _fetch(*, fields: str | None = None, **_kwargs: Any) -> list[dict[str, Any]]:
        requested_fields.append(fields)
        if fields is None:
            return issues
        names = fields.split(",")
        return [
            {
                **issue,
                "fields": {k: v for k, v in issue["fields"].items() if k in names},
            }
            for issue in issues
        ]

    mock_source_operations._is_cloud.return_value = is_cloud
    mock_source_operations.search_issue_ids.return_value = JiraIssueIdPage(
        issue_ids=[issue["id"] for issue in issues], next_page_token=None
    )
    mock_source_operations.bulk_fetch_issues.side_effect = _fetch
    mock_source_operations.search_issues.side_effect = _fetch

    pruned = [i for batch in jira_connector.retrieve_all_slim_docs() for i in batch]
    with patch.object(JiraConnector, "_get_issue_permissions", return_value=None):
        synced = [
            i
            for batch in jira_connector.retrieve_all_slim_docs_perm_sync()
            for i in batch
        ]

    assert pruned == synced
    assert len([i for i in pruned if isinstance(i, SlimDocument)]) == 5
    assert [i.display_name for i in pruned if isinstance(i, HierarchyNode)] == [
        "Test Project",
        "TEST-1: Big epic",
        "TEST-9: Parent TEST-9",
    ]
    pruning_fields, permission_sync_fields = requested_fields
    assert pruning_fields is not None
    assert set(pruning_fields.split(",")) == {
        "project",
        "parent",
        "issuetype",
        "summary",
        "created",
    }
    # A permission grant can name any custom field.
    assert permission_sync_fields is None
