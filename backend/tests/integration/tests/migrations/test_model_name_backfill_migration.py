"""Migration 7c2e9b1d4f60 stores the name each model showed before it, so
nothing changes on screen: the admin's custom name, else the stored name, else
the readable name the API built (a voice model's catalog name, else the model
map's name). A name equal to the model's own name is stored as null."""

from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.pool import NullPool

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

PREVIOUS_REVISION = "b7d4e9a1c2f3"


@pytest.fixture
def suffix() -> str:
    return uuid4().hex[:8]


@pytest.fixture
def engine(suffix: str) -> Generator[Engine, None, None]:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    engine = create_engine(
        build_connection_string(
            db=POSTGRES_DB,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            db_api=SYNC_DB_API,
        ),
        poolclass=NullPool,
    )
    try:
        downgrade_postgres(
            database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
        )
        yield engine
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM llm_provider WHERE name LIKE :pattern"),
                {"pattern": f"%-{suffix}"},
            )
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        engine.dispose()


def _insert_provider(conn: Connection, provider: str, suffix: str) -> int:
    return conn.execute(
        text(
            "INSERT INTO llm_provider (name, provider, is_public, is_auto_mode) "
            "VALUES (:name, :provider, true, false) RETURNING id"
        ),
        {"name": f"{provider}-{suffix}", "provider": provider},
    ).scalar_one()


def _insert_model(
    conn: Connection,
    provider_id: int,
    name: str,
    *,
    display_name: str | None = None,
    custom_display_name: str | None = None,
    flows: tuple[str, ...] = ("CHAT",),
) -> None:
    model_id = conn.execute(
        text(
            "INSERT INTO model_configuration (llm_provider_id, name, is_visible, "
            "display_name, custom_display_name) VALUES (:provider_id, :name, "
            "true, :display_name, :custom_display_name) RETURNING id"
        ),
        {
            "provider_id": provider_id,
            "name": name,
            "display_name": display_name,
            "custom_display_name": custom_display_name,
        },
    ).scalar_one()
    for flow in flows:
        conn.execute(
            text(
                "INSERT INTO llm_model_flow (llm_model_flow_type, "
                "model_configuration_id) VALUES (:flow, :model_id)"
            ),
            {"flow": flow, "model_id": model_id},
        )


def _names(conn: Connection, provider_id: int) -> dict[str, str | None]:
    rows = conn.execute(
        text(
            "SELECT name, display_name FROM model_configuration "
            "WHERE llm_provider_id = :provider_id"
        ),
        {"provider_id": provider_id},
    ).all()
    return {row[0]: row[1] for row in rows}


def test_backfill_keeps_the_names_models_showed(engine: Engine, suffix: str) -> None:
    with engine.begin() as conn:
        openai_id = _insert_provider(conn, "openai", suffix)
        _insert_model(
            conn,
            openai_id,
            "gpt-6-luna",
            display_name="Stored Luna",
            custom_display_name="  My Luna  ",
        )
        _insert_model(conn, openai_id, "gpt-6-sol", display_name="Stored Sol")
        _insert_model(conn, openai_id, "my-model", display_name="my-model")
        _insert_model(conn, openai_id, "openai/whisper-1", flows=("STT",))
        _insert_model(conn, openai_id, "transcription-prod", flows=("STT",))
        cohere_id = _insert_provider(conn, "cohere", suffix)
        _insert_model(conn, cohere_id, "c4ai-aya-expanse-32b")

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")

    with engine.connect() as conn:
        assert _names(conn, openai_id) == {
            # The admin's custom name wins, trimmed.
            "gpt-6-luna": "My Luna",
            # Else the stored name.
            "gpt-6-sol": "Stored Sol",
            # A name equal to the model's own name is stored as null.
            "my-model": None,
            # A prefixed voice row keeps its voice-catalog name.
            "openai/whisper-1": "Whisper v1",
            # A voice row the catalog does not know showed its own name.
            "transcription-prod": None,
        }
        # A catalog model with no stored name keeps the catalog's name.
        assert _names(conn, cohere_id) == {"c4ai-aya-expanse-32b": "Aya Expanse 32B"}
