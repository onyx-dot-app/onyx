"""The JSM gateway: the servicedeskapi REST calls and the composition of the
Jira gateway. The session is a mock, so every test asserts the URL, the auth,
the paging, and the error translation the connector relies on."""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.jira.models import JiraIssueIdPage
from onyx.connectors.jira.source_operations import JiraApiError, JiraTimeoutError
from onyx.connectors.jsm.models import JsmAttachmentPage, JsmCommentPage
from onyx.connectors.jsm.source_operations import (
    JsmApiError,
    JsmSourceOperations,
    JsmTimeoutError,
    JsmUnencryptedSiteError,
)

_SITE = "https://jsm.example.com"
_CLOUD_CREDENTIAL = {"jira_user_email": "bot@example.com", "jira_api_token": "tok"}
_DC_CREDENTIAL = {"jira_api_token": "pat"}


def _gateway(
    *,
    scoped_token: bool = False,
    credentials: dict[str, Any] | None = None,
    base_url: str = _SITE,
) -> JsmSourceOperations:
    return JsmSourceOperations(
        credentials_provider=OnyxStaticCredentialsProvider(
            None, DocumentSource.JSM.value, credentials or _CLOUD_CREDENTIAL
        ),
        connector_specific_config={
            "jsm_base_url": base_url,
            "scoped_token": scoped_token,
        },
    )


def _response(body: dict[str, Any]) -> MagicMock:
    response = MagicMock()
    response.json.return_value = body
    return response


def _session(*responses: MagicMock) -> MagicMock:
    session = MagicMock()
    session.get.side_effect = list(responses) or None
    return session


def _http_error(status: int, text: str = "forbidden") -> requests.HTTPError:
    response = MagicMock()
    response.status_code = status
    response.text = text
    response.url = f"{_SITE}/rest/servicedeskapi/servicedesk"
    request = MagicMock()
    request.method = "GET"
    return requests.HTTPError(f"HTTP {status}", response=response, request=request)


def _timeout() -> requests.Timeout:
    request = MagicMock()
    request.method = "GET"
    request.url = f"{_SITE}/rest/servicedeskapi/servicedesk"
    return requests.Timeout("timed out", request=request)


# --- servicedeskapi listing operations -------------------------------------


def test_list_service_desks_reads_one_page() -> None:
    gateway = _gateway()
    session = _session(
        _response(
            {
                "values": [{"id": "1", "projectKey": "IT"}],
                "isLastPage": True,
            }
        )
    )

    with patch.object(gateway, "_session", return_value=session):
        page = gateway.list_service_desks()

    assert page.desks == [{"id": "1", "projectKey": "IT"}]
    assert page.is_last_page is True
    url = session.get.call_args.args[0]
    assert url == f"{_SITE}/rest/servicedeskapi/servicedesk"
    assert session.get.call_args.kwargs["params"] == {"start": 0, "limit": 100}


def test_list_service_desks_drops_non_dict_values() -> None:
    gateway = _gateway()
    session = _session(_response({"values": [{"id": "1"}, "junk"], "isLastPage": True}))

    with patch.object(gateway, "_session", return_value=session):
        page = gateway.list_service_desks()

    assert page.desks == [{"id": "1"}]


def test_list_service_desk_project_keys_pages_and_dedupes() -> None:
    """The offset advances by the page's item count, and a key behind two
    desks appears once."""
    gateway = _gateway()
    session = _session(
        _response(
            {
                "values": [{"id": "1", "projectKey": "IT"}, {"id": "2"}],
                "isLastPage": False,
            }
        ),
        _response(
            {
                "values": [
                    {"id": "3", "projectKey": "IT"},
                    {"id": "4", "projectKey": "HR"},
                ],
                "isLastPage": True,
            }
        ),
    )

    with patch.object(gateway, "_session", return_value=session):
        keys = gateway.list_service_desk_project_keys()

    assert keys == ["IT", "HR"]
    assert [call.kwargs["params"]["start"] for call in session.get.call_args_list] == [
        0,
        2,
    ]


