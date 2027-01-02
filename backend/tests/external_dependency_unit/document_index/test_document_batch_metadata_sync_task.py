"""Guards the batched metadata sync against real Postgres, Redis and OpenSearch:
a batch costs a fixed number of SQL statements, each
document keeps its own watermark, and only the documents that fail are retried."""

import threading
import time
from collections import Counter
from collections.abc import Callable, Generator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from datetime import datetime, timedelta, timezone
from typing import Any, cast
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from celery.exceptions import Retry
from celery.result import EagerResult
from redis.exceptions import LockNotOwnedError
from sqlalchemy import any_, create_engine, event, func, literal, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from onyx.background.celery.tasks.vespa import document_sync
from onyx.background.celery.tasks.vespa import tasks as sync_tasks
from onyx.background.celery.tasks.vespa.document_sync import (
    METADATA_SYNC_STALL_SECONDS,
    generate_document_sync_tasks,
    get_metadata_sync_taskset_key,
    reset_stalled_metadata_sync,
)
from onyx.configs.constants import (
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
    OnyxRedisConstants,
)
from onyx.db import document as document_db
from onyx.db.document import (
    get_metadata_entry_counts,
    later_last_modified,
    mark_cc_pair_documents_for_sync__no_commit,
    mark_document_ids_for_sync,
    mark_documents_as_synced,
    mark_documents_for_sync__no_commit,
    upsert_document_by_connector_credential_pair,
)
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.enums import ConnectorManageRole, SyncType
from onyx.db.models import (
    ConnectorCredentialPair,
    DocumentByConnectorCredentialPair,
    DocumentSet,
    DocumentSet__ConnectorCredentialPair,
    SyncRecord,
    UserGroup,
    UserGroup__ConnectorCredentialPair,
)
from onyx.db.models import Document as DbDocument
from onyx.document_index.interfaces import (
    MetadataUpdateRequest,
    TenantState,
)
from onyx.document_index.opensearch import client as client_module
from onyx.document_index.opensearch.client import OpenSearchIndexClient
from onyx.document_index.opensearch.opensearch_document_index import (
    OpenSearchDocumentIndex,
    OpenSearchIndexPair,
)
from onyx.document_index.opensearch.schema import get_opensearch_doc_chunk_id
from onyx.redis import redis_metadata_sync
from onyx.redis.redis_connector_delete import RedisConnectorDelete
from onyx.redis.redis_document_set import RedisDocumentSet
from onyx.redis.redis_metadata_sync import iterate_killed_metadata_sync_tasks
from onyx.redis.redis_pool import get_redis_client
from onyx.redis.redis_usergroup import RedisUserGroup
from onyx.redis.tenant_redis_client import TenantRedisPipeline
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.document_index.conftest import (
    make_chunk,
    make_indexing_metadata,
)
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
    mark_document_synced,
)

TENANT_ID = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
TENANT_STATE = TenantState(tenant_id=TENANT_ID, multitenant=False)
CHUNKS_PER_DOC = 2
MODIFIED_AT = datetime(2026, 1, 1, tzinfo=timezone.utc)
MAX_TRIES = sync_tasks.METADATA_SYNC_MAX_RETRIES + 1


@pytest.fixture
def pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    cc_pair = make_cc_pair(db_session)
    try:
        yield cc_pair
    finally:
        db_session.rollback()
        cleanup_cc_pair(db_session, cc_pair)


@pytest.fixture
def doc_ids(
    db_session: Session,
    pair: ConnectorCredentialPair,
    opensearch_index: OpenSearchDocumentIndex,
    test_index_name: str,
) -> Generator[list[str], None, None]:
    """Indexed documents that need a sync, each with its own last_modified."""
    prefix = f"batch-sync-{uuid4().hex[:8]}"
    ids = [f"{prefix}-{i}" for i in range(4)]
    for doc_id in ids:
        db_session.add(
            DbDocument(
                id=doc_id,
                semantic_id=doc_id,
                chunk_count=CHUNKS_PER_DOC,
                boost=5,
                doc_created_at=MODIFIED_AT,
                last_synced=None,
            )
        )
    db_session.commit()
    upsert_document_by_connector_credential_pair(
        db_session, pair.connector_id, pair.credential_id, ids
    )
    # The link above also stamps last_modified.
    for i, doc_id in enumerate(ids):
        db_session.execute(
            update(DbDocument)
            .where(DbDocument.id == doc_id)
            .values(last_modified=MODIFIED_AT + timedelta(hours=i))
        )
    db_session.commit()
    for doc_id in ids:
        opensearch_index.index(
            chunks=[make_chunk(doc_id, chunk_id=i) for i in range(CHUNKS_PER_DOC)],
            indexing_metadata=make_indexing_metadata([doc_id], [0], [CHUNKS_PER_DOC]),
        )
    try:
        yield ids
    finally:
        db_session.rollback()
        OpenSearchIndexClient(index_name=test_index_name).refresh_index()
        opensearch_index.delete_documents(ids)
        db_session.query(DocumentByConnectorCredentialPair).filter(
            DocumentByConnectorCredentialPair.id.in_(ids)
        ).delete(synchronize_session=False)
        db_session.query(DbDocument).filter(DbDocument.id.in_(ids)).delete(
            synchronize_session=False
        )
        db_session.commit()


def _sync(index: OpenSearchDocumentIndex, document_ids: list[str]) -> EagerResult:
    document_index = OpenSearchIndexPair(primary=index, secondary=None)
    with patch.object(
        sync_tasks, "get_default_document_index", return_value=document_index
    ):
        return sync_tasks.document_index_metadata_sync_task.apply(
            kwargs={"document_ids": document_ids, "tenant_id": TENANT_ID}
        )


def _boosts(index_name: str, doc_id: str) -> list[int | None]:
    client = OpenSearchIndexClient(index_name=index_name)
    return [
        client.get_document(
            get_opensearch_doc_chunk_id(TENANT_STATE, doc_id, chunk_index)
        ).global_boost
        for chunk_index in range(CHUNKS_PER_DOC)
    ]


def _rows(db_session: Session, doc_ids: list[str]) -> dict[str, DbDocument]:
    db_session.expire_all()
    rows = db_session.query(DbDocument).filter(DbDocument.id.in_(doc_ids))
    return {row.id: row for row in rows}


