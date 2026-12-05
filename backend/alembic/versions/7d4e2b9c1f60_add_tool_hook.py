"""add tool hooks

Revision ID: 7d4e2b9c1f60
Revises: 3a7c5e91d2b4
Create Date: 2026-12-04 05:00:00.000000

Adds the tool_hook table: the script that an agent runs before each call of
one action of an integration. A row goes with the agent's link to the
integration.

Adds tool_call.executed_arguments: the arguments that a tool ran with when a
hook or an argument override changed the model's arguments.

ADD COLUMN of a nullable column with no default changes only the catalog, but
it takes an ACCESS EXCLUSIVE lock on tool_call, which chat requests read. It
runs with a bounded lock wait, so chat queries do not queue long behind a
waiting ALTER TABLE.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "7d4e2b9c1f60"
down_revision = "3a7c5e91d2b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    def create_tool_hook() -> None:
        op.create_table(
            "tool_hook",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("persona_id", sa.Integer(), nullable=False),
            sa.Column("integration_id", sa.Integer(), nullable=False),
            sa.Column("action_key", sa.String(), nullable=False),
            sa.Column("script", sa.Text(), nullable=False),
            sa.Column(
                "sets_arguments",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'[]'::jsonb"),
            ),
            sa.Column(
                "reads_headers",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'[]'::jsonb"),
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_by",
                sa.UUID(),
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.ForeignKeyConstraint(
                ["persona_id", "integration_id"],
                [
                    "persona__integration.persona_id",
                    "persona__integration.integration_id",
                ],
                ondelete="CASCADE",
                name="fk_tool_hook_persona_integration",
            ),
            sa.UniqueConstraint(
                "persona_id",
                "integration_id",
                "action_key",
                name="uq_tool_hook_persona_integration_action",
            ),
        )

    # The foreign keys lock `user` and `persona__integration`.
    with_bounded_lock_wait(op.get_bind(), create_tool_hook, "create tool_hook")
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "tool_call",
            sa.Column("executed_arguments", postgresql.JSONB(), nullable=True),
        ),
        "add tool_call.executed_arguments",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("tool_call", "executed_arguments"),
        "drop tool_call.executed_arguments",
    )
    with_bounded_lock_wait(
        op.get_bind(), lambda: op.drop_table("tool_hook"), "drop tool_hook"
    )
