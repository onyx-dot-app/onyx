"""add the columns for the backfill of new parents

index_attempt.backfill_parent_raw_node_ids is nullable without a default, and
connector_credential_pair.hierarchy_nodes_linked has a constant default, so
both changes touch only the catalog. Each runs in with_bounded_lock_wait, so a
long writer cannot queue other writes behind the brief ACCESS EXCLUSIVE lock.

A pair that has indexed with success and has a hierarchy node link starts with
hierarchy_nodes_linked set: its runs stored links, so a new link shows a new
parent. A pair with no link comes from a version that stored none, and a pair
with no success has not read every parent yet. The next complete run sets the
value for them. The update reads one index entry for each pair
(ix_hierarchy_node_cc_pair_connector_credential).

Revision ID: c7483751bdac
Revises: 60e708be4c35
Create Date: 2026-12-16 10:00:00.000000

"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "c7483751bdac"
down_revision = "60e708be4c35"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "index_attempt",
            sa.Column(
                "backfill_parent_raw_node_ids", postgresql.JSONB(), nullable=True
            ),
        ),
        "Adding index_attempt.backfill_parent_raw_node_ids",
    )
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "connector_credential_pair",
            sa.Column(
                "hierarchy_nodes_linked",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
        ),
        "Adding connector_credential_pair.hierarchy_nodes_linked",
    )
    op.execute(
        """
        UPDATE connector_credential_pair AS cc_pair
        SET hierarchy_nodes_linked = true
        WHERE cc_pair.last_successful_index_time IS NOT NULL
          AND EXISTS (
            SELECT 1
            FROM hierarchy_node_by_connector_credential_pair AS link
            WHERE link.connector_id = cc_pair.connector_id
              AND link.credential_id = cc_pair.credential_id
        )
        """
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("connector_credential_pair", "hierarchy_nodes_linked"),
        "Dropping connector_credential_pair.hierarchy_nodes_linked",
    )
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("index_attempt", "backfill_parent_raw_node_ids"),
        "Dropping index_attempt.backfill_parent_raw_node_ids",
    )
