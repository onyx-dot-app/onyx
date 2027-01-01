"""Jira Service Management connector: HTTP paging, incremental windows,
document conversion, credential and config validation, and error handling."""

import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests
from pydantic import ValidationError

from onyx.configs.constants import DocumentSource
from onyx.connectors.connector_runner import CheckpointOutputWrapper
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialInvalidError,
    InsufficientPermissionsError,
)
from onyx.connectors.jira_service_management import source_operations
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
)
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementCheckpoint,
    JiraServiceManagementConnector,
)
from onyx.connectors.jira_service_management.models import (
    JsmComment,
    JsmPage,
    JsmRequest,
    JsmServiceDesk,
    JsmStatus,
)
from onyx.connectors.jira_service_management.source_operations import (
    JiraServiceManagementSourceOperations,
    JsmRequestError,
)
from onyx.connectors.models import ConnectorFailure, Document, HierarchyNode

_BASE = "https://example.atlassian.net"
_CLOUD_CREDS = {"jira_user_email": "bot@example.com", "jira_api_token": "token"}
_DC_CREDS = {"jira_api_token": "pat"}


def _response(
    status: int, body: Any = None, headers: dict[str, str] | None = None
) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.headers.update(headers or {})
    response._content = b"" if body is None else json.dumps(body).encode()
    response.url = _BASE
    return response


def _desk() -> dict[str, str]:
    return {
        "id": "10",
        "projectId": "110",
        "projectName": "IT Help Desk",
        "projectKey": "ITH",
    }


def _request(
    key: str = "ITH-1",
    created_ms: int = 1_700_000_000_000,
    status_ms: int = 1_700_000_100_000,
) -> dict[str, Any]:
    return {
        "issueId": "100",
        "issueKey": key,
        "summary": "Laptop will not boot",
        "requestTypeId": "25",
        "serviceDeskId": "10",
        "createdDate": {
            "epochMillis": created_ms,
            "iso8601": "2023-11-14T22:13:20+0000",
        },
        "reporter": {
            "displayName": "Ada",
            "emailAddress": "ada@example.com",
        },
        "requestFieldValues": [
            {"fieldId": "summary", "label": "Summary", "value": "Laptop will not boot"},
            {
                "fieldId": "description",
                "label": "Description",
                "value": "Screen stays black",
            },
        ],
        "currentStatus": {
            "status": "Waiting for Support",
            "statusCategory": "NEW",
            "statusDate": {
                "epochMillis": status_ms,
                "iso8601": "2023-11-14T22:15:00+0000",
            },
        },
    }


def _comment(
    comment_id: str = "1",
    body: str = "We are looking at it",
    email: str = "agent@example.com",
    created_ms: int = 1_700_000_200_000,
) -> dict[str, Any]:
    return {
        "id": comment_id,
        "body": body,
        "public": True,
        "author": {"displayName": "Agent", "emailAddress": email},
        "created": {"epochMillis": created_ms, "iso8601": "2023-11-14T22:16:40+0000"},
    }


def _page(
    values: list[dict[str, Any]], last: bool = True, start: int = 0
) -> dict[str, Any]:
    return {
        "size": len(values),
        "start": start,
        "limit": 50,
        "isLastPage": last,
        "values": values,
    }


@pytest.fixture
def gateway() -> Iterator[JiraServiceManagementSourceOperations]:
    with patch.object(source_operations, "validate_base_url"):
        ops = JiraServiceManagementSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, _CLOUD_CREDS
            ),
            connector_specific_config={
                "jira_base_url": _BASE,
                "scoped_token": False,
            },
        )
        yield ops


def _connector(
    credentials: dict[str, str] | None = None,
) -> JiraServiceManagementConnector:
    connector = JiraServiceManagementConnector(
        jira_base_url=f"{_BASE}/",
        project_key="ITH",
        scoped_token=False,
        comment_email_blacklist=["bot@example.com"],
    )
    connector.set_credentials_provider(
        OnyxStaticCredentialsProvider(
            None,
            DocumentSource.JIRA_SERVICE_MANAGEMENT.value,
            credentials or _CLOUD_CREDS,
        )
    )
    return connector


