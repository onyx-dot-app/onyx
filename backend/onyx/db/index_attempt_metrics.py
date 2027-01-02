"""Stage-level metric write helpers for an `IndexAttempt`.

The canonical pipeline-stage taxonomy (``IndexAttemptStage``,
``StageScope``, ``STAGE_SCOPE``) lives in
``onyx.db.index_attempt_metrics_models`` so that ``onyx.db.models`` can
import the enum as a column type without creating a circular dependency
through this module. This module is the home of the *runtime* helpers
that record stage events — the upsert, the timing context manager, and
the in-memory aggregation buffer.

Recording must NEVER fail an indexing attempt. The consumer-facing
helpers (``time_stage``, ``StageEventBuffer.flush`` and
``flush_stage_events``) wrap the
underlying upsert in a try/except that logs and swallows. The lower-level
``record_stage_aggregate`` and ``record_single_event`` raise on failure
so they remain testable in isolation.
"""

import datetime
import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from pydantic import BaseModel
from sqlalchemy import Float, case, cast, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.index_attempt_metrics_models import IndexAttemptStage
from onyx.db.models import IndexAttemptStageMetric
from onyx.utils.logger import setup_logger

logger = setup_logger()


# Defensive lower bound on a recorded duration (ms). Negative values are not
# meaningful and would corrupt aggregates; protect against monotonic clock
# weirdness that could in theory yield a negative delta.
_MIN_DURATION_MS = 0


class _StageAggregate(BaseModel):
    """The events of one (attempt, stage) row, as the upsert takes them."""

    index_attempt_id: int
    stage: IndexAttemptStage
    event_count: int
    total_duration_ms: int
    m2_duration_ms: float
    min_duration_ms: int
    max_duration_ms: int


def record_stage_aggregate(
    db_session: Session,
    *,
    index_attempt_id: int,
    stage: IndexAttemptStage,
    event_count: int,
    total_duration_ms: int,
    m2_duration_ms: float,
    min_duration_ms: int,
    max_duration_ms: int,
    now: datetime.datetime | None = None,
) -> None:
    """Upsert a stage aggregate row for an attempt.

    Raises on DB errors. Callers that must not fail (i.e. all instrumentation
    call sites) should use ``time_stage`` or ``StageEventBuffer`` instead,
    which wrap this in a try/except.
    """
    if event_count <= 0:
        return
    _upsert_stage_aggregates(
        db_session,
        [
            _StageAggregate(
                index_attempt_id=index_attempt_id,
                stage=stage,
                event_count=event_count,
                total_duration_ms=total_duration_ms,
                m2_duration_ms=m2_duration_ms,
                min_duration_ms=min_duration_ms,
                max_duration_ms=max_duration_ms,
            )
        ],
        now=now,
    )


