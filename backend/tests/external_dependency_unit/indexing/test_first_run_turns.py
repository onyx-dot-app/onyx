"""A long first index ends its turn when a new connector waits for the fetch slot, and
its next attempt continues at the checkpoint with no document missed or repeated."""

import sys
import time
from collections.abc import Callable, Generator
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typing_extensions import override

from onyx.background.celery.tasks.docprocessing.utils import should_index
from onyx.background.indexing import run_docfetching
from onyx.background.indexing.checkpointing_utils import (
    cleanup_checkpoint,
    get_index_attempts_with_old_checkpoints,
    save_checkpoint,
)
from onyx.background.indexing.run_docfetching import connector_document_extraction
from onyx.configs.constants import NUM_DAYS_TO_KEEP_CHECKPOINTS, OnyxCeleryTask
from onyx.connectors.connector_runner import ConnectorRunner
from onyx.connectors.interfaces import CheckpointedConnector, CheckpointOutput
from onyx.connectors.models import ConnectorCheckpoint, InputType
from onyx.db import first_run_turns
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ConnectorCredentialPairStatus, IndexingStatus
from onyx.db.first_run_turns import TurnState, end_turn_for_waiting_first_run
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from onyx.file_store.document_batch_storage import get_document_batch_storage
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
    make_doc,
)

_PAGES = 5
_MAX_UNPROCESSED = 3


class _PageCheckpoint(ConnectorCheckpoint):
    page: int = 0


class _PagedConnector(CheckpointedConnector[_PageCheckpoint]):
    """Two documents for each page, and one checkpoint after each page."""

    def __init__(self) -> None:
        self.pages_read: list[int] = []

    @override
    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        return None

    @override
    def load_from_checkpoint(
        self, start: float, end: float, checkpoint: _PageCheckpoint
    ) -> CheckpointOutput[_PageCheckpoint]:
        page = checkpoint.page
        self.pages_read.append(page)
        yield make_doc(f"turn-doc-{page}-a")
        yield make_doc(f"turn-doc-{page}-b")
        return _PageCheckpoint(has_more=page + 1 < _PAGES, page=page + 1)

    @override
    def build_dummy_checkpoint(self) -> _PageCheckpoint:
        return _PageCheckpoint(has_more=True)

    @override
    def validate_checkpoint_json(self, checkpoint_json: str) -> _PageCheckpoint:
        return _PageCheckpoint.model_validate_json(checkpoint_json)


@pytest.fixture
def make_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    initialize_file_store: None,  # noqa: ARG001
) -> Generator[Callable[[], ConnectorCredentialPair], None, None]:
    pairs: list[ConnectorCredentialPair] = []

    def _make() -> ConnectorCredentialPair:
        pair = make_cc_pair(db_session)
        pairs.append(pair)
        pair.status = ConnectorCredentialPairStatus.INITIAL_INDEXING
        pair.connector.refresh_freq = 1800
        db_session.commit()
        return pair

    try:
        yield _make
    finally:
        db_session.rollback()
        for pair in pairs:
            get_document_batch_storage(
                pair.id, 0, is_backfill=False
            ).cleanup_all_batches()
            for attempt_id in db_session.scalars(
                select(IndexAttempt.id).where(
                    IndexAttempt.connector_credential_pair_id == pair.id
                )
            ).all():
                cleanup_checkpoint(db_session, attempt_id)
            cleanup_cc_pair_and_attempts(db_session, pair)


def _add_attempt(
    db_session: Session, pair: ConnectorCredentialPair, status: IndexingStatus
) -> IndexAttempt:
    attempt = IndexAttempt(
        connector_credential_pair_id=pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        from_beginning=False,
        status=status,
        celery_task_id="task",
        completed_batches=0,
    )
    db_session.add(attempt)
    db_session.commit()
    return attempt


