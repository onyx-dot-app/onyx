"""drop sharepoint exhaustive_ad_enumeration config key

The SharePoint config no longer has the field, and the config forbids unknown
keys, so a saved connector that still holds it would fail to load.

Revision ID: 5b34675f100f
Revises: 78c400af5cba
Create Date: 2026-12-01 12:45:55.146677

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "5b34675f100f"
down_revision = "78c400af5cba"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE connector
        SET connector_specific_config =
            connector_specific_config - 'exhaustive_ad_enumeration'
        WHERE source = 'SHAREPOINT'
          AND connector_specific_config ? 'exhaustive_ad_enumeration'
        """
    )


def downgrade() -> None:
    # The older code reads a missing key as its default, so nothing to restore.
    pass
