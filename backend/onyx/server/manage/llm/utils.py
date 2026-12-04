"""
LLM Provider Utilities

Utilities for dynamic LLM providers (Bedrock, Ollama, OpenRouter):
- Display name generation from model identifiers
- Model validation and filtering
- Reasoning capability inference
"""

import re
from typing import TypedDict

from onyx.db.enums import LLMModelFlowType
from onyx.db.models import ModelConfiguration
from onyx.llm.constants import (
    BEDROCK_MODEL_NAME_MAPPINGS,
    MODEL_PREFIX_TO_VENDOR,
    OLLAMA_MODEL_NAME_MAPPINGS,
    OLLAMA_MODEL_TO_VENDOR,
    PROVIDER_DISPLAY_NAMES,
    LlmProviderNames,
)


class ModelMetadata(TypedDict):
    """Metadata about a model from the provider API."""

    display_name: str
    supports_image_input: bool


# Non-LLM model patterns to filter out (image gen, embeddings, etc.)
NON_LLM_PATTERNS = frozenset({"embed", "stable-", "titan-image", "titan-embed"})


def is_valid_bedrock_model(
    model_id: str,
    supports_streaming: bool = True,
) -> bool:
    """Check if a Bedrock model ID is a valid LLM model.

    Args:
        model_id: The model ID to check
        supports_streaming: Whether the model supports streaming (required for LLMs)

    Returns:
        True if the model is a valid LLM, False otherwise
    """
    if not model_id:
        return False
    if any(pattern in model_id.lower() for pattern in NON_LLM_PATTERNS):
        return False
    if not supports_streaming:
        return False
    return True


def generate_bedrock_display_name(model_id: str) -> str:
    """Generate a human-friendly display name for a Bedrock model ID.

    Examples:
        "anthropic.claude-3-5-sonnet-20241022-v2:0" → "Claude 3.5 Sonnet v2"
        "us.anthropic.claude-3-5-sonnet-..." → "Claude 3.5 Sonnet (us)"
        "meta.llama3-70b-instruct-v1:0" → "Llama 3 70B Instruct"
    """
    # Check for region prefix (us., eu., global., etc.)
    region = None
    if "." in model_id:
        parts = model_id.split(".", 1)
        if parts[0] in ("us", "eu", "global", "ap", "apac"):
            region = parts[0]
            model_id = parts[1]

    # Remove provider prefix (anthropic., meta., amazon., etc.)
    if "." in model_id:
        model_id = model_id.split(".", 1)[1]

    # Remove version suffix (:0, :1, etc.) and date stamps
    model_id = re.sub(r":\d+$", "", model_id)
    model_id = re.sub(r"-\d{8}-v\d+", "", model_id)  # -20241022-v2
    model_id = re.sub(r"-v\d+:\d+$", "", model_id)  # -v1:0
    model_id = re.sub(r"-v\d+$", "", model_id)  # -v1

    # Convert to display name
    display_name = model_id.replace("-", " ").replace("_", " ")

    # Apply proper casing for known models
    display_lower = display_name.lower()
    for key, proper_name in BEDROCK_MODEL_NAME_MAPPINGS.items():
        if key in display_lower:
            # Find and replace with proper casing
            pattern = re.compile(re.escape(key), re.IGNORECASE)
            display_name = pattern.sub(proper_name, display_name)
            break

    # Clean up version numbers (e.g., "3 5" -> "3.5")
    display_name = re.sub(r"(\d) (\d)", r"\1.\2", display_name)

    # Title case and clean up
    words = display_name.split()
    result_words = []
    for word in words:
        if word.lower() in BEDROCK_MODEL_NAME_MAPPINGS:
            result_words.append(BEDROCK_MODEL_NAME_MAPPINGS[word.lower()])
        elif word.isdigit() or re.match(r"^\d+[bBkKmM]?$", word):
            result_words.append(word.upper() if word[-1:].lower() in "bkm" else word)
        elif word.lower() in ("instruct", "chat", "pro", "lite", "mini", "premier"):
            result_words.append(word.title())
        else:
            result_words.append(word.title() if not word[0].isupper() else word)

    display_name = " ".join(result_words)

    # Add region suffix if present
    if region:
        display_name = f"{display_name} ({region})"

    return display_name


