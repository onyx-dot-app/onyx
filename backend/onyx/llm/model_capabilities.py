"""Capability and token-limit lookups backed by the vendored model catalog
(`onyx.llm.model_catalog`, sourced from models.dev).

This module is deliberately lightweight to import: no DB / SQLAlchemy
dependencies, and `litellm` itself is only imported lazily at call time for
live capability probes of unregistered models. Keep it that way — API schema
modules (e.g. `onyx.server.manage.llm.models`) import from here at module
scope.

Helpers that layer DB or `LLMProviderView` lookups on top of these live in
`onyx.llm.utils`.
"""

import copy
import re
import threading
import time
from collections.abc import Sequence
from enum import Enum, StrEnum
from functools import lru_cache
from typing import Any

from onyx.configs.model_configs import (
    GEN_AI_MAX_TOKENS,
    GEN_AI_MODEL_FALLBACK_MAX_TOKENS,
    GEN_AI_NUM_RESERVED_OUTPUT_TOKENS,
)
from onyx.llm.api_surfaces import (
    OPENAI_COMPATIBLE_SURFACES,
    LlmApiSurface,
    is_claude_name,
    resolve_api_surface,
    resolve_serving_provider,
    uses_anthropic_messages_route,
)
from onyx.llm.constants import (
    BEDROCK_MODEL_TOKEN_LIMITS,
    MODEL_PREFIX_TO_VENDOR,
    LlmProviderNames,
)
from onyx.llm.model_catalog import CHAT_MODES
from onyx.llm.models import ReasoningEffort
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