def _fail_chunks_of(
    doc_id: str, error: dict[str, Any], attempts: list[set[str]]
) -> Any:
    """A bulk that answers `error` for the chunks of one document and really
    sends the others. Records the chunk ids of each call."""
    real_bulk = client_module.bulk

    def _bulk(client: Any, actions: Any, **kwargs: Any) -> tuple[int, list[Any]]:
        actions = list(actions)
        attempts.append({action["_id"] for action in actions})
        good = [action for action in actions if not action["_id"].startswith(doc_id)]
        successes, errors = real_bulk(client, good, **kwargs) if good else (0, [])
        return successes, errors + [
            {"update": {"_id": action["_id"], **error}}
            for action in actions
            if action["_id"].startswith(doc_id)
        ]

    return patch.object(client_module, "bulk", _bulk)


def test_a_batch_costs_a_fixed_number_of_statements(
    db_session: Session,
    doc_ids: list[str],
    opensearch_index: OpenSearchDocumentIndex,
    test_index_name: str,
) -> None:
    statements: list[str] = []

    def _record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    engine = SqlEngine.get_engine()
    counts: list[int] = []
    bulk = MagicMock(side_effect=client_module.bulk)
    event.listen(engine, "before_cursor_execute", _record)
    try:
        with patch.object(client_module, "bulk", bulk):
            for batch in (doc_ids[:1], doc_ids):
                statements.clear()
                result = _sync(opensearch_index, [*batch, "no-such-document"])
                assert result.successful(), result.traceback
                counts.append(len(statements))
    finally:
        event.remove(engine, "before_cursor_execute", _record)

    # One for each document of the two runs.
    assert bulk.call_count == 1 + len(doc_ids)
    assert counts[0] == counts[1]
    for doc_id, row in _rows(db_session, doc_ids).items():
        assert _boosts(test_index_name, doc_id) == [5] * CHUNKS_PER_DOC
        assert row.last_synced == row.last_modified


@pytest.mark.parametrize(
    "error",
    [
        {"status": 409, "error": {"type": "version_conflict_engine_exception"}},
        {"status": 429, "error": {"type": "rejected_execution_exception"}},
        # Fails again when the client sends it a second time.
        {"status": 503, "error": {"type": "already_closed_exception"}},
    ],
)
def test_only_the_failed_document_is_retried_and_stays_stale(
    db_session: Session,
    doc_ids: list[str],
    opensearch_index: OpenSearchDocumentIndex,
    test_index_name: str,
    error: dict[str, Any],
) -> None:
    bad_id, *good_ids = doc_ids
    attempts: list[set[str]] = []

    with _fail_chunks_of(bad_id, error, attempts):
        result = _sync(opensearch_index, doc_ids)

    assert result.failed()
    sent = Counter(chunk_id for chunk_ids in attempts for chunk_id in chunk_ids)
    assert len(sent) == len(doc_ids) * CHUNKS_PER_DOC
    for chunk_id, times in sent.items():
        assert times >= MAX_TRIES if chunk_id.startswith(bad_id) else times == 1
    rows = _rows(db_session, doc_ids)
    for doc_id in good_ids:
        assert _boosts(test_index_name, doc_id) == [5] * CHUNKS_PER_DOC
        assert rows[doc_id].last_synced == rows[doc_id].last_modified
    assert rows[bad_id].last_synced is None


def test_one_document_that_raises_does_not_block_the_batch(
    db_session: Session, doc_ids: list[str], opensearch_index: OpenSearchDocumentIndex
) -> None:
    """An error that names no document, such as an id that cannot be a chunk id."""
    bad_id, *good_ids = doc_ids
    real_update = opensearch_index.update

    def _update(requests: Any, **kwargs: Any) -> None:
        if any(bad_id in request.document_ids for request in requests):
            raise ValueError("bad document")
        real_update(requests, **kwargs)

    with patch.object(opensearch_index, "update", side_effect=_update):
        result = _sync(opensearch_index, doc_ids)

    assert result.failed()
    rows = _rows(db_session, doc_ids)
    assert rows[bad_id].last_synced is None
    assert all(
        rows[doc_id].last_synced == rows[doc_id].last_modified for doc_id in good_ids
    )


def test_bad_documents_in_a_row_do_not_hold_back_the_others() -> None:
    """The bad documents come first in the batch on every pass, and there are
    enough of them to look like an outage."""
    bad_ids = [f"bad-{i}" for i in range(sync_tasks.METADATA_SYNC_MAX_FAILURES_IN_ROW)]
    synced: set[str] = set()

    def _update(requests: list[MetadataUpdateRequest]) -> None:
        if requests[0].document_ids[0] in bad_ids:
            raise ValueError("bad document")
        synced.update(requests[0].document_ids)

    index = MagicMock()
    index.update.side_effect = _update
    requests = [
        MetadataUpdateRequest(document_ids=[doc_id], doc_id_to_chunk_cnt={doc_id: 1})
        for doc_id in [*bad_ids, "good"]
    ]
    # A pass misses the good document with a chance of 1 in 4.
    for _ in range(100):
        sync_tasks._write_documents(index, requests)
    assert synced == {"good"}


def test_an_outage_stops_each_try_early_and_leaves_all_stale(
    db_session: Session, doc_ids: list[str], opensearch_index: OpenSearchDocumentIndex
) -> None:
    update_mock = MagicMock(side_effect=ConnectionError("no index"))
    with patch.object(opensearch_index, "update", update_mock):
        result = _sync(opensearch_index, doc_ids)

    assert result.failed()
    assert (
        update_mock.call_count
        == MAX_TRIES * sync_tasks.METADATA_SYNC_MAX_FAILURES_IN_ROW
    )
    assert all(row.last_synced is None for row in _rows(db_session, doc_ids).values())


class _StubIndex:
    """Holds the boost of each document. `before_write` runs between the read of
    the metadata and the write."""

    def __init__(self) -> None:
        self.boosts: dict[str, float | None] = {}
        self.before_write: list[Callable[[], None]] = []
        self.after_write: list[Callable[[], None]] = []

    def update(self, requests: list[MetadataUpdateRequest]) -> None:
        before = self.before_write.pop(0) if self.before_write else None
        after = self.after_write.pop(0) if self.after_write else None
        if before:
            before()
        for request in requests:
            self.boosts[request.document_ids[0]] = request.boost
        if after:
            after()


def _is_stale(db_session: Session, doc_id: str) -> bool:
    row = _rows(db_session, [doc_id])[doc_id]
    if row.last_modified is None:
        raise RuntimeError("last_modified is not nullable")
    return row.last_synced is None or row.last_modified > row.last_synced


