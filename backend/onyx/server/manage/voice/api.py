from typing import Any

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from onyx.auth.permissions import require_permission
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.llm import fetch_existing_llm_provider_by_id
from onyx.db.models import LLMProvider, User
from onyx.db.voice import (
    VoiceProviderSnapshot,
    build_transient_voice_provider,
    deactivate_stt_provider,
    deactivate_tts_provider,
    delete_voice_provider,
    fetch_voice_provider_by_id,
    fetch_voice_provider_by_type,
    fetch_voice_providers,
    set_default_stt_provider,
    set_default_tts_provider,
    upsert_voice_provider,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.decisions.client import DecisionClient
from onyx.llm.decisions.models import (
    DecisionProvider,
    DecisionRequest,
    PredicateQuestion,
)
from onyx.server.manage.llm.provider_cache import invalidate_provider_listing_cache
from onyx.server.manage.voice.models import (
    VoiceOption,
    VoiceProviderTestRequest,
    VoiceProviderUpdateSuccess,
    VoiceProviderUpsertRequest,
    VoiceProviderView,
)
from onyx.server.security.models import validate_provider_base_url
from onyx.tracing.flows import LLMFlow
from onyx.utils.encryption import mask_string
from onyx.utils.logger import setup_logger
from onyx.utils.sensitive import SensitiveValue
from onyx.voice.factory import get_voice_provider
from onyx.voice.interface import (
    VoiceProviderInterface,
    normalize_provider_type,
    voice_provider_type_for_llm,
)
from onyx.voice.providers.zoom import build_zoom_scribe_jwt

logger = setup_logger()

admin_router = APIRouter(prefix="/admin/voice")

VOICE_PROVIDER_VALIDATION_FAILURE_MESSAGE = (
    "Connection test failed. Please verify your credentials and settings."
)
STORED_API_SECRET_PLACEHOLDER = "********"
_CUSTOM_CONFIG_CREDENTIAL_KEYS = {"api_key", "api_secret"}


async def _validate_decision_credentials(provider: LLMProvider) -> None:
    if voice_provider_type_for_llm(provider.provider) != "zoom":
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Decision validation is only supported for Zoom.",
        )
    if not provider.api_key or not provider.api_secret:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR, "Zoom requires an API key and secret."
        )
    client = DecisionClient(
        provider=DecisionProvider.ZOOM_AI,
        model="zoom-decisions",
        api_key=build_zoom_scribe_jwt(
            _plain(provider.api_key),
            _plain(provider.api_secret),
        ),
    )
    await run_in_threadpool(
        client.decide,
        DecisionRequest(
            input="The sky is blue.",
            questions=[
                PredicateQuestion(
                    name="check", instructions="Does the input mention the sky?"
                )
            ],
        ),
        flow=LLMFlow.MODEL_VALIDATION,
    )


def _plain(value: SensitiveValue[str] | str) -> str:
    # A provider built for a test holds plain strings, a saved one SensitiveValue.
    return value if isinstance(value, str) else value.get_value(apply_mask=False)


def _voice_client(snapshot: VoiceProviderSnapshot) -> VoiceProviderInterface:
    return get_voice_provider(
        snapshot.provider,
        stt_model=snapshot.stt_model,
        tts_model=snapshot.tts_model,
    )


def _contains_custom_config_credential_key(
    value: dict[str, Any] | list[Any],
) -> bool:
    if isinstance(value, dict):
        for key, nested_value in value.items():
            if key.lower() in _CUSTOM_CONFIG_CREDENTIAL_KEYS:
                return True
            if isinstance(
                nested_value, (dict, list)
            ) and _contains_custom_config_credential_key(nested_value):
                return True
        return False
    return any(
        isinstance(item, (dict, list)) and _contains_custom_config_credential_key(item)
        for item in value
    )


def _reject_custom_config_credentials(
    custom_config: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if custom_config is not None and _contains_custom_config_credential_key(
        custom_config
    ):
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Voice provider custom_config cannot contain API credentials.",
        )
    return custom_config


