"""Wire protocols ("API surfaces") that provider endpoints speak.

Routing depends on the surface rather than the provider: which LiteLLM provider
to impersonate, whether to coerce the base URL to `/v1`, and how to address the
model. A gateway can expose several surfaces, with the admin picking one.
"""

from enum import Enum

from onyx.llm.constants import LlmProviderNames
from onyx.llm.well_known_providers.constants import (
    AZURE_AI_PROVIDER_NAME,
    BIFROST_API_MODE_CHAT_COMPLETIONS,
    BIFROST_API_MODE_CONFIG_KEY,
    BIFROST_API_MODE_RESPONSES,
    BIFROST_DEFAULT_API_MODE,
    PORTKEY_API_MODE_CHAT_COMPLETIONS,
    PORTKEY_API_MODE_CONFIG_KEY,
    PORTKEY_API_MODE_MESSAGES,
    PORTKEY_API_MODE_RESPONSES,
    PORTKEY_DEFAULT_API_MODE,
)


class LlmApiSurface(str, Enum):
    OPENAI_CHAT_COMPLETIONS = "openai_chat_completions"
    OPENAI_RESPONSES = "openai_responses"
    # LiteLLM appends /v1/messages to the base, so the base must stay bare.
    ANTHROPIC_MESSAGES = "anthropic_messages"


# Share the `/v1` base coercion and the placeholder-api-key workaround.
OPENAI_COMPATIBLE_SURFACES = frozenset(
    {LlmApiSurface.OPENAI_CHAT_COMPLETIONS, LlmApiSurface.OPENAI_RESPONSES}
)

_STATIC_SURFACES: dict[str, LlmApiSurface] = {
    LlmProviderNames.OPENAI_COMPATIBLE: LlmApiSurface.OPENAI_CHAT_COMPLETIONS,
    LlmProviderNames.NEBIUS_TOKENFACTORY: LlmApiSurface.OPENAI_CHAT_COMPLETIONS,
    LlmProviderNames.TRUEFOUNDRY: LlmApiSurface.OPENAI_CHAT_COMPLETIONS,
    LlmProviderNames.REQUESTY: LlmApiSurface.OPENAI_CHAT_COMPLETIONS,
}

UNVERSIONED_BASE_PROVIDERS: frozenset[str] = frozenset({LlmProviderNames.TRUEFOUNDRY})

_SELECTABLE_SURFACES: dict[str, tuple[str, dict[str, LlmApiSurface], str]] = {
    LlmProviderNames.PORTKEY: (
        PORTKEY_API_MODE_CONFIG_KEY,
        {
            PORTKEY_API_MODE_CHAT_COMPLETIONS: LlmApiSurface.OPENAI_CHAT_COMPLETIONS,
            PORTKEY_API_MODE_RESPONSES: LlmApiSurface.OPENAI_RESPONSES,
            PORTKEY_API_MODE_MESSAGES: LlmApiSurface.ANTHROPIC_MESSAGES,
        },
        PORTKEY_DEFAULT_API_MODE,
    ),
    # Bifrost's Anthropic-compatible surface lives under a different path
    # prefix (/anthropic), so only the OpenAI-compatible modes are offered.
    LlmProviderNames.BIFROST: (
        BIFROST_API_MODE_CONFIG_KEY,
        {
            BIFROST_API_MODE_CHAT_COMPLETIONS: LlmApiSurface.OPENAI_CHAT_COMPLETIONS,
            BIFROST_API_MODE_RESPONSES: LlmApiSurface.OPENAI_RESPONSES,
        },
        BIFROST_DEFAULT_API_MODE,
    ),
}

# UI form state, not credentials — exempt from environment injection.
SURFACE_SELECTION_CONFIG_KEYS: frozenset[str] = frozenset(
    config_key for config_key, _, _ in _SELECTABLE_SURFACES.values()
)


def resolve_api_surface(
    model_provider: str, custom_config: dict[str, str] | None
) -> LlmApiSurface | None:
    """None when the provider is reached through LiteLLM's own integration
    (Bedrock, Vertex, native Anthropic, ...)."""
    selectable = _SELECTABLE_SURFACES.get(model_provider)
    if selectable is not None:
        config_key, by_value, default = selectable
        chosen = (custom_config or {}).get(config_key) or default
        return by_value.get(chosen, by_value[default])
    return _STATIC_SURFACES.get(model_provider)


def is_claude_name(model_name: str) -> bool:
    """True when a model name names Claude. LiteLLM uses the same rule to send
    an Azure AI Foundry deployment to the Anthropic Messages API
    (`{api_base}/anthropic/v1/messages`), reading the name it receives."""
    return "claude" in model_name.lower()


def resolve_serving_provider(
    model_provider: str,
    model_name: str,
    deployment_name: str | None,
    base_model: str | None = None,
) -> str:
    """The provider LiteLLM serves a model with. An Azure resource serves its
    Claude deployments on Foundry's Anthropic Messages API, which LiteLLM's
    `anthropic` provider reaches at `{origin}/anthropic`; every other model
    keeps its provider. A provider-level `deployment_name` receives every
    request, so it decides; else the model behind the deployment
    (`base_model`) does, else the model name (as in model_identity_names)."""
    identity = deployment_name or base_model or model_name
    if model_provider == LlmProviderNames.AZURE and is_claude_name(identity):
        return LlmProviderNames.ANTHROPIC
    return model_provider


def uses_anthropic_messages_route(
    model_provider: str, custom_config: dict[str, str] | None, routed_model: str
) -> bool:
    """True when a provider that also serves other APIs reaches the Anthropic
    Messages API for this model: a gateway set to that surface, or Claude on
    Azure AI Foundry."""
    if (
        resolve_api_surface(model_provider, custom_config)
        is LlmApiSurface.ANTHROPIC_MESSAGES
    ):
        return True
    return model_provider == AZURE_AI_PROVIDER_NAME and is_claude_name(routed_model)