@pytest.mark.parametrize("late_writer_stamps_first", [True, False])
def test_a_late_write_of_an_overlapping_sync_leaves_the_document_stale(
    db_session: Session, doc_ids: list[str], late_writer_stamps_first: bool
) -> None:
    """The late sync reads boost 5. The boost changes to 9, and a second sync
    reads and writes 9. Then the late sync writes 5 again."""
    doc_id = doc_ids[0]
    index = _StubIndex()
    second_wrote, late_done = threading.Event(), threading.Event()

    def _second_sync() -> None:
        sync_tasks._sync_documents_metadata([doc_id])

    second = threading.Thread(target=copy_context().run, args=(_second_sync,))

    def _change_and_start_second_sync() -> None:
        with get_session_with_current_tenant() as other_session:
            other_session.execute(
                update(DbDocument)
                .where(DbDocument.id == doc_id)
                .values(boost=9, last_modified=later_last_modified())
            )
            other_session.commit()
        second.start()
        assert second_wrote.wait(30)
        if not late_writer_stamps_first:
            second.join(30)

    def _second_has_written() -> None:
        second_wrote.set()
        if late_writer_stamps_first:
            assert late_done.wait(30)

    # The late sync takes the first entries, the second sync the next ones.
    index.before_write = [_change_and_start_second_sync, lambda: None]
    index.after_write = [lambda: None, _second_has_written]
    with patch.object(sync_tasks, "get_default_document_index", return_value=index):
        sync_tasks._sync_documents_metadata([doc_id])
        late_done.set()
        second.join(30)
        assert index.boosts[doc_id] == 5
        assert _is_stale(db_session, doc_id)

        # The next sync has no overlap, so it is the last one.
        sync_tasks._sync_documents_metadata([doc_id])
    assert index.boosts[doc_id] == 9
    assert not _is_stale(db_session, doc_id)


def test_overlapping_syncs_end_with_the_database_state(
    db_session: Session,
    doc_ids: list[str],
    opensearch_index: OpenSearchDocumentIndex,
    test_index_name: str,
) -> None:
    """Three writers change the same documents and sync them at the same time. The
    index writes conflict and land in any order. The syncs after them must leave
    the last committed state in the index."""
    document_index = OpenSearchIndexPair(primary=opensearch_index, secondary=None)

    def _change_and_sync(writer: int) -> None:
        for change in range(8):
            with get_session_with_current_tenant() as session:
                session.execute(
                    select(DbDocument.id)
                    .where(DbDocument.id.in_(doc_ids))
                    .order_by(DbDocument.id)
                    .with_for_update()
                )
                session.execute(
                    update(DbDocument)
                    .where(DbDocument.id.in_(doc_ids))
                    .values(
                        boost=10 * change + writer + 1,
                        last_modified=later_last_modified(),
                    )
                )
                session.commit()
            sync_tasks._sync_documents_metadata(doc_ids)

    with (
        patch.object(
            sync_tasks, "get_default_document_index", return_value=document_index
        ),
        ThreadPoolExecutor(max_workers=3) as executor,
    ):
        runs = [
            executor.submit(copy_context().run, _change_and_sync, writer)
            for writer in range(3)
        ]
        for run in runs:
            run.result(timeout=120)
        stale = [doc_id for doc_id in doc_ids if _is_stale(db_session, doc_id)]
        # No sync overlaps this one, so it leaves nothing stale.
        assert sync_tasks._sync_documents_metadata(stale) == []

    for doc_id, row in _rows(db_session, doc_ids).items():
        assert not _is_stale(db_session, doc_id)
        assert _boosts(test_index_name, doc_id) == [row.boost] * CHUNKS_PER_DOC


def test_a_sync_that_gives_up_leaves_the_document_stale(
    db_session: Session, doc_ids: list[str]
) -> None:
    """The failed write can have changed some chunks after another sync wrote and
    stamped the document."""
    doc_id = doc_ids[0]
    index = _StubIndex()

    def _other_sync_then_fail(_requests: Any) -> None:
        with patch.object(sync_tasks, "get_default_document_index", return_value=index):
            sync_tasks._sync_documents_metadata([doc_id])
        raise ConnectionError("no index")

    failing = MagicMock()
    failing.update.side_effect = _other_sync_then_fail
    with patch.object(sync_tasks, "get_default_document_index", return_value=failing):
        result = sync_tasks.document_index_metadata_sync_task.apply(
            kwargs={"document_ids": [doc_id], "tenant_id": TENANT_ID}
        )

    assert result.failed()
    assert _is_stale(db_session, doc_id)


def test_each_failed_try_marks_the_document_before_its_retry(
    db_session: Session, doc_ids: list[str]
) -> None:
    """The failed write can have changed some chunks after another sync stamped the
    document, and the retry can be lost. A retry that succeeds clears the mark."""
    doc_id = doc_ids[0]
    index = _StubIndex()

    def _other_sync_then_fail(_requests: Any) -> None:
        with patch.object(sync_tasks, "get_default_document_index", return_value=index):
            sync_tasks._sync_documents_metadata([doc_id])
        assert not _is_stale(db_session, doc_id)
        raise ConnectionError("no index")

    failing = MagicMock()
    failing.update.side_effect = _other_sync_then_fail
    task = MagicMock(max_retries=3)
    task.request.retries = 0
    task.retry.side_effect = Retry()
    with (
        patch.object(sync_tasks, "get_default_document_index", return_value=failing),
        pytest.raises(Retry),
    ):
        sync_tasks._run_metadata_sync(task, [doc_id], TENANT_ID)
    assert _is_stale(db_session, doc_id)

    task.request.retries = 1
    with patch.object(sync_tasks, "get_default_document_index", return_value=index):
        assert sync_tasks._run_metadata_sync(task, [doc_id], TENANT_ID)
    assert not _is_stale(db_session, doc_id)


def test_a_mark_that_fails_does_not_stop_the_retry(doc_ids: list[str]) -> None:
    task = MagicMock(max_retries=3)
    task.request.retries = 0
    task.retry.side_effect = Retry()
    failing = MagicMock()
    failing.update.side_effect = ConnectionError("no index")
    with (
        patch.object(sync_tasks, "get_default_document_index", return_value=failing),
        patch.object(
            sync_tasks,
            "mark_document_ids_for_sync",
            side_effect=ConnectionError("no database"),
        ),
        pytest.raises(Retry),
    ):
        sync_tasks._run_metadata_sync(task, doc_ids, TENANT_ID)
    task.retry.assert_called_once()


