"""add resolution to index_attempt_errors

Records how an index attempt error closed (retry, later_run, without_retry),
which run closed it and when. Existing rows keep nulls, except open rows filed
by the time an admin resolved their run before this revision: they close as
without_retry at that resolution, so the run stays resolved.

Revision ID: f9f6abda4011
Revises: c4e1a7d2b9f3
Create Date: 2026-11-02 19:00:00.000000

The columns, the backfill and the index on the closing run share the
schema's migration transaction. ADD COLUMN takes an ACCESS EXCLUSIVE lock on
index_attempt_errors, so reads and writes of the table wait until that
transaction commits, after the later revisions of the run. The background
indexing and docprocessing pipeline writes most rows; an admin who resolves a
run's errors also writes, and the admin error views read the table. The table
is small on most deployments (at most about 80k rows in a cloud tenant
schema). A self-hosted deployment with 3M rows blocks the table for a few
seconds while the backfill and the index build run. The index is built without
CONCURRENTLY: a concurrent build waits for the table's writers and then for
every transaction in the database, in all schemas, whose snapshot is older
than its second scan, and it cannot run in the migration transaction. A short
lock_timeout makes a schema with a long-running writer fail quickly instead of
queueing the pipeline's writes behind the migration; the transaction then
rolls back every change of the attempt, so a rerun starts from the same state.

The FK is added valid: its check scans index_attempt_errors under ADD COLUMN's
lock, measured at 95 ms on 3M rows, and a NOT VALID add would need a raw
VALIDATE CONSTRAINT.

A concurrent build of this revision that failed can leave the columns
committed without the revision stamp, and an INVALID index. The upgrade adds
only the missing columns, and drops any index with the index's name and builds
it again.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.enums import CCPairRunKind, IndexAttemptErrorResolvedReason


# revision identifiers, used by Alembic.
revision = "f9f6abda4011"
down_revision = "c4e1a7d2b9f3"
branch_labels = None
depends_on = None

_TABLE = "index_attempt_errors"
_COLUMN = "resolved_by_index_attempt_id"
_INDEX_NAME = "ix_index_attempt_errors_resolved_by_index_attempt_id"
LOCK_TIMEOUT = "5s"


def _close_errors_under_resolved_runs() -> None:
    errors: sa.TableClause = sa.table(
        _TABLE,
        sa.column("index_attempt_id"),
        sa.column("is_resolved"),
        sa.column("resolved_reason"),
        sa.column("resolved_at"),
        sa.column("time_created"),
    )
    resolutions: sa.TableClause = sa.table(
        "cc_pair_run_resolution",
        sa.column("run_kind"),
        sa.column("attempt_id"),
        sa.column("resolved_at"),
    )
    op.execute(
        sa.update(errors)
        .where(
            resolutions.c.run_kind == CCPairRunKind.INDEXING.value,
            resolutions.c.attempt_id == errors.c.index_attempt_id,
            ~errors.c.is_resolved,
            errors.c.resolved_reason.is_(None),
            # Filed after the resolution, the error reopens the run.
            errors.c.time_created <= resolutions.c.resolved_at,
        )
        .values(
            resolved_reason=IndexAttemptErrorResolvedReason.WITHOUT_RETRY.value,
            resolved_at=resolutions.c.resolved_at,
        )
    )


def upgrade() -> None:
    op.execute(sa.text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
    existing: set[str] = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)
    }
    for column in (
        sa.Column(
            "resolved_reason",
            sa.Enum(
                IndexAttemptErrorResolvedReason,
                native_enum=False,
                values_callable=lambda x: [e.value for e in x],
            ),
            nullable=True,
        ),
        sa.Column(
            _COLUMN,
            sa.Integer(),
            sa.ForeignKey("index_attempt.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
    ):
        if column.name not in existing:
            op.add_column(_TABLE, column)
    # Before the backfill, so the strongest lock is the first one this
    # revision takes when the columns already exist.
    op.drop_index(_INDEX_NAME, table_name=_TABLE, if_exists=True)
    op.create_index(  # migration-design: allow blocking-index - index_attempt_errors is small per schema and mostly written by background indexing; the lock lasts until this schema's migration commits
        _INDEX_NAME,
        _TABLE,
        [_COLUMN],
        postgresql_where=sa.column(_COLUMN).is_not(None),
    )
    _close_errors_under_resolved_runs()
    # SET LOCAL lasts until commit, and later revisions share this transaction.
    op.execute(sa.text("SET LOCAL lock_timeout = DEFAULT"))


def downgrade() -> None:
    op.execute(sa.text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
    op.drop_index(_INDEX_NAME, table_name=_TABLE)
    op.drop_column(_TABLE, "resolved_at")
    op.drop_column(_TABLE, _COLUMN)
    op.drop_column(_TABLE, "resolved_reason")
    op.execute(sa.text("SET LOCAL lock_timeout = DEFAULT"))
