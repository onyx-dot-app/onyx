"""A batch stores its errors and counts as completed in one transaction (real Postgres
and Redis).

The check that ends a run and the failure threshold read the count and the errors. If the
count shows first, a run can end as succeeded with errors missing. If the errors show
first, the threshold compares them with too few documents. The pipeline is mocked.
"""

import contextlib
import contextvars
import threading
from collections import Counter
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import event, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing import tasks as docprocessing_tasks
from onyx.connectors.models import ConnectorFailure, Document, DocumentFailure
from onyx.db.engine.sql_engine import (
    get_session_with_current_tenant,
    get_sqlalchemy_engine,
)
from onyx.db.enums import IndexingStatus
from onyx.db.index_attempt import count_error_rows_for_index_attempt
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.db.models import ConnectorCredentialPair, IndexAttempt, IndexAttemptError
from onyx.db.search_settings import get_current_search_settings
from onyx.file_store.document_batch_storage import (
    FileStoreDocumentBatchStorage,
    get_document_batch_storage,
)
from onyx.indexing.indexing_pipeline import IndexingPipelineResult
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
    make_doc,
)

_BATCH_A = 0
_BATCH_B = 1
_TIMEOUT_S = 30

Pipeline = dict[int, IndexingPipelineResult]


def _result(failed_ids: list[str], total_docs: int) -> IndexingPipelineResult:
    return IndexingPipelineResult(
        new_docs=total_docs - len(failed_ids),
        total_docs=total_docs,
        total_chunks=total_docs - len(failed_ids),
        failures=[
            ConnectorFailure(
                failed_document=DocumentFailure(document_id=document_id),
                failure_message="embedding failed",
            )
            for document_id in failed_ids
        ],
    )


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


def _make_attempt(db_session: Session, cc_pair_id: int) -> int:
    """A running attempt with two stored batches."""
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair_id,
        search_settings_id=get_current_search_settings(db_session).id,
        from_beginning=False,
        status=IndexingStatus.IN_PROGRESS,
        celery_task_id="batch-errors-test",
        completed_batches=0,
        total_batches=2,
    )
    db_session.add(attempt)
    db_session.commit()
    storage = get_document_batch_storage(cc_pair_id, attempt.id, is_backfill=False)
    for batch_num in (_BATCH_A, _BATCH_B):
        storage.store_batch(batch_num, [make_doc(f"batch-errors-doc-{batch_num}")])
    return attempt.id


@pytest.fixture
def attempt_id(db_session: Session, cc_pair: ConnectorCredentialPair) -> int:
    return _make_attempt(db_session, cc_pair.id)


@pytest.fixture
def pipeline(
    tenant_context: None,  # noqa: ARG001
) -> Generator[Pipeline, None, None]:
    """The result of the indexing pipeline for each batch number."""
    results: Pipeline = {_BATCH_A: _result([], 1), _BATCH_B: _result([], 1)}

    def _index(*, document_batch: list[Document], **_: Any) -> IndexingPipelineResult:
        batch_num = int(document_batch[0].id.rsplit("-", 1)[1])
        return results[batch_num].model_copy(deep=True)

    with (
        patch("onyx.indexing.indexing_pipeline.run_indexing_pipeline", _index),
        patch("onyx.indexing.embedder.DefaultIndexingEmbedder", MagicMock()),
        patch("onyx.document_index.factory.get_default_document_index", MagicMock()),
        patch.object(docprocessing_tasks, "PERSISTENT_INDEXING", False),
    ):
        yield results


@contextlib.contextmanager
def _on_statement(
    when: str, matches: Callable[[str], bool], action: Callable[[], None]
) -> Generator[None, None, None]:
    """Run `action` before or after each matching SQL statement of any thread."""
    engine: Engine = get_sqlalchemy_engine()

    def _listener(_c: Any, _cur: Any, statement: str, *_: Any) -> None:
        if matches(statement):
            action()

    event.listen(engine, when, _listener)
    try:
        yield
    finally:
        event.remove(engine, when, _listener)


def _is_error_insert(statement: str) -> bool:
    return statement.startswith("INSERT INTO index_attempt_errors")


def _is_count_lock(statement: str) -> bool:
    return (
        "FROM index_attempt" in statement and "UPDATE" in statement.split("WHERE")[-1]
    )