def _sanitize_custom_config_dict(value: dict[str, Any]) -> dict[str, Any]:
    sanitized: dict[str, Any] = {}
    for key, nested_value in value.items():
        if key.lower() in _CUSTOM_CONFIG_CREDENTIAL_KEYS:
            continue
        if isinstance(nested_value, dict):
            sanitized[key] = _sanitize_custom_config_dict(nested_value)
        elif isinstance(nested_value, list):
            sanitized[key] = _sanitize_custom_config_list(nested_value)
        else:
            sanitized[key] = nested_value
    return sanitized


def _sanitize_custom_config_list(value: list[Any]) -> list[Any]:
    sanitized: list[Any] = []
    for item in value:
        if isinstance(item, dict):
            sanitized.append(_sanitize_custom_config_dict(item))
        elif isinstance(item, list):
            sanitized.append(_sanitize_custom_config_list(item))
        else:
            sanitized.append(item)
    return sanitized


def _custom_config_to_view(
    custom_config: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if custom_config is None:
        return None
    return _sanitize_custom_config_dict(custom_config)


def _validate_tts_activation_supported(
    voice_provider: VoiceProviderInterface,
) -> None:
    if not voice_provider.get_available_tts_models():
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Voice provider does not support text-to-speech.",
        )


def _validate_target_uri_supported(
    voice_provider: VoiceProviderInterface, api_base: str | None
) -> None:
    if api_base is not None and not voice_provider.supports_target_uri():
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "This voice provider does not support a target URI.",
        )


def _fetch_provider_for_stored_secret(
    db_session: Session,
    provider_id: int | None,
    provider_type: str,
) -> VoiceProviderSnapshot:
    if provider_id is None:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Provider id is required to use a stored API secret.",
        )

    provider = fetch_voice_provider_by_id(db_session, provider_id)
    if provider is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Voice provider not found.")

    if normalize_provider_type(provider.provider_type) != normalize_provider_type(
        provider_type
    ):
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Stored API secret provider does not match the requested provider type.",
        )

    return provider


def _provider_to_view(snapshot: VoiceProviderSnapshot) -> VoiceProviderView:
    """Convert a voice provider snapshot to a VoiceProviderView."""
    provider = snapshot.provider
    raw_key = provider.api_key.get_value(apply_mask=False) if provider.api_key else None
    return VoiceProviderView(
        id=provider.id,
        name=provider.name or "",
        provider_type=snapshot.provider_type,
        is_default_stt=snapshot.is_default_stt,
        is_default_tts=snapshot.is_default_tts,
        stt_model=snapshot.stt_model,
        tts_model=snapshot.tts_model,
        default_voice=snapshot.default_voice,
        api_key=mask_string(raw_key) if raw_key else None,
        api_secret=STORED_API_SECRET_PLACEHOLDER if provider.api_secret else None,
        target_uri=provider.api_base,  # api_base stores the target URI for Azure
        custom_config=_custom_config_to_view(snapshot.settings),
    )


