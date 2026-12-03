"""drop removed marketplace reason codes

74d11eb22d removed the external repository limit and its two reason codes.
A sync result saved before it still holds them, so the marketplace page and
its next sync failed to read it. The entries keep their English reason.

Revision ID: c21ecb168ca8
Revises: 9d1eec8a2af8
Create Date: 2026-12-03 12:02:21.917213

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "c21ecb168ca8"
down_revision = "9d1eec8a2af8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE plugin_marketplace
        SET last_sync_result = (
            SELECT jsonb_agg(
                CASE
                    WHEN entry ->> 'reason_code' IN (
                        'external_repository_limit',
                        'external_repository_limit_without_login'
                    )
                    THEN jsonb_set(entry, '{reason_code}', 'null'::jsonb)
                    ELSE entry
                END
                ORDER BY position
            )
            FROM jsonb_array_elements(last_sync_result)
                WITH ORDINALITY AS entries(entry, position)
        )
        WHERE jsonb_typeof(last_sync_result) = 'array'
            AND jsonb_array_length(last_sync_result) > 0
            AND last_sync_result::text LIKE '%external_repository_limit%'
        """
    )


def downgrade() -> None:
    # The removed codes were only a translation key; the reason stays.
    pass
