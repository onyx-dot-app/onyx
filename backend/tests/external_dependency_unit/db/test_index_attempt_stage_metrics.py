"""External dependency unit tests for stage-metric write helpers.

Validates the upsert + Chan-combination logic against real Postgres:

- ``record_single_event`` produces the right aggregate for a fresh row and
  for repeated events on the same ``(attempt, stage)`` key.
- The upsert correctly preserves ``time_first_event`` across updates while
  refreshing ``time_last_event``.
- ``record_stage_aggregate`` with pre-aggregated buffers (Chan parallel
  combination) produces a numerically identical M2 to streaming the same
  samples one at a time. This is the test that protects the SQL formula
  from regressions.
- Concurrent ``record_single_event`` writers do not lose updates and do
  not raise — Postgres ``INSERT ... ON CONFLICT DO UPDATE`` handles row
  contention correctly.
- ``StageEventBuffer.flush`` produces a single DB write with the correct
  aggregated values.
- ``buffer_stage_events`` gives the same rows as separate writes, in one
  statement, also for a failed batch and for batches that run together.
- Records with ``event_count <= 0`` are no-ops.
"""

import math
import statistics
import time
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing.tasks import _docprocessing_task
from onyx.connectors.models import IndexAttemptMetadata
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.enums import IndexingStatus
from onyx.db.index_attempt_metrics import (
    StageEventBuffer,
    buffer_stage_events,
    flush_stage_events,
    get_stage_metrics_for_attempt,
    record_single_event,
    record_stage_aggregate,
    safe_record_single_event,
    time_stage,
)
from onyx.db.index_attempt_metrics_models import IndexAttemptStage
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.db.models import (
    ConnectorCredentialPair,
    IndexAttempt,
    IndexAttemptStageMetric,
)
from onyx.db.search_settings import get_current_search_settings
from onyx.file_store.document_batch_storage import get_document_batch_storage
from onyx.indexing.adapters.document_indexing_adapter import (
    DocumentIndexingBatchAdapter,
)
from onyx.indexing.indexing_pipeline import IndexingPipelineResult
from onyx.server.documents.models import (
    IndexAttemptStageMetricSnapshot,
    synthesize_unaccounted,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
    make_doc,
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
        # IndexAttempt has no ON DELETE CASCADE from cc_pair, but
        # IndexAttemptStageMetric does cascade from IndexAttempt — so
        # deleting the attempt cleans up its metric rows automatically.
        cleanup_cc_pair_and_attempts(db_session, pair)


@pytest.fixture
def index_attempt(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
) -> IndexAttempt:
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=None,
        from_beginning=False,
        status=IndexingStatus.NOT_STARTED,
    )
    db_session.add(attempt)
    db_session.commit()
    db_session.refresh(attempt)
    return attempt


def _get_metric(
    db_session: Session,
    attempt_id: int,
    stage: IndexAttemptStage,
) -> IndexAttemptStageMetric | None:
    db_session.expire_all()
    return db_session.execute(
        select(IndexAttemptStageMetric)
        .where(IndexAttemptStageMetric.index_attempt_id == attempt_id)
        .where(IndexAttemptStageMetric.stage == stage)
    ).scalar_one_or_none()