@admin_router.get("/providers")
def list_voice_providers(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[VoiceProviderView]:
    """List all configured voice providers."""
    providers = fetch_voice_providers(db_session)
    return [_provider_to_view(provider) for provider in providers]


@admin_router.post("/providers")
async def upsert_voice_provider_endpoint(
    request: VoiceProviderUpsertRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> VoiceProviderView:
    """Create or update a voice provider."""
    api_key = request.api_key
    api_key_changed = request.api_key_changed
    api_secret = request.api_secret
    api_secret_changed = request.api_secret_changed
    if request.validation_mode == "decision" and (
        request.provider_type != "zoom" or request.activate_stt or request.activate_tts
    ):
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Decision setup supports Zoom without activating voice defaults.",
        )

    # If llm_provider_id is specified, copy the API key from that LLM provider
    if request.llm_provider_id is not None:
        llm_provider = fetch_existing_llm_provider_by_id(
            request.llm_provider_id, db_session, include_model_configurations=False
        )
        if llm_provider is None:
            raise OnyxError(
                OnyxErrorCode.NOT_FOUND,
                f"LLM provider with id {request.llm_provider_id} not found.",
            )
        if llm_provider.api_key is None:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "Selected LLM provider has no API key configured.",
            )
        api_key = llm_provider.api_key.get_value(apply_mask=False)
        api_key_changed = True

    # Use target_uri if provided, otherwise fall back to api_base
    api_base = validate_provider_base_url(
        request.target_uri or request.api_base, field="target URI"
    )
    custom_config = _reject_custom_config_credentials(request.custom_config)

    try:
        provider = upsert_voice_provider(
            db_session=db_session,
            provider_id=request.id,
            name=request.name,
            provider_type=request.provider_type,
            api_key=api_key,
            api_key_changed=api_key_changed,
            api_secret=api_secret,
            api_secret_changed=api_secret_changed,
            api_base=api_base,
            custom_config=custom_config,
            stt_model=request.stt_model,
            tts_model=request.tts_model,
            default_voice=request.default_voice,
            activate_stt=request.activate_stt,
            activate_tts=request.activate_tts,
            link_decision_provider=request.validation_mode == "decision",
        )
        voice_provider = _voice_client(provider)
        _validate_target_uri_supported(voice_provider, api_base)
        if request.activate_tts or provider.is_default_tts:
            _validate_tts_activation_supported(voice_provider)
        if request.validation_mode == "decision":
            await _validate_decision_credentials(provider.provider)
        else:
            await voice_provider.validate_credentials()
    except OnyxError:
        db_session.rollback()
        raise
    except ValueError as e:
        # Bad provider config (e.g. invalid stt_languages) — surface the real reason.
        db_session.rollback()
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
    except Exception as e:
        db_session.rollback()
        logger.warning("Voice provider credential validation failed on save")
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            VOICE_PROVIDER_VALIDATION_FAILURE_MESSAGE,
        ) from e

    db_session.commit()

    # Voice providers are llm_provider rows; a save can change the listings.
    invalidate_provider_listing_cache()
    return _provider_to_view(provider)


