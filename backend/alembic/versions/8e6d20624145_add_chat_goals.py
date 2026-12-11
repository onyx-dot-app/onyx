"""Add chat goals and the responses that count toward each goal's allowance."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "8e6d20624145"
down_revision = "091ae50c8c04"
branch_labels = None
depends_on = None


def upgrade() -> None:
    def create() -> None:
        op.add_column(
            "chat_message",
            sa.Column(
                "compaction_tokens", sa.BigInteger(), nullable=False, server_default="0"
            ),
        )
        op.create_table(
            "chat_goal",
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
            sa.Column(
                "chat_session_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("chat_session.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "origin_message_id",
                sa.Integer(),
                sa.ForeignKey("chat_message.id", ondelete="CASCADE"),
                index=True,
                nullable=False,
            ),
            sa.Column(
                "tip_message_id",
                sa.Integer(),
                sa.ForeignKey("chat_message.id", ondelete="CASCADE"),
                index=True,
                nullable=False,
            ),
            sa.Column("settings", postgresql.JSONB(), nullable=False),
            sa.Column("objective", sa.Text(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False),
            sa.Column("token_budget", sa.Integer(), nullable=False),
            sa.Column("tokens_used", sa.BigInteger(), nullable=False),
            sa.Column("reason", sa.Text()),
            sa.Column("evidence", postgresql.JSONB(), nullable=False),
            sa.Column("checklist", postgresql.JSONB()),
            sa.Column("resume_failed_tip", sa.Boolean(), nullable=False),
            sa.Column("timezone", sa.String(), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Index("ix_chat_goal_session", "chat_session_id", "created_at"),
            sa.Index(
                "uq_chat_goal_active",
                "chat_session_id",
                unique=True,
                postgresql_where=sa.text("status = 'active'"),
            ),
        )
        op.create_table(
            "chat_goal_turn",
            sa.Column(
                "response_id",
                sa.Integer(),
                sa.ForeignKey("chat_message.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column(
                "goal_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("chat_goal.id", ondelete="CASCADE"),
                index=True,
                nullable=False,
            ),
            sa.Column("automatic", sa.Boolean(), nullable=False),
        )

    with_bounded_lock_wait(op.get_bind(), create, "create chat goal tables")


def downgrade() -> None:
    def drop() -> None:
        op.drop_column("chat_message", "compaction_tokens")
        op.drop_table("chat_goal_turn")
        op.drop_table("chat_goal")

    with_bounded_lock_wait(op.get_bind(), drop, "drop chat goal tables")
