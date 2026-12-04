"""Voice providers, stored as llm_provider rows with STT / TTS models.

A voice provider is an llm_provider with a voice-only type (Azure Speech,
ElevenLabs), a Zoom provider that holds the Zoom key and secret, or any
provider with an STT or TTS model. Its id is the llm_provider id. The STT and
TTS defaults are the STT / TTS model roles. The admin voice API reads and
writes voice providers through this module.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import ColumnElement, and_, delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from onyx.db.enums import LLMModelFlowType, ModelRole
from onyx.db.llm import (
    add_llm_provider__no_commit,
    add_model_configuration__no_commit,
    create_new_flow_mapping__no_commit,
    model_has_voice_flow,
    remove_llm_provider,
)
from onyx.db.model_configuration import (
    fetch_model_configuration_by_provider_id_and_name,
)
from onyx.db.models import (
    LLMProvider,
    ModelConfiguration,
    ModelRoleAssignment,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.constants import VOICE_ONLY_PROVIDER_NAMES, LlmProviderNames
from onyx.voice.interface import (
    build_voice_config,
    default_voice_from_config,
    llm_provider_type_for_voice,
    normalize_provider_type,
    voice_provider_type_for_llm,
    voice_settings_from_config,
)

ZOOM_VOICE_PROVIDER_TYPE = "zoom"
ZOOM_DECISION_MODELS: tuple[tuple[str, str], ...] = (
    ("zoom-decisions", "Zoom Decisions"),
    ("zoom-decisions-pro", "Zoom Decisions Pro"),
)

_ROLE_BY_FLOW: dict[LLMModelFlowType, ModelRole] = {
    LLMModelFlowType.STT: ModelRole.STT,
    LLMModelFlowType.TTS: ModelRole.TTS,
}


class VoiceProviderSnapshot(BaseModel):
    """One voice provider as the admin voice API shows it."""

    # ORM rows ride inside, as in db/llm.py
    model_config = ConfigDict(arbitrary_types_allowed=True)

    provider: LLMProvider
    provider_type: str  # The voice type: "openai", "azure", "elevenlabs", "zoom"
    stt_model: str | None
    tts_model: str | None
    is_default_stt: bool
    is_default_tts: bool
    default_voice: str | None
    settings: dict[str, Any] | None


class VoiceModelSelection(BaseModel):
    """The model that holds the STT or TTS role, with its provider."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    provider: LLMProvider
    provider_type: str
    model_name: str


def _voice_provider_clause() -> ColumnElement[bool]:
    return or_(
        LLMProvider.provider.in_(VOICE_ONLY_PROVIDER_NAMES),
        and_(
            LLMProvider.provider == LlmProviderNames.ZOOM_AI.value,
            LLMProvider.api_key.is_not(None),
        ),
        LLMProvider.model_configurations.any(model_has_voice_flow()),
    )


def _fetch_voice_role_model_ids(db_session: Session) -> dict[ModelRole, int]:
    rows = db_session.execute(
        select(
            ModelRoleAssignment.role, ModelRoleAssignment.model_configuration_id
        ).where(
            ModelRoleAssignment.role.in_([ModelRole.STT, ModelRole.TTS]),
            ModelRoleAssignment.model_configuration_id.is_not(None),
        )
    ).all()
    return {role: model_id for role, model_id in rows if model_id is not None}


def _models_with_flow(
    provider: LLMProvider, flow: LLMModelFlowType
) -> list[ModelConfiguration]:
    return sorted(
        (mc for mc in provider.model_configurations if flow in mc.llm_model_flow_types),
        key=lambda mc: (mc.name, mc.id),
    )


def _current_model(
    provider: LLMProvider, flow: LLMModelFlowType, role_model_id: int | None
) -> ModelConfiguration | None:
    """The provider's selected model for a direction: the visible one, and
    among several the one that holds the role."""
    visible = [mc for mc in _models_with_flow(provider, flow) if mc.is_visible]
    for mc in visible:
        if mc.id == role_model_id:
            return mc
    return visible[0] if visible else None


