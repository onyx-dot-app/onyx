"""Add execution metadata and child-session links.

Revision ID: 9d8f310ac672
Revises: 6b4e821c0a93

The indexes are built CONCURRENTLY and the foreign keys validated after a
commit, on an AUTOCOMMIT connection. When chat_session and chat_message are
empty, as in a new tenant schema, the indexes are built plainly and the foreign
keys validated in the migration transaction instead. A concurrent build waits
for every older transaction in the database, which is slow on a busy shared
database. (1) The plain build runs only when both tables have no rows. (2) The
chat endpoints write both tables; with no rows, the build holds its locks for
milliseconds. (3) The migration runs once per tenant schema, and the plain
build does not wait for the transactions of other schemas.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_catalog import column_names
from onyx.db.engine.migration_catalog import table_is_empty
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "9d8f310ac672"
down_revision = "6b4e821c0a93"
branch_labels = None
depends_on = None

# Match the existing concurrent-index migration; a retry repairs invalid indexes.
LOCK_TIMEOUT = "60s"

# (index, table, column) for each index that this revision builds.
_INDEXES = (
    ("ix_chat_session_spawned_by_message_id", "chat_session", "spawned_by_message_id"),
    ("ix_chat_message_invoking_tool_call_id", "chat_message", "invoking_tool_call_id"),
)
# (table, constraint) for each foreign key that this revision validates.
_FOREIGN_KEYS = (
    ("chat_session", "fk_chat_session_spawned_by_message"),
    ("chat_message", "fk_chat_message_invocation"),
)


def _index_state(conn: sa.engine.Connection, qualified_name: str) -> bool | None:
    """An interrupted concurrent build can leave an invalid index."""
    return conn.execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i "
            "WHERE i.indexrelid = to_regclass(:qualified_name)"
        ),
        {"qualified_name": qualified_name},
    ).scalar_one_or_none()


def upgrade() -> None:
    bind = op.get_bind()
    schema: str = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    # The metadata phase commits together; the invocation column identifies a retry.
    if "invoking_tool_call_id" not in column_names(bind, "chat_message", schema):
        _add_execution_metadata()
    if table_is_empty(bind, "chat_session") and table_is_empty(bind, "chat_message"):
        with_bounded_lock_wait(
            bind,
            lambda: _build_indexes_and_validate_in_transaction(bind, schema),
            "Create the execution metadata indexes",
        )
        return
    # Release DDL locks and our snapshot before concurrent index construction.
    # env.py owns the transaction, so Alembic's autocommit_block cannot be used.
    bind.commit()
    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        # A plain SET outlives the transaction on this connection. Reset it so a
        # pooled connection does not carry the timeout to its next user.
        try:
            _build_indexes_and_validate(conn, schema)
        finally:
            conn.exec_driver_sql("RESET lock_timeout")


def _build_indexes_and_validate_in_transaction(
    bind: sa.engine.Connection, schema: str
) -> None:
    quoted_schema = bind.dialect.identifier_preparer.quote_identifier(schema)
    for name, table, column in _INDEXES:
        state = _index_state(bind, f'{quoted_schema}."{name}"')
        if state is True:
            continue
        if state is False:
            op.drop_index(name, table)
        op.create_index(
            name, table, [column]
        )  # migration-design: allow blocking-index - runs only when chat_session and chat_message have no rows
    for table, constraint in _FOREIGN_KEYS:
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {constraint}")


def _build_indexes_and_validate(conn: sa.engine.Connection, schema: str) -> None:
    quoted_schema = conn.dialect.identifier_preparer.quote_identifier(schema)
    for name, statement in (
        (
            "ix_chat_session_spawned_by_message_id",
            'CREATE INDEX CONCURRENTLY "ix_chat_session_spawned_by_message_id" '
            f"ON {quoted_schema}.chat_session (spawned_by_message_id)",
        ),
        (
            "ix_chat_message_invoking_tool_call_id",
            'CREATE INDEX CONCURRENTLY "ix_chat_message_invoking_tool_call_id" '
            f"ON {quoted_schema}.chat_message (invoking_tool_call_id)",
        ),
    ):
        qualified_name = f'{quoted_schema}."{name}"'
        state = _index_state(conn, qualified_name)
        if state is True:
            continue
        if state is False:
            conn.exec_driver_sql(f"DROP INDEX CONCURRENTLY {qualified_name}")
        conn.exec_driver_sql(statement)

    # Validate only after releasing the initial ALTER TABLE locks.
    for table, constraint in _FOREIGN_KEYS:
        conn.exec_driver_sql(
            f"ALTER TABLE {quoted_schema}.{table} VALIDATE CONSTRAINT {constraint}"
        )


def _add_execution_metadata() -> None:
    op.alter_column("tool_call", "tool_id", existing_type=sa.Integer(), nullable=True)
    op.add_column(
        "chat_session", sa.Column("spawned_by_message_id", sa.Integer(), nullable=True)
    )
    op.add_column("chat_session", sa.Column("agent_name", sa.String(), nullable=True))
    op.add_column(
        "chat_session",
        sa.Column("restoration_config", postgresql.JSONB(), nullable=True),
    )
    op.create_foreign_key(
        "fk_chat_session_spawned_by_message",
        "chat_session",
        "chat_message",
        ["spawned_by_message_id"],
        ["id"],
        ondelete="CASCADE",
        postgresql_not_valid=True,
    )
    for column in (
        sa.Column("response_status", sa.String(), nullable=True),
        sa.Column("response_failure", postgresql.JSONB(), nullable=True),
        sa.Column("invoking_tool_call_id", sa.Integer(), nullable=True),
    ):
        op.add_column("chat_message", column)
    op.create_foreign_key(
        "fk_chat_message_invocation",
        "chat_message",
        "tool_call",
        ["invoking_tool_call_id"],
        ["id"],
        # Child-session cascades must finish before checking invocation provenance.
        deferrable=True,
        initially="DEFERRED",
        postgresql_not_valid=True,
    )
    for column in (
        sa.Column("operation_status", sa.String(), nullable=True),
        sa.Column("result", postgresql.JSONB(), nullable=True),
    ):
        op.add_column("tool_call", column)


def downgrade() -> None:
    # The public answer projections remain readable by the original schema.
    op.execute("""
        UPDATE tool_call SET tool_call_response = result->>'content'
        WHERE result IS NOT NULL AND result <> 'null'::jsonb
    """)
    op.execute("DELETE FROM chat_session WHERE spawned_by_message_id IS NOT NULL")
    op.execute("DELETE FROM tool_call WHERE tool_id IS NULL")
    op.execute("SET CONSTRAINTS fk_chat_message_invocation IMMEDIATE")
    op.alter_column("tool_call", "tool_id", existing_type=sa.Integer(), nullable=False)
    for column in (
        "response_status",
        "response_failure",
        "invoking_tool_call_id",
    ):
        op.drop_column("chat_message", column)
    for column in (
        "spawned_by_message_id",
        "agent_name",
        "restoration_config",
    ):
        op.drop_column("chat_session", column)
    for column in (
        "operation_status",
        "result",
    ):
        op.drop_column("tool_call", column)
