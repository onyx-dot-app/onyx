"""The voice runtime's reads: the STT and TTS default models.

A voice model is a model_configuration with an STT or TTS capability under an
llm_provider. The STT and TTS defaults are the STT / TTS model roles. The admin
API manages voice providers as ordinary LLM providers (onyx/db/llm.py).
"""

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from onyx.db.enums import ModelRole
from onyx.db.models import LLMProvider, ModelConfiguration, ModelRoleAssignment
from onyx.voice.interface import voice_provider_type_for_llm


class VoiceModelSelection(BaseModel):
    """The model that holds the STT or TTS role, with its provider."""

    # ORM rows ride inside, as in db/llm.py
    model_config = ConfigDict(arbitrary_types_allowed=True)

    provider: LLMProvider
    provider_type: str  # The voice type: "openai", "azure", "elevenlabs", "zoom"
    model_name: str


def _fetch_role_selection(
    db_session: Session, role: ModelRole
) -> VoiceModelSelection | None:
    model = db_session.scalar(
        select(ModelConfiguration)
        .options(selectinload(ModelConfiguration.llm_provider))
        .join(
            ModelRoleAssignment,
            ModelRoleAssignment.model_configuration_id == ModelConfiguration.id,
        )
        .where(ModelRoleAssignment.role == role)
    )
    if model is None:
        return None
    provider_type = voice_provider_type_for_llm(model.llm_provider.provider)
    if provider_type is None:
        return None
    return VoiceModelSelection(
        provider=model.llm_provider,
        provider_type=provider_type,
        model_name=model.name,
    )


def fetch_default_stt_provider(db_session: Session) -> VoiceModelSelection | None:
    """The model that holds the STT role, with its provider."""
    return _fetch_role_selection(db_session, ModelRole.STT)


def fetch_default_tts_provider(db_session: Session) -> VoiceModelSelection | None:
    """The model that holds the TTS role, with its provider."""
    return _fetch_role_selection(db_session, ModelRole.TTS)
