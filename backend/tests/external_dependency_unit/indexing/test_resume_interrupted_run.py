"""An index run that a stopped or killed worker ended starts again by itself, also
for a connector without a refresh interval. A run that a person ended, and a run
that kills its worker each time, do not."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing import tasks as docprocessing_tasks
from onyx.background.celery.tasks.docprocessing.tasks import (
    _kickoff_indexing_tasks,
    validate_active_indexing_attempts,
)
from onyx.background.celery.tasks.docprocessing.utils import should_index
from onyx.background.indexing.checkpointing_utils import (
    get_latest_valid_checkpoint,
    save_checkpoint,
)
from onyx.connectors.mock_connector.connector import (
    MockConnector,
    MockConnectorCheckpoint,
)
from onyx.db.enums import ConnectorCredentialPairStatus, IndexingStatus
from onyx.db.index_attempt import (
    mark_attempt_canceled,
    mark_attempt_failed,
    mark_attempt_interrupted,
    mark_attempt_succeeded,
    mark_attempt_worker_lost,
)
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from onyx.redis.redis_pool import get_redis_client
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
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


@pytest.mark.parametrize("refresh_freq", [None, 30 * 24 * 60 * 60])
def test_a_stopped_run_is_due_at_once(
    db_session: Session, pair: ConnectorCredentialPair, refresh_freq: int | None
) -> None:
    pair.connector.refresh_freq = refresh_freq
    db_session.commit()

    mark_attempt_interrupted(_start_run(db_session, pair), db_session, "stopped")

    assert _is_due(db_session, pair)


def test_the_next_run_continues_at_the_checkpoint_of_a_killed_run(
    db_session: Session, pair: ConnectorCredentialPair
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
        attempt.poll_range_start = attempt.poll_range_end = None
        db_session.commit()
        mark_attempt_worker_lost(attempt_id, db_session, "task lost")
        assert _status(db_session, attempt_id) == IndexingStatus.INTERRUPTED
    assert _is_due(db_session, pair)

    # Nor does it count against the first run that loses its worker.
    assert _run_that_loses_its_worker(db_session, pair) == IndexingStatus.INTERRUPTED


@pytest.mark.parametrize("from_beginning", [False, True])
def test_an_interrupted_full_run_starts_from_the_beginning_again(
    db_session: Session, pair: ConnectorCredentialPair, from_beginning: bool
) -> None:
    """Its trigger is spent. A run of the changes only would succeed and hide the
    documents that the full run did not reach."""
    attempt_id = _start_run(db_session, pair, from_beginning=from_beginning)
    mark_attempt_interrupted(attempt_id, db_session, "stopped")

    with patch.object(
        docprocessing_tasks, "try_creating_docfetching_task", return_value=None
    ) as create:
        _kickoff_indexing_tasks(
            celery_app=MagicMock(),
            db_session=db_session,
            search_settings=get_current_search_settings(db_session),
            cc_pair_ids=[pair.id],
            secondary_index_building=False,
            redis_client=get_redis_client(),
            lock_beat=MagicMock(),
            tenant_id=get_current_tenant_id(),
        )

    create.assert_called_once()
    # celery_app, cc_pair, search_settings, reindex, ...
    assert create.call_args.args[3] is from_beginning


def test_a_complete_run_resets_the_count(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    for _ in range(2):
        _run_that_loses_its_worker(db_session, pair)
    mark_attempt_succeeded(_start_run(db_session, pair), db_session)
    assert not _is_due(db_session, pair)

    assert _run_that_loses_its_worker(db_session, pair) == IndexingStatus.INTERRUPTED


def test_a_failed_or_cancelled_run_stays_down(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    mark_attempt_failed(_start_run(db_session, pair), db_session, "bad config")
    assert not _is_due(db_session, pair)

    mark_attempt_canceled(_start_run(db_session, pair), db_session, "by a person")
    assert not _is_due(db_session, pair)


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


@pytest.mark.parametrize("killed", [False, True])
def test_a_cancel_wins_over_a_worker_that_stops(
    db_session: Session, pair: ConnectorCredentialPair, killed: bool
) -> None:
    attempt_id = _start_run(db_session, pair)
    IndexingCoordination.request_cancellation__no_commit(db_session, attempt_id)
    db_session.commit()

    if killed:
        _check_heartbeats()
    else:
        mark_attempt_interrupted(attempt_id, db_session, "stopped")

    assert _status(db_session, attempt_id) == IndexingStatus.CANCELED
    assert not _is_due(db_session, pair)


def test_a_paused_connector_waits(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    mark_attempt_interrupted(_start_run(db_session, pair), db_session, "stopped")
    pair.status = ConnectorCredentialPairStatus.PAUSED
    db_session.commit()
    assert not _is_due(db_session, pair)

    pair.status = ConnectorCredentialPairStatus.ACTIVE
    db_session.commit()
    assert _is_due(db_session, pair)


def test_a_backfill_keeps_its_own_retry_backoff(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    assert (
        _run_that_loses_its_worker(db_session, pair, is_backfill=True)
        == IndexingStatus.FAILED
    )
