"""Record the group sync attempt that last confirmed each external group row.

Revision ID: 4f5b64640f69
Revises: c7483751bdac

Group sync replaces the `stale` flag with `last_seen_attempt_id`. The sync no
longer sets `stale` on every row of a cc-pair in one UPDATE, which ran past a
60s statement_timeout on a large Google Drive cc-pair. The `stale` columns
stay, so that workers of the previous release can still write them during the
deploy. Their server default (from 58c50ef19f08) fills them for the current
code, which does not write them. A later revision drops them.

Index questions:
(1) user__external_user_group_id holds one row per user per group per cc-pair.
    Google Drive writes a row for each member of each shared folder, so one
    cc-pair can hold tens of millions of rows. public_external_user_group holds
    one row per public group, at most some thousands.
(2) Group sync writes both tables, and the ACL reads at query time read them.
    A blocked group sync write is not visible to users, but a long build on the
    large table also blocks the reads behind its lock.
(3) The revision runs once per tenant schema. Tenant schemas where
    user__external_user_group_id is empty get a plain build in the migration
    transaction, so they do not wait for the transactions of other schemas.
"""

from collections.abc import Callable

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_catalog import column_names
from onyx.db.engine.migration_catalog import index_names
from onyx.db.engine.migration_catalog import table_is_empty
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "4f5b64640f69"
down_revision = "c7483751bdac"
branch_labels = None
depends_on = None

# Match the existing concurrent-index migrations; a retry repairs invalid indexes.
LOCK_TIMEOUT = "60s"

