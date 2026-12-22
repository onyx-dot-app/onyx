"""add oauth_provider_grant redirect_host

A grant keeps the host that received its authorization code, so the connected
apps list can show where access goes. NULL for older grants.

The new nullable column needs an ACCESS EXCLUSIVE lock on the table. Token
refreshes write the table. A bounded lock wait keeps the stall short.

Revision ID: 658966183282
Revises: 24e784f85a01
Create Date: 2026-12-19 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "658966183282"
down_revision = "24e784f85a01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "oauth_provider_grant",
            sa.Column("redirect_host", sa.String(length=253), nullable=True),
        ),
        "Adding oauth_provider_grant.redirect_host",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("oauth_provider_grant", "redirect_host"),
        "Dropping oauth_provider_grant.redirect_host",
    )
