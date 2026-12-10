"""Unit tests for the Jira Service Management connector (HTTP mocked)."""

from __future__ import annotations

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

BASE_URL = "https://danswerai.atlassian.net"
PROJECT_KEY = "SMA"

CLOUD_CREDENTIALS = {
    "jira_user_email": "user@example.com",
    "jira_api_token": "token123",
}
SERVER_CREDENTIALS = {"jira_api_token": "token123"}


@pytest.fixture(autouse=True)
def _patch_validate_site_url(monkeypatch):
    monkeypatch.setattr(
        "onyx.connectors.jira_service_management.connector.validate_connector_url",
        lambda _url: None,
    )


def _json_response(status_code: int, payload) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.text = str(payload)
    resp.json.return_value = payload
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(response=resp)
    else:
        resp.raise_for_status.return_value = None
    return resp


def _issue(key: str, summary: str, adf: bool = True) -> dict:
    description = (
        {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": "Fix the printer"}],
                }
            ],
        }
        if adf
        else "Fix the printer"
    )
    return {
        "key": key,
        "fields": {
            "summary": summary,
            "description": description,
            "created": "2024-05-01T10:00:00.000+0000",
            "updated": "2024-05-02T11:30:00.000+0000",
            "status": {"name": "In Progress"},
            "priority": {"name": "High"},
            "resolution": None,
            "requestTypeId": 10001,
            "reporter": {
                "displayName": "Jane Doe",
                "emailAddress": "jane@example.com",
            },
            "assignee": {
                "displayName": "Bob Stone",
                "emailAddress": "bob@example.com",
            },
            "comment": {
                "comments": [
                    {
                        "author": {"emailAddress": "jane@example.com"},
                        "body": "anyone have a spare toner?"
                        if not adf
                        else {
                            "type": "doc",
                            "content": [
                                {
                                    "type": "text",
                                    "text": "anyone have a spare toner?",
                                }
                            ],
                        },
                    },
                    {
                        "author": {"emailAddress": "spam@example.com"},
                        "body": "spam comment",
                    },
                ],
            },
        },
    }


def _make_connector(
    credentials: dict = CLOUD_CREDENTIALS,
    comment_email_blacklist: list[str] | None = None,
    **kwargs,
) -> JiraServiceManagementConnector:
    connector = JiraServiceManagementConnector(
        jira_base_url=BASE_URL,
        project_key=PROJECT_KEY,
        comment_email_blacklist=comment_email_blacklist,
        **kwargs,
    )
    connector.load_credentials(credentials)
    return connector


def _load_all(connector) -> list[Document]:
    return [doc for batch in connector.load_from_state() for doc in batch]


def test_load_success_cloud_uses_basic_auth_and_v3_endpoints():
    connector = _make_connector()
    issues = [_issue("SMA-1", "Printer on fire"), _issue("SMA-2", "Slow wifi")]

    def fake_request(_method, url, **_kwargs):
        if url.startswith(f"{BASE_URL}/rest/servicemanager/3.0/project/SMA/request"):
            return _json_response(
                200, {"issues": [{"key": i["key"]} for i in issues], "total": 2}
            )
        if url.startswith(f"{BASE_URL}/rest/jira/3/issue/"):
            key = url.rsplit("/", 1)[1]
            return _json_response(200, next(i for i in issues if i["key"] == key))
        raise AssertionError(f"unexpected url: {url}")

    with patch("requests.request", side_effect=fake_request) as mocked:
        docs = _load_all(connector)

    assert len(docs) == 2
    doc = docs[0]
    assert isinstance(doc, Document)
    assert doc.id == f"{BASE_URL}/browse/SMA-1"
    assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert doc.semantic_identifier == "SMA-1: Printer on fire"
    assert doc.title == "SMA-1 Printer on fire"
    text = doc.sections[0].text
    assert text is not None
    assert "Fix the printer" in text
    assert "Comment: anyone have a spare toner?" in text
    assert doc.metadata["status"] == "In Progress"
    assert doc.metadata["priority"] == "High"
    assert doc.metadata["request_type_id"] == "10001"
    assert doc.metadata["reporter_email"] == "jane@example.com"
    assert doc.doc_created_at is not None
    assert doc.doc_updated_at is not None
    assert doc.primary_owners is not None
    assert {p.email for p in doc.primary_owners} == {
        "jane@example.com",
        "bob@example.com",
    }
    # two listed requests, one detail fetch each
    assert mocked.call_count == 3
    # Cloud classic credentials use Basic auth (no bearer header).
    assert mocked.call_args.kwargs["auth"] == ("user@example.com", "token123")


