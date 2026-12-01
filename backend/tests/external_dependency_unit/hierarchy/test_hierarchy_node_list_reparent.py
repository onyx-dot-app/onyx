"""A user who can read a folder but not the site or folder above it gets the
folder under the source root, flagged, and never gets the parent."""

from collections.abc import Generator
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.db.enums import HierarchyNodeType
from onyx.db.hierarchy import get_source_hierarchy_node
from onyx.db.models import HierarchyNode, User
from onyx.server.features.hierarchy.api import list_accessible_hierarchy_nodes
from onyx.server.features.hierarchy.models import HierarchyNodeSummary

pytestmark = pytest.mark.usefixtures("enable_ee")

_FOLDER_GROUP = "folder-readers"
_SITE_GROUP = "site-members"


class Tree(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    root_id: int
    site: HierarchyNode
    drive: HierarchyNode
    folder: HierarchyNode
    subfolder: HierarchyNode
    sibling: HierarchyNode


def _tree(db_session: Session, source: DocumentSource) -> Tree:
    """root -> site -> drive -> folder -> subfolder, and a sibling folder.
    Only the folder and its subfolder grant the folder group."""
    root = get_source_hierarchy_node(db_session, source)
    assert root is not None
    tag = uuid4().hex[:8]

    def add(
        name: str,
        node_type: HierarchyNodeType,
        parent_id: int,
        group_ids: list[str],
    ) -> HierarchyNode:
        node = HierarchyNode(
            raw_node_id=f"{name}_{tag}",
            display_name=f"{name} {tag}",
            source=source,
            node_type=node_type,
            parent_id=parent_id,
            is_public=False,
            external_user_group_ids=[f"{source.value}_{g}" for g in group_ids],
        )
        db_session.add(node)
        db_session.flush()
        return node

    site = add("site", HierarchyNodeType.SITE, root.id, [_SITE_GROUP])
    drive = add("drive", HierarchyNodeType.DRIVE, site.id, [_SITE_GROUP])
    folder = add(
        "folder", HierarchyNodeType.FOLDER, drive.id, [_SITE_GROUP, _FOLDER_GROUP]
    )
    subfolder = add(
        "subfolder", HierarchyNodeType.FOLDER, folder.id, [_SITE_GROUP, _FOLDER_GROUP]
    )
    sibling = add("sibling", HierarchyNodeType.FOLDER, drive.id, [_SITE_GROUP])
    return Tree(
        root_id=root.id,
        site=site,
        drive=drive,
        folder=folder,
        subfolder=subfolder,
        sibling=sibling,
    )


@pytest.fixture
def sharepoint_tree(db_session: Session) -> Generator[Tree, None, None]:
    tree = _tree(db_session, DocumentSource.SHAREPOINT)
    yield tree
    for node in (tree.subfolder, tree.folder, tree.sibling, tree.drive, tree.site):
        db_session.delete(node)
    db_session.commit()


def _list(
    db_session: Session, source: DocumentSource, group_ids: list[str]
) -> dict[int, HierarchyNodeSummary]:
    user = cast(User, SimpleNamespace(id=uuid4(), email=f"{uuid4().hex}@example.com"))
    with patch(
        "onyx.server.features.hierarchy.api.get_user_external_group_ids",
        return_value=[f"{source.value}_{g}" for g in group_ids],
    ):
        response = list_accessible_hierarchy_nodes(
            source=source, user=user, db_session=db_session
        )
    return {node.id: node for node in response.nodes}


def test_folder_reader_gets_the_folder_under_the_root(
    db_session: Session, sharepoint_tree: Tree
) -> None:
    tree = sharepoint_tree
    nodes = _list(db_session, DocumentSource.SHAREPOINT, [_FOLDER_GROUP])

    folder = nodes[tree.folder.id]
    assert folder.parent_id == tree.root_id
    assert folder.parent_hidden is True
    # The subfolder's parent is listed, so it stays in place.
    subfolder = nodes[tree.subfolder.id]
    assert subfolder.parent_id == tree.folder.id
    assert subfolder.parent_hidden is False
    for hidden in (tree.site, tree.drive, tree.sibling):
        assert hidden.id not in nodes


def test_site_member_gets_every_node_in_place(
    db_session: Session, sharepoint_tree: Tree
) -> None:
    tree = sharepoint_tree
    nodes = _list(db_session, DocumentSource.SHAREPOINT, [_SITE_GROUP])

    for node in (tree.site, tree.drive, tree.folder, tree.subfolder, tree.sibling):
        assert nodes[node.id].parent_id == node.parent_id
        assert nodes[node.id].parent_hidden is False


def test_every_source_reparents_the_same_way(db_session: Session) -> None:
    """A Drive folder shared with the user shows like a "shared with me" item."""
    tree = _tree(db_session, DocumentSource.GOOGLE_DRIVE)
    try:
        nodes = _list(db_session, DocumentSource.GOOGLE_DRIVE, [_FOLDER_GROUP])

        assert nodes[tree.folder.id].parent_id == tree.root_id
        assert nodes[tree.folder.id].parent_hidden is True
        assert tree.drive.id not in nodes
    finally:
        for node in (tree.subfolder, tree.folder, tree.sibling, tree.drive, tree.site):
            db_session.delete(node)
        db_session.commit()
