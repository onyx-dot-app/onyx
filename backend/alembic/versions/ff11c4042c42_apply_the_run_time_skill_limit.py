"""apply the run-time skill limit

Add sandbox.skill_omissions: the plugins the run-time skill limit left out of
the content a sandbox got.

Running API pods hold row locks on sandbox while they push skills. The new
column needs an ACCESS EXCLUSIVE lock on sandbox, and every other query on
the table queues behind it while it waits. A bounded lock wait keeps that
stall short.

Revision ID: ff11c4042c42
Revises: 7c00f53ab75f
Create Date: 2026-11-12 11:19:14.960270

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "ff11c4042c42"
down_revision = "7c00f53ab75f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "sandbox",
            sa.Column(
                "skill_omissions",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default=sa.text("'[]'::jsonb"),
            ),
        ),
        "Adding sandbox.skill_omissions",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("sandbox", "skill_omissions"),
        "Dropping sandbox.skill_omissions",
    )
