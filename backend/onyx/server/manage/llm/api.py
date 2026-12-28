from collections import defaultdict
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import boto3
import botocore.session
import httpx
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from botocore.tokens import FrozenAuthToken, TokenProviderChain
from fastapi import APIRouter, Depends, Query
from pydantic import ValidationError
from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission, require_permission
from onyx.auth.users import current_chat_accessible_user, scope_exempt
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import LLMModelFlowType, LLMProviderPurpose, ModelRole, Permission
from onyx.db.llm import (
    VOICE_FLOW_TYPES,
    ModelConfigurationWindow,
    apply_default_changes__no_commit,
    can_user_access_llm_provider,
    clear_role,
    fetch_existing_llm_provider_by_id,
    fetch_existing_llm_providers,
    fetch_existing_models,
    fetch_llm_providers_with_router_models,
    fetch_model_configuration_by_id,
    fetch_model_configurations_page,
    fetch_persona_with_groups,
    fetch_role_model,
    fetch_user_group_ids,
    fixed_azure_chat_model_ids,
    mark_model_configuration_enabled,
    remove_llm_provider,
    require_router_model_configuration,
    resolve_upsert_purpose,
    row_flow_types,
    set_role_model,
    sync_model_configurations,
    update_default_vision_provider,
    upsert_decision_provider,
    upsert_llm_provider,
    validate_persona_ids_exist,
)
from onyx.db.models import LLMProvider as LLMProviderModel
from onyx.db.models import ModelConfiguration, Persona, User
from onyx.db.persona import user_can_access_persona
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.api_surfaces import (
    SURFACE_SELECTION_CONFIG_KEYS,
    resolve_serving_provider,
)
from onyx.llm.capabilities import static_capabilities
from onyx.llm.constants import (
    AUTO_UPDATE_PROVIDERS,
    PROVIDER_DISPLAY_NAMES,
    VOICE_ONLY_PROVIDER_NAMES,
    WELL_KNOWN_PROVIDER_NAMES,
    LlmProviderNames,
)
from onyx.llm.custom_config_mapping import (
    map_custom_config_to_model_kwargs,
    unsafe_custom_config_problems,
)
from onyx.llm.decisions.factory import build_decision_client
from onyx.llm.decisions.models import (
    DecisionProvider,
    DecisionRequest,
    PredicateQuestion,
)
from onyx.llm.factory import (
    get_default_llm,
    get_llm,
    get_max_input_tokens_from_llm_provider,
)
from onyx.llm.model_capabilities import (
    catalog_model_supports_image_input,
    get_bedrock_token_limit,
    model_is_reasoning_model,
)
from onyx.llm.model_catalog import (
    model_supports_chat,
    model_supports_decisions,
    model_supports_stt,
    model_supports_tts,
    resolve_model_mode,
    voice_catalog_model,
)
from onyx.llm.utils import (
    get_llm_contextual_cost,
    is_sensitive_custom_config_key,
    test_llm,
)
from onyx.llm.well_known_providers.auto_update_service import (
    fetch_llm_recommendations_from_github,
    reset_seen_catalog,
)
from onyx.llm.well_known_providers.constants import (
    AWS_EXTERNAL_ID_KWARG,
    AWS_EXTERNAL_ID_KWARG_ENV_VAR_FORMAT,
    AWS_ROLE_NAME_KWARG,
    AWS_ROLE_NAME_KWARG_ENV_VAR_FORMAT,
    AZURE_AI_PROVIDER_NAME,
    LM_STUDIO_API_KEY_CONFIG_KEY,
    REQUESTY_ALLOWED_HOSTS,
    REQUESTY_DEFAULT_API_BASE,
    VERCEL_AI_GATEWAY_DEFAULT_API_BASE,
    VERTEX_AUTH_METHOD_KWARG,
    VERTEX_AUTH_METHOD_SERVICE_ACCOUNT,
    VERTEX_AUTH_METHOD_WORKLOAD_IDENTITY,
    VERTEX_CREDENTIALS_FILE_KWARG,
    VERTEX_PROJECT_KWARG,
)
from onyx.llm.well_known_providers.llm_provider_options import (
    WellKnownLLMProviderDescriptor,
    fetch_available_well_known_llms,
)
from onyx.llm.well_known_providers.typesafe import (
    fetch_typesafe_models,
)
from onyx.server.manage.llm.models import (
    BedrockFinalModelResponse,
    BedrockModelsRequest,
    BifrostFinalModelResponse,
    BifrostModelsRequest,
    CatalogModelCapabilities,
    CustomProviderOption,
    DecisionProviderConnection,
    DecisionProviderUpsertRequest,
    DefaultModel,
    DefaultModelChanges,
    LitellmFinalModelResponse,
    LitellmModelDetails,
    LitellmModelsRequest,
    LLMCost,
    LLMProviderDescriptor,
    LLMProviderResponse,
    LLMProviderUpsertRequest,
    LLMProviderView,
    LMStudioFinalModelResponse,
    LMStudioModelsRequest,
    ModelConfigurationPage,
    ModelConfigurationUpsertRequest,
    ModelRoutingUpdateRequest,
    NebiusTokenfactoryFinalModelResponse,
    NebiusTokenfactoryModelsRequest,
    OllamaFinalModelResponse,
    OllamaModelDetails,
    OllamaModelsRequest,
    OpenAICompatibleFinalModelResponse,
    OpenAICompatibleModelsRequest,
    OpenRouterFinalModelResponse,
    OpenRouterModelDetails,
    OpenRouterModelsRequest,
    PortkeyFinalModelResponse,
    PortkeyModelsRequest,
    RequestyFinalModelResponse,
    RequestyModelsRequest,
    SyncModelEntry,
    TestDecisionProviderRequest,
    TestLLMRequest,
    TypeSafeModelsRequest,
    VercelAIGatewayFinalModelResponse,
    VercelAIGatewayModelsRequest,
    VisionProviderResponse,
    VoiceOption,
)
from onyx.server.manage.llm.provider_cache import (
    cache_provider_listing,
    get_cached_provider_listing,
    invalidate_provider_listing_cache,
)
from onyx.server.manage.llm.utils import (
    ModelMetadata,
    generate_bedrock_display_name,
    generate_ollama_display_name,
    is_non_chat_model,
    is_reasoning_model,
    is_valid_bedrock_model,
    lm_studio_capability_enabled,
    strip_openrouter_vendor_prefix,
)
from onyx.server.playground import PlaygroundRestrictedFeature, restrict_in_playground
from onyx.server.security.models import (
    configured_server_ssrf_params,
    validate_provider_base_url,
)
from onyx.server.settings.models import Settings
from onyx.server.settings.store import (
    load_settings,
    settings_write_lock,
    store_settings,
)
from onyx.tracing.flows import LLMFlow
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from onyx.utils.encryption import mask_string as mask_with_ellipsis
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_async_sync_no_cancel
from onyx.utils.url import SSRFException, SSRFGuardClient
from onyx.voice.factory import build_transient_voice_provider, get_voice_provider
from onyx.voice.interface import voice_provider_type_for_llm
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()

admin_router = APIRouter(
    prefix="/admin/llm",
    dependencies=[
        Depends(restrict_in_playground(PlaygroundRestrictedFeature.LLM_PROVIDERS))
    ],
)
basic_router = APIRouter(prefix="/llm")


def _mask_string(value: str) -> str:
    """Mask a string, showing first 4 and last 4 characters."""
    if len(value) <= 8:
        return "****"
    return value[:4] + "****" + value[-4:]


def _resolve_api_key(
    api_key: str | None,
    provider_id: int | None,
    api_base: str | None,
    db_session: Session,
) -> str | None:
    """Return the real API key for model-fetch endpoints.

    When editing an existing provider the form value is masked (e.g.
    ``sk-a****b1c2``). We look up the unmasked key from the database so the
    external request succeeds; a freshly typed (non-masked) key is used as-is.

    The provider is resolved by *provider_id* — reliable, since the edit form
    always has it (well-known providers are frequently saved with a NULL name).
    The stored key is only returned when the request's *api_base* matches the
    value stored in the database.
    """
    if provider_id is None:
        return api_key

    existing_provider = fetch_existing_llm_provider_by_id(provider_id, db_session)
    if existing_provider and existing_provider.api_key:
        # Normalise both URLs before comparing so trailing-slash
        # differences don't cause a false mismatch.
        stored_base = (existing_provider.api_base or "").strip().rstrip("/")
        request_base = (api_base or "").strip().rstrip("/")
        if stored_base != request_base:
            return api_key

        stored_key = existing_provider.api_key.get_value(apply_mask=False)
        # Only resolve when the incoming value is the masked form of the
        # stored key — i.e. the user hasn't typed a new key.
        if api_key and api_key == _mask_string(stored_key):
            return stored_key
    return api_key


def _resolve_bedrock_bearer_token(
    bearer_token: str | None,
    provider_id: int | None,
    db_session: Session,
) -> str | None:
    """Return the real Bedrock bearer token for the model-fetch endpoint.

    When editing an existing provider the form value is masked (e.g.
    ``abcd****wxyz``). If *provider_id* is supplied we look up the unmasked
    token from the provider's stored ``custom_config`` so the AWS request
    succeeds instead of being rejected for using the masked placeholder.
    """
    if not bearer_token or provider_id is None:
        return bearer_token

    existing_provider = fetch_existing_llm_provider_by_id(provider_id, db_session)
    if not existing_provider or not existing_provider.custom_config:
        return bearer_token

    stored_token = existing_provider.custom_config.get("AWS_BEARER_TOKEN_BEDROCK")
    if stored_token and _is_masked_value_for_existing(
        bearer_token, stored_token, "AWS_BEARER_TOKEN_BEDROCK"
    ):
        return stored_token
    return bearer_token


def _sync_fetched_models(
    db_session: Session,
    provider_id: int,
    models: list[SyncModelEntry],
    source_label: str,
) -> None:
    """Sync fetched models to DB for the given provider.

    Args:
        db_session: Database session
        provider_id: Id of the LLM provider
        models: List of SyncModelEntry objects describing the fetched models
        source_label: Human-readable label for log messages (e.g. "Bedrock", "LiteLLM")
    """
    try:
        new_count = sync_model_configurations(
            db_session=db_session,
            provider_id=provider_id,
            models=models,
        )
        if new_count > 0:
            logger.info(
                "Added %s new %s models to provider id=%s",
                new_count,
                source_label,
                provider_id,
            )
        invalidate_provider_listing_cache()
    except ValueError as e:
        logger.warning("Failed to sync %s models to DB: %s", source_label, e)


def _mask_provider_credentials(provider_view: LLMProviderView) -> None:
    """Mask sensitive credentials in provider view including api_key and custom_config."""
    # Mask the API key
    if provider_view.api_key:
        provider_view.api_key = _mask_string(provider_view.api_key)

    # Mask sensitive values in custom_config
    if provider_view.custom_config:
        masked_config: dict[str, Any] = {}
        for key, value in provider_view.custom_config.items():
            if is_sensitive_custom_config_key(key) and isinstance(value, str) and value:
                masked_config[key] = _mask_string(value)
            else:
                masked_config[key] = value
        provider_view.custom_config = masked_config


def _is_masked_value_for_existing(
    incoming_value: str, existing_value: str, key: str
) -> bool:
    """Return True when incoming_value is a masked round-trip of existing_value."""
    if not is_sensitive_custom_config_key(key):
        return False

    masked_candidates = {
        _mask_string(existing_value),
        mask_with_ellipsis(existing_value),
        "****",
        "••••••••••••",
        "***REDACTED***",
    }
    return incoming_value in masked_candidates


def _restore_masked_custom_config_values(
    existing_custom_config: dict[str, str] | None,
    new_custom_config: dict[str, str] | None,
) -> dict[str, str] | None:
    """Restore sensitive custom config values when clients send masked placeholders."""
    if not existing_custom_config or not new_custom_config:
        return new_custom_config

    restored_config = dict(new_custom_config)

    for key, incoming_value in restored_config.items():
        existing_value = existing_custom_config.get(key)
        if not isinstance(incoming_value, str) or not isinstance(existing_value, str):
            continue
        if _is_masked_value_for_existing(incoming_value, existing_value, key):
            restored_config[key] = existing_value

    return restored_config


def _validate_llm_provider_change(
    existing_api_base: str | None,
    existing_custom_config: dict[str, str] | None,
    new_api_base: str | None,
    new_custom_config: dict[str, str] | None,
    api_key_changed: bool,
) -> None:
    """Validate that api_base and custom_config changes are safe.

    When using a stored API key (api_key_changed=False), we must ensure api_base and
    custom_config match the stored values.

    Only enforced in MULTI_TENANT mode.

    Raises:
        OnyxError: If api_base or custom_config changed without changing API key
    """
    if not MULTI_TENANT or api_key_changed:
        return

    normalized_existing_api_base = existing_api_base or None
    normalized_new_api_base = new_api_base or None

    # Surface-mode keys only pick a path on the same api_base and cannot
    # redirect the stored key, so they must not force key re-entry.
    def _without_surface_keys(config: dict[str, str] | None) -> dict[str, str]:
        return {
            k: v
            for k, v in (config or {}).items()
            if k not in SURFACE_SELECTION_CONFIG_KEYS
        }

    api_base_changed = normalized_new_api_base != normalized_existing_api_base
    # Gate on the raw config (empty submissions are never persisted); compare
    # stripped dicts so dropping stored non-surface entries is still rejected.
    custom_config_changed = bool(new_custom_config) and _without_surface_keys(
        new_custom_config
    ) != _without_surface_keys(existing_custom_config)

    if api_base_changed or custom_config_changed:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "API base and/or custom config cannot be changed without changing the API key",
        )


_BEDROCK_ASSUME_ROLE_CONFIG_KEYS = frozenset(
    {
        AWS_ROLE_NAME_KWARG,
        AWS_ROLE_NAME_KWARG_ENV_VAR_FORMAT,
        AWS_EXTERNAL_ID_KWARG,
        AWS_EXTERNAL_ID_KWARG_ENV_VAR_FORMAT,
    }
)
_ASSUME_ROLE_MULTI_TENANT_ERROR = (
    "Assuming an AWS role is not supported in multi-tenant deployments."
)


def _reject_assume_role_in_multi_tenant(custom_config: dict[str, str] | None) -> None:
    """Block cross-account role assumption on cloud.

    The assumed role would be reached through the shared server identity, so
    any tenant could assume roles that trust it.
    """
    if not MULTI_TENANT or not custom_config:
        return
    if any(custom_config.get(key) for key in _BEDROCK_ASSUME_ROLE_CONFIG_KEYS):
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, _ASSUME_ROLE_MULTI_TENANT_ERROR)


def _reject_unsafe_custom_config(
    provider: str, custom_config: dict[str, str] | None
) -> None:
    problems = unsafe_custom_config_problems(provider, custom_config)
    if problems:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, " ".join(problems))


