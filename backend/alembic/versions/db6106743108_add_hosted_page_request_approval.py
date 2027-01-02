"""add hosted page request approval

hosted_page_request_approval has one row for each user who approved the data
requests of a hosted page, with a digest of what the user approved. A data
request runs on the login of the user who has the page open, and only after
that user's approval.

Its foreign keys wait for open transactions that wrote hosted_page and user,
so the table is created with a bounded lock wait.

The upgrade also clears the owner of each stored data request. A pod of the
release before runs a request on the login of that owner, and runs none without
an owner, so no request runs on an owner's login while a deploy rolls out.
Downgrade does not restore the owners: the owner of a page turns its requests
on again.

Revision ID: db6106743108
Revises: c4e8a1f2d9b3
Create Date: 2026-12-31 10:30:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "db6106743108"
down_revision = "c4e8a1f2d9b3"
branch_labels = None
depends_on = None

_REQUEST_OWNER = sa.table("hosted_page_request", sa.column("owner_id"))


def _create_approval_table() -> None:
    op.create_table(
        "hosted_page_request_approval",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("approval_hash", sa.String(), nullable=False),
        sa.Column(
            "approved_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["artifact_id"], ["hosted_page.artifact_id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "artifact_id"),
    )
    op.create_index(
        "ix_hosted_page_request_approval_artifact_id",
        "hosted_page_request_approval",
        ["artifact_id"],
    )


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        _create_approval_table,
        "Creating hosted_page_request_approval",
    )
    op.execute(_REQUEST_OWNER.update().values(owner_id=None))


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_table("hosted_page_request_approval"),
        "Dropping hosted_page_request_approval",
    )
