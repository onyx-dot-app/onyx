"""The bulk UPDATEs that mark documents for metadata sync never move
last_modified back. A change that commits while such an UPDATE waits for a row
lock has a later last_modified than the UPDATE's start; replacing it with an
earlier value would let metadata sync skip that change."""

from collections.abc import Callable, Generator
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.db.external_perm import (
    ExternalUserGroup,
    remove_unconfirmed_external_groups,
    upsert_external_groups,
)
from onyx.access.models import ExternalAccess
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document as ConnectorDocument
from onyx.connectors.models import IndexAttemptMetadata
from onyx.db.document import (
    mark_cc_pair_documents_for_sync__no_commit,
    upsert_document_by_connector_credential_pair,
)
from onyx.db.enums import AccessType
from onyx.db.models import ConnectorCredentialPair, Document
from onyx.indexing.indexing_pipeline import _upsert_documents_in_db
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)
from tests.external_dependency_unit.permission_sync.conftest import (
    running_group_sync_attempt,
)

SOURCE = DocumentSource.GOOGLE_DRIVE
DOC_ID_PREFIX = "monotonic-mark-doc-"
GROUP_ID = f"folder-{uuid4().hex}"


@pytest.fixture
def cc_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session, source=SOURCE)
    pair.access_type = AccessType.SYNC
    db_session.commit()
    try:
        yield pair
    finally:
        db_session.rollback()
        cleanup_cc_pair(db_session, pair)
        db_session.execute(
            delete(Document).where(Document.id.startswith(DOC_ID_PREFIX))
        )
        db_session.commit()


def _index_doc_modified_later(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> tuple[str, datetime]:
    """An indexed document whose last_modified is later than this test's clock,
    as a concurrent change would leave it."""
    doc_id = f"{DOC_ID_PREFIX}{uuid4().hex}"
    _upsert_documents_in_db(
        [
            ConnectorDocument(
                id=doc_id,
                source=SOURCE,
                sections=[],
                semantic_identifier=doc_id,
                metadata={},
                external_access=ExternalAccess(
                    external_user_emails=set(),
                    external_user_group_ids={GROUP_ID},
                    is_public=False,
                ),
            )
        ],
        IndexAttemptMetadata(
            connector_id=cc_pair.connector_id,
            credential_id=cc_pair.credential_id,
        ),
        db_session,
    )
    upsert_document_by_connector_credential_pair(
        db_session, cc_pair.connector_id, cc_pair.credential_id, [doc_id]
    )
    later = datetime.now(timezone.utc) + timedelta(hours=1)
    doc = db_session.get(Document, doc_id)
    assert doc is not None
    doc.chunk_count = 1
    doc.last_modified = later
    db_session.commit()
    return doc_id, later


def _last_modified(db_session: Session, doc_id: str) -> datetime:
    db_session.expire_all()
    doc = db_session.get(Document, doc_id)
    assert doc is not None and doc.last_modified is not None
    return doc.last_modified


def _mark_pair(db_session: Session, cc_pair: ConnectorCredentialPair) -> None:
    mark_cc_pair_documents_for_sync__no_commit(db_session, [cc_pair.id])
    db_session.commit()


def _link_to_new_pair(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,  # noqa: ARG001 - shared mark signature
) -> None:
    other = make_cc_pair(db_session, source=SOURCE)
    try:
        upsert_document_by_connector_credential_pair(
            db_session,
            other.connector_id,
            other.credential_id,
            [
                doc.id
                for doc in db_session.query(Document)
                .filter(Document.id.startswith(DOC_ID_PREFIX))
                .all()
            ],
        )
    finally:
        cleanup_cc_pair(db_session, other)


def _make_group_public(db_session: Session, cc_pair: ConnectorCredentialPair) -> None:
    with running_group_sync_attempt(db_session, cc_pair.id) as attempt_id:
        upsert_external_groups(
            db_session,
            cc_pair.id,
            [ExternalUserGroup(id=GROUP_ID, user_emails=[], gives_anyone_access=True)],
            SOURCE,
            attempt_id,
        )
        remove_unconfirmed_external_groups(db_session, cc_pair.id, attempt_id)


@pytest.mark.parametrize(
    "mark",
    [_mark_pair, _link_to_new_pair, _make_group_public],
    ids=["access_type_change", "new_pair_link", "group_becomes_public"],
)
def test_marking_moves_last_modified_forward(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    mark: Callable[[Session, ConnectorCredentialPair], None],
) -> None:
    doc_id, later = _index_doc_modified_later(db_session, cc_pair)

    mark(db_session, cc_pair)

    assert _last_modified(db_session, doc_id) > later
