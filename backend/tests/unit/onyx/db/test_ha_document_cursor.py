from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from onyx.db.document import _apply_last_updated_cursor_filter
from onyx.db.models import Document


@pytest.mark.parametrize("is_ascending", [True, False])
def test_a_cursor_with_no_last_synced_builds_a_query(is_ascending: bool) -> None:
    """A document that was never synced gives a cursor with no last_synced.
    The next page must not compare last_synced with NULL."""
    stmt = _apply_last_updated_cursor_filter(
        select(Document.id),
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        None,
        "doc-1",
        is_ascending,
    )

    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "document.last_synced IS NULL" in sql
