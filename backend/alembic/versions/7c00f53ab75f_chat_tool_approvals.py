"""chat tool approvals

Create approval_request for chat tool calls that wait for the user, and give
chat_response_checkpoint the runs that a parked response waits for and the
program dumps that it owns. Chat ran
MCP tools without approval, so existing MCP tools keep running without
approval in chat (an Auto-approve workspace policy) when their server is not
available in Craft, or when the tenant has never used Craft (no build
sessions): the flag that made servers available in Craft was set on every
server that existed when it was added, and a deployment without Craft does not
show it. Tools of Craft servers in a tenant that uses Craft keep their Craft
policies. Existing workspace policies are kept.

Creating or dropping foreign keys to chat_session, chat_message and
gated_app waits for their open transactions, and chat writes queue behind
that wait. Each change runs with a bounded lock wait.

Revision ID: 7c00f53ab75f
Revises: c4e8a1f2b7d9
Create Date: 2026-11-12 22:26:46.202126

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "7c00f53ab75f"
down_revision = "c4e8a1f2b7d9"
branch_labels = None
depends_on = None


def _create_approval_request() -> None:
    op.create_table(
        "approval_request",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chat_session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chat_message_id", sa.Integer(), nullable=False),
        sa.Column("gated_app_id", sa.Integer(), nullable=False),
        sa.Column("action_id", sa.String(), nullable=False),
        sa.Column("tool_call_id", sa.String(), nullable=False),
        sa.Column("tool_name", sa.String(), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("arguments", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "decision",
            sa.Enum(
                "APPROVED",
                "REJECTED",
                "EXPIRED",
                name="approvaldecision",
                native_enum=False,
            ),
            nullable=True,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "decided_via",
            sa.Enum(
                "USER",
                "PRE_APPROVAL",
                "SESSION_GRANT",
                "POLICY",
                name="approvaldecidedvia",
                native_enum=False,
            ),
            nullable=True,
        ),
        sa.ForeignKeyConstraint(
            ["chat_session_id"], ["chat_session.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["chat_message_id"], ["chat_message.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["gated_app_id"], ["gated_app.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_approval_request_session_action",
        "approval_request",
        ["chat_session_id", "gated_app_id", "action_id"],
    )
    op.create_index(
        "ix_approval_request_chat_message", "approval_request", ["chat_message_id"]
    )


def _drop_approval_request() -> None:
    op.drop_index("ix_approval_request_chat_message", table_name="approval_request")
    op.drop_index("ix_approval_request_session_action", table_name="approval_request")
    op.drop_table("approval_request")


def _add_checkpoint_waits() -> None:
    op.add_column(
        "chat_response_checkpoint",
        sa.Column(
            "child_run_ids",
            postgresql.ARRAY(sa.Integer()),
            nullable=False,
            server_default="{}",
        ),
    )
    op.add_column(
        "chat_response_checkpoint",
        sa.Column(
            "dump_file_ids",
            postgresql.ARRAY(sa.String()),
            nullable=False,
            server_default="{}",
        ),
    )


def _drop_checkpoint_waits() -> None:
    op.drop_column("chat_response_checkpoint", "dump_file_ids")
    op.drop_column("chat_response_checkpoint", "child_run_ids")


def _keep_chat_auto_approve() -> None:
    """Chat ran MCP tools without approval. Keep that for tools that exist
    now, except on servers that a tenant that uses Craft makes available in
    Craft. A server or policy that the application writes meanwhile wins."""
    keeps_auto_approve = (
        "(NOT server.available_in_craft OR NOT EXISTS (SELECT 1 FROM build_session))"
    )
    op.execute(  # migration-determinism: allow (copies existing rows, not seeded data)
        f"""
        INSERT INTO gated_app (mcp_server_id)
        SELECT server.id FROM mcp_server AS server
        WHERE {keeps_auto_approve}
        ON CONFLICT (mcp_server_id) DO NOTHING
        """
    )
    op.execute(  # migration-determinism: allow (copies existing rows, not seeded data)
        f"""
        INSERT INTO workspace_action_policy (gated_app_id, action_id, policy)
        SELECT DISTINCT gated_app.id, tool.name, 'ALWAYS'
        FROM tool
        JOIN mcp_server AS server ON server.id = tool.mcp_server_id
        JOIN gated_app ON gated_app.mcp_server_id = server.id
        WHERE {keeps_auto_approve}
        ON CONFLICT (gated_app_id, action_id) DO NOTHING
        """
    )


def upgrade() -> None:
    bind = op.get_bind()
    with_bounded_lock_wait(bind, _create_approval_request, "Creating approval_request")
    with_bounded_lock_wait(
        bind, _add_checkpoint_waits, "Adding columns to chat_response_checkpoint"
    )
    # The chat tables stay locked until the transaction ends, and an insert
    # can wait on a concurrent write of the same server or policy.
    with_bounded_lock_wait(
        bind, _keep_chat_auto_approve, "Keeping chat auto-approve policies"
    )


def downgrade() -> None:
    bind = op.get_bind()
    # The Auto-approve policies stay; they are valid without this table.
    with_bounded_lock_wait(
        bind, _drop_checkpoint_waits, "Dropping columns of chat_response_checkpoint"
    )
    with_bounded_lock_wait(bind, _drop_approval_request, "Dropping approval_request")