def _snapshot(
    provider: LLMProvider, role_model_ids: dict[ModelRole, int]
) -> VoiceProviderSnapshot:
    stt_role_id = role_model_ids.get(ModelRole.STT)
    tts_role_id = role_model_ids.get(ModelRole.TTS)
    stt = _current_model(provider, LLMModelFlowType.STT, stt_role_id)
    tts = _current_model(provider, LLMModelFlowType.TTS, tts_role_id)
    model_ids = {mc.id for mc in provider.model_configurations}
    return VoiceProviderSnapshot(
        provider=provider,
        provider_type=voice_provider_type_for_llm(provider.provider)
        or provider.provider,
        stt_model=stt.name if stt else None,
        tts_model=tts.name if tts else None,
        is_default_stt=stt_role_id in model_ids,
        is_default_tts=tts_role_id in model_ids,
        default_voice=default_voice_from_config(provider.voice_config),
        settings=voice_settings_from_config(provider.voice_config),
    )


def _fetch_voice_llm_provider(
    db_session: Session, provider_id: int, *, for_update: bool = False
) -> LLMProvider | None:
    stmt = (
        select(LLMProvider)
        .where(LLMProvider.id == provider_id, _voice_provider_clause())
        .options(selectinload(LLMProvider.model_configurations))
    )
    if for_update:
        stmt = stmt.with_for_update(of=LLMProvider)
    return db_session.scalar(stmt)


def _require_voice_llm_provider(
    db_session: Session, provider_id: int, *, for_update: bool = False
) -> LLMProvider:
    provider = _fetch_voice_llm_provider(db_session, provider_id, for_update=for_update)
    if provider is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND,
            f"No voice provider with id {provider_id} exists.",
        )
    return provider


def fetch_voice_providers(db_session: Session) -> list[VoiceProviderSnapshot]:
    """Fetch all voice providers."""
    providers = db_session.scalars(
        select(LLMProvider)
        .where(_voice_provider_clause())
        .options(selectinload(LLMProvider.model_configurations))
        .order_by(LLMProvider.name, LLMProvider.id)
    ).all()
    role_model_ids = _fetch_voice_role_model_ids(db_session)
    return [_snapshot(provider, role_model_ids) for provider in providers]


def fetch_voice_provider_by_id(
    db_session: Session, provider_id: int, *, for_update: bool = False
) -> VoiceProviderSnapshot | None:
    """Fetch a voice provider by ID.

    `for_update` locks the row until the transaction ends, so a concurrent
    upsert cannot change the row between a capability check and an update.
    """
    provider = _fetch_voice_llm_provider(db_session, provider_id, for_update=for_update)
    if provider is None:
        return None
    return _snapshot(provider, _fetch_voice_role_model_ids(db_session))


def fetch_voice_provider_by_type(
    db_session: Session, provider_type: str
) -> VoiceProviderSnapshot | None:
    """Fetch one provider by voice type, rejecting ambiguous matches."""
    wanted = normalize_provider_type(provider_type)
    providers = [
        snapshot
        for snapshot in fetch_voice_providers(db_session)
        if snapshot.provider_type == wanted
    ]
    if len(providers) > 1:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Multiple voice providers match this type. Provide an API key explicitly.",
        )
    return providers[0] if providers else None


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


def fetch_zoom_credential_provider(
    db_session: Session, provider_id: int, *, for_update: bool = False
) -> LLMProvider | None:
    """The Zoom provider with this id, which holds the Zoom key and secret."""
    stmt = select(LLMProvider).where(
        LLMProvider.id == provider_id,
        LLMProvider.provider == LlmProviderNames.ZOOM_AI.value,
    )
    if for_update:
        stmt = stmt.with_for_update()
    return db_session.scalar(stmt)


def _ensure_model(
    db_session: Session,
    provider: LLMProvider,
    name: str,
    flow: LLMModelFlowType,
    *,
    is_visible: bool,
    display_name: str | None = None,
) -> ModelConfiguration:
    model = fetch_model_configuration_by_provider_id_and_name(
        db_session, provider.id, name
    )
    if model is None:
        model = ModelConfiguration(
            llm_provider_id=provider.id,
            name=name,
            display_name=display_name,
            is_visible=is_visible,
        )
        add_model_configuration__no_commit(db_session, model)
        db_session.flush()
    elif is_visible:
        model.is_visible = True
    if flow not in model.llm_model_flow_types:
        create_new_flow_mapping__no_commit(db_session, model.id, flow)
        db_session.flush()
        db_session.expire(model, ["llm_model_flows"])
    return model