def _validate_llm_base_urls(
    provider: str, api_base: str | None, custom_config: dict[str, str] | None
) -> None:
    """Check the provider's base URL and the one its custom config supplies
    when ``api_base`` is unset, since either can become the LiteLLM endpoint."""
    validate_provider_base_url(api_base, field="API base URL")
    configured_base = map_custom_config_to_model_kwargs(
        model_provider=provider,
        custom_config=custom_config,
        api_key=None,
        api_base=api_base,
    ).model_kwargs.get("api_base")
    validate_provider_base_url(configured_base, field="custom config API base")


def _assume_bedrock_role(
    base_session: boto3.Session,
    role_arn: str,
    external_id: str | None,
    region_name: str,
) -> boto3.Session:
    """Return a session for *role_arn*, assumed with *base_session* credentials."""
    assume_role_kwargs: dict[str, Any] = {
        "RoleArn": role_arn,
        "RoleSessionName": "onyx-bedrock-model-fetch",
    }
    if external_id:
        assume_role_kwargs["ExternalId"] = external_id
    credentials = base_session.client("sts", region_name=region_name).assume_role(
        **assume_role_kwargs
    )["Credentials"]
    return boto3.Session(
        aws_access_key_id=credentials["AccessKeyId"],
        aws_secret_access_key=credentials["SecretAccessKey"],
        aws_session_token=credentials["SessionToken"],
        region_name=region_name,
    )


def _validate_and_normalize_vertex_auth(
    provider: str,
    custom_config: dict[str, str] | None,
) -> dict[str, str] | None:
    """Enforce vertex_ai auth-method invariants and strip incompatible fields.

    - Workload Identity (ADC) requires an explicit vertex_project and must not
      carry a vertex_credentials blob (LiteLLM would otherwise try to use it).
    - Service account JSON mode requires vertex_credentials.
    - Missing vertex_auth_method is treated as service_account_json for
      backwards compatibility with providers created before this field existed.
    """
    if provider != LlmProviderNames.VERTEX_AI or custom_config is None:
        return custom_config

    auth_method = custom_config.get(
        VERTEX_AUTH_METHOD_KWARG, VERTEX_AUTH_METHOD_SERVICE_ACCOUNT
    )

    if auth_method == VERTEX_AUTH_METHOD_WORKLOAD_IDENTITY:
        if MULTI_TENANT:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "Workload Identity is not supported in multi-tenant deployments; "
                "use Service Account JSON instead.",
            )
        if not (custom_config.get(VERTEX_PROJECT_KWARG) or "").strip():
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "vertex_project is required when using Workload Identity authentication",
            )
        # Don't persist a stale credentials blob alongside a WIF config.
        return {
            k: v for k, v in custom_config.items() if k != VERTEX_CREDENTIALS_FILE_KWARG
        }

    if auth_method == VERTEX_AUTH_METHOD_SERVICE_ACCOUNT:
        if not (custom_config.get(VERTEX_CREDENTIALS_FILE_KWARG) or "").strip():
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "vertex_credentials is required when using Service Account JSON authentication",
            )
        return custom_config

    raise OnyxError(
        OnyxErrorCode.VALIDATION_ERROR,
        f"Unsupported vertex_auth_method: {auth_method}",
    )


@admin_router.get("/custom-provider-names")
def fetch_custom_provider_names(
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
) -> list[CustomProviderOption]:
    """Returns the sorted list of LiteLLM provider names that can be used
    with the custom provider modal (i.e. everything that is not already
    covered by a well-known provider modal)."""
    import litellm

    # models_by_provider is the litellm *call-path* provider registry — which
    # providers litellm can route a completion to — not the model price table.
    # Azure AI Foundry resources are added through the Azure form, which routes
    # each deployment (resolve_serving_provider).
    excluded = {p.value for p in WELL_KNOWN_PROVIDER_NAMES} | {AZURE_AI_PROVIDER_NAME}
    return sorted(
        (
            CustomProviderOption(
                value=name,
                label=PROVIDER_DISPLAY_NAMES.get(name, name.replace("_", " ").title()),
            )
            for name in set(litellm.models_by_provider) | {"typesafe"}
            if name not in excluded
        ),
        key=lambda o: o.label.lower(),
    )


@admin_router.get("/catalog-capabilities")
def fetch_catalog_capabilities(
    provider_type: str,
    model_names: list[str] = Query(default_factory=list),
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
) -> list[CatalogModelCapabilities]:
    """For each model name, whether Onyx's model catalog sets its
    capabilities, and the catalog's image input support. The custom provider
    form reads this for models an admin types in before they are saved."""
    results: list[CatalogModelCapabilities] = []
    for model_name in model_names:
        flows = static_capabilities(provider_type, model_name)
        results.append(
            CatalogModelCapabilities(
                model_name=model_name,
                capabilities_from_catalog=flows is not None,
                supports_image_input=(
                    None if flows is None else LLMModelFlowType.VISION in flows
                ),
            )
        )
    return results


@admin_router.get("/built-in/options")
def fetch_llm_options(
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
) -> list[WellKnownLLMProviderDescriptor]:
    return fetch_available_well_known_llms()


@admin_router.get("/built-in/options/{provider_name}")
def fetch_llm_provider_options(
    provider_name: str,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
) -> WellKnownLLMProviderDescriptor:
    well_known_llms = fetch_available_well_known_llms()
    for well_known_llm in well_known_llms:
        if well_known_llm.name == provider_name:
            return well_known_llm
    raise OnyxError(OnyxErrorCode.NOT_FOUND, f"Provider {provider_name} not found")


VOICE_CONNECTION_TEST_FAILURE_MESSAGE = (
    "Connection test failed. Please verify your credentials and settings."
)
_DECISION_CHECK_REQUEST = DecisionRequest(
    input="The sky is blue.",
    questions=[
        PredicateQuestion(name="check", instructions="Does the input mention the sky?")
    ],
)


def _stored_secret(provider: LLMProviderModel | None) -> str | None:
    if provider is None or provider.api_secret is None:
        return None
    return provider.api_secret.get_value(apply_mask=False)


def _validate_zoom_provider(
    *,
    provider: str,
    api_key: str | None,
    api_secret: str | None,
    api_base: str | None,
    custom_config: dict[str, str] | None,
) -> None:
    """One Zoom provider holds the Zoom key and secret that Zoom Scribe and
    Zoom Decisions sign with."""
    if provider != LlmProviderNames.ZOOM_AI:
        return
    if api_base or custom_config:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Zoom AI Services uses its fixed hosted endpoint and does not accept custom configuration",
        )
    if not (api_key or "").strip() or not (api_secret or "").strip():
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Zoom AI Services requires an API key and an API secret",
        )


def _validate_voice_target_uri(provider: str, api_base: str | None) -> None:
    """A voice-only provider's api_base is its target URI; refuse one its
    voice client cannot use."""
    if provider not in VOICE_ONLY_PROVIDER_NAMES or not api_base:
        return
    validate_provider_base_url(api_base, field="target URI")
    try:
        client = get_voice_provider(
            build_transient_voice_provider(provider_type=provider, api_base=api_base)
        )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
    if not client.supports_target_uri():
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "This voice provider does not support a target URI.",
        )


def _validate_voice_config(
    *,
    provider: str,
    api_key: str | None,
    api_secret: str | None,
    api_base: str | None,
    voice_config: dict[str, Any] | None,
) -> None:
    """Build the voice client with the settings being saved, so settings it
    refuses (such as two Azure locales of one language) are not stored."""
    if not voice_config or voice_provider_type_for_llm(provider) is None:
        return
    try:
        get_voice_provider(
            build_transient_voice_provider(
                provider_type=provider,
                api_key=api_key,
                api_secret=api_secret,
                api_base=api_base,
                voice_config=voice_config,
            )
        )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e


def _is_voice_test(
    provider: str, model: str, purpose: LLMProviderPurpose | None
) -> bool:
    """A voice row's models, custom names included, test as voice models."""
    return (
        purpose == LLMProviderPurpose.VOICE
        or provider == LlmProviderNames.ZOOM_AI
        or provider in VOICE_ONLY_PROVIDER_NAMES
        or voice_catalog_model(provider, model) is not None
    )


def _test_voice_connection(
    *,
    provider: str,
    model: str,
    api_key: str | None,
    api_secret: str | None,
    api_base: str | None,
    voice_config: dict[str, Any] | None,
) -> None:
    """Test a voice provider's credentials with a real call: Zoom's decision
    check for a Zoom decision model, otherwise the voice client's own."""
    if provider == LlmProviderNames.ZOOM_AI and model_supports_decisions(
        provider, model
    ):
        try:
            build_decision_client(
                provider=provider,
                model=model,
                api_key=api_key,
                api_secret=api_secret,
            ).decide(_DECISION_CHECK_REQUEST, flow=LLMFlow.MODEL_VALIDATION)
        except (httpx.HTTPError, ValueError) as error:
            logger.warning("Zoom decision connection test failed")
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "Decision model validation failed. Check the provider credentials and model.",
            ) from error
        return

    _validate_voice_target_uri(provider, api_base)
    is_tts = model_supports_tts(provider, model)
    try:
        client = get_voice_provider(
            build_transient_voice_provider(
                provider_type=provider,
                api_key=api_key,
                api_secret=api_secret,
                api_base=api_base,
                voice_config=voice_config,
            ),
            stt_model=model if model_supports_stt(provider, model) else None,
            tts_model=model if is_tts else None,
        )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
    if is_tts and not client.get_available_tts_models():
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Voice provider does not support text-to-speech.",
        )
    try:
        run_async_sync_no_cancel(client.validate_credentials())
    except Exception as e:
        logger.warning("Voice provider connection test failed")
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR, VOICE_CONNECTION_TEST_FAILURE_MESSAGE
        ) from e


@admin_router.post("/test")
def test_llm_configuration(
    test_llm_request: TestLLMRequest,
    user: User = Depends(  # noqa: ARG001 - the permission gate; callers name it
        require_permission(Permission.MANAGE_LLMS)
    ),
    db_session: Session = Depends(get_session),
) -> None:
    """Test LLM configuration settings"""

    # the api key is sanitized if we are testing a provider already in the system

    test_api_key = test_llm_request.api_key
    test_custom_config = test_llm_request.custom_config
    existing_provider = None
    if test_llm_request.id:
        existing_provider = fetch_existing_llm_provider_by_id(
            id=test_llm_request.id, db_session=db_session
        )
        if (
            existing_provider
            and existing_provider.provider != test_llm_request.provider
        ):
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "The test provider must match the saved provider",
            )
        if existing_provider:
            test_custom_config = _restore_masked_custom_config_values(
                existing_custom_config=existing_provider.custom_config,
                new_custom_config=test_custom_config,
            )
        # if an API key is not provided, use the existing provider's API key.
        if existing_provider and not test_llm_request.api_key_changed:
            _validate_llm_provider_change(
                existing_api_base=existing_provider.api_base,
                existing_custom_config=existing_provider.custom_config,
                new_api_base=test_llm_request.api_base,
                new_custom_config=test_custom_config,
                api_key_changed=False,
            )
            test_api_key = (
                existing_provider.api_key.get_value(apply_mask=False)
                if existing_provider.api_key
                else None
            )
        if existing_provider and not test_llm_request.custom_config_changed:
            test_custom_config = existing_provider.custom_config

    test_api_secret = test_llm_request.api_secret
    if existing_provider and not test_llm_request.api_secret_changed:
        test_api_secret = _stored_secret(existing_provider)
    test_voice_config = (
        test_llm_request.voice_config
        if "voice_config" in test_llm_request.model_fields_set or not existing_provider
        else existing_provider.voice_config
    )
    _validate_zoom_provider(
        provider=test_llm_request.provider,
        api_key=test_api_key,
        api_secret=test_api_secret,
        api_base=test_llm_request.api_base,
        custom_config=test_custom_config,
    )

    test_custom_config = _validate_and_normalize_vertex_auth(
        provider=test_llm_request.provider,
        custom_config=test_custom_config,
    )
    _reject_assume_role_in_multi_tenant(test_custom_config)
    _reject_unsafe_custom_config(test_llm_request.provider, test_custom_config)
    _validate_llm_base_urls(
        test_llm_request.provider, test_llm_request.api_base, test_custom_config
    )

    test_purpose = test_llm_request.purpose or (
        existing_provider.purpose if existing_provider else None
    )
    if _is_voice_test(test_llm_request.provider, test_llm_request.model, test_purpose):
        _test_voice_connection(
            provider=test_llm_request.provider,
            model=test_llm_request.model,
            api_key=test_api_key,
            api_secret=test_api_secret,
            api_base=test_llm_request.api_base,
            voice_config=test_voice_config,
        )
        return

    if not model_supports_chat(test_llm_request.provider, test_llm_request.model):
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR, "The selected model does not support chat"
        )

    # For this "testing" workflow, we do *not* need the actual `max_input_tokens`.
    # Therefore, instead of performing additional, more complex logic, we just use a dummy value
    max_input_tokens = -1

    llm = get_llm(
        provider=test_llm_request.provider,
        model=test_llm_request.model,
        api_key=test_api_key,
        api_base=test_llm_request.api_base,
        api_version=test_llm_request.api_version,
        custom_config=test_custom_config,
        deployment_name=test_llm_request.deployment_name,
        max_input_tokens=max_input_tokens,
        base_model=test_llm_request.base_model,
    )

    error_msg = test_llm(llm)

    if error_msg:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, error_msg)


@admin_router.post("/test/default")
def test_default_provider(
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
) -> None:
    try:
        llm = get_default_llm()
    except ValueError:
        logger.exception("Failed to fetch default LLM Provider")
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, "No LLM Provider setup")

    error = test_llm(llm)
    if error:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(error))


