"""memory rows become files, with line sources and a past-chat search switch

The unique (user_id, path) index on `memory` is a plain build in the
migration transaction:
1. Size: this migration first merges each user's rows into one MEMORY.md, so
   the table holds at most one row per user while the index builds, a few
   thousand rows on the largest deployment.
2. Writers: only the memory tool, from a user's chat. A chat that saves a
   memory during the build waits for it; the build takes well under a second
   at that size, so users do not notice.
3. Multi-tenant: it runs once per tenant schema, on that schema's small
   table, so a plain build does not wait on other schemas' transactions.
The `memory_line_source` index is on a table this migration creates.

Revision ID: 6f3e2a9c1b7d
Revises: b7d4e9a1c2f3
Create Date: 2026-12-02 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "6f3e2a9c1b7d"
down_revision = "b7d4e9a1c2f3"
branch_labels = None
depends_on = None

INDEX = "uq_memory_user_id_path"


def _memory_rows_to_files() -> None:
    op.add_column(
        "memory",
        sa.Column("path", sa.Text(), nullable=False, server_default="MEMORY.md"),
    )
    # Each user's saved memories become the bullets of one MEMORY.md. A memory
    # that spans lines becomes one line, so each bullet is one memory.
    op.execute("""
        UPDATE memory AS m
        SET memory_text = merged.content
        FROM (
            SELECT
                user_id,
                MIN(id) AS keep_id,
                string_agg(
                    '- ' || regexp_replace(trim(memory_text), '\\s*\\n\\s*', ' ', 'g'),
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
    op.create_index(  # migration-design: allow blocking-index - at most one row per user after the merge above (a few thousand); written only by the memory tool from chats
        INDEX, "memory", ["user_id", "path"], unique=True
    )


def _add_search_past_chats() -> None:
    op.add_column(
        "user_preferences",
        sa.Column(
            "search_past_chats",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )


def _set_tool_name(name: str) -> None:
    op.execute(
        sa.text(
            "UPDATE tool SET display_name = :name WHERE in_code_tool_id = 'MemoryTool'"
        ).bindparams(name=name)
    )


def upgrade() -> None:
    bind = op.get_bind()
    with_bounded_lock_wait(bind, _memory_rows_to_files, "Turning memories into files")
    with_bounded_lock_wait(
        bind, lambda: _set_tool_name("Memory"), "Renaming the memory tool"
    )
    op.create_table(
        "memory_line_source",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("line", sa.Text(), nullable=False),
        sa.Column(
            "chat_session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_session.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_memory_line_source_user_path", "memory_line_source", ["user_id", "path"]
    )
    with_bounded_lock_wait(
        bind, _add_search_past_chats, "Adding user_preferences.search_past_chats"
    )


def _memory_files_to_rows() -> None:
    op.drop_index(INDEX, table_name="memory")
    # Each MEMORY.md bullet becomes one memory row again; the old schema has
    # no place for other files, so they are dropped.
    op.execute(r"""
        INSERT INTO memory (user_id, path, memory_text)
        SELECT
            user_id,
            '',
            substring(line FROM 3)
        FROM memory, regexp_split_to_table(memory_text, E'\n') AS line
        WHERE path = 'MEMORY.md' AND line LIKE '- %'
        """)
    op.execute("DELETE FROM memory WHERE path <> ''")
    op.drop_column("memory", "path")


def downgrade() -> None:
    bind = op.get_bind()
    with_bounded_lock_wait(
        bind,
        lambda: op.drop_column("user_preferences", "search_past_chats"),
        "Dropping user_preferences.search_past_chats",
    )
    with_bounded_lock_wait(
        bind, lambda: op.drop_table("memory_line_source"), "Dropping memory_line_source"
    )
    with_bounded_lock_wait(
        bind, lambda: _set_tool_name("Add Memory"), "Renaming the memory tool"
    )
    with_bounded_lock_wait(
        bind, _memory_files_to_rows, "Turning memory files into rows"
    )
