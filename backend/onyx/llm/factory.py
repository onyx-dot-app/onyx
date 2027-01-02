from collections.abc import Callable
from functools import lru_cache, partial

from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.configs.model_configs import GEN_AI_TEMPERATURE
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import LLMModelFlowType, ModelRole, Permission
from onyx.db.llm import (
    can_user_access_llm_provider,
    fetch_existing_llm_provider,
    fetch_first_llm_provider,
    fetch_model_configuration_by_id,
    fetch_role_model,
    fetch_user_group_ids,
    fixed_azure_chat_model_ids,
)
from onyx.db.model_configuration import (
    fetch_model_configuration_by_provider_id_and_name,
)
from onyx.db.models import LLMProvider as LLMProviderModel
from onyx.db.models import ModelConfiguration, Persona, SearchSettings, User
from onyx.db.search_settings import get_current_search_settings
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.api_surfaces import resolve_serving_provider
from onyx.llm.constants import VOICE_ONLY_PROVIDER_NAMES, LlmProviderNames
from onyx.llm.decisions.client import DEFAULT_DECISION_TIMEOUT_S, DecisionClient
from onyx.llm.decisions.factory import build_decision_client
from onyx.llm.decisions.models import DecisionUsage
from onyx.llm.interfaces import LLM, LlmRequestPolicy
from onyx.llm.model_catalog import wait_for_remote_refresh
from onyx.llm.models import ReasoningEffort, UserChatDefaults
from onyx.llm.multi_llm import LitellmLLM
from onyx.llm.override_models import LLMOverride
from onyx.llm.playground_models import is_offered_on_playground
from onyx.llm.token_budget import TOKEN_COUNT_CACHE_SIZE
from onyx.llm.utils import (
    get_max_input_tokens_from_llm_provider,
    model_supports_image_input,
)
from onyx.llm.well_known_providers.constants import (
    PROVIDERS_WITH_SPECIAL_API_KEY_HANDLING,
)
from onyx.llm.well_known_providers.llm_provider_options import get_recommendations
from onyx.natural_language_processing.utils import get_tokenizer
from onyx.server.manage.llm.models import LLMProviderView, ModelConfigurationView
from onyx.server.usage_limits import (
    check_llm_cost_limit_for_provider,
    is_onyx_managed_provider,
)
from onyx.utils.headers import build_llm_extra_headers
from onyx.utils.logger import setup_logger
from shared_configs.configs import IS_PLAYGROUND
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


def _build_provider_extra_headers(
    provider: str, custom_config: dict[str, str] | None
) -> dict[str, str]:
    if provider in PROVIDERS_WITH_SPECIAL_API_KEY_HANDLING and custom_config:
        raw = custom_config.get(PROVIDERS_WITH_SPECIAL_API_KEY_HANDLING[provider])
        api_key = raw.strip() if raw else None
        if not api_key:
            return {}
        return {
            "Authorization": (
                api_key
                if api_key.lower().startswith("bearer ")
                else f"Bearer {api_key}"
            )
        }

    elif provider == LlmProviderNames.OPENROUTER:
        return {
            "HTTP-Referer": "https://onyx.app",
            "X-Title": "Onyx",
        }

    return {}


def _get_model_configuration(
    llm_provider: LLMProviderView,
    model_name: str,
) -> ModelConfigurationView | None:
    for model_configuration in llm_provider.model_configurations:
        if model_configuration.name == model_name:
            return model_configuration
    return None


def _build_model_kwargs(
    provider: str,
    configured_max_input_tokens: int | None,
) -> dict[str, JsonValue]:
    model_kwargs: dict[str, JsonValue] = {}
    if (
        provider == LlmProviderNames.OLLAMA_CHAT
        and configured_max_input_tokens
        and configured_max_input_tokens > 0
    ):
        model_kwargs["num_ctx"] = configured_max_input_tokens
    return model_kwargs


