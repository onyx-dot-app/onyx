"""A personal index USER pair's listing sees only the part of the source
tree that its user can read. It adds the pair's claims and new nodes, but it
never changes the parent, name or link of a stored node or the parent of a
stored document: that would change the tree for every other reader.

The partial view comes from the mock Google Drive server: a file shared with
a user inside a folder that the user cannot read lists with no parent."""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from scripts.benchmark_google_drive_connector import start_mock_server
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.google_drive.connector import GoogleDriveConnector
from onyx.connectors.models import HierarchyNode as PydanticHierarchyNode
from onyx.connectors.models import SlimDocument
from onyx.connectors.personal_index.models import IntegrationAccessToken
from onyx.connectors.personal_index.token_source import IntegrationTokenSource
from onyx.db.document import upsert_documents
from onyx.db.enums import HierarchyNodeType
from onyx.db.hierarchy import (
    ensure_source_node_exists,
    persist_hierarchy_nodes_for_cc_pair,
)
from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
)
from onyx.document_index.document_metadata import DocumentMetadata
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)
from tests.integration.mock_services.mock_google_drive_server.mock_gdrive.patch_onyx import (
    point_onyx_at_mock,
)

SOURCE = DocumentSource.GOOGLE_DRIVE
_DRIVE = "https://www.googleapis.com/auth/drive"
_CORPUS = {
    "seed": 7,
    "num_users": 3,
    "num_groups": 0,
    "num_shared_drives": 0,
    "files_per_user": 8,
    "folders_per_container": 3,
    "share_fraction": 1.0,
    "shortcut_fraction": 0,
    "mime_weights": {"text/plain": 1.0},
}


class _Token(IntegrationTokenSource):
    def __init__(self, token: str) -> None:
        self._token = token

    @property
    def integration_id(self) -> int:
        return 1

    def get_access_token(self) -> IntegrationAccessToken:
        return IntegrationAccessToken(
            access_token=self._token,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )


def _parents(control: httpx.Client, email: str) -> dict[str, str | None]:
    """Document id -> raw parent id, as the user's listing reports them."""
    token = f"pi-ha-tree-{email}"
    control.post(
        "/_mock/tokens", json={"token": token, "email": email, "scopes": [_DRIVE]}
    ).raise_for_status()
    connector = GoogleDriveConnector(
        include_my_drives=True, include_files_shared_with_me=True
    )
    connector.set_integration_token_source(_Token(token))
    return {
        doc.id: doc.parent_hierarchy_raw_node_id
        for batch in connector.retrieve_all_slim_docs()
        for doc in batch
        if isinstance(doc, SlimDocument)
    }


@pytest.fixture(scope="module")
def drive_views() -> Iterator[tuple[str, str]]:
    """(raw parent id in the owner's view, document id) of a file whose
    reader lists it with no parent, because the reader cannot read the
    folder."""
    process, url = start_mock_server({"corpus": _CORPUS, "latency": {"enabled": False}})
    try:
        with (
            point_onyx_at_mock(url),
            httpx.Client(base_url=url, timeout=30) as control,
        ):
            control.post("/_mock/corpus", json=_CORPUS).raise_for_status()
            reader = _parents(control, "user1@onyx-mock.test")
            for owner in ("admin@onyx-mock.test", "user2@onyx-mock.test"):
                owner_view = _parents(control, owner)
                for doc_id, parent in owner_view.items():
                    if (
                        doc_id in reader
                        and reader[doc_id] is None
                        and parent is not None
                    ):
                        yield parent, doc_id
                        return
        pytest.fail("The corpus has no file shared into a folder the reader lacks")
    finally:
        process.terminate()
        process.wait(timeout=30)


@pytest.fixture
def pairs(
    db_session: Session,
) -> Iterator[tuple[ConnectorCredentialPair, ConnectorCredentialPair]]:
    """(content pair, user pair). Only the claim_only flag tells them apart
    in the write path."""
    content = make_cc_pair(db_session, SOURCE)
    user = make_cc_pair(db_session, SOURCE)
    tag = uuid4().hex[:8]
    created_raw_ids: list[str] = []
    db_session.info["pi_ha_tag"] = tag
    db_session.info["pi_ha_raw_ids"] = created_raw_ids
    try:
        yield content, user
    finally:
        db_session.rollback()
        node_ids = list(
            db_session.scalars(
                select(HierarchyNode.id).where(
                    HierarchyNode.source == SOURCE,
                    HierarchyNode.raw_node_id.in_(created_raw_ids),
                )
            )
        )
        cleanup_cc_pair(db_session, user)
        cleanup_cc_pair(db_session, content)
        db_session.execute(
            delete(HierarchyNodeByConnectorCredentialPair).where(
                HierarchyNodeByConnectorCredentialPair.hierarchy_node_id.in_(node_ids)
            )
        )
        db_session.execute(delete(HierarchyNode).where(HierarchyNode.id.in_(node_ids)))
        db_session.commit()


def _raw(db_session: Session, raw_id: str) -> str:
    tagged = f"{raw_id}-{db_session.info['pi_ha_tag']}"
    db_session.info["pi_ha_raw_ids"].append(tagged)
    return tagged


def _folder(raw_id: str, name: str, raw_parent_id: str | None) -> PydanticHierarchyNode:
    return PydanticHierarchyNode(
        raw_node_id=raw_id,
        raw_parent_id=raw_parent_id,
        display_name=name,
        link=f"https://drive.google.com/drive/folders/{raw_id}",
        node_type=HierarchyNodeType.FOLDER,
    )


