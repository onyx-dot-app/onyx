import json

import pytest
from alembic.config import Config as AlembicConfig
from pytest_alembic.config import Config
from pytest_alembic.runner import MigrationContext
from sqlalchemy import Engine, text

REVISION = "bcace6e80f4e"
DOWN_REVISION = "0a34916268a7"

V1_SCRAPE_URL = "https://api.firecrawl.dev/v1/scrape"
V2_SCRAPE_URL = "https://api.firecrawl.dev/v2/scrape"
SELF_HOSTED_V1_SCRAPE_URL = "https://firecrawl.internal.example.com/v1/scrape"


@pytest.fixture
def alembic_config() -> Config:
    return Config(alembic_config=AlembicConfig("alembic.ini", ini_section="alembic"))


@pytest.mark.alembic
def test_hosted_firecrawl_v1_scrape_url_moves_to_v2(
    alembic_runner: MigrationContext, alembic_engine: Engine
) -> None:
    alembic_runner.migrate_up_to(DOWN_REVISION)
    seeded = {
        "hosted-v1": ("firecrawl", {"base_url": V1_SCRAPE_URL, "timeout_seconds": 30}),
        "hosted-v2": ("firecrawl", {"base_url": V2_SCRAPE_URL}),
        "self-hosted-v1": ("firecrawl", {"base_url": SELF_HOSTED_V1_SCRAPE_URL}),
        "other-type-v1": ("onyx_web_crawler", {"base_url": V1_SCRAPE_URL}),
    }
    with alembic_engine.begin() as connection:
        for name, (provider_type, config) in seeded.items():
            connection.execute(
                text("""
                    INSERT INTO internet_content_provider
                        (name, provider_type, config, is_active)
                    VALUES (:name, :provider_type, CAST(:config AS jsonb), false)
                    """),
                {
                    "name": name,
                    "provider_type": provider_type,
                    "config": json.dumps(config),
                },
            )

    alembic_runner.migrate_up_to(REVISION)

    with alembic_engine.connect() as connection:
        rows = connection.execute(
            text("SELECT name, config FROM internet_content_provider")
        ).all()
    configs = {row.name: row.config for row in rows}
    assert configs == {
        "hosted-v1": {"base_url": V2_SCRAPE_URL, "timeout_seconds": 30},
        "hosted-v2": {"base_url": V2_SCRAPE_URL},
        "self-hosted-v1": {"base_url": SELF_HOSTED_V1_SCRAPE_URL},
        "other-type-v1": {"base_url": V1_SCRAPE_URL},
    }