def _set_role__no_commit(
    db_session: Session, role: ModelRole, model_configuration_id: int | None
) -> None:
    if model_configuration_id is None:
        db_session.execute(
            delete(ModelRoleAssignment).where(ModelRoleAssignment.role == role)
        )
        return
    db_session.execute(
        insert(ModelRoleAssignment)
        .values(role=role, model_configuration_id=model_configuration_id)
        .on_conflict_do_update(
            index_elements=[ModelRoleAssignment.role],
            set_={"model_configuration_id": model_configuration_id},
        )
    )


def _role_is_on_provider(
    db_session: Session, role: ModelRole, provider: LLMProvider
) -> bool:
    model_id = _fetch_voice_role_model_ids(db_session).get(role)
    return model_id is not None and any(
        mc.id == model_id for mc in provider.model_configurations
    )


def _select_direction_model(
    db_session: Session,
    provider: LLMProvider,
    flow: LLMModelFlowType,
    model_name: str | None,
) -> ModelConfiguration | None:
    """Make `model_name` the provider's one visible model for a direction.

    The admin voice UI picks one model per direction, so the provider's other
    models of that direction are hidden. None hides them all. A role on this
    provider follows the selection, and is cleared when nothing is selected.
    """
    role = _ROLE_BY_FLOW[flow]
    role_was_here = _role_is_on_provider(db_session, role, provider)
    selected = (
        _ensure_model(db_session, provider, model_name, flow, is_visible=True)
        if model_name
        else None
    )
    for mc in _models_with_flow(provider, flow):
        if selected is None or mc.id != selected.id:
            mc.is_visible = False
    db_session.flush()
    if role_was_here:
        _set_role__no_commit(db_session, role, selected.id if selected else None)
    return selected


def ensure_zoom_decision_models(db_session: Session, provider: LLMProvider) -> None:
    """Give the Zoom provider its Zoom Decisions models."""
    for name, label in ZOOM_DECISION_MODELS:
        _ensure_model(
            db_session,
            provider,
            name,
            LLMModelFlowType.DECISION,
            is_visible=False,
            display_name=label,
        )
    db_session.flush()


def _has_decision_models(provider: LLMProvider) -> bool:
    return any(
        LLMModelFlowType.DECISION in mc.llm_model_flow_types
        for mc in provider.model_configurations
    )


def upsert_voice_provider(
    *,
    db_session: Session,
    provider_id: int | None,
    name: str,
    provider_type: str,
    api_key: str | None,
    api_key_changed: bool,
    api_secret: str | None = None,
    api_secret_changed: bool = False,
    api_base: str | None = None,
    custom_config: dict[str, Any] | None = None,
    stt_model: str | None = None,
    tts_model: str | None = None,
    default_voice: str | None = None,
    activate_stt: bool = False,
    activate_tts: bool = False,
    link_decision_provider: bool = False,
) -> VoiceProviderSnapshot:
    """Create or update a voice provider."""
    voice_type = normalize_provider_type(provider_type)
    try:
        llm_type = llm_provider_type_for_voice(voice_type)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e

    provider: LLMProvider
    if provider_id is not None:
        provider = _require_voice_llm_provider(db_session, provider_id, for_update=True)
        if (
            provider.provider == LlmProviderNames.ZOOM_AI
            and voice_type != ZOOM_VOICE_PROVIDER_TYPE
        ):
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "A shared Zoom connection cannot change provider type.",
            )
        if provider.provider != llm_type and any(
            set(mc.llm_model_flow_types) - {LLMModelFlowType.STT, LLMModelFlowType.TTS}
            for mc in provider.model_configurations
        ):
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "A provider with language models cannot change provider type.",
            )
    else:
        provider = LLMProvider(is_public=True, is_auto_mode=False)
        add_llm_provider__no_commit(db_session, provider)

    provider.name = name
    provider.provider = llm_type
    provider.api_base = api_base
    # None means "leave unchanged" (pass {} to clear) so partial writers can't
    # wipe keys like speech_region.
    settings = (
        custom_config
        if custom_config is not None
        else voice_settings_from_config(provider.voice_config)
    )
    provider.voice_config = build_voice_config(settings, default_voice)

    # Only update API key if explicitly changed or if provider has no key
    if api_key_changed or provider.api_key is None:
        provider.api_key = api_key  # ty: ignore[invalid-assignment]

    if api_secret_changed or provider.api_secret is None:
        provider.api_secret = api_secret  # ty: ignore[invalid-assignment]

    db_session.flush()
    db_session.refresh(provider, attribute_names=["model_configurations"])

    stt = _select_direction_model(db_session, provider, LLMModelFlowType.STT, stt_model)
    tts = _select_direction_model(db_session, provider, LLMModelFlowType.TTS, tts_model)

    if voice_type == ZOOM_VOICE_PROVIDER_TYPE and (
        link_decision_provider or _has_decision_models(provider)
    ):
        ensure_zoom_decision_models(db_session, provider)

    if activate_stt:
        if stt is None:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "Select a speech-to-text model to make this provider the default.",
            )
        _set_role__no_commit(db_session, ModelRole.STT, stt.id)
    if activate_tts:
        if tts is None:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "Select a text-to-speech model to make this provider the default.",
            )
        _set_role__no_commit(db_session, ModelRole.TTS, tts.id)

    db_session.flush()
    return _refreshed_snapshot(db_session, provider)


