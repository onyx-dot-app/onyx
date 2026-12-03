"""Writes to the document index: no database transaction is open while the
index is written, batches that share a document write it one at a time, and
a batch whose write locks expired commits nothing.

Uses real Postgres and the real cache backend. The document index is a fake
that records each write, so the tests can look at the database mid-write.
"""

import contextvars
import threading
import time
from collections.abc import Callable, Generator, Iterable
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheLockLostError
from onyx.connectors.models import (
    ConnectorFailure,
    Document,
    IndexAttemptMetadata,
    IndexingDocument,
)
from onyx.db.chunk import update_chunk_boost_components__no_commit
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.models import ChunkStats, ConnectorCredentialPair
from onyx.db.models import Document as DbDocument
from onyx.document_index.interfaces import DocumentInsertionRecord, IndexingMetadata
from onyx.indexing.adapters import document_indexing_adapter
from onyx.indexing.adapters.document_indexing_adapter import (
    DocumentIndexingBatchAdapter,
)
from onyx.indexing.indexing_pipeline import IndexingPipelineResult, index_doc_batch
from onyx.indexing.models import (
    ChunkEmbedding,
    DocAwareChunk,
    DocMetadataAwareIndexChunk,
    IndexChunk,
    UpdatableChunkData,
)
from onyx.server.onyx_api.ingestion import delete_ingestion_doc
from onyx.utils.pydantic_util import shallow_model_dump
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import create_test_user
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    get_doc_row,
    make_cc_pair,
    make_doc,
)

_PIPELINE = "onyx.indexing.indexing_pipeline"
_CHUNKS_PER_DOC = 2
_WAIT_S = 30


class _Chunker:
    chunk_token_limit = 512

    def chunk(self, documents: list[IndexingDocument]) -> list[DocAwareChunk]:
        return [
            DocAwareChunk(
                chunk_id=chunk_id,
                blurb="blurb",
                content=f"content {chunk_id}",
                source_links={0: "link"},
                image_file_id=None,
                section_continuation=False,
                source_document=document,
                title_prefix="",
                metadata_suffix_semantic="",
                metadata_suffix_keyword="",
                mini_chunk_texts=None,
                large_chunk_id=None,
                doc_summary="",
                chunk_context="",
                contextual_rag_reserved_tokens=0,
            )
            for document in documents
            for chunk_id in range(_CHUNKS_PER_DOC)
        ]


def _embed(
    chunks: list[DocAwareChunk], **_kwargs: Any
) -> tuple[list[IndexChunk], list[ConnectorFailure]]:
    return (
        [
            IndexChunk.model_construct(
                **shallow_model_dump(chunk),
                embeddings=ChunkEmbedding(
                    full_embedding=[0.1, 0.2], mini_chunk_embeddings=[]
                ),
            )
            for chunk in chunks
        ],
        [],
    )


class _RecordingIndex:
    """Accepts every write and runs `during_write` while it is in progress."""

    def __init__(self, during_write: Callable[[set[str]], None]) -> None:
        self._during_write = during_write

    def index(
        self,
        chunks: Iterable[DocMetadataAwareIndexChunk],
        indexing_metadata: IndexingMetadata,  # noqa: ARG002
    ) -> list[DocumentInsertionRecord]:
        document_ids = {chunk.source_document.id for chunk in chunks}
        self._during_write(document_ids)
        return [
            DocumentInsertionRecord(document_id=document_id, already_existed=False)
            for document_id in sorted(document_ids)
        ]


def _index_batch(
    pair_ids: tuple[int, int], documents: list[Document], index: _RecordingIndex
) -> IndexingPipelineResult:
    connector_id, credential_id = pair_ids
    embedder = MagicMock()
    embedder.embedding_model.wait_totals.snapshot.return_value = (0.0, 0.0)
    return index_doc_batch(
        written_search_settings_id=0,
        stamp_content_hash=False,
        document_batch=documents,
        chunker=_Chunker(),  # ty: ignore[invalid-argument-type]
        embedder=embedder,
        document_index=index,  # ty: ignore[invalid-argument-type]
        request_id=None,
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        adapter=DocumentIndexingBatchAdapter(
            connector_id=connector_id,
            credential_id=credential_id,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            index_attempt_metadata=IndexAttemptMetadata(
                connector_id=connector_id, credential_id=credential_id
            ),
        ),
        ignore_time_skip=True,
    )


