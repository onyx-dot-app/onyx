from collections.abc import Generator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.models import SearchSettings


@pytest.fixture(autouse=True)
def restore_search_settings(db_session: Session) -> Generator[None, None, None]:
    """Put the search settings rows back after each test. These tests make a
    row for a test index the current one. Tests from other directories share
    the session, and they write to the index of the current settings."""
    before = {row.id: row.status for row in db_session.scalars(select(SearchSettings))}
    yield
    db_session.rollback()
    for row in db_session.scalars(select(SearchSettings)):
        if row.id in before:
            row.status = before[row.id]
        else:
            db_session.delete(row)
    db_session.commit()
