"""add user_linked_email

The foreign key to user waits for open transactions on user, and user writes
queue behind that wait, so the table is created with a bounded lock wait.

Revision ID: e03f41f8edf1
Revises: 9d79084d7586
Create Date: 2026-12-14 17:20:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "e03f41f8edf1"
down_revision = "9d79084d7586"
branch_labels = None
depends_on = None


def _create_user_linked_email() -> None:
    op.create_table(
        "user_linked_email",
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "source",
            sa.Enum("SCIM", name="linkedemailsource", native_enum=False, length=32),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("email"),
    )
    op.create_index("ix_user_linked_email_user_id", "user_linked_email", ["user_id"])


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _create_user_linked_email, "Creating user_linked_email"
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_table("user_linked_email"),
        "Dropping user_linked_email",
    )
