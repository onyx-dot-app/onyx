"""Tests for the Jira Service Management connector."""

from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest
from jira import JIRA
from pydantic import ValidationError

from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.jira.source_operations import (
    JiraApiError,
    JiraSourceOperations,
)
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
)
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
)
from onyx.connectors.models import (
    ConnectorMissingCredentialError,
    Document,
)
from onyx.connectors.registry import CONNECTOR_CLASS_MAP

JIRA_BASE_URL = "https://jira.example.com"


def _mock_gateway() -> MagicMock:
    gateway = create_autospec(JiraSourceOperations, instance=True)
    gateway._is_cloud.return_value = False
    return gateway


@pytest.fixture
def gateway() -> MagicMock:
    return _mock_gateway()


@pytest.fixture
def connector(gateway: MagicMock) -> JiraServiceManagementConnector:
    connector = JiraServiceManagementConnector(
        jira_base_url=JIRA_BASE_URL,
        service_desk_key="SD",
    )
    connector._source_operations = gateway
    return connector


def _service_desk_request(key: str = "SD-1") -> dict[str, Any]:
    """A raw issue as the Jira REST API returns it for a service desk ticket."""
    return {
        "id": "10001",
        "key": key,
        "fields": {
            "summary": "Cannot reset my password",
            "updated": "2023-01-01T12:00:00.000+0000",
            "created": "2023-01-01T12:00:00.000+0000",
            "description": "The reset link is expired.",
            "labels": [],
            "issuetype": {"name": "Service Request"},
            "status": {"name": "Open"},
            "priority": {"name": "High"},
            "project": {"key": "SD", "name": "IT Service Desk"},
            "reporter": {
                "displayName": "Reporter",
                "emailAddress": "reporter@example.com",
            },
            "comment": {
                "comments": [
                    {
                        "author": {
                            "displayName": "Agent",
                            "emailAddress": "agent@example.com",
                        },
                        "body": "We are looking into it.",
                    }
                ]
            },
        },
    }


def _response(payload: dict[str, Any]) -> MagicMock:
    response = MagicMock()
    response.json.return_value = payload
    return response


def _gateway_with_client(client: MagicMock) -> JiraSourceOperations:
    gateway = JiraSourceOperations(
        credentials_provider=OnyxStaticCredentialsProvider(
            None,
            DocumentSource.JIRA_SERVICE_MANAGEMENT.value,
            {"jira_user_email": "user@example.com", "jira_api_token": "token"},
        ),
        connector_specific_config={"jira_base_url": JIRA_BASE_URL},
    )
    gateway._cached_client = client
    gateway._cached_fast_client = client
    return gateway


def _mock_jira_client() -> MagicMock:
    client = MagicMock(spec=JIRA)
    client._session = MagicMock()
    return client


def test_blank_service_desk_key_is_rejected() -> None:
    with pytest.raises(ValueError, match="service_desk_key is required"):
        JiraServiceManagementConnector(
            jira_base_url=JIRA_BASE_URL,
            service_desk_key="  ",
        )


def test_jql_query_scopes_to_the_service_desk(
    connector: JiraServiceManagementConnector,
) -> None:
    jql = connector._get_jql_query(0, 1000)

    assert jql == 'project = "SD" AND updated >= 0 AND updated <= 1000000'


def test_service_desk_ticket_becomes_a_service_management_document(
    connector: JiraServiceManagementConnector,
) -> None:
    items = list(connector._issue_to_items(_service_desk_request(), set(), False))
    documents = [item for item in items if isinstance(item, Document)]

    assert len(documents) == 1
    document = documents[0]
    assert document.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert document.id == f"{JIRA_BASE_URL}/browse/SD-1"
    assert document.title == "SD-1 Cannot reset my password"
    assert document.metadata["key"] == "SD-1"
    assert document.metadata["issuetype"] == "Service Request"
    assert any(
        "We are looking into it." in section.text for section in document.sections
    )


def test_validate_connector_settings_accepts_a_service_desk(
    connector: JiraServiceManagementConnector,
    gateway: MagicMock,
) -> None:
    gateway.list_service_desks.return_value = [
        {"projectKey": "SD", "serviceDeskId": "1"},
        {"projectKey": "IT", "serviceDeskId": "2"},
    ]

    connector.validate_connector_settings()

    gateway.list_service_desks.assert_called_once_with(fast=True)


