"""add hosted page request

hosted_page_request has one row for each data request of a version of a hosted
page: a read action of an integration with its arguments, and what the publish
saw of the action and of the owner's sign-in.

The foreign keys lock chat_artifact_version and integration_action and wait
for open transactions that wrote them, so the table is created with a bounded
lock wait.

Revision ID: c50b8b1f191e
Revises: 1422b1f5e6ed
Create Date: 2026-12-29 12:30:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "c50b8b1f191e"
down_revision = "1422b1f5e6ed"
branch_labels = None
depends_on = None


def _create_hosted_page_request() -> None:
    op.create_table(
        "hosted_page_request",
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("integration_action_id", sa.Integer(), nullable=True),
        sa.Column("arguments", postgresql.JSONB(), nullable=False),
        sa.Column("definition_hash", sa.String(), nullable=False),
        sa.Column("connection_id", sa.Integer(), nullable=True),
        sa.Column("connection_enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["artifact_id", "version"],
            ["chat_artifact_version.artifact_id", "chat_artifact_version.version"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["integration_action_id"], ["integration_action.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("artifact_id", "version", "name"),
    )
    op.create_index(
        "ix_hosted_page_request_integration_action_id",
        "hosted_page_request",
        ["integration_action_id"],
    )


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _create_hosted_page_request, "Creating hosted_page_request"
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_table("hosted_page_request"),
        "Dropping hosted_page_request",
    )