class TestRecordSingleEvent:
    def test_first_event_creates_row(
        self,
        db_session: Session,
        index_attempt: IndexAttempt,
    ) -> None:
        record_single_event(
            db_session,
            index_attempt_id=index_attempt.id,
            stage=IndexAttemptStage.CHUNKING,
            duration_ms=42,
        )

        row = _get_metric(db_session, index_attempt.id, IndexAttemptStage.CHUNKING)
        assert row is not None
        assert row.event_count == 1
        assert row.total_duration_ms == 42
        assert row.m2_duration_ms == pytest.approx(0.0)
        assert row.min_duration_ms == 42
        assert row.max_duration_ms == 42
        assert row.time_first_event is not None
        assert row.time_last_event is not None
        assert row.time_first_event == row.time_last_event

    def test_streamed_samples_match_welford(
        self,
        db_session: Session,
        index_attempt: IndexAttempt,
    ) -> None:
        """Feeding samples one at a time should yield the same M2 as
        ``statistics.variance(samples) * (n - 1)``."""
        samples = [10, 20, 30, 40, 50]
        for s in samples:
            record_single_event(
                db_session,
                index_attempt_id=index_attempt.id,
                stage=IndexAttemptStage.EMBEDDING,
                duration_ms=s,
            )

        row = _get_metric(db_session, index_attempt.id, IndexAttemptStage.EMBEDDING)
        assert row is not None
        assert row.event_count == len(samples)
        assert row.total_duration_ms == sum(samples)
        assert row.min_duration_ms == min(samples)
        assert row.max_duration_ms == max(samples)

        expected_m2 = statistics.variance(samples) * (len(samples) - 1)
        assert math.isclose(row.m2_duration_ms, expected_m2, rel_tol=1e-9)

    def test_time_first_event_preserved_across_updates(
        self,
        db_session: Session,
        index_attempt: IndexAttempt,
    ) -> None:
        """``time_first_event`` is set on insert and never moves; only
        ``time_last_event`` advances on subsequent upserts."""
        record_single_event(
            db_session,
            index_attempt_id=index_attempt.id,
            stage=IndexAttemptStage.VECTOR_DB_WRITE,
            duration_ms=10,
        )
        first_row = _get_metric(
            db_session, index_attempt.id, IndexAttemptStage.VECTOR_DB_WRITE
        )
        assert first_row is not None
        first_seen = first_row.time_first_event
        first_last = first_row.time_last_event
        assert first_seen is not None
        assert first_last is not None

        # A small wallclock delay between events keeps the timestamps
        # distinct without slowing the test meaningfully.
        import time as _time

        _time.sleep(0.01)

        record_single_event(
            db_session,
            index_attempt_id=index_attempt.id,
            stage=IndexAttemptStage.VECTOR_DB_WRITE,
            duration_ms=20,
        )
        second_row = _get_metric(
            db_session, index_attempt.id, IndexAttemptStage.VECTOR_DB_WRITE
        )
        assert second_row is not None
        assert second_row.time_first_event == first_seen
        assert second_row.time_last_event is not None
        assert second_row.time_last_event > first_last


class TestChanCombination:
    """The Chan parallel-combination formula encoded in the upsert SQL must
    yield the same M2 whether samples are fed one at a time or as multiple
    pre-aggregated buffers."""

    def test_chunked_aggregates_match_streamed(
        self,
        db_session: Session,
        index_attempt: IndexAttempt,
    ) -> None:
        samples = [10, 20, 30, 40, 50]
        chunk_a = samples[:2]
        chunk_b = samples[2:]

        for chunk in (chunk_a, chunk_b):
            record_stage_aggregate(
                db_session,
                index_attempt_id=index_attempt.id,
                stage=IndexAttemptStage.CONTEXTUAL_RAG,
                event_count=len(chunk),
                total_duration_ms=sum(chunk),
                m2_duration_ms=(
                    statistics.variance(chunk) * (len(chunk) - 1)
                    if len(chunk) > 1
                    else 0.0
                ),
                min_duration_ms=min(chunk),
                max_duration_ms=max(chunk),
            )

        row = _get_metric(
            db_session, index_attempt.id, IndexAttemptStage.CONTEXTUAL_RAG
        )
        assert row is not None
        assert row.event_count == len(samples)
        assert row.total_duration_ms == sum(samples)
        assert row.min_duration_ms == min(samples)
        assert row.max_duration_ms == max(samples)

        expected_m2 = statistics.variance(samples) * (len(samples) - 1)
        assert math.isclose(row.m2_duration_ms, expected_m2, rel_tol=1e-9)