def _run(
    connector: JiraServiceManagementConnector,
    start: float = 0,
    end: float = 2_000_000_000,
    checkpoint: JiraServiceManagementCheckpoint | None = None,
) -> tuple[
    list[Document | HierarchyNode | ConnectorFailure], JiraServiceManagementCheckpoint
]:
    items: list[Document | HierarchyNode | ConnectorFailure] = []
    checkpoint = checkpoint or connector.build_dummy_checkpoint()
    wrapper = CheckpointOutputWrapper[JiraServiceManagementCheckpoint]()
    for document, node, failure, next_checkpoint in wrapper(
        connector.load_from_checkpoint(start, end, checkpoint)
    ):
        if document is not None:
            items.append(document)
        if node is not None:
            items.append(node)
        if failure is not None:
            items.append(failure)
        if next_checkpoint is not None:
            checkpoint = next_checkpoint
    return items, checkpoint


def test_config_rejects_blank_project_key() -> None:
    with pytest.raises(ValidationError):
        JiraServiceManagementConnectorConfig(jira_base_url=_BASE, project_key="  ")


def test_config_accepts_project_key() -> None:
    config = JiraServiceManagementConnectorConfig(
        jira_base_url=_BASE, project_key=" ith "
    )
    assert config.project_key == "ith"


def test_missing_token_raises(gateway: JiraServiceManagementSourceOperations) -> None:
    gateway.credentials_provider = OnyxStaticCredentialsProvider(
        None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, {}
    )
    gateway._session_cache = None
    with pytest.raises(Exception, match="missing credentials"):
        gateway.list_service_desks()


def test_find_service_desk_matches_project_key(
    gateway: JiraServiceManagementSourceOperations,
) -> None:
    get = MagicMock(return_value=_response(200, _page([_desk()])))
    with patch.object(
        gateway,
        "_session",
        return_value=(MagicMock(get=get), f"{_BASE}/rest/servicedeskapi", _BASE),
    ):
        desk = gateway.find_service_desk("ith")
    assert desk.id == "10"
    assert desk.project_key == "ITH"


def test_unknown_project_key_is_validation_error(
    gateway: JiraServiceManagementSourceOperations,
) -> None:
    get = MagicMock(return_value=_response(200, _page([_desk()])))
    with patch.object(
        gateway,
        "_session",
        return_value=(MagicMock(get=get), f"{_BASE}/rest/servicedeskapi", _BASE),
    ):
        with pytest.raises(
            ConnectorValidationError, match="No Jira Service Management"
        ):
            gateway.find_service_desk("HR")


def test_unauthorized_and_forbidden(
    gateway: JiraServiceManagementSourceOperations,
) -> None:
    session = MagicMock()
    session.get.return_value = _response(401, {"message": "no"})
    with patch.object(
        gateway,
        "_session",
        return_value=(session, f"{_BASE}/rest/servicedeskapi", _BASE),
    ):
        with pytest.raises(CredentialInvalidError):
            gateway.list_service_desks()
    session.get.return_value = _response(403, {"message": "denied"})
    with patch.object(
        gateway,
        "_session",
        return_value=(session, f"{_BASE}/rest/servicedeskapi", _BASE),
    ):
        with pytest.raises(InsufficientPermissionsError):
            gateway.list_service_desks()


def test_rate_limit_raises_after_error_status(
    gateway: JiraServiceManagementSourceOperations,
) -> None:
    session = MagicMock()
    session.get.return_value = _response(429, {"message": "slow down"})
    with patch.object(
        gateway,
        "_session",
        return_value=(session, f"{_BASE}/rest/servicedeskapi", _BASE),
    ):
        with pytest.raises(JsmRequestError) as caught:
            gateway.list_service_desks()
    assert caught.value.status_code == 429


