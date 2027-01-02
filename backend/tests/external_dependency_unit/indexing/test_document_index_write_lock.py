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
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.shared.tasks import (
    cleanup_documents_for_cc_pair,
    document_batch_by_cc_pair_cleanup_task,
)
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheLockLostError
from onyx.cache.redis_backend import RedisCacheBackend
from onyx.connectors.models import (
    ConnectorFailure,
    Document,
    IndexAttemptMetadata,
    IndexingDocument,
)
from onyx.db.document import upsert_document_by_connector_credential_pair
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.models import ConnectorCredentialPair
from onyx.db.models import Document as DbDocument
from onyx.document_index.interfaces import DocumentInsertionRecord, IndexingMetadata
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.indexing import document_write_lock
from onyx.indexing.adapters.document_indexing_adapter import (
    DocumentIndexingBatchAdapter,
)
from onyx.indexing.indexing_pipeline import IndexingPipelineResult, index_doc_batch
from onyx.indexing.models import (
    ChunkEmbedding,
    DocAwareChunk,
    DocMetadataAwareIndexChunk,
    IndexChunk,
)
from onyx.server.onyx_api import ingestion
from onyx.server.onyx_api.ingestion import delete_ingestion_doc
from onyx.utils.lease_heartbeat import LeaseHeartbeat
from onyx.utils.pydantic_util import shallow_model_dump
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser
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
    events for a refused lock and for renewals."""

    def __init__(self) -> None:
        self._cache = get_cache_backend()
        self.lock_refused = threading.Event()
        self.other_writer_moved = threading.Event()
        self._renewals_lock = threading.Lock()
        self.concurrent_renewals = 0
        self.max_concurrent_renewals = 0
        self.renewed = threading.Event()
        self.renewals_needed = 1
        self._renewals = 0
        # Set once `watched_key` has been renewed `watched_renewals_needed`
        # times since `watched_renewals` was reset.
        self.watched_key = ""
        self.watched_renewals = 0
        self.watched_renewals_needed = 1
        self.watched_renewed = threading.Event()

    def set_if_absent(self, key: str, value: bytes, ex: int | None = None) -> bool:
        stored = self._cache.set_if_absent(key, value, ex=ex)
        if not stored:
            self.lock_refused.set()
            self.other_writer_moved.set()
        return stored

    def renew_if_value(self, key: str, expected: bytes, seconds: int) -> bool:
        with self._renewals_lock:
            self.concurrent_renewals += 1
            self.max_concurrent_renewals = max(
                self.max_concurrent_renewals, self.concurrent_renewals
            )
        try:
            renewed = self._cache.renew_if_value(key, expected, seconds)
        finally:
            with self._renewals_lock:
                self.concurrent_renewals -= 1
        if renewed and key == self.watched_key:
            self.watched_renewals += 1
            if self.watched_renewals >= self.watched_renewals_needed:
                self.watched_renewed.set()
        if renewed:
            self._renewals += 1
            if self._renewals >= self.renewals_needed:
                self.renewed.set()
        return renewed

    def delete_if_value(self, key: str, expected: bytes) -> bool:
        return self._cache.delete_if_value(key, expected)


@pytest.fixture
def observed_cache() -> Generator[_ObservedCache, None, None]:
    cache = _ObservedCache()
    with patch.object(document_write_lock, "get_cache_backend", return_value=cache):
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
    other_batch_moved = observed_cache.other_writer_moved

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
        assert not thread.is_alive()

    assert errors == []
    assert [result.failures for result in results] == [[], []]
    assert len(writes) == 2
    (_, first_end), (second_start, _) = sorted(writes)
    assert first_end <= second_start, "the two writes of the shared document overlap"
    assert observed_cache.lock_refused.is_set()
    row = get_doc_row(db_session, shared_id)
    assert row is not None and row.chunk_count == _CHUNKS_PER_DOC


def test_a_batch_whose_write_locks_expired_commits_nothing(
    db_session: Session, pair_ids: tuple[int, int]
) -> None:
    doc_id = f"write-lock-lost-{uuid4().hex[:8]}"
    lock_key = f"document_index_write_lock:{doc_id}"
    cache = get_cache_backend()
    modified_during_write: list[datetime | None] = []

    def take_the_lock_over(_ids: set[str]) -> None:
        # Another writer holds the key once the lease lapsed. No renewal has
        # noticed yet; the commit itself must.
        cache.set(lock_key, b"another-writer", ex=60)
        with get_session_with_current_tenant() as reader:
            row = reader.get(DbDocument, doc_id)
            modified_during_write.append(row.last_modified if row else None)

    try:
        with pytest.raises(CacheLockLostError):
            _index_batch(
                pair_ids, [make_doc(doc_id)], _RecordingIndex(take_the_lock_over)
            )

        row = get_doc_row(db_session, doc_id)
        assert row is not None and row.chunk_count is None
        # Marked modified, so the metadata sync rewrites what the write left.
        (modified_before,) = modified_during_write
        assert modified_before is not None and row.last_modified is not None
        assert row.last_modified > modified_before
        assert cache.get(lock_key) == b"another-writer"
    finally:
        cache.delete(lock_key)


def test_the_other_leases_stay_renewed_after_one_is_lost(
    pair_ids: tuple[int, int], observed_cache: _ObservedCache
) -> None:
    prefix = f"write-lock-renew-{uuid4().hex[:8]}"
    lost_key = f"document_index_write_lock:{prefix}-a"
    observed_cache.watched_key = f"document_index_write_lock:{prefix}-b"
    cache = get_cache_backend()

    def lose_the_first_lease(_ids: set[str]) -> None:
        cache.set(lost_key, b"another-writer", ex=60)
        # The write is still in flight: the other lease must stay renewed
        # after the renewal that found the first one lost.
        observed_cache.watched_renewed.clear()
        observed_cache.watched_renewals = 0
        observed_cache.watched_renewals_needed = 3
        observed_cache.watched_renewed.wait(_WAIT_S)

    try:
        with (
            patch.object(document_write_lock, "_WRITE_LOCK_RENEW_INTERVAL_S", 0.1),
            pytest.raises(CacheLockLostError),
        ):
            _index_batch(
                pair_ids,
                [make_doc(f"{prefix}-a"), make_doc(f"{prefix}-b")],
                _RecordingIndex(lose_the_first_lease),
            )
        assert observed_cache.watched_renewed.is_set()
    finally:
        cache.delete(lost_key)


def test_a_lease_lost_while_waiting_for_another_stops_the_batch(
    pair_ids: tuple[int, int], observed_cache: _ObservedCache
) -> None:
    prefix = f"write-lock-lost-wait-{uuid4().hex[:8]}"
    first_key = f"document_index_write_lock:{prefix}-a"
    busy_key = f"document_index_write_lock:{prefix}-b"
    cache = get_cache_backend()
    cache.set(busy_key, b"another-writer", ex=60)
    writes: list[set[str]] = []

    def take_the_first_then_free_the_busy() -> None:
        # The batch holds the first lease and waits for the busy one.
        observed_cache.lock_refused.wait(_WAIT_S)
        cache.set(first_key, b"another-writer", ex=60)
        cache.delete(busy_key)

    releaser = threading.Thread(target=take_the_first_then_free_the_busy)
    try:
        releaser.start()
        with pytest.raises(CacheLockLostError):
            _index_batch(
                pair_ids,
                [make_doc(f"{prefix}-a"), make_doc(f"{prefix}-b")],
                _RecordingIndex(writes.append),
            )
        assert writes == []
        assert cache.get(first_key) == b"another-writer"
    finally:
        releaser.join(timeout=_WAIT_S)
        assert not releaser.is_alive()
        cache.delete(first_key)
        cache.delete(busy_key)


def test_renewals_of_a_lock_never_overlap(
    tenant_context: None,  # noqa: ARG001
    observed_cache: _ObservedCache,
) -> None:
    """A Redis renewal fails when another renewal of the same key runs at
    once, which would read as a lost lock."""
    doc_id = f"write-lock-overlap-{uuid4().hex[:8]}"
    with (
        patch.object(document_write_lock, "_WRITE_LOCK_RENEW_INTERVAL_S", 0.001),
        document_write_lock.document_write_lock(
            POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE, [doc_id]
        ) as confirm_held,
    ):
        for _ in range(300):
            confirm_held()
    assert observed_cache.max_concurrent_renewals == 1


def test_a_nested_lock_reuses_the_locks_its_context_holds(
    tenant_context: None,  # noqa: ARG001
) -> None:
    prefix = f"write-lock-nested-{uuid4().hex[:8]}"
    outer_key = f"document_index_write_lock:{prefix}-a"
    inner_key = f"document_index_write_lock:{prefix}-b"
    cache = get_cache_backend()

    with document_write_lock.document_write_lock(
        POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE, [f"{prefix}-a"]
    ):
        with document_write_lock.document_write_lock(
            POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            [f"{prefix}-a", f"{prefix}-b"],
            wait_s=1,
        ) as confirm_held:
            confirm_held()
            assert cache.get(inner_key) is not None
        # The inner block leaves the lock it did not take.
        assert cache.get(outer_key) is not None
        assert cache.get(inner_key) is None
    assert cache.get(outer_key) is None


@pytest.mark.parametrize("asks", ["outer", "nested"])
def test_the_check_of_a_context_covers_all_its_locks(
    tenant_context: None,  # noqa: ARG001
    asks: str,
) -> None:
    """The document index checks with no lock object at hand. A nested writer reuses the
    lock of the outer one, so it must see that this one is gone."""
    outer, inner = f"outer-{uuid4().hex}", f"inner-{uuid4().hex}"
    tenant_id = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    check = document_write_lock.confirm_document_write_locks
    check()
    with document_write_lock.document_write_lock(
        tenant_id, [outer], check_before_writes=asks == "outer"
    ):
        with document_write_lock.document_write_lock(
            tenant_id, [outer, inner], check_before_writes=asks == "nested"
        ):
            check()
            get_cache_backend().delete(f"document_index_write_lock:{outer}")
            with pytest.raises(CacheLockLostError):
                check()
        if asks == "outer":
            with pytest.raises(CacheLockLostError):
                check()
        else:
            check()
    check()


def test_a_writer_that_does_not_ask_for_the_check_pays_nothing(
    tenant_context: None,  # noqa: ARG001
) -> None:
    """Connector batches, pruning and the ingestion API."""
    document_id = f"connector-{uuid4().hex}"
    with (
        patch.object(
            RedisCacheBackend, "renew_if_value", autospec=True, return_value=True
        ) as renew,
        document_write_lock.document_write_lock(
            POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE, [document_id]
        ),
    ):
        before = renew.call_count
        get_cache_backend().delete(f"document_index_write_lock:{document_id}")
        for _ in range(3):
            document_write_lock.confirm_document_write_locks()
        assert renew.call_count == before


@pytest.mark.parametrize("lease_can_be_over", [False, True])
def test_a_cache_that_does_not_answer_stops_a_write_only_after_the_lease(
    tenant_context: None,  # noqa: ARG001
    lease_can_be_over: bool,
) -> None:
    with (
        document_write_lock.document_write_lock(
            POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            [f"silent-{uuid4().hex}"],
            check_before_writes=True,
        ) as confirm_held,
        patch.object(
            RedisCacheBackend, "renew_if_value", side_effect=RedisConnectionError
        ),
        patch.object(LeaseHeartbeat, "is_lost", return_value=lease_can_be_over),
    ):
        # The commit always needs an answer.
        with pytest.raises(RedisConnectionError):
            confirm_held()
        if lease_can_be_over:
            with pytest.raises(CacheLockLostError):
                document_write_lock.confirm_document_write_locks()
        else:
            document_write_lock.confirm_document_write_locks()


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
            patch.object(document_write_lock, "_WRITE_LOCK_LEASE_S", 2),
            patch.object(document_write_lock, "_WRITE_LOCK_RENEW_INTERVAL_S", 0.2),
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
        assert not releaser.is_alive()


def test_cleanup_deletes_a_document_only_after_its_write(
    db_session: Session, pair_ids: tuple[int, int], observed_cache: _ObservedCache
) -> None:
    doc_id = f"write-lock-cleanup-{uuid4().hex[:8]}"
    connector_id, credential_id = pair_ids
    order: list[str] = []
    cleanup_moved = observed_cache.other_writer_moved
    cleanup_results: list[bool] = []

    def delete_documents(_ids: list[str]) -> int:
        order.append("cleanup delete")
        cleanup_moved.set()
        return 0

    deleting_index = MagicMock()
    deleting_index.delete_documents.side_effect = delete_documents

    def run_cleanup() -> None:
        result = document_batch_by_cc_pair_cleanup_task.apply(
            args=(
                [doc_id],
                connector_id,
                credential_id,
                POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            )
        )
        cleanup_results.append(result.successful())

    cleanup = threading.Thread(
        target=contextvars.copy_context().run, args=(run_cleanup,)
    )

    def write_while_cleanup_starts(_ids: set[str]) -> None:
        cleanup.start()
        cleanup_moved.wait(_WAIT_S)
        order.append("write end")

    with patch(
        "onyx.background.celery.tasks.shared.tasks.get_default_document_index",
        return_value=deleting_index,
    ):
        try:
            result = _index_batch(
                pair_ids,
                [make_doc(doc_id)],
                _RecordingIndex(write_while_cleanup_starts),
            )
        finally:
            if cleanup.ident is not None:
                cleanup.join(timeout=_WAIT_S)
                assert not cleanup.is_alive()

    assert result.failures == []
    assert cleanup_results == [True]
    assert order == ["write end", "cleanup delete"]
    assert observed_cache.lock_refused.is_set()
    assert get_doc_row(db_session, doc_id) is None


class _CleanupRetried(Exception):
    """Raised in place of a Celery retry, with the error that asked for it."""

    def __init__(self, exc: BaseException) -> None:
        super().__init__(str(exc))
        self.exc = exc


def _cleanup_taking_over_its_lock(
    pair_ids: tuple[int, int], doc_id: str, index_call: str
) -> None:
    """Runs the cleanup of `doc_id` for the pair. Another writer takes the
    document's lock during the index call named `index_call`. Raises
    _CleanupRetried when the cleanup fails and asks for a retry."""
    connector_id, credential_id = pair_ids
    lock_key = f"document_index_write_lock:{doc_id}"
    cache = get_cache_backend()
    document_index = MagicMock()
    document_index.configure_mock(
        **{
            f"{index_call}.side_effect": lambda *_args, **_kwargs: cache.set(
                lock_key, b"another-writer", ex=60
            )
        }
    )
    task = MagicMock(max_retries=3)
    task.request.retries = 0

    def retry(*, exc: BaseException, **_kwargs: object) -> None:
        raise _CleanupRetried(exc)

    task.retry.side_effect = retry
    try:
        with patch(
            "onyx.background.celery.tasks.shared.tasks.get_default_document_index",
            return_value=document_index,
        ):
            cleanup_documents_for_cc_pair(
                task,
                [doc_id],
                connector_id,
                credential_id,
                POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
                None,
            )
    except _CleanupRetried as retried:
        # The cleanup reached its index call and then lost the lock.
        assert any(name == index_call for name, _, _ in document_index.mock_calls)
        assert isinstance(retried.exc, CacheLockLostError)
        raise
    finally:
        cache.delete(lock_key)


def test_cleanup_that_lost_its_lock_keeps_the_document_row(
    db_session: Session, pair_ids: tuple[int, int]
) -> None:
    doc_id = f"write-lock-cleanup-lost-{uuid4().hex[:8]}"
    _index_batch(pair_ids, [make_doc(doc_id)], _RecordingIndex(lambda _ids: None))

    with pytest.raises(_CleanupRetried):
        _cleanup_taking_over_its_lock(pair_ids, doc_id, "delete_documents")
    assert get_doc_row(db_session, doc_id) is not None


def test_cleanup_that_lost_its_lock_leaves_a_shared_document_unsynced(
    db_session: Session, pair_ids: tuple[int, int]
) -> None:
    doc_id = f"write-lock-cleanup-shared-{uuid4().hex[:8]}"
    _index_batch(pair_ids, [make_doc(doc_id)], _RecordingIndex(lambda _ids: None))
    other_pair = make_cc_pair(db_session)
    try:
        upsert_document_by_connector_credential_pair(
            db_session, other_pair.connector_id, other_pair.credential_id, [doc_id]
        )
        db_session.commit()

        with pytest.raises(_CleanupRetried):
            _cleanup_taking_over_its_lock(pair_ids, doc_id, "update")
        row = get_doc_row(db_session, doc_id)
        assert row is not None and row.last_synced is None
    finally:
        db_session.rollback()
        cleanup_cc_pair(db_session, other_pair)


def test_ingestion_delete_waits_for_the_write(
    db_session: Session,
    pair_ids: tuple[int, int],
    observed_cache: _ObservedCache,
    make_test_user: MakeTestUser,
) -> None:
    doc_id = f"write-lock-ingestion-wait-{uuid4().hex[:8]}"
    user = make_test_user("ingestion_delete_wait", is_admin=True)
    order: list[str] = []
    # Set when the delete is refused the lock, or deletes under the write.
    delete_moved = observed_cache.other_writer_moved
    delete_errors: list[BaseException] = []
    deleting_index = MagicMock()

    def delete(*_args: Any, **_kwargs: Any) -> None:
        order.append("ingestion delete")
        delete_moved.set()

    deleting_index.delete.side_effect = delete

    def run_delete() -> None:
        try:
            with get_session_with_current_tenant() as request_session:
                delete_ingestion_doc(
                    document_id=doc_id, user=user, db_session=request_session
                )
        except BaseException as error:
            delete_errors.append(error)

    deleter = threading.Thread(
        target=contextvars.copy_context().run, args=(run_delete,)
    )

    def write_while_delete_starts(_ids: set[str]) -> None:
        deleter.start()
        delete_moved.wait(_WAIT_S)
        order.append("write end")

    with patch(
        "onyx.server.onyx_api.ingestion.get_default_document_index",
        return_value=deleting_index,
    ):
        try:
            result = _index_batch(
                pair_ids,
                [make_doc(doc_id, from_ingestion_api=True)],
                _RecordingIndex(write_while_delete_starts),
            )
        finally:
            if deleter.ident is not None:
                deleter.join(timeout=_WAIT_S)
                assert not deleter.is_alive()

    assert result.failures == []
    assert delete_errors == []
    assert order == ["write end", "ingestion delete"]
    assert observed_cache.lock_refused.is_set()
    assert get_doc_row(db_session, doc_id) is None


def test_ingestion_delete_of_a_busy_document_is_a_conflict(
    pair_ids: tuple[int, int], make_test_user: MakeTestUser
) -> None:
    doc_id = f"write-lock-ingestion-busy-{uuid4().hex[:8]}"
    _index_batch(
        pair_ids,
        [make_doc(doc_id, from_ingestion_api=True)],
        _RecordingIndex(lambda _ids: None),
    )
    user = make_test_user("ingestion_delete_busy", is_admin=True)
    lock_key = f"document_index_write_lock:{doc_id}"
    cache = get_cache_backend()
    cache.set(lock_key, b"another-writer", ex=60)
    try:
        with (
            patch.object(ingestion, "_DELETE_WRITE_LOCK_WAIT_S", 0.5),
            patch.object(ingestion, "get_default_document_index") as get_index,
            get_session_with_current_tenant() as request_session,
            pytest.raises(OnyxError) as raised,
        ):
            delete_ingestion_doc(
                document_id=doc_id, user=user, db_session=request_session
            )
        assert raised.value.error_code == OnyxErrorCode.CONFLICT
        get_index.return_value.delete.assert_not_called()
    finally:
        cache.delete(lock_key)


def test_no_transaction_is_open_during_the_ingestion_delete(
    db_session: Session, pair_ids: tuple[int, int], make_test_user: MakeTestUser
) -> None:
    doc_id = f"write-lock-ingestion-{uuid4().hex[:8]}"
    _index_batch(
        pair_ids,
        [make_doc(doc_id, from_ingestion_api=True)],
        _RecordingIndex(lambda _ids: None),
    )
    user = make_test_user("ingestion_delete_txn", is_admin=True)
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
