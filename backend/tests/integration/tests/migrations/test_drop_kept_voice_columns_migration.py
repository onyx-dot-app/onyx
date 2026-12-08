"""Migration d26d57de2b06 drops the voice_provider table and the columns that
609429379ca0 and 6e144432ce76 kept for one release. Some schemas lost them to
the earlier versions of those revisions, so the drop must also pass there."""

from collections.abc import Generator

import pytest
from sqlalchemy import Engine, create_engine, text

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

PREVIOUS_REVISION = "6f3e2a9c1b7d"
DROP_REVISION = "d26d57de2b06"
KEPT_COLUMNS = {
    ("llm_provider", "zoom_voice_provider_id"),
    ("llm_model_flow", "is_default"),
    ("image_generation_config", "is_default"),
}


def _kept_objects(engine: Engine) -> tuple[set[tuple[str, str]], bool]:
    with engine.connect() as conn:
        columns = {
            (table, column)
            for table, column in conn.execute(
                text(
                    "SELECT table_name, column_name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() "
                    "AND (table_name, column_name) IN "
                    "(('llm_provider', 'zoom_voice_provider_id'), "
                    "('llm_model_flow', 'is_default'), "
                    "('image_generation_config', 'is_default'))"
                )
            ).tuples()
        }
        table = conn.execute(
            text("SELECT to_regclass('voice_provider') IS NOT NULL")
        ).scalar_one()
    return columns, table


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    downgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
    )
    engine = create_engine(
        build_connection_string(
            db=POSTGRES_DB,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            db_api=SYNC_DB_API,
        )
    )
    try:
        yield engine
    finally:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        engine.dispose()


def test_upgrade_drops_the_kept_objects(engine: Engine) -> None:
    assert _kept_objects(engine) == (KEPT_COLUMNS, True)

    upgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=DROP_REVISION
    )

    assert _kept_objects(engine) == (set(), False)


def test_upgrade_passes_when_an_earlier_version_already_dropped_them(
    engine: Engine,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("ALTER TABLE llm_provider DROP COLUMN zoom_voice_provider_id")
        )
        conn.execute(text("DROP TABLE voice_provider"))
        conn.execute(text("ALTER TABLE llm_model_flow DROP COLUMN is_default"))
        conn.execute(text("ALTER TABLE image_generation_config DROP COLUMN is_default"))

    upgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=DROP_REVISION
    )

    assert _kept_objects(engine) == (set(), False)