_TWELVE_LABS_PEGASUS_MODEL_NAMES = [
    "us.twelvelabs.pegasus-1-2-v1:0",
    "us.twelvelabs.pegasus-1-2-v1",
    "twelvelabs/us.twelvelabs.pegasus-1-2-v1:0",
    "twelvelabs/us.twelvelabs.pegasus-1-2-v1",
]
_TWELVE_LABS_PEGASUS_OUTPUT_TOKENS = max(512, GEN_AI_MODEL_FALLBACK_MAX_TOKENS // 4)
CUSTOM_MODEL_OVERRIDES: dict[str, dict[str, Any]] = {
    model_name: {
        "max_input_tokens": GEN_AI_MODEL_FALLBACK_MAX_TOKENS,
        "max_output_tokens": _TWELVE_LABS_PEGASUS_OUTPUT_TOKENS,
        "max_tokens": GEN_AI_MODEL_FALLBACK_MAX_TOKENS,
        "supports_reasoning": False,
        "supports_vision": False,
    }
    for model_name in _TWELVE_LABS_PEGASUS_MODEL_NAMES
}


@lru_cache(maxsize=1)  # the copy.deepcopy is expensive, so we cache the result
def get_model_map() -> dict:
    """The catalog rendered in the legacy model-map shape. Provider-scoped
    keys ({provider}/{model}) plus bare model keys, extras, and enrichments
    are all handled by the catalog builder."""
    from onyx.llm.model_catalog import build_model_map

    starting_map = copy.deepcopy(build_model_map())
    for model_name, model_metadata in CUSTOM_MODEL_OVERRIDES.items():
        if model_name in starting_map:
            continue
        starting_map[model_name] = copy.deepcopy(model_metadata)

    # NOTE: outside of the explicit CUSTOM_MODEL_OVERRIDES, we avoid
    # hard-coding additional models here. Ollama, for example, allows the
    # user to specify their desired max context window, and it's unlikely
    # to be standard across users even for the same model (it heavily
    # depends on their hardware). For those cases, we rely on
    # GEN_AI_MODEL_FALLBACK_MAX_TOKENS to cover this.
    return starting_map


def model_requires_auto_tool_choice(model_names: Sequence[str]) -> bool:
    """Qwen and GLM deployments can reject explicit tool-choice constraints."""
    return any(
        family in name.lower() for name in model_names for family in ("qwen", "glm")
    )


PROVIDERS_WITHOUT_NONE_TOOL_CHOICE = frozenset(
    {
        LlmProviderNames.BEDROCK,
        LlmProviderNames.BEDROCK_CONVERSE,
        LlmProviderNames.OLLAMA,
        LlmProviderNames.OLLAMA_CHAT,
    }
)


def model_supports_none_tool_choice(provider: str, model_names: Sequence[str]) -> bool:
    """Whether a request can keep its tools and forbid calls with tool choice NONE."""
    return provider not in PROVIDERS_WITHOUT_NONE_TOOL_CHOICE and not (
        model_requires_auto_tool_choice(model_names)
    )


class ToolFamily(StrEnum):
    """The tool shapes that a model gets: Claude models get the names and
    arguments they are trained on, all other models the OpenAI ones. Each
    shape names the same operations (LLMConfig.tool_family)."""

    CLAUDE = "claude"
    OPENAI = "openai"


def is_claude_model(model_names: Sequence[str]) -> bool:
    """True when any name of the model (model_identity_names) names Claude,
    whatever the provider or gateway (Bedrock, Vertex, a custom alias)."""
    return any(is_claude_name(name) for name in model_names)


def model_prefers_auto_tool_choice(model_names: Sequence[str]) -> bool:
    """Keep reasoning enabled on Claude and avoid unsupported forced choices."""
    return model_requires_auto_tool_choice(model_names) or is_claude_model(model_names)


def model_supports_named_tool_choice(model_names: Sequence[str]) -> bool:
    """Whether a request can force one specific tool via NamedToolChoice.

    Kimi K3.2+ always reasons and rejects function-specific tool_choice while
    still accepting auto, none and required.
    """
    return not any(kimi_lowest_reasoning_level_is_low(name) for name in model_names)


def _strip_extra_provider_from_model_name(model_name: str) -> str:
    return model_name.split("/")[1] if "/" in model_name else model_name


def _strip_colon_from_model_name(model_name: str) -> str:
    return ":".join(model_name.split(":")[:-1]) if ":" in model_name else model_name


def find_model_obj(
    model_map: dict,
    provider: str,
    model_name: str,
    *,
    chat_only: bool = False,
) -> dict | None:
    stripped_model_name = _strip_extra_provider_from_model_name(model_name)

    model_names = [
        model_name,
        _strip_extra_provider_from_model_name(model_name),
        _strip_colon_from_model_name(model_name),
        _strip_colon_from_model_name(stripped_model_name),
    ]

    filtered_model_names = [name for name in model_names if name]

    # Remote first: the provider's catalog file on main is fresher than the
    # release-frozen vendored copy. On a hit, stamp it into the map — additive
    # only, so a later remote failure falls back to vendored, never to a
    # stale remote copy.
    from onyx.llm.model_catalog import find_remote_model_obj

    remote: dict[str, Any] | None = find_remote_model_obj(
        provider, filtered_model_names
    )
    if remote is not None and not (chat_only and not _is_chat_entry(remote)):
        for name in filtered_model_names:
            model_map.setdefault(f"{provider}/{name}", remote)
            model_map.setdefault(name, remote)
        return remote

    # Vendored floor: offline/air-gapped or the model isn't in remote's file.
    # First try all model names with provider prefix
    for model_name in filtered_model_names:
        model_obj = model_map.get(f"{provider}/{model_name}")
        if model_obj and not (chat_only and not _is_chat_entry(model_obj)):
            return model_obj

    # Then try all model names without provider prefix
    for model_name in filtered_model_names:
        model_obj = model_map.get(model_name)
        if model_obj and not (chat_only and not _is_chat_entry(model_obj)):
            return model_obj

    return None


# litellm modes that are chat-shaped for token-budget purposes; mirrors the
# sync script's classification (image/embedding/audio modes stay excluded).
def _is_chat_entry(model_obj: dict) -> bool:
    """Budget lookups must not land on non-chat entries — a bare-name scan can
    resolve e.g. a custom deployment named like an image/embedding model."""
    return (model_obj.get("mode") or "chat") in CHAT_MODES


def llm_max_input_tokens(
    model_map: dict,
    model_name: str,
    model_provider: str,
) -> int:
    """Best effort attempt to get the max input tokens for the LLM."""
    if GEN_AI_MAX_TOKENS:
        # This is an override, so always return this
        logger.info("Using override GEN_AI_MAX_TOKENS: %s", GEN_AI_MAX_TOKENS)
        return GEN_AI_MAX_TOKENS

    model_obj = find_model_obj(
        model_map,
        model_provider,
        model_name,
        chat_only=True,
    )
    if not model_obj:
        logger.warning(
            "Model '%s' not found in the model catalog. Falling back to %s tokens.",
            model_name,
            GEN_AI_MODEL_FALLBACK_MAX_TOKENS,
        )
        return GEN_AI_MODEL_FALLBACK_MAX_TOKENS

    max_input_tokens = model_obj.get("max_input_tokens")
    if max_input_tokens is not None:
        return max_input_tokens

    max_tokens = model_obj.get("max_tokens")
    if max_tokens is not None:
        return max_tokens

    logger.warning(
        "No max tokens found for '%s'. Falling back to %s tokens.",
        model_name,
        GEN_AI_MODEL_FALLBACK_MAX_TOKENS,
    )
    return GEN_AI_MODEL_FALLBACK_MAX_TOKENS


def get_llm_max_output_tokens(
    model_map: dict,
    model_name: str,
    model_provider: str,
) -> int:
    """Best effort attempt to get the max output tokens for the LLM."""
    default_output_tokens = int(GEN_AI_MODEL_FALLBACK_MAX_TOKENS)

    model_obj = find_model_obj(model_map, model_provider, model_name, chat_only=True)

    if not model_obj:
        logger.warning(
            "Model '%s' not found in the model catalog. Falling back to %s output tokens.",
            model_name,
            default_output_tokens,
        )
        return default_output_tokens

    max_output_tokens = model_obj.get("max_output_tokens")
    if max_output_tokens is not None:
        return max_output_tokens

    max_tokens = model_obj.get("max_tokens")
    if max_tokens is not None:
        return int(max_tokens * 0.1)

    logger.warning(
        "No max output tokens found for '%s'. Falling back to %s output tokens.",
        model_name,
        default_output_tokens,
    )
    return default_output_tokens


def get_max_input_tokens(
    model_name: str,
    model_provider: str,
    output_tokens: int = GEN_AI_NUM_RESERVED_OUTPUT_TOKENS,
) -> int:
    model_map = get_model_map()

    input_toks = (
        llm_max_input_tokens(
            model_name=model_name,
            model_provider=model_provider,
            model_map=model_map,
        )
        - output_tokens
    )

    if input_toks <= 0:
        return GEN_AI_MODEL_FALLBACK_MAX_TOKENS

    return input_toks


def configured_model_max_input_tokens(
    model_provider: str,
    model_name: str,
    deployment_name: str | None,
    base_model: str | None,
) -> int:
    """The catalog context window of a provider row's model, for the model
    that serves its requests (model_identity_names) under the provider that
    serves it (resolve_serving_provider)."""
    return get_max_input_tokens(
        model_name=model_identity_names(model_name, deployment_name, base_model)[0],
        model_provider=resolve_serving_provider(
            model_provider, model_name, deployment_name, base_model
        ),
    )


def get_bedrock_token_limit(model_id: str) -> int:
    """Look up token limit for a Bedrock model.

    AWS Bedrock API doesn't expose token limits directly. This function
    attempts to determine the limit from multiple sources.

    Lookup order:
    1. Parse from model ID suffix (e.g., ":200k" → 200000)
    2. Check the vendored model catalog
    3. Fall back to our hardcoded BEDROCK_MODEL_TOKEN_LIMITS mapping
    4. Default to 32000 if not found anywhere
    """
    model_id_lower = model_id.lower()

    context_match = re.search(r":(\d+)k\b", model_id_lower)
    if context_match:
        return int(context_match.group(1)) * 1000

    try:
        model_map = get_model_map()
        # Try with bedrock/ prefix first, then without
        for key in [f"bedrock/{model_id}", model_id]:
            if key in model_map:
                model_info = model_map[key]
                max_input_tokens = model_info.get("max_input_tokens")
                if max_input_tokens is not None:
                    return max_input_tokens
                max_tokens = model_info.get("max_tokens")
                if max_tokens is not None:
                    return max_tokens
    except Exception:
        pass  # Fall through to mapping

    # 3. Try our hardcoded mapping (longest match first)
    for pattern, limit in sorted(
        BEDROCK_MODEL_TOKEN_LIMITS.items(), key=lambda x: -len(x[0])
    ):
        if pattern in model_id_lower:
            return limit

    return GEN_AI_MODEL_FALLBACK_MAX_TOKENS


def catalog_model_supports_image_input(model_name: str, model_provider: str) -> bool:
    """Generally should call `model_supports_image_input` unless you already know that
    `model_supports_image_input` from the DB is not set OR you need to avoid the performance
    hit of querying the DB."""
    try:
        model_obj = find_model_obj(get_model_map(), model_provider, model_name)
        if not model_obj:
            logger.warning(
                "No catalog entry found for %s/%s, this model may or may not support image input.",
                model_provider,
                model_name,
            )
            return False
        # The or False here is because sometimes the dict contains the key but the value is None
        return model_obj.get("supports_vision", False) or False
    except Exception:
        logger.exception(
            "Failed to get model object for %s/%s", model_provider, model_name
        )
        return False


_REASONING_PROBE_FAILURE_TTL_SECONDS = 300

# keyed per (tenant, model): tenants can define the same custom model name for
# different models, so probe results must never cross tenant boundaries.
# (result, expires_at): None expiry = permanent probe result (static metadata);
# float = failure placeholder that re-probes once the TTL passes
_SUPPORTS_REASONING_PROBE_CACHE: dict[str, tuple[bool, float | None]] = {}

# per-(tenant, model) locks so concurrent cold misses probe once; a single
# shared lock would serialize unrelated models behind one slow host
_REASONING_PROBE_LOCKS: dict[str, threading.Lock] = {}
_REASONING_PROBE_LOCKS_GUARD = threading.Lock()


def _reasoning_cache_key(full_model_name: str) -> str:
    return f"{get_current_tenant_id()}:{full_model_name}"


def _cached_reasoning_result(cache_key: str) -> bool | None:
    entry = _SUPPORTS_REASONING_PROBE_CACHE.get(cache_key)
    if entry is None:
        return None
    result, expires_at = entry
    if expires_at is None or time.monotonic() < expires_at:
        return result
    return None


def _probe_supports_reasoning(full_model_name: str) -> bool:
    """Single-flight, process-lifetime, tenant-scoped cache around
    litellm.supports_reasoning, a live SDK probe (not a table read) which can
    fetch model info over the network (e.g. Ollama hosts). Only reached for
    models missing from the catalog. Successful probes cache permanently;
    failures cache as False with a short TTL so an unreachable host isn't
    probed per-request but recovers without a restart (a stuck False silently
    downgrades reasoning models)."""
    cache_key = _reasoning_cache_key(full_model_name)
    cached = _cached_reasoning_result(cache_key)
    if cached is not None:
        return cached

    with _REASONING_PROBE_LOCKS_GUARD:
        key_lock = _REASONING_PROBE_LOCKS.setdefault(cache_key, threading.Lock())

    with key_lock:
        cached = _cached_reasoning_result(cache_key)
        if cached is not None:
            return cached

        import litellm

        expires_at = None
        try:
            result = bool(litellm.supports_reasoning(model=full_model_name))
        except Exception:
            logger.exception(
                "Failed to check if %s supports reasoning", full_model_name
            )
            result = False
            expires_at = time.monotonic() + _REASONING_PROBE_FAILURE_TTL_SECONDS
        _SUPPORTS_REASONING_PROBE_CACHE[cache_key] = (result, expires_at)
        return result


def model_is_reasoning_model(model_name: str, model_provider: str) -> bool:
    model_map = get_model_map()
    try:
        model_obj = find_model_obj(
            model_map,
            model_provider,
            model_name,
        )
        if model_obj and "supports_reasoning" in model_obj:
            reasoning = model_obj["supports_reasoning"]
            if reasoning is not None:
                return reasoning
            logger.error(
                "Cannot find reasoning for name=%s and provider=%s",
                model_name,
                model_provider,
            )

        full_model_name = (
            f"{model_provider}/{model_name}"
            if model_provider not in model_name
            else model_name
        )
        return _probe_supports_reasoning(full_model_name)

    except Exception:
        logger.exception(
            "Failed to get model object for %s/%s", model_provider, model_name
        )
        return False


# OpenAI models that reject the reasoning-effort parameter on every API surface
# (chat completions and responses alike) — only their default effort works.
# Explicit list rather than a registry lookup: LiteLLM's Azure config wrongly
# claims support for these, and its OpenAI answer is an accident of the models
# missing from the registry.
_OPENAI_MODELS_REJECTING_REASONING_EFFORT = ("o1-mini", "o1-preview")


def openai_model_rejects_reasoning_effort(model_name: str) -> bool:
    """Deliberately name-only — no provider guard. These names are OpenAI
    models wherever they're hosted (Azure, LiteLLM proxy, OpenAI-compatible
    gateways), and a provider guard would reintroduce the 400 behind
    gateways. The asymmetry favors matching broadly: a false positive only
    omits an optional parameter, a false negative is a hard request failure.
    """
    base_model_name = model_name.lower().split("/")[-1]
    return base_model_name.startswith(_OPENAI_MODELS_REJECTING_REASONING_EFFORT)


# Omitting the reasoning parameter runs these at their medium default, so OFF
# must reach them as an explicit "none".
def openai_model_supports_reasoning_none(model_name: str) -> bool:
    """Name-only, like `openai_model_rejects_reasoning_effort`: the names are
    OpenAI's wherever they're hosted. Reads LiteLLM's per-model flag."""
    base_model_name = model_name.lower().split("/")[-1].removeprefix("openai.")
    try:
        model_map = get_model_map()
        entry = model_map.get(base_model_name) or model_map.get(
            f"{LlmProviderNames.OPENAI}/{base_model_name}"
        )
        return bool(entry) and entry.get("supports_none_reasoning_effort") is True
    except Exception:
        logger.exception("Failed to check %s for reasoning-none support", model_name)
        return False


OPENAI_API_PROVIDERS = frozenset(
    {LlmProviderNames.OPENAI, LlmProviderNames.LITELLM_PROXY, LlmProviderNames.AZURE}
)


def is_true_openai_model(model_provider: str, model_name: str) -> bool:
    """
    Determines if a model is a true OpenAI model or just using OpenAI-compatible API.

    LiteLLM uses the "openai" provider for any OpenAI-compatible server (e.g. vLLM, LiteLLM proxy),
    but this function checks if the model is actually from OpenAI's model registry.

    This function is used primarily to determine if we should use the responses API.
    OpenAI models from OpenAI and Azure should use responses.
    """

    if model_provider not in OPENAI_API_PROVIDERS:
        return False

    model_map = get_model_map()

    def _check_if_model_name_is_openai_provider(model_name: str) -> bool:
        # A name still carrying a provider/vendor prefix is gateway-served,
        # not a bare OpenAI registry name.
        if "/" in model_name or model_name not in model_map:
            return False
        return model_map[model_name].get("litellm_provider") == LlmProviderNames.OPENAI

    try:
        if f"{LlmProviderNames.OPENAI}/{model_name}" in model_map:
            return True

        if _check_if_model_name_is_openai_provider(model_name):
            return True

        if model_name.startswith(f"{LlmProviderNames.AZURE}/"):
            model_name_with_azure_removed = "/".join(model_name.split("/")[1:])
            if _check_if_model_name_is_openai_provider(model_name_with_azure_removed):
                return True

        return False

    except Exception:
        logger.exception(
            "Failed to determine if %s/%s is a true OpenAI model",
            model_provider,
            model_name,
        )
        return False


# Gemini reads the images inside a function response from this version on.
# Gemini 2.x takes the request but does not see them.
_GEMINI_TOOL_RESULT_IMAGES_MIN_VERSION = (3, 0)


def tool_results_take_images(
    model_provider: str,
    model_name: str,
    deployment_name: str | None,
    custom_config: dict[str, str] | None,
) -> bool:
    """True when the request route and the model take images inside a tool
    result. Follows the routing of `LitellmLLM._completion`: the responses
    bridge serves a true OpenAI model on OpenAI, Azure or a LiteLLM proxy, and
    a gateway set to the Responses surface. OpenAI Chat Completions takes only
    text in a tool message. On Bedrock Converse, Claude and Nova take an image
    in a tool result; Mistral Pixtral rejects it ("doesn't support the image
    field for user messages"). On Vertex AI, Claude takes the Anthropic
    Messages format, and Gemini sees images in a function response only from
    Gemini 3."""
    names = model_identity_names(model_name, deployment_name)
    surface = resolve_api_surface(model_provider, custom_config)
    if surface is LlmApiSurface.OPENAI_RESPONSES or uses_anthropic_messages_route(
        model_provider, custom_config, deployment_name or model_name
    ):
        return True
    if surface is not None:
        return False
    if model_provider == LlmProviderNames.ANTHROPIC:
        return True
    if model_provider in (LlmProviderNames.BEDROCK, LlmProviderNames.BEDROCK_CONVERSE):
        return is_claude_model(names) or any("nova-" in n.lower() for n in names)
    if model_provider == LlmProviderNames.VERTEX_AI:
        return is_claude_model(names) or any(
            (version := parse_gemini_version(n.lower().split("/")[-1])) is not None
            and version >= _GEMINI_TOOL_RESULT_IMAGES_MIN_VERSION
            for n in names
        )
    return any(is_true_openai_model(model_provider, name) for name in names)


def is_openai_registry_model_name(model_name: str) -> bool:
    """Name-only OpenAI-registry check, with any gateway vendor prefix removed.

    Aggregators address models as "vendor/model" ("openai/gpt-5.1"), so the raw
    name never matches the registry. Unlike `is_true_openai_model` this asks
    only "whose model is this", not "do we reach it over OpenAI's own API" —
    keep the two apart, since the latter also decides responses-API routing.
    """
    base_model_name = model_name.split("/")[-1]
    if not base_model_name:
        return False

    try:
        model_map = get_model_map()
        if f"{LlmProviderNames.OPENAI}/{base_model_name}" in model_map:
            return True
        entry = model_map.get(base_model_name)
        return bool(entry) and entry.get("litellm_provider") == LlmProviderNames.OPENAI
    except Exception:
        logger.exception("Failed to check %s against the OpenAI registry", model_name)
        return False


def openai_chat_variant_rejects_reasoning(model_name: str) -> bool:
    """True for the GPT-5 "-chat" registry variants, which reject reasoning
    params on every surface despite being reasoning models (an OpenAI bug).
    Registry-gated so a name merely containing "-chat" doesn't false-positive."""
    return "-chat" in model_name and is_openai_registry_model_name(model_name)


# GPT-5.4+ refuse function tools over chat completions unless reasoning_effort
# is explicitly "none", and omitting it fails the same way. gpt-5.2 and earlier
# accept tools with reasoning. Version-gated so new releases need no code change.
_OPENAI_CHAT_TOOLS_REQUIRE_REASONING_NONE_MIN_VERSION = (5, 4)

# Tolerates vendor prefixes ("openai.gpt-5.6-sol") and alias suffixes
# ("gpt-5.6-sol-01-ptu") so gateway and Azure deployment names match, while the
# boundary keeps "chatgpt-6-luna" out.
_OPENAI_GPT_VERSION_PATTERN = re.compile(r"(?:^|[^a-z0-9])gpt-(\d+)(?:\.(\d+))?")


def parse_openai_gpt_version(model_name: str) -> tuple[int, int] | None:
    """(major, minor) from a GPT model name, minor 0 when absent and Azure's
    dotless "gpt-35" read as (3, 5). None for any other name."""
    match = _OPENAI_GPT_VERSION_PATTERN.search(model_name.lower())
    if match is None:
        return None
    major, minor = match.group(1), match.group(2)
    if minor is None and len(major) > 1:
        return (int(major[0]), int(major[1:]))
    return (int(major), int(minor or 0))


def openai_chat_tools_require_reasoning_none(model_name: str) -> bool:
    """True for gpt-5.4 and later, by name alone: the names are OpenAI's wherever
    they're hosted, and a registry-unknown alias must still match or its tool
    calls fail outright."""
    version = parse_openai_gpt_version(model_name)
    return (
        version is not None
        and version >= _OPENAI_CHAT_TOOLS_REQUIRE_REASONING_NONE_MIN_VERSION
    )


# Bedrock's Converse rejects temperature at any value for GPT-5+
# ("us.openai.gpt-6-sol") and takes their effort as reasoning.effort.
_BEDROCK_OPENAI_GPT_MIN_VERSION = (5, 0)


def bedrock_hosts_openai_gpt(model_provider: str, model_name: str) -> bool:
    """GPT-5 and later served by Bedrock. gpt-oss has no version and is excluded."""
    version = parse_openai_gpt_version(model_name)
    return (
        model_provider in (LlmProviderNames.BEDROCK, LlmProviderNames.BEDROCK_CONVERSE)
        and "openai.gpt-" in model_name.lower()
        and version is not None
        and version >= _BEDROCK_OPENAI_GPT_MIN_VERSION
    )


_ANTHROPIC_MODEL_TIERS = ("opus", "sonnet", "haiku", "fable", "mythos")
_ANTHROPIC_VERSION_PATTERN = r"\d+(?:[.-]\d+)?"

# Claude Opus 4.7+ (and later releases by version) requires adaptive thinking
# and rejects a non-default temperature with a 400. Version-gated, not listed,
# so new releases need no code change. LiteLLM's drop_params can't help here.
_ANTHROPIC_ADAPTIVE_THINKING_MIN_VERSION = (4, 7)

# Extended thinking landed in Claude 3.7. Parsing the version off the name
# keeps aliased deployments (gateways, custom model names) reasoning even when
# the litellm registry doesn't recognize the string.
_ANTHROPIC_THINKING_MIN_VERSION = (3, 7)

_ANTHROPIC_ALWAYS_THINKING_TIERS = ("fable", "mythos")

# Fine-grained tool streaming (`eager_input_streaming`) lists Claude 4.6 and
# later; older deployments can reject the field.
_ANTHROPIC_EAGER_INPUT_STREAMING_MIN_VERSION = (4, 6)

_ANTHROPIC_OPUS_ALWAYS_THINKING_MIN_VERSION = (5, 5)

_ANTHROPIC_SONNET_BETWEEN_TOOLS_MIN_VERSION = (5, 5)

_ANTHROPIC_THINKING_BINDING_MIN_VERSION = {
    "fable": (5, 1),
    "mythos": (5, 1),
    "opus": (5, 5),
    "sonnet": (5, 5),
    "haiku": (5, 5),
}


def _normalize_anthropic_name(model_name: str) -> str | None:
    """A Claude name cut down to the part that carries tier and version.
    None when the name is not a Claude model at all."""
    name = model_name.lower()
    if "claude" not in name:
        return None
    # Drop any provider prefix (e.g. "anthropic/", "bedrock/anthropic.").
    name = name[name.index("claude") :]
    # Drop date/snapshot suffixes ("@20260101", "-20241022") so their digits
    # can't be mistaken for a version.
    return re.sub(r"\d{6,}", "", name.split("@")[0])


def _anthropic_tier(model_name: str) -> str | None:
    """The tier word that comes first in the name, so one carrying two
    ("claude-opus-4-7-mythos") resolves to the one that leads it."""
    name = _normalize_anthropic_name(model_name)
    if name is None:
        return None
    found = [
        (name.index(tier), tier) for tier in _ANTHROPIC_MODEL_TIERS if tier in name
    ]
    return min(found)[1] if found else None


def parse_anthropic_model_version(model_name: str) -> tuple[int, int] | None:
    """Extract the (major, minor) version from a Claude model name.

    Handles the naming variants that reach LiteLLM: tier-first
    ("claude-opus-4-8"), version-first ("claude-4-8-opus"), dot-separated
    ("claude-opus-4.8"), the named Claude 5 tiers ("claude-fable-5",
    "claude-5-sonnet"), legacy names ("claude-3-5-sonnet-20241022"), and
    provider-prefixed / date-snapshot forms. Returns None when the name is not a
    Claude model or carries no parseable version.
    """
    name = _normalize_anthropic_name(model_name)
    if name is None:
        return None

    tier = _anthropic_tier(model_name)
    if tier is not None:
        match = re.search(
            rf"{tier}[.-]?({_ANTHROPIC_VERSION_PATTERN})", name
        ) or re.search(rf"({_ANTHROPIC_VERSION_PATTERN})[.-]?{tier}", name)
        version_str = match.group(1) if match else None
    else:
        match = re.search(_ANTHROPIC_VERSION_PATTERN, name)
        version_str = match.group(0) if match else None

    if not version_str:
        return None
    parts = re.split(r"[.-]", version_str)
    major = int(parts[0])
    minor = int(parts[1]) if len(parts) > 1 else 0
    return (major, minor)


def _anthropic_meets_version(model_name: str, min_version: tuple[int, int]) -> bool:
    version = parse_anthropic_model_version(model_name)
    return version is not None and version >= min_version


def anthropic_uses_adaptive_thinking(model_name: str) -> bool:
    return _anthropic_meets_version(
        model_name, _ANTHROPIC_ADAPTIVE_THINKING_MIN_VERSION
    )


def anthropic_supports_thinking(model_name: str) -> bool:
    return _anthropic_meets_version(model_name, _ANTHROPIC_THINKING_MIN_VERSION)


def _deciding_claude_name(model_names: Sequence[str]) -> str | None:
    """The Claude name whose capabilities apply. The deployment alias, listed
    last by model_identity_names, is what reaches the provider, so it wins
    when it parses as Claude. None when nothing does."""
    claude_names = [
        name for name in model_names if parse_anthropic_model_version(name) is not None
    ]
    return claude_names[-1] if claude_names else None


def anthropic_identity_is_always_thinking(model_names: Sequence[str]) -> bool:
    name = _deciding_claude_name(model_names)
    return name is not None and anthropic_thinking_is_always_on(name)


def anthropic_identity_streams_tool_input_eagerly(model_names: Sequence[str]) -> bool:
    name = _deciding_claude_name(model_names)
    return name is not None and _anthropic_meets_version(
        name, _ANTHROPIC_EAGER_INPUT_STREAMING_MIN_VERSION
    )


def anthropic_identity_turns_thinking_off_between_tools(
    model_names: Sequence[str],
) -> bool:
    name = _deciding_claude_name(model_names)
    return name is not None and anthropic_turns_thinking_off_between_tools(name)


def anthropic_thinking_is_always_on(model_name: str) -> bool:
    """True for the models that reason no matter what. Adaptive thinking is
    checked first so a tier word elsewhere ("fable-writer-v2") can't match."""
    if not anthropic_uses_adaptive_thinking(model_name):
        return False
    tier: str | None = _anthropic_tier(model_name)
    return tier in _ANTHROPIC_ALWAYS_THINKING_TIERS or (
        tier == "opus"
        and _anthropic_meets_version(
            model_name, _ANTHROPIC_OPUS_ALWAYS_THINKING_MIN_VERSION
        )
    )


def anthropic_turns_thinking_off_between_tools(model_name: str) -> bool:
    """True where off is spelled thinking.type=between_tools: the model rejects
    disabled, and between_tools is the lowest setting it accepts."""
    return _anthropic_tier(model_name) == "sonnet" and _anthropic_meets_version(
        model_name, _ANTHROPIC_SONNET_BETWEEN_TOOLS_MIN_VERSION
    )


def anthropic_binds_thinking_to_conversation(model_name: str) -> bool:
    """True for the models whose thinking block is valid only while the system
    prompt, the tools and every message before it are unchanged."""
    tier = _anthropic_tier(model_name)
    min_version = _ANTHROPIC_THINKING_BINDING_MIN_VERSION.get(tier or "")
    return min_version is not None and _anthropic_meets_version(model_name, min_version)


def anthropic_identity_binds_thinking_to_conversation(
    model_names: Sequence[str],
) -> bool:
    name = _deciding_claude_name(model_names)
    return name is not None and anthropic_binds_thinking_to_conversation(name)


def anthropic_omits_sampling_params(model_name: str) -> bool:
    return _anthropic_meets_version(
        model_name, _ANTHROPIC_ADAPTIVE_THINKING_MIN_VERSION
    )


_GEMINI_FLASH_NO_MINIMAL_MIN_VERSION = (3, 7)

_GEMINI_VERSION_PATTERN = re.compile(r"gemini-(\d+)(?:\.(\d+))?")


def parse_gemini_version(model_name: str) -> tuple[int, int] | None:
    match = _GEMINI_VERSION_PATTERN.search(model_name.lower())
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2) or 0))


