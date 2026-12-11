"""Unit tests for the Jira Service Management connector.

The HTTP layer is mocked: a MagicMock requests session stands in for the
guarded session from connector_http_session, session.request serves the
JSM and Jira API calls, and session.get serves the _edge/tenant_info
call that a scoped token makes to resolve the api.atlassian.com gateway.
"""

import re
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)
from onyx.connectors.models import ConnectorMissingCredentialError, Document
from onyx.utils.logger import setup_logger

logger = setup_logger(__name__)

BASE_URL = "https://sm.example.atlassian.net"
TENANT_INFO_URL = BASE_URL + "/_edge/tenant_info"
GATEWAY_URL = "https://api.atlassian.com/ex/jira/cloud123"
PROJECT_KEY = "SMA"
CLOUD_CREDENTIALS = {
    "jira_user_email": "bot@example.com",
    "jira_api_token": "cloud-token",
}
TOKEN_CREDENTIALS = {"jira_api_token": "server-token"}


def _json_response(status: int, payload: Any) -> MagicMock:
    response = MagicMock(spec=requests.Response)
    response.status_code = status
    if status >= 400:
        response.text = str(payload)
        response.raise_for_status.side_effect = requests.HTTPError(
            response=response,
        )
    else:
        response.raise_for_status.return_value = None
        response.json.return_value = payload
    return response


def _issue(
    key: str,
    summary: str = "Onboard customer",
    description: str | None = None,
    reporter: dict[str, Any] | None = None,
    assignee: dict[str, Any] | None = None,
    comments: list[dict[str, Any]] | None = None,
    comment_total: int | None = None,
) -> dict[str, Any]:
    if description is None:
        description = "Description of " + summary
    issue: dict[str, Any] = {
        "key": key,
        "self": f"{BASE_URL}/rest/api/3/issue/{key}",
        "fields": {
            "summary": summary,
            "description": description,
            "reporter": reporter
            or {
                "displayName": "Jane Doe",
                "emailAddress": "jane@example.com",
            },
            "assignee": assignee
            or {
                "displayName": "Bob Builder",
                "emailAddress": "bob@example.com",
            },
            "status": {"name": "In Progress"},
            "priority": {"name": "High"},
            "resolution": None,
            "requestTypeId": 1234,
            "created": "2026-01-02T10:00:00.000+0000",
            "updated": "2026-02-03T11:00:00.000+0000",
        },
    }
    if comments is not None:
        comment: dict[str, Any] = {"comments": comments}
        if comment_total is not None:
            comment["total"] = comment_total
        issue["fields"]["comment"] = comment
    return issue


def _make_connector(
    session: MagicMock,
    credentials: dict[str, str],
    **config: Any,
) -> JiraServiceManagementConnector:
    connector = JiraServiceManagementConnector(
        jira_base_url=BASE_URL,
        project_key=PROJECT_KEY,
        **config,
    )
    connector.load_credentials(dict(credentials))
    connector.session = session
    return connector


def _load_all(connector: JiraServiceManagementConnector) -> list[Document]:
    return [
        doc
        for batch in connector.load_from_state()
        for doc in batch
        if isinstance(doc, Document)
    ]


def _api_calls(session: MagicMock) -> list[tuple[str, str, Any]]:
    return [
        (call.args[0], call.args[1], call.kwargs.get("params"))
        for call in session.request.call_args_list
    ]