def test_request_pagination_reads_every_page(
    gateway: JiraServiceManagementSourceOperations,
) -> None:
    first = _page([_request("ITH-1")], last=False, start=0)
    second = _page([_request("ITH-2")], last=True, start=50)
    session = MagicMock()
    session.get.side_effect = [_response(200, first), _response(200, second)]
    with patch.object(
        gateway,
        "_session",
        return_value=(session, f"{_BASE}/rest/servicedeskapi", _BASE),
    ):
        page1 = gateway.list_requests("10", start=0)
        page2 = gateway.list_requests("10", start=50)
    assert [JsmRequest.model_validate(v).issue_key for v in page1.values] == ["ITH-1"]
    assert [JsmRequest.model_validate(v).issue_key for v in page2.values] == ["ITH-2"]
    assert session.get.call_count == 2


def test_comment_pagination(
    gateway: JiraServiceManagementSourceOperations,
) -> None:
    first = _page([_comment("1")], last=False)
    second = _page([_comment("2", body="Fixed")], last=True, start=50)
    session = MagicMock()
    session.get.side_effect = [_response(200, first), _response(200, second)]
    with patch.object(
        gateway,
        "_session",
        return_value=(session, f"{_BASE}/rest/servicedeskapi", _BASE),
    ):
        comments = gateway.list_request_comments("ITH-1")
    assert [c.id for c in comments] == ["1", "2"]


def test_document_conversion_includes_fields_and_comments() -> None:
    connector = _connector()
    desk = JsmServiceDesk.model_validate(_desk())
    request = JsmRequest.model_validate(_request())
    comments = [
        JsmComment.model_validate(_comment()),
        JsmComment.model_validate(
            _comment("2", body="bot noise", email="bot@example.com")
        ),
    ]
    doc = connector._to_document(request, comments, desk, None)
    assert doc.id == f"jira_service_management:{_BASE}/browse/ITH-1"
    assert doc.sections[0].link == f"{_BASE}/browse/ITH-1"
    assert doc.source == DocumentSource.JIRA_SERVICE_MANAGEMENT
    assert "Screen stays black" in (doc.sections[0].text or "")
    assert any("We are looking at it" in (s.text or "") for s in doc.sections)
    assert all("bot noise" not in (s.text or "") for s in doc.sections)
    assert doc.metadata["status"] == "Waiting for Support"
    assert doc.metadata["project"] == "ITH"
    assert doc.doc_metadata == doc.metadata
    assert doc.primary_owners is not None
    assert doc.primary_owners[0].email == "ada@example.com"


def test_status_change_changes_content_hash_when_updated_is_missing() -> None:
    connector = _connector()
    desk = JsmServiceDesk.model_validate(_desk())
    comments = [JsmComment.model_validate(_comment())]
    original = JsmRequest.model_validate(_request())
    changed_raw = _request()
    changed_raw["currentStatus"]["status"] = "Resolved"
    changed_raw["currentStatus"]["statusCategory"] = "DONE"
    changed = JsmRequest.model_validate(changed_raw)

    first = connector._to_document(original, comments, desk, None)
    same = connector._to_document(
        JsmRequest.model_validate(_request()), comments, desk, None
    )
    updated_status = connector._to_document(changed, comments, desk, None)

    assert first.doc_updated_at is None
    assert first.doc_metadata is not None
    assert first.doc_metadata["status"] == "Waiting for Support"
    assert (
        Document.model_validate(first.model_dump()).doc_metadata == first.doc_metadata
    )
    assert first.content_hash() == same.content_hash()
    assert first.content_hash() != updated_status.content_hash()


def test_full_index_yields_project_node_and_request() -> None:
    connector = _connector()
    ops = MagicMock()
    desk = JsmServiceDesk.model_validate(_desk())
    ops.find_service_desk.return_value = desk
    ops.list_requests.return_value = JsmPage.model_validate(_page([_request()]))
    ops.list_request_comments.return_value = [JsmComment.model_validate(_comment())]
    ops.get_request_status.return_value = request_status()
    ops.get_issue_updated.return_value = "2023-11-14T22:15:00.000+0000"
    connector._ops = ops

    items, checkpoint = _run(connector)
    docs = [item for item in items if isinstance(item, Document)]
    nodes = [item for item in items if isinstance(item, HierarchyNode)]
    assert len(nodes) == 1
    assert nodes[0].raw_node_id == "ITH"
    assert len(docs) == 1
    assert docs[0].semantic_identifier.startswith("ITH-1:")
    assert checkpoint.has_more is False


