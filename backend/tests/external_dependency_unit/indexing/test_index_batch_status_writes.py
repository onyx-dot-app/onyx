"""The writes to the document rows after a batch reached the document index."""

import contextvars
import threading
import time
from collections.abc import Callable, Generator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, select, text, update
from sqlalchemy.orm import Session

from ee.onyx.db.document import upsert_document_external_perms
from onyx.access.models import ExternalAccess
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document, IndexAttemptMetadata
from onyx.db.document import (
    IndexedDocumentState,
    mark_document_as_synced,
    update_docs_after_index_write__no_commit,
    update_docs_content_hash__no_commit,
    update_docs_source_info__no_commit,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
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
_WAIT_S = 30
_READER = "reader@example.com"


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


def test_a_nul_in_an_id_or_type_is_dropped_as_it_is_in_the_row(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    [document] = _add_rows(db_session, pair, 1)
    sent_id = f"{document.id[:8]}\x00{document.id[8:]}"
    update_docs_after_index_write__no_commit(
        {sent_id: IndexedDocumentState(_NEW, _NEW, _NEW_CHUNKS)}, db_session
    )
    update_docs_content_hash__no_commit({sent_id: "new"}, db_session)
    update_docs_source_info__no_commit({sent_id: ("text/\x00new", 2)}, db_session)

    [row] = _rows(db_session, [document])
    assert (row.doc_updated_at, row.chunk_count) == (_NEW, _NEW_CHUNKS)
    assert (row.content_hash, row.source_mime_type) == ("new", "text/new")


def test_last_modified_moves_past_a_later_stored_time(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    """The clock of another host can be ahead. An earlier time would leave the
    document synced, and the metadata sync would skip it."""
    documents = _add_rows(db_session, pair, 2)
    ahead = datetime.now(timezone.utc) + timedelta(hours=1)
    db_session.execute(
        update(DbDocument)
        .where(DbDocument.id.in_([document.id for document in documents]))
        .values(last_modified=ahead, last_synced=ahead)
    )
    db_session.commit()

    _post_index(db_session, pair, documents)

    for row in _rows(db_session, documents):
        assert row.last_modified is not None and row.last_modified > ahead


def _in_thread(executor: ThreadPoolExecutor, work: Callable[[], None]) -> Future[None]:
    context = contextvars.copy_context()
    return executor.submit(lambda: context.run(work))


def _is_blocked(pid: int) -> bool:
    with get_session_with_current_tenant() as checker:
        return bool(
            checker.scalar(text("SELECT cardinality(pg_blocking_pids(:p))"), {"p": pid})
        )


def _wait_until_done_or_blocked(future: Future[None], pids: list[int]) -> bool:
    """Whether the session of the thread waits for a lock."""
    deadline = time.monotonic() + _WAIT_S
    while time.monotonic() < deadline:
        if future.done():
            return False
        if pids and _is_blocked(pids[0]):
            return True
        wait([future], timeout=0.02)
    raise TimeoutError("The second writer neither finished nor waited")


def _overlap(
    first: Callable[[Session], None],
    second: Callable[[Session], None],
    document_id: str,
) -> datetime:
    """Runs `first` up to its first commit, starts `second`, and lets `first`
    commit once `second` waits for its locks. Returns the last_modified of the
    document that `first` was about to commit."""
    written: list[datetime | None] = []
    at_commit = threading.Event()
    may_commit = threading.Event()
    second_pids: list[int] = []

    def run_first() -> None:
        with get_session_with_current_tenant() as session:

            def hold(session: Session) -> None:
                if at_commit.is_set():
                    return
                session.flush()
                written.append(
                    session.execute(
                        select(DbDocument.last_modified).where(
                            DbDocument.id == document_id
                        )
                    ).scalar_one()
                )
                at_commit.set()
                assert may_commit.wait(_WAIT_S)

            event.listen(session, "before_commit", hold)
            first(session)
            session.commit()

    def run_second() -> None:
        with get_session_with_current_tenant() as session:
            second_pids.append(
                session.execute(text("SELECT pg_backend_pid()")).scalar_one()
            )
            second(session)
            session.commit()

    with ThreadPoolExecutor(2) as executor:
        first_run = _in_thread(executor, run_first)
        try:
            assert at_commit.wait(_WAIT_S)
            second_run = _in_thread(executor, run_second)
            assert _wait_until_done_or_blocked(second_run, second_pids)
        finally:
            may_commit.set()
        first_run.result(_WAIT_S)
        second_run.result(_WAIT_S)
    [last_modified] = written
    assert last_modified is not None
    return last_modified


@pytest.mark.parametrize("dated", [True, False])
@pytest.mark.parametrize("index_first", [True, False])
@pytest.mark.parametrize("other", ["metadata_sync", "permission_sync"])
def test_a_concurrent_sync_loses_nothing(
    db_session: Session,
    pair: ConnectorCredentialPair,
    other: str,
    index_first: bool,
    dated: bool,
) -> None:
    documents = _add_rows(db_session, pair, 3)
    # The other writer starts with the document that the index batch locks last.
    ids = sorted((document.id for document in documents), reverse=True)
    if not dated:
        for document in documents:
            document.doc_updated_at = None
            document.doc_created_at = None

    def write_index(session: Session) -> None:
        _post_index(session, pair, documents)

    def write_other(session: Session) -> None:
        for document_id in ids:
            if other == "metadata_sync":
                # It read the rows before the index batch changed them.
                mark_document_as_synced(document_id, session, synced_as_of=_OLD)
            else:
                upsert_document_external_perms(
                    session,
                    document_id,
                    ExternalAccess(
                        external_user_emails={_READER},
                        external_user_group_ids=set(),
                        is_public=False,
                    ),
                    DocumentSource.MOCK_CONNECTOR,
                )

    writers = [write_index, write_other] if index_first else [write_other, write_index]
    first_last_modified = _overlap(*writers, document_id=ids[0])

    rows = {row.id: row for row in _rows(db_session, documents)}
    for row in rows.values():
        assert row.chunk_count == _NEW_CHUNKS
        assert row.last_modified is not None and row.last_modified > _NEW
        if other == "metadata_sync":
            # Older than last_modified, so the document stays stale.
            assert row.last_synced == _OLD
        else:
            assert row.external_user_emails == [_READER]
    final = rows[ids[0]].last_modified
    assert final is not None
    if other == "metadata_sync" and index_first:
        assert final == first_last_modified
    else:
        assert final > first_last_modified


def test_a_connector_that_links_the_documents_does_not_deadlock(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    """The foreign key check of each new link holds a key share lock on its
    document until the link commits."""
    documents = _add_rows(db_session, pair, 2)
    first_id, last_id = sorted(document.id for document in documents)
    linking_pair = make_cc_pair(db_session)
    pids: list[int] = []

    def link(session: Session, document_id: str) -> None:
        session.add(
            DocumentByConnectorCredentialPair(
                id=document_id,
                connector_id=linking_pair.connector_id,
                credential_id=linking_pair.credential_id,
                has_been_indexed=False,
            )
        )
        session.flush()

    def write_index() -> None:
        with get_session_with_current_tenant() as session:
            pids.append(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            _post_index(session, pair, documents)
            session.commit()

    try:
        with ThreadPoolExecutor(1) as executor:
            with get_session_with_current_tenant() as linker:
                link(linker, last_id)
                index_run = _in_thread(executor, write_index)
                _wait_until_done_or_blocked(index_run, pids)
                link(linker, first_id)
                linker.commit()
            index_run.result(_WAIT_S)
        assert [row.chunk_count for row in _rows(db_session, documents)] == [
            _NEW_CHUNKS,
            _NEW_CHUNKS,
        ]
    finally:
        cleanup_cc_pair(db_session, linking_pair)
        db_session.commit()
