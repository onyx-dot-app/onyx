"""add index on chat_message chat_session_id

Revision ID: f57f35403f6c
Revises: e0ea2ae62e51
Create Date: 2026-07-24 21:58:22.690097

Adds a btree index on chat_message (chat_session_id). Every session-scoped
message lookup (chat history replay, the failed-session check behind
get_chat_sessions_by_user, retention/GC deletes and the cascade delete of a
chat_session's messages) filters on this column; without the index each of
those is a sequential scan over chat_message (see #9802, which had to rewrite
a correlated EXISTS into a two-step Python filter for exactly this reason).

chat_message is hot (every chat turn inserts rows), so the index is built
CONCURRENTLY. That cannot run inside a transaction, and
op.get_context().autocommit_block() is unusable with this project's env.py:
the async connection autobegins a transaction when env.py sets search_path, so
alembic treats the transaction as externally managed and asserts. Instead we
commit the migration connection's transaction (also required so CONCURRENTLY
doesn't wait forever on our own snapshot) and run the DDL on a dedicated
AUTOCOMMIT connection. A fresh connection does not inherit the migration
connection's per-tenant search_path, so all statements schema-qualify using
current_schema() read from the migration connection.

An empty chat_message, as in a new tenant schema, gets a plain build in the
migration transaction instead. A concurrent build waits for every older
transaction in the database, which is slow on a busy shared database.
(1) The plain build runs only when chat_message has no rows. (2) Every chat
turn writes chat_message; with no rows, the build holds its lock for
milliseconds. (3) The migration runs once per tenant schema, and the plain
build does not wait for the transactions of other schemas.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_catalog import table_is_empty
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "f57f35403f6c"
down_revision = "e0ea2ae62e51"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_chat_message_chat_session_id"


def _index_state(conn: sa.engine.Connection, schema: str) -> bool | None:
    """None if the index doesn't exist, otherwise pg_index.indisvalid.

    A failed CREATE INDEX CONCURRENTLY leaves an INVALID index behind, which
    IF NOT EXISTS / a plain existence check would mistake for a finished build.
    """
    row = conn.execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i "
            "WHERE i.indexrelid = to_regclass(:qualified_name)"
        ),
        {"qualified_name": f'"{schema}"."{INDEX_NAME}"'},
    ).one_or_none()
    return row[0] if row is not None else None


def _release_migration_snapshot() -> tuple[sa.engine.Connection, str]:
    """Commit the migration txn and return (bind, current tenant schema)."""
    bind = op.get_bind()
    schema = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    # The next statement autobegins a transaction, which env.py starts with
    # the tenant search_path; env.py commits it at the end of the schema's run.
    bind.commit()
    return bind, schema


def _build_index_in_transaction(bind: sa.engine.Connection) -> None:
    schema = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    state = _index_state(bind, schema)
    if state is True:
        return
    if state is False:
        op.drop_index(INDEX_NAME, "chat_message")
    op.create_index(  # migration-design: allow blocking-index - runs only when chat_message has no rows
        INDEX_NAME, "chat_message", ["chat_session_id"]
    )


def upgrade() -> None:
    bind = op.get_bind()
    if table_is_empty(bind, "chat_message"):
        with_bounded_lock_wait(
            bind, lambda: _build_index_in_transaction(bind), f"Create {INDEX_NAME}"
        )
        return

    bind, schema = _release_migration_snapshot()

    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        state = _index_state(conn, schema)
        if state is True:
            return
        if state is False:
            conn.exec_driver_sql(f'DROP INDEX CONCURRENTLY "{schema}"."{INDEX_NAME}"')
        conn.exec_driver_sql(
            f'CREATE INDEX CONCURRENTLY "{INDEX_NAME}" '
            f'ON "{schema}".chat_message (chat_session_id)'
        )


def downgrade() -> None:
    bind, schema = _release_migration_snapshot()

    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        if _index_state(conn, schema) is None:
            return
        conn.exec_driver_sql(f'DROP INDEX CONCURRENTLY "{schema}"."{INDEX_NAME}"')
