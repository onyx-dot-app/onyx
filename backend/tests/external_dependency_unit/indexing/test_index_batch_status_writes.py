"""The writes to the document rows after a batch reached the document index."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from onyx.connectors.models import Document, IndexAttemptMetadata
from onyx.db.document import (
    update_docs_content_hash__no_commit,
    update_docs_source_info__no_commit,
)
from onyx.db.models import ConnectorCredentialPair, DocumentByConnectorCredentialPair
from onyx.db.models import Document as DbDocument
from onyx.indexing.adapters.document_indexing_adapter import (
    DocumentChunkEnricher,
    DocumentIndexingBatchAdapter,
)
from onyx.indexing.indexing_pipeline import DocumentBatchPrepareContext
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
    make_doc,
)

_OLD = datetime(2020, 1, 1, tzinfo=timezone.utc)
_NEW = datetime(2026, 1, 1, tzinfo=timezone.utc)
_OLD_CHUNKS = 7
_NEW_CHUNKS = 3


@pytest.fixture
def pair(db_session: Session) -> Generator[ConnectorCredentialPair, None, None]:
    cc_pair = make_cc_pair(db_session)
    db_session.commit()
    yield cc_pair
    db_session.rollback()
    cleanup_cc_pair(db_session, cc_pair)
    db_session.commit()


def _add_rows(
    db_session: Session, pair: ConnectorCredentialPair, count: int
) -> list[Document]:
    """Documents whose stored rows describe an earlier version."""
    documents = [make_doc(f"status-{uuid4().hex}") for _ in range(count)]
    for document in documents:
        document.doc_updated_at = _NEW
        document.doc_created_at = _NEW
        db_session.add(
            DbDocument(
                id=document.id,
                semantic_id=document.id,
                doc_updated_at=_OLD,
                doc_created_at=_OLD,
                last_modified=_OLD,
                chunk_count=_OLD_CHUNKS,
                content_hash="old",
                source_mime_type="text/old",
                source_size_bytes=1,
                kg_stage="NOT_STARTED",
            )
        )
    db_session.flush()
    db_session.add_all(
        DocumentByConnectorCredentialPair(
            id=document.id,
            connector_id=pair.connector_id,
            credential_id=pair.credential_id,
            has_been_indexed=False,
        )
        for document in documents
    )
    db_session.commit()
    return documents


def _post_index(
    db_session: Session,
    pair: ConnectorCredentialPair,
    documents: list[Document],
    *,
    index_to_secondary: bool = False,
    failed_document_ids: frozenset[str] = frozenset(),
) -> None:
    adapter = DocumentIndexingBatchAdapter(
        connector_id=pair.connector_id,
        credential_id=pair.credential_id,
        tenant_id="public",
        index_attempt_metadata=IndexAttemptMetadata(
            connector_id=pair.connector_id, credential_id=pair.credential_id
        ),
    )
    enrichment = DocumentChunkEnricher.__new__(DocumentChunkEnricher)
    enrichment.doc_id_to_new_chunk_cnt = {
        document.id: _NEW_CHUNKS for document in documents
    }
    adapter.post_index(
        context=DocumentBatchPrepareContext(
            updatable_docs=documents, id_to_boost_map={}
        ),
        updatable_chunk_data=[],
        filtered_documents=documents,
        enrichment=enrichment,
        db_session=db_session,
        index_to_secondary=index_to_secondary,
        failed_document_ids=set(failed_document_ids),
    )


def _rows(db_session: Session, documents: list[Document]) -> list[DbDocument]:
    db_session.commit()
    db_session.expire_all()
    rows = {
        row.id: row
        for row in db_session.scalars(
            select(DbDocument).where(DbDocument.id.in_([d.id for d in documents]))
        )
    }
    return [rows[document.id] for document in documents]


def test_post_index_writes_what_each_document_reached(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    documents = _add_rows(db_session, pair, 3)
    written, failed, undated = documents
    undated.doc_updated_at = None
    undated.doc_created_at = None
    before = datetime.now(timezone.utc) - timedelta(minutes=5)

    _post_index(db_session, pair, documents, failed_document_ids=frozenset({failed.id}))

    rows = _rows(db_session, documents)
    assert [
        (row.doc_updated_at, row.doc_created_at, row.chunk_count) for row in rows
    ] == [
        (_NEW, _NEW, _NEW_CHUNKS),
        (_OLD, _NEW, _OLD_CHUNKS),
        (_OLD, _OLD, _NEW_CHUNKS),
    ]
    assert all(row.last_modified and row.last_modified > before for row in rows)


@pytest.mark.parametrize("dated", [True, False])
def test_post_index_of_a_secondary_write_keeps_the_updated_time(
    db_session: Session, pair: ConnectorCredentialPair, dated: bool
) -> None:
    [document] = _add_rows(db_session, pair, 1)
    if not dated:
        document.doc_created_at = None

    _post_index(db_session, pair, [document], index_to_secondary=True)

    [row] = _rows(db_session, [document])
    assert row.doc_updated_at == _OLD
    assert row.doc_created_at == (_NEW if dated else _OLD)
    assert row.chunk_count == _NEW_CHUNKS
    assert row.last_modified is not None and row.last_modified > _NEW


def test_post_index_when_every_write_failed(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    documents = _add_rows(db_session, pair, 2)
    _post_index(
        db_session,
        pair,
        documents,
        failed_document_ids=frozenset(document.id for document in documents),
    )
    for row in _rows(db_session, documents):
        assert (row.doc_updated_at, row.chunk_count) == (_OLD, _OLD_CHUNKS)
        assert row.last_modified is not None and row.last_modified > _NEW


def test_hash_and_source_info_change_only_their_documents(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    documents = _add_rows(db_session, pair, 3)
    first, second, _ = documents
    update_docs_content_hash__no_commit({first.id: "new"}, db_session)
    update_docs_source_info__no_commit(
        {first.id: ("text/new", 2**40), second.id: (None, None)}, db_session
    )
    assert [
        (row.content_hash, row.source_mime_type, row.source_size_bytes)
        for row in _rows(db_session, documents)
    ] == [("new", "text/new", 2**40), ("old", None, None), ("old", "text/old", 1)]


def test_round_trips_do_not_grow_with_the_batch(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    def round_trips(count: int) -> int:
        documents = _add_rows(db_session, pair, count)
        trips = 0

        def record(
            _conn: Any,
            _cursor: Any,
            _statement: str,
            parameters: Any,
            _context: Any,
            executemany: bool,
        ) -> None:
            nonlocal trips
            # psycopg2 sends an executemany UPDATE one row at a time.
            trips += len(parameters) if executemany else 1

        engine = db_session.get_bind()
        event.listen(engine, "before_cursor_execute", record)
        try:
            _post_index(db_session, pair, documents)
            update_docs_content_hash__no_commit(
                {document.id: "new" for document in documents}, db_session
            )
            update_docs_source_info__no_commit(
                {document.id: ("text/new", 2) for document in documents}, db_session
            )
            db_session.commit()
        finally:
            event.remove(engine, "before_cursor_execute", record)
        return trips

    assert round_trips(16) == round_trips(2)