def gemini_lowest_thinking_level_is_low(model_name: str) -> bool:
    name = model_name.lower().split("/")[-1]
    if "flash" not in name or "lite" in name:
        return False
    version = parse_gemini_version(name)
    return version is not None and version >= _GEMINI_FLASH_NO_MINIMAL_MIN_VERSION


# OpenRouter lists reasoning as mandatory from GLM 5.3, with "low" as the lowest
# effort, and rejects effort "none".
_GLM_ALWAYS_REASONING_MIN_VERSION = (5, 3)

_GLM_VERSION_PATTERN = re.compile(r"(?:^|[^a-z0-9])glm-(\d+)(?:[.-](\d{1,2})(?!\d))?")


def parse_glm_version(model_name: str) -> tuple[int, int] | None:
    match = _GLM_VERSION_PATTERN.search(model_name.lower())
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2) or 0))


def glm_lowest_reasoning_level_is_low(model_name: str) -> bool:
    version = parse_glm_version(model_name)
    return version is not None and version >= _GLM_ALWAYS_REASONING_MIN_VERSION


# OpenRouter and Moonshot list reasoning as mandatory from Kimi K3.2, with
# "low" as the lowest effort, and no "none" level.
_KIMI_ALWAYS_REASONING_MIN_VERSION = (3, 2)