def test_change_during_the_write_and_missing_chunks(
    db_session: Session,
    doc_ids: list[str],
    opensearch_index: OpenSearchDocumentIndex,
) -> None:
    changed_id, no_count_id, missing_chunk_id, _ = doc_ids
    db_session.execute(
        update(DbDocument).where(DbDocument.id == no_count_id).values(chunk_count=None)
    )
    db_session.execute(
        update(DbDocument)
        .where(DbDocument.id == missing_chunk_id)
        .values(chunk_count=CHUNKS_PER_DOC + 1)
    )
    db_session.commit()
    real_update = opensearch_index.update

    def _change_then_update(requests: Any, **kwargs: Any) -> None:
        with get_session_with_current_tenant() as other_session:
            other_session.execute(
                update(DbDocument)
                .where(DbDocument.id == changed_id)
                .values(last_modified=datetime.now(timezone.utc))
            )
            other_session.commit()
        real_update(requests, **kwargs)

    with patch.object(opensearch_index, "update", side_effect=_change_then_update):
        result = _sync(opensearch_index, doc_ids)

    assert result.successful(), result.traceback
    rows = _rows(db_session, doc_ids)
    assert rows[changed_id].last_synced is None
    for doc_id in doc_ids[1:]:
        assert rows[doc_id].last_synced == rows[doc_id].last_modified


def test_documents_missing_from_the_future_index_are_deferred(
    db_session: Session,
    doc_ids: list[str],
    opensearch_index: OpenSearchDocumentIndex,
) -> None:
    missing_id = doc_ids[0]
    secondary = MagicMock()
    secondary.update.side_effect = client_module.OpenSearchDocumentMissingError(
        ["chunk"], [missing_id]
    )
    document_index = OpenSearchIndexPair(
        primary=opensearch_index, secondary=secondary, secondary_embedding_dim=8
    )
    with patch.object(
        sync_tasks, "get_default_document_index", return_value=document_index
    ):
        result = sync_tasks.document_index_metadata_sync_task.apply(
            kwargs={"document_ids": doc_ids, "tenant_id": TENANT_ID}
        )

    assert result.successful(), result.traceback
    for doc_id, row in _rows(db_session, doc_ids).items():
        assert row.last_synced == row.last_modified
        assert row.secondary_only_sync_pending is (doc_id == missing_id)


@pytest.fixture
def one_connection() -> Generator[Engine, None, None]:
    """The pool of a primary worker with one thread and no overflow."""
    engine = create_engine(
        SqlEngine.get_engine().url, pool_size=1, max_overflow=0, pool_timeout=2
    )
    with patch.object(SqlEngine, "_engine", engine):
        yield engine
    engine.dispose()


@pytest.fixture
def document_set(
    db_session: Session, pair: ConnectorCredentialPair, doc_ids: list[str]
) -> Generator[RedisDocumentSet, None, None]:
    """A changed document set with documents that are not stale."""
    row = DocumentSet(name=f"batch-sync-{uuid4().hex[:8]}", is_up_to_date=False)
    db_session.add(row)
    db_session.flush()
    db_session.add(
        DocumentSet__ConnectorCredentialPair(
            document_set_id=row.id, connector_credential_pair_id=pair.id
        )
    )
    db_session.execute(
        update(DbDocument)
        .where(DbDocument.id.in_(doc_ids))
        .values(last_synced=DbDocument.last_modified)
    )
    db_session.commit()
    set_id = row.id
    redis_set = RedisDocumentSet(TENANT_ID, set_id)
    try:
        yield redis_set
    finally:
        redis_set.reset()
        redis_set.redis.delete(
            redis_metadata_sync.metadata_sync_progress_key(redis_set.taskset_key)
        )
        db_session.rollback()
        db_session.query(SyncRecord).filter(
            SyncRecord.entity_id == set_id,
            SyncRecord.sync_type == SyncType.DOCUMENT_SET,
        ).delete(synchronize_session=False)
        for model, column in (
            (
                DocumentSet__ConnectorCredentialPair,
                DocumentSet__ConnectorCredentialPair.document_set_id,
            ),
            (DocumentSet, DocumentSet.id),
        ):
            db_session.query(model).filter(column == set_id).delete(
                synchronize_session=False
            )
        db_session.commit()


def test_a_document_set_marks_its_documents_and_queues_batches(
    doc_ids: list[str], document_set: RedisDocumentSet, one_connection: Engine
) -> None:
    """The documents are stale before their task exists: the set is marked synced
    even when a task fails. The dispatch works with one database connection and
    gives it back before each send."""
    stale_when_sent: list[bool] = []
    pool = cast(QueuePool, one_connection.pool)
    connections_when_sent: list[int] = []

    def _send_task(*_: Any, **options: Any) -> None:
        connections_when_sent.append(pool.checkedout())
        with get_session_with_current_tenant() as other_session:
            rows = _rows(other_session, options["kwargs"]["document_ids"]).values()
            stale_when_sent.extend(
                bool(
                    row.last_modified
                    and row.last_synced
                    and row.last_modified > row.last_synced
                )
                for row in rows
            )

    celery_app = MagicMock()
    celery_app.send_task.side_effect = _send_task
    lock = MagicMock()
    redis_client = get_redis_client(tenant_id=TENANT_ID)
    with (
        patch.object(redis_metadata_sync, "DOCUMENT_METADATA_SYNC_BATCH_SIZE", 3),
        get_session_with_current_tenant() as session,
    ):
        num_docs = sync_tasks.try_generate_document_set_sync_tasks(
            celery_app,
            int(document_set._id),
            session,
            redis_client,
            lock,
            TENANT_ID,
        )

    calls = celery_app.send_task.call_args_list
    assert num_docs == document_set.payload == len(doc_ids)
    assert [call.kwargs["kwargs"]["document_ids"] for call in calls] == [
        doc_ids[:3],
        doc_ids[3:],
    ]
    assert connections_when_sent == [0, 0]
    # One before the read, and one after it: the read can outlast the lease.
    assert lock.reacquire.call_count == 2
    assert stale_when_sent == [True] * len(doc_ids)
    assert redis_client.scard(document_set.taskset_key) == len(calls)
    for call in calls:
        assert call.args == (OnyxCeleryTask.DOCUMENT_INDEX_METADATA_SYNC_TASK,)
        assert call.kwargs["queue"] == OnyxCeleryQueues.VESPA_METADATA_SYNC
        assert call.kwargs["priority"] == OnyxCeleryPriority.MEDIUM
        assert call.kwargs["expires"] is None
        assert call.kwargs["kwargs"]["tenant_id"] == TENANT_ID