def test_list_request_comments_reads_one_page() -> None:
    gateway = _gateway()
    session = _session(
        _response({"values": [{"id": "1", "body": "c"}], "isLastPage": False})
    )

    with patch.object(gateway, "_session", return_value=session):
        page = gateway.list_request_comments(request_key="IT-1")

    assert page == JsmCommentPage(
        comments=[{"id": "1", "body": "c"}], is_last_page=False
    )
    assert (
        session.get.call_args.args[0]
        == f"{_SITE}/rest/servicedeskapi/request/IT-1/comment"
    )
    assert session.get.call_args.kwargs["params"] == {"start": 0, "limit": 50}


def test_list_request_attachments_reads_one_page() -> None:
    gateway = _gateway()
    session = _session(
        _response({"values": [{"id": "1", "filename": "a.png"}], "isLastPage": True})
    )

    with patch.object(gateway, "_session", return_value=session):
        page = gateway.list_request_attachments(request_key="IT-1")

    assert page == JsmAttachmentPage(
        attachments=[{"id": "1", "filename": "a.png"}], is_last_page=True
    )
    assert (
        session.get.call_args.args[0]
        == f"{_SITE}/rest/servicedeskapi/request/IT-1/attachment"
    )


def test_list_request_types_pages() -> None:
    gateway = _gateway()
    session = _session(
        _response({"values": [{"id": "1"}], "isLastPage": False}),
        _response({"values": [{"id": "2"}], "isLastPage": True}),
    )

    with patch.object(gateway, "_session", return_value=session):
        types = gateway.list_request_types(service_desk_id="9")

    assert types == [{"id": "1"}, {"id": "2"}]
    assert [call.kwargs["params"]["start"] for call in session.get.call_args_list] == [
        0,
        1,
    ]


# --- auth, timeouts, and the URL --------------------------------------------


def test_cloud_credential_uses_basic_auth() -> None:
    gateway = _gateway()
    session = _session(_response({"values": [], "isLastPage": True}))

    with patch.object(gateway, "_session", return_value=session):
        gateway.list_service_desks()

    kwargs = session.get.call_args.kwargs
    assert kwargs["auth"] == ("bot@example.com", "tok")
    assert "headers" not in kwargs
    assert kwargs["timeout"] == (10, 60)


def test_data_center_credential_uses_a_bearer_token() -> None:
    gateway = _gateway(credentials=_DC_CREDENTIAL)
    session = _session(_response({"values": [], "isLastPage": True}))

    with patch.object(gateway, "_session", return_value=session):
        gateway.list_service_desks()

    kwargs = session.get.call_args.kwargs
    assert kwargs["headers"] == {"Authorization": "Bearer pat"}
    assert "auth" not in kwargs


def test_fast_request_holds_only_a_connect_and_read_timeout() -> None:
    gateway = _gateway()
    session = _session(_response({"values": [], "isLastPage": True}))

    with patch.object(gateway, "_session", return_value=session):
        gateway.list_service_desks(fast=True)

    assert session.get.call_args.kwargs["timeout"] == 10


def test_scoped_token_goes_through_api_atlassian_com() -> None:
    gateway = _gateway(scoped_token=True)
    session = _session(_response({"values": [], "isLastPage": True}))

    with (
        patch(
            "onyx.connectors.jsm.source_operations.scoped_url",
            return_value="https://api.atlassian.com/ex/jira/cloud1",
        ) as scoped,
        patch.object(gateway, "_session", return_value=session),
    ):
        gateway.list_service_desks()

    scoped.assert_called_once()
    assert scoped.call_args.args[0] == _SITE
    assert session.get.call_args.args[0] == (
        "https://api.atlassian.com/ex/jira/cloud1/rest/servicedeskapi/servicedesk"
    )


# --- error translation -------------------------------------------------------


