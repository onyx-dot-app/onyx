"""move voice providers into llm providers

Revision ID: d691cb3d06ce
Revises: 060e1af48385
Create Date: 2026-12-04 11:05:00.549292

Voice providers become llm_provider rows. Each voice_provider row moves to an
llm_provider with its STT / TTS models as model_configuration rows (with STT /
TTS capability flows), and its default flags become STT / TTS model_role rows.
`llm_provider` gets `api_secret` (Zoom signs with a key and secret) and
`voice_config` (voice settings and the default voice).

A Zoom row that a Zoom Decisions provider links moves onto that provider, so
one zoom_ai provider holds the key, secret, Scribe model and decision models.
Other rows each get a new provider: openai, azure_speech, elevenlabs or
zoom_ai. The voice_provider table and llm_provider.zoom_voice_provider_id
stay until the next release drops them. The link also stays set: the previous
release reads the Zoom Decisions credentials through it.
"""

import json
from typing import Any

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection
from pydantic import BaseModel

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "d691cb3d06ce"
down_revision = "060e1af48385"
branch_labels = None
depends_on = None

VOICE_TO_LLM_PROVIDER_TYPE = {
    "openai": "openai",
    "azure": "azure_speech",
    "elevenlabs": "elevenlabs",
    "zoom": "zoom_ai",
}
DEFAULT_VOICE_KEY = "default_voice"
# The model each legacy client used when its row named none, as
# (STT, TTS). A connection that worked with no model name keeps working.
LEGACY_FALLBACK_MODELS: dict[str, tuple[str | None, str | None]] = {
    "openai": ("whisper-1", "tts-1"),
    "azure": ("azure-speech-stt", "azure-speech-tts"),
    "elevenlabs": ("scribe_v1", "eleven_multilingual_v2"),
    "zoom": ("scribe-live", None),
}


class _VoiceRow(BaseModel):
    """A voice_provider row as this revision reads it."""

    id: int
    provider_type: str | None
    custom_config: dict[str, Any] | None
    stt_model: str | None
    tts_model: str | None
    default_voice: str | None
    is_default_stt: bool
    is_default_tts: bool


def _add_columns() -> None:
    op.add_column("llm_provider", sa.Column("api_secret", sa.LargeBinary()))
    op.add_column("llm_provider", sa.Column("voice_config", postgresql.JSONB()))


def _drop_columns() -> None:
    op.drop_column("llm_provider", "voice_config")
    op.drop_column("llm_provider", "api_secret")


def _voice_config(row: _VoiceRow) -> str | None:
    config: dict[str, Any] = dict(row.custom_config or {})
    if row.default_voice:
        config[DEFAULT_VOICE_KEY] = row.default_voice
    if row.custom_config is None and not row.default_voice:
        return None
    return json.dumps(config)


def _ensure_voice_model(
    bind: Connection, provider_id: int, name: str, flow: str
) -> int:
    model_id = bind.execute(
        sa.text(
            "SELECT id FROM model_configuration "
            "WHERE llm_provider_id = :provider_id AND name = :name"
        ),
        {"provider_id": provider_id, "name": name},
    ).scalar()
    if model_id is None:
        model_id = bind.execute(
            sa.text(
                "INSERT INTO model_configuration (llm_provider_id, name, is_visible) "
                "VALUES (:provider_id, :name, true) RETURNING id"
            ),
            {"provider_id": provider_id, "name": name},
        ).scalar_one()
    else:
        bind.execute(
            sa.text("UPDATE model_configuration SET is_visible = true WHERE id = :id"),
            {"id": model_id},
        )
    bind.execute(
        sa.text(
            "INSERT INTO llm_model_flow (llm_model_flow_type, model_configuration_id) "
            "VALUES (:flow, :model_id) ON CONFLICT DO NOTHING"
        ),
        {"flow": flow, "model_id": model_id},
    )
    return model_id


def _set_role(bind: Connection, role: str, model_id: int) -> None:
    bind.execute(
        sa.text(
            "INSERT INTO model_role (role, model_configuration_id) "
            "VALUES (:role, :model_id) "
            "ON CONFLICT (role) DO UPDATE "
            "SET model_configuration_id = EXCLUDED.model_configuration_id"
        ),
        {"role": role, "model_id": model_id},
    )


