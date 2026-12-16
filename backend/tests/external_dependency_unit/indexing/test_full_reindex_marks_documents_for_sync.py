"""The indexing pipeline skips a document that did not change, so a full
re-index does not rewrite its access in the index. The start of a full
re-index marks the pair's documents for metadata sync, which does."""

from collections.abc import Generator
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.background.indexing.run_docfetching import connector_document_extraction
from onyx.connectors.interfaces import CheckpointedConnector
from onyx.connectors.models import ConnectorStopSignal
from onyx.db.document import (
    mark_document_as_synced,
    upsert_document_by_connector_credential_pair,
)
from onyx.db.enums import AccessType, IndexingStatus
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.models import Document as DbDocument
from onyx.db.search_settings import get_current_search_settings
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

_RUN_DOCFETCHING = "onyx.background.indexing.run_docfetching"
_EARLIER = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def cc_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session)
    try:
        yield pair
    finally:
        db_session.rollback()
        db_session.query(IndexAttempt).filter(
            IndexAttempt.connector_credential_pair_id == pair.id
        ).delete(synchronize_session="fetch")
        db_session.commit()
        cleanup_cc_pair(db_session, pair)


def _add_synced_document(db_session: Session, pair: ConnectorCredentialPair) -> str:
    doc_id = f"full-reindex-{uuid4().hex[:8]}"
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


def _start_attempt(
    db_session: Session, cc_pair: ConnectorCredentialPair, from_beginning: bool
) -> None:
    """Runs the start of an attempt. Connector validation stops the run before
    it fetches a document."""
    search_settings_id = get_current_search_settings(db_session).id
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=search_settings_id,
        from_beginning=from_beginning,
        status=IndexingStatus.IN_PROGRESS,
        celery_task_id=f"test_celery_task_{uuid4().hex[:8]}",
    )
    db_session.add(attempt)
    db_session.commit()

    connector = MagicMock(spec=CheckpointedConnector)
    connector.validate_connector_settings.side_effect = ConnectorStopSignal(
        "stopped during validation"
    )
    with (
        patch(f"{_RUN_DOCFETCHING}.INTEGRATION_TESTS_MODE", False),
        patch(f"{_RUN_DOCFETCHING}.MemoryTracer"),
        patch(f"{_RUN_DOCFETCHING}.instantiate_connector", return_value=connector),
    ):
        connector_document_extraction(
            app=MagicMock(),
            index_attempt_id=attempt.id,
            cc_pair_id=cc_pair.id,
            search_settings_id=search_settings_id,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            callback=None,
        )
    connector.validate_connector_settings.assert_called_once()


@pytest.mark.parametrize("from_beginning", [True, False])
def test_only_a_full_reindex_marks_documents_for_sync(
    db_session: Session, cc_pair: ConnectorCredentialPair, from_beginning: bool
) -> None:
    doc_id = _add_synced_document(db_session, cc_pair)

    _start_attempt(db_session, cc_pair, from_beginning)

    doc = db_session.get(DbDocument, doc_id)
    assert doc is not None
    db_session.refresh(doc)
    assert doc.last_modified is not None and doc.last_synced is not None
    assert (doc.last_modified > doc.last_synced) is from_beginning


def test_a_full_reindex_of_a_perm_synced_pair_marks_no_documents(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    cc_pair.access_type = AccessType.SYNC
    db_session.commit()
    doc_id = _add_synced_document(db_session, cc_pair)

    _start_attempt(db_session, cc_pair, from_beginning=True)

    doc = db_session.get(DbDocument, doc_id)
    assert doc is not None
    db_session.refresh(doc)
    assert doc.last_modified is not None and doc.last_synced is not None
    assert doc.last_modified <= doc.last_synced
