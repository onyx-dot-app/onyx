from collections.abc import Mapping, Sequence
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

from onyx.access.models import ExternalAccess
from onyx.access.utils import build_ext_group_names_for_storage
from onyx.configs.constants import DocumentSource
from onyx.db.document import get_onedrive_permission_owned_doc_ids
from onyx.db.models import Document as DbDocument
from onyx.db.models import User


def _set_external_perms__no_commit(
    db_session: Session,
    documents: Sequence[DbDocument],
    access_by_doc_id: Mapping[str, ExternalAccess],
    source_type: DocumentSource,
) -> bool:
    """Replaces the external access of these locked documents where it differs.
    Returns whether a document changed."""
    onedrive_owned_doc_ids = (
        get_onedrive_permission_owned_doc_ids(db_session, [doc.id for doc in documents])
        if source_type == DocumentSource.SHAREPOINT and documents
        else set()
    )

    any_changed = False
    for document in documents:
        if document.id in onedrive_owned_doc_ids:
            continue
        access = access_by_doc_id[document.id]
        group_ids = build_ext_group_names_for_storage(
            access.external_user_group_ids, source_type
        )
        if (
            access.external_user_emails == set(document.external_user_emails or [])
            and group_ids == set(document.external_user_group_ids or [])
            and access.is_public == document.is_public
        ):
            continue
        document.external_user_emails = list(access.external_user_emails)
        document.external_user_group_ids = list(group_ids)
        document.is_public = access.is_public
        document.last_modified = datetime.now(timezone.utc)
        any_changed = True
    return any_changed


def update_ready_documents_external_perms(
    db_session: Session,
    access_by_doc_id: Mapping[str, ExternalAccess],
    source_type: DocumentSource,
) -> set[str]:
    """Sets the permissions of many documents in one transaction, and returns
    the ids of the documents it handled.

    It leaves out a document that does not exist, that another transaction has
    locked, or that names an email without a user. It never waits for a document
    lock while it holds others, so it cannot deadlock with indexing, which locks
    documents in the order of its own batch."""
    emails = {
        email.lower()
        for access in access_by_doc_id.values()
        for email in access.external_user_emails
    }
    # Stored emails are always lowercase (the ensure_lowercase_email check).
    known_emails = set(
        db_session.scalars(
            select(User.email).where(  # ty: ignore[no-matching-overload]
                User.email.in_(emails)  # ty: ignore[unresolved-attribute]
            )
        )
    )
    ready_doc_ids = [
        doc_id
        for doc_id, access in access_by_doc_id.items()
        if all(email.lower() in known_emails for email in access.external_user_emails)
    ]
    documents = db_session.scalars(
        select(DbDocument)
        .options(
            load_only(
                DbDocument.external_user_emails,
                DbDocument.external_user_group_ids,
                DbDocument.is_public,
            )
        )
        .where(DbDocument.id.in_(ready_doc_ids))
        .with_for_update(skip_locked=True)
    ).all()

    if _set_external_perms__no_commit(
        db_session, documents, access_by_doc_id, source_type
    ):
        db_session.commit()
    return {document.id for document in documents}


def upsert_document_external_perms(
    db_session: Session,
    doc_id: str,
    external_access: ExternalAccess,
    source_type: DocumentSource,
) -> bool:
    """
    This sets the permissions for a document in postgres. Returns True if the
    a new document was created, False otherwise.
    NOTE: this will replace any existing external access, it will not do a union
    """
    document = db_session.scalar(
        select(DbDocument).where(DbDocument.id == doc_id).with_for_update()
    )

    if not document:
        # If the document does not exist, still store the external access
        # So that if the document is added later, the external access is already stored
        # The upsert function in the indexing pipeline does not overwrite the permissions fields
        document = DbDocument(
            id=doc_id,
            semantic_id="",
            external_user_emails=external_access.external_user_emails,
            external_user_group_ids=build_ext_group_names_for_storage(
                external_access.external_user_group_ids, source_type
            ),
            is_public=external_access.is_public,
        )
        db_session.add(document)
        db_session.commit()
        return True

    if _set_external_perms__no_commit(
        db_session, [document], {document.id: external_access}, source_type
    ):
        db_session.commit()

    return False
