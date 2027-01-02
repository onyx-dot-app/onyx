"""move firecrawl v1 scrape url to v2

Revision ID: bcace6e80f4e
Revises: 0a34916268a7
Create Date: 2026-12-22 12:47:52.017693

"""

from alembic import op
from sqlalchemy import text

# revision identifiers, used by Alembic.
revision = "bcace6e80f4e"
down_revision = "0a34916268a7"
branch_labels = None
depends_on = None

FIRECRAWL_V1_SCRAPE_URL = "https://api.firecrawl.dev/v1/scrape"
FIRECRAWL_V2_SCRAPE_URL = "https://api.firecrawl.dev/v2/scrape"


def upgrade() -> None:
    # Firecrawl's hosted API answers /v1/scrape with 410 Gone.
    op.get_bind().execute(
        text("""
            UPDATE internet_content_provider
            SET config = jsonb_set(config, '{base_url}', to_jsonb(CAST(:v2 AS text)))
            WHERE provider_type = 'firecrawl'
              AND config ->> 'base_url' = :v1
            """),
        {"v1": FIRECRAWL_V1_SCRAPE_URL, "v2": FIRECRAWL_V2_SCRAPE_URL},
    )


def downgrade() -> None:
    # The v1 endpoint no longer works, so restoring it would only break the provider.
    pass
