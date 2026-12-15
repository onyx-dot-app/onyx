"""add_show_widget_tool

Seed the visuals tool row, and save the client that sent a queued or
interrupting message, so its turn renders for that client.

Revision ID: 67bb73a08fd4
Revises: 9d79084d7586
Create Date: 2026-12-14 16:34:33.971999

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "67bb73a08fd4"
down_revision = "9d79084d7586"
branch_labels = None
depends_on = None

SHOW_WIDGET_TOOL = {
    "name": "show_widget",
    "display_name": "Visuals",
    "description": (
        "Draw charts, diagrams, mockups, interactive tools and forms inline "
        "in the chat."
    ),
    "in_code_tool_id": "ShowWidgetTool",
    "enabled": True,
}


def upgrade() -> None:
    conn = op.get_bind()
    with_bounded_lock_wait(
        conn,
        lambda: op.add_column(
            "chat_input", sa.Column("origin", sa.String(), nullable=True)
        ),
        "Adding chat_input.origin",
    )

    existing = conn.execute(
        sa.text("SELECT id FROM tool WHERE in_code_tool_id = :in_code_tool_id"),
        {"in_code_tool_id": SHOW_WIDGET_TOOL["in_code_tool_id"]},
    ).fetchone()

    if existing:
        conn.execute(
            sa.text("""
                UPDATE tool
                SET name = :name,
                    display_name = :display_name,
                    description = :description
                WHERE in_code_tool_id = :in_code_tool_id
                """),
            SHOW_WIDGET_TOOL,
        )
        tool_id = existing[0]
    else:
        # The same chain gives the same sequence value on the template and on
        # a fresh build. A fixed id can collide with a tool that a deployment
        # created.
        tool_id = conn.execute(  # migration-determinism: allow
            sa.text("""
                INSERT INTO tool (name, display_name, description, in_code_tool_id, enabled)
                VALUES (:name, :display_name, :description, :in_code_tool_id, :enabled)
                RETURNING id
                """),
            SHOW_WIDGET_TOOL,
        ).scalar_one()

    conn.execute(  # migration-determinism: allow - the tool's id, as above
        sa.text("""
            INSERT INTO persona__tool (persona_id, tool_id)
            VALUES (0, :tool_id)
            ON CONFLICT DO NOTHING
            """),
        {"tool_id": tool_id},
    )


def downgrade() -> None:
    conn = op.get_bind()
    in_code_tool_id = SHOW_WIDGET_TOOL["in_code_tool_id"]

    conn.execute(
        sa.text("""
            DELETE FROM persona__tool
            WHERE tool_id IN (
                SELECT id FROM tool WHERE in_code_tool_id = :in_code_tool_id
            )
            """),
        {"in_code_tool_id": in_code_tool_id},
    )
    conn.execute(
        sa.text("DELETE FROM tool WHERE in_code_tool_id = :in_code_tool_id"),
        {"in_code_tool_id": in_code_tool_id},
    )
    with_bounded_lock_wait(
        conn,
        lambda: op.drop_column("chat_input", "origin"),
        "Dropping chat_input.origin",
    )
