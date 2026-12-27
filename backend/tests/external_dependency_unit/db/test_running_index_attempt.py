"""has_running_index_attempt sees an unfinished attempt updated within the
window, and not a stale or finished one."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from onyx.db.enums import IndexingStatus
from onyx.db.index_attempt import has_running_index_attempt
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)


@pytest.fixture
def pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    cc_pair = make_cc_pair(db_session)
    try:
        yield cc_pair
    finally:
        db_session.rollback()
        db_session.execute(
            delete(IndexAttempt).where(
                IndexAttempt.connector_credential_pair_id == cc_pair.id
            )
        )
        db_session.commit()
        cleanup_cc_pair(db_session, cc_pair)


def _attempt(
    db_session: Session,
    pair: ConnectorCredentialPair,
    status: IndexingStatus,
    updated: datetime,
) -> None:
    row = IndexAttempt(
        connector_credential_pair_id=pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        status=status,
        from_beginning=False,
    )
    db_session.add(row)
    db_session.flush()
    db_session.execute(
        update(IndexAttempt)
        .where(IndexAttempt.id == row.id)
        .values(time_updated=updated)
    )
    db_session.commit()


@pytest.mark.parametrize(
    ("status", "age", "running"),
    [
        (IndexingStatus.IN_PROGRESS, timedelta(minutes=1), True),
        (IndexingStatus.NOT_STARTED, timedelta(minutes=1), True),
        (IndexingStatus.IN_PROGRESS, timedelta(hours=2), False),
        (IndexingStatus.SUCCESS, timedelta(minutes=1), False),
    ],
)
def test_sees_only_recent_unfinished_attempts(
    db_session: Session,
    pair: ConnectorCredentialPair,
    status: IndexingStatus,
    age: timedelta,
    running: bool,
) -> None:
    now = datetime.now(timezone.utc)
    window = now - timedelta(hours=1)
    assert not has_running_index_attempt(db_session, window)

    _attempt(db_session, pair, status, now - age)

    assert has_running_index_attempt(db_session, window) is running