def _resolve_provider_and_model(
    persona: Persona,
    provider_name_override: str | None,
    model_version_override: str | None,
    db_session: Session,
    model_configuration_override_id: int | None = None,
) -> tuple[LLMProviderModel, str, ModelConfiguration | None] | None:
    """Resolve the provider, model name and that model's saved configuration
    for get_llm_for_persona. The configuration is None when the provider has no
    saved row for the name.

    Returns None when the override provider doesn't exist or the persona's
    configured model config is missing; the caller falls back to the default.
    """
    # Provider display names are not unique, so an explicit model
    # configuration id beats name-based resolution. A stale id (deleted
    # configuration) falls back to the default LLM — never to a name lookup,
    # which could silently pick a different same-named provider.
    if model_configuration_override_id is not None:
        mc = fetch_model_configuration_by_id(
            db_session, model_configuration_override_id
        )
        if mc is not None and mc.llm_provider is not None:
            return mc.llm_provider, mc.name, mc
        logger.warning(
            "llm_override.model_configuration_id=%s not found; falling back to"
            " the default LLM.",
            model_configuration_override_id,
        )
        return None

    if provider_name_override:
        provider_model = fetch_existing_llm_provider(
            provider_name_override, db_session, include_model_configurations=False
        )
        if not provider_model:
            return None
        if model_version_override:
            model_name: str | None = model_version_override
        elif persona.default_model_configuration_id:
            mc = fetch_model_configuration_by_id(
                db_session, persona.default_model_configuration_id
            )
            model_name = mc.name if mc else None
        else:
            model_name = None
    else:
        model_config = fetch_model_configuration_by_id(
            db_session, persona.default_model_configuration_id
        )
        if model_config is None:
            logger.warning(
                "Persona %s has default_model_configuration_id=%s but config not found."
                " Falling back to default.",
                persona.id,
                persona.default_model_configuration_id,
            )
            return None
        provider_model = model_config.llm_provider
        if not model_version_override:
            return provider_model, model_config.name, model_config
        model_name = model_version_override

    if not provider_model or not model_name:
        return None
    return (
        provider_model,
        model_name,
        fetch_model_configuration_by_provider_id_and_name(
            db_session, provider_model.id, model_name
        ),
    )


def _chat_provider_view(
    db_session: Session, provider: LLMProviderModel, model: ModelConfiguration | None
) -> LLMProviderView:
    # Saved chat overrides and defaults can outlive the picker's model list.
    fixed = fixed_azure_chat_model_ids(db_session, [provider])
    if provider.id in fixed and (model is None or model.id != fixed[provider.id]):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "The selected model is unavailable on this Azure deployment. Choose another chat model.",
        )
    return LLMProviderView.from_model(
        provider, model_configurations=[model] if model else []
    )