@pytest.mark.usefixtures("doc_ids")
def test_the_stale_check_sends_with_no_connection_held(one_connection: Engine) -> None:
    pool = cast(QueuePool, one_connection.pool)
    connections_when_sent: list[int] = []
    celery_app = MagicMock()
    celery_app.send_task.side_effect = lambda *_, **__: connections_when_sent.append(
        pool.checkedout()
    )
    with get_session_with_current_tenant() as session:
        num_docs = generate_document_sync_tasks(
            MagicMock(), 3, celery_app, session, MagicMock(), TENANT_ID
        )

    assert num_docs == 3
    assert connections_when_sent
    assert set(connections_when_sent) == {0}


def test_a_batch_does_not_deadlock_with_links_in_another_order(
    db_session: Session, doc_ids: list[str]
) -> None:
    """The foreign key check of a new link locks the document row. The batch locks
    the first document, then the last. The other transaction links the last, then
    the first."""
    first_id, last_id = doc_ids[0], doc_ids[-1]
    other_pair = make_cc_pair(db_session)

    def _mark_batch() -> None:
        with get_session_with_current_tenant() as batch_session:
            mark_document_ids_for_sync(batch_session, [first_id, last_id])

    def _link(session: Session, doc_id: str) -> None:
        session.add(
            DocumentByConnectorCredentialPair(
                id=doc_id,
                connector_id=other_pair.connector_id,
                credential_id=other_pair.credential_id,
                has_been_indexed=False,
            )
        )
        session.flush()

    try:
        with (
            ThreadPoolExecutor(max_workers=1) as executor,
            get_session_with_current_tenant() as link_session,
        ):
            _link(link_session, last_id)
            batch = executor.submit(copy_context().run, _mark_batch)
            # Ends at once, or waits for the link and holds the first document.
            wait([batch], timeout=2)
            _link(link_session, first_id)
            link_session.commit()
            batch.result(timeout=30)
    finally:
        cleanup_cc_pair(db_session, other_pair)


def _blocks_another_session(pid: int) -> bool:
    waiting = func.pg_stat_get_activity(None).table_valued("pid")
    with get_session_with_current_tenant() as session:
        return bool(
            session.scalar(
                select(func.count()).where(
                    literal(pid) == any_(func.pg_blocking_pids(waiting.c.pid))
                )
            )
        )


def _run_until_it_waits(
    executor: ThreadPoolExecutor, holder: Session, write: Callable[[Session], None]
) -> Future[None]:
    """Starts `write` in its own session, and returns when it waits for a row that
    `holder` locked."""
    holder_pid = holder.scalar(select(func.pg_backend_pid())) or 0

    def _write() -> None:
        with get_session_with_current_tenant() as session:
            write(session)
            session.commit()

    context = copy_context()
    run = executor.submit(lambda: context.run(_write))
    deadline = time.monotonic() + 30
    while not _blocks_another_session(holder_pid):
        assert not run.done() and time.monotonic() < deadline
        wait([run], timeout=0.05)
    return run


def _mark_documents(session: Session, *ids: str) -> None:
    mark_documents_for_sync__no_commit(
        session, select(DbDocument.id).where(DbDocument.id.in_(ids))
    )


def _stamp_as_synced(session: Session, ids: list[str]) -> None:
    mark_documents_as_synced(session, dict.fromkeys(ids, MODIFIED_AT))


@pytest.mark.parametrize("sync_write", [mark_document_ids_for_sync, _stamp_as_synced])
def test_a_sync_does_not_deadlock_with_a_mark_of_many_batches(
    db_session: Session,
    doc_ids: list[str],
    sync_write: Callable[[Session, list[str]], None],
) -> None:
    """A mark takes its batches in the order of the query plan, and holds each until
    it commits. Here it holds the last document when the sync starts, and then takes
    the first. A sync that held the first while it waits would be a deadlock."""
    with (
        ThreadPoolExecutor(max_workers=1) as executor,
        get_session_with_current_tenant() as mark_session,
    ):
        _mark_documents(mark_session, doc_ids[-1])
        sync = _run_until_it_waits(
            executor, mark_session, lambda session: sync_write(session, doc_ids)
        )
        _mark_documents(mark_session, *doc_ids[:-1])
        mark_session.commit()
        sync.result(timeout=30)

    assert all(_is_stale(db_session, doc_id) for doc_id in doc_ids)


def test_two_marks_of_shared_documents_both_end(
    db_session: Session, pair: ConnectorCredentialPair, doc_ids: list[str]
) -> None:
    for doc_id in doc_ids:
        mark_document_synced(db_session, doc_id)

    with (
        patch.object(document_db, "_SYNC_MARK_BATCH_SIZE", 2),
        ThreadPoolExecutor(max_workers=1) as executor,
        get_session_with_current_tenant() as first_session,
    ):
        mark_cc_pair_documents_for_sync__no_commit(first_session, [pair.id])
        second = _run_until_it_waits(
            executor,
            first_session,
            lambda session: mark_cc_pair_documents_for_sync__no_commit(
                session, [pair.id]
            ),
        )
        first_session.commit()
        second.result(timeout=30)

    assert all(_is_stale(db_session, doc_id) for doc_id in doc_ids)


@pytest.mark.parametrize("waiting_tasks", [0, 1])
def test_a_sync_with_lost_tasks_drops_its_fence(
    document_set: RedisDocumentSet, waiting_tasks: int
) -> None:
    """The fence of a killed worker's tasks must not stop the next change of the
    set until the broker sends the tasks again."""
    redis_client = get_redis_client(tenant_id=TENANT_ID)
    redis_client.sadd(document_set.taskset_key, "lost-1", "lost-2")
    document_set.set_fence(1000)
    broker = MagicMock()
    broker.llen.return_value = waiting_tasks
    clock = MagicMock(return_value=1_000_000.0)
    lock = MagicMock()

    def _reset() -> bool:
        return reset_stalled_metadata_sync(
            redis_client,
            broker,
            fence_key=document_set.fence_key,
            taskset_key=document_set.taskset_key,
            lock=lock,
        )

    with patch.object(document_sync.time, "time", clock):
        assert not _reset()
        # One task ends, which starts the time again.
        clock.return_value += METADATA_SYNC_STALL_SECONDS
        redis_client.srem(document_set.taskset_key, "lost-1")
        assert not _reset()
        clock.return_value += METADATA_SYNC_STALL_SECONDS - 1
        assert not _reset()
        clock.return_value += 1
        if waiting_tasks == 0:
            # Another beat took the lock after the checks. Its new tasks must stay.
            lock.reacquire.side_effect = LockNotOwnedError("lost")
            with pytest.raises(LockNotOwnedError):
                _reset()
            assert document_set.fenced
            assert redis_client.scard(document_set.taskset_key) == 1
            lock.reacquire.side_effect = None
        assert _reset() is (waiting_tasks == 0)

    assert document_set.fenced is (waiting_tasks > 0)


