from datetime import datetime, timezone

import pytest

from onyx.llm.well_known_providers.auto_update_models import (
    LLMProviderRecommendation,
    LLMRecommendations,
)
from onyx.llm.well_known_providers.constants import (
    OLLAMA_PROVIDER_NAME,
    OPENAI_PROVIDER_NAME,
    VERTEXAI_PROVIDER_NAME,
)
from onyx.llm.well_known_providers.llm_provider_options import (
    model_configurations_for_provider,
    starter_display_name,
)
from onyx.llm.well_known_providers.models import SimpleKnownModel
from onyx.server.manage.llm.utils import generate_ollama_display_name


def test_get_visible_models_dedupes_default_and_prefers_display_name() -> None:
    # The default is repeated in additional_visible_models (where it carries a
    # display name); get_visible_models must return it once, with the name.
    recommendations = LLMRecommendations(
        version="test",
        updated_at=datetime.now(timezone.utc),
        providers={
            "anthropic": LLMProviderRecommendation(
                default_model=SimpleKnownModel(name="claude-opus-4-8"),
                additional_visible_models=[
                    SimpleKnownModel(
                        name="claude-opus-4-8", display_name="Claude Opus 4.8"
                    ),
                    SimpleKnownModel(
                        name="claude-sonnet-4-6", display_name="Claude Sonnet 4.6"
                    ),
                ],
            )
        },
    )

    visible = recommendations.get_visible_models("anthropic")

    assert [(m.name, m.display_name) for m in visible] == [
        ("claude-opus-4-8", "Claude Opus 4.8"),
        ("claude-sonnet-4-6", "Claude Sonnet 4.6"),
    ]


def _build_recommendations(
    provider_name: str, visible_model_names: list[str]
) -> LLMRecommendations:
    return LLMRecommendations(
        version="test",
        updated_at=datetime.now(timezone.utc),
        providers={
            provider_name: LLMProviderRecommendation(
                default_model=SimpleKnownModel(name=visible_model_names[0]),
                additional_visible_models=[
                    SimpleKnownModel(name=model_name)
                    for model_name in visible_model_names[1:]
                ],
            )
        },
    )


def test_model_configurations_vertex_are_sorted_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "onyx.llm.well_known_providers.llm_provider_options.fetch_models_for_provider",
        lambda _provider_name: ["zeta-model", "alpha-model", "Beta-model"],
    )
    monkeypatch.setattr(
        "onyx.llm.well_known_providers.llm_provider_options.get_max_input_tokens",
        lambda _model_name, _provider_name: None,
    )
    monkeypatch.setattr(
        "onyx.llm.well_known_providers.llm_provider_options.model_supports_image_input",
        lambda _model_name, _provider_name: False,
    )

    recommendations = _build_recommendations(
        VERTEXAI_PROVIDER_NAME, ["gamma-model", "alpha-model"]
    )

    model_configurations = model_configurations_for_provider(
        VERTEXAI_PROVIDER_NAME, recommendations
    )

    assert [model.name for model in model_configurations] == [
        "alpha-model",
        "Beta-model",
        "gamma-model",
        "zeta-model",
    ]
    assert [model.is_enabled for model in model_configurations] == [
        True,
        False,
        True,
        False,
    ]


def test_model_configurations_carry_display_name_and_dedupe_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The default is repeated in additional_visible_models (where it carries a
    # display name); the result must be deduped and carry that display name.
    monkeypatch.setattr(
        "onyx.llm.well_known_providers.llm_provider_options.fetch_models_for_provider",
        lambda _provider_name: [],
    )
    monkeypatch.setattr(
        "onyx.llm.well_known_providers.llm_provider_options.get_max_input_tokens",
        lambda _model_name, _provider_name: None,
    )
    monkeypatch.setattr(
        "onyx.llm.well_known_providers.llm_provider_options.model_supports_image_input",
        lambda _model_name, _provider_name: False,
    )

    recommendations = LLMRecommendations(
        version="test",
        updated_at=datetime.now(timezone.utc),
        providers={
            "anthropic": LLMProviderRecommendation(
                default_model=SimpleKnownModel(name="claude-opus-4-8"),
                additional_visible_models=[
                    SimpleKnownModel(
                        name="claude-opus-4-8", display_name="Claude Opus 4.8"
                    ),
                    SimpleKnownModel(
                        name="claude-sonnet-4-6", display_name="Claude Sonnet 4.6"
                    ),
                ],
            )
        },
    )

    model_configurations = model_configurations_for_provider(
        "anthropic", recommendations
    )

    assert [m.name for m in model_configurations] == [
        "claude-opus-4-8",
        "claude-sonnet-4-6",
    ]
    by_name = {m.name: m for m in model_configurations}
    # A catalog model has no saved name, only its starter.
    assert by_name["claude-opus-4-8"].display_name is None
    assert by_name["claude-opus-4-8"].starter_display_name == "Claude Opus 4.8"
    assert all(m.is_enabled for m in model_configurations)
    # Only the config's default model is flagged as the recommended default.
    assert by_name["claude-opus-4-8"].is_recommended_default is True
    assert by_name["claude-sonnet-4-6"].is_recommended_default is False


def test_model_configurations_non_vertex_preserve_provider_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "onyx.llm.well_known_providers.llm_provider_options.fetch_models_for_provider",
        lambda _provider_name: ["model-b", "model-a"],
    )
    monkeypatch.setattr(
        "onyx.llm.well_known_providers.llm_provider_options.get_max_input_tokens",
        lambda _model_name, _provider_name: None,
    )
    monkeypatch.setattr(
        "onyx.llm.well_known_providers.llm_provider_options.model_supports_image_input",
        lambda _model_name, _provider_name: False,
    )

    recommendations = _build_recommendations(
        OPENAI_PROVIDER_NAME, ["model-c", "model-a"]
    )

    model_configurations = model_configurations_for_provider(
        OPENAI_PROVIDER_NAME, recommendations
    )

    assert [
        model.name
        for model in model_configurations
        if not (model.supports_stt or model.supports_tts)
    ] == [
        "model-b",
        "model-a",
        "model-c",
    ]


@pytest.mark.parametrize(
    "model_name",
    [
        "llama3:8b-instruct-q4_K_M",
        "llama3:8b-instruct-q8_0",
        "gemma4:e4b",
        "gemma4:e2b",
        "qwen3-vl:235b-instruct-cloud",
        "glm-4.6:cloud",
        "mistral:latest",
    ],
)
def test_ollama_starter_name_matches_fetched_model_name(model_name: str) -> None:
    """Models without a saved name must retain the same tag information."""
    recommendations = LLMRecommendations(
        version="test", updated_at=datetime.now(timezone.utc), providers={}
    )
    assert starter_display_name(
        OLLAMA_PROVIDER_NAME, model_name, recommendations
    ) == generate_ollama_display_name(model_name)


def test_curated_ollama_starter_name_still_wins() -> None:
    model_name = "llama3:8b-instruct-q4_K_M"
    recommendations = LLMRecommendations(
        version="test",
        updated_at=datetime.now(timezone.utc),
        providers={
            OLLAMA_PROVIDER_NAME: LLMProviderRecommendation(
                default_model=SimpleKnownModel(
                    name=model_name, display_name="Curated model name"
                ),
                additional_visible_models=[],
            )
        },
    )
    assert (
        starter_display_name(OLLAMA_PROVIDER_NAME, model_name, recommendations)
        == "Curated model name"
    )
