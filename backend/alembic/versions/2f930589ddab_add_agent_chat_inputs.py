"""Store agent messages and child results in the chat inbox.

Revision ID: 2f930589ddab
Revises: 7d675569f0bc
Create Date: 2026-11-11 18:03:00.000000

The parent-link indexes on chat_message and tool_call are built without
CONCURRENTLY, inside the schema's migration transaction. Each build blocks
writes to its table until that transaction commits, so a chat send in that
tenant waits for it. Reads continue. Most tenant schemas hold a few hundred
messages, and at 650k rows the build takes about a second. A concurrent build
would instead wait for every older transaction in the database, once per
tenant schema. The changes run in with_bounded_lock_wait, so a writer that
holds a table for a few seconds does not fail the schema.

A valid index with a target name is kept. An invalid one, left by an
interrupted concurrent build, is dropped and built again. A schema that
already has the chat_input columns keeps them.
"""

from functools import partial

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "2f930589ddab"
down_revision = "7d675569f0bc"
branch_labels = None
depends_on = None

# Branch walks and child-history queries join on these parent links.
PARENT_INDEXES = (
    ("ix_chat_message_parent_message_id", "chat_message", "parent_message_id"),
    ("ix_tool_call_parent_chat_message_id", "tool_call", "parent_chat_message_id"),
)
AGENT_REFERENCES = (
    ("invoking_tool_call_id", "tool_call"),
    ("source_response_id", "chat_message"),
    ("root_response_id", "chat_message"),
)
HUMAN_CHECK = (
    "(source = 'human' AND delivery IN ('send', 'queue', 'interrupt')) IS TRUE"
)
# IS TRUE: a NULL comparison makes CHECK pass, so require a true result.
SOURCE_CHECK = (
    "((source = 'human' AND delivery IN ('send', 'queue', 'interrupt') "
    "AND invoking_tool_call_id IS NULL AND max_steps IS NULL "
    "AND root_response_id IS NULL) OR "
    "(source = 'agent' AND delivery IN ('send', 'queue') "
    "AND invoking_tool_call_id IS NOT NULL AND max_steps > 0 "
    "AND root_response_id IS NOT NULL) OR "
    "(source = 'agent_result' AND delivery IS NULL "
    "AND source_response_id IS NOT NULL AND root_response_id IS NOT NULL)) "
    "IS TRUE"
)


def _index_state(name: str) -> bool | None:
    """None when the index does not exist, otherwise pg_index.indisvalid.

    An interrupted concurrent build of the index leaves it invalid.
    """
    return (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT i.indisvalid FROM pg_index i "
                "WHERE i.indexrelid = to_regclass(:name)"
            ),
            {"name": f'"{name}"'},
        )
        .scalar_one_or_none()
    )


def _build_parent_index(name: str, table: str, column: str) -> None:
    state = _index_state(name)
    if state is True:
        return
    if state is False:
        op.drop_index(name, table_name=table)
    op.create_index(  # migration-design: allow blocking-index - per-tenant chat tables are small (650k rows build in about a second); the lock lasts until this schema's migration commits
        name, table, [column]
    )


def upgrade() -> None:
    bind = op.get_bind()
    schema: str = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    columns = {
        column["name"]
        for column in sa.inspect(bind).get_columns("chat_input", schema=schema)
    }
    if "invoking_tool_call_id" not in columns:
        with_bounded_lock_wait(bind, _add_agent_columns, "Adding agent columns")
    for name, table, column in PARENT_INDEXES:
        with_bounded_lock_wait(
            bind, partial(_build_parent_index, name, table, column), f"Building {name}"
        )


def _add_agent_columns() -> None:
    for column, table in AGENT_REFERENCES:
        op.add_column(
            "chat_input",
            sa.Column(
                column,
                sa.Integer(),
                sa.ForeignKey(f"{table}.id", ondelete="CASCADE"),
                nullable=True,
            ),
        )
        op.create_index(f"ix_chat_input_{column}", "chat_input", [column])
    op.add_column("chat_input", sa.Column("max_steps", sa.Integer(), nullable=True))
    op.add_column("chat_input", sa.Column("total_timeout_s", sa.Float(), nullable=True))
    op.drop_constraint("ck_chat_input_source", "chat_input", type_="check")
    op.create_check_constraint("ck_chat_input_source", "chat_input", SOURCE_CHECK)


def _remove_agent_columns() -> None:
    # The human-only schema cannot keep agent messages or child results.
    op.execute("DELETE FROM chat_input WHERE source <> 'human'")
    op.drop_constraint("ck_chat_input_source", "chat_input", type_="check")
    for column, _ in AGENT_REFERENCES:
        op.drop_index(f"ix_chat_input_{column}", table_name="chat_input")
        op.drop_column("chat_input", column)
    op.drop_column("chat_input", "max_steps")
    op.drop_column("chat_input", "total_timeout_s")
    op.create_check_constraint("ck_chat_input_source", "chat_input", HUMAN_CHECK)


def downgrade() -> None:
    bind = op.get_bind()
    for name, table, _ in PARENT_INDEXES:
        with_bounded_lock_wait(
            bind,
            partial(op.drop_index, name, table_name=table, if_exists=True),
            f"Dropping {name}",
        )
    with_bounded_lock_wait(bind, _remove_agent_columns, "Removing agent columns")
