import logging
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests
from jira import JIRA
from jira.exceptions import JIRAError

from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.models import (
    CheckErrorKind,
    check_error_detail,
)
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import UnexpectedValidationError
from onyx.connectors.jira import source_operations
from onyx.connectors.jira.source_operations import (
    _JIRA_BULK_FETCH_LIMIT,
    JiraApiError,
    JiraCloudIdError,
    JiraSourceOperations,
    is_cloud_credential,
    is_cloud_gateway,
)


def _make_raw_issue(issue_id: str) -> dict[str, Any]:
    return {
        "id": issue_id,
        "key": f"TEST-{issue_id}",
        "fields": {"summary": f"Issue {issue_id}"},
    }


def _mock_jira_client() -> MagicMock:
    mock = MagicMock(spec=JIRA)
    mock._options = {"server": "https://jira.example.com"}
    mock._session = MagicMock()
    mock._get_url = MagicMock(
        return_value="https://jira.example.com/rest/api/3/issue/bulkfetch"
    )
    return mock


def _gateway(
    client: MagicMock | None = None,
    credentials: dict[str, Any] | None = None,
) -> JiraSourceOperations:
    gateway = JiraSourceOperations(
        credentials_provider=OnyxStaticCredentialsProvider(
            None,
            DocumentSource.JIRA.value,
            credentials
            if credentials is not None
            else {"jira_user_email": "user@example.com", "jira_api_token": "token"},
        ),
        connector_specific_config={"jira_base_url": "https://jira.example.com"},
    )
    gateway._cached_client = client
    return gateway


def test_bulk_fetch_success() -> None:
    """Happy path: all issues fetched in one request."""
    client = _mock_jira_client()
    raw = [_make_raw_issue("1"), _make_raw_issue("2"), _make_raw_issue("3")]
    resp = MagicMock()
    resp.json.return_value = {"issues": raw}
    client._session.post.return_value = resp

    result = _gateway(client).bulk_fetch_issues(issue_ids=["1", "2", "3"])
    assert result == raw
    client._session.post.assert_called_once()


def test_bulk_fetch_splits_on_json_error() -> None:
    """When the full batch fails with JSONDecodeError, sub-batches succeed."""
    client = _mock_jira_client()

    call_count = 0

    def _post_side_effect(url: str, json: dict[str, Any]) -> MagicMock:  # noqa: ARG001
        nonlocal call_count
        call_count += 1
        ids = json["issueIdsOrKeys"]
        if len(ids) > 2:
            resp = MagicMock()
            resp.json.side_effect = requests.exceptions.JSONDecodeError(
                "Expecting ',' delimiter", "doc", 2294125
            )
            return resp

        resp = MagicMock()
        resp.json.return_value = {"issues": [_make_raw_issue(i) for i in ids]}
        return resp

    client._session.post.side_effect = _post_side_effect

    result = _gateway(client).bulk_fetch_issues(issue_ids=["1", "2", "3", "4"])
    assert {r["id"] for r in result} == {"1", "2", "3", "4"}
    assert call_count > 1


def test_bulk_fetch_raises_on_single_unfetchable_issue() -> None:
    """A single issue that always fails JSON decode raises after splitting."""
    client = _mock_jira_client()

    def _post_side_effect(url: str, json: dict[str, Any]) -> MagicMock:  # noqa: ARG001
        ids = json["issueIdsOrKeys"]
        if "bad" in ids:
            resp = MagicMock()
            resp.json.side_effect = requests.exceptions.JSONDecodeError(
                "Expecting ',' delimiter", "doc", 100
            )
            return resp

        resp = MagicMock()
        resp.json.return_value = {"issues": [_make_raw_issue(i) for i in ids]}
        return resp

    client._session.post.side_effect = _post_side_effect

    with pytest.raises(requests.exceptions.JSONDecodeError):
        _gateway(client).bulk_fetch_issues(issue_ids=["1", "bad", "2"])


def test_bulk_fetch_non_json_error_propagates() -> None:
    """Non-JSONDecodeError exceptions still propagate."""
    client = _mock_jira_client()

    resp = MagicMock()
    resp.json.side_effect = ValueError("something else broke")
    client._session.post.return_value = resp

    with pytest.raises(ValueError):
        _gateway(client).bulk_fetch_issues(issue_ids=["1"])


