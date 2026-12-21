"""add oauth provider client awaiting grant

Registration sets awaiting_grant. User approval clears it. The daily cleanup
deletes a client that still awaits a grant 24 hours after registration, and
registration counts these clients against an hourly cap.

Rows that exist before this revision get false. Their grants are in the
tenant schemas, so the column treats them as granted and the 90-day idle rule
removes the unused ones.

Index questions: (1) The shared registry holds one row per registered MCP
client across all tenants, tens of thousands at most, plus at most 24,000 rows
that await a grant. (2) Client registration and the first lookup of a client
in each 5 minutes write to it. A blocked write delays an MCP client connection
for the build, which takes well under a second on this size. (3) No. The table
is in public only.

Revision ID: 0a7a00b438b8
Revises: af8d808d89dd
Create Date: 2026-12-21 10:04:30.784598

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "0a7a00b438b8"
down_revision = "af8d808d89dd"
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
        schema="public",
    )
    op.create_index(  # migration-design: allow blocking-index - tens of thousands of client rows; written by MCP client registration and lookups
        "ix_oauth_provider_client_awaiting_grant_created_at",
        "oauth_provider_client",
        ["created_at"],
        postgresql_where=sa.text("awaiting_grant"),
        schema="public",
    )


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _add, "Adding oauth_provider_client.awaiting_grant"
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column(
            "oauth_provider_client", "awaiting_grant", schema="public"
        ),
        "Dropping oauth_provider_client.awaiting_grant",
    )