def get_llm_for_persona(
    persona: Persona | None,
    user: User,
    user_defaults: UserChatDefaults | None,
    llm_override: LLMOverride | None = None,
    additional_headers: dict[str, str] | None = None,
    policy_fn: Callable[[str], LlmRequestPolicy] | None = None,
) -> LLM:
    """Get the appropriate LLM for a persona, with the following priority:
    1. LLM override (model configuration id, else provider + model version)
    2. Persona's model configuration override
    3. Default LLM

    `user_defaults` are the user's own chat defaults
    (`UserPreferences.chat_defaults`); None applies none.
    """
    if persona is None:
        logger.warning("No persona provided, using default LLM")
        return get_default_llm(policy_fn=policy_fn, user_defaults=user_defaults)

    mc_id_override = llm_override.model_configuration_id if llm_override else None
    provider_name_override = llm_override.model_provider if llm_override else None
    model_version_override = llm_override.model_version if llm_override else None
    temperature_override = llm_override.temperature if llm_override else None

    if (
        mc_id_override is None
        and not provider_name_override
        and not persona.default_model_configuration_id
    ):
        return get_default_llm(
            temperature=temperature_override,
            additional_headers=additional_headers,
            policy_fn=policy_fn,
            user_defaults=user_defaults,
        )

    with get_session_with_current_tenant() as db_session:
        resolved = _resolve_provider_and_model(
            persona,
            provider_name_override,
            model_version_override,
            db_session,
            model_configuration_override_id=mc_id_override,
        )
        if resolved is None:
            return get_default_llm(
                temperature=temperature_override,
                additional_headers=additional_headers,
                policy_fn=policy_fn,
                user_defaults=user_defaults,
            )
        provider_model, model, model_config = resolved

        user_group_ids = fetch_user_group_ids(db_session, user)

        if not can_user_access_llm_provider(
            provider_model,
            user_group_ids,
            persona,
            # must match db/llm.py's gate; a mismatch silently swaps in the default model
            has_global_permission(user, Permission.MANAGE_LLMS),
        ):
            logger.warning(
                "User %s with persona %s cannot access provider %s. Falling back to default provider.",
                user.id,
                persona.id,
                provider_model.name,
            )
            return get_default_llm(
                temperature=temperature_override,
                additional_headers=additional_headers,
                policy_fn=policy_fn,
                user_defaults=user_defaults,
            )

        # Checked after access so a caller without access learns nothing about
        # the provider's models. A name with no saved configuration runs outside
        # visibility, price overrides and usage attribution.
        if model_version_override and model_config is None:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"Model '{model}' is not configured on this provider.",
            )

        llm_provider = _chat_provider_view(db_session, provider_model, model_config)

    return llm_from_provider(
        model_name=model,
        llm_provider=llm_provider,
        temperature=temperature_override,
        additional_headers=additional_headers,
        policy_fn=policy_fn,
        user_defaults=user_defaults,
    )


def get_default_llm_with_vision(
    temperature: float | None = None,
    additional_headers: dict[str, str] | None = None,
) -> LLM | None:
    """The designated default vision model, or None.

    There is deliberately no fallback. With no default set, image captioning
    is off: picking an arbitrary image-capable model would spend money on a
    model nobody chose.
    """
    with get_session_with_current_tenant() as db_session:
        default_model = fetch_role_model(db_session, ModelRole.IMAGE_PROCESSING)
        if default_model is None:
            logger.warning(
                "No default vision model is set — image summarization will be "
                "disabled. Pick a captioning model under Index Settings."
            )
            return None

        if not model_supports_image_input(
            default_model.name,
            default_model.llm_provider.provider,
            default_model.llm_provider.deployment_name,
            default_model.base_model,
            default_model.id,
        ):
            logger.warning(
                "Default vision model %s (provider=%s) does not support image "
                "input — image summarization will be disabled",
                default_model.name,
                default_model.llm_provider.provider,
            )
            return None

        logger.info(
            "Using default vision model: %s (provider=%s)",
            default_model.name,
            default_model.llm_provider.provider,
        )
        return llm_from_provider(
            model_name=default_model.name,
            llm_provider=LLMProviderView.from_model(
                default_model.llm_provider, model_configurations=[default_model]
            ),
            temperature=temperature,
            additional_headers=additional_headers,
        )


def _refuse_models_the_playground_does_not_offer(
    llm_provider: LLMProviderView, model_name: str
) -> None:
    """On the playground, refuse a model on Onyx's keys that its price rule
    does not offer. Disabled models are not shown, but a request can still name
    one directly."""
    if not IS_PLAYGROUND or not is_onyx_managed_provider(
        llm_provider.provider, llm_provider.api_key, llm_provider.custom_config
    ):
        return
    if not is_offered_on_playground(
        llm_provider.provider, model_name, get_recommendations()
    ):
        raise OnyxError(
            OnyxErrorCode.PLAYGROUND_RESTRICTED,
            "This model is not available on the playground.",
        )