def test_bulk_fetch_with_fields() -> None:
    """Fields parameter is forwarded correctly."""
    client = _mock_jira_client()
    raw = [_make_raw_issue("1")]
    resp = MagicMock()
    resp.json.return_value = {"issues": raw}
    client._session.post.return_value = resp

    _gateway(client).bulk_fetch_issues(issue_ids=["1"], fields="summary,description")

    call_payload = client._session.post.call_args[1]["json"]
    assert call_payload["fields"] == ["summary", "description"]


def test_bulk_fetch_recursive_splitting_raises_on_bad_issue() -> None:
    """With a 6-issue batch where one is bad, recursion isolates it and raises."""
    client = _mock_jira_client()
    bad_id = "BAD"

    def _post_side_effect(url: str, json: dict[str, Any]) -> MagicMock:  # noqa: ARG001
        ids = json["issueIdsOrKeys"]
        if bad_id in ids:
            resp = MagicMock()
            resp.json.side_effect = requests.exceptions.JSONDecodeError(
                "truncated", "doc", 999
            )
            return resp

        resp = MagicMock()
        resp.json.return_value = {"issues": [_make_raw_issue(i) for i in ids]}
        return resp

    client._session.post.side_effect = _post_side_effect

    with pytest.raises(requests.exceptions.JSONDecodeError):
        _gateway(client).bulk_fetch_issues(issue_ids=["1", "2", bad_id, "3", "4", "5"])


def test_bulk_fetch_respects_api_batch_limit() -> None:
    """Requests to the bulkfetch endpoint never exceed _JIRA_BULK_FETCH_LIMIT IDs."""
    client = _mock_jira_client()
    total_issues = _JIRA_BULK_FETCH_LIMIT * 3 + 7
    all_ids = [str(i) for i in range(total_issues)]

    batch_sizes: list[int] = []

    def _post_side_effect(url: str, json: dict[str, Any]) -> MagicMock:  # noqa: ARG001
        ids = json["issueIdsOrKeys"]
        batch_sizes.append(len(ids))
        resp = MagicMock()
        resp.json.return_value = {"issues": [_make_raw_issue(i) for i in ids]}
        return resp

    client._session.post.side_effect = _post_side_effect

    result = _gateway(client).bulk_fetch_issues(issue_ids=all_ids)

    assert len(result) == total_issues
    # keeping this hardcoded because it's the documented limit
    # https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issues/
    assert all(size <= 100 for size in batch_sizes)
    assert len(batch_sizes) == 4


def test_sdk_errors_become_jira_api_errors() -> None:
    client = _mock_jira_client()
    client.project.side_effect = JIRAError(
        status_code=404, text='{"errorMessages":["No project could be found"]}'
    )

    with pytest.raises(JiraApiError) as exc_info:
        _gateway(client).get_project(project_key="NOPE")

    assert exc_info.value.status_code == 404
    assert "No project could be found" in (exc_info.value.body or "")


def test_sdk_error_messages_leave_out_the_request_headers() -> None:
    client = _mock_jira_client()
    request = requests.Response()
    request.headers["Authorization"] = "Basic dXNlcjpzZWNyZXQtdG9rZW4="
    response = requests.Response()
    response.status_code = 500
    client.project.side_effect = JIRAError(
        status_code=500, text="Internal error", request=request, response=response
    )

    with pytest.raises(JiraApiError) as exc_info:
        _gateway(client).get_project(project_key="NOPE")

    assert "dXNlcjpzZWNyZXQtdG9rZW4=" not in str(exc_info.value)
    assert exc_info.value.status_code == 500
    assert exc_info.value.body == "Internal error"

    # The stored error detail keeps the response, and its stack trace does
    # not print the SDK error with the request headers.
    try:
        raise UnexpectedValidationError("Unexpected Jira response.") from (
            exc_info.value
        )
    except UnexpectedValidationError as error:
        detail = check_error_detail(error, CheckErrorKind.UNEXPECTED, [])

    assert detail is not None and detail.stack_trace is not None
    assert detail.response_excerpt == "Internal error"
    assert "dXNlcjpzZWNyZXQtdG9rZW4=" not in detail.stack_trace
    assert "request headers" not in detail.stack_trace


def test_http_errors_become_jira_api_errors() -> None:
    client = _mock_jira_client()
    response = requests.Response()
    response.status_code = 400
    response._content = b'{"errorMessages":["Error in the JQL Query"]}'
    client._session.get.return_value.raise_for_status.side_effect = requests.HTTPError(
        response=response
    )

    with pytest.raises(JiraApiError) as exc_info:
        _gateway(client).search_issue_ids(jql="project = AS")

    assert exc_info.value.status_code == 400
    assert "Error in the JQL Query" in (exc_info.value.body or "")


