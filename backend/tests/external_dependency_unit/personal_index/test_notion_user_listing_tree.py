"""Notion user listings (personal index) must not change the tree that the
content pair stored. A user listing names only parents that the user can
read, so two users with different shares give one node two different
parents (a page in a block resolves to the workspace when the user cannot
read the block). The stored structure must stay the content pair's."""

from collections.abc import Generator, Iterator
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.models import HierarchyNode as PydanticHierarchyNode
from onyx.connectors.notion.connector import NotionConnector
from onyx.db.enums import AccessType, CCPairRole
from onyx.db.hierarchy import (
    ensure_source_node_exists,
    get_hierarchy_node_by_raw_id,
    persist_hierarchy_nodes_for_cc_pair,
)
from onyx.db.models import (
    ConnectorCredentialPair,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
)
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)
from tests.unit.onyx.connectors.notion.notion_mock_helpers import (
    FakeTokenSource,
    MockNotion,
    running_mock_notion,
)

_SOURCE = DocumentSource.NOTION


def _id() -> str:
    return str(uuid4())


@pytest.fixture(scope="module")
def mock_notion() -> Iterator[MockNotion]:
    with running_mock_notion() as url:
        yield MockNotion(url)


@pytest.fixture
def pairs(
    db_session: Session,
) -> Generator[dict[CCPairRole, list[ConnectorCredentialPair]], None, None]:
    ensure_source_node_exists(db_session, _SOURCE)
    content = make_cc_pair(db_session, _SOURCE)
    users = [make_cc_pair(db_session, _SOURCE), make_cc_pair(db_session, _SOURCE)]
    content.role = CCPairRole.CONTENT
    for pair in users:
        pair.role = CCPairRole.USER
    for pair in [content, *users]:
        pair.access_type = AccessType.PERSONAL
    db_session.commit()
    yield {CCPairRole.CONTENT: [content], CCPairRole.USER: users}
    for pair in [content, *users]:
        cleanup_cc_pair(db_session, pair)


def _nodes(connector: NotionConnector) -> list[PydanticHierarchyNode]:
    return [
        item
        for batch in connector.retrieve_all_slim_docs()
        for item in batch
        if isinstance(item, PydanticHierarchyNode)
    ]


def _persist(
    db_session: Session,
    pair: ConnectorCredentialPair,
    nodes: list[PydanticHierarchyNode],
) -> None:
    persist_hierarchy_nodes_for_cc_pair(
        db_session=db_session,
        nodes=nodes,
        source=_SOURCE,
        connector_id=pair.connector_id,
        credential_id=pair.credential_id,
        new_parent_backfill=None,
        claim_only=pair.role == CCPairRole.USER,
    )


def _parent_raw_id(db_session: Session, raw_id: str) -> str | None:
    node = get_hierarchy_node_by_raw_id(db_session, raw_id, _SOURCE)
    assert node is not None
    if node.parent_id is None:
        return None
    parent = db_session.get(HierarchyNode, node.parent_id)
    return parent.raw_node_id if parent is not None else None


def test_user_listings_keep_the_content_pair_tree(
    db_session: Session,
    mock_notion: MockNotion,
    pairs: dict[CCPairRole, list[ConnectorCredentialPair]],
) -> None:
    workspace, root, column, inner, leaf = _id(), _id(), _id(), _id(), _id()
    raw_ids = [workspace, root, inner]
    mock_notion.reset()
    mock_notion.load(
        {
            "workspace": {"id": workspace, "name": "Acme"},
            "members": [
                {"id": "alice", "email": "alice@example.com"},
                {"id": "bob", "email": "bob@example.com"},
            ],
            "pages": [
                {
                    "id": root,
                    "title": "Root",
                    "text": ["Root text."],
                    "blocks": [{"id": column, "type": "column", "column": {}}],
                    "access": {"alice": "full", "bob": "full"},
                },
                {
                    # A page in a column of the root page.
                    "id": inner,
                    "title": "Inner",
                    "parent": column,
                    "text": ["Inner text."],
                    "access": {"alice": "full", "bob": "full"},
                },
                {
                    "id": leaf,
                    "title": "Leaf",
                    "parent": inner,
                    "text": ["Leaf text."],
                    "access": {"alice": "full", "bob": "full"},
                },
            ],
        }
    )
    mock_notion.connect(None, [root], kind="internal", access_token="secret_admin")
    # Alice shares only the inner page: she cannot read the column that holds
    # it, so her listing puts it under the workspace. Bob shares the root.
    alice = mock_notion.connect("alice", [inner])["access_token"]
    bob = mock_notion.connect("bob", [root])["access_token"]

    try:
        admin = NotionConnector(recursive_index_enabled=False)
        admin.load_credentials({"notion_integration_token": "secret_admin"})
        _persist(db_session, pairs[CCPairRole.CONTENT][0], _nodes(admin))
        tree = {raw_id: _parent_raw_id(db_session, raw_id) for raw_id in raw_ids}
        assert tree[inner] == root

        for pair, token in zip(pairs[CCPairRole.USER], (alice, bob), strict=True):
            user = NotionConnector(recursive_index_enabled=False)
            user.set_integration_token_source(FakeTokenSource(token))
            _persist(db_session, pair, _nodes(user))

        db_session.expire_all()
        assert {
            raw_id: _parent_raw_id(db_session, raw_id) for raw_id in raw_ids
        } == tree
    finally:
        db_session.rollback()
        node_ids = [
            node.id
            for raw_id in raw_ids
            if (node := get_hierarchy_node_by_raw_id(db_session, raw_id, _SOURCE))
        ]
        db_session.execute(
            delete(HierarchyNodeByConnectorCredentialPair).where(
                HierarchyNodeByConnectorCredentialPair.hierarchy_node_id.in_(node_ids)
            )
        )
        db_session.execute(delete(HierarchyNode).where(HierarchyNode.id.in_(node_ids)))
        db_session.commit()