@pytest.fixture(autouse=True)
def _pipeline_fakes() -> Generator[None, None, None]:
    # Entered once on the test thread: patches entered from the batch threads
    # would restore each other's fakes.
    with (
        patch(
            f"{_PIPELINE}._apply_document_ingestion_hook",
            side_effect=lambda batch: batch,
        ),
        patch(f"{_PIPELINE}.embed_chunks_with_failure_handling", new=_embed),
        patch(f"{_PIPELINE}._maybe_push_documents"),
    ):
        yield


class _ObservedCache:
    """The cache operations of the write lock, on the real backend, with
    events for a refused lock and a refused renewal."""

    def __init__(self) -> None:
        self._cache = get_cache_backend()
        self.lock_refused = threading.Event()
        # Set once `renewals_needed` renewals have succeeded.
        self.renewed = threading.Event()
        self.renewals_needed = 1
        self._renewals = 0
        self.renewal_refused = threading.Event()

    def set_if_absent(self, key: str, value: bytes, ex: int | None = None) -> bool:
        stored = self._cache.set_if_absent(key, value, ex=ex)
        if not stored:
            self.lock_refused.set()
        return stored

    def renew_if_value(self, key: str, expected: bytes, seconds: int) -> bool:
        renewed = self._cache.renew_if_value(key, expected, seconds)
        if not renewed:
            self.renewal_refused.set()
        else:
            self._renewals += 1
            if self._renewals >= self.renewals_needed:
                self.renewed.set()
        return renewed

    def delete_if_value(self, key: str, expected: bytes) -> bool:
        return self._cache.delete_if_value(key, expected)


@pytest.fixture
def observed_cache() -> Generator[_ObservedCache, None, None]:
    cache = _ObservedCache()
    with patch.object(
        document_indexing_adapter, "get_cache_backend", return_value=cache
    ):
        yield cache


@pytest.fixture
def engine_pids(
    db_session: Session,  # noqa: ARG001 - initializes SqlEngine
) -> Generator[set[int], None, None]:
    """The server pids of the connections this process checks out."""
    pids: set[int] = set()

    def record_pid(dbapi_connection: Any, *_args: Any) -> None:
        pids.add(dbapi_connection.get_backend_pid())

    engine = SqlEngine.get_engine()
    event.listen(engine, "checkout", record_pid)
    try:
        yield pids
    finally:
        event.remove(engine, "checkout", record_pid)


def _open_transactions(pids: set[int]) -> list[str]:
    """The connections among `pids` that wait inside a transaction."""
    with get_session_with_current_tenant() as checker:
        return list(
            checker.execute(
                text(
                    "SELECT query FROM pg_stat_activity "
                    "WHERE pid = ANY(:pids) AND pid <> pg_backend_pid() "
                    "AND state LIKE 'idle in transaction%'"
                ),
                {"pids": list(pids)},
            ).scalars()
        )


