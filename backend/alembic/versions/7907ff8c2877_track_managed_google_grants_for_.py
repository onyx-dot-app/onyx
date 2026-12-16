"""Track managed Google grants for activation and release

Revision ID: 7907ff8c2877
Revises: d2149f6e033c
Create Date: 2026-12-16 12:23:07.286256

"""

from alembic import op
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "7907ff8c2877"
down_revision = "d2149f6e033c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    def create() -> None:
        op.create_table(
            "integration_broker_grant",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "connection_id",
                sa.Integer(),
                sa.ForeignKey("integration_connection.id", ondelete="SET NULL"),
                unique=True,
            ),
            sa.Column("grant_id", sa.LargeBinary(), nullable=False),
            sa.Column("activated", sa.Boolean(), nullable=False),
            sa.Column(
                "retry_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )

    with_bounded_lock_wait(op.get_bind(), create, "add grant references")


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_table("integration_broker_grant"),
        "drop grant references",
    )
