"""add partial index on unresolved index attempt errors

Revision ID: 3951a74ef078
Revises: ca7cc9a98a6b
Create Date: 2026-10-28 10:20:33.026875

Each docprocessing batch resolves the open errors of its documents. Without
this index the UPDATE scans all of the pair's errors, so its cost grows with
the pair's error history.

The index is built without CONCURRENTLY, inside the schema's migration
transaction. The build blocks writes to index_attempt_errors until that
transaction commits, after the later revisions of the run. Reads continue,
unless an index with this name exists: its DROP blocks reads until the same
commit. The background indexing and docprocessing pipeline writes most rows;
an admin who resolves a run's errors also writes. The table is small on most
deployments. At 3M rows, the build blocks these writes for a few seconds.
The build waits only for transactions that lock this table, so it does not
wait for transactions in other schemas, and a failure rolls back every
change of the migration run. The build runs with a short lock_timeout, so the
pipeline's writes do not queue long behind a waiting build. A timed-out
attempt rolls back to its savepoint and runs again, so a writer that holds
the table for a few seconds, such as a worker that the deploy has not
stopped yet, does not fail the schema. A writer that outlasts every attempt
fails the schema, and the rollback leaves the table as it was.

A concurrent build of this revision that failed can leave an INVALID index
with the same name, so the upgrade drops any index with that name and builds
it again.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "3951a74ef078"
down_revision = "ca7cc9a98a6b"
branch_labels = None
depends_on = None

_TABLE = "index_attempt_errors"
_INDEX_NAME = "ix_index_attempt_errors_unresolved_cc_pair_document"


def upgrade() -> None:
    def rebuild_index() -> None:
        op.drop_index(_INDEX_NAME, table_name=_TABLE, if_exists=True)
        op.create_index(  # migration-design: allow blocking-index - index_attempt_errors is small on most deployments and takes seconds at 3M rows; mostly written by background indexing; the lock lasts until this schema's migration commits
            _INDEX_NAME,
            _TABLE,
            ["connector_credential_pair_id", "document_id"],
            postgresql_where=sa.text("NOT is_resolved"),
        )

    with_bounded_lock_wait(op.get_bind(), rebuild_index, f"Building {_INDEX_NAME}")


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_index(_INDEX_NAME, table_name=_TABLE),
        f"Dropping {_INDEX_NAME}",
    )