@admin_router.get("/provider")
def list_llm_providers(
    include_image_gen: bool = Query(False),
    page_models: bool = Query(
        False,
        description="Return each provider's first page of models plus the "
        "workspace defaults, with next_model_configuration_offset, instead of "
        "every model",
    ),
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> LLMProviderResponse[LLMProviderView]:
    start_time = datetime.now(timezone.utc)
    logger.debug("Starting to fetch LLM providers")

    providers = fetch_existing_llm_providers(
        db_session=db_session,
        flow_type_filter=[],
        include_model_configurations=not page_models,
        include_voice_only=True,
    )
    default_text_model = fetch_role_model(db_session, ModelRole.CHAT)
    default_vision_model = fetch_role_model(db_session, ModelRole.IMAGE_PROCESSING)
    default_chat_naming_model = fetch_role_model(db_session, ModelRole.CHAT_NAMING)
    default_search_selection_model = fetch_role_model(
        db_session, ModelRole.SEARCH_SELECTION
    )
    default_auto_approval_model = fetch_role_model(db_session, ModelRole.AUTO_APPROVAL)
    default_stt_model = fetch_role_model(db_session, ModelRole.STT)
    default_tts_model = fetch_role_model(db_session, ModelRole.TTS)
    default_memory_dreaming_model = fetch_role_model(
        db_session, ModelRole.MEMORY_DREAMING
    )
    default_image_generation_model = fetch_role_model(
        db_session, ModelRole.IMAGE_GENERATION
    )
    # page_models is opt-in: the admin UI takes one page per provider plus the
    # defaults, callers that omit it still get every model.
    windows = (
        _page_model_windows(
            db_session,
            providers,
            [
                default_text_model,
                default_vision_model,
                default_chat_naming_model,
                default_search_selection_model,
                default_auto_approval_model,
                default_stt_model,
                default_tts_model,
                default_memory_dreaming_model,
                default_image_generation_model if include_image_gen else None,
            ],
        )
        if page_models
        else None
    )

    llm_provider_list: list[LLMProviderView] = []
    for llm_provider_model in providers:
        from_model_start = datetime.now(timezone.utc)
        if windows is None:
            full_llm_provider = LLMProviderView.from_model(
                llm_provider_model,
                include_image_generation_models=include_image_gen,
                include_voice_models=True,
            )
        else:
            window = windows[llm_provider_model.id]
            full_llm_provider = LLMProviderView.from_model(
                llm_provider_model,
                model_configurations=window.model_configurations,
                next_model_configuration_offset=window.next_offset,
                include_image_generation_models=include_image_gen,
                include_voice_models=True,
            )
        from_model_end = datetime.now(timezone.utc)
        from_model_duration = (from_model_end - from_model_start).total_seconds()
        logger.debug(
            "LLMProviderView.from_model took %s seconds",
            format(from_model_duration, ".2f"),
        )

        _mask_provider_credentials(full_llm_provider)
        llm_provider_list.append(full_llm_provider)

    end_time = datetime.now(timezone.utc)
    duration = (end_time - start_time).total_seconds()
    logger.debug(
        "Completed fetching LLM providers in %s seconds", format(duration, ".2f")
    )

    return LLMProviderResponse[LLMProviderView].from_models(
        providers=llm_provider_list,
        default_text=DefaultModel.from_model_config(default_text_model),
        default_vision=DefaultModel.from_model_config(default_vision_model),
        default_chat_naming=DefaultModel.from_model_config(default_chat_naming_model),
        default_search_selection=DefaultModel.from_model_config(
            default_search_selection_model
        ),
        default_auto_approval=DefaultModel.from_model_config(
            default_auto_approval_model
        ),
        default_stt=DefaultModel.from_model_config(default_stt_model),
        default_tts=DefaultModel.from_model_config(default_tts_model),
        default_memory_dreaming=DefaultModel.from_model_config(
            default_memory_dreaming_model
        ),
        default_image_generation=DefaultModel.from_model_config(
            default_image_generation_model
        ),
    )


@admin_router.get("/provider/{provider_id}")
def get_llm_provider(
    provider_id: int,
    include_image_gen: bool = Query(False),
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> LLMProviderView:
    """Read one provider without listing (and decrypting) every provider."""
    llm_provider_model = fetch_existing_llm_provider_by_id(provider_id, db_session)
    if llm_provider_model is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"LLM provider {provider_id} does not exist"
        )

    provider_view = LLMProviderView.from_model(
        llm_provider_model,
        include_image_generation_models=include_image_gen,
        include_voice_models=True,
    )
    _mask_provider_credentials(provider_view)
    return provider_view


@admin_router.get("/provider/{provider_id}/voices")
def list_llm_provider_voices(
    provider_id: int,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[VoiceOption]:
    """The voices a saved provider's text-to-speech models can use."""
    llm_provider_model = fetch_existing_llm_provider_by_id(
        provider_id, db_session, include_model_configurations=False
    )
    if llm_provider_model is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"LLM provider {provider_id} does not exist"
        )
    try:
        client = get_voice_provider(llm_provider_model)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
    return [VoiceOption(**voice) for voice in client.get_available_voices()]


@admin_router.get("/voices")
def list_voices_by_provider_type(
    provider_type: str,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
) -> list[VoiceOption]:
    """The voices a provider type offers, for a provider not saved yet."""
    try:
        client = get_voice_provider(
            build_transient_voice_provider(provider_type=provider_type.strip().lower())
        )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
    return [VoiceOption(**voice) for voice in client.get_available_voices()]


@admin_router.get("/router-models")
def list_router_model_providers(
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[LLMProviderView]:
    """Every router model configuration, grouped under its provider. Unlike
    the paged listings this never truncates: pickers offering a routing
    target must see disabled routers too, so no is_enabled or page filter."""
    views: list[LLMProviderView] = [
        LLMProviderView.from_model(
            provider,
            include_api_key=False,
            model_configurations=provider.model_configurations,
        )
        for provider in fetch_llm_providers_with_router_models(db_session)
    ]
    for view in views:
        _mask_provider_credentials(view)
    return views


@admin_router.patch("/model-routing")
def update_model_routing(
    update: ModelRoutingUpdateRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> Settings:
    """Same write path as PATCH /admin/settings for the routing fields, but
    scoped to MANAGE_LLMS so delegated model managers can save them."""
    with settings_write_lock():
        settings: Settings = load_settings(raise_on_error=True)
        if update.model_routing_enabled is not None:
            settings.model_routing_enabled = update.model_routing_enabled
        if "model_routing_model_configuration_id" in update.model_fields_set:
            routing_id: int | None = update.model_routing_model_configuration_id
            settings.model_routing_model_configuration_id = routing_id
            if routing_id is not None:
                routing_model: ModelConfiguration = require_router_model_configuration(
                    db_session, routing_id
                )
                # Disabled routers don't reach the picker's provider payload.
                if mark_model_configuration_enabled(db_session, routing_model):
                    invalidate_provider_listing_cache()
        store_settings(settings)
    return settings


def _resolve_decision_connection(
    request: DecisionProviderConnection,
    db_session: Session,
    allow_merged_row: bool = False,
) -> None:
    """Fills a saved provider's credentials into the request. Only a decision
    row qualifies, or, with `allow_merged_row` (a connection test), a type's
    merged row that holds decision models."""
    if request.provider not in DecisionProvider:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, "Unsupported decision provider")
    existing = (
        fetch_existing_llm_provider_by_id(request.id, db_session)
        if request.id is not None
        else None
    )
    if request.id is not None and existing is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Decision provider not found")
    if (
        existing
        and existing.purpose != LLMProviderPurpose.DECISION
        and not (
            allow_merged_row
            and LLMModelFlowType.DECISION
            in row_flow_types(existing.provider, existing.purpose)
        )
    ):
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "This provider is not a decision provider",
        )
    if existing:
        if existing.provider != request.provider:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "The provider must match the saved provider",
            )
        if "api_base" not in request.model_fields_set:
            request.api_base = existing.api_base
        if "api_version" not in request.model_fields_set:
            request.api_version = existing.api_version
        request.custom_config = _restore_masked_custom_config_values(
            existing_custom_config=existing.custom_config,
            new_custom_config=request.custom_config,
        )
        if not request.custom_config_changed:
            request.custom_config = existing.custom_config
        _validate_llm_provider_change(
            existing_api_base=existing.api_base,
            existing_custom_config=existing.custom_config,
            new_api_base=request.api_base,
            new_custom_config=request.custom_config,
            api_key_changed=request.api_key_changed,
        )
        if not request.api_key_changed:
            request.api_key = (
                existing.api_key.get_value(apply_mask=False)
                if existing.api_key
                else None
            )
        if not request.api_secret_changed:
            request.api_secret = _stored_secret(existing)
    if request.provider == LlmProviderNames.TYPESAFE and (
        request.api_base or request.custom_config
    ):
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR, "TypeSafe AI uses its hosted System One API"
        )
    _validate_zoom_provider(
        provider=request.provider,
        api_key=request.api_key,
        api_secret=request.api_secret,
        api_base=request.api_base,
        custom_config=request.custom_config,
    )
    if not (request.api_key or "").strip():
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR, "Decision providers require an API key"
        )


def _decision_provider_catalog(
    request: DecisionProviderConnection | LLMProviderUpsertRequest,
) -> dict[str, bool] | None:
    """The decision models the provider's live catalog lists, by model name,
    or None for a type whose bundled catalog is the source."""
    if request.provider == LlmProviderNames.VERCEL_AI_GATEWAY:
        payload = _get_openai_compatible_server_response(
            request.api_base or VERCEL_AI_GATEWAY_DEFAULT_API_BASE,
            request.api_key,
        )
        items = payload.get("data")
        if not isinstance(items, list):
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "Invalid models in the Vercel AI Gateway catalog",
            )
        return {
            item["id"]: False
            for item in items
            if isinstance(item, dict)
            and item.get("type") == "evaluation"
            and isinstance(item.get("id"), str)
            and item["id"]
        }
    if request.provider == LlmProviderNames.TYPESAFE:
        return {
            model.name: False for model in fetch_typesafe_models(request.api_key or "")
        }
    if request.provider == LlmProviderNames.OPENROUTER:
        return {
            model.id: model.supports_chat
            for model in _openrouter_decision_details(
                _get_openrouter_models_response(
                    request.api_base or "https://openrouter.ai/api/v1",
                    request.api_key,
                    decisions_only=True,
                )
            )
            if model.supports_decisions
        }
    return None


@admin_router.put("/decision-provider")
def put_decision_provider(
    request: DecisionProviderUpsertRequest,
    user: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> LLMProviderView:
    _resolve_decision_connection(request, db_session)
    try:
        result = upsert_decision_provider(
            request, db_session, _decision_provider_catalog(request)
        )
        _mask_provider_credentials(result)
        emit_audit_event(
            AuditAction.LLM_PROVIDER_UPDATE
            if request.id is not None
            else AuditAction.LLM_PROVIDER_CREATE,
            AuditOutcome.SUCCESS,
            actor=actor_from_user(user),
            resource_type="llm_provider",
            resource_id=result.id,
            extra={"name": result.name, "provider": result.provider},
        )
        return result
    except ValueError as error:
        db_session.rollback()
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(error)) from error
    finally:
        invalidate_provider_listing_cache()


@admin_router.post("/decision-provider/test")
def test_decision_provider(
    request: TestDecisionProviderRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    _resolve_decision_connection(request, db_session, allow_merged_row=True)
    catalog = _decision_provider_catalog(request)
    if not (
        request.model in catalog
        if catalog is not None
        else model_supports_decisions(request.provider, request.model)
    ):
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "The selected model does not support decisions",
        )
    try:
        build_decision_client(
            provider=request.provider,
            model=request.model,
            api_key=request.api_key or "",
            api_secret=request.api_secret,
            api_base=request.api_base,
        ).decide(_DECISION_CHECK_REQUEST, flow=LLMFlow.MODEL_VALIDATION)
    except SSRFException as error:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR, f"Invalid API base URL: {error}"
        ) from error
    except (httpx.HTTPError, ValueError) as error:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Decision model validation failed. Check the provider credentials and model.",
        ) from error


def _initial_auto_update_models(
    provider_name: str,
) -> list[ModelConfigurationUpsertRequest]:
    from onyx.llm.well_known_providers.llm_provider_options import (
        fetch_latest_models_for_provider,
        fetch_models_for_provider,
        get_recommendations,
    )

    recommended = [
        model.name for model in get_recommendations().get_visible_models(provider_name)
    ]
    # The first sync baselines the latest catalog, so start from it too.
    catalog = fetch_latest_models_for_provider(provider_name)
    if catalog is None:
        catalog = fetch_models_for_provider(provider_name)
    # A chat provider holds no voice models.
    return [
        ModelConfigurationUpsertRequest(name=name, is_enabled=name in recommended)
        for name in catalog + [name for name in recommended if name not in catalog]
        if voice_catalog_model(provider_name, name) is None
    ]


def _keeps_voice_models(
    request: LLMProviderUpsertRequest, existing_provider: LLMProviderModel | None
) -> bool:
    """Whether a save that keeps unsent models keeps a selected voice model."""
    if existing_provider is None or not request.keep_existing_models:
        return False
    sent = {model.name for model in request.model_configurations}
    return any(
        model.is_enabled
        and model.name not in sent
        and set(model.llm_model_flow_types) & set(VOICE_FLOW_TYPES)
        for model in existing_provider.model_configurations
    )


def _holds_voice_default_after_save(
    request: LLMProviderUpsertRequest,
    existing_provider: LLMProviderModel | None,
    db_session: Session,
) -> bool:
    """Whether the provider holds the STT or TTS default once the save
    applies: one the save assigns to it, or one it holds and keeps."""
    sent = {model.name for model in request.model_configurations}
    for role in (ModelRole.STT, ModelRole.TTS):
        if role in request.default_changes:
            change = request.default_changes[role]
            if change is not None and change.provider_id in (None, request.id):
                return True
            continue
        holder = fetch_role_model(db_session, role)
        if (
            existing_provider is not None
            and holder is not None
            and holder.llm_provider_id == existing_provider.id
            and (request.keep_existing_models or holder.name in sent)
        ):
            return True
    return False