def _run_batch(attempt_id: int, cc_pair_id: int, batch_num: int) -> None:
    docprocessing_tasks._docprocessing_task(
        attempt_id, cc_pair_id, get_current_tenant_id(), batch_num
    )


@contextlib.contextmanager
def _batch_paused_at(
    matches: Callable[[str], bool], attempt_id: int, cc_pair_id: int, batch_num: int
) -> Generator[None, None, None]:
    """Hold one batch in its own thread at a statement while the body runs. The batch
    ends after the body, and its error is raised here."""
    paused = threading.Event()
    go_on = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        thread_id = pool.submit(threading.get_ident).result()

        def _pause() -> None:
            if threading.get_ident() == thread_id and not paused.is_set():
                paused.set()
                assert go_on.wait(_TIMEOUT_S)

        with _on_statement("before_cursor_execute", matches, _pause):
            future = pool.submit(
                contextvars.copy_context().run,
                _run_batch,
                attempt_id,
                cc_pair_id,
                batch_num,
            )
            try:
                assert paused.wait(_TIMEOUT_S)
                yield
            finally:
                go_on.set()
            future.result(_TIMEOUT_S)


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


@pytest.mark.parametrize("paused_at", [_is_error_insert, _is_count_lock])
def test_a_run_does_not_end_without_the_errors_of_a_batch(
    paused_at: Callable[[str], bool],
    attempt_id: int,
    cc_pair: ConnectorCredentialPair,
    pipeline: Pipeline,
) -> None:
    pipeline[_BATCH_A] = _result(["failed-doc"], 1)
    with _batch_paused_at(paused_at, attempt_id, cc_pair.id, _BATCH_A):
        _run_batch(attempt_id, cc_pair.id, _BATCH_B)
        assert _check(attempt_id) == IndexingStatus.IN_PROGRESS

    assert _check(attempt_id) == IndexingStatus.COMPLETED_WITH_ERRORS


@pytest.mark.parametrize("paused_at", [_is_error_insert, _is_count_lock])
def test_the_threshold_compares_errors_and_documents_of_the_same_batches(
    paused_at: Callable[[str], bool],
    db_session: Session,
    attempt_id: int,
    cc_pair: ConnectorCredentialPair,
    pipeline: Pipeline,
) -> None:
    """1 of 100 and 11 of 200 are both under 10%. 11 of 100 stops the run."""
    pipeline[_BATCH_A] = _result(["a-0"], 100)
    pipeline[_BATCH_B] = _result([f"b-{i}" for i in range(10)], 100)

    with _batch_paused_at(paused_at, attempt_id, cc_pair.id, _BATCH_B):
        _run_batch(attempt_id, cc_pair.id, _BATCH_A)
        status = IndexingCoordination.get_coordination_status(db_session, attempt_id)
        assert (status.total_failures, status.total_docs) == (1, 100)
        db_session.rollback()

    status = IndexingCoordination.get_coordination_status(db_session, attempt_id)
    assert (status.total_failures, status.total_docs) == (11, 200)


@pytest.mark.parametrize("same_attempt", [True, False])
def test_batches_that_fail_the_same_documents_in_opposite_order(
    same_attempt: bool,
    db_session: Session,
    attempt_id: int,
    cc_pair: ConnectorCredentialPair,
    pipeline: Pipeline,
) -> None:
    """Each batch waits after its first document lock for the other to hold one too. If
    the batches locked in their own order, each would then wait for the other."""
    document_ids = ["shared-doc-1", "shared-doc-2", "shared-doc-3"]
    pipeline[_BATCH_A] = _result(document_ids, 100)
    pipeline[_BATCH_B] = _result(document_ids[::-1], 100)
    attempt_b = attempt_id if same_attempt else _make_attempt(db_session, cc_pair.id)
    cc_pair_id = cc_pair.id
    first_locks = threading.Barrier(2, timeout=2)
    waited = threading.local()

    def _wait_after_first_lock() -> None:
        if not hasattr(waited, "done"):
            waited.done = True
            with contextlib.suppress(threading.BrokenBarrierError):
                first_locks.wait()

    with (
        _on_statement(
            "after_cursor_execute",
            lambda statement: "pg_advisory_xact_lock" in statement,
            _wait_after_first_lock,
        ),
        ThreadPoolExecutor(2) as pool,
    ):
        futures = [
            pool.submit(contextvars.copy_context().run, _run_batch, run, cc_pair_id, n)
            for run, n in ((attempt_id, _BATCH_A), (attempt_b, _BATCH_B))
        ]
        for future in futures:
            future.result(_TIMEOUT_S)

    completed = {
        run: IndexingCoordination.get_completed_batches(db_session, run)
        for run in (attempt_id, attempt_b)
    }
    assert sum(completed.values()) == 2
    open_errors = Counter(
        db_session.scalars(
            select(IndexAttemptError.document_id).where(
                IndexAttemptError.connector_credential_pair_id == cc_pair_id,
                ~IndexAttemptError.is_resolved,
            )
        )
    )
    assert open_errors == dict.fromkeys(document_ids, 1)