class TestNoOpInputs:
    def test_zero_event_count_is_noop(
        self,
        db_session: Session,
        index_attempt: IndexAttempt,
    ) -> None:
        record_stage_aggregate(
            db_session,
            index_attempt_id=index_attempt.id,
            stage=IndexAttemptStage.IMAGE_PROCESSING,
            event_count=0,
            total_duration_ms=0,
            m2_duration_ms=0.0,
            min_duration_ms=0,
            max_duration_ms=0,
        )
        row = _get_metric(
            db_session, index_attempt.id, IndexAttemptStage.IMAGE_PROCESSING
        )
        assert row is None

    def test_negative_event_count_is_noop(
        self,
        db_session: Session,
        index_attempt: IndexAttempt,
    ) -> None:
        record_stage_aggregate(
            db_session,
            index_attempt_id=index_attempt.id,
            stage=IndexAttemptStage.IMAGE_PROCESSING,
            event_count=-1,
            total_duration_ms=10,
            m2_duration_ms=0.0,
            min_duration_ms=10,
            max_duration_ms=10,
        )
        row = _get_metric(
            db_session, index_attempt.id, IndexAttemptStage.IMAGE_PROCESSING
        )
        assert row is None


class TestStageEventBuffer:
    def test_flush_writes_single_aggregate(
        self,
        db_session: Session,
        index_attempt: IndexAttempt,
        tenant_context: None,  # noqa: ARG002 — buffer.flush() needs the tenant context
    ) -> None:
        samples = [5, 15, 25, 35, 45]
        buf = StageEventBuffer(
            stage=IndexAttemptStage.EMBEDDING,
            index_attempt_id=index_attempt.id,
        )
        for s in samples:
            buf.record(s)
        assert buf.count == len(samples)

        buf.flush()
        assert buf.count == 0

        row = _get_metric(db_session, index_attempt.id, IndexAttemptStage.EMBEDDING)
        assert row is not None
        assert row.event_count == len(samples)
        assert row.total_duration_ms == sum(samples)
        assert row.min_duration_ms == min(samples)
        assert row.max_duration_ms == max(samples)

        expected_m2 = statistics.variance(samples) * (len(samples) - 1)
        assert math.isclose(row.m2_duration_ms, expected_m2, rel_tol=1e-9)

    def test_empty_flush_is_noop(
        self,
        db_session: Session,
        index_attempt: IndexAttempt,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        buf = StageEventBuffer(
            stage=IndexAttemptStage.CHUNKING,
            index_attempt_id=index_attempt.id,
        )
        buf.flush()
        assert (
            _get_metric(db_session, index_attempt.id, IndexAttemptStage.CHUNKING)
            is None
        )


class TestConcurrentUpserts:
    def test_concurrent_record_single_event_no_lost_updates(
        self,
        db_session: Session,
        index_attempt: IndexAttempt,
        tenant_context: None,  # noqa: ARG002 — child threads need the tenant context
    ) -> None:
        """N threads each record one event for the same (attempt, stage).
        The final row must have event_count == N and total == N * duration.
        """
        n_workers = 16
        per_event_ms = 7

        def worker() -> None:
            with get_session_with_current_tenant() as session:
                record_single_event(
                    session,
                    index_attempt_id=index_attempt.id,
                    stage=IndexAttemptStage.CHUNKING,
                    duration_ms=per_event_ms,
                )

        with ThreadPoolExecutor(max_workers=n_workers) as ex:
            futures = [ex.submit(worker) for _ in range(n_workers)]
            for f in as_completed(futures):
                # Re-raise any worker exception so a failed upsert surfaces.
                f.result()

        row = _get_metric(db_session, index_attempt.id, IndexAttemptStage.CHUNKING)
        assert row is not None
        assert row.event_count == n_workers
        assert row.total_duration_ms == n_workers * per_event_ms
        assert row.min_duration_ms == per_event_ms
        assert row.max_duration_ms == per_event_ms
        # All samples are equal, so variance and therefore M2 must be 0.
        assert math.isclose(row.m2_duration_ms, 0.0, abs_tol=1e-9)


_BatchEvents = list[tuple[IndexAttemptStage, int]]

_BATCH_EVENTS: _BatchEvents = [
    (IndexAttemptStage.QUEUE_WAIT, 900),
    (IndexAttemptStage.CHUNKING, 12),
    (IndexAttemptStage.EMBEDDING, 340),
    (IndexAttemptStage.CHUNKING, 31),
    (IndexAttemptStage.VECTOR_DB_WRITE, 77),
    (IndexAttemptStage.BATCH_TOTAL, -5),
]


@pytest.fixture
def metric_writes() -> Generator[list[str], None, None]:
    """The statements that write stage metrics."""
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if statement.startswith("INSERT INTO index_attempt_stage_metric"):
            statements.append(statement)

    engine = SqlEngine.get_engine()
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _numbers(
    db_session: Session, attempt_id: int
) -> dict[IndexAttemptStage, tuple[int, int, float, int | None, int | None]]:
    db_session.expire_all()
    return {
        row.stage: (
            row.event_count,
            row.total_duration_ms,
            round(row.m2_duration_ms, 6),
            row.min_duration_ms,
            row.max_duration_ms,
        )
        for row in get_stage_metrics_for_attempt(db_session, attempt_id)
    }


@pytest.mark.usefixtures("tenant_context")
class TestBufferStageEvents:
    def test_one_write_gives_the_rows_of_separate_writes(
        self,
        db_session: Session,
        cc_pair: ConnectorCredentialPair,
        metric_writes: list[str],
    ) -> None:
        attempts = [
            IndexAttempt(
                connector_credential_pair_id=cc_pair.id,
                search_settings_id=None,
                from_beginning=False,
                status=IndexingStatus.NOT_STARTED,
            )
            for _ in range(2)
        ]
        db_session.add_all(attempts)
        db_session.commit()
        separate, buffered = (attempt.id for attempt in attempts)

        for _batch in range(3):
            for stage, duration_ms in _BATCH_EVENTS:
                safe_record_single_event(stage, separate, duration_ms)
        assert len(metric_writes) == 3 * len(_BATCH_EVENTS)
        metric_writes.clear()

        for _batch in range(3):
            with buffer_stage_events():
                for stage, duration_ms in _BATCH_EVENTS:
                    safe_record_single_event(stage, buffered, duration_ms)
        assert len(metric_writes) == 3

        numbers = _numbers(db_session, buffered)
        assert len(numbers) == 5
        assert numbers == _numbers(db_session, separate)

    def test_a_failed_batch_keeps_its_stages(
        self, db_session: Session, index_attempt: IndexAttempt
    ) -> None:
        with pytest.raises(ValueError, match="batch failed"), buffer_stage_events():
            safe_record_single_event(IndexAttemptStage.CHUNKING, index_attempt.id, 5)
            with time_stage(IndexAttemptStage.EMBEDDING, index_attempt.id):
                raise ValueError("batch failed")

        assert set(_numbers(db_session, index_attempt.id)) == {
            IndexAttemptStage.CHUNKING,
            IndexAttemptStage.EMBEDDING,
        }

    def test_a_flush_shows_the_stages_before_the_batch_ends(
        self,
        db_session: Session,
        index_attempt: IndexAttempt,
        metric_writes: list[str],
    ) -> None:
        with buffer_stage_events():
            safe_record_single_event(IndexAttemptStage.CHUNKING, index_attempt.id, 5)
            assert _numbers(db_session, index_attempt.id) == {}
            flush_stage_events()
            assert set(_numbers(db_session, index_attempt.id)) == {
                IndexAttemptStage.CHUNKING
            }
        # The exit has nothing left to write.
        assert len(metric_writes) == 1

    def test_batches_that_run_together_do_not_deadlock(
        self, db_session: Session, index_attempt: IndexAttempt
    ) -> None:
        """Half of the workers record the stages in the opposite order. A
        deadlock would lose the events of one flush."""
        workers, batches = 6, 40
        stages = [
            stage
            for stage in IndexAttemptStage
            if stage is not IndexAttemptStage.BATCH_UNACCOUNTED
        ]

        def worker(number: int) -> None:
            for _batch in range(batches):
                with buffer_stage_events():
                    for stage in stages if number % 2 else reversed(stages):
                        safe_record_single_event(stage, index_attempt.id, 3)

        with ThreadPoolExecutor(max_workers=workers) as executor:
            for future in [executor.submit(worker, n) for n in range(workers)]:
                future.result()

        events = workers * batches
        assert _numbers(db_session, index_attempt.id) == dict.fromkeys(
            stages, (events, 3 * events, 0.0, 3, 3)
        )


_SETUP_STAGES = {
    IndexAttemptStage.QUEUE_WAIT,
    IndexAttemptStage.BATCH_LOAD,
    IndexAttemptStage.DOCPROCESSING_SETUP,
}


@pytest.mark.usefixtures("tenant_context")
@pytest.mark.parametrize(
    "has_document,pipeline_error,before_completion,after_completion",
    [
        pytest.param(
            True,
            None,
            _SETUP_STAGES,
            {
                IndexAttemptStage.COORDINATION_UPDATE,
                IndexAttemptStage.FINALIZATION,
                IndexAttemptStage.GC_COLLECT,
                IndexAttemptStage.BATCH_TOTAL,
            },
            id="indexed",
        ),
        pytest.param(
            True, RuntimeError("batch failed"), _SETUP_STAGES, set(), id="failed"
        ),
        pytest.param(
            False,
            None,
            {IndexAttemptStage.QUEUE_WAIT, IndexAttemptStage.BATCH_LOAD},
            set(),
            id="empty",
        ),
    ],
)
def test_a_docprocessing_task_writes_its_stages_before_it_completes(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    metric_writes: list[str],
    has_document: bool,
    pipeline_error: Exception | None,
    before_completion: set[IndexAttemptStage],
    after_completion: set[IndexAttemptStage],
) -> None:
    """The update can complete the attempt, and a reader of the finished
    attempt expects the stages. One write comes before it, and one at the end
    for the stages after it."""
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        from_beginning=False,
        status=IndexingStatus.IN_PROGRESS,
        celery_task_id="stage-metrics-test",
    )
    db_session.add(attempt)
    db_session.commit()
    attempt_id = attempt.id
    storage = get_document_batch_storage(cc_pair.id, attempt_id, is_backfill=False)
    storage.store_batch(
        0, [make_doc(f"stage-metrics-{uuid4()}")] if has_document else []
    )
    stages_at_completion: set[IndexAttemptStage] = set()
    complete = IndexingCoordination.update_batch_completion_and_docs

    def update_batch_completion(**kwargs: Any) -> Any:
        stages_at_completion.update(_numbers(db_session, attempt_id))
        return complete(**kwargs)

    with (
        patch(
            "onyx.background.celery.tasks.docprocessing.tasks.PERSISTENT_INDEXING",
            True,
        ),
        patch("onyx.indexing.persistent_indexing.record_generic_failure"),
        patch("onyx.indexing.embedder.DefaultIndexingEmbedder.from_db_search_settings"),
        patch("onyx.document_index.factory.get_default_document_index"),
        patch(
            "onyx.indexing.indexing_pipeline.run_indexing_pipeline",
            side_effect=pipeline_error,
            return_value=IndexingPipelineResult.empty(1),
        ),
        patch.object(
            IndexingCoordination,
            "update_batch_completion_and_docs",
            side_effect=update_batch_completion,
        ),
    ):
        _docprocessing_task(
            attempt_id,
            cc_pair.id,
            get_current_tenant_id(),
            0,
            enqueue_time_ms=int(time.time() * 1000),
        )

    if pipeline_error is not None:
        # Only a processed batch is deleted.
        storage.delete_batch_by_num(0)

    assert stages_at_completion == before_completion
    assert set(_numbers(db_session, attempt_id)) == before_completion | after_completion
    assert len(metric_writes) == 1 + bool(after_completion)


