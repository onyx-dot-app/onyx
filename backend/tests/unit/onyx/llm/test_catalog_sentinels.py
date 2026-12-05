"""Sentinel assertions over the vendored model catalog.

These pin the fields and coverage the runtime depends on. They run on every
PR — including the weekly sync PR — so an upstream schema change or a source
dropping data turns the sync red before it merges rather than degrading
pricing/capability answers silently.
"""

from pathlib import Path

import pytest

from onyx.llm import model_catalog
from onyx.llm.constants import LlmProviderNames
from onyx.llm.model_capabilities import (
    catalog_model_supports_image_input,
    find_model_obj,
    get_llm_max_output_tokens,
    get_model_map,
    llm_max_input_tokens,
    model_is_reasoning_model,
)
from onyx.llm.well_known_providers.llm_provider_options import (
    get_anthropic_model_names,
    get_openai_model_names,
    get_vertexai_model_names,
)

_PRICE_TABLE_DIR = Path(model_catalog.__file__).parent / "price_table"

# Providers whose absence would break core product surfaces.
_REQUIRED_PROVIDERS = {
    LlmProviderNames.OPENAI,
    LlmProviderNames.ANTHROPIC,
    LlmProviderNames.VERTEX_AI,
    LlmProviderNames.BEDROCK,
    LlmProviderNames.OPENROUTER,
    LlmProviderNames.AZURE,
}


def test_required_providers_present() -> None:
    missing = _REQUIRED_PROVIDERS - set(model_catalog.provider_names())
    assert not missing, f"catalog is missing provider sections: {missing}"


def test_every_catalog_file_is_a_known_provider() -> None:
    """A file the provider map doesn't know about would load but never be
    reachable — catch orphan sections from a stale PROVIDER_MAP."""
    files = {
        p.stem for p in _PRICE_TABLE_DIR.glob("*.json") if not p.stem.startswith("_")
    }
    assert files <= set(model_catalog.provider_names()), (
        f"catalog files with no provider entry: {files - set(model_catalog.provider_names())}"
    )


def test_chat_pricing_sentinel() -> None:
    """The flagship Anthropic model must carry full token pricing — input,
    output, and both cache buckets. If upstream drops a field this fails."""
    cost = model_catalog.find_model_cost(
        LlmProviderNames.ANTHROPIC, "claude-sonnet-4-5"
    )
    assert cost is not None
    assert cost["input"] == pytest.approx(3.0)
    assert cost["output"] == pytest.approx(15.0)
    assert cost.get("cache_read") is not None
    assert cost.get("cache_write") is not None


def test_litellm_merge_sentinels() -> None:
    """Fields only the litellm merge supplies — if the merge's schema guard
    regresses or litellm drops them, these catch it."""
    sonnet = model_catalog.find_model_entry(
        LlmProviderNames.ANTHROPIC, "claude-sonnet-4-5"
    )
    assert sonnet is not None
    assert sonnet.get("mode") == "chat"
    # Anthropic's 1h cache-write premium — litellm is the only public source.
    assert sonnet["cost"].get("cache_write_above_1hr") is not None

    # Per-image pricing only exists via litellm's per-unit cost fields.
    dalle = model_catalog.find_model_cost(LlmProviderNames.OPENAI, "dall-e-3")
    assert dalle is not None
    assert dalle.get("image") or dalle.get("image_input")


def test_alias_resolution_sentinels() -> None:
    """Provider-specific id formats must keep resolving."""
    bedrock = model_catalog.find_model_entry(
        LlmProviderNames.BEDROCK, "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
    )
    assert bedrock is not None, "bedrock region-prefix alias stopped resolving"
    assert bedrock.get("cost")

    vertex = model_catalog.find_model_entry(
        LlmProviderNames.VERTEX_AI, "claude-sonnet-4-5@20250929"
    )
    assert vertex is not None, "vertex @-revision alias stopped resolving"


def test_mode_filter_keeps_picklists_chat_only() -> None:
    """Non-chat models (image, realtime, transcription) must not leak into
    chat picklists — regression guard for the iter_models(mode=...) filter."""
    all_models = model_catalog.iter_models(LlmProviderNames.OPENAI)
    chat_models = model_catalog.iter_models(LlmProviderNames.OPENAI, mode="chat")
    assert len(all_models) > len(chat_models), (
        "expected non-chat entries in the openai section"
    )
    assert "dall-e-3" in all_models
    assert "dall-e-3" not in chat_models


def test_picklist_models_are_priced() -> None:
    """Every model shown in a curated picklist must resolve to priced catalog
    data — an unpriced picklist entry means a user-visible model bills $0."""
    picklists = {
        LlmProviderNames.OPENAI: get_openai_model_names(),
        LlmProviderNames.ANTHROPIC: get_anthropic_model_names(),
        LlmProviderNames.VERTEX_AI: get_vertexai_model_names(),
    }
    for provider, names in picklists.items():
        assert names, f"{provider} picklist is empty"
        for name in names:
            cost = model_catalog.find_model_cost(provider, name)
            assert cost is not None and cost.get("input") is not None, (
                f"{provider} picklist model {name!r} has no catalog pricing"
            )


def test_local_providers_bill_zero() -> None:
    """Self-hosted runtimes have no API bill — a cross-provider pricing leak
    would charge local inference at hosted rates."""
    assert model_catalog.find_model_cost("ollama_chat", "llama3.1") is None
    assert model_catalog.find_model_cost("lm_studio", "qwen") is None