@admin_router.put("/provider")
def put_llm_provider(
    llm_provider_upsert_request: LLMProviderUpsertRequest,
    is_creation: bool = Query(
        False,
        description="True if creating a new one, False if updating an existing provider",
    ),
    user: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> LLMProviderView:
    # validate request (e.g. if we're intending to create but the name already exists we should throw an error)
    # NOTE: may involve duplicate fetching to Postgres, but we're assuming SQLAlchemy is smart enough to cache
    # the result
    existing_provider = None
    if llm_provider_upsert_request.id:
        existing_provider = fetch_existing_llm_provider_by_id(
            id=llm_provider_upsert_request.id, db_session=db_session
        )

    if existing_provider and is_creation:
        raise OnyxError(
            OnyxErrorCode.DUPLICATE_RESOURCE,
            f"LLM Provider with name {llm_provider_upsert_request.name} and id={llm_provider_upsert_request.id} already exists",
        )
    elif not existing_provider and not is_creation:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND,
            f"LLM Provider with name {llm_provider_upsert_request.name} and id={llm_provider_upsert_request.id} does not exist",
        )

    # SSRF Protection: Validate api_base and custom_config match stored values
    if existing_provider:
        if (
            existing_provider.provider != llm_provider_upsert_request.provider
            and not llm_provider_upsert_request.api_key_changed
        ):
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "Changing the provider requires a new API key",
            )
        llm_provider_upsert_request.custom_config = (
            _restore_masked_custom_config_values(
                existing_custom_config=existing_provider.custom_config,
                new_custom_config=llm_provider_upsert_request.custom_config,
            )
        )
        _validate_llm_provider_change(
            existing_api_base=existing_provider.api_base,
            existing_custom_config=existing_provider.custom_config,
            new_api_base=llm_provider_upsert_request.api_base,
            new_custom_config=llm_provider_upsert_request.custom_config,
            api_key_changed=llm_provider_upsert_request.api_key_changed,
        )

    persona_ids = llm_provider_upsert_request.personas
    if persona_ids:
        _fetched_persona_ids, missing_personas = validate_persona_ids_exist(
            db_session, persona_ids
        )
        if missing_personas:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                f"Invalid persona IDs: {', '.join(map(str, missing_personas))}",
            )
        llm_provider_upsert_request.personas = list(dict.fromkeys(persona_ids))
        # Voice runs outside agents, so an agent restriction would turn voice
        # off for everyone. The purpose the save writes, inferred if omitted;
        # a provider that also holds selected voice models or a voice default
        # after the save counts too.
        if (
            resolve_upsert_purpose(llm_provider_upsert_request, existing_provider)
            == LLMProviderPurpose.VOICE
            or any(
                model.is_enabled
                and (
                    model.supports_stt
                    or model.supports_tts
                    or voice_catalog_model(
                        llm_provider_upsert_request.provider, model.name
                    )
                    is not None
                )
                for model in llm_provider_upsert_request.model_configurations
            )
            or _keeps_voice_models(llm_provider_upsert_request, existing_provider)
            or _holds_voice_default_after_save(
                llm_provider_upsert_request, existing_provider, db_session
            )
        ):
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "Voice providers cannot be limited to agents.",
            )

    # the llm api key is sanitized when returned to clients, so the only time we
    # should get a real key is when it is explicitly changed
    if existing_provider and not llm_provider_upsert_request.api_key_changed:
        llm_provider_upsert_request.api_key = (
            existing_provider.api_key.get_value(apply_mask=False)
            if existing_provider.api_key
            else None
        )
    if existing_provider and not llm_provider_upsert_request.api_secret_changed:
        llm_provider_upsert_request.api_secret = _stored_secret(existing_provider)
    if existing_provider and not llm_provider_upsert_request.custom_config_changed:
        llm_provider_upsert_request.custom_config = existing_provider.custom_config

    _validate_zoom_provider(
        provider=llm_provider_upsert_request.provider,
        api_key=llm_provider_upsert_request.api_key,
        api_secret=llm_provider_upsert_request.api_secret,
        api_base=llm_provider_upsert_request.api_base,
        custom_config=llm_provider_upsert_request.custom_config,
    )
    _validate_voice_target_uri(
        llm_provider_upsert_request.provider, llm_provider_upsert_request.api_base
    )
    _validate_voice_config(
        provider=llm_provider_upsert_request.provider,
        api_key=llm_provider_upsert_request.api_key,
        api_secret=llm_provider_upsert_request.api_secret,
        api_base=llm_provider_upsert_request.api_base,
        # An update without voice_config keeps the stored settings.
        voice_config=(
            llm_provider_upsert_request.voice_config
            if "voice_config" in llm_provider_upsert_request.model_fields_set
            or not existing_provider
            else existing_provider.voice_config
        ),
    )

    llm_provider_upsert_request.custom_config = _validate_and_normalize_vertex_auth(
        provider=llm_provider_upsert_request.provider,
        custom_config=llm_provider_upsert_request.custom_config,
    )
    _reject_assume_role_in_multi_tenant(llm_provider_upsert_request.custom_config)
    _reject_unsafe_custom_config(
        llm_provider_upsert_request.provider, llm_provider_upsert_request.custom_config
    )
    _validate_llm_base_urls(
        llm_provider_upsert_request.provider,
        llm_provider_upsert_request.api_base,
        llm_provider_upsert_request.custom_config,
    )

    if (
        llm_provider_upsert_request.provider == LlmProviderNames.TYPESAFE
        and not (llm_provider_upsert_request.api_key or "").strip()
    ):
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR, "TypeSafe AI requires an API key"
        )

    if llm_provider_upsert_request.provider not in AUTO_UPDATE_PROVIDERS:
        llm_provider_upsert_request.is_auto_mode = False
    provider_type_changed = bool(
        existing_provider
        and existing_provider.provider != llm_provider_upsert_request.provider
    )
    enabling_auto_update = llm_provider_upsert_request.is_auto_mode and (
        not (existing_provider and existing_provider.is_auto_mode)
        or provider_type_changed
    )
    # API clients may leave the model list to auto-update.
    if (
        llm_provider_upsert_request.is_auto_mode
        and not llm_provider_upsert_request.model_configurations
    ):
        if existing_provider and not provider_type_changed:
            llm_provider_upsert_request.keep_existing_models = True
        else:
            llm_provider_upsert_request.model_configurations = (
                _initial_auto_update_models(llm_provider_upsert_request.provider)
            )

    # Reset before the upsert, so no sync can use the old baseline once the
    # flag is on.
    if enabling_auto_update and existing_provider:
        reset_seen_catalog(existing_provider.id)

    # A model sent as a decision model is checked against the live catalog,
    # as a decision provider's save checks it.
    decision_models = (
        _decision_provider_catalog(llm_provider_upsert_request)
        if any(
            model.supports_decisions
            for model in llm_provider_upsert_request.model_configurations
        )
        else None
    )

    try:
        result = upsert_llm_provider(
            llm_provider_upsert_request=llm_provider_upsert_request,
            db_session=db_session,
            decision_models=decision_models,
        )

        _mask_provider_credentials(result)
        emit_audit_event(
            AuditAction.LLM_PROVIDER_CREATE
            if is_creation
            else AuditAction.LLM_PROVIDER_UPDATE,
            AuditOutcome.SUCCESS,
            actor=actor_from_user(user),
            resource_type="llm_provider",
            resource_id=result.id,
            extra={"name": result.name, "provider": result.provider},
        )
        return result
    except ValueError as e:
        logger.exception("Failed to upsert LLM Provider")
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e))
    finally:
        # upsert_llm_provider commits internally, so a post-commit failure
        # must still drop cached listings
        invalidate_provider_listing_cache()


@admin_router.delete("/provider/{provider_id}")
def delete_llm_provider(
    provider_id: int,
    force: bool = Query(False),
    user: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    if not force:
        # Only the chat default blocks a provider delete. Deleting a provider
        # that holds another flow's default clears that default deliberately —
        # see test_delete_default_vision_provider_clears_vision_default.
        model = fetch_role_model(db_session, ModelRole.CHAT)

        if model and model.llm_provider_id == provider_id:
            raise OnyxError(
                OnyxErrorCode.RESOURCE_IN_USE,
                "Cannot delete this provider: it holds the deployment's chat "
                "default model. Repoint that default first, or pass force=true.",
            )

    try:
        remove_llm_provider(db_session, provider_id)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, str(e))

    emit_audit_event(
        AuditAction.LLM_PROVIDER_DELETE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="llm_provider",
        resource_id=provider_id,
    )
    invalidate_provider_listing_cache()