def llm_from_provider(
    model_name: str,
    llm_provider: LLMProviderView,
    temperature: float | None = None,
    additional_headers: dict[str, str] | None = None,
    policy_fn: Callable[[str], LlmRequestPolicy] | None = None,
    user_defaults: UserChatDefaults | None = None,
) -> LitellmLLM:
    model_configuration = _get_model_configuration(
        llm_provider=llm_provider, model_name=model_name
    )
    if model_configuration is not None and not model_configuration.supports_chat:
        raise ValueError("This model does not support chat requests")
    _refuse_models_the_playground_does_not_offer(llm_provider, model_name)
    configured_max_input_tokens = (
        model_configuration.max_input_tokens if model_configuration else None
    )
    model_kwargs = _build_model_kwargs(
        provider=llm_provider.provider,
        configured_max_input_tokens=configured_max_input_tokens,
    )
    max_input_tokens = (
        configured_max_input_tokens
        or get_max_input_tokens_from_llm_provider(
            llm_provider=llm_provider, model_name=model_name
        )
    )
    # Session override wins, else the admin's model default, else the user's
    # own default, else GEN_AI_TEMPERATURE.
    if temperature is None and model_configuration:
        temperature = model_configuration.temperature_default
    if temperature is None and user_defaults:
        temperature = user_defaults.temperature_default
    return get_llm(
        provider=llm_provider.provider,
        model=model_name,
        deployment_name=llm_provider.deployment_name,
        api_key=llm_provider.api_key,
        api_base=llm_provider.api_base,
        api_version=llm_provider.api_version,
        custom_config=llm_provider.custom_config,
        temperature=temperature,
        additional_headers=additional_headers,
        max_input_tokens=max_input_tokens,
        model_kwargs=model_kwargs,
        policy_fn=policy_fn,
        supports_images=(
            True
            if model_configuration and model_configuration.supports_image_input
            else None
        ),
        reasoning_effort_default=(
            model_configuration.reasoning_effort_default
            if model_configuration
            else None
        ),
        reasoning_effort_user_default=(
            user_defaults.reasoning_effort_default if user_defaults else None
        ),
        reasoning_effort_max=(
            model_configuration.reasoning_effort_max if model_configuration else None
        ),
        supports_reasoning=(
            model_configuration.supports_reasoning if model_configuration else False
        ),
        is_router=model_configuration.is_router if model_configuration else False,
        model_configuration_id=(
            model_configuration.id if model_configuration else None
        ),
        base_model=model_configuration.base_model if model_configuration else None,
    )


def get_llm_for_contextual_rag(model_configuration_id: int) -> LLM:
    """Indexing trims a document to the context limit of this model and stores
    the summaries that the model writes. So this waits for a refresh of an old
    catalog copy, with no session of its own open: the fallback limit of a new
    model would cut a long document."""

    def fetch_model(db_session: Session) -> ModelConfiguration:
        mc = fetch_model_configuration_by_id(db_session, model_configuration_id)
        if not mc:
            raise ValueError(
                f"model_configuration id={model_configuration_id} not found"
            )
        return mc

    with get_session_with_current_tenant() as db_session:
        mc = fetch_model(db_session)
        serving_provider = resolve_serving_provider(
            mc.llm_provider.provider,
            mc.name,
            mc.llm_provider.deployment_name,
            mc.base_model,
        )
    wait_for_remote_refresh([serving_provider])

    with get_session_with_current_tenant() as db_session:
        mc = fetch_model(db_session)
        return llm_from_provider(
            model_name=mc.name,
            llm_provider=LLMProviderView.from_model(
                mc.llm_provider, model_configurations=[mc]
            ),
        )


def get_contextual_rag_llm_for_search_settings(
    search_settings: SearchSettings,
) -> LLM | None:
    """Resolve the contextual-RAG LLM for the given search settings: the explicit
    model configuration if set, else the current index's, which it keeps while
    the feature is off (ENABLE_CONTEXTUAL_RAG can still turn it on); None when
    neither exists."""
    mc_id = search_settings.contextual_rag_model_configuration_id
    if mc_id is None:
        with get_session_with_current_tenant() as db_session:
            current = get_current_search_settings(db_session)
            mc_id = current.contextual_rag_model_configuration_id
    return get_llm_for_contextual_rag(mc_id) if mc_id is not None else None