def _move_voice_providers(bind: Connection) -> None:
    rows = [
        _VoiceRow.model_validate(dict(result._mapping))
        for result in bind.execute(
            sa.text(
                "SELECT id, provider_type, custom_config, stt_model, tts_model, "
                "default_voice, is_default_stt, is_default_tts "
                "FROM voice_provider ORDER BY id"
            )
        )
    ]
    for row in rows:
        voice_type = (row.provider_type or "").strip().lower()
        llm_type = VOICE_TO_LLM_PROVIDER_TYPE.get(voice_type)
        if llm_type is None:
            continue
        params = {"voice_id": row.id, "voice_config": _voice_config(row)}

        provider_id = (
            bind.execute(
                sa.text(
                    "SELECT id FROM llm_provider "
                    "WHERE zoom_voice_provider_id = :voice_id"
                ),
                params,
            ).scalar()
            if voice_type == "zoom"
            else None
        )
        if provider_id is not None:
            bind.execute(
                sa.text(
                    "UPDATE llm_provider SET api_key = vp.api_key, "
                    "api_secret = vp.api_secret, api_base = vp.api_base, "
                    "voice_config = CAST(:voice_config AS JSONB) "
                    "FROM voice_provider AS vp "
                    "WHERE vp.id = :voice_id AND llm_provider.id = :provider_id"
                ),
                {**params, "provider_id": provider_id},
            )
        else:
            provider_id = bind.execute(
                sa.text(
                    "INSERT INTO llm_provider (name, provider, api_key, api_secret, "
                    "api_base, voice_config, is_public, is_auto_mode) "
                    "SELECT vp.name, :llm_type, vp.api_key, vp.api_secret, "
                    "vp.api_base, CAST(:voice_config AS JSONB), true, false "
                    "FROM voice_provider AS vp WHERE vp.id = :voice_id "
                    "RETURNING id"
                ),
                {**params, "llm_type": llm_type},
            ).scalar_one()

        fallback_stt, fallback_tts = LEGACY_FALLBACK_MODELS[voice_type]
        stt_model = row.stt_model or fallback_stt
        if stt_model:
            stt_model_id = _ensure_voice_model(bind, provider_id, stt_model, "STT")
            if row.is_default_stt:
                _set_role(bind, "STT", stt_model_id)
        tts_model = row.tts_model or fallback_tts
        if tts_model:
            tts_model_id = _ensure_voice_model(bind, provider_id, tts_model, "TTS")
            if row.is_default_tts:
                _set_role(bind, "TTS", tts_model_id)


def upgrade() -> None:
    bind = op.get_bind()
    with_bounded_lock_wait(
        bind, _add_columns, "Adding llm_provider.api_secret and voice_config"
    )
    _move_voice_providers(bind)


def downgrade() -> None:
    bind = op.get_bind()
    # The voice_provider rows are still in place. Link each Zoom row back to the
    # Zoom provider that holds its unchanged key.
    bind.execute(
        sa.text(
            "UPDATE llm_provider SET zoom_voice_provider_id = vp.id "
            "FROM voice_provider AS vp "
            "WHERE llm_provider.provider = 'zoom_ai' "
            "AND llm_provider.zoom_voice_provider_id IS NULL "
            "AND lower(trim(vp.provider_type)) = 'zoom' "
            "AND vp.api_key = llm_provider.api_key "
            "AND NOT EXISTS (SELECT 1 FROM llm_provider AS other "
            "WHERE other.zoom_voice_provider_id = vp.id)"
        )
    )
    # The older code reads neither the STT / TTS roles nor their flows.
    bind.execute(sa.text("DELETE FROM model_role WHERE role IN ('STT', 'TTS')"))
    bind.execute(
        sa.text(
            "DELETE FROM model_configuration AS mc "
            "WHERE EXISTS (SELECT 1 FROM llm_model_flow AS f "
            "WHERE f.model_configuration_id = mc.id "
            "AND f.llm_model_flow_type IN ('STT', 'TTS')) "
            "AND NOT EXISTS (SELECT 1 FROM llm_model_flow AS f "
            "WHERE f.model_configuration_id = mc.id "
            "AND f.llm_model_flow_type NOT IN ('STT', 'TTS'))"
        )
    )
    bind.execute(
        sa.text(
            "DELETE FROM llm_model_flow WHERE llm_model_flow_type IN ('STT', 'TTS')"
        )
    )
    # Voice providers this revision or later code made, now without models.
    bind.execute(
        sa.text(
            "DELETE FROM llm_provider AS p "
            "WHERE (p.provider IN ('azure_speech', 'elevenlabs') "
            "OR (p.voice_config IS NOT NULL AND p.zoom_voice_provider_id IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM model_configuration AS mc "
            "WHERE mc.llm_provider_id = p.id)))"
        )
    )
    # A linked Zoom Decisions provider reads its credentials from the voice row.
    bind.execute(
        sa.text(
            "UPDATE llm_provider SET api_key = NULL "
            "WHERE provider = 'zoom_ai' AND zoom_voice_provider_id IS NOT NULL"
        )
    )
    with_bounded_lock_wait(
        bind, _drop_columns, "Dropping llm_provider.api_secret and voice_config"
    )
