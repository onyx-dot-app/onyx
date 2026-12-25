"""Postgres looks for the rows that point to each deleted row. A foreign key
without an index makes that lookup scan the whole table, once per deleted row,
so chat retention and user deletes slow down as the tables grow."""

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

# A partial index serves the lookup only when it leaves out nothing but NULL.
_UNINDEXED_FOREIGN_KEYS = text("""
    SELECT c.conrelid::regclass::text || '.' || a.attname
    FROM pg_constraint c
    JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
    WHERE c.contype = 'f'
      AND c.confrelid = to_regclass(:table)
      AND NOT EXISTS (
          SELECT 1 FROM pg_index i
          WHERE i.indrelid = c.conrelid
            AND i.indisvalid
            AND i.indkey[0] = c.conkey[1]
            AND (
                i.indpred IS NULL
                OR pg_get_expr(i.indpred, i.indrelid)
                    = format('(%I IS NOT NULL)', a.attname)
            )
      )
    ORDER BY 1
""")


@pytest.mark.parametrize(
    "table", ["chat_session", "chat_message", "tool_call", "search_doc"]
)
def test_every_foreign_key_to_a_chat_table_has_an_index(
    db_session: Session, table: str
) -> None:
    unindexed = db_session.scalars(_UNINDEXED_FOREIGN_KEYS, {"table": table}).all()
    assert unindexed == []