def get_default_llm(
    temperature: float | None = None,
    additional_headers: dict[str, str] | None = None,
    policy_fn: Callable[[str], LlmRequestPolicy] | None = None,
    user_defaults: UserChatDefaults | None = None,
) -> LLM:
    with get_session_with_current_tenant() as db_session:
        model = fetch_role_model(db_session, ModelRole.CHAT)

        if not model:
            raise ValueError("No default LLM model found")

        return llm_from_provider(
            model_name=model.name,
            llm_provider=_chat_provider_view(db_session, model.llm_provider, model),
            temperature=temperature,
            additional_headers=additional_headers,
            policy_fn=policy_fn,
            user_defaults=user_defaults,
        )


def _provider_view_within_cost_limit(
    db_session: Session,
    llm_provider: LLMProviderModel,
    model_configurations: list[ModelConfiguration] | None = None,
) -> LLMProviderView:
    """The provider as a view an LLM can be built from. Raises when the tenant
    is over its LLM cost limit on this provider's key."""
    provider_view = LLMProviderView.from_model(
        llm_provider, model_configurations=model_configurations
    )
    check_llm_cost_limit_for_provider(
        db_session=db_session,
        tenant_id=get_current_tenant_id(),
        llm_provider_api_key=provider_view.api_key,
        provider=provider_view.provider,
        custom_config=provider_view.custom_config,
    )
    return provider_view


def get_default_utility_llm(
    role: ModelRole,
    additional_headers: dict[str, str] | None = None,
    policy_fn: Callable[[str], LlmRequestPolicy] | None = None,
) -> LLM | None:
    return _role_llm(role, additional_headers, policy_fn, chat_only=False)


def _role_llm(
    role: ModelRole,
    additional_headers: dict[str, str] | None,
    policy_fn: Callable[[str], LlmRequestPolicy] | None,
    *,
    chat_only: bool,
) -> LLM | None:
    """The role's model as an LLM; None when the role is unset, or, with
    `chat_only`, held by a decision-only model."""
    with get_session_with_current_tenant() as db_session:
        model = fetch_role_model(db_session, role)
        if model is None or (chat_only and _is_decision_only(model)):
            return None
        provider = _provider_view_within_cost_limit(
            db_session, model.llm_provider, model_configurations=[model]
        )
        model_name = model.name

    return llm_from_provider(
        model_name=model_name,
        llm_provider=provider,
        additional_headers=additional_headers,
        policy_fn=policy_fn,
    )


def get_llm_for_provider(provider: str, model_name: str) -> LLM | None:
    """An LLM on the tenant's setup of this provider (e.g. "openai"), with a
    model the caller fixes in code instead of the admin's flow settings."""
    with get_session_with_current_tenant() as db_session:
        llm_provider = fetch_first_llm_provider(db_session, provider)
        if llm_provider is None:
            return None
        provider_view = _provider_view_within_cost_limit(db_session, llm_provider)
    return llm_from_provider(model_name=model_name, llm_provider=provider_view)


def _is_decision_only(model: ModelConfiguration) -> bool:
    """A model that makes decisions and cannot chat."""
    flows = set(model.llm_model_flow_types)
    return LLMModelFlowType.DECISION in flows and LLMModelFlowType.CHAT not in flows


def get_search_selection_llm(
    *,
    fallback: LLM,
    additional_headers: dict[str, str] | None = None,
    policy_fn: Callable[[str], LlmRequestPolicy] | None = None,
) -> LLM:
    """The Search Selection model as an LLM, or `fallback` when none is set or
    it is a decision-only model, which `get_search_selection_decision_client`
    serves instead."""
    return (
        _role_llm(
            ModelRole.SEARCH_SELECTION,
            additional_headers,
            policy_fn,
            chat_only=True,
        )
        or fallback
    )


