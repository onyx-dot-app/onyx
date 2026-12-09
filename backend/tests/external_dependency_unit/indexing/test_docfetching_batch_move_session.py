"""A resumed attempt moves the batches an earlier attempt left in the file
store. The move takes one file-store call per batch, so it can run for a long
time. Docfetching must not keep a connection idle in a transaction during the
move: the database or a proxy can drop such a connection, and the next
statement on it fails."""

import threading
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from onyx.background.indexing.run_docfetching import connector_document_extraction
from onyx.configs.constants import OnyxCeleryTask
from onyx.connectors.interfaces import CheckpointedConnector
from onyx.connectors.models import ConnectorCheckpoint
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IndexingStatus
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from onyx.file_store.document_batch_storage import (
    DocumentBatchStorage,
    get_document_batch_storage,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
    make_doc,
)

_RUN_DOCFETCHING = "onyx.background.indexing.run_docfetching"
_WINDOW_START = datetime.fromtimestamp(0, tz=timezone.utc)
_WINDOW_END = datetime(2026, 1, 2, tzinfo=timezone.utc)
_OLD_COMPLETED_BATCHES = 2
_OLD_BATCH_NUMS = [2, 3, 4]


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
        get_document_batch_storage(pair.id, 0, is_backfill=False).cleanup_all_batches()
        db_session.query(IndexAttempt).filter(
            IndexAttempt.connector_credential_pair_id == pair.id
        ).delete(synchronize_session="fetch")
        db_session.commit()
        cleanup_cc_pair(db_session, pair)


def _terminate_idle_in_transaction(pids: set[int]) -> int:
    """Drops the connections in `pids` that wait idle in a transaction, as a
    database or proxy timeout does. Returns how many it dropped."""
    with get_session_with_current_tenant() as session:
        terminated = session.scalar(
            text(
                "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                "WHERE pid = ANY(:pids) AND state = 'idle in transaction'"
            ),
            {"pids": list(pids)},
        )
    return terminated or 0


@patch(f"{_RUN_DOCFETCHING}.MemoryTracer")
@patch(f"{_RUN_DOCFETCHING}._get_connector_runner")
@patch(f"{_RUN_DOCFETCHING}.strip_null_characters", side_effect=lambda batch: batch)
@patch(f"{_RUN_DOCFETCHING}.get_last_successful_attempt_poll_range_end")
@patch(f"{_RUN_DOCFETCHING}.save_checkpoint")
@patch("onyx.background.indexing.checkpointing_utils.load_checkpoint")
@patch(f"{_RUN_DOCFETCHING}.get_redis_client")
@patch(f"{_RUN_DOCFETCHING}.ensure_source_node_exists")
@patch(f"{_RUN_DOCFETCHING}.get_source_node_id_from_cache")
@patch(f"{_RUN_DOCFETCHING}.resolve_parent_node_ids")
@patch(f"{_RUN_DOCFETCHING}.cache_hierarchy_nodes_batch")
def test_no_connection_idle_in_transaction_during_batch_move(
    mock_cache_hierarchy_nodes_batch: MagicMock,  # noqa: ARG001
    mock_resolve_parent_node_ids: MagicMock,
    mock_get_source_node_id_from_cache: MagicMock,
    mock_ensure_source_node_exists: MagicMock,
    mock_get_redis_client: MagicMock,
    mock_load_checkpoint: MagicMock,
    mock_save_checkpoint: MagicMock,  # noqa: ARG001
    mock_get_last_successful_attempt_poll_range_end: MagicMock,
    mock_strip_null_characters: MagicMock,  # noqa: ARG001
    mock_get_connector_runner: MagicMock,
    mock_memory_tracer_class: MagicMock,  # noqa: ARG001
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
) -> None:
    search_settings_id = get_current_search_settings(db_session).id
    failed = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=search_settings_id,
        from_beginning=False,
        status=IndexingStatus.FAILED,
        poll_range_start=_WINDOW_START,
        poll_range_end=_WINDOW_END,
        checkpoint_pointer=f"checkpoint_test_{uuid4().hex[:8]}.json",
        completed_batches=_OLD_COMPLETED_BATCHES,
        total_batches=None,
        time_created=_WINDOW_END,
    )
    db_session.add(failed)
    db_session.commit()
    old_storage = get_document_batch_storage(cc_pair.id, failed.id, is_backfill=False)
    for batch_num in _OLD_BATCH_NUMS:
        old_storage.store_batch(batch_num, [make_doc(f"batch-move-doc-{batch_num}")])
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=search_settings_id,
        from_beginning=False,
        status=IndexingStatus.IN_PROGRESS,
        celery_task_id=f"test_celery_task_{uuid4().hex[:8]}",
        time_created=_WINDOW_END + timedelta(seconds=5),
    )
    db_session.add(attempt)
    db_session.commit()
    attempt_id = attempt.id

    mock_get_redis_client.return_value = MagicMock()
    mock_ensure_source_node_exists.return_value = 1
    mock_get_source_node_id_from_cache.return_value = 1
    mock_resolve_parent_node_ids.return_value = {}
    mock_get_last_successful_attempt_poll_range_end.return_value = 0
    mock_load_checkpoint.return_value = ConnectorCheckpoint(has_more=True)
    connector_runner = MagicMock()
    connector_runner.connector = MagicMock(spec=CheckpointedConnector)
    connector_runner.connector.build_dummy_checkpoint.return_value = (
        ConnectorCheckpoint(has_more=True)
    )
    connector_runner.run.return_value = iter(
        [([], None, None, ConnectorCheckpoint(has_more=False))]
    )
    mock_get_connector_runner.return_value = connector_runner

    # The connections docfetching checks out, by backend pid.
    test_thread = threading.current_thread()
    docfetching_pids: set[int] = set()

    def record_pid(
        dbapi_connection: Any, _connection_record: Any, _connection_proxy: Any
    ) -> None:
        if threading.current_thread() is not test_thread:
            return
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("SELECT pg_backend_pid()")
            docfetching_pids.add(cursor.fetchone()[0])
        finally:
            cursor.close()

    dropped_during_move: list[int] = []
    storage_cls = type(old_storage)
    move = storage_cls.update_old_batches_to_new_index_attempt

    def drop_idle_connections_then_move(
        storage: DocumentBatchStorage, batch_names: list[str]
    ) -> list[str]:
        dropped_during_move.append(_terminate_idle_in_transaction(docfetching_pids))
        return move(storage, batch_names)

    app = MagicMock()
    engine = db_session.get_bind()
    event.listen(engine, "checkout", record_pid)
    try:
        with patch.object(
            storage_cls,
            "update_old_batches_to_new_index_attempt",
            autospec=True,
            side_effect=drop_idle_connections_then_move,
        ):
            connector_document_extraction(
                app=app,
                index_attempt_id=attempt_id,
                cc_pair_id=cc_pair.id,
                search_settings_id=search_settings_id,
                tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
                callback=None,
            )
    finally:
        event.remove(engine, "checkout", record_pid)

    assert dropped_during_move == [0]
    reissued = sorted(
        call.kwargs["kwargs"]["batch_num"]
        for call in app.send_task.call_args_list
        if call.args[0] == OnyxCeleryTask.DOCPROCESSING_TASK
    )
    assert reissued == _OLD_BATCH_NUMS
    assert (
        IndexingCoordination.get_completed_batches(db_session, attempt_id)
        == _OLD_COMPLETED_BATCHES
    )