@admin_router.post("/defaults")
def update_defaults(
    changes: DefaultModelChanges,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Move or clear several deployment defaults at once."""
    try:
        apply_default_changes__no_commit(db_session, changes.default_changes)
        db_session.commit()
    except ValueError as e:
        db_session.rollback()
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e))
    invalidate_provider_listing_cache()


@admin_router.post("/default")
def set_provider_as_default(
    default_model_request: DefaultModel,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    try:
        set_role_model(
            db_session,
            ModelRole.CHAT,
            default_model_request.provider_id,
            default_model_request.model_name,
        )
    except ValueError as exc:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(exc)) from exc
    invalidate_provider_listing_cache()


@admin_router.post("/default-vision")
def set_provider_as_default_vision(
    default_model: DefaultModel,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    update_default_vision_provider(
        provider_id=default_model.provider_id,
        vision_model=default_model.model_name,
        db_session=db_session,
    )
    invalidate_provider_listing_cache()


@admin_router.post("/default-chat-naming")
def set_provider_as_default_chat_naming(
    default_model: DefaultModel,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    try:
        set_role_model(
            db_session,
            ModelRole.CHAT_NAMING,
            default_model.provider_id,
            default_model.model_name,
        )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
    invalidate_provider_listing_cache()


@admin_router.delete("/default-chat-naming")
def clear_default_chat_naming(
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Clear the naming override; use the session model instead."""
    clear_role(db_session, ModelRole.CHAT_NAMING)
    invalidate_provider_listing_cache()


@admin_router.post("/default-search-selection")
def set_provider_as_default_search_selection(
    default_model: DefaultModel,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    try:
        set_role_model(
            db_session,
            ModelRole.SEARCH_SELECTION,
            default_model.provider_id,
            default_model.model_name,
        )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
    invalidate_provider_listing_cache()


@admin_router.delete("/default-search-selection")
def clear_default_search_selection(
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    clear_role(db_session, ModelRole.SEARCH_SELECTION)
    invalidate_provider_listing_cache()


@admin_router.post("/default-memory-dreaming")
def set_default_memory_dreaming_model(
    default_model: DefaultModel,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    try:
        set_role_model(
            db_session,
            ModelRole.MEMORY_DREAMING,
            default_model.provider_id,
            default_model.model_name,
        )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
    invalidate_provider_listing_cache()


@admin_router.delete("/default-memory-dreaming")
def clear_default_memory_dreaming(
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Clear the override; dreaming uses the default chat model."""
    clear_role(db_session, ModelRole.MEMORY_DREAMING)
    invalidate_provider_listing_cache()


@admin_router.post("/default-auto-approval")
def set_provider_as_default_auto_approval(
    default_model: DefaultModel,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    try:
        set_role_model(
            db_session,
            ModelRole.AUTO_APPROVAL,
            default_model.provider_id,
            default_model.model_name,
        )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
    invalidate_provider_listing_cache()


@admin_router.delete("/default-auto-approval")
def clear_default_auto_approval(
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Clear the model; Auto actions then ask the user."""
    clear_role(db_session, ModelRole.AUTO_APPROVAL)
    invalidate_provider_listing_cache()


@admin_router.get("/auto-config")
def get_auto_config(
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
) -> dict:
    """Get the current Auto mode configuration from GitHub.

    Returns the available models and default configurations for each
    supported provider type when using Auto mode.
    """
    config = fetch_llm_recommendations_from_github()
    if not config:
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "Failed to fetch configuration from GitHub",
        )
    return config.model_dump()


@admin_router.get("/vision-providers")
def get_vision_capable_providers(
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> LLMProviderResponse[VisionProviderResponse]:
    """Return a list of LLM providers and their models that support image input"""
    vision_models = fetch_existing_models(
        db_session=db_session, flow_types=[LLMModelFlowType.VISION]
    )

    # Group vision models by provider ID (using ID as key since it's hashable)
    provider_models: dict[int, list[str]] = defaultdict(list)
    providers_by_id: dict[int, LLMProviderView] = {}

    for vision_model in vision_models:
        if LLMModelFlowType.CHAT not in vision_model.llm_model_flow_types:
            continue
        provider_id = vision_model.llm_provider.id
        provider_models[provider_id].append(vision_model.name)
        # Only create the view once per provider
        if provider_id not in providers_by_id:
            provider_view = LLMProviderView.from_model(vision_model.llm_provider)
            _mask_provider_credentials(provider_view)
            providers_by_id[provider_id] = provider_view

    # Build response list
    vision_provider_response = [
        VisionProviderResponse(
            **providers_by_id[provider_id].model_dump(),
            vision_models=model_names,
        )
        for provider_id, model_names in provider_models.items()
    ]

    logger.debug("Found %s vision-capable providers", len(vision_provider_response))

    return LLMProviderResponse[VisionProviderResponse].from_models(
        providers=vision_provider_response,
        default_vision=DefaultModel.from_model_config(
            fetch_role_model(db_session, ModelRole.IMAGE_PROCESSING)
        ),
    )


"""Endpoints for all"""


def _fetch_persona_for_listing(
    persona_id: int, user: User, db_session: Session
) -> Persona:
    persona = fetch_persona_with_groups(db_session, persona_id)
    if not persona:
        raise OnyxError(OnyxErrorCode.PERSONA_NOT_FOUND, "Persona not found")

    if not user_can_access_persona(db_session, persona_id, user, get_editable=False):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "You don't have access to this assistant",
        )
    return persona


def _page_model_windows(
    db_session: Session,
    providers: list[LLMProviderModel],
    pinned_models: list[ModelConfiguration | None],
    flow_type: LLMModelFlowType | None = None,
    *,
    offset: int = 0,
    name_query: str | None = None,
) -> dict[int, ModelConfigurationWindow]:
    """All picker pages and searches rank the same eligible rows. The first
    page can also carry defaults that sort beyond it."""
    fixed = fixed_azure_chat_model_ids(db_session, providers)
    windows = fetch_model_configurations_page(
        db_session,
        [provider.id for provider in providers],
        flow_type=flow_type,
        fixed_chat_ids=fixed,
        offset=offset,
        name_query=name_query,
    )
    for model in pinned_models:
        if model is None or (
            flow_type is not None and flow_type not in model.llm_model_flow_types
        ):
            continue
        if (
            model.llm_provider_id in fixed
            and LLMModelFlowType.CHAT in model.llm_model_flow_types
            and model.id != fixed[model.llm_provider_id]
        ):
            continue
        window = windows.get(model.llm_provider_id)
        if window is None or any(
            mc.id == model.id for mc in window.model_configurations
        ):
            continue
        window.model_configurations.append(model)
    return windows


def _build_provider_descriptors(
    db_session: Session,
    providers: list[LLMProviderModel],
    pinned_models: list[ModelConfiguration | None],
) -> list[LLMProviderDescriptor]:
    providers = [
        provider
        for provider in providers
        if provider.provider != LlmProviderNames.TYPESAFE
    ]
    windows = _page_model_windows(
        db_session, providers, pinned_models, flow_type=LLMModelFlowType.CHAT
    )
    return [
        LLMProviderDescriptor.from_model(
            provider,
            windows[provider.id].model_configurations,
            windows[provider.id].next_offset,
        )
        for provider in providers
    ]


@basic_router.get(
    "/provider/{provider_id}/models", dependencies=[Depends(scope_exempt)]
)
def list_llm_provider_models(
    provider_id: int,
    offset: int = Query(0, ge=0),
    query: str | None = Query(None, max_length=200),
    persona_id: int | None = Query(None),
    flow_type: LLMModelFlowType | None = Query(None),
    user: User = Depends(current_chat_accessible_user),
    db_session: Session = Depends(get_session),
) -> ModelConfigurationPage:
    """The next page of a provider's models after the listing's first page, or
    with `query` one page of the models whose names contain it. `persona_id`
    applies that persona's restrictions as the persona listing does."""
    provider = fetch_existing_llm_provider_by_id(
        provider_id, db_session, include_model_configurations=False
    )
    if provider is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"LLM provider {provider_id} does not exist"
        )

    persona = (
        _fetch_persona_for_listing(persona_id, user, db_session)
        if persona_id is not None
        else None
    )
    can_manage_llms = has_global_permission(user, Permission.MANAGE_LLMS)
    user_group_ids = (
        set() if can_manage_llms else fetch_user_group_ids(db_session, user)
    )
    if not can_user_access_llm_provider(
        provider, user_group_ids, persona, can_manage_llms=can_manage_llms
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "You don't have access to this LLM provider",
        )

    window = _page_model_windows(
        db_session,
        [provider],
        pinned_models=[],
        offset=offset,
        name_query=query,
        flow_type=flow_type if can_manage_llms else LLMModelFlowType.CHAT,
    )[provider_id]
    return ModelConfigurationPage.from_model(
        provider,
        window.model_configurations,
        window.next_offset,
    )


@basic_router.get("/provider")
def list_llm_provider_basics(
    user: User = Depends(current_chat_accessible_user),
    db_session: Session = Depends(get_session),
) -> LLMProviderResponse[LLMProviderDescriptor]:
    """Get LLM providers accessible to the current user.

    Returns:
    - All public providers (is_public=True) - Always included
    - Restricted providers user can access via their group memberships

    For anonymous users or no_auth mode: returns only public providers
    This ensures backward compatibility while providing better UX for authenticated users.
    """
    start_time = datetime.now(timezone.utc)
    logger.debug("Starting to fetch user-accessible LLM providers")

    can_manage_llms = has_global_permission(user, Permission.MANAGE_LLMS)
    user_group_ids = (
        set() if can_manage_llms else fetch_user_group_ids(db_session, user)
    )

    cache_lookup = get_cached_provider_listing(
        persona_id=None, is_admin=can_manage_llms, user_group_ids=user_group_ids
    )
    if cache_lookup.response is not None:
        return cache_lookup.response

    # Providers that only serve image models have nothing to chat with.
    all_providers = fetch_existing_llm_providers(
        db_session,
        [LLMModelFlowType.CHAT, LLMModelFlowType.VISION],
        include_model_configurations=False,
    )
    default_text_model = fetch_role_model(db_session, ModelRole.CHAT)
    default_vision_model = fetch_role_model(db_session, ModelRole.IMAGE_PROCESSING)

    # Use centralized access control logic with persona=None since we're
    # listing providers without a specific persona context. This correctly:
    # - Includes public providers WITHOUT persona restrictions
    # - Includes providers user can access via group membership
    # - Excludes providers with persona restrictions (requires specific persona)
    # - Excludes non-public providers with no restrictions (admin-only)
    accessible_providers = _build_provider_descriptors(
        db_session,
        [
            provider
            for provider in all_providers
            if can_user_access_llm_provider(
                provider, user_group_ids, persona=None, can_manage_llms=can_manage_llms
            )
        ],
        [
            default_text_model,
            default_vision_model,
        ],
    )

    end_time = datetime.now(timezone.utc)
    duration = (end_time - start_time).total_seconds()
    logger.debug(
        "Completed fetching %s user-accessible providers in %s seconds",
        len(accessible_providers),
        format(duration, ".2f"),
    )

    response = LLMProviderResponse[LLMProviderDescriptor].from_models(
        providers=accessible_providers,
        default_text=DefaultModel.from_model_config(default_text_model),
        default_vision=DefaultModel.from_model_config(default_vision_model),
        # The composer offers the Auto approval mode only when this is set.
        default_auto_approval=DefaultModel.from_model_config(
            fetch_role_model(db_session, ModelRole.AUTO_APPROVAL)
        ),
    )
    cache_provider_listing(
        persona_id=None,
        is_admin=can_manage_llms,
        user_group_ids=user_group_ids,
        response=response,
        version=cache_lookup.version,
    )
    return response


def _valid_chat_models_for_persona(
    persona: Persona, user: User, db_session: Session
) -> list[ModelConfiguration]:
    can_manage_llms = has_global_permission(user, Permission.MANAGE_LLMS)
    user_group_ids = (
        set() if can_manage_llms else fetch_user_group_ids(db_session, user)
    )
    providers = [
        provider
        for provider in fetch_existing_llm_providers(
            db_session, [LLMModelFlowType.CHAT, LLMModelFlowType.VISION]
        )
        if can_user_access_llm_provider(
            provider, user_group_ids, persona, can_manage_llms=can_manage_llms
        )
    ]
    fixed = fixed_azure_chat_model_ids(db_session, providers)
    return [
        model
        for provider in providers
        for model in provider.model_configurations
        if model.is_enabled
        and LLMModelFlowType.CHAT in model.llm_model_flow_types
        and (provider.id not in fixed or model.id == fixed[provider.id])
    ]


def get_valid_model_names_for_persona(
    persona_id: int, user: User, db_session: Session
) -> list[str]:
    persona = fetch_persona_with_groups(db_session, persona_id)
    if not persona:
        return []
    return [
        model.name
        for model in _valid_chat_models_for_persona(persona, user, db_session)
    ]


def get_valid_model_configuration_ids_for_persona(
    persona: Persona, user: User, db_session: Session
) -> set[int]:
    """IDs disambiguate models with the same name on different providers."""
    return {
        model.id
        for model in _valid_chat_models_for_persona(persona, user, db_session)
        if model.id is not None
    }


@basic_router.get("/persona/{persona_id}/providers")
def list_llm_providers_for_persona(
    persona_id: int,
    user: User = Depends(current_chat_accessible_user),
    db_session: Session = Depends(get_session),
) -> LLMProviderResponse[LLMProviderDescriptor]:
    """Get LLM providers for a specific persona.

    Returns providers that the user can access when using this persona:
    - Public providers (respecting persona restrictions if set)
    - Restricted providers user can access via group/persona restrictions

    This endpoint is used for background fetching of restricted providers
    and should NOT block the UI.
    """
    start_time = datetime.now(timezone.utc)
    logger.debug("Starting to fetch LLM providers for persona %s", persona_id)

    persona = _fetch_persona_for_listing(persona_id, user, db_session)

    can_manage_llms = has_global_permission(user, Permission.MANAGE_LLMS)
    user_group_ids = (
        set() if can_manage_llms else fetch_user_group_ids(db_session, user)
    )

    cache_lookup = get_cached_provider_listing(
        persona_id=persona_id, is_admin=can_manage_llms, user_group_ids=user_group_ids
    )
    if cache_lookup.response is not None:
        return cache_lookup.response

    all_providers = fetch_existing_llm_providers(
        db_session,
        [LLMModelFlowType.CHAT, LLMModelFlowType.VISION],
        include_model_configurations=False,
    )

    default_text_model = fetch_role_model(db_session, ModelRole.CHAT)
    default_vision_model = fetch_role_model(db_session, ModelRole.IMAGE_PROCESSING)

    # Build default_text and default_vision using the persona's model config FK when
    # available, falling back to the global defaults.
    default_text = DefaultModel.from_model_config(default_text_model)
    default_vision = DefaultModel.from_model_config(default_vision_model)

    persona_default_model: ModelConfiguration | None = None
    if persona.default_model_configuration_id:
        model_config = fetch_model_configuration_by_id(
            db_session, persona.default_model_configuration_id
        )
        if model_config and can_user_access_llm_provider(
            model_config.llm_provider,
            user_group_ids,
            persona,
            can_manage_llms=can_manage_llms,
        ):
            persona_default_model = model_config
            default_text = DefaultModel(
                provider_id=model_config.llm_provider_id,
                model_name=model_config.name,
            )

    # Check access with persona context — respects persona restrictions
    llm_provider_list = _build_provider_descriptors(
        db_session,
        [
            llm_provider_model
            for llm_provider_model in all_providers
            if can_user_access_llm_provider(
                llm_provider_model,
                user_group_ids,
                persona,
                can_manage_llms=can_manage_llms,
            )
        ],
        [default_text_model, default_vision_model, persona_default_model],
    )

    end_time = datetime.now(timezone.utc)
    duration = (end_time - start_time).total_seconds()
    logger.debug(
        "Completed fetching %s LLM providers for persona %s in %s seconds",
        len(llm_provider_list),
        persona_id,
        format(duration, ".2f"),
    )

    response = LLMProviderResponse[LLMProviderDescriptor].from_models(
        providers=llm_provider_list,
        default_text=default_text,
        default_vision=default_vision,
    )
    cache_provider_listing(
        persona_id=persona_id,
        is_admin=can_manage_llms,
        user_group_ids=user_group_ids,
        response=response,
        version=cache_lookup.version,
    )
    return response


@admin_router.get("/provider-contextual-cost")
def get_provider_contextual_cost(
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[LLMCost]:
    """
    Get the cost of Re-indexing all documents for contextual retrieval.

    See https://docs.litellm.ai/docs/completion/token_usage#5-cost_per_token
    This includes:
    - The cost of invoking the LLM on each chunk-document pair to get
      - the doc_summary
      - the chunk_context
    - The per-token cost of the LLM used to generate the doc_summary and chunk_context
    """
    providers = fetch_existing_llm_providers(db_session, [LLMModelFlowType.CHAT])
    costs = []
    for provider in providers:
        for model_configuration in provider.model_configurations:
            llm_provider = LLMProviderView.from_model(provider)
            try:
                llm = get_llm(
                    provider=provider.provider,
                    model=model_configuration.name,
                    deployment_name=provider.deployment_name,
                    api_key=(
                        provider.api_key.get_value(apply_mask=False)
                        if provider.api_key
                        else None
                    ),
                    api_base=provider.api_base,
                    api_version=provider.api_version,
                    custom_config=provider.custom_config,
                    max_input_tokens=get_max_input_tokens_from_llm_provider(
                        llm_provider=llm_provider,
                        model_name=model_configuration.name,
                    ),
                    base_model=model_configuration.base_model,
                )
            except OnyxError as e:
                # A model the provider cannot serve as configured (e.g. an
                # Azure Claude deployment with only an Azure AD token) leaves
                # out only itself.
                logger.warning(
                    "Skipping %s on provider %s in the contextual cost: %s",
                    model_configuration.name,
                    provider.name or provider.provider,
                    e,
                )
                continue
            cost = get_llm_contextual_cost(llm)
            costs.append(
                LLMCost(
                    provider_name=provider.name or provider.provider,
                    model_name=model_configuration.name,
                    cost=cost,
                )
            )

    return costs


class _StaticBedrockBearerTokenProvider:
    """Supplies a fixed bearer token for the ``bedrock`` signing name only.

    Scoped to a single botocore session so concurrent requests can't observe
    each other's token — unlike ``AWS_BEARER_TOKEN_BEDROCK``, which is
    process-global and races across the threaded API server.
    """

    METHOD = "static-bedrock-bearer"

    def __init__(self, token: str) -> None:
        self._token = token

    def load_token(self, **kwargs: Any) -> FrozenAuthToken | None:
        # botocore forwards `signing_name` into the token-provider chain at
        # client-creation time. This is an internal botocore contract, not a
        # published API — re-validate on botocore upgrades. The end-to-end
        # `test_real_client_signs_with_bearer_token` guards against drift.
        if kwargs.get("signing_name") != "bedrock":
            return None
        return FrozenAuthToken(self._token)


def _build_bedrock_bearer_token_session(token: str, region_name: str) -> boto3.Session:
    """Build a boto3 session that authenticates Bedrock calls with the given
    bearer token, without touching process-wide environment state."""
    botocore_session = botocore.session.Session()
    botocore_session.set_config_variable("region", region_name)
    botocore_session.register_component(
        "token_provider",
        TokenProviderChain(providers=[_StaticBedrockBearerTokenProvider(token)]),
    )
    return boto3.Session(botocore_session=botocore_session)


@admin_router.post("/bedrock/available-models")
def get_bedrock_available_models(
    request: BedrockModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[BedrockFinalModelResponse]:
    """Fetch available Bedrock models for a specific region and credentials.

    Returns model IDs with display names from AWS. Prefers inference profiles
    (for cross-region support) over base models when available.
    """
    # When editing an existing provider the form sends the masked bearer token;
    # swap it back for the stored value so the AWS call uses real credentials.
    bearer_token = _resolve_bedrock_bearer_token(
        request.aws_bearer_token_bedrock, request.provider_id, db_session
    )
    if MULTI_TENANT and (request.aws_role_name or request.aws_external_id):
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, _ASSUME_ROLE_MULTI_TENANT_ERROR)

    try:
        # Precedence: bearer → keys → IAM
        client_config: Config | None = None
        if bearer_token:
            session = _build_bedrock_bearer_token_session(
                token=bearer_token,
                region_name=request.aws_region_name,
            )
            client_config = Config(signature_version="bearer")
        elif request.aws_access_key_id and request.aws_secret_access_key:
            session = boto3.Session(
                aws_access_key_id=request.aws_access_key_id,
                aws_secret_access_key=request.aws_secret_access_key,
                region_name=request.aws_region_name,
            )
        else:
            session = boto3.Session(region_name=request.aws_region_name)

        # Bearer tokens are bound to one account, so a role only applies to SigV4 auth.
        if request.aws_role_name and not bearer_token:
            session = _assume_bedrock_role(
                base_session=session,
                role_arn=request.aws_role_name,
                external_id=request.aws_external_id,
                region_name=request.aws_region_name,
            )

        try:
            bedrock = session.client("bedrock", config=client_config)
        except Exception as e:
            raise OnyxError(
                OnyxErrorCode.CREDENTIAL_INVALID,
                f"Failed to create Bedrock client: {e}. Check AWS credentials and region.",
            )

        # Build model info dict from foundation models (modelId -> metadata)
        model_summaries = bedrock.list_foundation_models().get("modelSummaries", [])
        model_info: dict[str, ModelMetadata] = {}
        available_models: set[str] = set()

        for model in model_summaries:
            model_id = model.get("modelId", "")
            # Skip invalid or non-LLM models (embeddings, image gen, non-streaming)
            if not is_valid_bedrock_model(
                model_id, model.get("responseStreamingSupported", False)
            ):
                continue

            available_models.add(model_id)
            input_modalities = model.get("inputModalities", [])
            model_info[model_id] = {
                "display_name": model.get("modelName", model_id),
                "supports_image_input": "IMAGE" in input_modalities,
            }

        # Get inference profiles (cross-region) - these are preferred over base models
        profile_ids: set[str] = set()
        cross_region_models: set[str] = set()
        try:
            inference_profiles = bedrock.list_inference_profiles(
                typeEquals="SYSTEM_DEFINED"
            ).get("inferenceProfileSummaries", [])
            for profile in inference_profiles:
                if not (profile_id := profile.get("inferenceProfileId")):
                    continue
                # Skip non-LLM inference profiles
                if not is_valid_bedrock_model(profile_id):
                    continue

                profile_ids.add(profile_id)

                # Extract base model ID (everything after first period)
                # e.g., "us.anthropic.claude-3-5-sonnet-..." -> "anthropic.claude-3-5-sonnet-..."
                if "." in profile_id:
                    base_model_id = profile_id.split(".", 1)[1]
                    cross_region_models.add(base_model_id)
                    region = profile_id.split(".")[0]

                    # Copy model info from base model to profile, with region suffix
                    if base_model_id in model_info:
                        base_info = model_info[base_model_id]
                        model_info[profile_id] = {
                            "display_name": f"{base_info['display_name']} ({region})",
                            "supports_image_input": base_info["supports_image_input"],
                        }
                    else:
                        # Base model not in region - infer metadata from profile
                        profile_name = profile.get("inferenceProfileName", "")
                        model_info[profile_id] = {
                            "display_name": (
                                f"{profile_name} ({region})"
                                if profile_name
                                else generate_bedrock_display_name(profile_id)
                            ),
                            "supports_image_input": (
                                catalog_model_supports_image_input(
                                    profile_id, LlmProviderNames.BEDROCK
                                )
                            ),
                        }
        except Exception as e:
            logger.warning("Couldn't fetch inference profiles for Bedrock: %s", e)

        # Prefer profiles: de-dupe available models, then add profile IDs
        candidates = (available_models - cross_region_models) | profile_ids

        # Build response with display names
        results: list[BedrockFinalModelResponse] = []
        for model_id in sorted(candidates, reverse=True):
            info: ModelMetadata | None = model_info.get(model_id)
            display_name = info["display_name"] if info else None

            # Fallback: generate display name from model ID if not available
            if not display_name or display_name == model_id:
                display_name = generate_bedrock_display_name(model_id)

            results.append(
                BedrockFinalModelResponse(
                    name=model_id,
                    display_name=display_name,
                    max_input_tokens=get_bedrock_token_limit(model_id),
                    supports_image_input=(
                        info["supports_image_input"] if info else False
                    ),
                )
            )

        # Sync new models to DB if provider_id is specified
        if request.provider_id is not None:
            _sync_fetched_models(
                db_session=db_session,
                provider_id=request.provider_id,
                models=[
                    SyncModelEntry(
                        name=r.name,
                        display_name=r.display_name,
                        max_input_tokens=r.max_input_tokens,
                        supports_image_input=r.supports_image_input,
                    )
                    for r in results
                ],
                source_label="Bedrock",
            )

        return results

    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        raise OnyxError(
            OnyxErrorCode.CREDENTIAL_INVALID,
            f"Failed to connect to AWS Bedrock: {e}",
        )
    except Exception as e:
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR,
            f"Unexpected error fetching Bedrock models: {e}",
        )


def _get_ollama_available_model_names(api_base: str) -> set[str]:
    """Fetch available model names from an Ollama server.

    An unreachable address surfaces as 400, not 502: the admin supplied the
    URL, so a server Onyx can't route to is a client misconfiguration.
    """
    tags_url = f"{api_base}/api/tags"
    try:
        with SSRFGuardClient(
            configured_server_ssrf_params(allow_loopback=True)
        ) as client:
            response = client.get(tags_url, timeout=5.0)
        response.raise_for_status()
        response_json = response.json()
    except SSRFException as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, f"Invalid API base URL: {e}")
    except httpx.HTTPStatusError as e:
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            f"Ollama server at {api_base} returned an error "
            f"({e.response.status_code}).",
        )
    except httpx.RequestError as e:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            f"Could not reach an Ollama server at {api_base}. Check that the URL "
            f"is correct and reachable from Onyx ({type(e).__name__}).",
        )
    except Exception as e:
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            f"Failed to fetch Ollama models: {e}",
        )

    models = response_json.get("models", [])
    return {model.get("name") for model in models if model.get("name")}