@pytest.mark.parametrize("marker", [False, None, "true", "false"])
def test_strict_search_rejects_missing_completion_marker(marker: Any) -> None:
    client = _mock_jira_client()
    client._session.get.return_value.json.return_value = {
        "issues": [],
        "isLast": marker,
    }
    with pytest.raises(JiraApiError, match="completion marker"):
        _gateway(client).search_issue_ids(
            jql="project = TEST", require_completion_marker=True
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"issues": [], "isLast": True},
        {"issues": [], "isLast": False, "nextPageToken": "page2"},
    ],
)
def test_strict_search_accepts_terminal_or_continuation(
    payload: dict[str, Any],
) -> None:
    client = _mock_jira_client()
    client._session.get.return_value.json.return_value = payload
    page = _gateway(client).search_issue_ids(
        jql="project = TEST", require_completion_marker=True
    )
    assert page.next_page_token == payload.get("nextPageToken")


@pytest.mark.parametrize(
    "page",
    [
        {"issues": [], "total": 10, "startAt": 0},
        {"issues": []},
        {"issues": [], "total": "0", "startAt": 0},
        {"issues": [{"id": "1", "key": "TEST-1"}], "total": 0, "startAt": 0},
    ],
)
def test_strict_dc_search_rejects_incomplete_page(page: dict[str, Any]) -> None:
    client = _mock_jira_client()
    client.search_issues.return_value = page
    with pytest.raises(JiraApiError, match="offset page"):
        _gateway(client).search_issues(
            jql="project = TEST", start_at=0, max_results=50, require_complete_page=True
        )


def test_strict_dc_search_accepts_short_nonfinal_page() -> None:
    client = _mock_jira_client()
    rows = [_make_raw_issue("1")]
    client.search_issues.return_value = {"issues": rows, "total": 2, "startAt": 0}
    assert (
        _gateway(client).search_issues(
            jql="project = TEST", start_at=0, max_results=50, require_complete_page=True
        )
        == rows
    )


@pytest.mark.parametrize(
    "credentials,expected_cloud",
    [
        ({"jira_user_email": "user@example.com", "jira_api_token": "t"}, True),
        ({"jira_api_token": "t"}, False),
    ],
    ids=["email-is-cloud", "token-only-is-server"],
)
def test_credential_selects_the_api_family(
    credentials: dict[str, Any], expected_cloud: bool
) -> None:
    assert is_cloud_credential(credentials) is expected_cloud
    assert is_cloud_gateway(_gateway(credentials=credentials)) is expected_cloud


@pytest.mark.parametrize(
    "error,expected",
    [
        (KeyError("cloudId"), JiraCloudIdError),
        (
            requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0),
            ValueError,
        ),
    ],
    ids=["no_cloud_id", "not_json"],
)
def test_scoped_api_url_keeps_a_non_json_answer_apart(
    monkeypatch: pytest.MonkeyPatch, error: Exception, expected: type[Exception]
) -> None:
    def fail(_url: str, _product: str, _session: requests.Session) -> str:
        raise error

    monkeypatch.setattr(source_operations, "scoped_url", fail)
    gateway = JiraSourceOperations(
        credentials_provider=OnyxStaticCredentialsProvider(
            None,
            DocumentSource.JIRA.value,
            {"jira_user_email": "user@example.com", "jira_api_token": "token"},
        ),
        connector_specific_config={
            "jira_base_url": "https://jira.example.com",
            "scoped_token": True,
        },
    )

    with pytest.raises(expected):
        gateway._api_url()


def test_bulk_fetch_logs_the_issues_it_did_not_return(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _mock_jira_client()
    resp = MagicMock()
    resp.json.return_value = {
        "issues": [_make_raw_issue("1")],
        "issueErrors": [{"id": "3", "errorMessage": "Issue does not exist"}],
    }
    client._session.post.return_value = resp

    with caplog.at_level(logging.WARNING):
        result = _gateway(client).bulk_fetch_issues(issue_ids=["1", "2", "3"])

    assert [issue["id"] for issue in result] == ["1"]
    assert "Issue does not exist" in caplog.text
    assert "skipped ids: ['2', '3']" in caplog.text
