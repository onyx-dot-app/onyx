"""
LiteLLM Model Name Parser

Parses LiteLLM model strings and returns structured metadata for UI display.
All metadata comes from the vendored model catalog (onyx.llm.model_catalog)
plus the Onyx-owned fields in model_metadata_enrichments.json.

Enrichment fields:
- display_name: Human-friendly name (e.g., "Claude 3.5 Sonnet")
- model_vendor: The company that made the model (anthropic, openai, meta, etc.)
- model_version: Version string (e.g., "20241022-v2:0", "v1:0")

The parser only extracts provider and region from the model key - everything
else comes from the catalog and enrichments.
"""

import re
from functools import lru_cache

from pydantic import BaseModel

from onyx.llm.constants import (
    AGGREGATOR_PROVIDERS,
    HYPHENATED_MODEL_NAMES,
    MODEL_PREFIX_TO_VENDOR,
    OLLAMA_MODEL_NAME_MAPPINGS,
    PROVIDER_DISPLAY_NAMES,
    VENDOR_BRAND_NAMES,
    LlmProviderNames,
)


class ParsedModelName(BaseModel):
    """Structured representation of a parsed LiteLLM model name."""

    raw_name: str  # Original: "bedrock/anthropic.claude-3-5-sonnet-20241022-v2:0"
    provider: str  # "bedrock", "azure", "openai", etc. (the API route)
    vendor: str | None = None  # Display-cased: "Anthropic", "OpenAI", "Meta", etc.
    version: str | None = None  # From enrichment: "20241022-v2:0", "v1:0", etc.
    region: str | None = None  # Extracted: "us", "eu", or None
    display_name: str  # From enrichment: "Claude 3.5 Sonnet"
    provider_display_name: str  # Generated: "Claude (Bedrock - Anthropic)"


def _get_model_info(model_key: str) -> dict:
    """Get model info from the rendered model catalog map."""
    from onyx.llm.model_capabilities import get_model_map

    model_map = get_model_map()

    # Try exact key first
    info = model_map.get(model_key)
    if info:
        return info

    # Try without provider prefix (e.g., "bedrock/anthropic.claude-..." -> "anthropic.claude-...")
    if "/" in model_key:
        return model_map.get(model_key.split("/", 1)[-1], {})

    return {}


def _extract_provider(model_key: str) -> str:
    """Extract provider from model key prefix."""
    from onyx.llm.model_capabilities import get_model_map

    if "/" in model_key:
        return model_key.split("/")[0]

    info = get_model_map().get(model_key, {})
    litellm_provider = info.get("litellm_provider", "")

    if litellm_provider:
        if litellm_provider.startswith(LlmProviderNames.VERTEX_AI):
            return LlmProviderNames.VERTEX_AI
        return litellm_provider

    return "unknown"


def _extract_region(model_key: str) -> str | None:
    """Extract region from model key (e.g., us., eu., apac. prefix)."""
    base = model_key.split("/")[-1].lower()

    for prefix in ["us.", "eu.", "apac.", "global.", "us-gov."]:
        if base.startswith(prefix):
            return prefix.rstrip(".")

    return None


def _format_name(name: str | None) -> str:
    """Format provider or vendor name with proper capitalization."""
    if not name:
        return "Unknown"
    return PROVIDER_DISPLAY_NAMES.get(name.lower(), name.replace("_", " ").title())


def _infer_vendor_from_model_name(model_name: str) -> str | None:
    """
    Infer vendor from model name patterns when enrichment data is missing.

    Uses MODEL_PREFIX_TO_VENDOR mapping to match model name prefixes.
    Returns lowercase vendor name for consistency with enrichment data.

    Examples:
        "gemini-3-flash-preview" → "google"
        "claude-3-5-sonnet" → "anthropic"
        "llama-3.1-70b" → "meta"
    """
    try:
        base_name = model_name.split("/")[-1].lower()

        # Try to match against known prefixes (sorted by length to match longest first)
        for prefix in sorted(MODEL_PREFIX_TO_VENDOR.keys(), key=len, reverse=True):
            if base_name.startswith(prefix):
                return MODEL_PREFIX_TO_VENDOR[prefix]
    except Exception:
        pass

    return None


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
    if ":" in model_name:
        base, tag = model_name.rsplit(":", 1)
    else:
        base, tag = model_name, ""

    display_name = base
    base_lower = base.lower()
    for key, proper_name in OLLAMA_MODEL_NAME_MAPPINGS.items():
        if base_lower.startswith(key):
            # Replace the matched part with proper casing, keep the rest
            suffix = base[len(key) :]
            if suffix and suffix[0].isdigit():
                suffix = " " + suffix
            elif suffix.startswith("-"):
                suffix = " " + suffix[1:].title()
            display_name = proper_name + suffix
            break
    else:
        display_name = base.replace("-", " ").title()

    if tag and tag.lower() != "latest":
        size_match = re.match(r"^(\d+(?:\.\d+)?[bBmM])(-.+)?$", tag)
        if size_match:
            size = size_match.group(1).upper()
            remainder = size_match.group(2)
            if remainder:
                modifiers = " ".join(
                    p.title() for p in remainder.strip("-").split("-") if p
                )
                display_name = f"{display_name} {size} {modifiers}"
            else:
                display_name = f"{display_name} {size}"
        else:
            display_name = f"{display_name} {tag.upper()}"

    return display_name


