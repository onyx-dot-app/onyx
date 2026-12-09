"""add partial index on staged connector files

Revision ID: 90dceb6cd426
Revises: bcf79eb7d0a8
Create Date: 2026-10-05 18:50:25.192848

Only staged connector uploads carry the staged_for_cc_pair_id key, so the index
stays small and the hourly staged-file cleanup does not scan the whole table.

file_record can be large and takes writes on every upload, so the index is
built CONCURRENTLY, as in e0ea2ae62e51: commit the migration transaction, then
run the DDL on a dedicated AUTOCOMMIT connection. That connection does not get
the migration connection's search_path, so the statements name the schema.

An empty file_record, as in a new tenant schema, gets a plain build in the
migration transaction instead. A concurrent build waits for every older
transaction in the database, which is slow on a busy shared database.
(1) The plain build runs only when file_record has no rows. (2) Uploads write
file_record; with no rows, the build holds its lock for milliseconds. (3) The
migration runs once per tenant schema, and the plain build does not wait for
the transactions of other schemas.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_catalog import table_is_empty
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "90dceb6cd426"
down_revision = "bcf79eb7d0a8"
branch_labels = None
depends_on = None

_INDEX_NAME = "ix_file_record_staged_connector_files"


def _index_state(conn: sa.engine.Connection, schema: str) -> bool | None:
    """None if the index does not exist, else pg_index.indisvalid. A failed
    concurrent build leaves an INVALID index."""
    row = conn.execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i "
            "WHERE i.indexrelid = to_regclass(:qualified_name)"
        ),
        {"qualified_name": f'"{schema}"."{_INDEX_NAME}"'},
    ).one_or_none()
    return row[0] if row is not None else None


def _release_migration_snapshot() -> tuple[sa.engine.Connection, str]:
    """Commits the migration transaction and returns (bind, tenant schema)."""
    bind = op.get_bind()
    schema = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    bind.commit()
    return bind, schema


def _build_index_in_transaction(bind: sa.engine.Connection) -> None:
    schema = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    state = _index_state(bind, schema)
    if state is True:
        return
    if state is False:
        op.drop_index(_INDEX_NAME, "file_record")
    op.create_index(  # migration-design: allow blocking-index - runs only when file_record has no rows
        _INDEX_NAME,
        "file_record",
        ["created_at"],
        postgresql_where=sa.text("file_metadata ? 'staged_for_cc_pair_id'"),
    )


def upgrade() -> None:
    bind = op.get_bind()
    if table_is_empty(bind, "file_record"):
        with_bounded_lock_wait(
            bind, lambda: _build_index_in_transaction(bind), f"Create {_INDEX_NAME}"
        )
        return

    bind, schema = _release_migration_snapshot()

    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        state = _index_state(conn, schema)
        if state is True:
            return
        if state is False:
            conn.exec_driver_sql(f'DROP INDEX CONCURRENTLY "{schema}"."{_INDEX_NAME}"')
        conn.exec_driver_sql(
            f'CREATE INDEX CONCURRENTLY "{_INDEX_NAME}" '
            f'ON "{schema}".file_record (created_at) '
            "WHERE file_metadata ? 'staged_for_cc_pair_id'"
        )


def downgrade() -> None:
    bind, schema = _release_migration_snapshot()

    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        if _index_state(conn, schema) is None:
            return
        conn.exec_driver_sql(f'DROP INDEX CONCURRENTLY "{schema}"."{_INDEX_NAME}"')
