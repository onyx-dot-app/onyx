"""The personal index re-check of the Notion connector (N4), against the
mock Notion server."""

import time

import pytest

from onyx.background.indexing.listing_only import connector_can_list_only
from onyx.connectors.exceptions import CredentialExpiredError
from onyx.connectors.notion import connector as notion_connector
from onyx.connectors.notion.connector import NotionConnector
from onyx.connectors.personal_index.models import AccessResult, DocumentAccessCheck
from tests.unit.onyx.connectors.notion.notion_mock_helpers import (
    FakeTokenSource,
    MockNotion,
)

_WORKSPACE = "40000000-0000-4000-8000-0000000000aa"
_SHARED = "40000000-0000-4000-8000-000000000001"
_CHILD = "40000000-0000-4000-8000-000000000002"
_NOT_SHARED = "40000000-0000-4000-8000-000000000003"
_TRASHED = "40000000-0000-4000-8000-000000000004"
_DATABASE = "40000000-0000-4000-8000-0000000000d1"
_HIDDEN_DATABASE = "40000000-0000-4000-8000-0000000000d2"
_FULL = "full"

_CORPUS = {
    "workspace": {"id": _WORKSPACE, "name": "Acme"},
    "members": [{"id": "alice", "email": "alice@example.com"}],
    "databases": [
        {
            "id": _DATABASE,
            "title": "Tasks",
            "parent": _SHARED,
            "access": {"alice": _FULL},
        },
        {"id": _HIDDEN_DATABASE, "title": "Hidden", "access": {"alice": _FULL}},
    ],
    "pages": [
        {"id": _SHARED, "title": "Shared", "access": {"alice": _FULL}},
        {"id": _CHILD, "title": "Child", "parent": _SHARED, "access": {"alice": _FULL}},
        {"id": _NOT_SHARED, "title": "Not shared", "access": {"alice": _FULL}},
        {
            "id": _TRASHED,
            "title": "Trashed",
            "parent": _SHARED,
            "access": {"alice": _FULL},
            "in_trash": True,
        },
    ],
}


def _checks(*ids: str) -> list[DocumentAccessCheck]:
    return [DocumentAccessCheck(document_id=object_id) for object_id in ids]


def _connector(token: str) -> NotionConnector:
    connector = NotionConnector(recursive_index_enabled=False)
    connector.set_integration_token_source(FakeTokenSource(token))
    return connector


@pytest.fixture
def alice_token(mock_notion: MockNotion) -> str:
    mock_notion.load(_CORPUS)
    notion_connector._recheck_pauses.clear()
    return mock_notion.connect("alice", [_SHARED])["access_token"]


def test_notion_user_pairs_can_list_only() -> None:
    assert connector_can_list_only(NotionConnector())


def test_documents_map_to_granted_and_revoked(alice_token: str) -> None:
    results = _connector(alice_token).check_document_access(
        _checks(_SHARED, _CHILD, _NOT_SHARED, _TRASHED, _DATABASE)
    )

    assert results == {
        _SHARED: AccessResult.GRANTED,
        _CHILD: AccessResult.GRANTED,
        _NOT_SHARED: AccessResult.REVOKED,
        _TRASHED: AccessResult.REVOKED,
        _DATABASE: AccessResult.GRANTED,
    }


def test_unreadable_nodes_are_never_granted(
    mock_notion: MockNotion, alice_token: str
) -> None:
    connector = _connector(alice_token)

    results = connector.check_hierarchy_node_access(
        [_WORKSPACE, _SHARED, _NOT_SHARED, _HIDDEN_DATABASE]
    )
    assert results == {
        _WORKSPACE: AccessResult.GRANTED,
        _SHARED: AccessResult.GRANTED,
        _NOT_SHARED: AccessResult.REVOKED,
        _HIDDEN_DATABASE: AccessResult.REVOKED,
    }

    # Errors give no answer (UNKNOWN), never GRANTED.
    mock_notion.faults(
        {"path_regex": "/v1/(blocks|pages|databases)/", "status": 500, "count": None}
    )
    errors = _connector(alice_token).check_hierarchy_node_access(
        [_NOT_SHARED, _HIDDEN_DATABASE, _SHARED]
    )
    assert all(result != AccessResult.GRANTED for result in errors.values())


def test_other_workspace_node_is_not_granted(alice_token: str) -> None:
    other_workspace = "50000000-0000-4000-8000-0000000000aa"

    results = _connector(alice_token).check_hierarchy_node_access([other_workspace])

    assert results.get(other_workspace) != AccessResult.GRANTED


def test_page_route_answers_when_the_blocks_route_refuses_pages(
    mock_notion: MockNotion, alice_token: str
) -> None:
    mock_notion.settings(blocks_endpoint_for_pages_and_databases=False)

    results = _connector(alice_token).check_document_access(
        _checks(_SHARED, _DATABASE, _NOT_SHARED)
    )

    assert results == {
        _SHARED: AccessResult.GRANTED,
        _DATABASE: AccessResult.GRANTED,
        _NOT_SHARED: AccessResult.REVOKED,
    }


def test_refused_token_raises(mock_notion: MockNotion, alice_token: str) -> None:
    mock_notion.revoke(alice_token)

    with pytest.raises(CredentialExpiredError):
        _connector(alice_token).check_document_access(_checks(_SHARED))


def test_answers_before_the_deadline_with_what_it_has(
    mock_notion: MockNotion, alice_token: str
) -> None:
    mock_notion.faults(
        {
            "path_regex": f"/v1/blocks/{_CHILD}$",
            "status": 200,
            "delay_s": 3,
            "count": None,
        }
    )
    deadline = time.monotonic() + 0.8

    results = _connector(alice_token).check_document_access(
        _checks(_SHARED, _CHILD), deadline_monotonic=deadline
    )

    assert time.monotonic() < deadline
    assert results[_SHARED] == AccessResult.GRANTED
    assert results.get(_CHILD, AccessResult.UNKNOWN) == AccessResult.UNKNOWN


def test_rate_limit_pauses_the_connection(
    mock_notion: MockNotion, alice_token: str
) -> None:
    mock_notion.faults({"status": 429, "retry_after_s": 30, "count": 1})

    first = _connector(alice_token).check_document_access(_checks(_SHARED))
    mock_notion.reset_stats()
    second = _connector(alice_token).check_document_access(_checks(_SHARED, _CHILD))

    assert first == {}
    assert second == {}
    assert mock_notion.stats(alice_token)["total"] == 0