def test_a_failed_count_rolls_back_the_errors_and_keeps_the_batch(
    db_session: Session,
    attempt_id: int,
    cc_pair: ConnectorCredentialPair,
    pipeline: Pipeline,
) -> None:
    """The next attempt sends a batch again while its file is in the storage."""
    pipeline[_BATCH_A] = _result(["failed-doc"], 1)

    def _fail() -> None:
        raise RuntimeError("database down")

    with (
        _on_statement("before_cursor_execute", _is_count_lock, _fail),
        pytest.raises(RuntimeError, match="database down"),
    ):
        _run_batch(attempt_id, cc_pair.id, _BATCH_A)

    assert count_error_rows_for_index_attempt(attempt_id, db_session) == 0
    assert IndexingCoordination.get_completed_batches(db_session, attempt_id) == 0
    storage = get_document_batch_storage(cc_pair.id, attempt_id, is_backfill=False)
    assert storage.get_batch(_BATCH_A)


def _fail_at_the_count() -> contextlib.AbstractContextManager[Any]:
    """Only the first count fails, so the recovery can count."""
    failed = threading.Event()

    def _fail_once() -> None:
        if not failed.is_set():
            failed.set()
            raise RuntimeError("database down")

    return _on_statement("before_cursor_execute", _is_count_lock, _fail_once)


def _fail_at_the_old_errors() -> contextlib.AbstractContextManager[Any]:
    return patch.object(
        docprocessing_tasks,
        "resolve_index_attempt_errors_for_documents",
        side_effect=RuntimeError("database down"),
    )


def _fail_at_the_batch_delete() -> contextlib.AbstractContextManager[Any]:
    return patch.object(
        FileStoreDocumentBatchStorage,
        "delete_batch_by_num",
        side_effect=OSError("store down"),
    )


@pytest.mark.parametrize(
    "failure, recorded_errors, batch_is_deleted",
    [
        (_fail_at_the_count, 1, False),
        (_fail_at_the_old_errors, 0, True),
        (_fail_at_the_batch_delete, 0, False),
    ],
)
def test_persistent_indexing_counts_a_batch_once(
    failure: Callable[[], contextlib.AbstractContextManager[Any]],
    recorded_errors: int,
    batch_is_deleted: bool,
    db_session: Session,
    attempt_id: int,
    cc_pair: ConnectorCredentialPair,
    pipeline: Pipeline,  # noqa: ARG001
) -> None:
    """An error before the commit of the count records the document as failed. After it,
    the document is indexed, so it is not a failure. The run waits for the other batch in
    both cases."""
    with patch.object(docprocessing_tasks, "PERSISTENT_INDEXING", True):
        with failure():
            _run_batch(attempt_id, cc_pair.id, _BATCH_A)

        assert IndexingCoordination.get_completed_batches(db_session, attempt_id) == 1
        assert (
            count_error_rows_for_index_attempt(attempt_id, db_session)
            == recorded_errors
        )
        storage = get_document_batch_storage(cc_pair.id, attempt_id, is_backfill=False)
        assert (storage.get_batch(_BATCH_A) is None) is batch_is_deleted
        db_session.rollback()
        assert _check(attempt_id) == IndexingStatus.IN_PROGRESS

        _run_batch(attempt_id, cc_pair.id, _BATCH_B)

    assert _check(attempt_id) == (
        IndexingStatus.COMPLETED_WITH_ERRORS
        if recorded_errors
        else IndexingStatus.SUCCESS
    )