def test_http_error_becomes_a_jsm_api_error() -> None:
    gateway = _gateway()
    session = _session()
    session.get.side_effect = _http_error(403, "not allowed")

    with (
        patch.object(gateway, "_session", return_value=session),
        pytest.raises(JsmApiError) as excinfo,
    ):
        gateway.list_service_desks()

    error = excinfo.value
    assert error.status_code == 403
    assert error.body == "not allowed"
    assert error.method == "GET"


def test_fast_timeout_becomes_a_jsm_timeout_error() -> None:
    gateway = _gateway()
    session = _session()
    session.get.side_effect = _timeout()

    with (
        patch.object(gateway, "_session", return_value=session),
        pytest.raises(JsmTimeoutError),
    ):
        gateway.list_service_desks(fast=True)


def test_slow_timeout_propagates() -> None:
    """Only the ``fast=True`` client translates timeouts; an indexing request
    keeps the SDK-style behavior of raising."""
    gateway = _gateway()
    session = _session()
    session.get.side_effect = _timeout()

    with (
        patch.object(gateway, "_session", return_value=session),
        pytest.raises(requests.Timeout),
    ):
        gateway.list_service_desks()


# --- the composed Jira gateway -----------------------------------------------


def _fake_jira_gateway(*, is_cloud: bool) -> MagicMock:
    fake = MagicMock()
    fake._is_cloud.return_value = is_cloud
    fake.search_issue_ids.return_value = JiraIssueIdPage(
        issue_ids=["1"], next_page_token=None
    )
    fake.bulk_fetch_issues.return_value = [
        {"id": "1", "key": "IT-1", "fields": {"summary": "s"}}
    ]
    fake.search_issues.return_value = [
        {"id": "1", "key": "IT-1", "fields": {"summary": "s"}}
    ]
    fake.get_project.return_value = {"key": "IT", "name": "IT Help"}
    fake.list_projects.return_value = [{"key": "IT"}]
    return fake


@pytest.mark.parametrize("is_cloud", [True, False], ids=["cloud", "server"])
def test_jira_operations_delegate_to_the_composed_gateway(
    is_cloud: bool,
) -> None:
    gateway = _gateway()
    fake = _fake_jira_gateway(is_cloud=is_cloud)
    gateway._cached_jira = fake

    assert gateway.is_cloud() is is_cloud
    gateway.search_issue_ids(jql="project = IT", max_results=5)
    fake.search_issue_ids.assert_called_once_with(
        jql="project = IT", next_page_token=None, max_results=5, fast=False
    )
    gateway.bulk_fetch_issues(issue_ids=["1"])
    fake.bulk_fetch_issues.assert_called_once_with(
        issue_ids=["1"], fields=None, fast=False
    )
    gateway.search_issues(jql="project = IT", start_at=0, max_results=2)
    fake.search_issues.assert_called_once_with(
        jql="project = IT", start_at=0, max_results=2, fields=None, fast=False
    )
    assert gateway.get_project(project_key="IT") == {"key": "IT", "name": "IT Help"}
    assert gateway.list_projects() == [{"key": "IT"}]


@pytest.mark.parametrize("is_cloud", [True, False], ids=["cloud", "server"])
def test_sample_issue_reads_through_the_credential_api_family(
    is_cloud: bool,
) -> None:
    gateway = _gateway()
    fake = _fake_jira_gateway(is_cloud=is_cloud)
    gateway._cached_jira = fake

    sample = gateway.sample_issue(jql="project = IT")

    assert sample.issue == {"id": "1", "key": "IT-1", "fields": {"summary": "s"}}
    if is_cloud:
        fake.search_issue_ids.assert_called_once()
        fake.bulk_fetch_issues.assert_called_once_with(
            issue_ids=["1"], fields=None, fast=False
        )
    else:
        fake.search_issues.assert_called_once_with(
            jql="project = IT", start_at=0, max_results=1, fields=None, fast=False
        )


def test_sample_issue_is_none_when_nothing_matches() -> None:
    gateway = _gateway()
    fake = _fake_jira_gateway(is_cloud=True)
    fake.search_issue_ids.return_value = JiraIssueIdPage(
        issue_ids=[], next_page_token=None
    )
    gateway._cached_jira = fake

    sample = gateway.sample_issue(jql="project = IT")

    assert sample.issue is None
    assert sample.issue_ids == []
    fake.bulk_fetch_issues.assert_not_called()


