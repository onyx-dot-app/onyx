"""The voice runtime's reads: the STT and TTS default models.

A voice model is a model_configuration with an STT or TTS capability under an
llm_provider. The STT and TTS defaults are the STT / TTS model roles. The admin
API manages voice providers as ordinary LLM providers (onyx/db/llm.py).

A user reaches a default only when its provider's access rules (public, groups,
agents) let them use it, as for chat. Voice runs outside any agent, so a
provider limited to agents serves no voice request.
"""

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from onyx.auth.permissions import Permission, has_global_permission
from onyx.db.enums import ModelRole
from onyx.db.llm import can_user_access_llm_provider, fetch_user_group_ids
from onyx.db.models import LLMProvider, ModelConfiguration, ModelRoleAssignment, User
from onyx.voice.interface import voice_provider_type_for_llm


class VoiceModelSelection(BaseModel):
    """The model that holds the STT or TTS role, with its provider."""

    # ORM rows ride inside, as in db/llm.py
    model_config = ConfigDict(arbitrary_types_allowed=True)

    provider: LLMProvider
    provider_type: str  # The voice type: "openai", "azure", "elevenlabs", "zoom"
    model_name: str


def _user_can_use(db_session: Session, user: User, provider: LLMProvider) -> bool:
    # A public provider open to every agent needs no group lookup.
    if provider.is_public and not provider.personas:
        return True
    return can_user_access_llm_provider(
        provider,
        fetch_user_group_ids(db_session, user),
        None,
        has_global_permission(user, Permission.MANAGE_LLMS),
    )


def _fetch_role_selection(
    db_session: Session, role: ModelRole, user: User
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
    if model is None or not _user_can_use(db_session, user, model.llm_provider):
        return None
    provider_type = voice_provider_type_for_llm(model.llm_provider.provider)
    if provider_type is None:
        return None
    return VoiceModelSelection(
        provider=model.llm_provider,
        provider_type=provider_type,
        model_name=model.name,
    )


def fetch_default_stt_provider(
    db_session: Session, user: User
) -> VoiceModelSelection | None:
    """The model that holds the STT role, with its provider, when `user` may
    use that provider."""
    return _fetch_role_selection(db_session, ModelRole.STT, user)


def fetch_default_tts_provider(
    db_session: Session, user: User
) -> VoiceModelSelection | None:
    """The model that holds the TTS role, with its provider, when `user` may
    use that provider."""
    return _fetch_role_selection(db_session, ModelRole.TTS, user)
