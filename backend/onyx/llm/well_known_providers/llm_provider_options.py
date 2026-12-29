import json
import pathlib
from collections.abc import Callable
from functools import lru_cache

from onyx.llm.api_surfaces import resolve_api_surface
from onyx.llm.constants import (
    PROVIDER_DISPLAY_NAMES,
    WELL_KNOWN_PROVIDER_NAMES,
    LlmProviderNames,
)
from onyx.llm.model_capabilities import (
    get_max_input_tokens,
    supported_reasoning_efforts,
)
from onyx.llm.model_catalog import (
    catalog_display_name,
    iter_models,
    model_supports_chat,
    model_supports_decisions,
    start_remote_refresh,
    voice_catalog_model,
    voice_models_for_provider,
    wait_for_remote_refresh,
)
from onyx.llm.utils import model_supports_image_input
from onyx.llm.well_known_providers.auto_update_models import LLMRecommendations
from onyx.llm.well_known_providers.auto_update_service import (
    fetch_llm_recommendations_from_github,
)
from onyx.llm.well_known_providers.constants import (
    ANTHROPIC_PROVIDER_NAME,
    AZURE_PROVIDER_NAME,
    BEDROCK_PROVIDER_NAME,
    BIFROST_PROVIDER_NAME,
    LITELLM_PROXY_PROVIDER_NAME,
    LM_STUDIO_PROVIDER_NAME,
    NEBIUS_TOKENFACTORY_PROVIDER_NAME,
    OLLAMA_PROVIDER_NAME,
    OPENAI_COMPATIBLE_PROVIDER_NAME,
    OPENAI_PROVIDER_NAME,
    OPENROUTER_PROVIDER_NAME,
    PORTKEY_PROVIDER_NAME,
    TRUEFOUNDRY_PROVIDER_NAME,
    VERCEL_AI_GATEWAY_PROVIDER_NAME,
    VERTEXAI_PROVIDER_NAME,
)
from onyx.llm.well_known_providers.models import WellKnownLLMProviderDescriptor
from onyx.server.manage.llm.models import ModelConfigurationView
from onyx.utils.background_refresh import RemoteCopy
from onyx.utils.logger import setup_logger

logger = setup_logger()

_RECOMMENDATIONS_CACHE_TTL_SECONDS = 300


def _get_provider_to_models_map() -> dict[str, list[str]]:
    """Lazy-load provider model mappings.

    Dynamic providers (Bedrock, Ollama, OpenRouter) return empty lists here
    because their models are fetched directly from the source API, which is
    more up-to-date than a static catalog.
    """
    return {
        LlmProviderNames.TYPESAFE: iter_models(LlmProviderNames.TYPESAFE),
        LlmProviderNames.ZOOM_AI: iter_models(LlmProviderNames.ZOOM_AI),
        OPENAI_PROVIDER_NAME: get_openai_model_names(),
        BEDROCK_PROVIDER_NAME: [],  # Dynamic - fetched from AWS API
        ANTHROPIC_PROVIDER_NAME: get_anthropic_model_names(),
        VERTEXAI_PROVIDER_NAME: get_vertexai_model_names(),
        OLLAMA_PROVIDER_NAME: [],  # Dynamic - fetched from Ollama API
        LM_STUDIO_PROVIDER_NAME: [],  # Dynamic - fetched from LM Studio API
        OPENROUTER_PROVIDER_NAME: [],  # Dynamic - fetched from OpenRouter API
        LITELLM_PROXY_PROVIDER_NAME: [],  # Dynamic - fetched from LiteLLM proxy API
        BIFROST_PROVIDER_NAME: [],  # Dynamic - fetched from Bifrost API
        OPENAI_COMPATIBLE_PROVIDER_NAME: [],  # Dynamic - fetched from OpenAI-compatible API
        NEBIUS_TOKENFACTORY_PROVIDER_NAME: [],  # Dynamic - fetched from /v1/models
        PORTKEY_PROVIDER_NAME: [],  # Dynamic - fetched from the Portkey gateway
        VERCEL_AI_GATEWAY_PROVIDER_NAME: [],  # Dynamic - fetched from the public catalog
        TRUEFOUNDRY_PROVIDER_NAME: [],  # Dynamic - fetched from the gateway's /models
    }