def _upsert_stage_aggregates(
    db_session: Session,
    aggregates: list[_StageAggregate],
    now: datetime.datetime | None = None,
) -> None:
    """Upsert one row for each aggregate and commit. Each (attempt, stage) may
    occur one time.

    Combines each incoming aggregate ``(event_count, total_duration_ms,
    m2_duration_ms, min, max)`` with the existing row using Chan's parallel
    combination formula (numerically stable variance accumulation without
    needing per-sample storage). Implemented as a single
    ``INSERT ... ON CONFLICT DO UPDATE`` so we don't need a SELECT-then-write
    transaction or row lock — the DB handles concurrent writers correctly.
    """
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)

    insert_stmt = pg_insert(IndexAttemptStageMetric).values(
        [
            {
                **aggregate.model_dump(),
                "time_first_event": now,
                "time_last_event": now,
            }
            # Batches of one attempt write the same rows at the same time. One
            # lock order for all of them prevents a deadlock.
            for aggregate in sorted(
                aggregates, key=lambda a: (a.index_attempt_id, a.stage.value)
            )
        ]
    )

    excluded = insert_stmt.excluded
    metric = IndexAttemptStageMetric

    # Chan's parallel combination of M2 (sum of squared deviations from the
    # mean) for two aggregates A (existing row) and B (incoming):
    #
    #   M2_new = M2_a + M2_b + (mean_b - mean_a)^2 * (n_a * n_b / (n_a + n_b))
    #
    # In Postgres, all SET expressions in an UPDATE are evaluated against the
    # row's pre-update values regardless of their order in the SET list, so
    # we can reference ``metric.event_count`` / ``metric.total_duration_ms``
    # freely even though they're also being updated below.
    new_count = metric.event_count + excluded.event_count
    delta_means = cast(excluded.total_duration_ms, Float) / cast(
        excluded.event_count, Float
    ) - cast(metric.total_duration_ms, Float) / case(
        (metric.event_count == 0, 1),
        else_=metric.event_count,
    )
    cross_term = (
        func.power(delta_means, 2)
        * cast(metric.event_count, Float)
        * cast(excluded.event_count, Float)
        / cast(new_count, Float)
    )
    new_m2 = (
        metric.m2_duration_ms
        + excluded.m2_duration_ms
        + case(
            (metric.event_count == 0, 0.0),
            else_=cross_term,
        )
    )

    upsert_stmt = insert_stmt.on_conflict_do_update(
        index_elements=["index_attempt_id", "stage"],
        set_={
            "m2_duration_ms": new_m2,
            "event_count": new_count,
            "total_duration_ms": metric.total_duration_ms + excluded.total_duration_ms,
            "min_duration_ms": func.least(
                metric.min_duration_ms, excluded.min_duration_ms
            ),
            "max_duration_ms": func.greatest(
                metric.max_duration_ms, excluded.max_duration_ms
            ),
            "time_last_event": excluded.time_last_event,
        },
    )

    db_session.execute(upsert_stmt)
    db_session.commit()


def record_single_event(
    db_session: Session,
    *,
    index_attempt_id: int,
    stage: IndexAttemptStage,
    duration_ms: int,
    now: datetime.datetime | None = None,
) -> None:
    """Convenience wrapper for the single-sample case.

    Equivalent to ``record_stage_aggregate(..., event_count=1,
    m2_duration_ms=0.0, min=duration_ms, max=duration_ms)``. The Chan
    formula collapses correctly for an incoming aggregate of size 1 (a
    standard Welford update).
    """
    duration_ms = max(_MIN_DURATION_MS, duration_ms)
    record_stage_aggregate(
        db_session,
        index_attempt_id=index_attempt_id,
        stage=stage,
        event_count=1,
        total_duration_ms=duration_ms,
        m2_duration_ms=0.0,
        min_duration_ms=duration_ms,
        max_duration_ms=duration_ms,
        now=now,
    )


class _StageEvent(BaseModel):
    index_attempt_id: int
    stage: IndexAttemptStage
    duration_ms: int


# The events that wait for a flush, inside ``buffer_stage_events``.
_buffered_events: ContextVar[list[_StageEvent] | None] = ContextVar(
    "buffered_stage_events", default=None
)


@contextmanager
def buffer_stage_events() -> Generator[None, None, None]:
    """Collect the events of ``time_stage`` and ``safe_record_single_event``
    in memory, and write them together at each ``flush_stage_events`` and on
    exit, also when the block raises. A killed worker loses the events since
    the last flush.
    """
    token = _buffered_events.set([])
    try:
        yield
    finally:
        flush_stage_events()
        _buffered_events.reset(token)