@admin_router.post("/ollama/available-models")
def get_ollama_available_models(
    request: OllamaModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[OllamaFinalModelResponse]:
    """Fetch the list of available models from an Ollama server."""

    cleaned_api_base = request.api_base.strip().rstrip("/")
    if not cleaned_api_base:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "API base URL is required to fetch Ollama models.",
        )

    model_names = _get_ollama_available_model_names(cleaned_api_base)
    if not model_names:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No models found from your Ollama server",
        )

    all_models_with_context_size_and_vision: list[OllamaFinalModelResponse] = []
    show_url = f"{cleaned_api_base}/api/show"

    with SSRFGuardClient(
        configured_server_ssrf_params(allow_loopback=True)
    ) as show_client:
        for model_name in model_names:
            context_limit: int | None = None
            supports_image_input: bool | None = None
            try:
                show_response = show_client.post(
                    show_url,
                    json={"model": model_name},
                    timeout=5.0,
                )
                show_response.raise_for_status()
                show_response_json = show_response.json()

                # Parse the response into the expected format
                ollama_model_details = OllamaModelDetails.model_validate(
                    show_response_json
                )

                # Check if this model supports completion/chat
                if not ollama_model_details.supports_completion():
                    continue

                # Optimistically access. Context limit is stored as "model_architecture.context" = int
                architecture = ollama_model_details.model_info.get(
                    "general.architecture", ""
                )
                context_limit = (
                    ollama_model_details.num_ctx
                    or ollama_model_details.model_info.get(
                        architecture + ".context_length"
                    )
                )
                supports_image_input = ollama_model_details.supports_image_input()
            except ValidationError as e:
                logger.warning(
                    "Invalid model details from Ollama server",
                    extra={"model": model_name, "validation_error": str(e)},
                )
            except Exception as e:
                logger.warning(
                    "Failed to fetch Ollama model details",
                    extra={"model": model_name, "error": str(e)},
                )

            # Note: context_limit may be None if Ollama API doesn't provide it.
            # The runtime will use LiteLLM fallback logic to determine max tokens.
            all_models_with_context_size_and_vision.append(
                OllamaFinalModelResponse(
                    name=model_name,
                    display_name=generate_ollama_display_name(model_name),
                    max_input_tokens=context_limit,
                    supports_image_input=supports_image_input or False,
                )
            )

    sorted_results = sorted(
        all_models_with_context_size_and_vision,
        key=lambda m: m.name.lower(),
    )

    # Sync new models to DB if provider_id is specified
    if request.provider_id is not None:
        _sync_fetched_models(
            db_session=db_session,
            provider_id=request.provider_id,
            models=[
                SyncModelEntry(
                    name=r.name,
                    display_name=r.display_name,
                    max_input_tokens=r.max_input_tokens,
                    supports_image_input=r.supports_image_input,
                )
                for r in sorted_results
            ],
            source_label="Ollama",
        )

    return sorted_results


def _get_openrouter_models_response(
    api_base: str, api_key: str | None, *, decisions_only: bool = False
) -> dict:
    """Perform GET to OpenRouter /models and return parsed JSON."""
    cleaned_api_base = api_base.strip().rstrip("/")
    url = f"{cleaned_api_base}/models"
    if decisions_only:
        url += "?output_modalities=decisions"
    headers: dict[str, str] = {
        # Optional headers recommended by OpenRouter for attribution
        "HTTP-Referer": "https://onyx.app",
        "X-Title": "Onyx",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        with SSRFGuardClient(
            configured_server_ssrf_params(allow_loopback=True)
        ) as client:
            response = client.get(url, headers=headers, timeout=10.0)
        response.raise_for_status()
        return response.json()
    except SSRFException as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, f"Invalid API base URL: {e}")
    except Exception as e:
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            f"Failed to fetch OpenRouter models: {e}",
        )


@admin_router.post("/typesafe/available-models")
def get_typesafe_available_models(
    request: TypeSafeModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[OpenRouterFinalModelResponse]:
    api_key = request.api_key
    if request.provider_id is not None:
        provider = fetch_existing_llm_provider_by_id(request.provider_id, db_session)
        if provider is None or provider.provider != LlmProviderNames.TYPESAFE:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "Model discovery requires a TypeSafe AI provider",
            )
        if provider.api_key:
            stored_key = provider.api_key.get_value(apply_mask=False)
            if not api_key or api_key == _mask_string(stored_key):
                api_key = stored_key
    if not api_key or not api_key.strip():
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR, "TypeSafe AI requires an API key"
        )
    results = [
        OpenRouterFinalModelResponse(
            name=model.name,
            display_name=model.name,
            max_input_tokens=None,
            supports_image_input=False,
            supports_chat=False,
            supports_decisions=True,
        )
        for model in fetch_typesafe_models(api_key)
    ]
    if request.provider_id is not None:
        _sync_fetched_models(
            db_session=db_session,
            provider_id=request.provider_id,
            models=[
                SyncModelEntry(
                    name=model.name,
                    display_name=model.display_name,
                    supports_chat=False,
                    supports_decisions=True,
                )
                for model in results
            ],
            source_label="TypeSafe AI",
        )
    return results


@admin_router.post("/openrouter/available-models")
def get_openrouter_available_models(
    request: OpenRouterModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[OpenRouterFinalModelResponse]:
    """Fetch available models from OpenRouter `/models` endpoint.

    Parses id, name (display), context_length, and architecture.input_modalities.
    """

    if request.provider_id is not None:
        provider = fetch_existing_llm_provider_by_id(request.provider_id, db_session)
        if provider is None or provider.provider != LlmProviderNames.OPENROUTER:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "Model discovery requires an OpenRouter provider",
            )

    api_key = _resolve_api_key(
        request.api_key, request.provider_id, request.api_base, db_session
    )

    response_json = _get_openrouter_models_response(
        api_base=request.api_base, api_key=api_key
    )
    try:
        decision_json = _get_openrouter_models_response(
            api_base=request.api_base, api_key=api_key, decisions_only=True
        )
    except OnyxError:
        logger.warning(
            "OpenRouter decision discovery unavailable; returning the chat catalog"
        )
        decision_json = {"data": []}

    data = response_json.get("data", [])
    decision_data = decision_json.get("data", [])
    if isinstance(data, list) and isinstance(decision_data, list):
        data = list(
            {
                item["id"]: item
                for item in [*data, *decision_data]
                if isinstance(item, dict) and "id" in item
            }.values()
        )
    if not isinstance(data, list) or len(data) == 0:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No models found from your OpenRouter endpoint",
        )

    results: list[OpenRouterFinalModelResponse] = []
    for item in data:
        try:
            model_details = OpenRouterModelDetails.model_validate(item)

            # NOTE: This should be removed if we ever support dynamically fetching embedding models.
            if model_details.is_embedding_model:
                continue

            # Strip vendor prefix since we group by vendor (e.g., "Microsoft: Phi 4" → "Phi 4")
            display_name = strip_openrouter_vendor_prefix(
                model_details.display_name, model_details.id
            )

            # Treat context_length of 0 as unknown (None)
            context_length = model_details.context_length or None

            results.append(
                OpenRouterFinalModelResponse(
                    name=model_details.id,
                    display_name=display_name,
                    max_input_tokens=context_length,
                    supports_image_input=model_details.supports_image_input,
                    supports_chat=model_details.supports_chat,
                    supports_decisions=model_details.supports_decisions,
                    is_router=model_details.is_router,
                )
            )
        except Exception as e:
            logger.warning(
                "Failed to parse OpenRouter model entry",
                extra={"error": str(e), "item": str(item)[:1000]},
            )

    if not results:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No compatible models found from OpenRouter",
        )

    sorted_results = sorted(results, key=lambda m: m.name.lower())

    # Sync new models to DB if provider_id is specified
    if request.provider_id is not None:
        _sync_fetched_models(
            db_session=db_session,
            provider_id=request.provider_id,
            models=[
                SyncModelEntry(
                    name=r.name,
                    display_name=r.display_name,
                    max_input_tokens=r.max_input_tokens,
                    supports_image_input=r.supports_image_input,
                    supports_chat=r.supports_chat,
                    supports_decisions=r.supports_decisions,
                    is_router=r.is_router,
                )
                for r in sorted_results
            ],
            source_label="OpenRouter",
        )

    return sorted_results


@admin_router.post("/lm-studio/available-models")
def get_lm_studio_available_models(
    request: LMStudioModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[LMStudioFinalModelResponse]:
    """Fetch available models from an LM Studio server.

    Uses the LM Studio-native /api/v1/models endpoint which exposes
    rich metadata including capabilities (vision, reasoning),
    display names, and context lengths.
    """
    cleaned_api_base = request.api_base.strip().rstrip("/")
    # Strip /v1 suffix that users may copy from OpenAI-compatible tool configs;
    # the native metadata endpoint lives at /api/v1/models, not /v1/api/v1/models.
    cleaned_api_base = cleaned_api_base.removesuffix("/v1")
    if not cleaned_api_base:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "API base URL is required to fetch LM Studio models.",
        )

    # If provider_id is given and the api_key hasn't been changed by the user,
    # fall back to the stored API key from the database (the form value is masked).
    # Only do so when the api_base matches what is stored.
    api_key = request.api_key
    if request.provider_id is not None and not request.api_key_changed:
        existing_provider = fetch_existing_llm_provider_by_id(
            request.provider_id, db_session
        )
        if existing_provider and existing_provider.custom_config:
            stored_base = (existing_provider.api_base or "").strip().rstrip("/")
            if stored_base == cleaned_api_base:
                api_key = existing_provider.custom_config.get(
                    LM_STUDIO_API_KEY_CONFIG_KEY
                )

    url = f"{cleaned_api_base}/api/v1/models"
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        with SSRFGuardClient(
            configured_server_ssrf_params(allow_loopback=True)
        ) as client:
            response = client.get(url, headers=headers, timeout=10.0)
        response.raise_for_status()
        response_json = response.json()
    except SSRFException as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, f"Invalid API base URL: {e}")
    except Exception as e:
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            f"Failed to fetch LM Studio models: {e}",
        )

    models = response_json.get("models", [])
    if not isinstance(models, list) or len(models) == 0:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No models found from your LM Studio server.",
        )

    results: list[LMStudioFinalModelResponse] = []
    for item in models:
        try:
            # Filter to LLM-type models only (skip embeddings, etc.)
            if item.get("type") != "llm":
                continue

            model_key = item.get("key")
            if not model_key:
                continue

            display_name = item.get("display_name") or model_key
            max_context_length = item.get("max_context_length")
            capabilities = item.get("capabilities") or {}

            results.append(
                LMStudioFinalModelResponse(
                    name=model_key,
                    display_name=display_name,
                    max_input_tokens=max_context_length,
                    supports_image_input=lm_studio_capability_enabled(
                        capabilities.get("vision")
                    ),
                    supports_reasoning=lm_studio_capability_enabled(
                        capabilities.get("reasoning")
                    )
                    or is_reasoning_model(model_key, display_name),
                )
            )
        except Exception as e:
            logger.warning(
                "Failed to parse LM Studio model entry",
                extra={"error": str(e), "item": str(item)[:1000]},
            )

    if not results:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No compatible models found from LM Studio server.",
        )

    sorted_results = sorted(results, key=lambda m: m.name.lower())

    # Sync new models to DB if provider_id is specified
    if request.provider_id is not None:
        _sync_fetched_models(
            db_session=db_session,
            provider_id=request.provider_id,
            models=[
                SyncModelEntry(
                    name=r.name,
                    display_name=r.display_name,
                    max_input_tokens=r.max_input_tokens,
                    supports_image_input=r.supports_image_input,
                    supports_reasoning=r.supports_reasoning,
                )
                for r in sorted_results
            ],
            source_label="LM Studio",
        )

    return sorted_results