_KIMI_VERSION_PATTERN = re.compile(
    r"(?:^|[^a-z0-9])kimi-k(\d+)(?:[.-](\d{1,2})(?!\d))?"
)


def parse_kimi_version(model_name: str) -> tuple[int, int] | None:
    match = _KIMI_VERSION_PATTERN.search(model_name.lower())
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2) or 0))


def kimi_lowest_reasoning_level_is_low(model_name: str) -> bool:
    version = parse_kimi_version(model_name)
    return version is not None and version >= _KIMI_ALWAYS_REASONING_MIN_VERSION


def model_identity_names(
    model_name: str, deployment_name: str | None, base_model: str | None = None
) -> list[str]:
    """Every string that could carry a model's identity: the model behind an
    aliased deployment (`base_model`) alone when set; else model_name, plus a
    custom provider's deployment alias when set (e.g. Azure AI Foundry, where
    the alias is the string actually sent to LiteLLM). A provider-level
    deployment receives every request, so it overrides a model's base_model.
    Never empty: an unnamed model yields its model_name."""
    if base_model and not deployment_name:
        return [base_model]
    return [name for name in (model_name, deployment_name) if name] or [model_name]


_MISTRAL_FAMILY_MARKERS: frozenset[str] = frozenset(
    prefix for prefix, vendor in MODEL_PREFIX_TO_VENDOR.items() if vendor == "mistral"
)