@lru_cache(maxsize=1)
def _load_bundled_recommendations() -> LLMRecommendations:
    json_path = pathlib.Path(__file__).parent / "recommended-models.json"
    with open(json_path, "r") as f:
        json_config = json.load(f)
    return LLMRecommendations.model_validate(json_config)


_remote_recommendations: RemoteCopy[LLMRecommendations] = RemoteCopy(
    name="recommended models",
    fetch=lambda: fetch_llm_recommendations_from_github(),
    cache_duration=_RECOMMENDATIONS_CACHE_TTL_SECONDS,
)


def get_recommendations() -> LLMRecommendations:
    """The last copy from GitHub, else the bundled file. Never waits for
    GitHub: chats and page loads call this with a database connection."""
    return _remote_recommendations.get() or _load_bundled_recommendations()


def get_current_recommendations() -> LLMRecommendations:
    """Like ``get_recommendations``, but an old copy is refreshed first. For
    callers that save the result: this waits for GitHub."""
    return _remote_recommendations.get_current() or get_recommendations()


def start_remote_model_data_refresh() -> None:
    """Fetch the GitHub files when a process starts, before a request needs
    them. Until they arrive, a model newer than the release has no price and
    gets the fallback context limit."""
    get_recommendations()
    start_remote_refresh(WELL_KNOWN_PROVIDER_NAMES)


def wait_for_remote_model_data() -> None:
    """For a job that saves models for a tenant. The fetches run at the same
    time, so this takes FETCH_TIMEOUT_S at most when GitHub does not answer."""
    start_remote_model_data_refresh()
    get_current_recommendations()
    for provider in WELL_KNOWN_PROVIDER_NAMES:
        wait_for_remote_refresh(provider)


def get_openai_model_names(chat_models: list[str] | None = None) -> list[str]:
    """Get OpenAI model names from the vendored model catalog."""
    import re

    from onyx.llm import model_catalog

    # TODO: remove these lists once we have a comprehensive model configuration page
    # The ideal flow should be: fetch all available models --> filter by type
    # --> allow user to modify filters and select models based on current context
    # NOTE: deprecated-but-still-served models (e.g. gpt-4o) are intentionally
    # kept. The catalog leaves out the models that OpenAI has shut down.
    excluded_terms = {
        "embed",
        "audio",
        "tts",
        "whisper",
        "dall-e",
        "image",
        "moderation",
        "sora",
        "container",
    }

    # NOTE: We are explicitly excluding all "timestamped" models
    # because they are mostly just noise in the admin configuration panel
    # e.g. gpt-6-sol-2025-07-16, gpt-5.4-2026-03-05, etc.
    date_pattern = re.compile(r"-\d{4}")

    def is_valid_model(model: str) -> bool:
        model_lower = model.lower()
        return not any(
            ex in model_lower for ex in excluded_terms
        ) and not date_pattern.search(model)

    return sorted(
        (
            model
            for model in (
                chat_models
                if chat_models is not None
                else model_catalog.iter_models(LlmProviderNames.OPENAI, mode="chat")
            )
            if is_valid_model(model)
        ),
        reverse=True,
    )


def get_anthropic_model_names(chat_models: list[str] | None = None) -> list[str]:
    """Get Anthropic model names from the vendored model catalog."""
    from onyx.llm import model_catalog

    return sorted(
        chat_models
        if chat_models is not None
        else model_catalog.iter_models(LlmProviderNames.ANTHROPIC, mode="chat"),
        reverse=True,
    )


def get_vertexai_model_names(chat_models: list[str] | None = None) -> list[str]:
    """Get Vertex AI model names from the vendored model catalog (the
    vertex_ai section already merges google-vertex and
    google-vertex-anthropic models)."""
    from onyx.llm import model_catalog

    vertex_models = set(
        chat_models
        if chat_models is not None
        else model_catalog.iter_models(LlmProviderNames.VERTEX_AI, mode="chat")
    )

    return sorted(
        [
            model
            for model in vertex_models
            if "embed" not in model.lower()
            and "image" not in model.lower()
            and "video" not in model.lower()
            and "code" not in model.lower()
            and "veo" not in model.lower()  # video generation
            and "live" not in model.lower()  # live/streaming models
            and "tts" not in model.lower()  # text-to-speech
            and "native-audio" not in model.lower()  # audio models
            and "/" not in model  # filter out prefixed models like openai/gpt-oss
            and "search_api" not in model.lower()  # not a model
            and "-maas" not in model.lower()  # marketplace models
        ],
        reverse=True,
    )