def generate_ollama_display_name(model_name: str) -> str:
    """Generate a human-friendly display name for an Ollama model.

    Examples:
        "llama3:latest" → "Llama 3"
        "llama3.3:70b" → "Llama 3.3 70B"
        "qwen2.5:7b" → "Qwen 2.5 7B"
        "mistral:latest" → "Mistral"
        "deepseek-r1:14b" → "DeepSeek R1 14B"
        "gemma4:e4b" → "Gemma 4 E4B"
        "deepseek-v3.1:671b-cloud" → "DeepSeek V3.1 671B Cloud"
        "qwen3-vl:235b-instruct-cloud" → "Qwen 3-vl 235B Instruct Cloud"
    """
    # Split into base name and tag
    if ":" in model_name:
        base, tag = model_name.rsplit(":", 1)
    else:
        base, tag = model_name, ""

    # Try to match known model families and apply proper casing
    display_name = base
    base_lower = base.lower()
    for key, proper_name in OLLAMA_MODEL_NAME_MAPPINGS.items():
        if base_lower.startswith(key):
            # Replace the matched part with proper casing, keep the rest
            suffix = base[len(key) :]
            # Handle version numbers like "3", "3.3", "2.5"
            if suffix and suffix[0].isdigit():
                suffix = " " + suffix
            # Handle dashes like "-r1", "-coder"
            elif suffix.startswith("-"):
                suffix = " " + suffix[1:].title()
            display_name = proper_name + suffix
            break
    else:
        # Default: Title case with dashes converted to spaces
        display_name = base.replace("-", " ").title()

    # Process tag (skip "latest")
    if tag and tag.lower() != "latest":
        # Check for size prefix like "7b", "70b", optionally followed by modifiers
        size_match = re.match(r"^(\d+(?:\.\d+)?[bBmM])(-.+)?$", tag)
        if size_match:
            size = size_match.group(1).upper()
            remainder = size_match.group(2)
            if remainder:
                # Format modifiers like "-cloud", "-instruct-cloud"
                modifiers = " ".join(
                    p.title() for p in remainder.strip("-").split("-") if p
                )
                display_name = f"{display_name} {size} {modifiers}"
            else:
                display_name = f"{display_name} {size}"
        else:
            # Non-size tags like "e4b", "q4_0", "fp16", "cloud"
            display_name = f"{display_name} {tag.upper()}"

    return display_name


def strip_openrouter_vendor_prefix(display_name: str, model_id: str) -> str:
    """Strip redundant vendor prefix from OpenRouter display names.

    OpenRouter returns names like "Microsoft: Phi 4" but we already group
    by vendor, so strip the prefix to avoid redundancy.

    Examples:
        ("Microsoft: Phi 4", "microsoft/phi-4") → "Phi 4"
        ("Mistral: Mixtral 8x7B Instruct", "mistralai/mixtral-8x7b") → "Mixtral 8x7B Instruct"
        ("Claude 3.5 Sonnet", "anthropic/claude-3.5-sonnet") → "Claude 3.5 Sonnet" (no prefix)
    """
    # Extract vendor from model ID (first part before "/")
    if "/" not in model_id:
        return display_name

    vendor_from_id = model_id.split("/")[0].lower()

    # Check if display name starts with "Vendor: " pattern
    if ": " in display_name:
        prefix, rest = display_name.split(": ", 1)
        # Normalize both for comparison (remove spaces, dashes, underscores)
        prefix_normalized = prefix.lower().replace(" ", "").replace("-", "")
        vendor_normalized = vendor_from_id.replace("-", "").replace("_", "")

        # Match if prefix matches vendor (handles "Mistral" vs "mistralai", etc.)
        if (
            prefix_normalized == vendor_normalized
            or prefix_normalized.startswith(vendor_normalized)
            or vendor_normalized.startswith(prefix_normalized)
        ):
            return rest

    return display_name