class TestNewStagesAndResidual:
    """The 5 new wait-timer stages round-trip through the VARCHAR enum column,
    and the read-time BATCH_UNACCOUNTED residual reconciles to BATCH_TOTAL
    minus the in-span component stages (pre-span stages like QUEUE_WAIT are
    excluded)."""

    def test_new_stages_persist_and_residual_reconciles(
        self,
        db_session: Session,
        index_attempt: IndexAttempt,
    ) -> None:
        durations = {
            IndexAttemptStage.DOC_LOCK_ACQUIRE_WAIT: 8_000,
            IndexAttemptStage.ENRICHMENT_PREP: 4_000,
            IndexAttemptStage.COORD_LOCK_ACQUIRE_WAIT: 700_000,
            IndexAttemptStage.FINALIZATION: 30_000,
            IndexAttemptStage.GC_COLLECT: 5_000,
            IndexAttemptStage.VECTOR_DB_WRITE: 21_000,
            IndexAttemptStage.EMBEDDING: 1_670,
            # NOT inside the BATCH_TOTAL span -> must be excluded from residual.
            IndexAttemptStage.QUEUE_WAIT: 999_999,
            IndexAttemptStage.BATCH_TOTAL: 852_000,
        }
        for stage, ms in durations.items():
            record_single_event(
                db_session,
                index_attempt_id=index_attempt.id,
                stage=stage,
                duration_ms=ms,
            )

        db_session.expire_all()
        rows = get_stage_metrics_for_attempt(db_session, index_attempt.id)
        stages_present = {r.stage for r in rows}
        # The new stages survived the round-trip through the VARCHAR enum column.
        for stage in (
            IndexAttemptStage.DOC_LOCK_ACQUIRE_WAIT,
            IndexAttemptStage.COORD_LOCK_ACQUIRE_WAIT,
            IndexAttemptStage.ENRICHMENT_PREP,
            IndexAttemptStage.FINALIZATION,
            IndexAttemptStage.GC_COLLECT,
        ):
            assert stage in stages_present

        snapshots = [IndexAttemptStageMetricSnapshot.from_db_model(r) for r in rows]
        residual = synthesize_unaccounted(snapshots)
        assert residual is not None
        assert residual.stage == IndexAttemptStage.BATCH_UNACCOUNTED

        in_span_total = 8_000 + 700_000 + 4_000 + 30_000 + 5_000 + 21_000 + 1_670
        assert residual.total_duration_ms == 852_000 - in_span_total


