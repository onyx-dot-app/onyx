"""memory rows become files, with revisions and a past-chat search switch

Revision ID: 6f3e2a9c1b7d
Revises: 6fb778103ec0
Create Date: 2026-12-02 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision = "6f3e2a9c1b7d"
down_revision = "6fb778103ec0"
branch_labels = None
depends_on = None

INDEX = "uq_memory_user_id_path"


def upgrade() -> None:
    op.add_column(
        "memory",
        sa.Column("path", sa.Text(), nullable=False, server_default="MEMORY.md"),
    )
    # Each user's saved memories become the bullets of one MEMORY.md.
    op.execute("""
        UPDATE memory AS m
        SET memory_text = merged.content
        FROM (
            SELECT
                user_id,
                MIN(id) AS keep_id,
                string_agg(
                    '- ' || memory_text
                        || ' [added: ' || to_char(created_at, 'YYYY-MM-DD') || ']',
                    E'\\n' ORDER BY id
                ) AS content
            FROM memory
            GROUP BY user_id
        ) AS merged
        WHERE m.id = merged.keep_id
        """)
    op.execute("""
        DELETE FROM memory AS m
        USING (SELECT user_id, MIN(id) AS keep_id FROM memory GROUP BY user_id) AS k
        WHERE m.user_id = k.user_id AND m.id <> k.keep_id
        """)
    op.alter_column("memory", "path", server_default=None)
    op.create_index(  # migration-design: allow blocking-index - one row per user now
        INDEX, "memory", ["user_id", "path"], unique=True
    )
    op.execute(
        "UPDATE tool SET display_name = 'Memory' WHERE in_code_tool_id = 'MemoryTool'"
    )
    op.execute("CREATE SEQUENCE memory_revision_seq")
    op.add_column(
        "memory",
        sa.Column(
            "revision",
            sa.BigInteger(),
            server_default=sa.text("nextval('memory_revision_seq')"),
            nullable=False,
        ),
    )
    op.create_table(
        "file_revision",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("file_set_kind", sa.String(), nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("chat_session_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("changes", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_file_revision_file_set",
        "file_revision",
        ["file_set_kind", "user_id", "created_at"],
    )
    op.add_column(
        "user_preferences",
        sa.Column(
            "search_past_chats",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )


def downgrade() -> None:
    op.drop_column("user_preferences", "search_past_chats")
    op.drop_table("file_revision")
    op.drop_column("memory", "revision")
    op.execute("DROP SEQUENCE memory_revision_seq")
    op.execute(
        "UPDATE tool SET display_name = 'Add Memory' WHERE in_code_tool_id = 'MemoryTool'"
    )
    op.drop_index(INDEX, table_name="memory")
    # Each MEMORY.md bullet becomes one memory row again; the old schema has
    # no place for other files, so they are dropped.
    op.execute(r"""
        INSERT INTO memory (user_id, path, memory_text)
        SELECT
            user_id,
            '',
            regexp_replace(substring(line FROM 3), '\s*\[[^\]]*\]\s*$', '')
        FROM memory, regexp_split_to_table(memory_text, E'\n') AS line
        WHERE path = 'MEMORY.md' AND line LIKE '- %'
        """)
    op.execute("DELETE FROM memory WHERE path <> ''")
    op.drop_column("memory", "path")
