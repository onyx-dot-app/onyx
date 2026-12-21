"""add oauth provider client awaiting grant

Registration sets awaiting_grant and registration_source, a hash of the
sender's network. The first token exchange clears awaiting_grant. The daily
cleanup deletes a client that still awaits a grant 24 hours after
registration. Registration counts these clients against an hourly cap for
each source and a higher cap for the deployment.

Rows that exist before this revision get false. Their grants are in the
tenant tables, so the column treats them as granted and the 90-day idle rule
removes the unused ones.

Self-hosted only: multi-tenant deployments keep the registry in public, which
alembic_tenants revision 0a7a00b438b8 changes.

Index questions: (1) The table holds one row per registered MCP client, a few
thousand at most, plus at most 240,000 rows that await a grant. (2) Client
registration and token exchanges write to it, at most once in 5 minutes for
each client.
A blocked write delays an MCP client connection for the build, which takes
milliseconds on this size. (3) No. The table is in one schema.

Revision ID: 0a34916268a7
Revises: 658966183282
Create Date: 2026-12-21 10:04:30.113973

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait
from shared_configs.configs import MULTI_TENANT

# revision identifiers, used by Alembic.
revision = "0a34916268a7"
down_revision = "658966183282"
branch_labels = None
depends_on = None


def _add() -> None:
    op.add_column(
        "oauth_provider_client",
        sa.Column(
            "awaiting_grant",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.create_index(  # migration-design: allow blocking-index - a few thousand client rows; written by MCP client registration and token exchanges
        "ix_oauth_provider_client_awaiting_grant_created_at",
        "oauth_provider_client",
        ["created_at"],
        postgresql_where=sa.text("awaiting_grant"),
    )
    op.add_column(
        "oauth_provider_client",
        sa.Column("registration_source", sa.String(length=64), nullable=True),
    )
    op.create_index(  # migration-design: allow blocking-index - same table and writers as the index above
        "ix_oauth_provider_client_awaiting_grant_source",
        "oauth_provider_client",
        ["registration_source", "created_at"],
        postgresql_where=sa.text("awaiting_grant"),
    )


def upgrade() -> None:
    if MULTI_TENANT:
        return
    with_bounded_lock_wait(
        op.get_bind(), _add, "Adding oauth_provider_client.awaiting_grant"
    )


def _drop() -> None:
    op.drop_column("oauth_provider_client", "registration_source")
    op.drop_column("oauth_provider_client", "awaiting_grant")


def downgrade() -> None:
    if MULTI_TENANT:
        return
    with_bounded_lock_wait(
        op.get_bind(), _drop, "Dropping oauth_provider_client.awaiting_grant"
    )
