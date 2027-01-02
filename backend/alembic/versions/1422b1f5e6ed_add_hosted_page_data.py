"""add hosted page data

hosted_page_data has one row for each named value of a hosted page's saved
data. hosted_page counts the changes to that data. A new page starts the
count at its time, so a file that is hosted again repeats no revision.
scheduled_task_run.page_data_revision is the revision of the last write that
the run made to the saved data of its page.

The new columns and the foreign keys lock hosted_page, scheduled_task_run and
user, and wait for open transactions that wrote them, so the change runs with
a bounded lock wait.

Revision ID: 1422b1f5e6ed
Revises: 6f10c49a9fcd
Create Date: 2026-12-29 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "1422b1f5e6ed"
down_revision = "6f10c49a9fcd"
branch_labels = None
depends_on = None


def _add_saved_data() -> None:
    op.add_column(
        "hosted_page",
        sa.Column("data_revision", sa.BigInteger(), server_default="0", nullable=False),
    )
    # The pages that exist start at 0, with no rewrite of the table.
    op.alter_column(
        "hosted_page",
        "data_revision",
        server_default=sa.text(
            "(extract(epoch from clock_timestamp()) * 1000000)::bigint"
        ),
    )
    op.create_table(
        "hosted_page_data",
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id"], ["hosted_page.artifact_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["updated_by"], ["user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("artifact_id", "name"),
    )
    op.add_column(
        "scheduled_task_run",
        sa.Column("page_data_revision", sa.BigInteger(), nullable=True),
    )


def _drop_saved_data() -> None:
    op.drop_column("scheduled_task_run", "page_data_revision")
    op.drop_table("hosted_page_data")
    op.drop_column("hosted_page", "data_revision")


def upgrade() -> None:
    with_bounded_lock_wait(op.get_bind(), _add_saved_data, "Adding hosted_page_data")


def downgrade() -> None:
    with_bounded_lock_wait(op.get_bind(), _drop_saved_data, "Dropping hosted_page_data")
