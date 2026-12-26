"""Unit tests for the Jira Service Management (JSM) connector."""

from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.factory import identify_connector_class
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
)
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)
from onyx.connectors.models import (
    ConnectorMissingCredentialError,
    Document,
    HierarchyNode,
    InputType,
    SlimDocument,
)
from onyx.connectors.registry import CONNECTOR_CLASS_MAP


def _make_response(
    status_code: int = 200,
    payload: dict[str, Any] | None = None,
    text: str = "",
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.text = text
    resp.json.return_value = payload if payload is not None else {}
    if status_code >= 400:
        http_err = requests.HTTPError(f"HTTP {status_code}", response=resp)
        resp.raise_for_status.side_effect = http_err
    else:
        resp.raise_for_status.return_value = None
    return resp


def _sample_service_desks() -> dict[str, Any]:
    return {
        "values": [
            {
                "id": "1",
                "projectId": "10001",
                "projectName": "IT Help Desk",
                "projectKey": "IT",
                "_links": {
                    "self": "https://acme.atlassian.net/rest/servicedeskapi/servicedesk/1"
                },
            },
            {
                "id": "2",
                "projectId": "10002",
                "projectName": "Customer Support",
                "projectKey": "SUP",
                "_links": {
                    "self": "https://acme.atlassian.net/rest/servicedeskapi/servicedesk/2"
                },
            },
        ],
        "isLastPage": True,
    }


def _sample_request(
    issue_key: str = "IT-42",
    summary: str = "VPN not connecting",
    description: str = "Cannot connect to corporate VPN from Linux.",
    status: str = "Waiting for support",
    status_category: str = "INDETERMINATE",
    created_iso: str = "2026-12-20T10:00:00+0000",
    status_iso: str = "2026-12-22T15:30:00+0000",
    service_desk_id: str = "1",
) -> dict[str, Any]:
    return {
        "issueId": "20042",
        "issueKey": issue_key,
        "requestTypeId": "10",
        "serviceDeskId": service_desk_id,
        "createdDate": {"iso8601": created_iso, "epochMillis": 1797760800000},
        "reporter": {
            "accountId": "acc-123",
            "displayName": "Alice Patel",
            "emailAddress": "alice@acme.com",
        },
        "requestFieldValues": [
            {"fieldId": "summary", "label": "Summary", "value": summary},
            {"fieldId": "description", "label": "Description", "value": description},
            {"fieldId": "priority", "label": "Priority", "value": {"name": "High"}},
        ],
        "currentStatus": {
            "status": status,
            "statusCategory": status_category,
            "statusDate": {"iso8601": status_iso, "epochMillis": 1797953400000},
        },
        "_links": {
            "agent": f"https://acme.atlassian.net/browse/{issue_key}",
            "web": f"https://acme.atlassian.net/servicedesk/customer/portal/1/{issue_key}",
        },
    }


def _sample_comments() -> dict[str, Any]:
    return {
        "values": [
            {
                "id": "c-1",
                "body": "Please try resetting your WireGuard profile.",
                "public": True,
                "author": {
                    "displayName": "Bob Agent",
                    "emailAddress": "bob@acme.com",
                },
                "created": {"iso8601": "2026-12-23T09:00:00+0000"},
            },
            {
                "id": "c-2",
                "body": "Internal note: check firewall logs on gateway-2.",
                "public": False,
                "author": {
                    "displayName": "Carol SecOps",
                    "emailAddress": "carol@acme.com",
                },
                "created": {"iso8601": "2026-12-23T11:00:00+0000"},
            },
            {
                "id": "c-3",
                "body": "Automated bot reminder.",
                "public": True,
                "author": {
                    "displayName": "Bot User",
                    "emailAddress": "bot@acme.com",
                },
                "created": {"iso8601": "2026-12-23T12:00:00+0000"},
            },
        ],
        "isLastPage": True,
    }


class TestJsmRegistrationAndConfig:
    def test_registered_in_connector_map_and_factory(self) -> None:
        assert DocumentSource.JIRA_SERVICE_MANAGEMENT.value == "jira_service_management"
        assert DocumentSource.JIRA_SERVICE_MANAGEMENT in CONNECTOR_CLASS_MAP
        mapping = CONNECTOR_CLASS_MAP[DocumentSource.JIRA_SERVICE_MANAGEMENT]
        assert mapping.class_name == "JiraServiceManagementConnector"
        assert mapping.config_class is JiraServiceManagementConnectorConfig

        cls = identify_connector_class(
            DocumentSource.JIRA_SERVICE_MANAGEMENT, InputType.POLL
        )
        assert cls is JiraServiceManagementConnector

    def test_config_validates_base_url(self) -> None:
        cfg = JiraServiceManagementConnectorConfig(
            jsm_base_url="https://acme.atlassian.net/",
            project_key="IT",
        )
        assert cfg.jsm_base_url == "https://acme.atlassian.net/"
        assert cfg.project_key == "IT"
        assert cfg.include_internal_comments is False


class TestJsmCredentialsAndValidation:
    def test_missing_credentials_raises(self) -> None:
        connector = JiraServiceManagementConnector(
            jsm_base_url="https://acme.atlassian.net",
            project_key="IT",
        )
        with pytest.raises(ConnectorMissingCredentialError):
            connector.load_credentials({"jsm_user_email": "a@b.com"})

        with pytest.raises(ConnectorMissingCredentialError):
            list(connector.load_from_state())

    def test_jira_fallback_credentials_accepted(self) -> None:
        connector = JiraServiceManagementConnector(
            jsm_base_url="https://acme.atlassian.net",
            project_key="IT",
        )
        connector.load_credentials(
            {"jira_user_email": "agent@acme.com", "jira_api_token": "tok-jira"}
        )
        assert connector._require_auth() == ("agent@acme.com", "tok-jira")

    def test_validate_connector_settings_invalid_url(self) -> None:
        connector = JiraServiceManagementConnector(
            jsm_base_url="not-a-valid-url",
            project_key="IT",
        )
        connector.load_credentials(
            {"jsm_user_email": "agent@acme.com", "jsm_api_token": "tok-123"}
        )
        with pytest.raises(ConnectorValidationError, match="Invalid"):
            connector.validate_connector_settings()

    def test_validate_connector_settings_success(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connector = JiraServiceManagementConnector(
            jsm_base_url="https://acme.atlassian.net",
            project_key="it",
        )
        connector.load_credentials(
            {"jsm_user_email": "agent@acme.com", "jsm_api_token": "tok-123"}
        )
        monkeypatch.setattr(
            connector,
            "_get",
            lambda _path, params=None: _make_response(200, _sample_service_desks()),  # noqa: ARG005
        )
        connector.validate_connector_settings()

    def test_validate_connector_settings_project_not_found(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connector = JiraServiceManagementConnector(
            jsm_base_url="https://acme.atlassian.net",
            project_key="NONEXISTENT",
        )
        connector.load_credentials(
            {"jsm_user_email": "agent@acme.com", "jsm_api_token": "tok-123"}
        )
        monkeypatch.setattr(
            connector,
            "_get",
            lambda _path, params=None: _make_response(200, _sample_service_desks()),  # noqa: ARG005
        )
        with pytest.raises(ConnectorValidationError, match="NONEXISTENT"):
            connector.validate_connector_settings()

    def test_validate_connector_settings_401_and_403(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connector = JiraServiceManagementConnector(
            jsm_base_url="https://acme.atlassian.net",
            project_key="IT",
        )
        connector.load_credentials(
            {"jsm_user_email": "agent@acme.com", "jsm_api_token": "bad-tok"}
        )

        monkeypatch.setattr(
            connector,
            "_get",
            lambda _path, params=None: _make_response(401, text="Unauthorized"),  # noqa: ARG005
        )
        with pytest.raises(CredentialExpiredError):
            connector.validate_connector_settings()

        monkeypatch.setattr(
            connector,
            "_get",
            lambda _path, params=None: _make_response(403, text="Forbidden"),  # noqa: ARG005
        )
        with pytest.raises(InsufficientPermissionsError):
            connector.validate_connector_settings()


class TestJsmLoadPollAndSlim:
    def test_load_from_state_paginates_and_filters_comments(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connector = JiraServiceManagementConnector(
            jsm_base_url="https://acme.atlassian.net/",
            project_key="IT",
            include_internal_comments=False,
            comment_email_blacklist=["bot@acme.com"],
            batch_size=10,
        )
        connector.load_credentials(
            {"jsm_user_email": "agent@acme.com", "jsm_api_token": "tok-123"}
        )

        def fake_get(path: str, params: dict[str, Any] | None = None) -> MagicMock:
            params = params or {}
            if path == "/rest/servicedeskapi/servicedesk":
                return _make_response(200, _sample_service_desks())
            if path == "/rest/servicedeskapi/request":
                assert params.get("serviceDeskId") == "1"
                start = params.get("start", 0)
                if start == 0:
                    return _make_response(
                        200,
                        {
                            "values": [_sample_request("IT-42", "VPN not connecting")],
                            "isLastPage": False,
                        },
                    )
                return _make_response(
                    200,
                    {
                        "values": [_sample_request("IT-43", "Laptop screen flicker")],
                        "isLastPage": True,
                    },
                )
            if path.endswith("/comment"):
                return _make_response(200, _sample_comments())
            raise AssertionError(f"Unexpected path: {path}")

        monkeypatch.setattr(connector, "_get", fake_get)

        batches = list(connector.load_from_state())
        hierarchy_nodes: list[HierarchyNode] = []
        docs: list[Document] = []
        for batch in batches:
            for item in batch:
                if isinstance(item, HierarchyNode):
                    hierarchy_nodes.append(item)
                elif isinstance(item, Document):
                    docs.append(item)

        assert len(hierarchy_nodes) == 1
        assert hierarchy_nodes[0].raw_node_id == "IT"
        assert hierarchy_nodes[0].display_name == "IT Help Desk"

        assert [d.id for d in docs] == [
            "https://acme.atlassian.net/browse/IT-42",
            "https://acme.atlassian.net/browse/IT-43",
        ]
        doc = docs[0]
        assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
        assert doc.semantic_identifier == "IT-42: VPN not connecting"
        assert doc.metadata["key"] == "IT-42"
        assert doc.metadata["project"] == "IT"
        assert doc.metadata["status"] == "Waiting for support"
        assert doc.parent_hierarchy_raw_node_id == "IT"
        assert doc.primary_owners is not None
        assert doc.primary_owners[0].email == "alice@acme.com"

        text = doc.sections[0].text
        assert text is not None
        assert "VPN not connecting" in text
        assert "WireGuard profile" in text
        assert "firewall logs on gateway-2" not in text
        assert "Automated bot reminder" not in text
        assert doc.doc_updated_at == datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)

    def test_load_from_state_all_projects_when_project_key_omitted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connector = JiraServiceManagementConnector(
            jsm_base_url="https://acme.atlassian.net",
            project_key=None,
        )
        connector.load_credentials(
            {"jsm_user_email": "agent@acme.com", "jsm_api_token": "tok-123"}
        )

        def fake_get(path: str, params: dict[str, Any] | None = None) -> MagicMock:
            params = params or {}
            if path == "/rest/servicedeskapi/servicedesk":
                return _make_response(200, _sample_service_desks())
            if path == "/rest/servicedeskapi/request":
                desk_id = params.get("serviceDeskId")
                if desk_id == "1":
                    return _make_response(
                        200,
                        {
                            "values": [_sample_request("IT-1", service_desk_id="1")],
                            "isLastPage": True,
                        },
                    )
                return _make_response(
                    200,
                    {
                        "values": [_sample_request("SUP-9", service_desk_id="2")],
                        "isLastPage": True,
                    },
                )
            if path.endswith("/comment"):
                return _make_response(200, {"values": [], "isLastPage": True})
            raise AssertionError(f"Unexpected path: {path}")

        monkeypatch.setattr(connector, "_get", fake_get)

        docs = [
            item
            for batch in connector.load_from_state()
            for item in batch
            if isinstance(item, Document)
        ]
        assert [d.metadata["key"] for d in docs] == ["IT-1", "SUP-9"]
        assert [d.metadata["project"] for d in docs] == ["IT", "SUP"]

    def test_include_internal_comments_enabled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connector = JiraServiceManagementConnector(
            jsm_base_url="https://acme.atlassian.net",
            project_key="IT",
            include_internal_comments=True,
        )
        connector.load_credentials(
            {"jsm_user_email": "agent@acme.com", "jsm_api_token": "tok-123"}
        )

        def fake_get(
            path: str,
            params: dict[str, Any] | None = None,  # noqa: ARG001
        ) -> MagicMock:
            if path == "/rest/servicedeskapi/servicedesk":
                return _make_response(200, _sample_service_desks())
            if path == "/rest/servicedeskapi/request":
                return _make_response(
                    200, {"values": [_sample_request("IT-42")], "isLastPage": True}
                )
            if path.endswith("/comment"):
                return _make_response(200, _sample_comments())
            raise AssertionError(f"Unexpected path: {path}")

        monkeypatch.setattr(connector, "_get", fake_get)

        docs = [
            item
            for batch in connector.load_from_state()
            for item in batch
            if isinstance(item, Document)
        ]
        assert len(docs) == 1
        section_text = docs[0].sections[0].text
        assert section_text is not None
        assert "firewall logs on gateway-2" in section_text

    def test_poll_source_filters_by_time_window(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connector = JiraServiceManagementConnector(
            jsm_base_url="https://acme.atlassian.net",
            project_key="IT",
        )
        connector.load_credentials(
            {"jsm_user_email": "agent@acme.com", "jsm_api_token": "tok-123"}
        )

        old_req = _sample_request(
            "IT-10",
            "Old ticket",
            created_iso="2026-11-01T00:00:00+0000",
            status_iso="2026-11-02T00:00:00+0000",
        )
        in_window_req = _sample_request(
            "IT-11",
            "Fresh ticket",
            created_iso="2026-12-20T00:00:00+0000",
            status_iso="2026-12-22T12:00:00+0000",
        )

        def fake_get(
            path: str,
            params: dict[str, Any] | None = None,  # noqa: ARG001
        ) -> MagicMock:
            if path == "/rest/servicedeskapi/servicedesk":
                return _make_response(200, _sample_service_desks())
            if path == "/rest/servicedeskapi/request":
                return _make_response(
                    200, {"values": [old_req, in_window_req], "isLastPage": True}
                )
            if path.endswith("/comment"):
                return _make_response(200, {"values": [], "isLastPage": True})
            raise AssertionError(f"Unexpected path: {path}")

        monkeypatch.setattr(connector, "_get", fake_get)

        start = datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc).timestamp()
        end = datetime(2026, 12, 25, 0, 0, tzinfo=timezone.utc).timestamp()
        docs = [
            item
            for batch in connector.poll_source(start, end)
            for item in batch
            if isinstance(item, Document)
        ]
        assert [d.metadata["key"] for d in docs] == ["IT-11"]

    def test_retrieve_all_slim_docs_skips_comments(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connector = JiraServiceManagementConnector(
            jsm_base_url="https://acme.atlassian.net",
            project_key="IT",
        )
        connector.load_credentials(
            {"jsm_user_email": "agent@acme.com", "jsm_api_token": "tok-123"}
        )

        called_paths: list[str] = []

        def fake_get(
            path: str,
            params: dict[str, Any] | None = None,  # noqa: ARG001
        ) -> MagicMock:
            called_paths.append(path)
            if path == "/rest/servicedeskapi/servicedesk":
                return _make_response(200, _sample_service_desks())
            if path == "/rest/servicedeskapi/request":
                return _make_response(
                    200,
                    {
                        "values": [
                            _sample_request("IT-42"),
                            _sample_request("IT-43"),
                        ],
                        "isLastPage": True,
                    },
                )
            raise AssertionError(f"Unexpected path during slim retrieval: {path}")

        monkeypatch.setattr(connector, "_get", fake_get)

        slim_docs = [
            doc
            for batch in connector.retrieve_all_slim_docs()
            for doc in batch
            if isinstance(doc, SlimDocument)
        ]
        assert [d.id for d in slim_docs] == [
            "https://acme.atlassian.net/browse/IT-42",
            "https://acme.atlassian.net/browse/IT-43",
        ]
        assert not any(p.endswith("/comment") for p in called_paths)
