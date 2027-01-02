"""A pause that lands while the indexing beat finishes an attempt stays. The
attempt shows as finished before the beat advances the pair's status, so an
admin can pause the pair between the two."""

from collections.abc import Generator
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing import tasks
from onyx.db.connector_credential_pair import update_connector_credential_pair_from_id
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ConnectorCredentialPairStatus, IndexingStatus
from onyx.db.indexing_coordination import CoordinationStatus
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)


@pytest.fixture
def attempt(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[IndexAttempt, None, None]:
    pair = make_cc_pair(db_session)
    made = IndexAttempt(
        connector_credential_pair_id=pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        from_beginning=False,
        status=IndexingStatus.IN_PROGRESS,
        celery_task_id="pause-during-completion",
    )
    db_session.add(made)
    db_session.commit()
    yield made
    db_session.rollback()
    db_session.query(IndexAttempt).filter(
        IndexAttempt.connector_credential_pair_id == pair.id
    ).delete(synchronize_session=False)
    db_session.commit()
    cleanup_cc_pair(db_session, pair)


def _set_status(cc_pair_id: int, status: ConnectorCredentialPairStatus) -> None:
    with get_session_with_current_tenant() as other_session:
        update_connector_credential_pair_from_id(
            other_session, cc_pair_id, status=status
        )


def _stored_status(cc_pair_id: int) -> ConnectorCredentialPairStatus:
    with get_session_with_current_tenant() as other_session:
        return other_session.scalars(
            select(ConnectorCredentialPair.status).where(
                ConnectorCredentialPair.id == cc_pair_id
            )
        ).one()


def _complete(attempt_id: int) -> None:
    tasks.check_indexing_completion(
        attempt_id,
        CoordinationStatus(
            found=True,
            total_batches=0,
            completed_batches=0,
            total_failures=0,
            total_docs=0,
            total_chunks=0,
        ),
        MagicMock(),
        POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
    )


@pytest.mark.parametrize("pause", [True, False])
def test_a_pause_after_the_attempt_succeeds_stays(
    attempt: IndexAttempt, monkeypatch: pytest.MonkeyPatch, pause: bool
) -> None:
    cc_pair_id = attempt.connector_credential_pair_id
    _set_status(cc_pair_id, ConnectorCredentialPairStatus.INITIAL_INDEXING)

    # Runs after the beat committed SUCCESS and read the pair.
    def pause_now(**_kwargs: object) -> None:
        if pause:
            _set_status(cc_pair_id, ConnectorCredentialPairStatus.PAUSED)

    monkeypatch.setattr(tasks, "on_index_attempt_status_change", pause_now)

    _complete(attempt.id)

    assert _stored_status(cc_pair_id) == (
        ConnectorCredentialPairStatus.PAUSED
        if pause
        else ConnectorCredentialPairStatus.ACTIVE
    )


def test_a_pause_before_the_first_progress_check_stays(
    attempt: IndexAttempt, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    cc_pair_id = attempt.connector_credential_pair_id
    _set_status(cc_pair_id, ConnectorCredentialPairStatus.SCHEDULED)
    db_session.expire_all()
    read_pair = tasks.get_connector_credential_pair_from_id

    def read_then_pause(
        session: Session, pair_id: int
    ) -> ConnectorCredentialPair | None:
        cc_pair = read_pair(session, pair_id)
        _set_status(cc_pair_id, ConnectorCredentialPairStatus.PAUSED)
        return cc_pair

    monkeypatch.setattr(tasks, "get_connector_credential_pair_from_id", read_then_pause)
    monkeypatch.setattr(tasks, "check_indexing_completion", MagicMock())

    tasks.monitor_indexing_attempt_progress(
        attempt, POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE, db_session
    )

    assert _stored_status(cc_pair_id) == ConnectorCredentialPairStatus.PAUSED
