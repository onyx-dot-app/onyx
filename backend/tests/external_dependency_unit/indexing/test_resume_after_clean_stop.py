"""An index run that a stopped worker ended starts again by itself for a connector
without a refresh interval, and continues at its checkpoint."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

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
from onyx.db.index_attempt import mark_attempt_interrupted
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
)

_NOW = datetime.now(timezone.utc)
_WINDOW = (_NOW - timedelta(days=30), _NOW - timedelta(hours=3))
_DAY_S = 24 * 60 * 60


@pytest.fixture
def pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    cc_pair = make_cc_pair(db_session)
    try:
        yield cc_pair
    finally:
        cleanup_cc_pair_and_attempts(db_session, cc_pair)


def _add_run(
    db_session: Session,
    pair: ConnectorCredentialPair,
    status: IndexingStatus = IndexingStatus.IN_PROGRESS,
    *,
    from_beginning: bool = False,
) -> IndexAttempt:
    attempt = IndexAttempt(
        connector_credential_pair_id=pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        from_beginning=from_beginning,
        status=status,
        poll_range_start=_WINDOW[0],
        poll_range_end=_WINDOW[1],
    )
    db_session.add(attempt)
    db_session.commit()
    return attempt


def _is_due(db_session: Session, pair: ConnectorCredentialPair) -> bool:
    db_session.expire_all()
    return should_index(
        pair, get_current_search_settings(db_session), False, db_session
    )


def test_a_stopped_run_starts_again_at_its_checkpoint(
    db_session: Session,
    pair: ConnectorCredentialPair,
    initialize_file_store: None,  # noqa: ARG001
) -> None:
    attempt = _add_run(db_session, pair)
    save_checkpoint(
        db_session,
        attempt.id,
        MockConnectorCheckpoint(has_more=True, last_document_id="doc-41"),
    )

    mark_attempt_interrupted(attempt.id, db_session, "deploy")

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


@pytest.mark.parametrize(
    "status",
    [
        IndexingStatus.SUCCESS,
        IndexingStatus.COMPLETED_WITH_ERRORS,
        IndexingStatus.FAILED,
        IndexingStatus.CANCELED,
    ],
)
def test_a_run_that_ended_in_another_way_stays_ended(
    db_session: Session, pair: ConnectorCredentialPair, status: IndexingStatus
) -> None:
    _add_run(db_session, pair, status)
    assert not _is_due(db_session, pair)


def test_a_cancel_wins_over_the_stop(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    attempt = _add_run(db_session, pair)
    attempt.cancellation_requested = True
    db_session.commit()

    mark_attempt_interrupted(attempt.id, db_session, "deploy")

    db_session.refresh(attempt)
    assert attempt.status == IndexingStatus.CANCELED
    assert not _is_due(db_session, pair)


def test_a_cancelled_run_that_an_older_worker_stopped_stays_ended(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    """A worker of the release before did not look at the cancel."""
    attempt = _add_run(db_session, pair, IndexingStatus.INTERRUPTED)
    attempt.cancellation_requested = True
    db_session.commit()
    assert not _is_due(db_session, pair)


def test_a_stopped_full_reindex_stays_ended(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    _add_run(db_session, pair, IndexingStatus.INTERRUPTED, from_beginning=True)
    assert not _is_due(db_session, pair)


def test_a_paused_connector_waits(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    _add_run(db_session, pair, IndexingStatus.INTERRUPTED)
    pair.status = ConnectorCredentialPairStatus.PAUSED
    db_session.commit()
    assert not _is_due(db_session, pair)


def test_a_connector_with_an_interval_waits_for_it_as_before(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    pair.connector.refresh_freq = _DAY_S
    attempt = _add_run(db_session, pair, IndexingStatus.INTERRUPTED)
    assert not _is_due(db_session, pair)

    attempt.time_updated = _NOW - timedelta(days=2)
    db_session.commit()
    assert _is_due(db_session, pair)