def is_mistral_family_name(identity_names: list[str]) -> bool:
    """Whether any model/deployment identity name looks like a Mistral-family
    model (mistral, mixtral, codestral, ...). The provider name alone is not
    enough: Mistral models are frequently served behind Azure, Ollama or
    OpenAI-compatible endpoints (e.g. vLLM), where only the configured names
    carry the signal."""
    return any(
        marker in name.lower()
        for name in identity_names
        for marker in _MISTRAL_FAMILY_MARKERS
    )


class ReasoningParamStyle(str, Enum):
    """The shape of the reasoning parameters a model accepts."""

    OPENAI = "openai"
    ANTHROPIC_ADAPTIVE = "anthropic_adaptive"
    ANTHROPIC_BUDGET = "anthropic_budget"
    LITELLM_EFFORT = "litellm_effort"


def resolve_reasoning_param_style(
    model_provider: str,
    model_names: Sequence[str],
    api_surface: LlmApiSurface | None,
) -> ReasoningParamStyle:
    """Pick the reasoning wire format for a model.

    Custom providers (e.g. Azure AI Foundry) may carry the model identity only
    in the deployment alias, so callers pass every name that could identify the
    model.
    """
    openai_compatible_surface = api_surface in OPENAI_COMPATIBLE_SURFACES
    is_claude = is_claude_model(model_names)

    # An OpenAI model reached over OpenAI's own API, and one reached through a
    # gateway that speaks OpenAI, take the same parameters. So does Claude
    # behind such a gateway: the format follows the surface, not the vendor.
    # LiteLLM drops thinking/output_config as unsupported on an openai surface,
    # so a gateway only ever sees reasoning.effort — it translates from there.
    if any(is_true_openai_model(model_provider, name) for name in model_names):
        return ReasoningParamStyle.OPENAI
    if openai_compatible_surface and (
        is_claude or any(is_openai_registry_model_name(name) for name in model_names)
    ):
        return ReasoningParamStyle.OPENAI

    if is_claude:
        if any(anthropic_uses_adaptive_thinking(name) for name in model_names):
            return ReasoningParamStyle.ANTHROPIC_ADAPTIVE
        return ReasoningParamStyle.ANTHROPIC_BUDGET

    if any(bedrock_hosts_openai_gpt(model_provider, name) for name in model_names):
        return ReasoningParamStyle.OPENAI

    return ReasoningParamStyle.LITELLM_EFFORT