def get_search_selection_decision_client(
    additional_headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_DECISION_TIMEOUT_S,
) -> DecisionClient | None:
    """A decision client for the Search Selection model when it is a
    decision-only model; None when it is unset or can chat."""
    return get_role_decision_client(
        ModelRole.SEARCH_SELECTION, additional_headers, timeout, decision_only=True
    )


def get_auto_approval_client(
    additional_headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_DECISION_TIMEOUT_S,
) -> DecisionClient | None:
    """A decision client for the Auto Approve Model; None when it is unset.
    A model that can also chat, such as an OpenAI chat model with the decision
    capability, decides through the same client."""
    return get_role_decision_client(
        ModelRole.AUTO_APPROVAL, additional_headers, timeout, decision_only=False
    )


def get_role_decision_client(
    role: ModelRole,
    additional_headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_DECISION_TIMEOUT_S,
    *,
    decision_only: bool,
) -> DecisionClient | None:
    """A decision client for the role's model; None when the role is unset or
    its model has no decision capability. With `decision_only`, also None
    when the model can chat, which then serves the role as an LLM."""
    with get_session_with_current_tenant() as db_session:
        model = fetch_role_model(db_session, role)
        if model is None or not (
            _is_decision_only(model)
            if decision_only
            else LLMModelFlowType.DECISION in set(model.llm_model_flow_types)
        ):
            return None
        provider = model.llm_provider
        api_key = (
            provider.api_key.get_value(apply_mask=False) if provider.api_key else ""
        )
        api_secret = (
            provider.api_secret.get_value(apply_mask=False)
            if provider.api_secret
            else None
        )
        check_llm_cost_limit_for_provider(
            db_session=db_session,
            tenant_id=get_current_tenant_id(),
            llm_provider_api_key=api_key,
            provider=provider.provider,
            custom_config=provider.custom_config,
        )
        return build_decision_client(
            provider=provider.provider,
            model=model.name,
            api_key=api_key,
            api_secret=api_secret,
            api_base=provider.api_base,
            extra_headers={
                **build_llm_extra_headers(additional_headers),
                **_build_provider_extra_headers(
                    provider.provider, provider.custom_config
                ),
            },
            model_configuration_id=model.id,
            timeout=timeout,
            on_usage=partial(
                _track_managed_decision_cost,
                provider.provider,
                api_key,
                provider.custom_config,
                model.name,
                model.id,
            ),
        )


def _track_managed_decision_cost(
    provider: str,
    api_key: str,
    custom_config: dict[str, str] | None,
    model: str,
    model_configuration_id: int | None,
    usage: DecisionUsage,
    served_model: str,
) -> None:
    """Charge a decision call on an Onyx-managed key, as LLM calls are."""
    # Imported here to avoid circular imports, as LitellmLLM does.
    from onyx.server.usage_limits import record_managed_llm_cost

    record_managed_llm_cost(
        key_provider=provider,
        api_key=api_key,
        custom_config=custom_config,
        cost_provider=provider,
        model=model,
        served_model=served_model,
        model_configuration_id=model_configuration_id,
        prompt_tokens=usage.input_tokens,
        completion_tokens=usage.output_tokens,
    )


