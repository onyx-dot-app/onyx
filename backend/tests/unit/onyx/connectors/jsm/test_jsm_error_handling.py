"""Search errors on the way out of the connector: the JSM gateway raises
``JsmApiError``, and the search maps it onto the validation-exception family
the connector runner understands, per API family."""

import time
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.jira.models import JiraIssueIdPage
from onyx.connectors.jsm.connector import JSMConnector
from onyx.connectors.jsm.source_operations import JsmApiError
from onyx.connectors.models import Document
from tests.unit.onyx.connectors.utils import load_everything_from_checkpoint_connector

RawIssueFactory = Callable[..., dict[str, Any]]


def _docs(
    connector: JSMConnector,
) -> list[Document]:
    outputs = load_everything_from_checkpoint_connector(connector, 0, time.time())
    return [
        item
        for output in outputs
        for item in output.items
        if isinstance(item, Document)
    ]


def _cloud(
    mock_source_operations: MagicMock,
    error: JsmApiError,
) -> None:
    mock_source_operations.is_cloud.return_value = True
    mock_source_operations.search_issue_ids.side_effect = error


def test_invalid_jql_error(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    mock_source_operations.search_issues.side_effect = JsmApiError(
        "error",
        status_code=400,
        body='{"errorMessages":["Value \'ZZ\' does not exist for the field \'project\'. \\"ZZ\\" is not a valid project."]}',
    )

    with pytest.raises(ConnectorValidationError) as excinfo:
        _docs(jsm_connector)

    assert "does not exist or you don't have access to it" in str(excinfo.value)


def test_invalid_jql_error_without_a_project_message(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    mock_source_operations.search_issues.side_effect = JsmApiError(
        "error",
        status_code=400,
        body='{"errorMessages":["Unknown error"]}',
    )

    with pytest.raises(ConnectorValidationError) as excinfo:
        _docs(jsm_connector)

    assert "Invalid JQL query" in str(excinfo.value)


def test_invalid_jql_error_with_a_non_json_body(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    mock_source_operations.search_issues.side_effect = JsmApiError(
        "error", status_code=400, body="Bad Request"
    )

    with pytest.raises(ConnectorValidationError):
        _docs(jsm_connector)


def test_credential_expired_error(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    mock_source_operations.search_issues.side_effect = JsmApiError(
        "error", status_code=401, body=None
    )

    with pytest.raises(CredentialExpiredError) as excinfo:
        _docs(jsm_connector)

    assert "credential" in str(excinfo.value).lower() or "401" in str(excinfo.value)


def test_insufficient_permissions_error(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    mock_source_operations.search_issues.side_effect = JsmApiError(
        "error", status_code=403, body=None
    )

    with pytest.raises(InsufficientPermissionsError) as excinfo:
        _docs(jsm_connector)

    assert "permission" in str(excinfo.value).lower() or "403" in str(excinfo.value)


def test_other_status_code_reraises(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    """A 500 says nothing about JQL or the credential: the original error
    goes out."""
    mock_source_operations.search_issues.side_effect = JsmApiError(
        "error", status_code=500, body=None
    )

    with pytest.raises(JsmApiError) as excinfo:
        _docs(jsm_connector)

    assert excinfo.value.status_code == 500


def test_cloud_search_maps_the_same_errors(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    """The Cloud family raises from the enhanced search, and the same mapping
    applies."""
    _cloud(
        mock_source_operations,
        JsmApiError("error", status_code=401, body=None),
    )

    with pytest.raises(CredentialExpiredError):
        _docs(jsm_connector)


def test_cloud_search_maps_a_bad_project(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
) -> None:
    _cloud(
        mock_source_operations,
        JsmApiError(
            "error",
            status_code=400,
            body='{"errorMessages":["Value \'ZZ\' does not exist for the field \'project\'. \\"ZZ\\" is not a valid project."]}',
        ),
    )

    with pytest.raises(ConnectorValidationError) as excinfo:
        _docs(jsm_connector)

    assert "does not exist or you don't have access to it" in str(excinfo.value)


def test_cloud_search_issue_ids_page_model(
    jsm_connector: JSMConnector,
    mock_source_operations: MagicMock,
    create_mock_issue: RawIssueFactory,
) -> None:
    """A smoke test that the Cloud path reads ids and issues through the
    gateway models, not raw dicts."""
    mock_source_operations.is_cloud.return_value = True
    mock_source_operations.search_issue_ids.return_value = JiraIssueIdPage(
        issue_ids=["TEST-123"], next_page_token=None
    )
    mock_source_operations.bulk_fetch_issues.return_value = [
        create_mock_issue(key="TEST-123")
    ]

    docs = _docs(jsm_connector)

    assert len(docs) == 1
    assert docs[0].id == f"{jsm_connector.jsm_base}/browse/TEST-123"
