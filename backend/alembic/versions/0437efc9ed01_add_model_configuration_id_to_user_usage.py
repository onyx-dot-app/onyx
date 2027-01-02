"""add model_configuration_id to user_usage

Revision ID: 0437efc9ed01
Revises: 70aed6c27639
Create Date: 2026-10-30 12:00:00.000000

Usage rows record the saved model configuration a call ran, so per-model spend
limits can count usage by id rather than by (model name, provider type), which
two configurations can share.

The column has no foreign key: configuration ids are never reused, so a stale
id is harmless, and a delete must not rewrite usage rows.

The backfill covers the current UTC month and the current UTC week (from
Monday), whichever starts first: the windows the spend periods can still
enforce. It fills a row only when its (model, provider) matches exactly one
configuration; ambiguous rows stay NULL. The dedup indexes gain the column in
the next revision.

The upgrade commits after it adds the column and again after the backfill, but
Alembic records this revision later in the run. A failure later in the run
leaves the column and the backfilled ids without the version row. The rerun
adds the column only if it is missing and fills only rows that are still NULL.

Adding and dropping the column take an ACCESS EXCLUSIVE lock on user_usage.
They run through with_bounded_lock_wait. Each attempt waits a short time for
the lock and then tries again, so other queries do not queue long behind a
waiting lock request. A transaction that holds the table for a few seconds
delays the migration. A transaction that holds it past the last attempt makes
the migration fail.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "0437efc9ed01"
down_revision = "70aed6c27639"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "user_usage",
            sa.Column("model_configuration_id", sa.Integer(), nullable=True),
            if_not_exists=True,
        ),
        "Adding user_usage.model_configuration_id",
    )
    # Release the ACCESS EXCLUSIVE lock from add_column before the backfill
    # scans the table. env.py commits the next autobegun transaction.
    op.get_bind().commit()
    op.execute(
        sa.text(
            """
            UPDATE user_usage AS u
            SET model_configuration_id = unique_model.id
            FROM (
                SELECT mc.name, p.provider, MIN(mc.id) AS id
                FROM model_configuration AS mc
                JOIN llm_provider AS p ON p.id = mc.llm_provider_id
                GROUP BY mc.name, p.provider
                HAVING COUNT(*) = 1
            ) AS unique_model
            WHERE u.model = unique_model.name
              AND u.provider = unique_model.provider
              AND u.model_configuration_id IS NULL
              AND u.window_start >= LEAST(
                  date_trunc('month', now() AT TIME ZONE 'UTC'),
                  date_trunc('week', now() AT TIME ZONE 'UTC')
              ) AT TIME ZONE 'UTC'
            """
        )
    )
    # Release the backfill's row locks before the next revision rebuilds the
    # indexes. A writer that holds a lock on user_usage and waits on a
    # backfilled row would otherwise block every attempt of the rebuild.
    op.get_bind().commit()


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("user_usage", "model_configuration_id"),
        "Dropping user_usage.model_configuration_id",
    )