def test_jira_operations_translates_the_site_field() -> None:
    """The JSM credential binds its site under jsm_base_url; the Jira gateway
    binds it under jira_base_url. The composition translates at the seam."""
    gateway = _gateway(scoped_token=True)

    jira = gateway._jira_operations()

    assert jira.connector_specific_config == {
        "jira_base_url": _SITE,
        "scoped_token": True,
    }


def test_build_lock_stays_callable_after_the_first_build() -> None:
    """The lock lives in the instance dict, so its key must differ from the
    method name or the stored lock shadows the method."""
    gateway = _gateway()

    first = gateway._build_lock()
    second = gateway._build_lock()

    assert first is second


# --- the HTTPS gate ----------------------------------------------------------


def test_a_http_site_stops_before_the_request_is_sent() -> None:
    """A non-HTTPS site would send the credential in the clear: the request
    stops before it attaches the auth."""
    gateway = _gateway(base_url="http://jsm.example.com")
    session = _session()

    with (
        patch.object(gateway, "_session", return_value=session),
        pytest.raises(JsmUnencryptedSiteError) as excinfo,
    ):
        gateway.list_service_desks()

    assert "not HTTPS" in str(excinfo.value)
    session.get.assert_not_called()


def test_a_delegated_operation_refuses_a_http_site() -> None:
    """The Jira-delegating operations check the site before the composed
    gateway builds a client that carries the credential."""
    gateway = _gateway(base_url="http://jsm.example.com")
    fake = _fake_jira_gateway(is_cloud=True)
    gateway._cached_jira = fake

    with pytest.raises(JsmUnencryptedSiteError):
        gateway.search_issue_ids(jql="project = IT")

    fake.search_issue_ids.assert_not_called()


# --- the delegated Jira errors --------------------------------------------------


def test_a_delegated_jira_error_becomes_its_jsm_twin() -> None:
    """The JSM connector catches JsmApiError, not JiraApiError: the
    delegation keeps the status, method, URL, and body."""
    gateway = _gateway()
    fake = _fake_jira_gateway(is_cloud=True)
    fake.search_issue_ids.side_effect = JiraApiError(
        "boom",
        status_code=403,
        method="POST",
        url="https://api.atlassian.com/ex/jira/cloud1/rest/api/3/search/jql",
        body='{"errorMessages":["forbidden"]}',
    )
    gateway._cached_jira = fake

    with pytest.raises(JsmApiError) as excinfo:
        gateway.search_issue_ids(jql="project = IT")

    error = excinfo.value
    assert not isinstance(error, JiraApiError)
    assert error.status_code == 403
    assert error.method == "POST"
    assert error.url == "https://api.atlassian.com/ex/jira/cloud1/rest/api/3/search/jql"
    assert error.body == '{"errorMessages":["forbidden"]}'


def test_a_delegated_jira_timeout_keeps_its_subtype() -> None:
    gateway = _gateway()
    fake = _fake_jira_gateway(is_cloud=True)
    fake.bulk_fetch_issues.side_effect = JiraTimeoutError(
        "slow", status_code=None, method="GET"
    )
    gateway._cached_jira = fake

    with pytest.raises(JsmTimeoutError) as excinfo:
        gateway.bulk_fetch_issues(issue_ids=["1"])

    assert excinfo.value.status_code is None


def test_sample_issue_carries_the_delegated_error_translation() -> None:
    """sample_issue delegates through the other operations, so its errors
    are already JSM types when it returns."""
    gateway = _gateway()
    fake = _fake_jira_gateway(is_cloud=True)
    fake.search_issue_ids.side_effect = JiraApiError(
        "boom", status_code=429, method="POST"
    )
    gateway._cached_jira = fake

    with pytest.raises(JsmApiError) as excinfo:
        gateway.sample_issue(jql="project = IT")

    assert excinfo.value.status_code == 429