def request_status() -> JsmStatus:
    return JsmStatus.model_validate(
        {
            "status": "Waiting for Support",
            "statusCategory": "NEW",
            "statusDate": {"epochMillis": 1_700_000_100_000},
        }
    )


def test_incremental_poll_skips_requests_outside_the_window() -> None:
    connector = _connector()
    ops = MagicMock()
    desk = JsmServiceDesk.model_validate(_desk())
    ops.find_service_desk.return_value = desk
    old = _request("ITH-1", created_ms=1_000_000_000_000, status_ms=1_000_000_000_000)
    new = _request("ITH-2", created_ms=1_700_000_000_000, status_ms=1_700_000_500_000)
    ops.list_requests.return_value = JsmPage.model_validate(_page([old, new]))
    ops.list_request_comments.return_value = []
    ops.get_request_status.return_value = None
    ops.get_issue_updated.side_effect = lambda key: (
        "2020-01-01T00:00:00.000+0000"
        if key == "ITH-1"
        else "2023-11-14T22:15:00.000+0000"
    )
    connector._ops = ops

    items, _ = _run(connector, start=1_600_000_000, end=1_800_000_000)
    docs = [item for item in items if isinstance(item, Document)]
    assert [doc.metadata["key"] for doc in docs] == ["ITH-2"]


def test_incremental_poll_keeps_a_request_when_updated_time_is_missing() -> None:
    connector = _connector()
    ops = MagicMock()
    desk = JsmServiceDesk.model_validate(_desk())
    ops.find_service_desk.return_value = desk
    ops.list_requests.return_value = JsmPage.model_validate(
        _page([_request("ITH-1", created_ms=1_000_000_000_000)])
    )
    ops.list_request_comments.return_value = []
    ops.get_request_status.return_value = None
    ops.get_issue_updated.return_value = None
    connector._ops = ops

    items, _ = _run(connector, start=1_600_000_000, end=1_800_000_000)
    docs = [item for item in items if isinstance(item, Document)]
    assert [doc.metadata["key"] for doc in docs] == ["ITH-1"]


def test_checkpoint_resumes_from_saved_offset() -> None:
    connector = _connector()
    ops = MagicMock()
    desk = JsmServiceDesk.model_validate(_desk())
    ops.find_service_desk.return_value = desk
    ops.list_requests.return_value = JsmPage.model_validate(
        _page([_request("ITH-2")], last=True, start=50)
    )
    ops.list_request_comments.return_value = []
    ops.get_request_status.return_value = None
    ops.get_issue_updated.return_value = "2023-11-14T22:15:00.000+0000"
    connector._ops = ops

    checkpoint = JiraServiceManagementCheckpoint(
        has_more=True, start=50, yielded_project_node=True, service_desk_id="10"
    )
    items, next_checkpoint = _run(connector, checkpoint=checkpoint)
    docs = [item for item in items if isinstance(item, Document)]
    assert [doc.metadata["key"] for doc in docs] == ["ITH-2"]
    ops.list_requests.assert_called_with("10", start=50, limit=50)
    assert next_checkpoint.has_more is False


def test_validate_connector_settings_resolves_the_project() -> None:
    connector = _connector()
    ops = MagicMock()
    ops.find_service_desk.return_value = JsmServiceDesk.model_validate(_desk())
    connector._ops = ops
    connector.validate_connector_settings()
    ops.find_service_desk.assert_called_once_with("ITH")


def test_data_center_credential_uses_bearer_token() -> None:
    with patch.object(source_operations, "validate_base_url"):
        ops = JiraServiceManagementSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, _DC_CREDS
            ),
            connector_specific_config={"jira_base_url": "https://jira.example.com"},
        )
        session, api_root, site = ops._session()
    assert api_root == "https://jira.example.com/rest/servicedeskapi"
    assert site == "https://jira.example.com"
    assert session.headers["Authorization"] == "Bearer pat"
    assert session.auth is None