class TestLockAcquireOnlyTiming:
    """DOC_LOCK_ACQUIRE_WAIT must time only the lock acquisition, never the held
    critical section the caller runs after the lock is granted."""

    def test_held_section_excluded_from_lock_acquire_wait(
        self,
        db_session: Session,
        index_attempt: IndexAttempt,
        tenant_context: None,  # noqa: ARG002 — recording opens its own session
    ) -> None:
        adapter = DocumentIndexingBatchAdapter(
            connector_id=index_attempt.connector_credential_pair.connector_id,
            credential_id=index_attempt.connector_credential_pair.credential_id,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            index_attempt_metadata=IndexAttemptMetadata(
                connector_id=index_attempt.connector_credential_pair.connector_id,
                credential_id=index_attempt.connector_credential_pair.credential_id,
                attempt_id=index_attempt.id,
            ),
        )

        held_seconds = 0.5
        with adapter.lock_context([make_doc(f"lock-timing-{uuid4()}")]):
            # Held critical section — must NOT be counted in DOC_LOCK_ACQUIRE_WAIT.
            time.sleep(held_seconds)

        row = _get_metric(
            db_session, index_attempt.id, IndexAttemptStage.DOC_LOCK_ACQUIRE_WAIT
        )
        assert row is not None
        # The 500ms held sleep happens after the lock is granted; the recorded
        # acquire wait (uncontended single row) must be far below it.
        assert row.total_duration_ms < (held_seconds * 1000) / 2