def test_a_sync_with_a_slow_task_keeps_its_fence(
    document_set: RedisDocumentSet, doc_ids: list[str]
) -> None:
    """One slow batch on an empty queue. The batch is longer than its lease, so the
    lease must be renewed while the index write runs."""
    redis_client = get_redis_client(tenant_id=TENANT_ID)
    task_id = f"{document_set.task_id_prefix}_{uuid4()}"
    redis_client.sadd(document_set.taskset_key, task_id, "lost")
    document_set.set_fence(1000)
    broker = MagicMock()
    broker.llen.return_value = 0
    clock = MagicMock(return_value=1_000_000.0)

    def _reset() -> bool:
        return reset_stalled_metadata_sync(
            redis_client,
            broker,
            fence_key=document_set.fence_key,
            taskset_key=document_set.taskset_key,
            lock=MagicMock(),
        )

    results: list[bool] = []

    def _slow_update(_requests: Any) -> None:
        if not results:
            assert not _reset()
            clock.return_value += 2 * METADATA_SYNC_STALL_SECONDS
            lease_passed = threading.Event()
            lease_passed.wait(2.5)
            results.append(_reset())

    index = MagicMock()
    index.update.side_effect = _slow_update
    with (
        patch.object(document_sync.time, "time", clock),
        patch.object(redis_metadata_sync, "_RUNNING_TASK_LEASE_S", 1),
        patch.object(redis_metadata_sync, "_RUNNING_TASK_RENEW_INTERVAL_S", 0.2),
        patch.object(sync_tasks, "get_default_document_index", return_value=index),
    ):
        result = sync_tasks.document_index_metadata_sync_task.apply(
            kwargs={"document_ids": doc_ids, "tenant_id": TENANT_ID}, task_id=task_id
        )
        assert result.successful(), result.traceback
        assert results == [False]
        assert document_set.fenced

        # The task ended without its taskset entry, and the lease passes.
        threading.Event().wait(1.2)
        assert _reset()


def test_each_fence_names_its_own_taskset() -> None:
    document_set = RedisDocumentSet(TENANT_ID, 7)
    group = RedisUserGroup(TENANT_ID, 8)
    for fence_key, taskset_key in (
        (document_set.fence_key, document_set.taskset_key),
        (group.fence_key, group.taskset_key),
        (
            document_sync.DOCUMENT_SYNC_FENCE_KEY,
            document_sync.DOCUMENT_SYNC_TASKSET_KEY,
        ),
        (f"{RedisConnectorDelete.FENCE_PREFIX}_9", None),
    ):
        assert get_metadata_sync_taskset_key(fence_key) == taskset_key


def test_a_reset_deletes_the_fence_its_taskset_and_its_entry_together(
    document_set: RedisDocumentSet,
) -> None:
    redis_client = document_set.redis
    entry = document_set.fence_key.encode()

    def _state() -> tuple[bool, bool, bool]:
        return (
            document_set.fenced,
            bool(redis_client.exists(document_set.taskset_key)),
            redis_client.sismember(OnyxRedisConstants.ACTIVE_FENCES, entry),
        )

    redis_client.sadd(document_set.taskset_key, "task")
    document_set.set_fence(1000)
    with (
        patch.object(TenantRedisPipeline, "execute", side_effect=ConnectionError()),
        pytest.raises(ConnectionError),
    ):
        document_set.reset()
    assert _state() == (True, True, True)

    document_set.reset()
    assert _state() == (False, False, False)


def test_a_task_that_a_reset_dropped_does_nothing(
    db_session: Session, document_set: RedisDocumentSet, doc_ids: list[str]
) -> None:
    """A worker can hold tasks of a sync that was reset ahead of their newer copies.
    If they ran, the newer ones would look lost and be reset again, without end."""
    redis_client = document_set.redis
    db_session.execute(
        update(DbDocument).where(DbDocument.id.in_(doc_ids)).values(last_synced=None)
    )
    db_session.commit()
    index = _StubIndex()

    def _run(task_id: str, **message: Any) -> set[str]:
        index.boosts.clear()
        with patch.object(sync_tasks, "get_default_document_index", return_value=index):
            result = sync_tasks.document_index_metadata_sync_task.apply(
                kwargs={"tenant_id": TENANT_ID, **message}, task_id=task_id
            )
        assert result.successful(), result.traceback
        return set(index.boosts)

    for prefix, taskset_key in (
        (document_set.task_id_prefix, document_set.taskset_key),
        (document_sync.DOCUMENT_SYNC_PREFIX, document_sync.DOCUMENT_SYNC_TASKSET_KEY),
    ):
        dropped_id, newer_id = f"{prefix}_{uuid4()}", f"{prefix}_{uuid4()}"
        redis_client.sadd(taskset_key, newer_id)
        try:
            assert _run(dropped_id, document_ids=doc_ids[:2]) == set()
            # A message of the previous release has the same kind of id.
            assert _run(dropped_id, document_id=doc_ids[0]) == set()
            assert all(_is_stale(db_session, doc_id) for doc_id in doc_ids[:2])

            assert _run(newer_id, document_ids=doc_ids[:2]) == set(doc_ids[:2])
            assert not any(_is_stale(db_session, doc_id) for doc_id in doc_ids[:2])
        finally:
            redis_client.srem(taskset_key, newer_id)
        with get_session_with_current_tenant() as session:
            mark_document_ids_for_sync(session, doc_ids[:2])
            session.commit()

    # A task that no taskset tracks runs.
    assert _run(str(uuid4()), document_ids=doc_ids[2:]) == set(doc_ids[2:])


