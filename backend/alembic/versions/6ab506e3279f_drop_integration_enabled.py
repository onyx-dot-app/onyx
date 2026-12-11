"""drop integration.enabled

Revision ID: 6ab506e3279f
Revises: 091ae50c8c04
Create Date: 2026-12-09 21:00:00.000000

An integration has no admin on/off switch. The install setting is the one
control: Not available takes an integration away from the company.

The upgrade gives each integration that an admin turned off the company
setting NOT_AVAILABLE, then drops the column. The owner, the shares and the
group settings of such an integration stay, so those users get it again.

The integration table holds one row per integration, a small number per
schema, and admin changes write it. The upgrade and the downgrade run in
with_bounded_lock_wait, which keeps each lock wait short and retries.

A downgrade adds the column with each integration turned on. It does not
bring back the install setting that the upgrade replaced.
"""

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "6ab506e3279f"
down_revision = "091ae50c8c04"
branch_labels = None
depends_on = None


def upgrade() -> None:
    def drop_enabled() -> None:
        op.execute(
            "UPDATE integration SET installation_policy = 'NOT_AVAILABLE' "
            "WHERE enabled = false"
        )
        op.drop_column("integration", "enabled")

    with_bounded_lock_wait(op.get_bind(), drop_enabled, "Dropping integration.enabled")


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "integration",
            sa.Column(
                "enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False
            ),
        ),
        "Adding integration.enabled",
    )