def test_comment_blacklist_drops_comment():
    connector = _make_connector(comment_email_blacklist=["SPAM@example.com"])
    issue = _issue("SMA-1", "Printer")

    def fake_request(_method, url, **_kwargs):
        if url.endswith("/request"):
            return _json_response(200, {"issues": [{"key": "SMA-1"}], "total": 1})
        return _json_response(200, issue)

    with patch("requests.request", side_effect=fake_request):
        docs = _load_all(connector)

    text = docs[0].sections[0].text
    assert text is not None
    assert "anyone have a spare toner?" in text
    assert "spam comment" not in text


def test_load_empty_project_yields_nothing():
    connector = _make_connector()
    with patch(
        "requests.request",
        return_value=_json_response(200, {"issues": [], "total": 0}),
    ) as mocked:
        docs = _load_all(connector)
    assert docs == []
    assert mocked.call_count == 1


def test_load_without_credentials_raises():
    connector = JiraServiceManagementConnector(
        jira_base_url=BASE_URL, project_key=PROJECT_KEY
    )
    with pytest.raises(ConnectorMissingCredentialError):
        _load_all(connector)
    with pytest.raises(ConnectorMissingCredentialError):
        connector.validate_connector_settings()


def test_401_raises_expired_credentials():
    connector = _make_connector()
    with patch(
        "requests.request",
        return_value=_json_response(401, {"errorMessages": ["bad token"]}),
    ):
        with pytest.raises(CredentialExpiredError):
            _load_all(connector)


def test_403_validate_raises_insufficient_permissions():
    connector = _make_connector()
    with patch(
        "requests.request",
        return_value=_json_response(403, {"errorMessages": ["no access"]}),
    ):
        with pytest.raises(InsufficientPermissionsError):
            connector.validate_connector_settings()


def test_404_project_validate_raises_validation_error():
    connector = _make_connector()
    with patch(
        "requests.request",
        return_value=_json_response(404, {"errorMessages": ["no project"]}),
    ):
        with pytest.raises(ConnectorValidationError, match=PROJECT_KEY):
            connector.validate_connector_settings()


def test_server_token_uses_bearer_auth_and_v2_endpoints():
    connector = _make_connector(credentials=SERVER_CREDENTIALS)
    issue = _issue("SMA-1", "Printer", adf=False)

    def fake_request(_method, url, **_kwargs):
        if url.startswith(f"{BASE_URL}/rest/servicemanager/1.0/project/SMA/request"):
            return _json_response(200, {"issues": [{"key": "SMA-1"}], "total": 1})
        if url.startswith(f"{BASE_URL}/rest/jira/2/issue/"):
            return _json_response(200, issue)
        raise AssertionError(f"unexpected url: {url}")

    with patch("requests.request", side_effect=fake_request) as mocked:
        docs = _load_all(connector)

    assert len(docs) == 1
    text = docs[0].sections[0].text
    assert text is not None
    assert "Fix the printer" in text
    assert mocked.call_args_list[0].kwargs["headers"] == {
        "Authorization": "Bearer token123"
    }
    assert mocked.call_args_list[0].kwargs["auth"] is None


def test_request_deleted_mid_run_is_skipped():
    connector = _make_connector()
    live = _issue("SMA-1", "Printer")

    def fake_request(_method, url, **_kwargs):
        if url.endswith("/request"):
            return _json_response(
                200,
                {"issues": [{"key": "SMA-1"}, {"key": "SMA-2"}], "total": 2},
            )
        key = url.rsplit("/", 1)[1]
        if key == "SMA-2":
            return _json_response(404, {"errorMessages": ["gone"]})
        return _json_response(200, live)

    with patch("requests.request", side_effect=fake_request):
        docs = _load_all(connector)

    assert [d.id for d in docs] == [f"{BASE_URL}/browse/SMA-1"]


def test_pagination_walks_all_pages():
    connector = _make_connector()
    page1_keys = [f"SMA-{i}" for i in range(1, 51)]
    page2_keys = [f"SMA-{i}" for i in range(51, 53)]
    all_issues = [_issue(k, k) for k in page1_keys + page2_keys]
    list_calls = {"n": 0}

    def fake_request(_method, url, **_kwargs):
        if url.endswith("/request"):
            list_calls["n"] += 1
            params = _kwargs.get("params") or {}
            if params.get("startAt", 0) == 0:
                return _json_response(
                    200,
                    {
                        "issues": [{"key": k} for k in page1_keys],
                        "startAt": 0,
                        "maxResults": 50,
                        "total": 52,
                    },
                )
            return _json_response(
                200,
                {
                    "issues": [{"key": k} for k in page2_keys],
                    "startAt": 50,
                    "maxResults": 50,
                    "total": 52,
                },
            )
        key = url.rsplit("/", 1)[1]
        return _json_response(200, next(i for i in all_issues if i["key"] == key))

    with patch("requests.request", side_effect=fake_request):
        docs = _load_all(connector)

    assert len(docs) == 52
    assert list_calls["n"] == 2