def test_embedding_detection_uses_mode() -> None:
    """Embedding detection must use the catalog's mode field, not just the
    name heuristic — a missing mode silently misclassifies."""
    assert model_catalog.resolve_model_mode("text-embedding-3-large") == "embedding"
    assert model_catalog.resolve_model_mode("gpt-6-sol") == "chat"


def test_uncataloged_name_falls_back_to_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A custom model with no catalog entry must stay in chat listings."""
    monkeypatch.setattr(model_catalog, "build_model_map", dict)
    assert model_catalog.resolve_model_mode("my-custom-local-model-v1") == "chat"
    assert (
        model_catalog.resolve_model_mode("my-custom-text-embedding-v1") == "embedding"
    )


def test_image_generation_models_skip_pruned_and_dated_snapshots() -> None:
    models = model_catalog.iter_image_generation_models(LlmProviderNames.OPENAI)
    assert "gpt-image-2.5-flare" in models
    assert "gpt-image-2" not in models  # deprecated upstream
    assert "gpt-image-1" not in models
    assert "dall-e-3" not in models
    assert "gpt-image-2-2026-04-21" not in models
    assert "gpt-image-1.5" not in models
    assert "gpt-image-1.5-2025-12-16" not in models
    assert all("/" not in model for model in models)


def test_image_generation_models_skip_bedrock_end_of_life_models() -> None:
    """Bedrock returns 404 for these models; the feed still lists them."""
    models = model_catalog.iter_image_generation_models(LlmProviderNames.BEDROCK)
    assert "stability.stable-image-core-v1:1" in models
    for retired in (
        "amazon.titan-image-generator-v1",
        "stability.sd3-large-v1:0",
        "stability.stable-image-core-v1:0",
        "stability.stable-image-ultra-v1:0",
    ):
        assert retired not in models


def test_is_recommended_image_model_follows_the_listing_provider() -> None:
    gateway = "custom_image_gateway"
    assert model_catalog.is_recommended_image_model(gateway, "gpt-image-2")
    assert not model_catalog.is_recommended_image_model(gateway, "dall-e-3")
    assert not model_catalog.is_recommended_image_model(
        gateway, "gpt-image-2-2026-04-21"
    )
    assert not model_catalog.is_recommended_image_model(
        LlmProviderNames.OPENAI, "dall-e-3"
    )
    assert model_catalog.is_recommended_image_model(gateway, "openai/gpt-image-2")
    assert not model_catalog.is_recommended_image_model(
        gateway, "openai/gpt-image-2-2026-04-21"
    )


def test_supplement_status_retires_listed_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "openai.json").write_text(
        '{"models": {"img-a": {"mode": "image_generation"}}}'
    )
    supplement = tmp_path / "_supplement.json"
    supplement.write_text('{"openai": {"models": {"img-a": {"status": "deprecated"}}}}')
    monkeypatch.setattr(model_catalog, "_CATALOG_DIR", tmp_path)
    monkeypatch.setattr(model_catalog, "_SUPPLEMENT_PATH", supplement)
    model_catalog._catalog.cache_clear()
    try:
        entry = model_catalog._catalog()["openai"]["models"]["img-a"]
        assert entry["status"] == "deprecated"
        assert entry["mode"] == "image_generation"
    finally:
        model_catalog._catalog.cache_clear()


def test_supplement_status_only_entry_is_not_added_as_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "openai.json").write_text('{"models": {}}')
    supplement = tmp_path / "_supplement.json"
    supplement.write_text('{"openai": {"models": {"img-a": {"status": "deprecated"}}}}')
    monkeypatch.setattr(model_catalog, "_CATALOG_DIR", tmp_path)
    monkeypatch.setattr(model_catalog, "_SUPPLEMENT_PATH", supplement)
    model_catalog._catalog.cache_clear()
    try:
        assert "img-a" not in model_catalog._catalog()["openai"]["models"]
    finally:
        model_catalog._catalog.cache_clear()


@pytest.mark.parametrize(
    "provider,model_name,max_input_tokens,max_output_tokens,supports_vision",
    [
        (LlmProviderNames.ANTHROPIC, "claude-fable-5-2", 1_000_000, 128_000, True),
        (LlmProviderNames.OPENROUTER, "qwen/qwen4-max", 1_000_000, 131_072, True),
    ],
)
def test_recommended_models_missing_upstream_resolve_from_supplement(
    provider: str,
    model_name: str,
    max_input_tokens: int,
    max_output_tokens: int,
    supports_vision: bool,
) -> None:
    """Recommended models the feed has not picked up yet must not fall back
    to the 32K default with vision and reasoning off."""
    model_map = get_model_map()
    entry = find_model_obj(model_map, provider, model_name, chat_only=True)
    assert entry is not None
    assert llm_max_input_tokens(model_map, model_name, provider) == max_input_tokens
    assert (
        get_llm_max_output_tokens(model_map, model_name, provider) == max_output_tokens
    )
    assert catalog_model_supports_image_input(model_name, provider) is supports_vision
    assert model_is_reasoning_model(model_name, provider) is True
    assert entry["supports_function_calling"] is True
    assert entry["supports_response_schema"] is True
    assert model_catalog.find_model_cost(provider, model_name) is not None
