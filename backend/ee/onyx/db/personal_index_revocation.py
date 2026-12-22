"""Reads and writes of the personal index revoke tasks."""

from collections.abc import Collection

from pydantic import BaseModel
from sqlalchemy import and_, delete, select
from sqlalchemy.orm import Session

from onyx.db.models import (
    Document,
    DocumentByConnectorCredentialPair,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
)


class PairDocumentForRecheck(BaseModel):
    document_id: str
    held_by_pair: bool
    parent_hierarchy_node_id: int | None


def get_pair_documents_for_recheck(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    document_ids: Collection[str],
) -> list[PairDocumentForRecheck]:
    """The documents of ``document_ids`` that exist, whether the pair still
    holds each, and what the re-check request needs."""
    if not document_ids:
        return []
    pair_doc = DocumentByConnectorCredentialPair
    rows = db_session.execute(
        select(
            Document.id,
            Document.parent_hierarchy_node_id,
            pair_doc.id.is_not(None),
        )
        .outerjoin(
            pair_doc,
            and_(
                pair_doc.id == Document.id,
                pair_doc.connector_id == connector_id,
                pair_doc.credential_id == credential_id,
            ),
        )
        .where(Document.id.in_(list(document_ids)))
        .order_by(Document.id)
    ).all()
    return [
        PairDocumentForRecheck(
            document_id=document_id,
            held_by_pair=held_by_pair,
            parent_hierarchy_node_id=parent_id,
        )
        for document_id, parent_id, held_by_pair in rows
    ]


def get_pair_claimed_raw_node_ids(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    hierarchy_node_ids: Collection[int],
) -> dict[int, str]:
    """Node id -> raw node id, for the nodes of ``hierarchy_node_ids`` that
    the pair still claims."""
    if not hierarchy_node_ids:
        return {}
    link = HierarchyNodeByConnectorCredentialPair
    rows = db_session.execute(
        select(HierarchyNode.id, HierarchyNode.raw_node_id)
        .join(link, link.hierarchy_node_id == HierarchyNode.id)
        .where(
            link.connector_id == connector_id,
            link.credential_id == credential_id,
            HierarchyNode.id.in_(list(hierarchy_node_ids)),
        )
    ).tuples()
    return dict(rows.all())


def remove_pair_node_claims__no_commit(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    hierarchy_node_ids: Collection[int],
) -> None:
    if not hierarchy_node_ids:
        return
    link = HierarchyNodeByConnectorCredentialPair
    db_session.execute(
        delete(link).where(
            link.connector_id == connector_id,
            link.credential_id == credential_id,
            link.hierarchy_node_id.in_(list(hierarchy_node_ids)),
        )
    )
