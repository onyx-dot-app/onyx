"""The access of a document in a pair without permission sync holds the email
of the credential owner. A credential swap that changes the owner marks the
pair's documents for metadata sync, which rewrites their access in the index."""

from collections.abc import Generator
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.db.credentials import swap_cc_pair_credential__no_commit
from onyx.db.document import (
    get_access_info_for_documents,
    mark_document_as_synced,
    upsert_document_by_connector_credential_pair,
)
from onyx.db.enums import AccessType
from onyx.db.models import ConnectorCredentialPair, Credential, User
from onyx.db.models import Document as DbDocument
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

_EARLIER = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def users(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[tuple[User, User], None, None]:
    old_owner = create_test_user(db_session, "swap_old_owner")
    new_owner = create_test_user(db_session, "swap_new_owner")
    try:
        yield old_owner, new_owner
    finally:
        db_session.rollback()
        # The credentials of a user go with the user.
        delete_test_user(db_session, old_owner, new_owner)
        db_session.commit()


@pytest.fixture
def private_pair(
    db_session: Session, users: tuple[User, User]
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session)
    pair.access_type = AccessType.PRIVATE
    pair.credential.user_id = users[0].id
    db_session.commit()
    try:
        yield pair
    finally:
        db_session.rollback()
        cleanup_cc_pair(db_session, pair)


def _add_credential(db_session: Session, owner: User) -> Credential:
    credential = Credential(
        source=DocumentSource.MOCK_CONNECTOR, credential_json={}, user_id=owner.id
    )
    db_session.add(credential)
    db_session.commit()
    return credential


def _add_synced_document(db_session: Session, pair: ConnectorCredentialPair) -> str:
    doc_id = f"credential-swap-{uuid4().hex[:8]}"
    db_session.add(
        DbDocument(
            id=doc_id,
            semantic_id=doc_id,
            chunk_count=1,
            last_modified=_EARLIER,
            last_synced=_EARLIER,
        )
    )
    db_session.commit()
    upsert_document_by_connector_credential_pair(
        db_session, pair.connector_id, pair.credential_id, [doc_id]
    )
    # The new pair link marks the document.
    mark_document_as_synced(doc_id, db_session)
    return doc_id


def _needs_metadata_sync(db_session: Session, doc_id: str) -> bool:
    doc = db_session.get(DbDocument, doc_id)
    assert doc is not None
    db_session.refresh(doc)
    assert doc.last_modified is not None and doc.last_synced is not None
    return doc.last_modified > doc.last_synced


def _owner_emails(db_session: Session, doc_id: str) -> list[str | None]:
    ((_, emails, _),) = get_access_info_for_documents(db_session, [doc_id])
    return emails


def test_swap_to_another_owner_marks_documents_for_sync(
    db_session: Session,
    users: tuple[User, User],
    private_pair: ConnectorCredentialPair,
) -> None:
    old_owner, new_owner = users
    doc_id = _add_synced_document(db_session, private_pair)
    assert _owner_emails(db_session, doc_id) == [old_owner.email]
    assert not _needs_metadata_sync(db_session, doc_id)
    new_credential = _add_credential(db_session, new_owner)

    swap_cc_pair_credential__no_commit(db_session, private_pair, new_credential)
    db_session.commit()

    assert _needs_metadata_sync(db_session, doc_id)
    assert _owner_emails(db_session, doc_id) == [new_owner.email]


def test_swap_between_credentials_of_one_owner_marks_no_documents(
    db_session: Session,
    users: tuple[User, User],
    private_pair: ConnectorCredentialPair,
) -> None:
    old_owner, _ = users
    doc_id = _add_synced_document(db_session, private_pair)
    new_credential = _add_credential(db_session, old_owner)

    swap_cc_pair_credential__no_commit(db_session, private_pair, new_credential)
    db_session.commit()

    assert not _needs_metadata_sync(db_session, doc_id)
    assert _owner_emails(db_session, doc_id) == [old_owner.email]


def test_swap_on_a_perm_synced_pair_marks_no_documents(
    db_session: Session,
    users: tuple[User, User],
    private_pair: ConnectorCredentialPair,
) -> None:
    _, new_owner = users
    private_pair.access_type = AccessType.SYNC
    db_session.commit()
    doc_id = _add_synced_document(db_session, private_pair)
    new_credential = _add_credential(db_session, new_owner)

    swap_cc_pair_credential__no_commit(db_session, private_pair, new_credential)
    db_session.commit()

    assert not _needs_metadata_sync(db_session, doc_id)
