"""delete craft tokens and notifications

Craft was removed. This deletes its sandbox tokens, its intro announcement
and its approval request notifications.

Revision ID: d50e6cd658ac
Revises: 5b34675f100f
Create Date: 2026-12-02 10:25:55.286950

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "d50e6cd658ac"
down_revision = "5b34675f100f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM personal_access_token WHERE pat_type = 'CRAFT'")
    op.execute(
        """
        DELETE FROM notification
        WHERE notif_type = 'APPROVAL_REQUESTED'
           OR (
               notif_type = 'FEATURE_ANNOUNCEMENT'
               AND additional_data->>'feature' = 'build_mode'
           )
        """
    )


def downgrade() -> None:
    # Deleted rows are not restored.
    pass
