import pytest
from unittest.mock import patch
from onyx.connectors.jira.service_management.connector import JiraServiceManagementConnector
from onyx.connectors.atlassian_credential import AtlassianCredential


@pytest.fixture
def mock_credential():
    return AtlassianCredential(
        base_url="https://example.atlassian.net",
        username="testuser",
        api_token="testtoken",
    )


def test_get_document_source(mock_credential):
    connector = JiraServiceManagementConnector(mock_credential)
    assert connector.get_document_source() == DocumentSource.JIRA_SERVICE_MANAGEMENT


@patch("requests.get")
def test_get_jira_service_desk(mock_get, mock_credential):
    mock_response = mock_get.return_value
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = [{"id": "123", "name": "Test Service Desk"}]
    
    connector = JiraServiceManagementConnector(mock_credential)
    result = connector._get_jira_service_desk()
    
    assert len(result) == 1
    assert result[0]["id"] == "123"
    assert result[0]["name"] == "Test Service Desk"


@patch("requests.get")
def test_get_service_desk_queue(mock_get, mock_credential):
    mock_response = mock_get.return_value
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = [{"issueKey": "TEST-123"}]
    
    connector = JiraServiceManagementConnector(mock_credential)
    result = connector._get_service_desk_queue("123")
    
    assert len(result) == 1
    assert result[0]["issueKey"] == "TEST-123"


@patch("requests.get")
def test_get_request_comments(mock_get, mock_credential):
    mock_response = mock_get.return_value
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = [
        {"body": {"value": "Public comment"}, "isPublic": True},
        {"body": {"value": "Private comment"}, "isPublic": False},
    ]
    
    connector = JiraServiceManagementConnector(mock_credential)
    result = connector._get_request_comments("TEST-123")
    
    assert len(result) == 2
    assert result[0]["body"]["value"] == "Public comment"
    assert result[0]["isPublic"] is True
    assert result[1]["body"]["value"] == "Private comment"
    assert result[1]["isPublic"] is False


@patch("requests.get")
def test_get_document_from_request(mock_get, mock_credential):
    mock_response = mock_get.return_value
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = {
        "summary": "Test Request",
        "description": "Test description",
        "key": "TEST-123",
    }
    
    # Mock the request comments
    with patch.object(JiraServiceManagementConnector, "_get_request_comments", return_value=[
        {"body": {"value": "Public comment"}, "isPublic": True}
    ]):
        connector = JiraServiceManagementConnector(mock_credential)
        document = connector._get_document_from_request(
            {"summary": "Test Request", "description": "Test description", "key": "TEST-123"}
        )
        
        assert document.title == "Test Request"
        assert document.content == "Test description\n\nPublic comment"
        assert document.metadata.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
        assert document.metadata.document_id == "TEST-123"
        assert document.metadata.url == "https://example.atlassian.net/browse/TEST-123"