def test_validate_connector_settings_matches_the_project_key_without_case(
    connector: JiraServiceManagementConnector,
    gateway: MagicMock,
) -> None:
    gateway.list_service_desks.return_value = [{"projectKey": "sd"}]

    connector.validate_connector_settings()


def test_validate_connector_settings_rejects_a_non_service_desk_project(
    connector: JiraServiceManagementConnector,
    gateway: MagicMock,
) -> None:
    gateway.list_service_desks.return_value = [{"projectKey": "OTHER"}]

    with pytest.raises(ConnectorValidationError, match="not a Jira Service Management"):
        connector.validate_connector_settings()


def test_validate_connector_settings_maps_an_expired_credential(
    connector: JiraServiceManagementConnector,
    gateway: MagicMock,
) -> None:
    gateway.list_service_desks.side_effect = JiraApiError(
        "expired", status_code=401, body='{"errorMessages":["unauthorized"]}'
    )

    with pytest.raises(CredentialExpiredError):
        connector.validate_connector_settings()


def test_validate_connector_settings_maps_missing_permission(
    connector: JiraServiceManagementConnector,
    gateway: MagicMock,
) -> None:
    gateway.list_service_desks.side_effect = JiraApiError(
        "forbidden", status_code=403, body='{"errorMessages":["forbidden"]}'
    )

    with pytest.raises(InsufficientPermissionsError):
        connector.validate_connector_settings()


def test_validate_connector_settings_maps_an_api_error(
    connector: JiraServiceManagementConnector,
    gateway: MagicMock,
) -> None:
    gateway.list_service_desks.side_effect = JiraApiError(
        "not found", status_code=404, body='{"errorMessages":["gone"]}'
    )

    with pytest.raises(ConnectorValidationError, match="HTTP 404"):
        connector.validate_connector_settings()


def test_validate_connector_settings_needs_credentials() -> None:
    connector = JiraServiceManagementConnector(
        jira_base_url=JIRA_BASE_URL,
        service_desk_key="SD",
    )

    with pytest.raises(ConnectorMissingCredentialError):
        connector.validate_connector_settings()


def test_list_service_desks_reads_every_page() -> None:
    client = _mock_jira_client()
    client._session.get.side_effect = [
        _response(
            {
                "size": 1,
                "start": 0,
                "limit": 1,
                "isLastPage": False,
                "values": [{"projectKey": "SD", "serviceDeskId": "1"}],
            }
        ),
        _response(
            {
                "size": 1,
                "start": 1,
                "limit": 1,
                "isLastPage": True,
                "values": [{"projectKey": "IT", "serviceDeskId": "2"}],
            }
        ),
    ]

    desks = _gateway_with_client(client).list_service_desks()

    assert [desk["projectKey"] for desk in desks] == ["SD", "IT"]
    first_call, second_call = client._session.get.call_args_list
    assert first_call.args[0] == (f"{JIRA_BASE_URL}/rest/servicedeskapi/servicedesk")
    assert first_call.kwargs["params"] == {"start": 0, "limit": 100}
    assert first_call.kwargs["timeout"] == 30
    assert second_call.kwargs["params"] == {"start": 1, "limit": 100}


def test_list_service_desks_fast_call_uses_the_fast_timeout() -> None:
    client = _mock_jira_client()
    client._session.get.return_value = _response(
        {"isLastPage": True, "values": [{"projectKey": "SD"}]}
    )

    desks = _gateway_with_client(client).list_service_desks(fast=True)

    assert desks == [{"projectKey": "SD"}]
    assert client._session.get.call_args.kwargs["timeout"] == 10


def test_registry_maps_the_service_management_source() -> None:
    mapping = CONNECTOR_CLASS_MAP[DocumentSource.JIRA_SERVICE_MANAGEMENT]

    assert mapping.class_name == "JiraServiceManagementConnector"
    assert mapping.config_class is JiraServiceManagementConnectorConfig


def test_config_requires_the_service_desk_key() -> None:
    with pytest.raises(ValidationError):
        JiraServiceManagementConnectorConfig.model_validate(
            {"jira_base_url": JIRA_BASE_URL}
        )
