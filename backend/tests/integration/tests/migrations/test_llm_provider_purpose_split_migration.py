"""Migration a466739e2e2a: each llm_provider row serves one section (chat,
decision or voice). A row whose models span sections keeps its main section,
and each other section moves to a new row with copied credentials and access."""

from collections.abc import Generator, Sequence
from typing import Any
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

PREVIOUS_REVISION = "6e144432ce76"
SPLIT_REVISION = "a466739e2e2a"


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
        # No pool, like the `isolated_engine` fixture: no session state from
        # the migrations reaches a shared connection.
        poolclass=NullPool,
    )
    # The outer finally restores head even when setup or cleanup fails.
    try:
        downgrade_postgres(
            database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
        )
        # The seeded rows take the voice roles; give them back afterwards.
        with engine.begin() as conn:
            saved_roles = (
                conn.execute(
                    text(
                        "SELECT role, model_configuration_id FROM model_role "
                        "WHERE role IN ('STT', 'TTS')"
                    )
                )
                .tuples()
                .all()
            )
            conn.execute(text("DELETE FROM model_role WHERE role IN ('STT', 'TTS')"))
        try:
            yield engine
        finally:
            # The rows and roles are restored even when this downgrade fails.
            try:
                downgrade_postgres(
                    database=POSTGRES_DB,
                    config_name="alembic",
                    revision=PREVIOUS_REVISION,
                )
            finally:
                _remove_seed_rows(engine, suffix, saved_roles)
    finally:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        engine.dispose()


def _remove_seed_rows(
    engine: Engine, suffix: str, saved_roles: Sequence[tuple[Any, Any]]
) -> None:
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM model_role WHERE role IN ('STT', 'TTS')"))
        conn.execute(
            text(
                "DELETE FROM llm_provider__user_group WHERE llm_provider_id IN "
                "(SELECT id FROM llm_provider WHERE name LIKE :pattern)"
            ),
            {"pattern": f"%-{suffix}%"},
        )
        conn.execute(
            text("DELETE FROM llm_provider WHERE name LIKE :pattern"),
            {"pattern": f"%-{suffix}%"},
        )
        conn.execute(
            text("DELETE FROM user_group WHERE name = :name"),
            {"name": f"group-{suffix}"},
        )
        for role, model_id in saved_roles:
            conn.execute(
                text(
                    "INSERT INTO model_role (role, model_configuration_id) "
                    "VALUES (:role, :model_id)"
                ),
                {"role": role, "model_id": model_id},
            )


def _insert_provider(
    conn: Connection,
    *,
    name: str | None,
    provider: str,
    voice_config: str | None = None,
    is_public: bool = True,
    is_auto_mode: bool = False,
) -> int:
    return conn.execute(
        text(
            "INSERT INTO llm_provider (name, provider, api_key, api_secret, "
            "api_base, custom_config, voice_config, is_public, is_auto_mode) "
            "VALUES (:name, :provider, :api_key, :api_secret, :api_base, "
            "CAST(:custom_config AS JSONB), CAST(:voice_config AS JSONB), "
            ":is_public, :is_auto_mode) RETURNING id"
        ),
        {
            "name": name,
            "provider": provider,
            "api_key": f"key-{provider}".encode(),
            "api_secret": f"secret-{provider}".encode(),
            "api_base": f"https://{provider}.example/v1",
            "custom_config": '{"header": "kept"}',
            "voice_config": voice_config,
            "is_public": is_public,
            "is_auto_mode": is_auto_mode,
        },
    ).scalar_one()