@admin_router.delete(
    "/providers/{provider_id}", status_code=204, response_class=Response
)
def delete_voice_provider_endpoint(
    provider_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> Response:
    """Delete a voice provider."""
    delete_voice_provider(db_session, provider_id)
    db_session.commit()
    invalidate_provider_listing_cache()
    return Response(status_code=204)


@admin_router.post("/providers/{provider_id}/activate-stt")
def activate_stt_provider_endpoint(
    provider_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> VoiceProviderView:
    """Set a voice provider as the default STT provider."""
    provider = set_default_stt_provider(db_session=db_session, provider_id=provider_id)
    db_session.commit()
    return _provider_to_view(provider)


@admin_router.post("/providers/{provider_id}/deactivate-stt")
def deactivate_stt_provider_endpoint(
    provider_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> VoiceProviderUpdateSuccess:
    """Remove the default STT status from a voice provider."""
    deactivate_stt_provider(db_session=db_session, provider_id=provider_id)
    db_session.commit()
    return VoiceProviderUpdateSuccess()


@admin_router.post("/providers/{provider_id}/activate-tts")
def activate_tts_provider_endpoint(
    provider_id: int,
    tts_model: str | None = None,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> VoiceProviderView:
    """Set a voice provider as the default TTS provider."""
    # Lock the row so an upsert cannot switch it to an STT-only type between
    # this check and set_default_tts_provider.
    provider_db = fetch_voice_provider_by_id(db_session, provider_id, for_update=True)
    if provider_db is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND,
            f"No voice provider with id {provider_id} exists.",
        )

    try:
        voice_provider = get_voice_provider(
            provider_db.provider, tts_model=tts_model or provider_db.tts_model
        )
        _validate_tts_activation_supported(voice_provider)
    except ValueError as exc:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(exc)) from exc

    provider = set_default_tts_provider(
        db_session=db_session, provider_id=provider_id, tts_model=tts_model
    )
    db_session.commit()
    return _provider_to_view(provider)


@admin_router.post("/providers/{provider_id}/deactivate-tts")
def deactivate_tts_provider_endpoint(
    provider_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> VoiceProviderUpdateSuccess:
    """Remove the default TTS status from a voice provider."""
    deactivate_tts_provider(db_session=db_session, provider_id=provider_id)
    db_session.commit()
    return VoiceProviderUpdateSuccess()


@admin_router.post("/providers/test")
async def test_voice_provider(
    request: VoiceProviderTestRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> VoiceProviderUpdateSuccess:
    """Test a voice provider connection by making a real API call."""
    api_key = request.api_key
    api_secret = request.api_secret
    existing_provider: VoiceProviderSnapshot | None = None

    if request.use_stored_secret:
        existing_provider = _fetch_provider_for_stored_secret(
            db_session, request.id, request.provider_type
        )
    elif request.use_stored_key:
        existing_provider = (
            _fetch_provider_for_stored_secret(
                db_session, request.id, request.provider_type
            )
            if request.id is not None
            else fetch_voice_provider_by_type(db_session, request.provider_type)
        )

    if request.use_stored_key:
        if existing_provider is None or not existing_provider.provider.api_key:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "No stored API key found for this provider type.",
            )
        api_key = existing_provider.provider.api_key.get_value(apply_mask=False)

    if request.use_stored_secret:
        if existing_provider is None or not existing_provider.provider.api_secret:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "No stored API secret found for this provider type.",
            )
        api_secret = existing_provider.provider.api_secret.get_value(apply_mask=False)

    if not api_key:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "API key is required. Either provide api_key or set use_stored_key to true.",
        )

    # Use target_uri if provided, otherwise fall back to api_base
    api_base = validate_provider_base_url(
        request.target_uri or request.api_base, field="target URI"
    )

    try:
        # A temporary provider for testing (not saved to DB)
        temp_provider = build_transient_voice_provider(
            provider_type=request.provider_type,
            api_key=api_key,
            api_secret=api_secret,
            api_base=api_base,
            custom_config=request.custom_config,
        )
        provider = get_voice_provider(temp_provider)
    except ValueError as exc:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(exc)) from exc
    _validate_target_uri_supported(provider, api_base)

    # Validate credentials with a real API call
    try:
        if request.validation_mode == "decision":
            await _validate_decision_credentials(temp_provider)
        else:
            await provider.validate_credentials()
    except OnyxError:
        raise
    except Exception as e:
        logger.warning("Voice provider connection test failed")
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            VOICE_PROVIDER_VALIDATION_FAILURE_MESSAGE,
        ) from e

    logger.info("Voice provider test succeeded for %s.", request.provider_type)
    return VoiceProviderUpdateSuccess()


@admin_router.get("/providers/{provider_id}/voices")
def get_provider_voices(
    provider_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[VoiceOption]:
    """Get available voices for a provider."""
    provider_db = fetch_voice_provider_by_id(db_session, provider_id)
    if provider_db is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Voice provider not found.")

    if not provider_db.provider.api_key:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR, "Provider has no API key configured."
        )

    try:
        provider = _voice_client(provider_db)
    except ValueError as exc:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(exc)) from exc

    return [VoiceOption(**voice) for voice in provider.get_available_voices()]


@admin_router.get("/voices")
def get_voices_by_type(
    provider_type: str,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> list[VoiceOption]:
    """Get available voices for a provider type.

    For providers like ElevenLabs and OpenAI, this fetches voices
    without requiring an existing provider configuration.
    """
    try:
        # A temporary provider to get the static voice list
        provider = get_voice_provider(
            build_transient_voice_provider(provider_type=provider_type)
        )
    except ValueError as exc:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(exc)) from exc

    return [VoiceOption(**voice) for voice in provider.get_available_voices()]
