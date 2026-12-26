"""Which items a crawl reads one by one for their details."""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.connectors.github.connector import GithubConnector
from onyx.connectors.github.models import (
    GitHubIssue,
    GitHubPullRequest,
    GitHubRepository,
)
from onyx.connectors.github.source_operations import (
    GitHubApiError,
    GitHubRateLimitError,
)
from onyx.connectors.models import ConnectorFailure, Document
from tests.unit.onyx.connectors.utils import (
    SingleConnectorCallOutput,
    load_everything_from_checkpoint_connector,
)

_START = datetime(2026, 6, 1, tzinfo=timezone.utc)
_END = _START + timedelta(days=1)
_IN_WINDOW = _START + timedelta(hours=1)
# The connector widens the window by 3 hours before and 1 day after.
_TOO_OLD = _START - timedelta(days=2)
_TOO_NEW = _END + timedelta(days=2)


def _poll(connector: GithubConnector) -> list[SingleConnectorCallOutput[Any]]:
    return load_everything_from_checkpoint_connector(
        connector, _START.timestamp(), _END.timestamp()
    )


def _doc_ids(outputs: list[SingleConnectorCallOutput[Any]]) -> list[str]:
    return [
        item.id
        for output in outputs
        for item in output.items
        if isinstance(item, Document)
    ]


def _numbers_read(operation: MagicMock) -> list[int]:
    return [call.kwargs["number"] for call in operation.call_args_list]


@pytest.mark.parametrize("num_changed", [0, 1, 5])
def test_a_poll_reads_details_only_inside_the_window(
    build_github_connector: Callable[..., GithubConnector],
    mock_source_operations: MagicMock,
    create_repo: Callable[..., GitHubRepository],
    create_pr: Callable[..., GitHubPullRequest],
    create_issue: Callable[..., GitHubIssue],
    num_changed: int,
) -> None:
    mock_source_operations.get_repository.return_value = create_repo()
    updated = [_TOO_NEW] + [_IN_WINDOW] * num_changed + [_TOO_OLD] * 4
    mock_source_operations.list_pull_requests.return_value = [
        create_pr(number=n, updated_at=at) for n, at in enumerate(updated)
    ]
    mock_source_operations.list_issues.return_value = [
        create_issue(number=n, updated_at=at) for n, at in enumerate(updated)
    ]

    outputs = _poll(build_github_connector())

    changed = list(range(1, num_changed + 1))
    assert _numbers_read(mock_source_operations.get_pull_request) == changed
    assert _numbers_read(mock_source_operations.get_issue) == changed
    assert len(_doc_ids(outputs)) == 2 * num_changed
    # The first item before the window ends each collection.
    mock_source_operations.list_pull_requests.assert_called_once()
    mock_source_operations.list_issues.assert_called_once()


def test_a_rate_limit_in_a_page_does_not_repeat_the_details(
    build_github_connector: Callable[..., GithubConnector],
    mock_source_operations: MagicMock,
    create_repo: Callable[..., GitHubRepository],
    create_pr: Callable[..., GitHubPullRequest],
) -> None:
    mock_source_operations.get_repository.return_value = create_repo()
    listed = [create_pr(number=n, updated_at=_IN_WINDOW) for n in range(3)]
    mock_source_operations.list_pull_requests.side_effect = [listed, []]
    read = mock_source_operations.get_pull_request.side_effect
    limited = [GitHubRateLimitError("limited", status_code=403, secondary=False)]

    def get_pull_request(*, repo_full_name: str, number: int) -> GitHubPullRequest:
        if number == 2 and limited:
            raise limited.pop()
        return read(repo_full_name=repo_full_name, number=number)

    mock_source_operations.get_pull_request.side_effect = get_pull_request

    with patch(
        "onyx.connectors.github.connector.sleep_after_rate_limit_exception"
    ) as mock_sleep:
        outputs = _poll(build_github_connector(include_issues=False))

    mock_sleep.assert_called_once()
    assert _numbers_read(mock_source_operations.get_pull_request) == [0, 1, 2, 2]
    assert len(_doc_ids(outputs)) == 3


def test_a_rate_limit_that_does_not_end_fails_the_run(
    build_github_connector: Callable[..., GithubConnector],
    mock_source_operations: MagicMock,
    create_repo: Callable[..., GitHubRepository],
    create_pr: Callable[..., GitHubPullRequest],
) -> None:
    mock_source_operations.get_repository.return_value = create_repo()
    mock_source_operations.list_pull_requests.return_value = [
        create_pr(number=1, updated_at=_IN_WINDOW)
    ]
    mock_source_operations.get_pull_request.side_effect = GitHubRateLimitError(
        "limited", status_code=403, secondary=False
    )

    with (
        patch("onyx.connectors.github.connector.sleep_after_rate_limit_exception"),
        pytest.raises(RuntimeError, match="too many times"),
    ):
        _poll(build_github_connector())

    mock_source_operations.list_pull_requests.assert_called_once()


def test_a_deleted_item_does_not_make_the_page_look_empty(
    build_github_connector: Callable[..., GithubConnector],
    mock_source_operations: MagicMock,
    create_repo: Callable[..., GitHubRepository],
    create_issue: Callable[..., GitHubIssue],
) -> None:
    mock_source_operations.get_repository.return_value = create_repo()
    listed = [create_issue(number=n, updated_at=_IN_WINDOW) for n in range(3)]
    mock_source_operations.list_issues.side_effect = [listed, []]
    read = mock_source_operations.get_issue.side_effect

    def get_issue(*, repo_full_name: str, number: int) -> GitHubIssue:
        if number == 1:
            raise GitHubApiError("404 Not Found", status_code=404)
        return read(repo_full_name=repo_full_name, number=number)

    mock_source_operations.get_issue.side_effect = get_issue

    outputs = _poll(build_github_connector(include_prs=False))

    assert _doc_ids(outputs) == [listed[0].html_url, listed[2].html_url]
    failures = [
        item.failed_document
        for output in outputs
        for item in output.items
        if isinstance(item, ConnectorFailure)
    ]
    assert [f.document_id for f in failures if f] == [listed[1].html_url]