def _insert_model(
    conn: Connection,
    provider_id: int,
    name: str,
    flows: list[str],
    is_visible: bool = True,
) -> int:
    model_id = conn.execute(
        text(
            "INSERT INTO model_configuration (llm_provider_id, name, is_visible, "
            "custom_display_name) VALUES (:provider_id, :name, :is_visible, "
            ":custom_display_name) RETURNING id"
        ),
        {
            "provider_id": provider_id,
            "name": name,
            "is_visible": is_visible,
            "custom_display_name": f"Custom {name}",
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
    return model_id


def _providers(conn: Connection, like: str) -> dict[str, Any]:
    rows = conn.execute(
        text(
            "SELECT id, name, provider, purpose, api_key, api_secret, api_base, "
            "custom_config, voice_config, is_public, is_auto_mode "
            "FROM llm_provider WHERE name LIKE :like"
        ),
        {"like": like},
    ).all()
    return {row.name: row for row in rows}


def _models(conn: Connection, provider_id: int) -> dict[str, tuple[int, set[str]]]:
    rows = conn.execute(
        text(
            "SELECT mc.id, mc.name, f.llm_model_flow_type "
            "FROM model_configuration AS mc "
            "LEFT JOIN llm_model_flow AS f ON f.model_configuration_id = mc.id "
            "WHERE mc.llm_provider_id = :provider_id"
        ),
        {"provider_id": provider_id},
    ).all()
    models: dict[str, tuple[int, set[str]]] = {}
    for model_id, name, flow in rows:
        models.setdefault(name, (model_id, set()))[1].update({flow} if flow else set())
    return models


def _role_model_id(conn: Connection, role: str) -> int | None:
    return conn.execute(
        text("SELECT model_configuration_id FROM model_role WHERE role = :role"),
        {"role": role},
    ).scalar()


def test_mixed_providers_split_by_purpose(engine: Engine, suffix: str) -> None:
    openai = f"openai-{suffix}"
    router = f"router-{suffix}"
    zoom = f"zoom-{suffix}"
    scribe = f"scribe-{suffix}"
    azure = f"azure-{suffix}"
    with engine.begin() as conn:
        group_id = conn.execute(
            text(
                "INSERT INTO user_group (name, is_up_to_date, is_up_for_deletion, "
                "is_default, incognito_enabled) VALUES (:name, true, false, "
                "false, false) RETURNING id"
            ),
            {"name": f"group-{suffix}"},
        ).scalar_one()

        # OpenAI: chat, a chat model with a decision capability, and voice.
        openai_id = _insert_provider(
            conn,
            name=openai,
            provider="openai",
            voice_config='{"default_voice": "nova"}',
            is_public=False,
            is_auto_mode=True,
        )
        conn.execute(
            text(
                "INSERT INTO llm_provider__user_group (llm_provider_id, "
                "user_group_id) VALUES (:provider_id, :group_id)"
            ),
            {"provider_id": openai_id, "group_id": group_id},
        )
        chat_id = _insert_model(conn, openai_id, "gpt-6-sol", ["CHAT", "VISION"])
        dual_id = _insert_model(conn, openai_id, "gpt-6-luna", ["CHAT", "DECISION"])
        whisper_id = _insert_model(conn, openai_id, "whisper-1", ["STT"])
        tts_id = _insert_model(conn, openai_id, "tts-1", ["TTS"])
        conn.execute(
            text(
                "INSERT INTO model_role (role, model_configuration_id) VALUES "
                "('STT', :whisper_id), ('TTS', :tts_id)"
            ),
            {"whisper_id": whisper_id, "tts_id": tts_id},
        )
        conn.execute(
            text(
                "INSERT INTO model_cost_override (model_configuration_id, "
                "input_cost_per_mtok, output_cost_per_mtok) "
                "VALUES (:model_id, 1.5, 6)"
            ),
            {"model_id": dual_id},
        )

        # OpenRouter made on the decision page: decision models only.
        router_id = _insert_provider(conn, name=router, provider="openrouter")
        _insert_model(conn, router_id, "vendor/judge", ["DECISION"], is_visible=False)

        # One Zoom row with decision models and Scribe.
        zoom_id = _insert_provider(
            conn,
            name=zoom,
            provider="zoom_ai",
            voice_config='{"language": "fr-FR"}',
        )
        _insert_model(conn, zoom_id, "zoom-decisions", ["DECISION"], is_visible=False)
        scribe_model_id = _insert_model(conn, zoom_id, "scribe-live", ["STT"])

        # A Zoom row with Scribe only, and a voice-only type.
        scribe_id = _insert_provider(conn, name=scribe, provider="zoom_ai")
        _insert_model(conn, scribe_id, "scribe-live", ["STT"])
        azure_id = _insert_provider(conn, name=azure, provider="azure_speech")
        _insert_model(conn, azure_id, "neural", ["TTS"])

    upgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=SPLIT_REVISION
    )

    with engine.connect() as conn:
        rows = _providers(conn, f"%-{suffix}%")
        assert set(rows) == {
            openai,
            f"{openai} (Decisions)",
            f"{openai} (Voice)",
            router,
            zoom,
            f"{zoom} (Voice)",
            scribe,
            azure,
        }

        # The OpenAI row keeps chat; its chat model keeps its id and role.
        openai_row = rows[openai]
        assert openai_row.id == openai_id
        assert openai_row.purpose == "CHAT"
        assert openai_row.is_auto_mode is True
        assert openai_row.voice_config is None
        openai_models = _models(conn, openai_id)
        assert openai_models == {
            "gpt-6-sol": (chat_id, {"CHAT", "VISION"}),
            "gpt-6-luna": (dual_id, {"CHAT"}),
        }

        # The decision section: a copy of the dual model with its decision
        # capability and the cost override; credentials and access copied.
        decisions = rows[f"{openai} (Decisions)"]
        assert decisions.purpose == "DECISION"
        assert decisions.provider == "openai"
        assert bytes(decisions.api_key) == b"key-openai"
        assert bytes(decisions.api_secret) == b"secret-openai"
        assert decisions.api_base == "https://openai.example/v1"
        assert decisions.custom_config == {"header": "kept"}
        assert decisions.voice_config is None
        assert decisions.is_public is False
        assert decisions.is_auto_mode is False
        decision_models = _models(conn, decisions.id)
        assert set(decision_models) == {"gpt-6-luna"}
        copy_id, copy_flows = decision_models["gpt-6-luna"]
        assert copy_id != dual_id and copy_flows == {"DECISION"}
        assert conn.execute(
            text(
                "SELECT input_cost_per_mtok, output_cost_per_mtok "
                "FROM model_cost_override WHERE model_configuration_id = :id"
            ),
            {"id": copy_id},
        ).one() == (1.5, 6)
        for row in (decisions, rows[f"{openai} (Voice)"]):
            assert conn.execute(
                text(
                    "SELECT user_group_id FROM llm_provider__user_group "
                    "WHERE llm_provider_id = :id"
                ),
                {"id": row.id},
            ).scalars().all() == [group_id]

        # The voice section: the voice models moved, with their ids and roles.
        voice = rows[f"{openai} (Voice)"]
        assert voice.purpose == "VOICE"
        assert voice.voice_config == {"default_voice": "nova"}
        assert _models(conn, voice.id) == {
            "whisper-1": (whisper_id, {"STT"}),
            "tts-1": (tts_id, {"TTS"}),
        }
        assert _role_model_id(conn, "STT") == whisper_id
        assert _role_model_id(conn, "TTS") == tts_id

        # A decision-only row becomes a decision row in place.
        assert rows[router].purpose == "DECISION"
        assert set(_models(conn, router_id)) == {"vendor/judge"}

        # Zoom keeps decisions; Scribe moves to its own voice row.
        assert rows[zoom].purpose == "DECISION"
        assert rows[zoom].voice_config is None
        assert set(_models(conn, zoom_id)) == {"zoom-decisions"}
        zoom_voice = rows[f"{zoom} (Voice)"]
        assert zoom_voice.purpose == "VOICE"
        assert bytes(zoom_voice.api_secret) == b"secret-zoom_ai"
        assert zoom_voice.voice_config == {"language": "fr-FR"}
        assert _models(conn, zoom_voice.id) == {
            "scribe-live": (scribe_model_id, {"STT"}),
        }

        assert rows[scribe].purpose == "VOICE"
        assert rows[azure].purpose == "VOICE"