_USER_TABLE = "user__external_user_group_id"
_PUBLIC_TABLE = "public_external_user_group"
_COLUMN = "last_seen_attempt_id"
_USER_INDEX = "ix_user_external_group_cc_pair_last_seen"
_PUBLIC_INDEX = "ix_public_external_group_cc_pair_last_seen"
# The names that 58c50ef19f08 gave the indexes. The model used other names.
_OLD_USER_INDEXES = (
    ("ix_user__external_user_group_id_cc_pair_id_stale", ("cc_pair_id", "stale")),
    ("ix_user__external_user_group_id_stale", ("stale",)),
)
_OLD_PUBLIC_INDEXES = (
    ("ix_public_external_user_group_cc_pair_id_stale", ("cc_pair_id", "stale")),
    ("ix_public_external_user_group_stale", ("stale",)),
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


def _build_concurrently(
    conn: sa.engine.Connection,
    schema: str,
    name: str,
    table: str,
    columns: tuple[str, ...],
) -> None:
    """Builds the index unless a valid one exists. Rebuilds an invalid index
    that an interrupted build left."""
    quoted_schema = conn.dialect.identifier_preparer.quote_identifier(schema)
    qualified_name = f'{quoted_schema}."{name}"'
    state = _index_state(conn, qualified_name)
    if state is True:
        return
    if state is False:
        conn.exec_driver_sql(f"DROP INDEX CONCURRENTLY {qualified_name}")
    conn.exec_driver_sql(
        f'CREATE INDEX CONCURRENTLY "{name}" '
        f"ON {quoted_schema}.{table} ({', '.join(columns)})"
    )


def _on_autocommit_connection(
    bind: sa.engine.Connection, change: Callable[[sa.engine.Connection], None]
) -> None:
    # Release DDL locks and our snapshot before concurrent index work.
    # env.py owns the transaction, so Alembic's autocommit_block cannot be used.
    bind.commit()
    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        # A plain SET outlives the transaction on this connection. Reset it so a
        # pooled connection does not carry the timeout to its next user.
        try:
            change(conn)
        finally:
            conn.exec_driver_sql("RESET lock_timeout")


def upgrade() -> None:
    bind = op.get_bind()
    schema: str = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    with_bounded_lock_wait(
        bind,
        lambda: _add_columns_and_public_index(bind, schema),
        "Add the last seen attempt columns",
    )
    if table_is_empty(bind, _USER_TABLE):
        with_bounded_lock_wait(
            bind,
            lambda: _swap_user_indexes_in_transaction(bind, schema),
            "Replace the user external group stale indexes",
        )
        return
    _on_autocommit_connection(
        bind, lambda conn: _swap_user_indexes_concurrently(conn, schema)
    )


def _add_columns_and_public_index(bind: sa.engine.Connection, schema: str) -> None:
    for table in (_USER_TABLE, _PUBLIC_TABLE):
        if _COLUMN not in column_names(bind, table, schema):
            op.add_column(table, sa.Column(_COLUMN, sa.BigInteger(), nullable=True))
    public_indexes = index_names(bind, _PUBLIC_TABLE, schema)
    for name, _ in _OLD_PUBLIC_INDEXES:
        if name in public_indexes:
            op.drop_index(name, table_name=_PUBLIC_TABLE)
    if _PUBLIC_INDEX not in public_indexes:
        op.create_index(
            _PUBLIC_INDEX, _PUBLIC_TABLE, ["cc_pair_id", _COLUMN]
        )  # migration-design: allow blocking-index - one row per public group, some thousands at most; written only by group sync


def _build_user_index_in_transaction(
    bind: sa.engine.Connection, schema: str, name: str, columns: tuple[str, ...]
) -> None:
    """Builds the index unless a valid one exists. Rebuilds an invalid index
    that an interrupted concurrent build left."""
    quoted_schema = bind.dialect.identifier_preparer.quote_identifier(schema)
    state = _index_state(bind, f'{quoted_schema}."{name}"')
    if state is True:
        return
    if state is False:
        op.drop_index(name, table_name=_USER_TABLE)
    op.create_index(
        name, _USER_TABLE, list(columns)
    )  # migration-design: allow blocking-index - runs only when user__external_user_group_id has no rows


def _swap_user_indexes_in_transaction(bind: sa.engine.Connection, schema: str) -> None:
    _build_user_index_in_transaction(bind, schema, _USER_INDEX, ("cc_pair_id", _COLUMN))
    user_indexes = index_names(bind, _USER_TABLE, schema)
    for name, _ in _OLD_USER_INDEXES:
        if name in user_indexes:
            op.drop_index(name, table_name=_USER_TABLE)


def _swap_user_indexes_concurrently(conn: sa.engine.Connection, schema: str) -> None:
    quoted_schema = conn.dialect.identifier_preparer.quote_identifier(schema)
    _build_concurrently(conn, schema, _USER_INDEX, _USER_TABLE, ("cc_pair_id", _COLUMN))
    # Drop the old indexes only after the new one is valid.
    for name, _ in _OLD_USER_INDEXES:
        conn.exec_driver_sql(
            f'DROP INDEX CONCURRENTLY IF EXISTS {quoted_schema}."{name}"'
        )


def downgrade() -> None:
    bind = op.get_bind()
    schema: str = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    with_bounded_lock_wait(
        bind,
        lambda: _restore_public_table(bind, schema),
        "Restore the public external group stale indexes",
    )
    if table_is_empty(bind, _USER_TABLE):
        with_bounded_lock_wait(
            bind,
            lambda: _restore_user_table_in_transaction(bind, schema),
            "Restore the user external group stale indexes",
        )
        return
    _on_autocommit_connection(
        bind, lambda conn: _restore_user_table_concurrently(conn, schema)
    )


def _restore_public_table(bind: sa.engine.Connection, schema: str) -> None:
    public_indexes = index_names(bind, _PUBLIC_TABLE, schema)
    for name, columns in _OLD_PUBLIC_INDEXES:
        if name not in public_indexes:
            op.create_index(
                name, _PUBLIC_TABLE, list(columns)
            )  # migration-design: allow blocking-index - one row per public group, some thousands at most; written only by group sync
    if _COLUMN in column_names(bind, _PUBLIC_TABLE, schema):
        # Drops _PUBLIC_INDEX with it.
        op.drop_column(_PUBLIC_TABLE, _COLUMN)


def _restore_user_table_in_transaction(bind: sa.engine.Connection, schema: str) -> None:
    for name, columns in _OLD_USER_INDEXES:
        _build_user_index_in_transaction(bind, schema, name, columns)
    if _COLUMN in column_names(bind, _USER_TABLE, schema):
        # Drops _USER_INDEX with it.
        op.drop_column(_USER_TABLE, _COLUMN)


def _restore_user_table_concurrently(conn: sa.engine.Connection, schema: str) -> None:
    quoted_schema = conn.dialect.identifier_preparer.quote_identifier(schema)
    for name, columns in _OLD_USER_INDEXES:
        _build_concurrently(conn, schema, name, _USER_TABLE, columns)
    # Drop the new index concurrently, so that the column drop only changes
    # the catalog and holds its lock briefly.
    conn.exec_driver_sql(
        f'DROP INDEX CONCURRENTLY IF EXISTS {quoted_schema}."{_USER_INDEX}"'
    )
    conn.exec_driver_sql(
        f"ALTER TABLE {quoted_schema}.{_USER_TABLE} DROP COLUMN IF EXISTS {_COLUMN}"
    )