def test_scoped_token_resolves_tenant_info_once() -> None:
    scoped_base = "https://api.atlassian.com/ex/jira/cloud-id"
    with (
        patch.object(source_operations, "validate_base_url"),
        patch.object(
            source_operations, "scoped_url", return_value=scoped_base
        ) as scoped,
    ):
        ops = JiraServiceManagementSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, _CLOUD_CREDS
            ),
            connector_specific_config={
                "jira_base_url": _BASE,
                "scoped_token": True,
            },
        )
        session, api_root, _site = ops._session()
        session.get = MagicMock(
            side_effect=[
                _response(200, _page([_desk()])),
                _response(200, _page([_request()])),
                _response(200, {"fields": {"updated": "2023-11-14T22:15:00.000+0000"}}),
                _response(200, {"fields": {"updated": "2023-11-14T22:16:00.000+0000"}}),
            ]
        )
        ops.list_service_desks()
        ops.list_requests("10")
        assert ops.get_issue_updated("ITH-1") == "2023-11-14T22:15:00.000+0000"
        assert ops.get_issue_updated("ITH-2") == "2023-11-14T22:16:00.000+0000"
    assert scoped.call_count == 1
    assert api_root == f"{scoped_base}/rest/servicedeskapi"


def test_issue_updated_403_returns_none() -> None:
    with patch.object(source_operations, "validate_base_url"):
        ops = JiraServiceManagementSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, _CLOUD_CREDS
            ),
            connector_specific_config={"jira_base_url": _BASE},
        )
        session, _api_root, _site = ops._session()
        session.get = MagicMock(return_value=_response(403, {"message": "denied"}))
        assert ops.get_issue_updated("ITH-1") is None
        assert ops.get_issue_updated("ITH-2") is None


def _jsm_get(url: str, params: dict[str, str | int] | None = None, **_kwargs: Any):
    if "/rest/api/" in url and url.endswith("/issue/ITH-1"):
        return _response(403, {"message": "denied"})
    if url.endswith("/servicedesk"):
        return _response(200, _page([_desk()]))
    if url.endswith("/request"):
        return _response(200, _page([_request()]))
    if url.endswith("/request/ITH-1"):
        return _response(200, _request())
    if url.endswith("/comment"):
        return _response(200, _page([]))
    if url.endswith("/status"):
        return _response(200, _page([]))
    raise AssertionError(f"unexpected JSM request {url} {params}")


def test_requests_check_passes_when_issue_updated_is_forbidden() -> None:
    from onyx.connectors.capability_checks.models import CapabilityCheckContext
    from onyx.connectors.jira_service_management.capability_checks import (
        build_jsm_indexing_checks,
    )

    with patch.object(source_operations, "validate_base_url"):
        ops = JiraServiceManagementSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, _CLOUD_CREDS
            ),
            connector_specific_config={
                "jira_base_url": _BASE,
                "project_key": "ITH",
            },
        )
        session, _api_root, _site = ops._session()
        session.get = MagicMock(side_effect=_jsm_get)
        check = next(
            item
            for item in build_jsm_indexing_checks()
            if item.check_id == "jsm_requests"
        )
        assert (
            check.run(
                CapabilityCheckContext(
                    source=DocumentSource.JIRA_SERVICE_MANAGEMENT,
                    credential_json={},
                    connector_specific_config={
                        "jira_base_url": _BASE,
                        "project_key": "ITH",
                    },
                    source_operations=ops,
                )
            )
            is None
        )


def test_ingestion_keeps_request_when_issue_updated_is_forbidden() -> None:
    connector = _connector()
    with patch.object(source_operations, "validate_base_url"):
        ops = connector.ops
        session, _api_root, _site = ops._session()
        session.get = MagicMock(side_effect=_jsm_get)
        items, checkpoint = _run(connector)
    docs = [item for item in items if isinstance(item, Document)]
    assert [doc.metadata["key"] for doc in docs] == ["ITH-1"]
    assert checkpoint.has_more is False


def test_cloud_credential_uses_basic_auth() -> None:
    with patch.object(source_operations, "validate_base_url"):
        ops = JiraServiceManagementSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, _CLOUD_CREDS
            ),
            connector_specific_config={"jira_base_url": _BASE},
        )
        session, _, _ = ops._session()
    assert session.auth == ("bot@example.com", "token")
