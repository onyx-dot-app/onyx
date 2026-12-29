"""A batch stores its errors before it counts as completed (real Postgres and Redis).

The check that ends a run reads the count of completed batches and the count of errors.
If a batch counts first, the check can end the run as succeeded while the errors of that
batch are not stored yet. The pipeline itself is mocked.
"""

import contextvars
import threading
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing import tasks as docprocessing_tasks
from onyx.connectors.models import ConnectorFailure, Document, DocumentFailure
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IndexingStatus
from onyx.db.index_attempt import (
    count_error_rows_for_index_attempt,
    create_index_attempt_error,
)
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.db.models import ConnectorCredentialPair, IndexAttempt, IndexAttemptError
from onyx.db.search_settings import get_current_search_settings
from onyx.file_store.document_batch_storage import get_document_batch_storage
from onyx.indexing.indexing_pipeline import IndexingPipelineResult
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
    make_doc,
)

_FAILING_BATCH = 0
_CLEAN_BATCH = 1
_TIMEOUT_S = 30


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
        db_session.query(IndexAttemptError).filter(
            IndexAttemptError.connector_credential_pair_id == pair.id
        ).delete(synchronize_session="fetch")
        db_session.commit()
        cleanup_cc_pair_and_attempts(db_session, pair)


@pytest.fixture
def attempt_id(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> Generator[int, None, None]:
    """A running attempt with two stored batches of one document each. The document
    of the first batch fails."""
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        from_beginning=False,
        status=IndexingStatus.IN_PROGRESS,
        celery_task_id="batch-errors-test",
        completed_batches=0,
        total_batches=2,
    )
    db_session.add(attempt)
    db_session.commit()
    storage = get_document_batch_storage(cc_pair.id, attempt.id, is_backfill=False)
    for batch_num in (_FAILING_BATCH, _CLEAN_BATCH):
        storage.store_batch(batch_num, [make_doc(f"batch-errors-doc-{batch_num}")])

    def _index(*, document_batch: list[Document], **_: Any) -> IndexingPipelineResult:
        failed = [d for d in document_batch if d.id.endswith(f"-{_FAILING_BATCH}")]
        return IndexingPipelineResult(
            new_docs=len(document_batch) - len(failed),
            total_docs=len(document_batch),
            total_chunks=len(document_batch) - len(failed),
            failures=[
                ConnectorFailure(
                    failed_document=DocumentFailure(document_id=d.id),
                    failure_message="embedding failed",
                )
                for d in failed
            ],
        )

    with (
        patch("onyx.indexing.indexing_pipeline.run_indexing_pipeline", _index),
        patch("onyx.indexing.embedder.DefaultIndexingEmbedder", MagicMock()),
        patch("onyx.document_index.factory.get_default_document_index", MagicMock()),
    ):
        yield attempt.id


def _run_batch(attempt_id: int, cc_pair_id: int, batch_num: int) -> None:
    docprocessing_tasks._docprocessing_task(
        attempt_id, cc_pair_id, get_current_tenant_id(), batch_num
    )


def _check(attempt_id: int) -> IndexingStatus:
    """What check_for_indexing does for one active attempt."""
    with get_session_with_current_tenant() as db_session:
        attempt = db_session.get(IndexAttempt, attempt_id)
        assert attempt is not None
        docprocessing_tasks.monitor_indexing_attempt_progress(
            attempt, get_current_tenant_id(), db_session
        )
    with get_session_with_current_tenant() as db_session:
        attempt = db_session.get(IndexAttempt, attempt_id)
        assert attempt is not None
        return attempt.status


def test_a_run_does_not_end_while_a_batch_stores_its_errors(
    attempt_id: int, cc_pair: ConnectorCredentialPair
) -> None:
    storing_errors = threading.Event()
    go_on = threading.Event()
    thread_errors: list[BaseException] = []
    cc_pair_id = cc_pair.id

    def _paused_create_error(*args: Any, **kwargs: Any) -> int:
        storing_errors.set()
        assert go_on.wait(_TIMEOUT_S)
        return create_index_attempt_error(*args, **kwargs)

    def _failing_batch() -> None:
        try:
            _run_batch(attempt_id, cc_pair_id, _FAILING_BATCH)
        except BaseException as e:
            thread_errors.append(e)

    with patch.object(
        docprocessing_tasks, "create_index_attempt_error", _paused_create_error
    ):
        thread = threading.Thread(
            target=contextvars.copy_context().run, args=(_failing_batch,)
        )
        thread.start()
        try:
            assert storing_errors.wait(_TIMEOUT_S), thread_errors
            _run_batch(attempt_id, cc_pair_id, _CLEAN_BATCH)
            assert _check(attempt_id) == IndexingStatus.IN_PROGRESS
        finally:
            go_on.set()
            thread.join(_TIMEOUT_S)

    assert not thread_errors
    assert _check(attempt_id) == IndexingStatus.COMPLETED_WITH_ERRORS


def test_a_stop_before_the_count_keeps_the_errors_and_the_batch(
    db_session: Session, attempt_id: int, cc_pair: ConnectorCredentialPair
) -> None:
    """The next attempt sends a batch again while its file is in the storage."""
    with (
        patch.object(
            IndexingCoordination,
            "update_batch_completion_and_docs",
            side_effect=RuntimeError("worker stopped"),
        ),
        pytest.raises(RuntimeError, match="worker stopped"),
    ):
        _run_batch(attempt_id, cc_pair.id, _FAILING_BATCH)

    assert count_error_rows_for_index_attempt(attempt_id, db_session) == 1
    assert IndexingCoordination.get_completed_batches(db_session, attempt_id) == 0
    storage = get_document_batch_storage(cc_pair.id, attempt_id, is_backfill=False)
    assert storage.get_batch(_FAILING_BATCH)