def starter_display_name(
    provider_name: str,
    model_name: str,
    llm_recommendations: LLMRecommendations | None = None,
) -> str | None:
    """The name a model starts with when it is first saved: a curated name
    (the recommendations, the voice catalog, the model catalog, then the
    enrichment map), else one built from the id. None when that is the id
    itself, since a model with no name shows its id."""
    from onyx.llm.model_name_parser import parse_litellm_model_name

    recommended = next(
        (
            model.display_name
            for model in (
                llm_recommendations or get_recommendations()
            ).get_visible_models(provider_name)
            if model.name == model_name and model.display_name
        ),
        None,
    )
    voice_model = voice_catalog_model(provider_name, model_name)
    name = (
        recommended
        or (voice_model.display_name if voice_model else None)
        or catalog_display_name(provider_name, model_name)
    )
    if name is None:
        key = (
            model_name
            if model_name.startswith(f"{provider_name}/")
            else f"{provider_name}/{model_name}"
        )
        parsed = parse_litellm_model_name(key)
        # A Bedrock cross-region model keeps its region in the name.
        name = (
            f"{parsed.display_name} ({parsed.region})"
            if parsed.region
            else parsed.display_name
        )
    return name if name and name != model_name else None


def model_configurations_for_provider(
    provider_name: str, llm_recommendations: LLMRecommendations
) -> list[ModelConfigurationView]:
    recommended_visible_models = llm_recommendations.get_visible_models(provider_name)
    recommended_visible_models_names = [m.name for m in recommended_visible_models]
    default_model = llm_recommendations.get_default_model(provider_name)
    default_model_name = default_model.name if default_model else None

    model_names: list[str] = []
    seen_model_names: set[str] = set()
    for model_name in (
        fetch_models_for_provider(provider_name) + recommended_visible_models_names
    ):
        if model_name in seen_model_names:
            continue
        seen_model_names.add(model_name)
        model_names.append(model_name)

    # Vertex model list can be large and mixed-vendor; alphabetical ordering
    # makes model discovery easier in admin selection UIs.
    if provider_name == VERTEXAI_PROVIDER_NAME:
        model_names = sorted(model_names, key=str.lower)

    def known_model(model_name: str) -> ModelConfigurationView:
        supports_chat = model_supports_chat(provider_name, model_name)
        supports_decisions = model_supports_decisions(provider_name, model_name)
        # A catalog model has no saved row: no name yet, only its starter.
        return ModelConfigurationView(
            name=model_name,
            is_enabled=model_name in recommended_visible_models_names,
            is_recommended_default=model_name == default_model_name,
            max_input_tokens=get_max_input_tokens(model_name, provider_name),
            supports_image_input=model_supports_image_input(model_name, provider_name),
            supports_chat=supports_chat,
            supports_decisions=supports_decisions,
            # No provider row exists yet, so the surface is the provider default.
            supported_reasoning_efforts=supported_reasoning_efforts(
                provider_name,
                [model_name],
                resolve_api_surface(provider_name, None),
            ),
            starter_display_name=starter_display_name(
                provider_name, model_name, llm_recommendations
            ),
        )

    return [
        known_model(model_name)
        for model_name in model_names
        if voice_catalog_model(provider_name, model_name) is None
    ] + [
        ModelConfigurationView(
            name=voice_model.name,
            is_enabled=voice_model.recommended,
            max_input_tokens=None,
            supports_image_input=False,
            supports_chat=False,
            supports_stt=voice_model.direction == "stt",
            supports_tts=voice_model.direction == "tts",
            starter_display_name=voice_model.display_name,
        )
        for voice_model in voice_models_for_provider(provider_name)
    ]


