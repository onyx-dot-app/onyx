from collections.abc import Generator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.models import IndexModelStatus, SearchSettings


@pytest.fixture(autouse=True)
def restore_search_settings(db_session: Session) -> Generator[None, None, None]:
    """Put the search settings rows back after each test. These tests make a
    row for a test index the current one. Tests from other directories share
    the session, and they write to the index of the current settings."""
    before = {row.id: row.status for row in db_session.scalars(select(SearchSettings))}
    yield
    db_session.rollback()
    rows = list(db_session.scalars(select(SearchSettings)))
    # Unique indexes allow one FUTURE row, so free each status before a row
    # takes it back: delete the new rows, then demote, then promote.
    for row in rows:
        if row.id not in before:
            db_session.delete(row)
    db_session.flush()
    kept = [row for row in rows if row.id in before]
    for wants_past in (True, False):
        for row in kept:
            if (before[row.id] == IndexModelStatus.PAST) == wants_past:
                row.status = before[row.id]
        db_session.flush()
    db_session.commit()
