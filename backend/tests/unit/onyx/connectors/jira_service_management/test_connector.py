from unittest.mock import Mock, patch

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import CredentialExpiredError
from onyx.connectors.factory import identify_connector_class
from onyx.connectors.jira.source_operations import JiraApiError, JiraSourceOperations
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)
from onyx.connectors.models import ConnectorMissingCredentialError, Document, InputType

_SITE = "https://example.atlassian.net"
_DESK = {"id": "7", "projectKey": "HELP"}
_TICKET = {
    "issueKey": "HELP-10",
    "issueId": "123",
    "serviceDeskId": "7",
    "_links": {"web": f"{_SITE}/servicedesk/customer/portal/3/HELP-10"},
    "summary": "Lost access",
    "createdDate": {"iso8601": "2025-01-02T03:04:05+0000"},
    "currentStatus": {"status": "Closed"},
    "reporter": {"displayName": "Requester"},
    "requestFieldValues": [{"fieldId": "description", "value": "Locked out"}],
}


def _page(*items: dict) -> Mock:
    response = Mock()
    response.json.return_value = {"values": list(items), "isLastPage": True}
    return response


def _connector() -> JiraServiceManagementConnector:
    connector = JiraServiceManagementConnector(_SITE + "/", "HELP", batch_size=1)
    connector.load_credentials({"jira_api_token": "test"})
    return connector


def test_registration_and_missing_credentials() -> None:
    cls = identify_connector_class(
        DocumentSource.JIRA_SERVICE_MANAGEMENT, InputType.LOAD_STATE
    )
    assert cls is JiraServiceManagementConnector
    with pytest.raises(ConnectorMissingCredentialError):
        list(JiraServiceManagementConnector(_SITE, "HELP").load_from_state())


def test_load_and_slim_agree_without_fetching_slim_comments() -> None:
    connector = _connector()
    client = Mock()
    server = "https://api.atlassian.com/ex/jira/cloud-id"
    get = client._session.get
    get.side_effect = [
        _page(_DESK),
        _page(_TICKET),
        _page({"public": True, "body": "Fixed"}, {"public": False, "body": "Secret"}),
        _page(_DESK),
        _page(_TICKET),
    ]
    with (
        patch.object(JiraSourceOperations, "_api_url", return_value=server),
        patch.object(JiraSourceOperations, "_build_client", return_value=client),
    ):
        [[doc]] = connector.load_from_state()
        [[slim]] = connector.retrieve_all_slim_docs()
    assert isinstance(doc, Document)
    assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert doc.id == slim.id == f"{_SITE}/servicedesk/customer/portal/3/HELP-10"
    assert doc.semantic_identifier == "HELP-10: Lost access"
    assert doc.metadata["status"] == "Closed"
    assert doc.doc_created_at is not None
    assert doc.doc_updated_at is None
    text = doc.sections[0].text or ""
    assert "Locked out" in text
    assert "Fixed" in text
    assert "Secret" not in text
    assert get.call_count == 5
    assert get.call_args_list[1].args[0] == (
        "https://api.atlassian.com/ex/jira/cloud-id/rest/servicedeskapi/request"
    )


def test_invalid_token() -> None:
    error = JiraApiError("Unauthorized", status_code=401)
    with patch.object(JiraSourceOperations, "_build_client", side_effect=error):
        with pytest.raises(CredentialExpiredError):
            _connector().validate_connector_settings()


def test_service_desk_fetcher_rejects_http_before_building_client() -> None:
    from onyx.connectors.jira.source_operations import service_desk_fetcher

    gateway = Mock()
    gateway._api_url.return_value = "http://jira.example.com"
    with pytest.raises(ValueError, match="https"):
        service_desk_fetcher(gateway, fast=True)
    gateway._build_client.assert_not_called()