@admin_router.post("/litellm/available-models")
def get_litellm_available_models(
    request: LitellmModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[LitellmFinalModelResponse]:
    """Fetch available models from LiteLLM proxy /v1/model/info endpoint."""
    api_key = _resolve_api_key(
        request.api_key, request.provider_id, request.api_base, db_session
    )

    response_json = _get_litellm_models_response(
        api_key=api_key, api_base=request.api_base
    )

    models = response_json.get("data", [])
    if not isinstance(models, list) or len(models) == 0:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No models found from your Litellm endpoint",
        )

    results: list[LitellmFinalModelResponse] = []
    for model in models:
        try:
            model_details = LitellmModelDetails.model_validate(model)

            litellm_params_model = model_details.get_litellm_params_model()

            # Skip non-chat models
            if is_non_chat_model(litellm_params_model) or is_non_chat_model(
                model_details.model_name
            ):
                continue

            results.append(
                LitellmFinalModelResponse(
                    provider_name=model_details.get_custom_llm_provider(),
                    model_name=model_details.model_name,
                    litellm_params_model=litellm_params_model,
                    max_input_tokens=model_details.get_max_input_tokens(),
                    supports_image_input=model_details.supports_image_input(),
                    supports_reasoning=model_details.supports_reasoning(),
                )
            )
        except Exception as e:
            logger.warning(
                "Failed to parse Litellm model entry",
                extra={"error": str(e), "item": str(model)[:1000]},
            )

    if not results:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No compatible models found from Litellm",
        )

    sorted_results = sorted(results, key=lambda m: m.model_name.lower())

    # Sync new models to DB if provider_id is specified
    if request.provider_id is not None:
        _sync_fetched_models(
            db_session=db_session,
            provider_id=request.provider_id,
            models=[
                SyncModelEntry(
                    name=r.model_name,
                    display_name=r.model_name,
                    max_input_tokens=r.max_input_tokens,
                    supports_image_input=r.supports_image_input,
                    supports_reasoning=r.supports_reasoning,
                )
                for r in sorted_results
            ],
            source_label="LiteLLM",
        )

    return sorted_results


def _get_litellm_models_response(api_key: str | None, api_base: str) -> dict:
    """Perform GET to LiteLLM proxy /v1/model/info and return parsed JSON."""
    cleaned_api_base = api_base.strip().rstrip("/")
    url = f"{cleaned_api_base}/v1/model/info"

    return _get_openai_compatible_models_response(
        url=url,
        source_name="LiteLLM proxy",
        api_key=api_key,
    )