@pytest.fixture
def pair_ids(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[tuple[int, int], None, None]:
    pair: ConnectorCredentialPair = make_cc_pair(db_session)
    ids = (pair.connector_id, pair.credential_id)
    # The pipeline runs on its own sessions; keep this one out of a transaction.
    db_session.commit()
    try:
        yield ids
    finally:
        db_session.rollback()
        cleanup_cc_pair(db_session, pair)


def test_no_transaction_is_open_during_the_document_index_write(
    db_session: Session, pair_ids: tuple[int, int], engine_pids: set[int]
) -> None:
    doc_id = f"write-lock-txn-{uuid4().hex[:8]}"
    open_during_write: list[list[str]] = []

    index = _RecordingIndex(
        during_write=lambda _ids: open_during_write.append(
            _open_transactions(engine_pids)
        )
    )
    result = _index_batch(pair_ids, [make_doc(doc_id)], index)

    assert result.failures == []
    assert open_during_write == [[]]
    row = get_doc_row(db_session, doc_id)
    assert row is not None and row.chunk_count == _CHUNKS_PER_DOC


def test_batches_that_share_a_document_write_it_one_at_a_time(
    db_session: Session, pair_ids: tuple[int, int], observed_cache: _ObservedCache
) -> None:
    prefix = f"write-lock-shared-{uuid4().hex[:8]}"
    shared_id = f"{prefix}-shared"
    writes: list[tuple[float, float]] = []
    entered: list[float] = []
    writes_lock = threading.Lock()
    # Set when a batch is refused the shared lock, or enters the write second.
    other_batch_moved = observed_cache.lock_refused

    def record_write(_ids: set[str]) -> None:
        start = time.monotonic()
        with writes_lock:
            entered.append(start)
            first = len(entered) == 1
        if first:
            # Stay in the write until the other batch is refused the lock, or
            # starts a write that overlaps this one.
            other_batch_moved.wait(_WAIT_S)
        else:
            other_batch_moved.set()
        with writes_lock:
            writes.append((start, time.monotonic()))

    results: list[IndexingPipelineResult] = []
    errors: list[BaseException] = []

    def run(own_id: str) -> None:
        try:
            results.append(
                _index_batch(
                    pair_ids,
                    [make_doc(shared_id), make_doc(own_id)],
                    _RecordingIndex(during_write=record_write),
                )
            )
        except BaseException as error:
            errors.append(error)

    threads = [
        threading.Thread(
            target=contextvars.copy_context().run, args=(run, f"{prefix}-{name}")
        )
        for name in ("a", "b")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert errors == []
    assert [result.failures for result in results] == [[], []]
    assert len(writes) == 2
    (_, first_end), (second_start, _) = sorted(writes)
    assert first_end <= second_start, "the two writes of the shared document overlap"
    row = get_doc_row(db_session, shared_id)
    assert row is not None and row.chunk_count == _CHUNKS_PER_DOC


def test_a_batch_whose_write_locks_expired_commits_nothing(
    db_session: Session, pair_ids: tuple[int, int], observed_cache: _ObservedCache
) -> None:
    doc_id = f"write-lock-lost-{uuid4().hex[:8]}"
    lock_key = f"document_index_write_lock:{doc_id}"
    cache = get_cache_backend()

    def take_the_lock_over(_ids: set[str]) -> None:
        # Another writer holds the key once the lease lapsed.
        cache.set(lock_key, b"another-writer", ex=60)
        observed_cache.renewal_refused.wait(_WAIT_S)

    try:
        with (
            patch.object(
                document_indexing_adapter, "_WRITE_LOCK_RENEW_INTERVAL_S", 0.05
            ),
            pytest.raises(CacheLockLostError),
        ):
            _index_batch(
                pair_ids, [make_doc(doc_id)], _RecordingIndex(take_the_lock_over)
            )

        row = get_doc_row(db_session, doc_id)
        assert row is not None and row.chunk_count is None
        # The batch leaves the other writer's lock alone.
        assert cache.get(lock_key) == b"another-writer"
    finally:
        cache.delete(lock_key)


def test_a_lease_stays_held_while_the_batch_waits_for_another(
    pair_ids: tuple[int, int], observed_cache: _ObservedCache
) -> None:
    prefix = f"write-lock-wait-{uuid4().hex[:8]}"
    first_key = f"document_index_write_lock:{prefix}-a"
    busy_key = f"document_index_write_lock:{prefix}-b"
    cache = get_cache_backend()
    cache.set(busy_key, b"another-writer", ex=60)
    first_held_during_write: list[bool] = []

    # Twelve renewals 0.2 s apart outlast the first 2 s lease.
    observed_cache.renewals_needed = 12

    def release_once_renewed() -> None:
        # The batch holds the first lease and waits for the busy one. Free the
        # busy one only after the wait has outlasted the first lease.
        observed_cache.lock_refused.wait(_WAIT_S)
        observed_cache.renewed.wait(_WAIT_S)
        cache.delete(busy_key)

    releaser = threading.Thread(target=release_once_renewed)
    try:
        with (
            patch.object(document_indexing_adapter, "_WRITE_LOCK_LEASE_S", 2),
            patch.object(
                document_indexing_adapter, "_WRITE_LOCK_RENEW_INTERVAL_S", 0.2
            ),
        ):
            releaser.start()
            result = _index_batch(
                pair_ids,
                [make_doc(f"{prefix}-a"), make_doc(f"{prefix}-b")],
                _RecordingIndex(
                    lambda _ids: first_held_during_write.append(
                        cache.get(first_key) is not None
                    )
                ),
            )
        assert observed_cache.renewed.is_set()
        assert result.failures == []
        assert first_held_during_write == [True]
    finally:
        cache.delete(busy_key)
        releaser.join(timeout=_WAIT_S)


def test_no_transaction_is_open_during_the_ingestion_delete(
    db_session: Session, pair_ids: tuple[int, int]
) -> None:
    doc_id = f"write-lock-ingestion-{uuid4().hex[:8]}"
    _index_batch(
        pair_ids,
        [make_doc(doc_id, from_ingestion_api=True)],
        _RecordingIndex(lambda _ids: None),
    )
    user = create_test_user(db_session, "ingestion_delete_txn", is_admin=True)
    in_transaction_during_delete: list[bool] = []
    document_index = MagicMock()
    document_index.delete.side_effect = lambda *_args, **_kwargs: (
        in_transaction_during_delete.append(db_session.in_transaction())
    )

    with patch(
        "onyx.server.onyx_api.ingestion.get_default_document_index",
        return_value=document_index,
    ):
        delete_ingestion_doc(document_id=doc_id, user=user, db_session=db_session)

    assert in_transaction_during_delete == [False]
    assert get_doc_row(db_session, doc_id) is None


def test_chunk_boosts_are_stored_in_one_statement(
    db_session: Session,
    pair_ids: tuple[int, int],  # noqa: ARG001
    executed_sql: list[str],
) -> None:
    doc_id = f"write-lock-boost-{uuid4().hex[:8]}"
    with get_session_with_current_tenant() as setup:
        setup.add(DbDocument(id=doc_id, semantic_id=doc_id))
        setup.flush()
        setup.add(
            ChunkStats(
                document_id=doc_id, chunk_in_doc_id=0, information_content_boost=0.5
            )
        )
        setup.commit()
    executed_sql.clear()

    update_chunk_boost_components__no_commit(
        chunk_data=[
            # A stored chunk takes the new score, even a neutral one.
            UpdatableChunkData(chunk_id=0, document_id=doc_id, boost_score=1.0),
            # A new chunk with a neutral score gets no row.
            UpdatableChunkData(chunk_id=1, document_id=doc_id, boost_score=1.0),
            # A new chunk with another score gets a row.
            UpdatableChunkData(chunk_id=2, document_id=doc_id, boost_score=0.25),
        ],
        db_session=db_session,
    )
    db_session.commit()

    assert len([sql for sql in executed_sql if "chunk_stats" in sql]) == 1
    stored = {
        stats.chunk_in_doc_id: stats.information_content_boost
        for stats in db_session.query(ChunkStats).filter(
            ChunkStats.document_id == doc_id
        )
    }
    assert stored == {0: 1.0, 2: 0.25}
    db_session.query(ChunkStats).filter(ChunkStats.document_id == doc_id).delete()
    db_session.query(DbDocument).filter(DbDocument.id == doc_id).delete()
    db_session.commit()
