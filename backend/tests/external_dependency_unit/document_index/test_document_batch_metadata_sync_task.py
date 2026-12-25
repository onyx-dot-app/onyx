"""Guards the batched metadata sync against real Postgres, Redis and OpenSearch:
a batch costs one bulk request and a fixed number of SQL statements, each
document keeps its own watermark, and only the documents that fail are retried."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from celery.result import EagerResult
from sqlalchemy import event, update
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.vespa import tasks as sync_tasks
from onyx.configs.constants import (
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.document import upsert_document_by_connector_credential_pair
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.models import ConnectorCredentialPair, DocumentByConnectorCredentialPair
from onyx.db.models import Document as DbDocument
from onyx.document_index.interfaces import TenantState
from onyx.document_index.opensearch import client as client_module
from onyx.document_index.opensearch.client import OpenSearchIndexClient
from onyx.document_index.opensearch.opensearch_document_index import (
    OpenSearchDocumentIndex,
    OpenSearchIndexPair,
)
from onyx.document_index.opensearch.schema import get_opensearch_doc_chunk_id
from onyx.redis import redis_document_set, redis_metadata_sync
from onyx.redis.redis_document_set import RedisDocumentSet
from onyx.redis.redis_pool import get_redis_client
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.document_index.conftest import (
    make_chunk,
    make_indexing_metadata,
)
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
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


def test_a_batch_costs_one_bulk_and_a_fixed_number_of_statements(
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

    assert bulk.call_count == 2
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
    assert len(attempts[0]) == len(doc_ids) * CHUNKS_PER_DOC
    assert len(attempts) >= MAX_TRIES
    assert all(
        chunk_id.startswith(bad_id) for sent in attempts[1:] for chunk_id in sent
    )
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


def test_an_outage_stops_the_one_by_one_try_and_leaves_all_stale(
    db_session: Session, doc_ids: list[str], opensearch_index: OpenSearchDocumentIndex
) -> None:
    update_mock = MagicMock(side_effect=ConnectionError("no index"))
    with patch.object(opensearch_index, "update", update_mock):
        result = _sync(opensearch_index, doc_ids)

    assert result.failed()
    assert (
        update_mock.call_count
        == MAX_TRIES + sync_tasks.METADATA_SYNC_MAX_FAILURES_IN_ROW
    )
    assert all(row.last_synced is None for row in _rows(db_session, doc_ids).values())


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
    assert rows[changed_id].last_synced == MODIFIED_AT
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


def test_a_document_set_marks_its_documents_and_queues_batches(
    db_session: Session, doc_ids: list[str]
) -> None:
    """The documents are stale before their task exists: the set is marked synced
    even when a task fails."""
    db_session.execute(
        update(DbDocument)
        .where(DbDocument.id.in_(doc_ids))
        .values(last_synced=DbDocument.last_modified)
    )
    db_session.commit()
    stale_when_sent: list[bool] = []

    def _send_task(*_: Any, **options: Any) -> None:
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
    redis_client = get_redis_client(tenant_id=TENANT_ID)
    # No document set has this id.
    document_set = RedisDocumentSet(TENANT_ID, 2_000_000_000)
    try:
        with (
            patch.object(
                redis_document_set, "stream_document_ids", return_value=doc_ids
            ),
            patch.object(redis_metadata_sync, "DOCUMENT_METADATA_SYNC_BATCH_SIZE", 3),
        ):
            num_docs = document_set.generate_tasks(
                0, celery_app, db_session, redis_client, MagicMock(), TENANT_ID
            )
        calls = celery_app.send_task.call_args_list
        assert num_docs == len(doc_ids)
        assert [call.kwargs["kwargs"]["document_ids"] for call in calls] == [
            doc_ids[:3],
            doc_ids[3:],
        ]
        assert stale_when_sent == [True] * len(doc_ids)
        assert redis_client.scard(document_set.taskset_key) == len(calls)
        for call in calls:
            assert call.args == (OnyxCeleryTask.DOCUMENT_INDEX_METADATA_SYNC_TASK,)
            assert call.kwargs["queue"] == OnyxCeleryQueues.VESPA_METADATA_SYNC
            assert call.kwargs["priority"] == OnyxCeleryPriority.MEDIUM
            assert call.kwargs["expires"] is None
            assert call.kwargs["kwargs"]["tenant_id"] == TENANT_ID
    finally:
        document_set.reset()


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
    real_update = opensearch_index.update

    def _update(requests: Any, **kwargs: Any) -> None:
        parts.append({request.document_ids[0] for request in requests})
        real_update(requests, **kwargs)

    limit = 1000 * sync_tasks._METADATA_ENTRY_BYTES
    with (
        patch.object(sync_tasks, "METADATA_SYNC_MAX_BYTES", limit),
        patch.object(opensearch_index, "update", side_effect=_update),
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
