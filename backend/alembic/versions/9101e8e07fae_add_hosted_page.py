"""add hosted page

hosted_page has one row for each chat artifact that its owner hosts as a page.
A user adds or removes a row from the file's actions.

The foreign key of the new table waits for open transactions on chat_artifact,
so the table is created with a bounded lock wait.

Revision ID: 9101e8e07fae
Revises: 6df789784adb
Create Date: 2026-12-28 16:10:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "9101e8e07fae"
down_revision = "6df789784adb"
branch_labels = None
depends_on = None


def _create_hosted_page() -> None:
    op.create_table(
        "hosted_page",
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id"], ["chat_artifact.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("artifact_id"),
    )


def upgrade() -> None:
    with_bounded_lock_wait(op.get_bind(), _create_hosted_page, "Creating hosted_page")


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_table("hosted_page"),
        "Dropping hosted_page",
    )
