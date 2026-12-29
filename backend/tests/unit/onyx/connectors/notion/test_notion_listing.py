"""The slim listing of a personal index user pair (N5), against the mock
Notion server."""

import pytest

from onyx.connectors.models import (
    HierarchyNode,
    SlimDocument,
    SlimDocumentStub,
)
from onyx.connectors.notion import connector as notion_connector
from onyx.connectors.notion.connector import NotionConnector
from onyx.connectors.notion.models import (
    NotionListingCheckpoint,
    NotionListingPhase,
)
from onyx.connectors.notion.source_operations import NotionApiError
from onyx.db.enums import HierarchyNodeType
from tests.unit.onyx.connectors.notion.notion_mock_helpers import (
    FakeTokenSource,
    MockNotion,
)

_ROOT = "10000000-0000-4000-8000-000000000001"
_CHILD = "10000000-0000-4000-8000-000000000002"
_IN_COLUMN = "10000000-0000-4000-8000-000000000003"
_COLUMN = "10000000-0000-4000-8000-0000000000c1"
_DATABASE = "10000000-0000-4000-8000-0000000000d1"
_ROW = "10000000-0000-4000-8000-000000000004"
_HIDDEN_PARENT = "10000000-0000-4000-8000-000000000005"
_UNDER_HIDDEN = "10000000-0000-4000-8000-000000000006"
_NOT_SHARED = "10000000-0000-4000-8000-000000000007"
_TRASHED = "10000000-0000-4000-8000-000000000008"
_FULL = "full"
_WORKSPACE = "aaaaaaaa-0000-4000-8000-000000000000"

_CORPUS = {
    "workspace": {"id": "aaaaaaaa-0000-4000-8000-000000000000", "name": "Acme"},
    "members": [{"id": "alice", "email": "alice@example.com"}],
    "databases": [
        {"id": _DATABASE, "title": "Tasks", "parent": _ROOT, "access": {"alice": _FULL}}
    ],
    "pages": [
        {
            "id": _ROOT,
            "title": "Root",
            "access": {"alice": _FULL},
            "blocks": [{"id": _COLUMN, "type": "column", "column": {}}],
        },
        {"id": _CHILD, "title": "Child", "parent": _ROOT, "access": {"alice": _FULL}},
        {
            "id": _IN_COLUMN,
            "title": "In a column",
            "parent": _COLUMN,
            "access": {"alice": _FULL},
        },
        {"id": _ROW, "title": "Row", "parent": _DATABASE, "access": {"alice": _FULL}},
        {"id": _HIDDEN_PARENT, "title": "Hidden parent", "access": {"alice": _FULL}},
        {
            "id": _UNDER_HIDDEN,
            "title": "Under hidden",
            "parent": _HIDDEN_PARENT,
            "access": {"alice": _FULL},
        },
        {"id": _NOT_SHARED, "title": "Not shared", "access": {"alice": _FULL}},
        {
            "id": _TRASHED,
            "title": "Trashed",
            "parent": _ROOT,
            "access": {"alice": _FULL},
            "in_trash": True,
        },
    ],
}


def _user_connector(token: str) -> NotionConnector:
    connector = NotionConnector(recursive_index_enabled=False)
    connector.set_integration_token_source(FakeTokenSource(token))
    return connector


def _list_all(
    connector: NotionConnector, checkpoint: NotionListingCheckpoint | None = None
) -> tuple[list[SlimDocumentStub], list[HierarchyNode], int]:
    """Runs the listing to the end, one call at a time, through a JSON round
    trip of each checkpoint, as docfetching does."""
    stubs: list[SlimDocumentStub] = []
    nodes: list[HierarchyNode] = []
    calls = 0
    checkpoint = checkpoint or connector.build_dummy_checkpoint()
    while checkpoint.has_more:
        calls += 1
        output = connector.retrieve_slim_docs_from_checkpoint(0, 0, checkpoint)
        while True:
            try:
                item = next(output)
            except StopIteration as stop:
                checkpoint = connector.validate_checkpoint_json(
                    stop.value.model_dump_json()
                )
                break
            if isinstance(item, SlimDocumentStub):
                stubs.append(item)
            elif isinstance(item, HierarchyNode):
                nodes.append(item)
    return stubs, nodes, calls


@pytest.fixture
def alice_token(mock_notion: MockNotion) -> str:
    mock_notion.load(_CORPUS)
    connection = mock_notion.connect("alice", [_ROOT, _UNDER_HIDDEN])
    return connection["access_token"]


def test_listing_yields_the_shared_pages_with_their_parents(alice_token: str) -> None:
    stubs, nodes, _ = _list_all(_user_connector(alice_token))

    parents = {stub.id: stub.parent_hierarchy_raw_node_id for stub in stubs}
    assert parents == {
        _ROOT: "aaaaaaaa-0000-4000-8000-000000000000",
        _CHILD: _ROOT,
        # A page in a block has the page that holds the block as parent.
        _IN_COLUMN: _ROOT,
        _ROW: _DATABASE,
        # The parent page is not shared: the document keeps it as parent,
        # but the listing yields no node for it.
        _UNDER_HIDDEN: _HIDDEN_PARENT,
    }
    assert all(stub.doc_updated_at is not None for stub in stubs)

    by_id = {node.raw_node_id: node for node in nodes}
    assert set(by_id) == {"aaaaaaaa-0000-4000-8000-000000000000", _DATABASE, _ROOT}
    assert by_id[_DATABASE].node_type == HierarchyNodeType.DATABASE
    assert by_id[_DATABASE].raw_parent_id == _ROOT
    assert by_id[_ROOT].node_type == HierarchyNodeType.PAGE
    assert by_id[_ROOT].display_name == "Root"


