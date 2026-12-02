"""revoke craft tokens and delete craft notifications

Craft was removed. Its sandbox tokens are revoked so they can no longer
authenticate, and its intro announcement and approval request notifications
are deleted.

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
    # Same as a user revoke: is_revoked plus an expiry of now.
    op.execute(
        """
        UPDATE personal_access_token
        SET is_revoked = true, expires_at = NOW()
        WHERE pat_type = 'CRAFT'
          AND NOT is_revoked
          AND (expires_at IS NULL OR expires_at > NOW())
        """
    )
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
    # Revoked tokens and deleted notifications are not restored.
    pass
