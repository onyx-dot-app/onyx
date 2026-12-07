"""Migration d691cb3d06ce: voice_provider rows become llm_provider rows with
STT / TTS models, and the voice defaults become STT / TTS model_role rows. A
Zoom row linked to Zoom Decisions moves onto that zoom_ai provider."""

import json
from collections.abc import Generator
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, create_engine, text

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

PREVIOUS_REVISION = "060e1af48385"
# The backfill itself; later revisions drop voice_provider and
# zoom_voice_provider_id, which this test reads.
BACKFILL_REVISION = "d691cb3d06ce"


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
        )
    )
    downgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
    )
    # The seeded rows take the voice defaults; give them back afterwards.
    with engine.begin() as conn:
        saved_defaults = (
            conn.execute(
                text(
                    "SELECT id, is_default_stt, is_default_tts FROM voice_provider "
                    "WHERE is_default_stt OR is_default_tts"
                )
            )
            .tuples()
            .all()
        )
        conn.execute(
            text(
                "UPDATE voice_provider SET is_default_stt = false, "
                "is_default_tts = false"
            )
        )
    try:
        yield engine
    finally:
        # Back to the old schema, so the next upgrade moves the restored
        # defaults into the STT / TTS roles again.
        downgrade_postgres(
            database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
        )
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM llm_provider WHERE name LIKE :pattern"),
                {"pattern": f"%-{suffix}"},
            )
            conn.execute(
                text("DELETE FROM voice_provider WHERE name LIKE :pattern"),
                {"pattern": f"%-{suffix}"},
            )
            for voice_id, is_default_stt, is_default_tts in saved_defaults:
                conn.execute(
                    text(
                        "UPDATE voice_provider SET is_default_stt = :stt, "
                        "is_default_tts = :tts WHERE id = :id"
                    ),
                    {"id": voice_id, "stt": is_default_stt, "tts": is_default_tts},
                )
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        engine.dispose()


def _insert_voice(
    conn: Connection,
    *,
    name: str,
    provider_type: str,
    stt_model: str | None = None,
    tts_model: str | None = None,
    default_voice: str | None = None,
    custom_config: dict[str, Any] | None = None,
    is_default_stt: bool = False,
    is_default_tts: bool = False,
) -> int:
    return conn.execute(
        text(
            "INSERT INTO voice_provider (name, provider_type, api_key, api_secret, "
            "custom_config, stt_model, tts_model, default_voice, is_default_stt, "
            "is_default_tts) VALUES (:name, :provider_type, :api_key, :api_secret, "
            "CAST(:custom_config AS JSONB), :stt_model, :tts_model, :default_voice, "
            ":is_default_stt, :is_default_tts) RETURNING id"
        ),
        {
            "name": name,
            "provider_type": provider_type,
            "api_key": f"key-{name}".encode(),
            "api_secret": f"secret-{name}".encode(),
            "custom_config": (
                json.dumps(custom_config) if custom_config is not None else None
            ),
            "stt_model": stt_model,
            "tts_model": tts_model,
            "default_voice": default_voice,
            "is_default_stt": is_default_stt,
            "is_default_tts": is_default_tts,
        },
    ).scalar_one()


def _provider(conn: Connection, name: str) -> Any:
    return conn.execute(
        text(
            "SELECT id, provider, api_key, api_secret, voice_config, "
            "zoom_voice_provider_id, is_public, is_auto_mode "
            "FROM llm_provider WHERE name = :name"
        ),
        {"name": name},
    ).one()


def _models(conn: Connection, provider_id: int) -> dict[str, tuple[bool, set[str]]]:
    rows = conn.execute(
        text(
            "SELECT mc.name, mc.is_visible, f.llm_model_flow_type "
            "FROM model_configuration AS mc "
            "LEFT JOIN llm_model_flow AS f ON f.model_configuration_id = mc.id "
            "WHERE mc.llm_provider_id = :provider_id"
        ),
        {"provider_id": provider_id},
    ).all()
    models: dict[str, tuple[bool, set[str]]] = {}
    for name, is_visible, flow in rows:
        models.setdefault(name, (is_visible, set()))[1].update(
            {flow} if flow else set()
        )
    return models