def flush_stage_events() -> None:
    """Write the events that ``buffer_stage_events`` holds, in one upsert.
    Call it before a step that can take minutes, so the admin page shows the
    stages before it. Swallows and logs DB errors. No-op outside
    ``buffer_stage_events``."""
    events = _buffered_events.get()
    if not events:
        return
    buffers: dict[tuple[int, IndexAttemptStage], StageEventBuffer] = {}
    for event in events:
        key = (event.index_attempt_id, event.stage)
        if key not in buffers:
            buffers[key] = StageEventBuffer(event.stage, event.index_attempt_id)
        buffers[key].record(event.duration_ms)
    events.clear()
    aggregates = [
        aggregate for buffer in buffers.values() if (aggregate := buffer.take())
    ]
    try:
        with get_session_with_current_tenant() as db_session:
            _upsert_stage_aggregates(db_session, aggregates)
    except Exception:
        logger.exception("Failed to write %s stage metrics", len(aggregates))


def safe_record_single_event(
    stage: IndexAttemptStage,
    index_attempt_id: int,
    duration_ms: int,
) -> None:
    """Best-effort recording for an externally-measured duration.

    Opens a fresh tenant-scoped session, calls ``record_single_event``, and
    swallows + logs any failure. Inside ``buffer_stage_events``, only adds the
    event to the buffer. Use when you can't wrap the work in
    ``time_stage`` because the duration is measured externally (e.g. between
    generator yields, or aggregated across a refactored call chain).
    """
    events = _buffered_events.get()
    if events is not None:
        events.append(
            _StageEvent(
                index_attempt_id=index_attempt_id, stage=stage, duration_ms=duration_ms
            )
        )
        return
    try:
        with get_session_with_current_tenant() as db_session:
            record_single_event(
                db_session,
                index_attempt_id=index_attempt_id,
                stage=stage,
                duration_ms=duration_ms,
            )
    except Exception:
        logger.exception(
            "Failed to record stage event %s for attempt %s",
            stage.value,
            index_attempt_id,
        )


def safe_record_single_event_if_set(
    stage: IndexAttemptStage,
    index_attempt_id: int | None,
    duration_ms: int,
) -> None:
    """No-op when ``index_attempt_id`` is None, otherwise delegates to
    ``safe_record_single_event``.

    Use from pipeline call sites that may run outside the context of an
    ``IndexAttempt`` (e.g. the direct ingestion API), where there's no
    attempt to attribute the metric to.
    """
    if index_attempt_id is None:
        return
    safe_record_single_event(stage, index_attempt_id, duration_ms)


@contextmanager
def time_stage_if_set(
    stage: IndexAttemptStage,
    index_attempt_id: int | None,
) -> Generator[None, None, None]:
    """No-op context manager when ``index_attempt_id`` is None, otherwise
    behaves like ``time_stage``.

    Use from pipeline call sites that may run outside the context of an
    ``IndexAttempt`` (e.g. the direct ingestion API), where there's no
    attempt to attribute the metric to.
    """
    if index_attempt_id is None:
        yield
        return
    with time_stage(stage, index_attempt_id):
        yield


@contextmanager
def time_stage(
    stage: IndexAttemptStage,
    index_attempt_id: int,
) -> Generator[None, None, None]:
    """Time the wrapped block and record a single stage event on exit.

    Records the duration even if the wrapped block raises — a stage that
    runs for 30 seconds and then crashes still has meaningful timing. The
    caller's exception is re-raised after the recording attempt.

    Recording errors are swallowed and logged; they must never fail an
    indexing attempt.
    """
    start = time.monotonic()
    try:
        yield
    finally:
        safe_record_single_event(
            stage, index_attempt_id, int((time.monotonic() - start) * 1000)
        )


