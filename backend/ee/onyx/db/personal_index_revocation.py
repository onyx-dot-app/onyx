"""Reads and writes of the personal index revoke tasks."""

from collections.abc import Collection

from pydantic import BaseModel
from sqlalchemy import and_, delete, exists, select
from sqlalchemy.orm import Session

from onyx.db.enums import AccessType
from onyx.db.models import (
    ConnectorCredentialPair,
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


class SyncDocumentForRecheck(BaseModel):
    document_id: str


def _names_user(
    external_user_emails: Collection[str] | None, user_emails: Collection[str]
) -> bool:
    lowered = {email.lower() for email in user_emails}
    return any(email.lower() in lowered for email in external_user_emails or ())


def get_sync_grant_documents_for_recheck(
    db_session: Session,
    connector_id: int,
    document_ids: Collection[str],
    user_emails: Collection[str],
) -> list[SyncDocumentForRecheck]:
    """The documents of ``document_ids`` that a perm-synced pair of the
    connector holds and whose ``external_user_emails`` still names one of
    ``user_emails`` (case ignored), with what the re-check request needs."""
    if not document_ids or not user_emails:
        return []
    pair_doc = DocumentByConnectorCredentialPair
    held_by_synced_pair = exists().where(
        pair_doc.id == Document.id,
        pair_doc.connector_id == connector_id,
        ConnectorCredentialPair.connector_id == pair_doc.connector_id,
        ConnectorCredentialPair.credential_id == pair_doc.credential_id,
        ConnectorCredentialPair.access_type.in_(AccessType.perm_synced_types()),
    )
    rows = db_session.execute(
        select(Document.id, Document.external_user_emails)
        .where(Document.id.in_(list(document_ids)), held_by_synced_pair)
        .order_by(Document.id)
    ).all()
    return [
        SyncDocumentForRecheck(document_id=document_id)
        for document_id, external_user_emails in rows
        if _names_user(external_user_emails, user_emails)
    ]


def remove_user_emails_from_documents__no_commit(
    db_session: Session,
    document_ids: Collection[str],
    user_emails: Collection[str],
) -> list[str]:
    """Removes every email of ``user_emails`` (case ignored) from each
    document's ``external_user_emails``, under a row lock taken in id order.
    Returns the IDs of the documents that changed. Writes only this column:
    ``upsert_document_external_perms`` replaces the whole access set."""
    if not document_ids or not user_emails:
        return []
    lowered = {email.lower() for email in user_emails}
    documents = db_session.scalars(
        select(Document)
        .where(Document.id.in_(list(document_ids)))
        .order_by(Document.id)
        .with_for_update()
    ).all()
    changed: list[str] = []
    for document in documents:
        current = document.external_user_emails or []
        kept = [email for email in current if email.lower() not in lowered]
        if len(kept) != len(current):
            document.external_user_emails = kept
            changed.append(document.id)
    db_session.flush()
    return changed