def _generate_display_name_from_model(model_name: str) -> str:
    """
    Generate a human-friendly display name from a model identifier.

    Used as fallback when the model is not in enrichment data.
    Cleans up the raw model name by removing provider prefixes and
    formatting version numbers nicely.

    Examples:
        "vertex_ai/gemini-3-flash-preview" → "Gemini 3 Flash Preview"
        "gemini-2.5-pro-exp-03-25" → "Gemini 2.5 Pro"
        "claude-3-5-sonnet-20241022" → "Claude 3.5 Sonnet"
        "gpt-oss:120b" → "GPT-OSS 120B" (hyphenated exception)
        "gpt-6-luna" → "GPT-6 Luna" (GPT- brand prefix kept)
    """
    try:
        base_name = model_name.split("/")[-1]

        size_suffix = ""
        if ":" in base_name:
            base_name, tag = base_name.rsplit(":", 1)
            # Keep size tags like "14b", "70b", "120b"
            if re.match(r"^\d+[bBmM]$", tag):
                size_suffix = f" {tag.upper()}"

        # Check if this is a hyphenated model that should keep its format
        base_name_lower = base_name.lower()
        for hyphenated in HYPHENATED_MODEL_NAMES:
            if base_name_lower.startswith(hyphenated):
                # Keep the hyphenated prefix, uppercase it
                return hyphenated.upper() + size_suffix

        cleaned = base_name
        cleaned = re.sub(r"[-@]\d{4}-?\d{2}-?\d{2}", "", cleaned)
        cleaned = re.sub(r"-exp-\d{2}-\d{2}", "", cleaned)
        cleaned = re.sub(r"-v\d+$", "", cleaned)

        # GPT models keep the "GPT-" brand prefix, with the hyphen bound to the
        # version token (e.g., "gpt-6-luna" → "GPT-6 Luna")
        gpt_prefix = ""
        if base_name_lower.startswith("gpt-"):
            gpt_prefix = "GPT-"
            cleaned = cleaned[len(gpt_prefix) :]

        cleaned = cleaned.replace("-", " ").replace("_", " ")

        # Clean up version numbers: "3 5" → "3.5", "2 5" → "2.5"
        # But only for single digits that look like version numbers
        cleaned = re.sub(r"(\d) (\d)(?!\d)", r"\1.\2", cleaned)

        words = cleaned.split()
        result_words = []
        for i, word in enumerate(words):
            if gpt_prefix and i == 0 and re.match(r"^\d", word):
                # Version tokens like "4o" or "4.1" keep their casing after "GPT-"
                result_words.append(word)
            elif word.isdigit() or re.match(r"^\d+\.?\d*$", word):
                # Keep numbers as-is
                result_words.append(word)
            elif word.lower() in ("pro", "lite", "mini", "flash", "preview", "ultra"):
                result_words.append(word.title())
            else:
                result_words.append(word.title())

        return gpt_prefix + " ".join(result_words) + size_suffix
    except Exception:
        return model_name


def _generate_provider_display_name(provider: str, vendor: str | None) -> str:
    """
    Generate provider display name with model brand and vendor info.

    Examples:
        - Direct OpenAI: "GPT (OpenAI)"
        - Bedrock via Anthropic: "Claude (Bedrock - Anthropic)"
        - Vertex AI via Google: "Gemini (Vertex AI - Google)"
    """
    provider_nice = _format_name(provider)
    vendor_nice = _format_name(vendor) if vendor else None
    brand = VENDOR_BRAND_NAMES.get(vendor.lower()) if vendor else None

    # For aggregator providers, show: Brand (Provider - Vendor)
    if provider.lower() in AGGREGATOR_PROVIDERS:
        if brand and vendor_nice:
            return f"{brand} ({provider_nice} - {vendor_nice})"
        elif vendor_nice:
            return f"{provider_nice} - {vendor_nice}"
        return provider_nice

    if brand:
        return f"{brand} ({provider_nice})"

    return provider_nice


@lru_cache(maxsize=1024)
def parse_litellm_model_name(raw_name: str) -> ParsedModelName:
    """
    Parse a LiteLLM model string into structured data.

    Metadata comes from enrichment when available, with fallback logic
    for models not in the enrichment data.

    Args:
        raw_name: The LiteLLM model string

    Returns:
        ParsedModelName with all components from enrichment or fallback
    """
    model_info = _get_model_info(raw_name)

    provider = _extract_provider(raw_name)
    region = _extract_region(raw_name)

    vendor = model_info.get("model_vendor") or _infer_vendor_from_model_name(raw_name)
    version = model_info.get("model_version")
    display_name = model_info.get("display_name")
    if not display_name:
        if provider in (LlmProviderNames.OLLAMA, LlmProviderNames.OLLAMA_CHAT):
            # The fetched model names and fallback names must keep the same
            # tag information when there is no curated name.
            display_name = generate_ollama_display_name(
                raw_name.removeprefix(f"{provider}/")
            )
        else:
            display_name = _generate_display_name_from_model(raw_name)

    provider_display_name = _generate_provider_display_name(provider, vendor)

    return ParsedModelName(
        raw_name=raw_name,
        provider=provider,
        vendor=_format_name(vendor) if vendor else None,
        version=version,
        region=region,
        display_name=display_name,
        provider_display_name=provider_display_name,
    )
