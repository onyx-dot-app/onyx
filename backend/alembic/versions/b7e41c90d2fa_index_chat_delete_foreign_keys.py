"""index the foreign keys that a chat delete checks

When Postgres deletes a chat, a message, a tool call or a search doc, it looks
for the rows that point to it. Without an index on the foreign key it scans the
whole table for each deleted row. chat_message points to itself twice, so each
deleted message scanned chat_message two times. Chat retention, a hard chat
delete and a user delete all delete messages.

A NULL reference never matches that lookup. The columns that are often NULL get
a partial index without those rows.

Each index is built on its own, with a commit before the first one and after
each one. The migration then never holds a lock on one table while it waits for
another. Chat turns and deletes write these tables in different orders, and a
transaction that kept the locks of all builds could deadlock with them. The
commits make the earlier revisions of the run permanent, so a retry keeps each
valid index and continues.

Build method, for each table by its size:

- A table under 128 MB gets a plain build in with_bounded_lock_wait. Writes to
  that table wait for the build, which takes less than a second. Normal tenant
  schemas take this path. A concurrent build would wait for the older
  transactions of all schemas in the database, for each index of each schema.
- A larger table gets a concurrent build on an AUTOCOMMIT connection. A large
  self-hosted deployment can hold tens of millions of rows in chat_message,
  tool_call and the search doc links. Every chat turn writes them, so users
  would notice a blocked write.

The concurrent statements name the schema and use no session setting, because
PgBouncer transaction pooling can run each one on another server connection.
They need no lock_timeout: their SHARE UPDATE EXCLUSIVE lock blocks no reads or
writes, also while it waits.

chat_feedback, document_retrieval_feedback and memory_line_source grow only when
a user rates an answer or a chat saves a memory, so they normally stay small.

An interrupted concurrent build leaves an INVALID index. A retry drops it and
builds it again.

Revision ID: b7e41c90d2fa
Revises: 6df789784adb
Create Date: 2026-12-25 09:00:00.000000

"""

from functools import partial

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "b7e41c90d2fa"
down_revision = "6df789784adb"
branch_labels = None
depends_on = None

PLAIN_BUILD_MAX_BYTES = 128 * 1024 * 1024

# (table, column, whether the index leaves out NULL)
_INDEXES = (
    ("chat_message", "latest_child_message_id", True),
    ("chat_message", "preferred_response_id", True),
    ("tool_call", "chat_session_id", False),
    ("tool_call", "parent_tool_call_id", True),
    ("chat_message__search_doc", "search_doc_id", False),
    ("tool_call__search_doc", "search_doc_id", False),
    ("chat_feedback", "chat_message_id", False),
    ("document_retrieval_feedback", "chat_message_id", False),
    ("memory_line_source", "chat_session_id", False),
)


def _index_state(conn: sa.engine.Connection, qualified_name: str) -> bool | None:
    """None when the index does not exist, otherwise pg_index.indisvalid."""
    return conn.execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i "
            "WHERE i.indexrelid = to_regclass(:qualified_name)"
        ),
        {"qualified_name": qualified_name},
    ).scalar_one_or_none()


def _table_bytes(bind: sa.engine.Connection, table: str) -> int:
    return bind.execute(
        sa.text("SELECT pg_relation_size(to_regclass(:table))"), {"table": table}
    ).scalar_one()


def _build_plain(
    bind: sa.engine.Connection, table: str, column: str, skip_null: bool
) -> None:
    name = f"ix_{table}_{column}"
    state = _index_state(bind, name)
    if state is True:
        return
    if state is False:
        op.drop_index(name, table)
    op.create_index(  # migration-design: allow blocking-index - table under 128 MB (chat_message: about 100k rows); written by chat turns, chat deletes, answer feedback and memory saves
        name,
        table,
        [column],
        postgresql_where=sa.text(f"{column} IS NOT NULL") if skip_null else None,
    )


def _build_concurrently(
    bind: sa.engine.Connection,
    quoted_schema: str,
    table: str,
    column: str,
    skip_null: bool,
) -> None:
    name = f"ix_{table}_{column}"
    qualified_name = f"{quoted_schema}.{name}"
    where = f" WHERE {column} IS NOT NULL" if skip_null else ""
    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        state = _index_state(conn, qualified_name)
        if state is True:
            return
        if state is False:
            conn.exec_driver_sql(f"DROP INDEX CONCURRENTLY {qualified_name}")
        conn.exec_driver_sql(
            f"CREATE INDEX CONCURRENTLY {name} "
            f"ON {quoted_schema}.{table} ({column}){where}"
        )


def _release_migration_locks() -> tuple[sa.engine.Connection, str]:
    """Commits the migration transaction and returns (bind, quoted schema)."""
    bind = op.get_bind()
    schema: str = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    bind.commit()
    return bind, bind.dialect.identifier_preparer.quote_identifier(schema)


def upgrade() -> None:
    bind, quoted_schema = _release_migration_locks()
    for table, column, skip_null in _INDEXES:
        if _table_bytes(bind, table) > PLAIN_BUILD_MAX_BYTES:
            bind.commit()
            _build_concurrently(bind, quoted_schema, table, column, skip_null)
            continue
        with_bounded_lock_wait(
            bind,
            partial(_build_plain, bind, table, column, skip_null),
            f"Building ix_{table}_{column}",
        )
        bind.commit()


def downgrade() -> None:
    bind, quoted_schema = _release_migration_locks()
    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        for table, column, _ in reversed(_INDEXES):
            conn.exec_driver_sql(
                f"DROP INDEX CONCURRENTLY IF EXISTS {quoted_schema}.ix_{table}_{column}"
            )
