"""Group sync marks a group's documents for index sync when the group's public
flag changes, because document permission sync sees no change in that case."""

from collections.abc import Generator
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
from onyx.db.document import upsert_document_by_connector_credential_pair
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
DOC_ID_PREFIX = "public-group-doc-"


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


def _index_synced_doc(
    db_session: Session, cc_pair: ConnectorCredentialPair, group_id: str
) -> str:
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
                    external_user_group_ids={group_id},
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
    doc = db_session.get(Document, doc_id)
    assert doc is not None
    doc.chunk_count = 1
    doc.last_synced = doc.last_modified
    db_session.commit()
    return doc_id


def _needs_sync(db_session: Session, doc_id: str) -> bool:
    db_session.expire_all()
    doc = db_session.get(Document, doc_id)
    assert doc is not None
    assert doc.last_modified is not None and doc.last_synced is not None
    return doc.last_modified > doc.last_synced


def _mark_synced(db_session: Session, doc_id: str) -> None:
    doc = db_session.get(Document, doc_id)
    assert doc is not None
    doc.last_synced = doc.last_modified
    db_session.commit()


def _group_sync(
    db_session: Session, cc_pair_id: int, groups: list[ExternalUserGroup]
) -> None:
    with running_group_sync_attempt(db_session, cc_pair_id) as attempt_id:
        upsert_external_groups(db_session, cc_pair_id, groups, SOURCE, attempt_id)
        remove_unconfirmed_external_groups(db_session, cc_pair_id, attempt_id)


def test_public_flag_change_marks_group_documents(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    folder = f"folder-{uuid4().hex}"
    other_folder = f"folder-{uuid4().hex}"
    doc_id = _index_synced_doc(db_session, cc_pair, folder)
    other_doc_id = _index_synced_doc(db_session, cc_pair, other_folder)

    private_groups = [
        ExternalUserGroup(id=folder, user_emails=[]),
        ExternalUserGroup(id=other_folder, user_emails=[]),
    ]
    public_groups = [
        ExternalUserGroup(id=folder, user_emails=[], gives_anyone_access=True),
        ExternalUserGroup(id=other_folder, user_emails=[]),
    ]

    _group_sync(db_session, cc_pair.id, public_groups)
    assert _needs_sync(db_session, doc_id)
    assert not _needs_sync(db_session, other_doc_id)
    _mark_synced(db_session, doc_id)

    # A group that stays public changes nothing.
    _group_sync(db_session, cc_pair.id, public_groups)
    assert not _needs_sync(db_session, doc_id)

    _group_sync(db_session, cc_pair.id, private_groups)
    assert _needs_sync(db_session, doc_id)
    assert not _needs_sync(db_session, other_doc_id)
