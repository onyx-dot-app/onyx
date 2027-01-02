from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from onyx.connectors.gitlab.connector import GitlabConnector
from onyx.connectors.models import Document


def _item(title: str, day: int) -> SimpleNamespace:
    return SimpleNamespace(
        title=title,
        web_url=f"https://gitlab.example.com/team/project/{title}",
        description=title,
        author={"name": "Sam"},
        created_at="2026-01-01T00:00:00.000Z",
        updated_at=f"2026-01-{day:02d}T00:00:00.000Z",
        state="opened",
        type="Issue",
    )


def _connector(project: Mock) -> GitlabConnector:
    connector = GitlabConnector(
        "team", "project", batch_size=2, include_code_files=False
    )
    client = Mock()
    client.projects.get.return_value = project
    connector.gitlab_client = client
    return connector


def test_merge_request_cutoff_does_not_skip_updated_issues() -> None:
    project = Mock()
    project.mergerequests.list.return_value = [
        _item("current-mr", 3),
        _item("old-mr", 1),
    ]
    project.issues.list.return_value = [
        _item("future-issue", 6),
        _item("current-issue", 4),
        _item("old-issue", 1),
    ]
    batches = _connector(project).poll_source(
        datetime(2026, 1, 2, tzinfo=timezone.utc).timestamp(),
        datetime(2026, 1, 5, tzinfo=timezone.utc).timestamp(),
    )

    titles = []
    for batch in batches:
        for doc in batch:
            assert isinstance(doc, Document)
            titles.append(doc.semantic_identifier)
    assert titles == ["current-mr", "current-issue"]
    project.issues.list.assert_called_once_with(
        state="all", order_by="updated_at", sort="desc", iterator=True
    )


def test_full_load_keeps_the_default_issue_order() -> None:
    project = Mock()
    project.mergerequests.list.return_value = []
    project.issues.list.return_value = [_item("issue", 1)]

    assert len(list(_connector(project).load_from_state())) == 1
    project.issues.list.assert_called_once_with(state="all", iterator=True)
