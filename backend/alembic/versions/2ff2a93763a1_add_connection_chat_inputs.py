"""add connection chat inputs

Revision ID: 2ff2a93763a1
Revises: 9d79084d7586
Create Date: 2026-12-15 10:43:58.136600

A chat_input row with source 'connection' tells a chat's root agent that the
user connected an integration from a connect card.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "2ff2a93763a1"
down_revision = "9d79084d7586"
branch_labels = None
depends_on = None

CONSTRAINT = "ck_chat_input_source"
LOCK_TIMEOUT = "60s"

_HUMAN_AGENT_RESULT = (
    "(source = 'human' AND delivery IN ('send', 'queue', 'interrupt') "
    "AND invoking_tool_call_id IS NULL AND max_steps IS NULL "
    "AND root_response_id IS NULL) OR "
    "(source = 'agent' AND delivery IN ('send', 'queue') "
    "AND invoking_tool_call_id IS NOT NULL AND max_steps > 0 "
    "AND root_response_id IS NOT NULL) OR "
    "(source = 'agent_result' AND delivery IS NULL "
    "AND source_response_id IS NOT NULL AND root_response_id IS NOT NULL)"
)
# IS TRUE: a NULL comparison makes CHECK pass, so require a true result.
OLD_CHECK = f"({_HUMAN_AGENT_RESULT}) IS TRUE"
NEW_CHECK = (
    f"({_HUMAN_AGENT_RESULT} OR "
    "(source = 'connection' AND delivery IN ('send', 'queue') "
    "AND invoking_tool_call_id IS NULL AND max_steps IS NULL "
    "AND source_response_id IS NULL AND target_response_id IS NULL "
    "AND root_response_id IS NULL)) IS TRUE"
)


def _replace_constraint(check: str) -> None:
    bind = op.get_bind()

    def replace() -> None:
        op.drop_constraint(CONSTRAINT, "chat_input", type_="check")
        op.create_check_constraint(
            CONSTRAINT, "chat_input", check, postgresql_not_valid=True
        )

    with_bounded_lock_wait(bind, replace, f"Replace {CONSTRAINT}")
    schema: str = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    # Validate after the ALTER TABLE lock is released. env.py owns the
    # transaction, so Alembic's autocommit_block cannot be used.
    bind.commit()
    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        try:
            quoted_schema = conn.dialect.identifier_preparer.quote_identifier(schema)
            conn.exec_driver_sql(
                f"ALTER TABLE {quoted_schema}.chat_input VALIDATE CONSTRAINT "
                f"{CONSTRAINT}"
            )
        finally:
            conn.exec_driver_sql("RESET lock_timeout")


def upgrade() -> None:
    _replace_constraint(NEW_CHECK)


def downgrade() -> None:
    # The older code reads no connection inputs; the integration stays on for
    # the user, so the next turn uses it.
    op.execute("DELETE FROM chat_input WHERE source = 'connection'")
    _replace_constraint(OLD_CHECK)