def get_llm(
    provider: str,
    model: str,
    max_input_tokens: int,
    deployment_name: str | None,
    api_key: str | None = None,
    api_base: str | None = None,
    api_version: str | None = None,
    custom_config: dict[str, str] | None = None,
    temperature: float | None = None,
    additional_headers: dict[str, str] | None = None,
    model_kwargs: dict[str, JsonValue] | None = None,
    policy_fn: Callable[[str], LlmRequestPolicy] | None = None,
    reasoning_effort_default: ReasoningEffort | None = None,
    reasoning_effort_user_default: ReasoningEffort | None = None,
    reasoning_effort_max: ReasoningEffort | None = None,
    supports_reasoning: bool = False,
    supports_images: bool | None = None,
    is_router: bool = False,
    model_configuration_id: int | None = None,
    base_model: str | None = None,
) -> LitellmLLM:
    # Every provider-keyed decision below and in LitellmLLM (request policy,
    # LiteLLM route, prompt caching, custom_config kwargs) follows the provider
    # that serves the call, which can differ from the row's provider.
    serving_provider = resolve_serving_provider(
        provider, model, deployment_name, base_model
    )
    if serving_provider != provider and provider == LlmProviderNames.AZURE:
        # Foundry serves the Anthropic Messages API under the resource's
        # /anthropic path; LiteLLM appends /v1/messages and sends the key as
        # x-api-key. Azure's api-version does not apply there. Without a
        # base, LiteLLM would send the Azure key to api.anthropic.com; without
        # a key, it would send the server's own Anthropic key, if any.
        if not api_base:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "An Azure Claude deployment needs the resource endpoint.",
            )
        if not api_key:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "An Azure Claude deployment needs an API key.",
            )
        api_base = f"{api_base.rstrip('/')}/anthropic"
        api_version = None
    provider = serving_provider
    if provider == LlmProviderNames.TYPESAFE:
        raise ValueError("TypeSafe AI does not support chat generation")
    if provider in VOICE_ONLY_PROVIDER_NAMES:
        raise ValueError(f"{provider} does not support chat generation")
    if temperature is None:
        temperature = GEN_AI_TEMPERATURE

    extra_headers = build_llm_extra_headers(additional_headers)

    # Some providers (e.g. LM Studio) carry an optional Bearer token in
    # custom_config that must be turned into an Authorization header.
    provider_extra_headers = _build_provider_extra_headers(provider, custom_config)
    if provider_extra_headers:
        extra_headers.update(provider_extra_headers)

    # Resolved here, not at the call site: the caller hands policy as a
    # provider-keyed function because it cannot know which provider serves.
    # Last on purpose: policy headers (e.g. incognito retention suppression)
    # must win over request, deployment-env, and provider header sources.
    policy = policy_fn(provider) if policy_fn else LlmRequestPolicy()
    extra_headers.update(policy.headers)

    merged_model_kwargs = {**(model_kwargs or {}), **policy.model_kwargs}

    return LitellmLLM(
        model_provider=provider,
        model_name=model,
        deployment_name=deployment_name,
        api_key=api_key,
        api_base=api_base,
        api_version=api_version,
        temperature=temperature,
        custom_config=custom_config,
        extra_headers=extra_headers,
        model_kwargs=merged_model_kwargs,
        max_input_tokens=max_input_tokens,
        reasoning_effort_default=reasoning_effort_default,
        reasoning_effort_user_default=reasoning_effort_user_default,
        reasoning_effort_max=reasoning_effort_max,
        supports_reasoning=supports_reasoning,
        supports_images=supports_images,
        is_router=is_router,
        model_configuration_id=model_configuration_id,
        base_model=base_model,
    )


def get_llm_tokenizer_encode_func(llm: LLM) -> Callable[[str], list[int]]:
    """Get the tokenizer encode function for an LLM.

    Args:
        llm: The LLM instance to get the tokenizer for

    Returns:
        A callable that encodes a string into a list of token IDs
    """
    llm_provider = llm.config.model_provider
    llm_model_name = llm.config.model_name

    llm_tokenizer = get_tokenizer(
        model_name=llm_model_name,
        provider_type=llm_provider,
    )
    return llm_tokenizer.encode


def get_llm_token_counter(llm: LLM) -> Callable[[str], int]:
    tokenizer_encode_func: Callable[[str], list[int]] | None = None

    # Keep prompt content local to this counter, never in a process-wide cache.
    @lru_cache(maxsize=TOKEN_COUNT_CACHE_SIZE)
    def count(text: str) -> int:
        nonlocal tokenizer_encode_func
        if tokenizer_encode_func is None:
            tokenizer_encode_func = get_llm_tokenizer_encode_func(llm)
        return len(tokenizer_encode_func(text))

    return count