# Reasoning model patterns for OpenRouter
REASONING_MODEL_PATTERNS = frozenset(
    {
        "o1",
        "o3",
        "o4",
        "gpt-5",
        "thinking",
        "reason",
        "deepseek-r1",
        "qwq",
    }
)


def is_reasoning_model(model_id: str, display_name: str) -> bool:
    """Check if a model is a reasoning/thinking model based on its ID or name.

    Used for OpenRouter and other dynamic providers where we need to infer
    reasoning capability from model identifiers.

    TODO: unify with model_is_reasoning_model (onyx/llm/model_capabilities.py)
    behind a single infer_reasoning_support() helper so the dynamic-provider
    fetch endpoints and ModelConfigurationView.from_model don't each have to
    compose the cost-map lookup and this heuristic manually.
    """
    combined = f"{model_id} {display_name}".lower()
    return any(pattern in combined for pattern in REASONING_MODEL_PATTERNS)


def lm_studio_capability_enabled(value: object) -> bool:
    """Read one entry of an LM Studio `capabilities` object as a boolean.

    LM Studio reports a capability either as a plain boolean or as an options
    object, for example
    `{"allowed_options": ["off", "low", "high"], "default": "off"}`.
    An options object means the model supports the capability, unless "off" is
    the only allowed option.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, dict):
        allowed_options = value.get("allowed_options")
        if isinstance(allowed_options, list):
            return any(str(option).lower() != "off" for option in allowed_options)
        return True
    if isinstance(value, str):
        return value.lower() not in {"", "off", "false", "none"}
    return bool(value)


def extract_base_model_name(model: str) -> str | None:
    """Extract base model name by removing date suffixes.

    Returns None if no date suffix was found.
    """
    patterns = [
        r"-\d{8}$",  # -20250929
        r"-\d{4}-\d{2}-\d{2}$",  # -2024-08-06
        r"@\d{8}$",  # @20250219
    ]
    for pattern in patterns:
        if re.search(pattern, model):
            return re.sub(pattern, "", model)
    return None


def should_filter_as_dated_duplicate(
    model_name: str, all_model_names: set[str]
) -> bool:
    """Check if this model is a dated variant and a non-dated version exists."""
    base = extract_base_model_name(model_name)
    if base and base in all_model_names:
        return True
    return False


_VOICE_FLOWS = frozenset({LLMModelFlowType.STT, LLMModelFlowType.TTS})


def filter_model_configurations(
    model_configurations: list,
    provider: str,
    use_stored_display_name: bool = False,
    custom_config: dict[str, str] | None = None,
    deployment_name: str | None = None,
    include_image_generation: bool = False,
    include_voice: bool = False,
) -> list:
    """Filter out dated duplicate models from configurations.

    Args:
        model_configurations: List of ModelConfiguration DB models
        provider: The provider name (e.g., "openai", "anthropic")
        use_stored_display_name: If True, prefer the display_name stored in the
            DB over LiteLLM enrichments. Set for custom-config providers.
        custom_config: The provider's custom config, which for a gateway holds
            the admin-selected API surface.
        deployment_name: The provider-level deployment alias (e.g. Azure AI
            Foundry), which is the string actually sent to LiteLLM when a
            model's own name doesn't carry its identity.
        include_image_generation: Keep image-only models (the admin page);
            otherwise they stay out of chat-side lists.
        include_voice: Keep speech-to-text and text-to-speech models (the
            admin page); otherwise they stay out of chat-side lists.

    Returns:
        List of ModelConfigurationView objects with duplicate models removed
    """
    from onyx.server.manage.llm.models import ModelConfigurationView

    def is_voice_only(mc: ModelConfiguration) -> bool:
        flows = set(mc.llm_model_flow_types)
        return bool(flows & _VOICE_FLOWS) and not flows - _VOICE_FLOWS

    # Voice models show only on the admin pages, never in chat-side lists.
    voice_configs = [mc for mc in model_configurations if is_voice_only(mc)]
    model_configurations = [mc for mc in model_configurations if not is_voice_only(mc)]

    def is_image_only(mc: ModelConfiguration) -> bool:
        flows = mc.llm_model_flow_types
        return (
            LLMModelFlowType.IMAGE_GENERATION in flows
            and LLMModelFlowType.CHAT not in flows
        )

    # Image models are linked one by one, so a dated one is never a duplicate.
    all_model_names = {mc.name for mc in model_configurations if not is_image_only(mc)}

    filtered_configs = []
    for model_configuration in model_configurations:
        if is_image_only(model_configuration):
            if not include_image_generation:
                continue
        # Skip dated duplicates when non-dated version exists
        elif should_filter_as_dated_duplicate(
            model_configuration.name, all_model_names
        ):
            continue
        filtered_configs.append(
            ModelConfigurationView.from_model(
                model_configuration,
                provider,
                use_stored_display_name=use_stored_display_name,
                custom_config=custom_config,
                deployment_name=deployment_name,
            )
        )

    if include_voice:
        filtered_configs.extend(
            ModelConfigurationView.from_model(
                model_configuration,
                provider,
                use_stored_display_name=use_stored_display_name,
                custom_config=custom_config,
                deployment_name=deployment_name,
            )
            for model_configuration in voice_configs
        )

    return filtered_configs


def extract_vendor_from_model_name(model_name: str, provider: str) -> str | None:
    """Extract vendor from model name for aggregator providers.

    Examples:
        - OpenRouter: "anthropic/claude-3-5-sonnet" → "Anthropic"
        - Bedrock: "anthropic.claude-3-5-sonnet-..." → "Anthropic"
        - Bedrock: "us.anthropic.claude-..." → "Anthropic"
        - Ollama: "llama3:70b" → "Meta"
        - Ollama: "qwen2.5:7b" → "Alibaba"
    """
    if provider in (LlmProviderNames.OPENROUTER, LlmProviderNames.BIFROST):
        # Format: "vendor/model-name" e.g., "anthropic/claude-3-5-sonnet"
        if "/" in model_name:
            vendor_key = model_name.split("/")[0].lower()
            return PROVIDER_DISPLAY_NAMES.get(vendor_key, vendor_key.title())

    elif provider == LlmProviderNames.BEDROCK:
        # Format: "vendor.model-name" or "region.vendor.model-name"
        parts = model_name.split(".")
        if len(parts) >= 2:
            # Check if first part is a region (us, eu, global, etc.)
            if parts[0] in ("us", "eu", "global", "ap", "apac"):
                vendor_key = parts[1].lower() if len(parts) > 2 else parts[0].lower()
            else:
                vendor_key = parts[0].lower()
            return PROVIDER_DISPLAY_NAMES.get(vendor_key, vendor_key.title())

    elif provider == LlmProviderNames.OLLAMA_CHAT:
        # Format: "model-name:tag" e.g., "llama3:70b", "qwen2.5:7b"
        # Extract base name (before colon)
        base_name = model_name.split(":")[0].lower()
        # Match against known model prefixes
        for prefix, vendor in OLLAMA_MODEL_TO_VENDOR.items():
            if base_name.startswith(prefix):
                return vendor
        # Fallback: capitalize the base name as vendor
        return base_name.split("-")[0].title()

    elif provider == LlmProviderNames.LM_STUDIO:
        # LM Studio model IDs can be paths like "publisher/model-name"
        # or simple names. Use MODEL_PREFIX_TO_VENDOR for matching.

        model_lower = model_name.lower()
        # Check for slash-separated vendor prefix first
        if "/" in model_lower:
            vendor_key = model_lower.split("/")[0]
            return PROVIDER_DISPLAY_NAMES.get(vendor_key, vendor_key.title())
        # Fallback to model prefix matching
        for prefix, vendor in MODEL_PREFIX_TO_VENDOR.items():
            if model_lower.startswith(prefix):
                return PROVIDER_DISPLAY_NAMES.get(vendor, vendor.title())
        return None

    return None


def is_non_chat_model(model_name: str) -> bool:
    """Should this model stay out of chat-model listings (embedding, rerank,
    image, audio, ...)?"""
    from onyx.llm.model_catalog import is_non_chat_model_name

    return is_non_chat_model_name(model_name)