def _end_turn(
    db_session: Session,
    attempt: IndexAttempt,
    *,
    min_wait: timedelta = timedelta(0),
    unprocessed_batches: int = 0,
) -> TurnState:
    return end_turn_for_waiting_first_run(
        attempt.id,
        db_session,
        min_wait=min_wait,
        max_unprocessed_batches=_MAX_UNPROCESSED,
        batches_stored=unprocessed_batches,
        reason="turn",
    )


class _Worker:
    """The docprocessing worker: it processes each batch when its task is sent. A batch
    in ``slow`` stays in work until ``finish``."""

    def __init__(self, pair_id: int, slow: set[int] | None = None) -> None:
        self._pair_id = pair_id
        self._slow = slow or set()
        self._in_work: list[dict[str, Any]] = []
        self.processed: list[str] = []
        self.indexing_checks = 0

    def send_task(self, name: str, kwargs: dict[str, Any], **_: Any) -> None:
        if name == OnyxCeleryTask.CHECK_FOR_INDEXING:
            self.indexing_checks += 1
        if name != OnyxCeleryTask.DOCPROCESSING_TASK:
            return
        if kwargs["batch_num"] in self._slow:
            self._in_work.append(kwargs)
        else:
            self._process(kwargs)

    def finish(self) -> None:
        while self._in_work:
            self._process(self._in_work.pop())

    def _process(self, kwargs: dict[str, Any]) -> None:
        attempt_id, batch_num = kwargs["index_attempt_id"], kwargs["batch_num"]
        storage = get_document_batch_storage(
            self._pair_id, attempt_id, is_backfill=False
        )
        documents = storage.get_batch(batch_num)
        if documents is None:
            raise RuntimeError(f"Batch {batch_num} is not in the store")
        self.processed.extend(document.id for document in documents)
        with get_session_with_current_tenant() as session:
            IndexingCoordination.update_batch_completion_and_docs(
                session, attempt_id, len(documents), len(documents), len(documents)
            )
        storage.delete_batch_by_num(batch_num)


def _fetch(attempt: IndexAttempt, worker: _Worker) -> list[int]:
    connector = _PagedConnector()

    def _runner(**kwargs: Any) -> ConnectorRunner[_PageCheckpoint]:
        return ConnectorRunner(
            connector=connector,
            batch_size=kwargs["batch_size"],
            include_permissions=False,
            time_range=(kwargs["start_time"], kwargs["end_time"]),
        )

    app = MagicMock()
    app.send_task.side_effect = worker.send_task
    with patch.object(run_docfetching, "_get_connector_runner", side_effect=_runner):
        connector_document_extraction(
            app=app,
            index_attempt_id=attempt.id,
            cc_pair_id=attempt.connector_credential_pair_id,
            search_settings_id=attempt.search_settings_id,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        )
    return connector.pages_read


@pytest.fixture(autouse=True)
def no_model_change() -> Generator[None, None, None]:
    """A database that only ran the migrations holds a FUTURE model until the API
    starts."""
    with patch.object(
        first_run_turns, "get_secondary_search_settings", return_value=None
    ):
        yield


@pytest.fixture
def short_turns() -> Generator[None, None, None]:
    with (
        patch.object(run_docfetching, "FIRST_RUN_TURN_SECONDS", 0),
        patch.object(run_docfetching, "FIRST_RUN_MIN_WAIT", timedelta(0)),
        # Each page gives two batches.
        patch.object(run_docfetching, "INDEX_BATCH_SIZE", 1),
    ):
        yield


