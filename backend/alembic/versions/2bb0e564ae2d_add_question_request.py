"""add question request

Create question_request for the questions that a chat response's agent asks
the user, with their answers. The foreign keys to chat_session and
chat_message wait for their open transactions, and chat writes queue behind
that wait, so the change runs with a bounded lock wait.

Revision ID: 2bb0e564ae2d
Revises: ff11c4042c42
Create Date: 2026-11-17 10:55:07.301651

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "2bb0e564ae2d"
down_revision = "ff11c4042c42"
branch_labels = None
depends_on = None


def _create_question_request() -> None:
    op.create_table(
        "question_request",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chat_session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chat_message_id", sa.Integer(), nullable=False),
        sa.Column("tool_call_id", sa.String(), nullable=False),
        sa.Column("questions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("answers", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column(
            "outcome",
            sa.Enum("ANSWERED", "CANCELLED", name="questionoutcome", native_enum=False),
            nullable=True,
        ),
        sa.Column(
            "answered_via",
            sa.Enum("CARD", "MESSAGE", name="questionansweredvia", native_enum=False),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["chat_session_id"], ["chat_session.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["chat_message_id"], ["chat_message.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_question_request_chat_message", "question_request", ["chat_message_id"]
    )
    op.create_index(
        "ix_question_request_chat_session", "question_request", ["chat_session_id"]
    )


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _create_question_request, "Creating question_request"
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_table("question_request"),
        "Dropping question_request",
    )
