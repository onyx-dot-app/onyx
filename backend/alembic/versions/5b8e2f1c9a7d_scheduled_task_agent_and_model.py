"""scheduled task agent and model

Each automation can choose the agent and the model of its runs. Null uses the
default agent, and the agent's model, else the default model. The model column
has no foreign key: a provider sync deletes retired models, and the task must
keep the id of a deleted model so that its runs fail instead of changing model.

Revision ID: 5b8e2f1c9a7d
Revises: 0a34916268a7
Create Date: 2026-12-17 10:00:00.000000

scheduled_task holds a few rows per user, written by the automation API and the
dispatcher. The new columns are nullable with no default, so no row is
rewritten. The foreign key is added valid: it checks only the new column, which
is NULL in every row. The changes run with a short lock_timeout and retry, so
task queries do not queue long behind a waiting ALTER TABLE.
"""

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "5b8e2f1c9a7d"
down_revision = "0a34916268a7"
branch_labels = None
depends_on = None

_TABLE = "scheduled_task"
_PERSONA_FK = "fk_scheduled_task_persona_id"


def _add_agent_and_model() -> None:
    op.add_column(_TABLE, sa.Column("persona_id", sa.Integer(), nullable=True))
    op.add_column(
        _TABLE, sa.Column("model_configuration_id", sa.Integer(), nullable=True)
    )
    op.create_foreign_key(  # migration-design: allow not-valid - scheduled_task holds a few rows per user, written by the automation API and the dispatcher, and the new column is all NULL
        _PERSONA_FK,
        _TABLE,
        "persona",
        ["persona_id"],
        ["id"],
        ondelete="SET NULL",
    )


def _drop_agent_and_model() -> None:
    op.drop_constraint(_PERSONA_FK, _TABLE, type_="foreignkey")
    op.drop_column(_TABLE, "model_configuration_id")
    op.drop_column(_TABLE, "persona_id")


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _add_agent_and_model, f"Adding agent and model to {_TABLE}"
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        _drop_agent_and_model,
        f"Dropping agent and model of {_TABLE}",
    )