def _persist(
    db_session: Session,
    pair: ConnectorCredentialPair,
    nodes: list[PydanticHierarchyNode],
    *,
    claim_only: bool,
) -> list[HierarchyNode]:
    return persist_hierarchy_nodes_for_cc_pair(
        db_session=db_session,
        nodes=nodes,
        source=SOURCE,
        connector_id=pair.connector_id,
        credential_id=pair.credential_id,
        new_parent_backfill=None,
        claim_only=claim_only,
    )


def _claimed(db_session: Session, pair: ConnectorCredentialPair) -> set[str]:
    return set(
        db_session.scalars(
            select(HierarchyNode.raw_node_id)
            .join(HierarchyNodeByConnectorCredentialPair)
            .where(
                HierarchyNodeByConnectorCredentialPair.connector_id
                == pair.connector_id,
                HierarchyNodeByConnectorCredentialPair.credential_id
                == pair.credential_id,
            )
        )
    )


def test_a_users_listing_does_not_move_a_shared_document(
    db_session: Session,
    pairs: tuple[ConnectorCredentialPair, ConnectorCredentialPair],
    drive_views: tuple[str, str],
) -> None:
    """The reader lists the file with no parent, so the reader's view puts
    it under the source root. The content pair's parent stays."""
    content, user = pairs
    owner_parent, drive_doc_id = drive_views
    folder = _persist(
        db_session,
        content,
        [_folder(_raw(db_session, owner_parent), "Owner folder", None)],
        claim_only=False,
    )[0]
    source_root = ensure_source_node_exists(db_session, SOURCE)
    doc_id = f"{drive_doc_id}#{db_session.info['pi_ha_tag']}"

    def _write(
        pair: ConnectorCredentialPair, parent_id: int, keep_existing_parent: bool
    ) -> None:
        upsert_documents(
            db_session,
            [
                DocumentMetadata(
                    connector_id=pair.connector_id,
                    credential_id=pair.credential_id,
                    document_id=doc_id,
                    semantic_identifier="shared file",
                    first_link=drive_doc_id,
                    parent_hierarchy_node_id=parent_id,
                )
            ],
            source=SOURCE,
            keep_existing_parent=keep_existing_parent,
        )
        db_session.commit()

    try:
        _write(content, folder.id, keep_existing_parent=False)
        _write(user, source_root.id, keep_existing_parent=True)
        stored = db_session.get(Document, doc_id)
        assert stored is not None
        db_session.refresh(stored)
        assert stored.parent_hierarchy_node_id == folder.id
    finally:
        db_session.execute(delete(Document).where(Document.id == doc_id))
        db_session.commit()


def test_a_users_listing_does_not_rewrite_a_stored_node(
    db_session: Session,
    pairs: tuple[ConnectorCredentialPair, ConnectorCredentialPair],
) -> None:
    """User B sees folder Q but not its parent P, so B's listing reports Q
    under the root, with another name. Q keeps the content pair's parent and
    name, and B's pair claims Q."""
    content, user = pairs
    parent_raw = _raw(db_session, "parent")
    child_raw = _raw(db_session, "child")
    _persist(
        db_session,
        content,
        [
            _folder(parent_raw, "Team folder", None),
            _folder(child_raw, "Plans", parent_raw),
        ],
        claim_only=False,
    )
    db_session.commit()

    _persist(
        db_session,
        user,
        [_folder(child_raw, "Plans (shared with me)", None)],
        claim_only=True,
    )
    db_session.commit()

    db_session.expire_all()
    parent = db_session.scalars(
        select(HierarchyNode).where(HierarchyNode.raw_node_id == parent_raw)
    ).one()
    child = db_session.scalars(
        select(HierarchyNode).where(HierarchyNode.raw_node_id == child_raw)
    ).one()
    assert child.parent_id == parent.id
    assert child.display_name == "Plans"
    assert _claimed(db_session, user) == {child_raw}

    # The same listing from a pair that is not a USER pair moves the node.
    _persist(
        db_session,
        content,
        [_folder(child_raw, "Plans (moved)", None)],
        claim_only=False,
    )
    db_session.commit()
    db_session.refresh(child)
    assert child.parent_id != parent.id
    assert child.display_name == "Plans (moved)"


def test_a_users_listing_fills_a_stub_and_adds_new_nodes(
    db_session: Session,
    pairs: tuple[ConnectorCredentialPair, ConnectorCredentialPair],
) -> None:
    """A STUB holds no data of any reader, so the user's listing fills it.
    A node that no pair stored yet is inserted."""
    _content, user = pairs
    stub_raw = _raw(db_session, "stub")
    new_raw = _raw(db_session, "new")
    _persist(db_session, user, [_folder(new_raw, "New", stub_raw)], claim_only=True)
    db_session.commit()
    stub = db_session.scalars(
        select(HierarchyNode).where(HierarchyNode.raw_node_id == stub_raw)
    ).one()
    assert stub.node_type == HierarchyNodeType.STUB

    _persist(db_session, user, [_folder(stub_raw, "Filled", None)], claim_only=True)
    db_session.commit()
    db_session.refresh(stub)
    assert stub.node_type == HierarchyNodeType.FOLDER
    assert stub.display_name == "Filled"
