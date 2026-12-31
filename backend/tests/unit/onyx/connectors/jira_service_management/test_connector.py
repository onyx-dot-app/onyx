from typing import Any
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from onyx.configs.constants import DocumentSource
from onyx.connectors.connector_runner import CheckpointOutputWrapper
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.jira.connector import process_jira_issue
from onyx.connectors.jira.models import JiraIssueIdPage
from onyx.connectors.jira.source_operations import JiraSourceOperations
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)
from onyx.connectors.load_all import load_all_from_connector
from onyx.connectors.models import Document, SlimDocument
from tests.unit.onyx.connectors.utils import load_everything_from_checkpoint_connector

SITE = "https://example.atlassian.net"


def connector(cloud: bool = True) -> JiraServiceManagementConnector:
    reader = JiraServiceManagementConnector(SITE, " help ")
    reader.load_credentials(
        {"jira_user_email": "test@example.org", "jira_api_token": "fixture"}
        if cloud
        else {"jira_api_token": "fixture"}
    )
    return reader


def ticket(key: str) -> dict[str, Any]:
    return {
        "key": key,
        "fields": {
            "project": {"key": key.split("-")[0], "name": "Support"},
            "created": "2025-01-03T11:00:00.000+0000",
            "updated": "2025-01-03T12:00:00.000+0000",
            "summary": "New keyboard",
            "description": "Replacement needed",
            "comment": {"comments": [{"body": "internal note"}]},
        },
    }


@pytest.mark.parametrize("value", ["", "  ", 'HELP" OR project = "OTHER', "HELP-1"])
def test_requires_one_project(value: str) -> None:
    with pytest.raises(ValidationError):
        JiraServiceManagementConnector(SITE, value)


def test_validate_project_type_and_key() -> None:
    with patch.object(JiraSourceOperations, "get_project") as get_project:
        reader = connector()
        get_project.return_value = {"key": "HELP", "projectTypeKey": "service_desk"}
        reader.validate_connector_settings()
        get_project.assert_called_once_with(project_key="HELP")
        for project in [
            {"key": "HELP", "projectTypeKey": "software"},
            {"key": "OTHER", "projectTypeKey": "service_desk"},
            {},
        ]:
            get_project.return_value = project
            with pytest.raises(ConnectorValidationError):
                reader.validate_connector_settings()


def test_cloud_resume_ignores_moved_tickets_and_internal_notes() -> None:
    reader = connector()
    original = ticket("HELP-1")
    first = JiraIssueIdPage(issue_ids=["1", "2"], next_page_token="next")
    last = JiraIssueIdPage(issue_ids=["3"], next_page_token=None)
    with (
        patch.object(
            JiraSourceOperations, "search_issue_ids", side_effect=[first, last] * 2
        ) as search,
        patch.object(
            JiraSourceOperations,
            "bulk_fetch_issues",
            side_effect=[[original, ticket("OTHER-2")], [ticket("HELP-3")]] * 2,
        ) as fetch,
    ):
        pages = load_everything_from_checkpoint_connector(reader, 10, 20)
        checkpoint = pages[0].next_checkpoint
        assert checkpoint.cursor == "next"
        assert (
            reader.validate_checkpoint_json(checkpoint.model_dump_json()) == checkpoint
        )
        assert not pages[-1].next_checkpoint.has_more
        documents = [item for page in pages for item in page.items]
        slim = [
            d.id
            for batch in reader.retrieve_all_slim_docs(10, 20)
            for d in batch
            if isinstance(d, SlimDocument)
        ]
        assert [c.kwargs["next_page_token"] for c in search.call_args_list] == [
            None,
            "next",
        ] * 2
        for call in search.call_args_list:
            assert (
                call.kwargs["jql"]
                == 'project = "HELP" AND updated >= 10000 AND updated <= 20000'
            )
        assert all("comment" not in c.kwargs["fields"] for c in fetch.call_args_list)
    assert len(documents) == 2
    assert all(isinstance(d, Document) for d in documents)
    docs = [d for d in documents if isinstance(d, Document)]
    assert [d.id for d in docs] == slim
    assert [d.source for d in docs] == [DocumentSource.JIRA_SERVICE_MANAGEMENT] * 2
    assert docs[0].sections[0].text is not None
    assert "Replacement needed" in docs[0].sections[0].text
    assert "internal note" not in docs[0].sections[0].text
    regular = process_jira_issue(SITE, original)
    assert regular is not None
    assert regular.sections[0].text is not None
    assert "internal note" in regular.sections[0].text
    assert regular.id != docs[0].id
    assert regular.sections[0].link == docs[0].sections[0].link