@pytest.mark.parametrize("slow_batches", [set(), {1}])
def test_a_long_first_run_continues_after_the_new_connector(
    db_session: Session,
    make_pair: Callable[[], ConnectorCredentialPair],
    short_turns: None,  # noqa: ARG001
    slow_batches: set[int],
) -> None:
    long_pair = make_pair()
    first = _add_attempt(db_session, long_pair, IndexingStatus.IN_PROGRESS)
    waiting = _add_attempt(db_session, make_pair(), IndexingStatus.NOT_STARTED)
    worker = _Worker(long_pair.id, slow=slow_batches)
    with patch.object(
        run_docfetching.time, "sleep", side_effect=lambda _: worker.finish()
    ):
        pages = _fetch(first, worker)

    db_session.expire_all()
    assert pages == [0]
    assert first.status == IndexingStatus.INTERRUPTED
    assert first.completed_batches == 2
    assert first.total_batches is None
    assert worker.indexing_checks == 1
    assert should_index(
        long_pair, get_current_search_settings(db_session), False, db_session
    )

    # The new connector got its turn, so it does not stop the long run again.
    waiting.status = IndexingStatus.IN_PROGRESS
    db_session.commit()
    second = _add_attempt(db_session, long_pair, IndexingStatus.IN_PROGRESS)
    last_worker = _Worker(long_pair.id)
    pages += _fetch(second, last_worker)

    db_session.expire_all()
    assert pages == list(range(_PAGES))
    assert sorted(worker.processed + last_worker.processed) == [
        f"turn-doc-{page}-{part}" for page in range(_PAGES) for part in "ab"
    ]
    assert second.total_batches == second.completed_batches == 2 * _PAGES


def test_a_batch_that_takes_too_long_keeps_the_slot(
    db_session: Session,
    make_pair: Callable[[], ConnectorCredentialPair],
    short_turns: None,  # noqa: ARG001
) -> None:
    pair = make_pair()
    attempt = _add_attempt(db_session, pair, IndexingStatus.IN_PROGRESS)
    _add_attempt(db_session, make_pair(), IndexingStatus.NOT_STARTED)
    with patch.object(run_docfetching, "FIRST_RUN_TURN_DRAIN_SECONDS", 0):
        pages = _fetch(attempt, _Worker(pair.id, slow={0}))
    db_session.refresh(attempt)
    assert pages == list(range(_PAGES))
    assert attempt.status == IndexingStatus.IN_PROGRESS