class _Killed(BaseException):
    """No handler of the task runs, as when its process is killed."""


def _run_check() -> None:
    """The check that the beat starts, without the tasks that it sends."""
    check = sync_tasks.check_for_vespa_sync_task
    with (
        patch.object(check.app, "send_task"),
        patch.object(sync_tasks, "try_generate_stale_document_sync_tasks"),
    ):
        check.apply(kwargs={"tenant_id": TENANT_ID})


@pytest.mark.parametrize("record_lost_by", [None, "pause", "redis restart"])
def test_a_killed_sync_that_wrote_last_is_repaired(
    db_session: Session, doc_ids: list[str], record_lost_by: str | None
) -> None:
    """The killed sync wrote an older state after a newer sync stamped the
    document. No taskset or message of it is left. The check marks its documents
    one time, when the task no longer shows that it runs. A task that still lives
    writes its record again after a pause longer than its lease, when the check
    removed the record, and after a restart of Redis."""
    doc_id = doc_ids[0]
    redis_client = get_redis_client(tenant_id=TENANT_ID)
    index = _StubIndex()
    task_id = str(uuid4())
    task = MagicMock(max_retries=3)
    task.request.id, task.request.retries = task_id, 0
    renew_interval_s = 0.5 if record_lost_by else 20

    def _lose_the_record() -> None:
        lost_keys = [redis_metadata_sync._running_task_key(task_id)]
        if record_lost_by == "redis restart":
            lost_keys += [
                redis_metadata_sync._STARTED_TASKS_KEY,
                redis_metadata_sync._started_task_documents_key(task_id),
            ]
        redis_client.delete(*lost_keys)
        _run_check()
        deadline = time.monotonic() + 10
        while not redis_client.exists(redis_metadata_sync._running_task_key(task_id)):
            assert time.monotonic() < deadline
            threading.Event().wait(0.05)
        # The lease is the first write of a renewal. Wait for a full one.
        threading.Event().wait(2 * renew_interval_s)

    def _change_and_sync_again() -> None:
        if record_lost_by:
            _lose_the_record()
        with get_session_with_current_tenant() as session:
            session.execute(
                update(DbDocument)
                .where(DbDocument.id == doc_id)
                .values(boost=9, last_modified=later_last_modified())
            )
            session.commit()
        sync_tasks.document_index_metadata_sync_task.apply(
            kwargs={"document_ids": [doc_id], "tenant_id": TENANT_ID}
        )

    def _kill() -> None:
        raise _Killed

    index.before_write = [_change_and_sync_again, lambda: None]
    index.after_write = [_kill, lambda: None]
    with (
        patch.object(sync_tasks, "get_default_document_index", return_value=index),
        patch.object(
            redis_metadata_sync, "_RUNNING_TASK_RENEW_INTERVAL_S", renew_interval_s
        ),
    ):
        with pytest.raises(_Killed):
            sync_tasks._run_metadata_sync(task, [doc_id], TENANT_ID)
        assert index.boosts[doc_id] == 5
        assert not _is_stale(db_session, doc_id)

        # It still shows that it runs.
        _run_check()
        assert not _is_stale(db_session, doc_id)

        redis_client.delete(redis_metadata_sync._running_task_key(task_id))
        _run_check()
        assert _is_stale(db_session, doc_id)

        assert sync_tasks._sync_documents_metadata([doc_id]) == []
        assert index.boosts[doc_id] == 9
        _run_check()
        assert not _is_stale(db_session, doc_id)


def _record_killed_task(document_ids: list[str]) -> str:
    task_id = str(uuid4())
    redis_client = get_redis_client(tenant_id=TENANT_ID)
    with redis_metadata_sync.metadata_sync_task_running(
        redis_client, task_id, document_ids
    ):
        pass
    redis_client.delete(redis_metadata_sync._running_task_key(task_id))
    return task_id


def test_the_repair_keeps_the_lock_of_the_check(doc_ids: list[str]) -> None:
    """Many killed tasks with a locked document can take longer than the lock lasts.
    A check that lost its lock stops, and the next one goes on."""
    redis_client = get_redis_client(tenant_id=TENANT_ID)
    task_ids = {_record_killed_task([doc_id]) for doc_id in doc_ids[:2]}
    lock = MagicMock()
    lock.reacquire.side_effect = [None, LockNotOwnedError("lost")]

    with pytest.raises(LockNotOwnedError):
        sync_tasks._mark_documents_of_killed_tasks(redis_client, lock)
    assert (
        len(task_ids & dict(iterate_killed_metadata_sync_tasks(redis_client)).keys())
        == 1
    )

    _run_check()
    assert not task_ids & dict(iterate_killed_metadata_sync_tasks(redis_client)).keys()


def test_a_kill_while_the_record_is_removed_leaves_no_key(doc_ids: list[str]) -> None:
    redis_client = get_redis_client(tenant_id=TENANT_ID)
    task_id = _record_killed_task(doc_ids)
    client = MagicMock(wraps=redis_client)
    calls: list[Callable[..., int]] = []

    def _kill_at_the_second(remove: Callable[..., int]) -> Callable[..., int]:
        def _call(*args: Any) -> int:
            calls.append(remove)
            if len(calls) == 2:
                raise _Killed
            return remove(*args)

        return _call

    client.delete.side_effect = _kill_at_the_second(redis_client.delete)
    client.srem.side_effect = _kill_at_the_second(redis_client.srem)
    with pytest.raises(_Killed):
        redis_metadata_sync.forget_metadata_sync_task(client, task_id)

    _run_check()
    assert not redis_client.exists(
        redis_metadata_sync._started_task_documents_key(task_id)
    )
    assert task_id not in dict(iterate_killed_metadata_sync_tasks(redis_client))


@pytest.mark.parametrize("index_works", [True, False])
def test_a_sync_that_ends_leaves_no_record(
    doc_ids: list[str], index_works: bool
) -> None:
    index = MagicMock()
    if not index_works:
        index.update.side_effect = ConnectionError("no index")
    task_id = str(uuid4())
    with patch.object(sync_tasks, "get_default_document_index", return_value=index):
        result = sync_tasks.document_index_metadata_sync_task.apply(
            kwargs={"document_ids": doc_ids, "tenant_id": TENANT_ID}, task_id=task_id
        )
    assert result.successful() is index_works
    redis_client = get_redis_client(tenant_id=TENANT_ID)
    redis_client.delete(redis_metadata_sync._running_task_key(task_id))
    assert task_id not in dict(iterate_killed_metadata_sync_tasks(redis_client))