def _refreshed_snapshot(
    db_session: Session, provider: LLMProvider
) -> VoiceProviderSnapshot:
    db_session.refresh(provider, attribute_names=["model_configurations"])
    for mc in provider.model_configurations:
        db_session.refresh(mc, attribute_names=["llm_model_flows"])
    return _snapshot(provider, _fetch_voice_role_model_ids(db_session))


def delete_voice_provider(db_session: Session, provider_id: int) -> None:
    """Delete a voice provider by ID. Its roles clear through the FK."""
    provider = _fetch_voice_llm_provider(db_session, provider_id, for_update=True)
    if provider is not None:
        remove_llm_provider(db_session, provider.id, commit=False)


def _require_direction_model(
    provider: LLMProvider, flow: LLMModelFlowType, db_session: Session
) -> ModelConfiguration:
    role_model_id = _fetch_voice_role_model_ids(db_session).get(_ROLE_BY_FLOW[flow])
    model = _current_model(provider, flow, role_model_id)
    if model is None:
        direction = (
            "speech-to-text" if flow == LLMModelFlowType.STT else "text-to-speech"
        )
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            f"This voice provider has no {direction} model.",
        )
    return model


def set_default_stt_provider(
    *, db_session: Session, provider_id: int
) -> VoiceProviderSnapshot:
    """Give the STT role to the provider's speech-to-text model."""
    provider = _require_voice_llm_provider(db_session, provider_id)
    model = _require_direction_model(provider, LLMModelFlowType.STT, db_session)
    _set_role__no_commit(db_session, ModelRole.STT, model.id)
    return _refreshed_snapshot(db_session, provider)


def set_default_tts_provider(
    *, db_session: Session, provider_id: int, tts_model: str | None = None
) -> VoiceProviderSnapshot:
    """Give the TTS role to the provider's text-to-speech model, or to
    `tts_model` after selecting it."""
    provider = _require_voice_llm_provider(db_session, provider_id)
    if tts_model is not None:
        _select_direction_model(db_session, provider, LLMModelFlowType.TTS, tts_model)
        db_session.refresh(provider, attribute_names=["model_configurations"])
    model = _require_direction_model(provider, LLMModelFlowType.TTS, db_session)
    _set_role__no_commit(db_session, ModelRole.TTS, model.id)
    return _refreshed_snapshot(db_session, provider)


def _deactivate(db_session: Session, provider_id: int, role: ModelRole) -> None:
    provider = _require_voice_llm_provider(db_session, provider_id)
    if _role_is_on_provider(db_session, role, provider):
        _set_role__no_commit(db_session, role, None)
    db_session.flush()


def deactivate_stt_provider(*, db_session: Session, provider_id: int) -> None:
    """Clear the STT role if this provider holds it."""
    _deactivate(db_session, provider_id, ModelRole.STT)


def deactivate_tts_provider(*, db_session: Session, provider_id: int) -> None:
    """Clear the TTS role if this provider holds it."""
    _deactivate(db_session, provider_id, ModelRole.TTS)


def build_transient_voice_provider(
    *,
    provider_type: str,
    api_key: str | None = None,
    api_secret: str | None = None,
    api_base: str | None = None,
    custom_config: dict[str, Any] | None = None,
) -> LLMProvider:
    """An unsaved llm_provider for testing credentials or listing voices.

    Raises:
        ValueError: If the voice provider type is not supported
    """
    provider = LLMProvider(
        name="__test__",
        provider=llm_provider_type_for_voice(provider_type),
        api_base=api_base,
        voice_config=custom_config or {},
    )
    provider.api_key = api_key  # ty: ignore[invalid-assignment]
    provider.api_secret = api_secret  # ty: ignore[invalid-assignment]
    return provider