class StageEventBuffer:
    """In-memory accumulator for many small stage events.

    Use this when a stage fires hundreds or thousands of times per pipeline
    batch (e.g. per ``EmbeddingModel.encode`` call) and we want to flush a
    single aggregate upsert at the end of the batch instead of paying the
    DB round-trip per event.

    Maintains a Welford-style running ``(count, mean, M2)`` plus exact
    integer ``total``, ``min``, and ``max``. ``flush()`` performs a single
    ``record_stage_aggregate`` call and resets the buffer. Recording
    errors during flush are swallowed and logged.
    """

    def __init__(
        self,
        stage: IndexAttemptStage,
        index_attempt_id: int,
    ) -> None:
        self.stage = stage
        self.index_attempt_id = index_attempt_id
        self._count = 0
        self._total = 0
        # `_mean` is a float used only by Welford's variance update; the
        # canonical mean for downstream consumers is `_total / _count`,
        # which is exact.
        self._mean = 0.0
        self._m2 = 0.0
        self._min: int | None = None
        self._max: int | None = None

    @property
    def count(self) -> int:
        return self._count

    def record(self, duration_ms: int) -> None:
        """Add one sample to the buffer using Welford's online update."""
        duration_ms = max(_MIN_DURATION_MS, duration_ms)
        self._count += 1
        self._total += duration_ms
        delta = duration_ms - self._mean
        self._mean += delta / self._count
        delta2 = duration_ms - self._mean
        self._m2 += delta * delta2
        self._min = duration_ms if self._min is None else min(self._min, duration_ms)
        self._max = duration_ms if self._max is None else max(self._max, duration_ms)

    @contextmanager
    def time(self) -> Generator[None, None, None]:
        """Context manager that times a block and records the duration."""
        start = time.monotonic()
        try:
            yield
        finally:
            self.record(int((time.monotonic() - start) * 1000))

    def take(self) -> _StageAggregate | None:
        """The aggregate of the samples since the last reset, then reset. None
        without samples."""
        if self._count == 0:
            return None
        aggregate = _StageAggregate(
            index_attempt_id=self.index_attempt_id,
            stage=self.stage,
            event_count=self._count,
            total_duration_ms=self._total,
            m2_duration_ms=self._m2,
            min_duration_ms=self._min if self._min is not None else 0,
            max_duration_ms=self._max if self._max is not None else 0,
        )
        self._reset()
        return aggregate

    def flush(self) -> None:
        """Flush the buffer to a single DB upsert, then reset.

        Swallows and logs DB errors. Resets the buffer regardless so a
        repeated flush after a transient DB failure doesn't double-count.
        """
        # Taken before the DB call, so a re-entrant ``record()`` during it
        # (unlikely but defensive) doesn't corrupt the in-flight values.
        aggregate = self.take()
        if aggregate is None:
            return

        try:
            with get_session_with_current_tenant() as db_session:
                _upsert_stage_aggregates(db_session, [aggregate])
        except Exception:
            logger.exception(
                "Failed to flush StageEventBuffer for %s / attempt %s",
                self.stage.value,
                self.index_attempt_id,
            )

    def _reset(self) -> None:
        self._count = 0
        self._total = 0
        self._mean = 0.0
        self._m2 = 0.0
        self._min = None
        self._max = None


# Cached lookup from stage -> declaration index. Used to sort query results
# in the natural pipeline order, which the frontend renders.
_STAGE_PIPELINE_ORDER: dict[IndexAttemptStage, int] = {
    stage: idx for idx, stage in enumerate(IndexAttemptStage)
}


def get_stage_metrics_for_attempt(
    db_session: Session,
    index_attempt_id: int,
) -> list["IndexAttemptStageMetric"]:
    """Return all stage metric rows for an attempt, in pipeline order.

    Pipeline order matches the declaration order of ``IndexAttemptStage`` so
    the frontend can render the response as-is.
    """
    # Imported here to avoid a circular dependency: ``onyx.db.models`` imports
    # ``IndexAttemptStage`` from this module.
    from onyx.db.models import IndexAttemptStageMetric

    rows = list(
        db_session.execute(
            select(IndexAttemptStageMetric).where(
                IndexAttemptStageMetric.index_attempt_id == index_attempt_id
            )
        )
        .scalars()
        .all()
    )
    return sorted(rows, key=lambda r: _STAGE_PIPELINE_ORDER[r.stage])