def test_listing_resumes_from_each_checkpoint(
    alice_token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notion_connector, "_LISTING_PAGE_SIZE", 2)
    stubs, _, calls = _list_all(_user_connector(alice_token))

    # One workspace call, one data source page, three page pages of two.
    assert calls == 5
    assert len(stubs) == len({stub.id for stub in stubs}) == 5


def test_refused_cursor_starts_the_phase_again(alice_token: str) -> None:
    checkpoint = NotionListingCheckpoint(
        has_more=True, phase=NotionListingPhase.PAGES, cursor="not-a-cursor"
    )
    connector = _user_connector(alice_token)
    connector.workspace_id = "aaaaaaaa-0000-4000-8000-000000000000"

    stubs, _, _ = _list_all(connector, checkpoint)

    assert {stub.id for stub in stubs} == {
        _ROOT,
        _CHILD,
        _IN_COLUMN,
        _ROW,
        _UNDER_HIDDEN,
    }


def test_slim_retrieval_uses_the_listing_and_reads_no_blocks(
    mock_notion: MockNotion, alice_token: str
) -> None:
    mock_notion.reset_stats()
    batches = list(_user_connector(alice_token).retrieve_all_slim_docs())

    ids = {
        item.id for batch in batches for item in batch if isinstance(item, SlimDocument)
    }
    assert ids == {_ROOT, _CHILD, _IN_COLUMN, _ROW, _UNDER_HIDDEN}
    by_route = mock_notion.stats(alice_token)["by_route"]
    assert not any("children" in route for route in by_route)


def test_admin_parent_of_a_page_in_a_block_matches_the_listing(
    mock_notion: MockNotion,
) -> None:
    mock_notion.load(_CORPUS)
    mock_notion.connect(None, [_ROOT], kind="internal", access_token="secret_admin")
    connector = NotionConnector(recursive_index_enabled=False)
    connector.load_credentials({"notion_integration_token": "secret_admin"})
    connector.workspace_id = "aaaaaaaa-0000-4000-8000-000000000000"

    # A run that reads the page before the page that holds its block.
    assert (
        connector._get_parent_raw_id(
            {"type": "block_id", "block_id": _COLUMN}, page_id=_IN_COLUMN
        )
        == _ROOT
    )


@pytest.mark.parametrize("status", [403, 404])
def test_database_that_the_user_cannot_read_gets_no_claim(
    mock_notion: MockNotion, alice_token: str, status: int
) -> None:
    mock_notion.faults(
        {
            "path_regex": f"/v1/databases/{_DATABASE}$",
            "status": status,
            "code": "object_not_found" if status == 404 else "forbidden",
            "count": None,
        }
    )

    stubs, nodes, _ = _list_all(_user_connector(alice_token))

    assert _DATABASE not in {node.raw_node_id for node in nodes}
    # The row keeps the database as parent, as the content pair stores it.
    assert {stub.id: stub.parent_hierarchy_raw_node_id for stub in stubs}[
        _ROW
    ] == _DATABASE


def test_database_read_error_fails_the_listing_call(
    mock_notion: MockNotion, alice_token: str
) -> None:
    mock_notion.faults(
        {"path_regex": f"/v1/databases/{_DATABASE}$", "status": 500, "count": None}
    )

    with pytest.raises(NotionApiError) as error:
        _list_all(_user_connector(alice_token))
    assert error.value.status_code == 500


def test_parent_page_that_the_user_cannot_read_gets_no_claim(
    mock_notion: MockNotion, alice_token: str
) -> None:
    mock_notion.faults(
        {
            "path_regex": f"/v1/pages/{_ROOT}$",
            "status": 403,
            "code": "forbidden",
            "count": None,
        }
    )

    _, nodes, _ = _list_all(_user_connector(alice_token))

    assert _ROOT not in {node.raw_node_id for node in nodes}


def test_shared_database_under_an_unshared_page_claims_only_the_database(
    mock_notion: MockNotion,
) -> None:
    mock_notion.load(_CORPUS)
    # Alice shares only the database, not the page that holds it.
    token = mock_notion.connect("alice", [_DATABASE])["access_token"]

    stubs, nodes, _ = _list_all(_user_connector(token))

    by_id = {node.raw_node_id: node for node in nodes}
    # The hidden page gets no node. The database keeps its real parent: the
    # framework never lets a user pair change a stored node.
    assert set(by_id) == {_WORKSPACE, _DATABASE}
    assert by_id[_DATABASE].raw_parent_id == _ROOT
    assert {stub.id for stub in stubs} == {_ROW}


def test_each_node_follows_its_parent(alice_token: str) -> None:
    _, nodes, _ = _list_all(_user_connector(alice_token))

    all_ids = {node.raw_node_id for node in nodes}
    yielded: set[str] = set()
    for node in nodes:
        if node.raw_parent_id in all_ids:
            assert node.raw_parent_id in yielded
        yielded.add(node.raw_node_id)