def test_a_batch_that_never_completes_stops_the_fetch_less_and_less(
    db_session: Session,
    make_pair: Callable[[], ConnectorCredentialPair],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A page takes as long as a turn. Without the longer interval, the run waits for
    its batches after each of the 19 pages that have a next page."""
    monkeypatch.setattr(sys.modules[__name__], "_PAGES", 20)
    pair = make_pair()
    attempt = _add_attempt(db_session, pair, IndexingStatus.IN_PROGRESS)
    worker = _Worker(pair.id)
    clock = MagicMock(wraps=time)
    clock.monotonic.side_effect = lambda: (
        len(worker.processed) / 2 * run_docfetching.FIRST_RUN_TURN_SECONDS
    )
    with (
        patch.object(run_docfetching, "time", clock),
        patch.object(
            run_docfetching,
            "_try_ending_turn",
            return_value=TurnState.WAITS_FOR_BATCHES,
        ) as wait,
    ):
        assert len(_fetch(attempt, worker)) == 20
    # After pages 1, 3, 7 and 15.
    assert wait.call_count == 4


def test_a_pause_stops_a_run_that_waits_for_its_batches(
    db_session: Session,
    make_pair: Callable[[], ConnectorCredentialPair],
    short_turns: None,  # noqa: ARG001
) -> None:
    pair = make_pair()
    attempt = _add_attempt(db_session, pair, IndexingStatus.IN_PROGRESS)
    _add_attempt(db_session, make_pair(), IndexingStatus.NOT_STARTED)

    def _pause(_: float) -> None:
        pair.status = ConnectorCredentialPairStatus.PAUSED
        db_session.commit()

    with patch.object(run_docfetching.time, "sleep", side_effect=_pause):
        _fetch(attempt, _Worker(pair.id, slow={0}))
    db_session.refresh(attempt)
    assert attempt.status == IndexingStatus.CANCELED


def test_a_run_alone_keeps_the_slot(
    db_session: Session,
    make_pair: Callable[[], ConnectorCredentialPair],
    short_turns: None,  # noqa: ARG001
) -> None:
    pair = make_pair()
    attempt = _add_attempt(db_session, pair, IndexingStatus.IN_PROGRESS)
    worker = _Worker(pair.id)
    assert _fetch(attempt, worker) == list(range(_PAGES))
    db_session.refresh(attempt)
    assert attempt.status == IndexingStatus.IN_PROGRESS


def test_a_run_on_cloud_keeps_the_slot(
    db_session: Session,
    make_pair: Callable[[], ConnectorCredentialPair],
    short_turns: None,  # noqa: ARG001
) -> None:
    """The tenants share the slots, so the run would wait behind other tenants."""
    pair = make_pair()
    attempt = _add_attempt(db_session, pair, IndexingStatus.IN_PROGRESS)
    _add_attempt(db_session, make_pair(), IndexingStatus.NOT_STARTED)
    with patch.object(run_docfetching, "MULTI_TENANT", True):
        pages = _fetch(attempt, _Worker(pair.id))
    assert pages == list(range(_PAGES))


def _running(
    db_session: Session, make_pair: Callable[[], ConnectorCredentialPair]
) -> IndexAttempt:
    attempt = _add_attempt(db_session, make_pair(), IndexingStatus.IN_PROGRESS)
    attempt.total_docs_indexed = 1
    db_session.commit()
    return attempt


def _no_document(attempt: IndexAttempt) -> None:
    attempt.total_docs_indexed = 0


def _cancelled(attempt: IndexAttempt) -> None:
    attempt.cancellation_requested = True


def _ended(attempt: IndexAttempt) -> None:
    attempt.status = IndexingStatus.FAILED


def _full_reindex(attempt: IndexAttempt) -> None:
    attempt.from_beginning = True


def _paused(attempt: IndexAttempt) -> None:
    attempt.connector_credential_pair.status = ConnectorCredentialPairStatus.PAUSED


def _deleting(attempt: IndexAttempt) -> None:
    attempt.connector_credential_pair.status = ConnectorCredentialPairStatus.DELETING


def _refresh_run(attempt: IndexAttempt) -> None:
    attempt.connector_credential_pair.status = ConnectorCredentialPairStatus.ACTIVE


def _no_refresh_interval(attempt: IndexAttempt) -> None:
    attempt.connector_credential_pair.connector.refresh_freq = None


def _event_pair(attempt: IndexAttempt) -> None:
    attempt.connector_credential_pair.connector.input_type = InputType.EVENT


@pytest.mark.parametrize(
    "change",
    [
        _no_document,
        _cancelled,
        _ended,
        _full_reindex,
        _paused,
        _deleting,
        _refresh_run,
        _no_refresh_interval,
        _event_pair,
    ],
)
def test_a_run_that_would_not_continue_at_once_keeps_the_slot(
    db_session: Session,
    make_pair: Callable[[], ConnectorCredentialPair],
    change: Callable[[IndexAttempt], None],
) -> None:
    attempt = _running(db_session, make_pair)
    _add_attempt(db_session, make_pair(), IndexingStatus.NOT_STARTED)
    change(attempt)
    db_session.commit()
    status = attempt.status

    assert _end_turn(db_session, attempt) == TurnState.KEEPS_SLOT

    db_session.refresh(attempt)
    assert attempt.status == status


def test_a_run_keeps_the_slot_during_a_model_change(
    db_session: Session, make_pair: Callable[[], ConnectorCredentialPair]
) -> None:
    attempt = _running(db_session, make_pair)
    _add_attempt(db_session, make_pair(), IndexingStatus.NOT_STARTED)
    with patch.object(
        first_run_turns,
        "get_secondary_search_settings",
        return_value=get_current_search_settings(db_session),
    ):
        assert _end_turn(db_session, attempt) == TurnState.KEEPS_SLOT


def test_a_turn_ends_only_without_unprocessed_batches(
    db_session: Session, make_pair: Callable[[], ConnectorCredentialPair]
) -> None:
    attempt = _running(db_session, make_pair)
    _add_attempt(db_session, make_pair(), IndexingStatus.NOT_STARTED)
    for unprocessed, state in (
        (_MAX_UNPROCESSED + 1, TurnState.KEEPS_SLOT),
        (_MAX_UNPROCESSED, TurnState.WAITS_FOR_BATCHES),
        (0, TurnState.ENDED),
    ):
        assert _end_turn(db_session, attempt, unprocessed_batches=unprocessed) == state


def test_two_long_runs_do_not_take_turns_forever(
    db_session: Session, make_pair: Callable[[], ConnectorCredentialPair]
) -> None:
    first = _running(db_session, make_pair)
    second = _add_attempt(db_session, make_pair(), IndexingStatus.NOT_STARTED)
    assert _end_turn(db_session, first) == TurnState.ENDED

    resumed = _add_attempt(
        db_session, first.connector_credential_pair, IndexingStatus.NOT_STARTED
    )
    first.poll_range_end = first.time_created
    second.status = IndexingStatus.IN_PROGRESS
    second.total_docs_indexed = 1
    db_session.commit()
    # The first connector waits again, but it had its turn.
    assert _end_turn(db_session, second) == TurnState.KEEPS_SLOT

    # A connector that waits since before this run began was not picked before it,
    # so its task is lost or held.
    second.status = IndexingStatus.NOT_STARTED
    resumed.status = IndexingStatus.IN_PROGRESS
    resumed.total_docs_indexed = 1
    db_session.commit()
    assert _end_turn(db_session, resumed) == TurnState.KEEPS_SLOT


def _pause_waiting(attempt: IndexAttempt) -> None:
    attempt.connector_credential_pair.status = ConnectorCredentialPairStatus.PAUSED


@pytest.mark.parametrize("change", [_pause_waiting, _cancelled])
def test_a_paused_or_cancelled_connector_does_not_count_as_waiting(
    db_session: Session,
    make_pair: Callable[[], ConnectorCredentialPair],
    change: Callable[[IndexAttempt], None],
) -> None:
    attempt = _running(db_session, make_pair)
    waiting = _add_attempt(db_session, make_pair(), IndexingStatus.NOT_STARTED)
    change(waiting)
    db_session.commit()
    assert _end_turn(db_session, attempt) == TurnState.KEEPS_SLOT


@pytest.mark.parametrize(
    ("status", "days_since_end", "is_old"),
    [
        (IndexingStatus.INTERRUPTED, 1, False),
        (IndexingStatus.INTERRUPTED, NUM_DAYS_TO_KEEP_CHECKPOINTS + 1, True),
        (IndexingStatus.IN_PROGRESS, None, False),
        # A bulk update ends an attempt without a time.
        (IndexingStatus.FAILED, None, True),
    ],
)
def test_the_checkpoint_of_a_long_first_index_stays_after_it_ends(
    db_session: Session,
    make_pair: Callable[[], ConnectorCredentialPair],
    status: IndexingStatus,
    days_since_end: int | None,
    is_old: bool,
) -> None:
    attempt = _add_attempt(db_session, make_pair(), status)
    now = attempt.time_created
    attempt.time_created = now - timedelta(days=3 * NUM_DAYS_TO_KEEP_CHECKPOINTS)
    if days_since_end is not None:
        attempt.time_finished = now - timedelta(days=days_since_end)
    save_checkpoint(db_session, attempt.id, _PageCheckpoint(has_more=True, page=31))

    old = {a.id for a in get_index_attempts_with_old_checkpoints(db_session)}
    assert (attempt.id in old) == is_old


def test_an_attempt_that_just_starts_does_not_count_as_waiting(
    db_session: Session, make_pair: Callable[[], ConnectorCredentialPair]
) -> None:
    attempt = _running(db_session, make_pair)
    _add_attempt(db_session, make_pair(), IndexingStatus.NOT_STARTED)
    assert (
        _end_turn(db_session, attempt, min_wait=timedelta(seconds=30))
        == TurnState.KEEPS_SLOT
    )