def fetch_available_well_known_llms() -> list[WellKnownLLMProviderDescriptor]:
    llm_recommendations = get_recommendations()

    well_known_llms = []
    for provider_name in WELL_KNOWN_PROVIDER_NAMES:
        model_configurations = model_configurations_for_provider(
            provider_name, llm_recommendations
        )
        well_known_llms.append(
            WellKnownLLMProviderDescriptor(
                name=provider_name,
                known_models=model_configurations,
                recommended_default_model=llm_recommendations.get_default_model(
                    provider_name
                ),
            )
        )
    return well_known_llms


def fetch_models_for_provider(provider_name: str) -> list[str]:
    return _get_provider_to_models_map().get(provider_name, [])


def fetch_latest_models_for_provider(provider_name: str) -> list[str] | None:
    """The provider's model list from the latest catalog on main, for
    auto-update. None when the provider has no catalog or it can't be read."""
    from onyx.llm import model_catalog

    getters: dict[str, Callable[[list[str] | None], list[str]]] = {
        OPENAI_PROVIDER_NAME: get_openai_model_names,
        ANTHROPIC_PROVIDER_NAME: get_anthropic_model_names,
        VERTEXAI_PROVIDER_NAME: get_vertexai_model_names,
    }
    getter = getters.get(provider_name)
    if getter is None:
        return None
    chat_models = model_catalog.iter_latest_models(provider_name, mode="chat")
    if chat_models is None:
        return None
    return getter(chat_models)


def fetch_model_names_for_provider_as_set(provider_name: str) -> set[str] | None:
    model_names = fetch_models_for_provider(provider_name)
    return set(model_names) if model_names else None


def fetch_visible_model_names_for_provider_as_set(
    provider_name: str,
) -> set[str] | None:
    """Get visible model names for a provider.

    Note: Since we no longer maintain separate visible model lists,
    this returns all models (same as fetch_model_names_for_provider_as_set).
    Kept for backwards compatibility with alembic migrations.
    """
    return fetch_model_names_for_provider_as_set(provider_name)


def get_provider_display_name(provider_name: str) -> str:
    """Get human-friendly display name for an Onyx-supported provider.

    First checks Onyx-specific display names, then falls back to
    PROVIDER_DISPLAY_NAMES from constants.
    """
    _ONYX_PROVIDER_DISPLAY_NAMES: dict[str, str] = {
        OPENAI_PROVIDER_NAME: "ChatGPT (OpenAI)",
        OLLAMA_PROVIDER_NAME: "Ollama",
        LM_STUDIO_PROVIDER_NAME: "LM Studio",
        ANTHROPIC_PROVIDER_NAME: "Claude (Anthropic)",
        AZURE_PROVIDER_NAME: "Azure",
        BEDROCK_PROVIDER_NAME: "Amazon Bedrock",
        VERTEXAI_PROVIDER_NAME: "Google Vertex AI",
        OPENROUTER_PROVIDER_NAME: "OpenRouter",
        LITELLM_PROXY_PROVIDER_NAME: "LiteLLM Proxy",
        OPENAI_COMPATIBLE_PROVIDER_NAME: "OpenAI-Compatible",
        NEBIUS_TOKENFACTORY_PROVIDER_NAME: "Nebius TokenFactory",
        PORTKEY_PROVIDER_NAME: "Portkey",
        VERCEL_AI_GATEWAY_PROVIDER_NAME: "Vercel AI Gateway",
        TRUEFOUNDRY_PROVIDER_NAME: "TrueFoundry",
    }

    if provider_name in _ONYX_PROVIDER_DISPLAY_NAMES:
        return _ONYX_PROVIDER_DISPLAY_NAMES[provider_name]
    return PROVIDER_DISPLAY_NAMES.get(
        provider_name.lower(), provider_name.replace("_", " ").title()
    )


def fetch_default_model_for_provider(provider_name: str) -> str | None:
    """Fetch the default model for a provider.

    First checks the GitHub-hosted recommended-models.json config (via fetch_github_config),
    then falls back to hardcoded defaults if unavailable.
    """
    llm_recommendations = get_recommendations()
    default_model = llm_recommendations.get_default_model(provider_name)
    return default_model.name if default_model else None
