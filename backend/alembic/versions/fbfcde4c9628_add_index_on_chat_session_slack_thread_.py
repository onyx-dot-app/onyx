"""add index on chat_session slack_thread_id

Revision ID: fbfcde4c9628
Revises: a466739e2e2a
Create Date: 2026-12-07 12:04:02.046121

Adds a partial btree index on chat_session (slack_thread_id). The Slack bot
looks up the session of a Slack thread for each thread reply it receives, and
standard answers read the sessions of a thread. Without the index both scan
chat_session.

chat_session is large and written on every message, so the index is built
CONCURRENTLY on a separate AUTOCOMMIT connection, as in e0ea2ae62e51. Only
Slack bot sessions set slack_thread_id, so the partial index stays small.
"""

import logging
import time

import asyncpg.exceptions
import psycopg2.errors
from alembic import op
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError


# revision identifiers, used by Alembic.
revision = "fbfcde4c9628"
down_revision = "a466739e2e2a"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

INDEX_NAME = "ix_chat_session_slack_thread_id"

# CONCURRENTLY waits on every older transaction in the database, whatever schema
# it runs in. A bounded wait fails naming the schema instead of hanging the run.
LOCK_TIMEOUT = "60s"
MAX_BUILD_ATTEMPTS = 10
RETRY_DELAY_SEC = 5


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


def _is_lock_timeout(e: DBAPIError) -> bool:
    # Deployed runs use asyncpg, whose SQLAlchemy adapter raises its own error
    # from the driver's. Migration tests run on a sync psycopg2 engine.
    cause: BaseException | None = e.orig.__cause__ if e.orig is not None else None
    return isinstance(cause, asyncpg.exceptions.LockNotAvailableError) or isinstance(
        e.orig, psycopg2.errors.LockNotAvailable
    )


def _build_index(conn: sa.engine.Connection, schema: str) -> None:
    """Builds the index, retrying each time another transaction outlasts lock_timeout.

    A timed-out CONCURRENTLY build leaves an INVALID index, so every attempt
    drops that leftover first."""
    conn.exec_driver_sql(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
    for attempt in range(1, MAX_BUILD_ATTEMPTS + 1):
        try:
            if _index_state(conn, schema) is False:
                conn.exec_driver_sql(
                    f'DROP INDEX CONCURRENTLY "{schema}"."{INDEX_NAME}"'
                )
            conn.exec_driver_sql(
                f'CREATE INDEX CONCURRENTLY "{INDEX_NAME}" '
                f'ON "{schema}".chat_session (slack_thread_id) '
                "WHERE slack_thread_id IS NOT NULL"
            )
            return
        except DBAPIError as e:
            if not _is_lock_timeout(e):
                raise
            if attempt == MAX_BUILD_ATTEMPTS:
                raise RuntimeError(
                    f"{INDEX_NAME} on {schema}: another transaction blocked the "
                    f"build for {MAX_BUILD_ATTEMPTS} attempts of {LOCK_TIMEOUT}. "
                    "End that transaction and rerun the migration"
                ) from e
            logger.warning(
                "%s on %s: build blocked by another transaction, attempt %d/%d",
                INDEX_NAME,
                schema,
                attempt,
                MAX_BUILD_ATTEMPTS,
            )
            time.sleep(RETRY_DELAY_SEC)


def upgrade() -> None:
    bind, schema = _release_migration_snapshot()

    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        if _index_state(conn, schema) is True:
            return
        # _build_index's plain SET outlives the transaction on this connection.
        # Reset it so a pooled connection does not carry the timeout to its next user.
        try:
            _build_index(conn, schema)
        finally:
            conn.exec_driver_sql("RESET lock_timeout")


def downgrade() -> None:
    bind, schema = _release_migration_snapshot()

    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        if _index_state(conn, schema) is None:
            return
        conn.exec_driver_sql(f'DROP INDEX CONCURRENTLY "{schema}"."{INDEX_NAME}"')
