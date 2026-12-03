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
deployments (at most about 80k rows in a cloud tenant schema). A self-hosted
deployment with 3M rows blocks these writes for a few seconds. The build waits
only for transactions that lock this table, so it does not wait for
transactions in other schemas, and a failure rolls back every change of the
attempt. A short lock_timeout makes a schema with a long-running writer fail
quickly instead of queueing the pipeline's writes behind the build.

A concurrent build of this revision that failed can leave an INVALID index
with the same name, so the upgrade drops any index with that name and builds
it again.
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "3951a74ef078"
down_revision = "ca7cc9a98a6b"
branch_labels = None
depends_on = None

_TABLE = "index_attempt_errors"
_INDEX_NAME = "ix_index_attempt_errors_unresolved_cc_pair_document"
LOCK_TIMEOUT = "5s"


def upgrade() -> None:
    op.execute(sa.text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
    op.drop_index(_INDEX_NAME, table_name=_TABLE, if_exists=True)
    op.create_index(  # migration-design: allow blocking-index - index_attempt_errors is small per schema and mostly written by background indexing; the lock lasts until this schema's migration commits
        _INDEX_NAME,
        _TABLE,
        ["connector_credential_pair_id", "document_id"],
        postgresql_where=sa.text("NOT is_resolved"),
    )
    # SET LOCAL lasts until commit, and later revisions share this transaction.
    op.execute(sa.text("SET LOCAL lock_timeout = DEFAULT"))


def downgrade() -> None:
    op.execute(sa.text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
    op.drop_index(_INDEX_NAME, table_name=_TABLE)
    op.execute(sa.text("SET LOCAL lock_timeout = DEFAULT"))
