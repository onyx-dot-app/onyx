"""An index run that lost its worker starts again by itself, also a full re-index.
A run that a person ended, and a run that kills its worker each time, do not. The
clean stop of a connector without an interval is in test_resume_after_clean_stop.py."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docfetching import task_creation_utils
from onyx.background.celery.tasks.docprocessing import tasks as docprocessing_tasks
from onyx.background.celery.tasks.docprocessing.tasks import (
    CONVERSION_RECOVERY_MAX_MISSES,
    _kickoff_indexing_tasks,
    validate_active_indexing_attempts,
)
from onyx.background.celery.tasks.docprocessing.utils import should_index
from onyx.background.indexing.checkpointing_utils import (
    get_latest_valid_checkpoint,
    save_checkpoint,
)
from onyx.background.indexing.conversion_recovery import ConversionChainState
from onyx.connectors.mock_connector.connector import (
    MockConnector,
    MockConnectorCheckpoint,
)
from onyx.db.connector import mark_ccpair_with_indexing_trigger
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    IndexingMode,
    IndexingStatus,
    IndexModelStatus,
)
from onyx.db.index_attempt import (
    mark_attempt_interrupted,
    mark_attempt_succeeded,
    mark_attempt_worker_lost,
)
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.db.models import ConnectorCredentialPair, IndexAttempt, SearchSettings
from onyx.db.search_settings import (
    get_current_search_settings,
    port_reindex_in_progress,
)
from onyx.error_handling.exceptions import OnyxError
from onyx.redis.redis_pool import get_redis_client
from onyx.server.documents import cc_pair as cc_pair_api
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
    make_future_search_settings,
)

_NOW = datetime.now(timezone.utc)
_WINDOW = (_NOW - timedelta(days=30), _NOW - timedelta(hours=3))


@pytest.fixture
def pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    """An indexed connector without a refresh interval."""
    cc_pair = make_cc_pair(db_session)
    cc_pair.connector.refresh_freq = None
    cc_pair.status = ConnectorCredentialPairStatus.ACTIVE
    db_session.commit()
    try:
        yield cc_pair
    finally:
        cleanup_cc_pair_and_attempts(db_session, cc_pair)


def _is_due(db_session: Session, pair: ConnectorCredentialPair) -> bool:
    db_session.expire_all()
    return should_index(
        pair, get_current_search_settings(db_session), False, db_session
    )


def _start_run(
    db_session: Session,
    pair: ConnectorCredentialPair,
    *,
    is_backfill: bool = False,
    from_beginning: bool = False,
) -> int:
    """A run in work whose heartbeat stopped more than 30 minutes ago."""
    attempt = IndexAttempt(
        connector_credential_pair_id=pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        from_beginning=from_beginning,
        is_backfill=is_backfill,
        status=IndexingStatus.IN_PROGRESS,
        celery_task_id=f"docfetching_{uuid4().hex[:8]}",
        poll_range_start=_WINDOW[0],
        poll_range_end=_WINDOW[1],
        time_started=_NOW - timedelta(hours=2),
        heartbeat_counter=5,
        last_heartbeat_value=5,
        last_heartbeat_time=_NOW - timedelta(hours=1),
    )
    db_session.add(attempt)
    db_session.commit()
    return attempt.id


def _status(db_session: Session, attempt_id: int) -> IndexingStatus:
    db_session.expire_all()
    attempt = db_session.get(IndexAttempt, attempt_id)
    assert attempt is not None
    return attempt.status


def _check_heartbeats() -> None:
    with (
        patch.object(docprocessing_tasks, "current_app", MagicMock()),
        patch.object(docprocessing_tasks, "celery_get_broker_client", MagicMock()),
    ):
        validate_active_indexing_attempts(MagicMock())


def _run_that_loses_its_worker(
    db_session: Session, pair: ConnectorCredentialPair, *, is_backfill: bool = False
) -> IndexingStatus:
    attempt_id = _start_run(db_session, pair, is_backfill=is_backfill)
    _check_heartbeats()
    return _status(db_session, attempt_id)


def test_a_stopped_run_does_not_wait_for_its_interval(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    pair.connector.refresh_freq = 30 * 24 * 60 * 60
    db_session.commit()

    mark_attempt_interrupted(_start_run(db_session, pair), db_session, "stopped")

    assert _is_due(db_session, pair)


def test_the_next_run_continues_at_the_checkpoint_of_a_killed_run(
    db_session: Session,
    pair: ConnectorCredentialPair,
    initialize_file_store: None,  # noqa: ARG001
) -> None:
    attempt_id = _start_run(db_session, pair)
    save_checkpoint(
        db_session,
        attempt_id,
        MockConnectorCheckpoint(has_more=True, last_document_id="doc-41"),
    )

    _check_heartbeats()

    assert _status(db_session, attempt_id) == IndexingStatus.INTERRUPTED
    assert _is_due(db_session, pair)
    checkpoint, resuming = get_latest_valid_checkpoint(
        db_session=db_session,
        cc_pair_id=pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        window_start=_WINDOW[0],
        window_end=_WINDOW[1],
        connector=MockConnector("localhost", 1),
        connector_config_hash=None,
        uses_conversion_stage=False,
    )
    assert resuming
    assert isinstance(checkpoint, MockConnectorCheckpoint)
    assert checkpoint.last_document_id == "doc-41"


def test_a_run_that_kills_its_worker_each_time_stops(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    for _ in range(2):
        assert (
            _run_that_loses_its_worker(db_session, pair) == IndexingStatus.INTERRUPTED
        )
        assert _is_due(db_session, pair)

    assert _run_that_loses_its_worker(db_session, pair) == IndexingStatus.FAILED
    assert not _is_due(db_session, pair)


def test_a_lost_task_that_never_started_is_not_a_crash(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    for _ in range(3):
        attempt_id = _start_run(db_session, pair)
        attempt = db_session.get(IndexAttempt, attempt_id)
        assert attempt is not None
        attempt.status = IndexingStatus.NOT_STARTED
        attempt.time_started = None
        attempt.poll_range_start = attempt.poll_range_end = None
        db_session.commit()
        mark_attempt_worker_lost(attempt_id, db_session, "task lost")
        assert _status(db_session, attempt_id) == IndexingStatus.INTERRUPTED
    assert _is_due(db_session, pair)

    # Nor does it count against the first run that loses its worker.
    assert _run_that_loses_its_worker(db_session, pair) == IndexingStatus.INTERRUPTED


def _beat(
    db_session: Session,
    pair: ConnectorCredentialPair,
    settings: SearchSettings | None = None,
    app: MagicMock | None = None,
) -> list[bool]:
    """Runs the real check for the pair. Returns the `from_beginning` of each run
    that it creates and sends, and removes the run."""
    db_session.expire_all()
    _kickoff_indexing_tasks(
        celery_app=app or MagicMock(),
        db_session=db_session,
        search_settings=settings or get_current_search_settings(db_session),
        cc_pair_ids=[pair.id],
        secondary_index_building=False,
        redis_client=get_redis_client(),
        lock_beat=MagicMock(),
        tenant_id=get_current_tenant_id(),
    )
    created = (
        db_session.query(IndexAttempt)
        .filter_by(
            connector_credential_pair_id=pair.id, status=IndexingStatus.NOT_STARTED
        )
        .all()
    )
    modes = [attempt.from_beginning for attempt in created]
    for attempt in created:
        db_session.delete(attempt)
    db_session.commit()
    return modes


def test_an_owed_full_run_survives_a_check_that_creates_no_run(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    mark_attempt_interrupted(
        _start_run(db_session, pair, from_beginning=True), db_session, "stopped"
    )

    # Another check or an API call creates a run.
    with patch.object(task_creation_utils, "_LOCK_TIMEOUT", 1):
        lock = get_redis_client().lock(
            task_creation_utils._CREATION_LOCK_NAME, timeout=30
        )
        assert lock.acquire(blocking=False)
        try:
            assert _beat(db_session, pair) == []
        finally:
            lock.release()
    # The database fails before the attempt is committed.
    with patch.object(
        IndexingCoordination, "try_create_index_attempt", side_effect=RuntimeError
    ):
        assert _beat(db_session, pair) == []
    # The attempt is committed, but the broker does not take its task.
    broker_down = MagicMock()
    broker_down.send_task.side_effect = ConnectionError("refused")
    assert _beat(db_session, pair, app=broker_down) == []

    assert _beat(db_session, pair) == [True]
    db_session.refresh(pair)
    assert pair.indexing_trigger is None


def test_a_run_that_is_active_already_does_not_spend_the_trigger(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    """Two checks at once create one run."""
    mark_ccpair_with_indexing_trigger(pair.id, IndexingMode.REINDEX, db_session)
    _start_run(db_session, pair)

    created = task_creation_utils.try_creating_docfetching_task(
        MagicMock(),
        pair,
        get_current_search_settings(db_session),
        True,
        db_session,
        get_redis_client(),
        get_current_tenant_id(),
        trigger=IndexingMode.REINDEX,
    )

    assert created is None
    db_session.expire_all()
    assert pair.indexing_trigger == IndexingMode.REINDEX


def test_a_request_during_the_creation_keeps_its_own_run(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    mark_ccpair_with_indexing_trigger(pair.id, IndexingMode.UPDATE, db_session)
    hold = task_creation_utils._skips_indexing

    def request_then_check(*args: Any) -> bool:
        # The pair's row is locked now, so the request came just before it.
        locked = args[0]
        locked.indexing_trigger = IndexingMode.REINDEX
        return hold(*args)

    with patch.object(task_creation_utils, "_skips_indexing", request_then_check):
        assert _beat(db_session, pair) == [False]

    assert _beat(db_session, pair) == [True]


@pytest.mark.parametrize("killed", [False, True])
@pytest.mark.parametrize("from_beginning", [False, True])
def test_an_interrupted_full_run_starts_from_the_beginning_again(
    db_session: Session,
    pair: ConnectorCredentialPair,
    from_beginning: bool,
    killed: bool,
) -> None:
    """Its trigger is spent. A run of the changes only would succeed and hide the
    documents that the full run did not reach."""
    attempt_id = _start_run(db_session, pair, from_beginning=from_beginning)
    if killed:
        _check_heartbeats()
    else:
        mark_attempt_interrupted(attempt_id, db_session, "stopped")

    assert _beat(db_session, pair) == [from_beginning]


def test_a_session_with_a_stale_trigger_gives_it_back(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    pair.indexing_trigger = IndexingMode.REINDEX
    db_session.commit()
    attempt_id = _start_run(db_session, pair, from_beginning=True)
    assert pair.indexing_trigger == IndexingMode.REINDEX
    with get_session_with_current_tenant() as other_session:
        mark_ccpair_with_indexing_trigger(pair.id, None, other_session)

    mark_attempt_interrupted(attempt_id, db_session, "stopped")

    assert _beat(db_session, pair) == [True]


def test_a_full_run_is_owed_one_time(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    mark_attempt_interrupted(
        _start_run(db_session, pair, from_beginning=True), db_session, "stopped"
    )
    assert _beat(db_session, pair) == [True]

    mark_attempt_succeeded(
        _start_run(db_session, pair, from_beginning=True), db_session
    )
    assert _beat(db_session, pair) == []


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_full_run_that_a_person_or_a_crash_loop_ended_is_not_owed(
    db_session: Session, pair: ConnectorCredentialPair, cancelled: bool
) -> None:
    for _ in range(2):
        _start_run(db_session, pair, from_beginning=True)
        _check_heartbeats()
        assert _beat(db_session, pair) == [True]

    attempt_id = _start_run(db_session, pair, from_beginning=True)
    if cancelled:
        IndexingCoordination.request_cancellation__no_commit(db_session, attempt_id)
        db_session.commit()
    _check_heartbeats()

    assert _status(db_session, attempt_id) == (
        IndexingStatus.CANCELED if cancelled else IndexingStatus.FAILED
    )
    assert _beat(db_session, pair) == []


def test_an_interrupted_full_run_is_still_owed_after_an_index_swap(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    present = get_current_search_settings(db_session)
    present_id = present.id
    # Settings of a new database can include a FUTURE row, which is not a port.
    future = make_future_search_settings(db_session, use_port_flow=True)
    future_id = future.id
    try:
        mark_attempt_interrupted(
            _start_run(db_session, pair, from_beginning=True), db_session, "stopped"
        )
        assert port_reindex_in_progress(db_session)
        assert _beat(db_session, pair) == []

        # The swap promotes the new settings. They have a seed of the old progress.
        for settings_id, status in (
            (present_id, IndexModelStatus.PAST),
            (future_id, IndexModelStatus.PRESENT),
        ):
            row = db_session.get(SearchSettings, settings_id)
            assert row is not None
            row.status = status
            db_session.flush()
        db_session.commit()
        seed_id = _start_run(db_session, pair)
        mark_attempt_succeeded(seed_id, db_session)

        promoted = get_current_search_settings(db_session)
        assert promoted.id == future_id
        assert _beat(db_session, pair, promoted) == [True]
    finally:
        db_session.rollback()
        db_session.query(IndexAttempt).filter_by(search_settings_id=future_id).delete()
        db_session.query(SearchSettings).filter_by(id=future_id).delete()
        old = db_session.get(SearchSettings, present_id)
        assert old is not None
        old.status = IndexModelStatus.PRESENT
        db_session.commit()


def test_a_run_that_kills_its_worker_before_it_has_a_window_stops(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    statuses = []
    for _ in range(3):
        attempt_id = _start_run(db_session, pair)
        attempt = db_session.get(IndexAttempt, attempt_id)
        assert attempt is not None
        attempt.poll_range_start = attempt.poll_range_end = None
        db_session.commit()
        _check_heartbeats()
        statuses.append(_status(db_session, attempt_id))
    assert statuses == [
        IndexingStatus.INTERRUPTED,
        IndexingStatus.INTERRUPTED,
        IndexingStatus.FAILED,
    ]
    assert not _is_due(db_session, pair)


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_cancel_wins_over_a_stuck_conversion_chain(
    db_session: Session, pair: ConnectorCredentialPair, cancelled: bool
) -> None:
    attempt_id = _start_run(db_session, pair)
    attempt = db_session.get(IndexAttempt, attempt_id)
    assert attempt is not None
    attempt.uses_conversion_stage = True
    attempt.cancellation_requested = cancelled
    db_session.commit()

    with (
        patch.object(
            docprocessing_tasks,
            "check_conversion_chain",
            return_value=ConversionChainState.STUCK,
        ),
        patch.object(
            docprocessing_tasks,
            "incr_conversion_recovery_misses",
            return_value=CONVERSION_RECOVERY_MAX_MISSES,
        ),
    ):
        _check_heartbeats()

    assert _status(db_session, attempt_id) == (
        IndexingStatus.CANCELED if cancelled else IndexingStatus.FAILED
    )
    assert not _is_due(db_session, pair)


def test_clean_stops_do_not_count_as_crashes(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    def stop() -> None:
        mark_attempt_interrupted(_start_run(db_session, pair), db_session, "deploy")

    for _ in range(3):
        stop()
    assert _run_that_loses_its_worker(db_session, pair) == IndexingStatus.INTERRUPTED
    stop()
    assert _run_that_loses_its_worker(db_session, pair) == IndexingStatus.INTERRUPTED
    # Nor do they hide the crashes.
    stop()
    assert _run_that_loses_its_worker(db_session, pair) == IndexingStatus.FAILED


def test_a_complete_run_resets_the_count(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    for _ in range(2):
        _run_that_loses_its_worker(db_session, pair)
    mark_attempt_succeeded(_start_run(db_session, pair), db_session)
    assert not _is_due(db_session, pair)

    assert _run_that_loses_its_worker(db_session, pair) == IndexingStatus.INTERRUPTED


def test_a_cancel_wins_over_the_crash_limit(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    for _ in range(2):
        _run_that_loses_its_worker(db_session, pair)
    attempt_id = _start_run(db_session, pair)
    IndexingCoordination.request_cancellation__no_commit(db_session, attempt_id)
    db_session.commit()

    _check_heartbeats()

    assert _status(db_session, attempt_id) == IndexingStatus.CANCELED


def test_a_cancel_wins_over_a_killed_worker(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    attempt_id = _start_run(db_session, pair)
    IndexingCoordination.request_cancellation__no_commit(db_session, attempt_id)
    db_session.commit()

    _check_heartbeats()

    assert _status(db_session, attempt_id) == IndexingStatus.CANCELED
    assert not _is_due(db_session, pair)


def test_a_cancel_after_the_stop_of_a_full_run_is_refused(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    """The full run is owed again, so an accepted cancel would be lost."""
    attempt_id = _start_run(db_session, pair, from_beginning=True)
    lock = cc_pair_api.lock_connector_credential_pair_row

    def stopped_just_before(session: Session, cc_pair_id: int) -> Any:
        with get_session_with_current_tenant() as worker_session:
            mark_attempt_interrupted(attempt_id, worker_session, "deploy")
        return lock(session, cc_pair_id)

    with (
        patch.object(
            cc_pair_api, "verify_user_has_access_to_cc_pair", return_value=True
        ),
        patch.object(
            cc_pair_api, "lock_connector_credential_pair_row", stopped_just_before
        ),
        get_session_with_current_tenant() as api_session,
        pytest.raises(OnyxError, match="not running"),
    ):
        cc_pair_api.cancel_index_attempt(attempt_id, MagicMock(), api_session)

    attempt = db_session.get(IndexAttempt, attempt_id)
    db_session.refresh(attempt)
    assert attempt is not None
    assert attempt.status == IndexingStatus.INTERRUPTED
    assert not attempt.cancellation_requested


def test_a_backfill_keeps_its_own_retry_backoff(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    assert (
        _run_that_loses_its_worker(db_session, pair, is_backfill=True)
        == IndexingStatus.FAILED
    )