def _get_openai_compatible_models_response(
    url: str,
    source_name: str,
    api_key: str | None = None,
    api_key_header: str | None = None,
) -> dict:
    """Fetch model metadata from an OpenAI-compatible `/models` endpoint.
    The key goes in `api_key_header` when given, else as a Bearer token."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://onyx.app",
        "X-Title": "Onyx",
    }
    if not api_key or api_key_header:
        headers.pop("Authorization")
    if api_key and api_key_header:
        headers[api_key_header] = api_key

    try:
        with SSRFGuardClient(
            configured_server_ssrf_params(allow_loopback=True)
        ) as client:
            response = client.get(url, headers=headers, timeout=10.0)
        response.raise_for_status()
        return response.json()
    except SSRFException as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, f"Invalid API base URL: {e}")
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 401:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                f"Authentication failed: invalid or missing API key for {source_name}.",
            )
        elif e.response.status_code == 404:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                f"{source_name} models endpoint not found at {url}. Please verify the API base URL.",
            )
        else:
            raise OnyxError(
                OnyxErrorCode.BAD_GATEWAY,
                f"Failed to fetch {source_name} models: {e}",
            )
    except httpx.RequestError as e:
        logger.warning(
            "Could not reach OpenAI-compatible models endpoint",
            extra={"source": source_name, "url": url, "error": str(e)},
            exc_info=True,
        )
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            f"Could not reach {source_name} at {url}. Check that the URL is "
            f"correct and reachable from Onyx ({type(e).__name__}).",
        )
    except ValueError as e:
        logger.warning(
            "Received invalid model response from OpenAI-compatible endpoint",
            extra={"source": source_name, "url": url, "error": str(e)},
            exc_info=True,
        )
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            f"Failed to fetch {source_name} models: {e}",
        )


@admin_router.post("/bifrost/available-models")
def get_bifrost_available_models(
    request: BifrostModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[BifrostFinalModelResponse]:
    """Fetch available models from Bifrost gateway /v1/models endpoint."""
    api_key = _resolve_api_key(
        request.api_key, request.provider_id, request.api_base, db_session
    )

    response_json = _get_bifrost_models_response(
        api_base=request.api_base, api_key=api_key
    )

    models = response_json.get("data", [])
    if not isinstance(models, list) or len(models) == 0:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No models found from your Bifrost endpoint",
        )

    results: list[BifrostFinalModelResponse] = []
    for model in models:
        try:
            model_id = model.get("id", "")
            # Prefer Bifrost's `normalized_name` (e.g. "Claude Sonnet 4.5"),
            # which is only populated for models in its pricing catalog;
            # fall back to the OpenAI-compatible `name`, then the raw id.
            model_name = model.get("normalized_name") or model.get("name") or model_id

            if not model_id:
                continue

            # Skip non-chat models
            if is_non_chat_model(model_id):
                continue

            results.append(
                BifrostFinalModelResponse(
                    name=model_id,
                    display_name=model_name,
                    max_input_tokens=model.get("context_length"),
                    # Vision support from the model catalog, not a hardcoded list
                    supports_image_input=catalog_model_supports_image_input(
                        model_id, LlmProviderNames.BIFROST
                    ),
                    # Reasoning support from the model catalog, with the
                    # substring heuristic covering models LiteLLM doesn't know
                    supports_reasoning=model_is_reasoning_model(
                        model_id, LlmProviderNames.BIFROST
                    )
                    or is_reasoning_model(model_id, model_name),
                )
            )
        except Exception as e:
            logger.warning(
                "Failed to parse Bifrost model entry",
                extra={"error": str(e), "item": str(model)[:1000]},
            )

    if not results:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No compatible models found from Bifrost",
        )

    sorted_results = sorted(results, key=lambda m: m.name.lower())

    # Sync new models to DB if provider_id is specified
    if request.provider_id is not None:
        _sync_fetched_models(
            db_session=db_session,
            provider_id=request.provider_id,
            models=[
                SyncModelEntry(
                    name=r.name,
                    display_name=r.display_name,
                    max_input_tokens=r.max_input_tokens,
                    supports_image_input=r.supports_image_input,
                    supports_reasoning=r.supports_reasoning,
                )
                for r in sorted_results
            ],
            source_label="Bifrost",
        )

    return sorted_results


def _get_bifrost_models_response(api_base: str, api_key: str | None = None) -> dict:
    """Perform GET to Bifrost /v1/models and return parsed JSON."""
    cleaned_api_base = api_base.strip().rstrip("/")
    # Ensure we hit /v1/models
    if cleaned_api_base.endswith("/v1"):
        url = f"{cleaned_api_base}/models"
    else:
        url = f"{cleaned_api_base}/v1/models"

    return _get_openai_compatible_models_response(
        url=url,
        source_name="Bifrost",
        api_key=api_key,
    )


def _get_nebius_tokenfactory_models_response(
    api_base: str, api_key: str | None = None
) -> dict:
    """GET Nebius TokenFactory /v1/models?verbose=true and return parsed JSON.

    The verbose flag is what surfaces per-model `context_length`,
    `architecture.modality`, and `supported_features` (which lists "tools",
    "reasoning", etc.).
    """
    cleaned_api_base = api_base.strip().rstrip("/")
    if cleaned_api_base.endswith("/v1"):
        url = f"{cleaned_api_base}/models"
    else:
        url = f"{cleaned_api_base}/v1/models"

    return _get_openai_compatible_models_response(
        url=f"{url}?verbose=true",
        source_name="Nebius TokenFactory",
        api_key=api_key,
    )


def _nebius_modality_supports_image(model: dict) -> bool:
    """Vision support = the model's input modality includes images.

    `architecture.modality` looks like "text->text" or "text+image->text".
    """
    architecture = model.get("architecture") or {}
    modality = architecture.get("modality") or ""
    input_modality = modality.split("->")[0] if "->" in modality else modality
    return "image" in input_modality.lower()


@admin_router.post("/nebius-tokenfactory/available-models")
def get_nebius_tokenfactory_available_models(
    request: NebiusTokenfactoryModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[NebiusTokenfactoryFinalModelResponse]:
    """Fetch chat models from Nebius TokenFactory, with per-model context
    length and tool/vision capabilities read straight from the source API."""
    api_key = _resolve_api_key(
        request.api_key, request.provider_id, request.api_base, db_session
    )

    response_json = _get_nebius_tokenfactory_models_response(
        api_base=request.api_base, api_key=api_key
    )

    models = response_json.get("data", [])
    if not isinstance(models, list) or len(models) == 0:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No models found from your Nebius TokenFactory endpoint",
        )

    results: list[NebiusTokenfactoryFinalModelResponse] = []
    for model in models:
        try:
            model_id = model.get("id", "")
            if not model_id:
                continue
            if is_non_chat_model(model_id):
                continue

            # Only keep models whose output modality is text (chat / vision-chat);
            # this drops embeddings/rerankers that slip past the name check.
            architecture = model.get("architecture") or {}
            modality = architecture.get("modality") or "text->text"
            output_modality = modality.split("->")[-1] if "->" in modality else "text"
            if output_modality.strip().lower() != "text":
                continue

            display_name = model.get("name") or model_id
            context_length = model.get("context_length") or None

            features = model.get("supported_features")
            if isinstance(features, list):
                feature_list = [str(f) for f in features]
                supports_reasoning = "reasoning" in feature_list
            else:
                feature_list = []
                # No feature data from the source; fall back to the LiteLLM
                # cost map, then the substring heuristic
                supports_reasoning = model_is_reasoning_model(
                    model_id, LlmProviderNames.NEBIUS_TOKENFACTORY
                ) or is_reasoning_model(model_id, display_name)

            # Display-only metadata for the model picker.
            regions = model.get("regions") or []
            country_code = (
                regions[0].get("country_code")
                if regions and isinstance(regions[0], dict)
                else None
            )
            limits = model.get("per_request_limits") or {}
            requests_per_minute = (
                limits.get("requests_per_minute") if isinstance(limits, dict) else None
            )

            results.append(
                NebiusTokenfactoryFinalModelResponse(
                    name=model_id,
                    display_name=display_name,
                    max_input_tokens=context_length,
                    supports_image_input=_nebius_modality_supports_image(model),
                    supports_reasoning=supports_reasoning,
                    quantization=model.get("quantization"),
                    country_code=country_code,
                    requests_per_minute=requests_per_minute,
                    supported_features=feature_list,
                )
            )
        except Exception as e:
            logger.warning(
                "Failed to parse Nebius TokenFactory model entry",
                extra={"error": str(e), "item": str(model)[:1000]},
            )

    if not results:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No compatible models found from Nebius TokenFactory",
        )

    sorted_results = sorted(results, key=lambda m: m.name.lower())

    if request.provider_id is not None:
        _sync_fetched_models(
            db_session=db_session,
            provider_id=request.provider_id,
            models=[
                SyncModelEntry(
                    name=r.name,
                    display_name=r.display_name,
                    max_input_tokens=r.max_input_tokens,
                    supports_image_input=r.supports_image_input,
                    supports_reasoning=r.supports_reasoning,
                )
                for r in sorted_results
            ],
            source_label="Nebius TokenFactory",
        )

    return sorted_results


@admin_router.post("/openai-compatible/available-models")
def get_openai_compatible_server_available_models(
    request: OpenAICompatibleModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[OpenAICompatibleFinalModelResponse]:
    """Fetch available models from a generic OpenAI-compatible /v1/models endpoint."""
    api_key = _resolve_api_key(
        request.api_key, request.provider_id, request.api_base, db_session
    )

    response_json = _get_openai_compatible_server_response(
        api_base=request.api_base, api_key=api_key
    )
    return _catalog_backed_chat_models(
        response_json,
        provider=LlmProviderNames.OPENAI_COMPATIBLE,
        source_label="OpenAI-Compatible",
        provider_id=request.provider_id,
        db_session=db_session,
    )


def _catalog_backed_chat_models(
    response_json: dict,
    provider: LlmProviderNames,
    source_label: str,
    provider_id: int | None,
    db_session: Session,
) -> list[OpenAICompatibleFinalModelResponse]:
    """Map an OpenAI-shaped `/models` listing to sorted chat model configs.

    The listing has no capability flags, so image and reasoning support come
    from the model catalog. Syncs into the provider when `provider_id` is given.
    """
    models = response_json.get("data", [])
    if not isinstance(models, list) or len(models) == 0:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            f"No models found from your {source_label} endpoint",
        )

    results: list[OpenAICompatibleFinalModelResponse] = []
    for model in models:
        try:
            model_id = model.get("id", "")
            # An entry can name the model behind its id (an Azure deployment).
            base_model = model.get("model") or None
            catalog_name = base_model or model_id
            if not model_id or is_non_chat_model(catalog_name):
                continue
            serving_provider = resolve_serving_provider(
                provider, model_id, None, base_model
            )
            display_name = model.get("name") or model_id
            results.append(
                OpenAICompatibleFinalModelResponse(
                    name=model_id,
                    base_model=base_model,
                    display_name=display_name,
                    max_input_tokens=model.get("context_length"),
                    supports_image_input=catalog_model_supports_image_input(
                        catalog_name, serving_provider
                    ),
                    # The substring heuristic covers models LiteLLM doesn't know.
                    supports_reasoning=model_is_reasoning_model(
                        catalog_name, serving_provider
                    )
                    or is_reasoning_model(catalog_name, display_name),
                )
            )
        except Exception as e:
            logger.warning(
                "Failed to parse model entry",
                extra={
                    "source": source_label,
                    "error": str(e),
                    "item": str(model)[:1000],
                },
            )

    if not results:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            f"No compatible models found from your {source_label} endpoint",
        )

    sorted_results = sorted(results, key=lambda m: m.name.lower())

    if provider_id is not None:
        _sync_fetched_models(
            db_session=db_session,
            provider_id=provider_id,
            models=[
                SyncModelEntry(
                    name=r.name,
                    base_model=r.base_model,
                    display_name=r.display_name,
                    max_input_tokens=r.max_input_tokens,
                    supports_image_input=r.supports_image_input,
                    supports_reasoning=r.supports_reasoning,
                )
                for r in sorted_results
            ],
            source_label=source_label,
        )

    return sorted_results


def _get_openai_compatible_server_response(
    api_base: str, api_key: str | None = None
) -> dict:
    """Perform GET to an OpenAI-compatible /v1/models and return parsed JSON."""
    cleaned_api_base = api_base.strip().rstrip("/")
    # Ensure we hit /v1/models
    if cleaned_api_base.endswith("/v1"):
        url = f"{cleaned_api_base}/models"
    else:
        url = f"{cleaned_api_base}/v1/models"

    return _get_openai_compatible_models_response(
        url=url,
        source_name="OpenAI-Compatible",
        api_key=api_key,
    )


def _openrouter_decision_details(payload: object) -> list[OpenRouterModelDetails]:
    items = payload.get("data", []) if isinstance(payload, dict) else []
    if not isinstance(items, list):
        return []

    details: list[OpenRouterModelDetails] = []
    for item in items:
        try:
            details.append(OpenRouterModelDetails.model_validate(item))
        except ValidationError:
            logger.warning("Skipping malformed OpenRouter decision model entry")
    return details


@admin_router.post("/vercel-ai-gateway/available-models")
def get_vercel_ai_gateway_available_models(
    request: VercelAIGatewayModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[VercelAIGatewayFinalModelResponse]:
    """Fetch available models from the Vercel AI Gateway catalog.

    The catalog needs no credentials and carries richer metadata than LiteLLM's
    static map, so it drives every field here.
    """
    api_base = (
        (request.api_base or VERCEL_AI_GATEWAY_DEFAULT_API_BASE).strip().rstrip("/")
    )
    url = f"{api_base}/models" if api_base.endswith("/v1") else f"{api_base}/v1/models"

    # On edit the form sends a masked key, so resolve the stored one.
    api_key = _resolve_api_key(
        request.api_key, request.provider_id, api_base, db_session
    )

    response_json = _get_openai_compatible_models_response(
        url=url,
        source_name="Vercel AI Gateway",
        api_key=api_key,
    )

    models = response_json.get("data", [])
    if not isinstance(models, list) or len(models) == 0:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No models found in the Vercel AI Gateway catalog",
        )

    results: list[VercelAIGatewayFinalModelResponse] = []
    for model in models:
        try:
            model_id = model.get("id", "")
            model_type = model.get("type")
            if not model_id or model_type not in {"language", "evaluation"}:
                continue

            modalities = model.get("modalities") or {}
            input_modalities = modalities.get("input") or []
            supported_parameters = model.get("supported_parameters") or []

            results.append(
                VercelAIGatewayFinalModelResponse(
                    name=model_id,
                    display_name=model.get("name") or model_id,
                    max_input_tokens=model.get("context_window"),
                    supports_image_input="image" in input_modalities,
                    supports_reasoning="reasoning" in supported_parameters,
                    supports_chat=model_type == "language",
                    supports_decisions=model_type == "evaluation",
                )
            )
        except Exception as e:
            logger.warning(
                "Failed to parse Vercel AI Gateway model entry",
                extra={"error": str(e), "item": str(model)[:1000]},
            )

    if not results:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No compatible models found in the Vercel AI Gateway catalog",
        )

    sorted_results = sorted(results, key=lambda m: m.name.lower())

    if request.provider_id is not None:
        _sync_fetched_models(
            db_session=db_session,
            provider_id=request.provider_id,
            models=[
                SyncModelEntry(
                    name=r.name,
                    display_name=r.display_name,
                    max_input_tokens=r.max_input_tokens,
                    supports_image_input=r.supports_image_input,
                    supports_reasoning=r.supports_reasoning,
                    supports_chat=r.supports_chat,
                    supports_decisions=r.supports_decisions,
                )
                for r in sorted_results
            ],
            source_label="Vercel AI Gateway",
        )

    return sorted_results


# Azure serves its deployments listing only on this dated api-version; newer
# versions and the v1 API answer 404.
_AZURE_DEPLOYMENTS_API_VERSION = "2023-03-15-preview"


@admin_router.post("/azure/available-models")
def get_azure_available_models(
    request: OpenAICompatibleModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[OpenAICompatibleFinalModelResponse]:
    """List the ready deployments of an Azure OpenAI or Azure AI Foundry
    resource, by deployment name, each with the model behind it: chat
    deployments, then image generation deployments for opt-in image
    generation. `api_base` is the resource origin."""
    api_key = _resolve_api_key(
        request.api_key, request.provider_id, request.api_base, db_session
    )
    api_base = request.api_base.strip().rstrip("/")
    # The listing decides each deployment's routing, so only a fetch from the
    # saved endpoint updates the saved rows. Save writes rows for a new one.
    saved_provider = (
        fetch_existing_llm_provider_by_id(request.provider_id, db_session)
        if request.provider_id is not None
        else None
    )
    sync_provider_id = (
        saved_provider.id
        if saved_provider is not None
        and (saved_provider.api_base or "").strip().rstrip("/") == api_base
        else None
    )
    response_json = _get_openai_compatible_models_response(
        url=f"{api_base}/openai/deployments?api-version={_AZURE_DEPLOYMENTS_API_VERSION}",
        source_name="Azure",
        api_key=api_key,
        api_key_header="api-key",
    )
    deployments = response_json.get("data", [])
    ready = [
        deployment
        for deployment in (deployments if isinstance(deployments, list) else [])
        if isinstance(deployment, dict)
        and deployment.get("id")
        and deployment.get("status") == "succeeded"
    ]
    image_models = [
        OpenAICompatibleFinalModelResponse(
            name=deployment["id"],
            base_model=deployment.get("model") or None,
            display_name=deployment["id"],
            max_input_tokens=None,
            supports_image_input=False,
            supports_reasoning=False,
            supports_image_generation=True,
        )
        for deployment in sorted(ready, key=lambda d: str(d["id"]).lower())
        if resolve_model_mode(deployment.get("model") or deployment["id"])
        == "image_generation"
    ]
    # A resource can hold only image deployments; the listing fails only when
    # it offers neither kind.
    chat_deployments = [
        deployment
        for deployment in ready
        if not is_non_chat_model(deployment.get("model") or deployment["id"])
    ]
    if not chat_deployments and not image_models:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No compatible deployments found on your Azure resource",
        )
    chat_models = (
        _catalog_backed_chat_models(
            {"data": chat_deployments},
            provider=LlmProviderNames.AZURE,
            source_label="Azure",
            provider_id=sync_provider_id,
            db_session=db_session,
        )
        if chat_deployments
        else []
    )
    if sync_provider_id is not None and image_models:
        _sync_fetched_models(
            db_session=db_session,
            provider_id=sync_provider_id,
            models=[
                SyncModelEntry(
                    name=model.name,
                    base_model=model.base_model,
                    display_name=model.display_name,
                    supports_chat=False,
                    supports_image_generation=True,
                )
                for model in image_models
            ],
            source_label="Azure",
        )
    return chat_models + image_models


@admin_router.post("/truefoundry/available-models")
def get_truefoundry_available_models(
    request: OpenAICompatibleModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[OpenAICompatibleFinalModelResponse]:
    """Fetch the models a TrueFoundry token can reach. The listing is on the
    bare base, with no `/v1`."""
    api_key = _resolve_api_key(
        request.api_key, request.provider_id, request.api_base, db_session
    )
    api_base = request.api_base.strip().rstrip("/")
    response_json = _get_openai_compatible_models_response(
        url=f"{api_base}/models",
        source_name="TrueFoundry",
        api_key=api_key,
    )
    return _catalog_backed_chat_models(
        response_json,
        provider=LlmProviderNames.TRUEFOUNDRY,
        source_label="TrueFoundry",
        provider_id=request.provider_id,
        db_session=db_session,
    )


def _validate_requesty_api_base(api_base: str) -> None:
    """Only send a Requesty key to the Requesty routers over https."""
    parsed = urlparse(api_base)
    if parsed.scheme != "https" or parsed.hostname not in REQUESTY_ALLOWED_HOSTS:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Requesty API base must be an https URL on a Requesty router "
            "(for example https://router.requesty.ai/v1).",
        )


def _get_requesty_models(api_base: str, api_key: str | None) -> list[dict]:
    """Return managed policies first, then the full `vendor/model` catalog.

    The lists are fetched separately, so one failing request does not hide the
    other. The error is raised only when both fail.
    """
    models: list[dict] = []
    first_error: OnyxError | None = None
    for path, source_name in (
        ("/models/managed", "Requesty managed models"),
        ("/models", "Requesty"),
    ):
        try:
            response_json = _get_openai_compatible_models_response(
                url=f"{api_base}{path}",
                source_name=source_name,
                api_key=api_key,
            )
            if not isinstance(response_json, dict):
                raise OnyxError(
                    OnyxErrorCode.BAD_GATEWAY,
                    f"{source_name} returned an unexpected response",
                )
        except OnyxError as e:
            logger.warning(
                "Failed to fetch a Requesty model list",
                extra={"source": source_name},
            )
            first_error = first_error or e
            continue
        data = response_json.get("data")
        if isinstance(data, list):
            models.extend(data)

    if not models and first_error is not None:
        raise first_error
    return models


@admin_router.post("/requesty/available-models")
def get_requesty_available_models(
    request: RequestyModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[RequestyFinalModelResponse]:
    """Fetch chat models from Requesty. Both lists need no credentials; with a
    key, Requesty returns only the models the organization allows."""
    requested_base = (request.api_base or REQUESTY_DEFAULT_API_BASE).strip().rstrip("/")
    _validate_requesty_api_base(requested_base)
    api_base = (
        requested_base if requested_base.endswith("/v1") else f"{requested_base}/v1"
    )

    # On edit the form sends a masked key, so resolve the stored one.
    api_key = _resolve_api_key(
        request.api_key, request.provider_id, requested_base, db_session
    )

    models = _get_requesty_models(api_base=api_base, api_key=api_key)
    if not models:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No models found from Requesty",
        )

    results: list[RequestyFinalModelResponse] = []
    seen_ids: set[str] = set()
    for model in models:
        try:
            model_id = model.get("id", "")
            # Drop empty ids and ids with control characters, since ids are
            # rendered in the admin UI.
            if not model_id or not model_id.isprintable() or model_id in seen_ids:
                continue
            if model.get("api", "chat") != "chat":
                continue
            seen_ids.add(model_id)

            results.append(
                RequestyFinalModelResponse(
                    name=model_id,
                    display_name=model_id,
                    max_input_tokens=model.get("context_window") or None,
                    supports_image_input=bool(model.get("supports_vision")),
                    supports_reasoning=bool(model.get("supports_reasoning")),
                )
            )
        except Exception as e:
            logger.warning(
                "Failed to parse Requesty model entry",
                extra={"error": str(e), "item": str(model)[:1000]},
            )

    if not results:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No compatible models found from Requesty",
        )

    sorted_results = sorted(results, key=lambda m: m.name.lower())

    if request.provider_id is not None:
        _sync_fetched_models(
            db_session=db_session,
            provider_id=request.provider_id,
            models=[
                SyncModelEntry(
                    name=r.name,
                    display_name=r.display_name,
                    max_input_tokens=r.max_input_tokens,
                    supports_image_input=r.supports_image_input,
                    supports_reasoning=r.supports_reasoning,
                )
                for r in sorted_results
            ],
            source_label="Requesty",
        )

    return sorted_results


def _get_portkey_models_response(api_base: str, api_key: str | None = None) -> dict:
    """Fetch models from a Portkey gateway's /v1/models endpoint.

    Portkey exposes the same OpenAI-shaped /v1/models listing regardless of the
    selected inference surface (Chat Completions, Responses, or Messages), so the
    base may arrive as either `https://api.portkey.ai/v1` or `https://api.portkey.ai`.
    """
    cleaned_api_base = api_base.strip().rstrip("/")
    if cleaned_api_base.endswith("/v1"):
        url = f"{cleaned_api_base}/models"
    else:
        url = f"{cleaned_api_base}/v1/models"

    return _get_openai_compatible_models_response(
        url=url,
        source_name="Portkey",
        api_key=api_key,
    )


@admin_router.post("/portkey/available-models")
def get_portkey_available_models(
    request: PortkeyModelsRequest,
    _: User = Depends(require_permission(Permission.MANAGE_LLMS)),
    db_session: Session = Depends(get_session),
) -> list[PortkeyFinalModelResponse]:
    """Fetch available models from a Portkey gateway's /v1/models endpoint."""
    api_key = _resolve_api_key(
        request.api_key, request.provider_id, request.api_base, db_session
    )

    response_json = _get_portkey_models_response(
        api_base=request.api_base, api_key=api_key
    )

    models = response_json.get("data", [])
    if not isinstance(models, list) or len(models) == 0:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No models found from your Portkey gateway",
        )

    results: list[PortkeyFinalModelResponse] = []
    for model in models:
        try:
            model_id = model.get("id", "")
            model_name = model.get("name", model_id)

            if not model_id:
                continue

            # Skip non-chat models
            if is_non_chat_model(model_id):
                continue

            results.append(
                PortkeyFinalModelResponse(
                    name=model_id,
                    display_name=model_name,
                    max_input_tokens=model.get("context_length"),
                    supports_image_input=catalog_model_supports_image_input(
                        model_id, LlmProviderNames.PORTKEY
                    ),
                    # Reasoning support from the model catalog, with the
                    # substring heuristic covering models LiteLLM doesn't know
                    supports_reasoning=model_is_reasoning_model(
                        model_id, LlmProviderNames.PORTKEY
                    )
                    or is_reasoning_model(model_id, model_name),
                )
            )
        except Exception as e:
            logger.warning(
                "Failed to parse Portkey model entry",
                extra={"error": str(e), "item": str(model)[:1000]},
            )

    if not results:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No compatible models found from your Portkey gateway",
        )

    sorted_results = sorted(results, key=lambda m: m.name.lower())

    # Sync new models to DB if provider_id is specified
    if request.provider_id is not None:
        _sync_fetched_models(
            db_session=db_session,
            provider_id=request.provider_id,
            models=[
                SyncModelEntry(
                    name=r.name,
                    display_name=r.display_name,
                    max_input_tokens=r.max_input_tokens,
                    supports_image_input=r.supports_image_input,
                    supports_reasoning=r.supports_reasoning,
                )
                for r in sorted_results
            ],
            source_label="Portkey",
        )

    return sorted_results