def test_server_offset_counts_unmatched_rows_and_prune_propagates_errors() -> None:
    reader = connector(cloud=False)
    issues = [ticket("HELP-1"), ticket("OTHER-2"), ticket("HELP-3")]

    def search_page(
        *, start_at: int, max_results: int, **_kwargs: Any
    ) -> list[dict[str, Any]]:
        return issues[start_at : start_at + max_results]

    with (
        patch("onyx.connectors.jira_service_management.connector._PAGE_SIZE", 2),
        patch.object(
            JiraSourceOperations, "search_issues", side_effect=search_page
        ) as search,
    ):
        output = load_all_from_connector(reader, 0, 20)
        assert [c.kwargs["start_at"] for c in search.call_args_list] == [0, 1, 2]
        assert [d.id for d in output.documents] == [
            f"jsm:{SITE}/browse/HELP-1",
            f"jsm:{SITE}/browse/HELP-3",
        ]
    with patch.object(
        JiraSourceOperations, "search_issues", side_effect=RuntimeError("unavailable")
    ):
        with pytest.raises(RuntimeError, match="unavailable"):
            list(reader.retrieve_all_slim_docs())


def test_pruning_keeps_edited_rows_in_offset_pages() -> None:
    reader = connector(cloud=False)
    issues = [ticket(f"HELP-{n}") for n in range(1, 5)]

    def search_page(
        *, jql: str, start_at: int, max_results: int, **_kwargs: Any
    ) -> list[dict[str, Any]]:
        # The first ticket was edited after its page was read. A fixed end
        # removes it from the next search and shifts the second row to offset 0.
        rows = issues[1:] if start_at and "updated <=" in jql else issues
        return rows[start_at : start_at + max_results]

    with (
        patch("onyx.connectors.jira_service_management.connector._PAGE_SIZE", 3),
        patch.object(
            JiraSourceOperations, "search_issues", side_effect=search_page
        ) as search,
    ):
        ids = [
            d.id
            for batch in reader.retrieve_all_slim_docs(start=10)
            for d in batch
            if isinstance(d, SlimDocument)
        ]
    assert ids == [f"jsm:{SITE}/browse/HELP-{n}" for n in range(1, 5)]
    assert all(
        call.kwargs["jql"] == 'project = "HELP" AND updated >= 10000 ORDER BY key ASC'
        for call in search.call_args_list
    )


@pytest.mark.parametrize("ticket_count", [50, 51])
def test_prune_aborts_when_a_previously_read_ticket_is_deleted(
    ticket_count: int,
) -> None:
    reader = connector(cloud=False)
    issues = [ticket(f"HELP-{n}") for n in range(1, ticket_count + 1)]

    def search_page(
        *, start_at: int, max_results: int, **_kwargs: Any
    ) -> list[dict[str, Any]]:
        return issues[start_at : start_at + max_results]

    with patch.object(JiraSourceOperations, "search_issues", side_effect=search_page):
        pages = reader.retrieve_all_slim_docs()
        assert len(next(pages)) == 50
        del issues[0]
        with pytest.raises(RuntimeError, match="page boundary"):
            list(pages)


def test_bounded_sync_restarts_after_an_edit_invalidates_the_checkpoint() -> None:
    reader = connector(cloud=False)
    issues = [ticket(f"HELP-{n}") for n in range(1, 52)]

    def search_page(
        *, jql: str, start_at: int, max_results: int, **_kwargs: Any
    ) -> list[dict[str, Any]]:
        assert "updated >= 10000 AND updated <= 20000" in jql
        return issues[start_at : start_at + max_results]

    with patch.object(
        JiraSourceOperations, "search_issues", side_effect=search_page
    ) as search:
        first = list(
            CheckpointOutputWrapper()(
                reader.load_from_checkpoint(10, 20, reader.build_dummy_checkpoint())
            )
        )
        checkpoint = first[-1][3]
        assert checkpoint is not None and checkpoint.has_more
        restored = reader.validate_checkpoint_json(checkpoint.model_dump_json())
        # An edit moved the first ticket past the end of the search window.
        del issues[0]
        restart = list(
            CheckpointOutputWrapper()(reader.load_from_checkpoint(10, 20, restored))
        )
        assert restart == [(None, None, None, reader.build_dummy_checkpoint())]
        assert restored.offset == 50
        assert restored.last_issue_key == "HELP-50"

        # Resume from the saved reset, including the final overlap-only page.
        current = restart[-1][3]
        ids = []
        for _ in range(2):
            assert current is not None and current.has_more
            saved = reader.validate_checkpoint_json(current.model_dump_json())
            page = list(
                CheckpointOutputWrapper()(reader.load_from_checkpoint(10, 20, saved))
            )
            ids.extend(doc.id for doc, _, _, _ in page if doc is not None)
            current = page[-1][3]
        assert current is not None and not current.has_more
        assert ids == [f"jsm:{SITE}/browse/HELP-{n}" for n in range(2, 52)]
        assert [c.kwargs["start_at"] for c in search.call_args_list] == [0, 49, 0, 49]
        assert all(
            c.kwargs["jql"].endswith("ORDER BY key ASC") for c in search.call_args_list
        )