def test_a_locked_document_does_not_stop_the_other_syncs(
    db_session: Session, doc_ids: list[str], document_set: RedisDocumentSet
) -> None:
    """The check cannot mark the document of the first set. It still sends the
    second set, and sends the first one at the next check."""
    free_id = f"{doc_ids[0]}-free"
    free_pair = make_cc_pair(db_session)
    free_set = DocumentSet(name=f"batch-sync-{uuid4().hex[:8]}", is_up_to_date=False)
    db_session.add_all(
        [free_set, DbDocument(id=free_id, semantic_id=free_id, chunk_count=1)]
    )
    db_session.flush()
    db_session.add(
        DocumentSet__ConnectorCredentialPair(
            document_set_id=free_set.id, connector_credential_pair_id=free_pair.id
        )
    )
    db_session.commit()
    upsert_document_by_connector_credential_pair(
        db_session, free_pair.connector_id, free_pair.credential_id, [free_id]
    )
    free_redis_set = RedisDocumentSet(TENANT_ID, free_set.id)
    assert int(document_set._id) < free_set.id
    check = sync_tasks.check_for_vespa_sync_task

    try:
        with (
            patch.object(check.app, "send_task"),
            patch.object(sync_tasks, "try_generate_stale_document_sync_tasks"),
            patch.object(document_db, "_SYNC_MARK_LOCK_TIMEOUT", "200ms"),
        ):
            with get_session_with_current_tenant() as holder:
                # A check that waits without a limit then goes on, and fails the test.
                holder.execute(
                    text("SET LOCAL idle_in_transaction_session_timeout = '10s'")
                )
                _mark_documents(holder, doc_ids[1])
                check.apply(kwargs={"tenant_id": TENANT_ID})
                assert free_redis_set.fenced
                assert not document_set.fenced
                holder.rollback()

            check.apply(kwargs={"tenant_id": TENANT_ID})
            assert document_set.fenced
    finally:
        free_redis_set.reset()
        db_session.rollback()
        db_session.query(SyncRecord).filter(
            SyncRecord.entity_id == free_set.id,
            SyncRecord.sync_type == SyncType.DOCUMENT_SET,
        ).delete(synchronize_session=False)
        db_session.query(DocumentSet__ConnectorCredentialPair).filter(
            DocumentSet__ConnectorCredentialPair.document_set_id == free_set.id
        ).delete(synchronize_session=False)
        db_session.query(DocumentSet).filter(DocumentSet.id == free_set.id).delete(
            synchronize_session=False
        )
        db_session.commit()
        cleanup_cc_pair(db_session, free_pair)


def test_a_task_that_cannot_show_that_it_runs_is_retried(
    db_session: Session, doc_ids: list[str]
) -> None:
    task = MagicMock(max_retries=3)
    task.request.retries = 0
    task.retry.side_effect = Retry()
    redis_client = MagicMock()
    redis_client.set.side_effect = ConnectionError("no redis")
    before = _rows(db_session, doc_ids)[doc_ids[0]].last_modified
    with (
        patch.object(sync_tasks, "get_redis_client", return_value=redis_client),
        pytest.raises(Retry),
    ):
        sync_tasks._run_metadata_sync(task, doc_ids, TENANT_ID)
    task.retry.assert_called_once()
    after = _rows(db_session, doc_ids)[doc_ids[0]].last_modified
    assert before and after and after > before


def test_the_memory_estimate_counts_the_groups_of_each_connector(
    db_session: Session, pair: ConnectorCredentialPair, doc_ids: list[str]
) -> None:
    db_session.execute(
        update(DbDocument)
        .where(DbDocument.id == doc_ids[0])
        .values(external_user_emails=["a@example.com", "b@example.com"])
    )
    groups = [
        UserGroup(name=f"batch-sync-{uuid4().hex[:8]}", is_up_to_date=True)
        for _ in range(3)
    ]
    db_session.add_all(groups)
    db_session.flush()
    db_session.add_all(
        UserGroup__ConnectorCredentialPair(
            user_group_id=group.id,
            cc_pair_id=pair.id,
            is_current=True,
            role=ConnectorManageRole.EDITOR,
        )
        for group in groups
    )
    db_session.flush()
    try:
        assert get_metadata_entry_counts(
            db_session, [*doc_ids, "no-such-document"]
        ) == {
            doc_ids[0]: CHUNKS_PER_DOC + 3 + 2,
            **dict.fromkeys(doc_ids[1:], CHUNKS_PER_DOC + 3),
        }
    finally:
        db_session.rollback()


def test_large_documents_are_read_in_parts_of_bounded_memory(
    db_session: Session, doc_ids: list[str], opensearch_index: OpenSearchDocumentIndex
) -> None:
    large_id = doc_ids[1]
    db_session.execute(
        update(DbDocument)
        .where(DbDocument.id == large_id)
        .values(external_user_emails=[f"u{i}@example.com" for i in range(1000)])
    )
    db_session.commit()
    parts: list[set[str]] = []
    real_sync_part = sync_tasks._sync_part

    def _sync_part(document_ids: list[str]) -> list[str]:
        parts.append(set(document_ids))
        return real_sync_part(document_ids)

    limit = 1000 * sync_tasks._METADATA_ENTRY_BYTES
    with (
        patch.object(sync_tasks, "METADATA_SYNC_MAX_BYTES", limit),
        patch.object(sync_tasks, "_sync_part", side_effect=_sync_part),
    ):
        result = _sync(opensearch_index, doc_ids)

    assert result.successful(), result.traceback
    assert {large_id} in parts
    assert set().union(*parts) == set(doc_ids)
    assert all(
        row.last_synced == row.last_modified
        for row in _rows(db_session, doc_ids).values()
    )


def test_a_message_of_the_previous_release_still_syncs(
    db_session: Session, doc_ids: list[str], opensearch_index: OpenSearchDocumentIndex
) -> None:
    document_index = OpenSearchIndexPair(primary=opensearch_index, secondary=None)
    with patch.object(
        sync_tasks, "get_default_document_index", return_value=document_index
    ):
        result = sync_tasks.document_index_metadata_sync_task.apply(
            kwargs={"document_id": doc_ids[0], "tenant_id": TENANT_ID}
        )
    assert result.successful(), result.traceback
    row = _rows(db_session, doc_ids)[doc_ids[0]]
    assert row.last_synced == row.last_modified