def _assert_docs_shape(docs: list[Document]) -> None:
    assert all(isinstance(doc, Document) for doc in docs)
    for doc in docs:
        assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
        assert doc.id.startswith(BASE_URL)
        assert doc.semantic_identifier
        assert doc.title is not None
        assert len(doc.sections) == 1
        assert doc.sections[0].text is not None
        assert doc.metadata


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_loads_request_documents(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_request(method: str, url: str, **_kwargs: Any) -> MagicMock:
        if re.search(r"/rest/servicemanager/3.0/project/SMA/request$", url):
            return _json_response(
                200,
                {
                    "issues": [
                        {"key": "SMA-1"},
                        {"key": "SMA-2"},
                        {"key": "SMA-3"},
                    ],
                    "total": 3,
                    "startAt": 0,
                    "maxResults": 50,
                },
            )
        match = re.match(r".*/rest/api/3/issue/(SMA-\d+)$", url)
        if match:
            return _json_response(200, _issue(match.group(1)))
        raise AssertionError(f"unexpected request {method} {url}")

    session.request.side_effect = fake_request
    connector = _make_connector(session, CLOUD_CREDENTIALS)

    docs = _load_all(connector)

    assert [doc.id for doc in docs] == [
        f"{BASE_URL}/browse/SMA-1",
        f"{BASE_URL}/browse/SMA-2",
        f"{BASE_URL}/browse/SMA-3",
    ]
    assert [doc.semantic_identifier for doc in docs] == [
        "SMA-1: Onboard customer",
        "SMA-2: Onboard customer",
        "SMA-3: Onboard customer",
    ]
    _assert_docs_shape(docs)
    calls = _api_calls(session)
    assert ("GET", f"{BASE_URL}/rest/api/3/issue/SMA-1", None) in calls
    # Cloud credentials use basic auth on the site URL, never the gateway.
    assert session.get.call_count == 0


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_comment_blacklist(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_request(_method: str, url: str, **_kwargs: Any) -> MagicMock:
        if re.search(r"/rest/servicemanager/3.0/project/SMA/request$", url):
            return _json_response(
                200,
                {
                    "issues": [{"key": "SMA-1"}],
                    "total": 1,
                    "startAt": 0,
                    "maxResults": 50,
                },
            )
        assert re.match(r".*/rest/api/3/issue/SMA-1$", url)
        return _json_response(
            200,
            _issue(
                "SMA-1",
                comments=[
                    {
                        "id": "1",
                        "body": "Visible comment",
                        "author": {"emailAddress": "jane@example.com"},
                    },
                    {
                        "id": "2",
                        "body": "Bot noise",
                        "author": {"emailAddress": "spam@bots.example"},
                    },
                ],
            ),
        )

    session.request.side_effect = fake_request
    connector = _make_connector(
        session,
        CLOUD_CREDENTIALS,
        comment_email_blacklist=["spam@bots.example"],
    )

    docs = _load_all(connector)

    assert len(docs) == 1
    text = docs[0].sections[0].text
    assert text is not None
    assert "Visible comment" in text
    assert "Bot noise" not in text


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_empty_project(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_request(_method: str, _url: str, **_kwargs: Any) -> MagicMock:
        return _json_response(
            200,
            {
                "issues": [],
                "total": 0,
                "startAt": 0,
                "maxResults": 50,
            },
        )

    session.request.side_effect = fake_request
    connector = _make_connector(session, CLOUD_CREDENTIALS)

    assert _load_all(connector) == []
    assert session.request.call_count == 1


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_scoped_token_uses_atlassian_gateway(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_get(url: str, **_kwargs: Any) -> MagicMock:
        assert url == TENANT_INFO_URL
        return _json_response(200, {"cloudId": "cloud123"})

    def fake_request(_method: str, url: str, **_kwargs: Any) -> MagicMock:
        if re.search(r"/rest/servicemanager/3.0/project/SMA/request$", url):
            assert url.startswith(GATEWAY_URL)
            return _json_response(
                200,
                {
                    "issues": [{"key": "SMA-1"}],
                    "total": 1,
                    "startAt": 0,
                    "maxResults": 50,
                },
            )
        assert re.match(r".*/rest/api/3/issue/SMA-1$", url)
        assert url.startswith(GATEWAY_URL)
        return _json_response(200, _issue("SMA-1"))

    session.get.side_effect = fake_get
    session.request.side_effect = fake_request
    connector = _make_connector(
        session,
        TOKEN_CREDENTIALS,
        scoped_token=True,
    )

    docs = _load_all(connector)

    assert len(docs) == 1
    # The document identity keeps the site URL even though the API call
    # went through the gateway.
    assert docs[0].id == f"{BASE_URL}/browse/SMA-1"
    _assert_docs_shape(docs)
    assert session.get.call_count == 1
    call = session.request.call_args_list[0]
    assert call.kwargs.get("auth") is None
    headers = call.kwargs.get("headers") or {}
    assert headers.get("Authorization") == "Bearer server-token"


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_scoped_token_without_cloud_id(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_get(_url: str, **_kwargs: Any) -> MagicMock:
        return _json_response(200, {})

    session.get.side_effect = fake_get

    connector = _make_connector(
        session,
        TOKEN_CREDENTIALS,
        scoped_token=True,
    )

    with pytest.raises(ConnectorValidationError, match="cloud id"):
        _load_all(connector)


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_scoped_token_gateway_error_maps_401(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_get(_url: str, **_kwargs: Any) -> MagicMock:
        return _json_response(401, "unauthorized")

    session.get.side_effect = fake_get

    connector = _make_connector(
        session,
        TOKEN_CREDENTIALS,
        scoped_token=True,
    )

    with pytest.raises(CredentialExpiredError):
        _load_all(connector)


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_embedded_comment_total_backfill(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_request(method: str, url: str, **kwargs: Any) -> MagicMock:
        if re.search(r"/rest/servicemanager/3.0/project/SMA/request$", url):
            return _json_response(
                200,
                {
                    "issues": [{"key": "SMA-1"}],
                    "total": 1,
                    "startAt": 0,
                    "maxResults": 50,
                },
            )
        if re.search(r"/rest/api/3/issue/SMA-1/comment$", url):
            params = kwargs.get("params") or {}
            if params.get("startAt") == 0:
                return _json_response(
                    200,
                    {
                        "comments": [
                            {
                                "id": "1",
                                "body": "First comment",
                                "author": {"emailAddress": "jane@example.com"},
                            },
                            {
                                "id": "2",
                                "body": "Second comment",
                                "author": {"emailAddress": "bob@example.com"},
                            },
                        ],
                        "total": 2,
                    },
                )
            return _json_response(200, {"comments": [], "total": 2})
        if re.match(r".*/rest/api/3/issue/SMA-1$", url):
            # The issue detail embeds only one of the two comments.
            return _json_response(
                200,
                _issue(
                    "SMA-1",
                    comments=[
                        {
                            "id": "1",
                            "body": "First comment",
                            "author": {"emailAddress": "jane@example.com"},
                        },
                    ],
                    comment_total=2,
                ),
            )
        raise AssertionError(f"unexpected request {method} {url}")

    session.request.side_effect = fake_request
    connector = _make_connector(session, CLOUD_CREDENTIALS)

    docs = _load_all(connector)

    text = docs[0].sections[0].text
    assert text is not None
    assert "First comment" in text
    assert "Second comment" in text


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_comment_backfill_404_falls_back_to_embedded(
    cloud_site_url: MagicMock,
) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_request(_method: str, url: str, **_kwargs: Any) -> MagicMock:
        if re.search(r"/rest/servicemanager/3.0/project/SMA/request$", url):
            return _json_response(
                200,
                {
                    "issues": [{"key": "SMA-1"}],
                    "total": 1,
                    "startAt": 0,
                    "maxResults": 50,
                },
            )
        if re.search(r"/rest/api/3/issue/SMA-1/comment$", url):
            # The request was deleted between the detail fetch and the
            # backfill; the detail embedded one of two comments.
            return _json_response(404, "issue not found")
        if re.match(r".*/rest/api/3/issue/SMA-1$", url):
            return _json_response(
                200,
                _issue(
                    "SMA-1",
                    comments=[
                        {
                            "id": "1",
                            "body": "First comment",
                            "author": {"emailAddress": "jane@example.com"},
                        },
                    ],
                    comment_total=2,
                ),
            )
        raise AssertionError(f"unexpected request {_method} {url}")

    session.request.side_effect = fake_request
    connector = _make_connector(session, CLOUD_CREDENTIALS)

    docs = _load_all(connector)

    text = docs[0].sections[0].text
    assert text is not None
    assert "First comment" in text


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_missing_credentials(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    connector = JiraServiceManagementConnector(
        jira_base_url=BASE_URL, project_key=PROJECT_KEY
    )
    with pytest.raises(ConnectorMissingCredentialError):
        connector.load_credentials({})
    with pytest.raises(ConnectorMissingCredentialError):
        connector.validate_connector_settings()


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_401_maps_to_expired_credentials(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_request(_method: str, _url: str, **_kwargs: Any) -> MagicMock:
        return _json_response(401, "unauthorized")

    session.request.side_effect = fake_request

    connector = _make_connector(session, CLOUD_CREDENTIALS)

    with pytest.raises(CredentialExpiredError):
        _load_all(connector)


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_validate_403_maps_to_permissions(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_request(_method: str, _url: str, **_kwargs: Any) -> MagicMock:
        return _json_response(403, "forbidden")

    session.request.side_effect = fake_request

    connector = _make_connector(session, CLOUD_CREDENTIALS)

    with pytest.raises(InsufficientPermissionsError):
        connector.validate_connector_settings()


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_validate_404_maps_to_validation(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_request(_method: str, _url: str, **_kwargs: Any) -> MagicMock:
        return _json_response(404, "not found")

    session.request.side_effect = fake_request

    connector = _make_connector(session, CLOUD_CREDENTIALS)

    with pytest.raises(ConnectorValidationError, match="was not found"):
        connector.validate_connector_settings()


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_server_token_uses_bearer_and_v2(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_request(_method: str, url: str, **_kwargs: Any) -> MagicMock:
        assert url.startswith(BASE_URL)
        if re.search(r"/rest/servicemanager/1.0/project/SMA/request$", url):
            return _json_response(
                200,
                {
                    "issues": [{"key": "SMA-1"}],
                    "total": 1,
                    "startAt": 0,
                    "maxResults": 50,
                },
            )
        assert re.match(r".*/rest/api/2/issue/SMA-1$", url)
        return _json_response(200, _issue("SMA-1"))

    session.request.side_effect = fake_request
    connector = _make_connector(session, TOKEN_CREDENTIALS)

    docs = _load_all(connector)

    assert len(docs) == 1
    _assert_docs_shape(docs)
    assert session.get.call_count == 0
    call = session.request.call_args_list[0]
    assert call.kwargs.get("auth") is None
    headers = call.kwargs.get("headers") or {}
    assert headers.get("Authorization") == "Bearer server-token"


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_mid_run_404_is_skipped(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)

    def fake_request(_method: str, url: str, **_kwargs: Any) -> MagicMock:
        if re.search(r"/rest/servicemanager/3.0/project/SMA/request$", url):
            return _json_response(
                200,
                {
                    "issues": [{"key": "SMA-1"}, {"key": "SMA-2"}],
                    "total": 2,
                    "startAt": 0,
                    "maxResults": 50,
                },
            )
        if url.endswith("/rest/api/3/issue/SMA-1"):
            return _json_response(404, "not found")
        assert url.endswith("/rest/api/3/issue/SMA-2")
        return _json_response(200, _issue("SMA-2", summary="Still there"))

    session.request.side_effect = fake_request
    connector = _make_connector(session, CLOUD_CREDENTIALS)

    docs = _load_all(connector)

    assert [doc.semantic_identifier for doc in docs] == [
        "SMA-2: Still there",
    ]


@patch("onyx.connectors.jira_service_management.connector.validate_connector_url")
def test_request_listing_paginates(cloud_site_url: MagicMock) -> None:
    cloud_site_url.return_value = None
    session = MagicMock(spec=requests.Session)
    pages = {
        0: {
            "issues": [{"key": f"SMA-{i}"} for i in range(1, 51)],
            "total": 52,
            "startAt": 0,
            "maxResults": 50,
        },
        50: {
            "issues": [{"key": "SMA-51"}, {"key": "SMA-52"}],
            "total": 52,
            "startAt": 50,
            "maxResults": 50,
        },
    }
    list_calls = 0

    def fake_request(method: str, url: str, **kwargs: Any) -> MagicMock:
        nonlocal list_calls
        if re.search(r"/rest/servicemanager/3.0/project/SMA/request$", url):
            params = kwargs.get("params") or {}
            list_calls += 1
            assert params == {
                "startAt": 0 if list_calls == 1 else 50,
                "maxResults": 50,
            }
            return _json_response(200, pages[params["startAt"]])
        match = re.match(r".*/rest/api/3/issue/(SMA-\d+)$", url)
        if match:
            return _json_response(200, _issue(match.group(1)))
        raise AssertionError(f"unexpected request {method} {url}")

    session.request.side_effect = fake_request
    connector = _make_connector(session, CLOUD_CREDENTIALS)

    docs = _load_all(connector)

    assert len(docs) == 52
    assert list_calls == 2