# Styles that carry XHIGH to the provider. Elsewhere it's indistinct from HIGH:
# LiteLLM's per-provider mappings reject or silently drop it, and Anthropic's
# legacy budget for XHIGH equals HIGH's.
_XHIGH_REASONING_STYLES = frozenset(
    {ReasoningParamStyle.OPENAI, ReasoningParamStyle.ANTHROPIC_ADAPTIVE}
)


def supported_reasoning_efforts(
    model_provider: str,
    model_names: Sequence[str],
    api_surface: LlmApiSurface | None,
) -> list[ReasoningEffort]:
    """The effort levels a reasoning model tells apart, in ascending order.

    Callers gate on their own reasoning-support answer first; this only narrows
    the range. An empty list means the model reasons but takes no effort
    parameter at all.

    Both this function and the chat request builder (`onyx.llm.multi_llm`)
    derive their answer from `resolve_reasoning_param_style`, so a greyed-out
    slider stop and a dropped request parameter should never disagree.

    One stop still does: Claude behind an OpenAI-compatible gateway offers off
    while the builder sends nothing for it, because the gateway owns the
    translation back to Anthropic's params and has not been measured.
    """
    if any(
        openai_model_rejects_reasoning_effort(name)
        or openai_chat_variant_rejects_reasoning(name)
        for name in model_names
    ):
        return []

    style = resolve_reasoning_param_style(model_provider, model_names, api_surface)
    # A model that always thinks honors no off on any route, gateway included,
    # so offering the level would promise a saving that never arrives.
    always_thinking = anthropic_identity_is_always_thinking(model_names) or any(
        gemini_lowest_thinking_level_is_low(name)
        or glm_lowest_reasoning_level_is_low(name)
        or kimi_lowest_reasoning_level_is_low(name)
        for name in model_names
    )
    efforts = [] if always_thinking else [ReasoningEffort.OFF]
    efforts += [ReasoningEffort.LOW, ReasoningEffort.MEDIUM, ReasoningEffort.HIGH]
    if style in _XHIGH_REASONING_STYLES:
        efforts.append(ReasoningEffort.XHIGH)
    return efforts


def model_needs_formatting_reenabled(
    model_name: str, deployment_name: str | None = None, base_model: str | None = None
) -> bool:
    # See https://simonwillison.net/tags/markdown/ for context on why this is needed
    # for OpenAI reasoning models to have correct markdown generation

    # Models that need formatting re-enabled
    model_names = ["gpt-5.1", "gpt-5", "o3", "o1"]

    # Pattern matches if any of these model names appear with word boundaries
    # Word boundaries include: start/end of string, space, hyphen, or forward slash
    pattern = (
        r"(?:^|[\s\-/])("
        + "|".join(re.escape(name) for name in model_names)
        + r")(?:$|[\s\-/])"
    )

    return any(
        re.search(pattern, name)
        for name in model_identity_names(model_name, deployment_name, base_model)
    )