def _role_model(conn: Connection, role: str) -> tuple[int, str] | None:
    row = conn.execute(
        text(
            "SELECT mc.llm_provider_id, mc.name FROM model_role AS r "
            "JOIN model_configuration AS mc ON mc.id = r.model_configuration_id "
            "WHERE r.role = :role"
        ),
        {"role": role},
    ).one_or_none()
    return (row[0], row[1]) if row else None


def test_voice_providers_move_into_llm_providers(engine: Engine, suffix: str) -> None:
    openai = f"openai-{suffix}"
    azure = f"azure-{suffix}"
    elevenlabs = f"elevenlabs-{suffix}"
    zoom = f"zoom-{suffix}"
    decisions = f"decisions-{suffix}"
    with engine.begin() as conn:
        _insert_voice(
            conn,
            name=openai,
            provider_type="openai",
            stt_model="whisper-1",
            tts_model="tts-1-hd",
            default_voice="nova",
            custom_config={},
            is_default_tts=True,
        )
        _insert_voice(
            conn,
            name=azure,
            provider_type="azure",
            stt_model="default",
            tts_model="neural",
            custom_config={"speech_region": "westus2", "stt_languages": ["en-US"]},
        )
        _insert_voice(
            conn, name=elevenlabs, provider_type="elevenlabs", tts_model="eleven_v3"
        )
        zoom_voice_id = _insert_voice(
            conn,
            name=zoom,
            provider_type="zoom",
            custom_config={"language": "en-US"},
            is_default_stt=True,
        )
        decisions_id = conn.execute(
            text(
                "INSERT INTO llm_provider (name, provider, zoom_voice_provider_id, "
                "is_public, is_auto_mode) VALUES (:name, 'zoom_ai', :voice_id, "
                "true, false) RETURNING id"
            ),
            {"name": decisions, "voice_id": zoom_voice_id},
        ).scalar_one()
        decision_model_id = conn.execute(
            text(
                "INSERT INTO model_configuration (llm_provider_id, name, is_visible) "
                "VALUES (:provider_id, 'zoom-decisions', false) RETURNING id"
            ),
            {"provider_id": decisions_id},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO llm_model_flow (llm_model_flow_type, "
                "model_configuration_id) VALUES ('DECISION', :model_id)"
            ),
            {"model_id": decision_model_id},
        )

    upgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=BACKFILL_REVISION
    )

    with engine.connect() as conn:
        openai_row = _provider(conn, openai)
        assert openai_row.provider == "openai"
        assert bytes(openai_row.api_key) == f"key-{openai}".encode()
        assert openai_row.voice_config == {"default_voice": "nova"}
        assert openai_row.is_public and not openai_row.is_auto_mode
        assert _models(conn, openai_row.id) == {
            "whisper-1": (True, {"STT"}),
            "tts-1-hd": (True, {"TTS"}),
        }
        assert _role_model(conn, "TTS") == (openai_row.id, "tts-1-hd")

        azure_row = _provider(conn, azure)
        assert azure_row.provider == "azure_speech"
        assert azure_row.voice_config == {
            "speech_region": "westus2",
            "stt_languages": ["en-US"],
        }
        assert _models(conn, azure_row.id) == {
            "default": (True, {"STT"}),
            "neural": (True, {"TTS"}),
        }

        elevenlabs_row = _provider(conn, elevenlabs)
        assert elevenlabs_row.provider == "elevenlabs"
        assert elevenlabs_row.voice_config is None
        assert _models(conn, elevenlabs_row.id) == {
            "eleven_v3": (True, {"TTS"}),
            # No STT model named: the client used scribe_v1.
            "scribe_v1": (True, {"STT"}),
        }

        # The Zoom row joins its Zoom Decisions provider; no second row is made.
        assert (
            conn.execute(
                text("SELECT count(*) FROM llm_provider WHERE name = :name"),
                {"name": zoom},
            ).scalar_one()
            == 0
        )
        zoom_row = _provider(conn, decisions)
        assert zoom_row.id == decisions_id
        assert zoom_row.zoom_voice_provider_id is None
        assert bytes(zoom_row.api_key) == f"key-{zoom}".encode()
        assert bytes(zoom_row.api_secret) == f"secret-{zoom}".encode()
        assert zoom_row.voice_config == {"language": "en-US"}
        assert _models(conn, decisions_id) == {
            "zoom-decisions": (False, {"DECISION"}),
            "scribe-live": (True, {"STT"}),
        }
        assert _role_model(conn, "STT") == (decisions_id, "scribe-live")
