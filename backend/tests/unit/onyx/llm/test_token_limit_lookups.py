"""Tests for the token-limit lookup helpers in `onyx.llm.model_capabilities`:
`llm_max_input_tokens`, `get_llm_max_output_tokens`, and `get_max_input_tokens`."""

from unittest.mock import patch

from onyx.configs.model_configs import GEN_AI_MODEL_FALLBACK_MAX_TOKENS
from onyx.llm.model_capabilities import (
    get_llm_max_output_tokens,
    get_max_input_tokens,
    llm_max_input_tokens,
)


def test_model_context_metadata_is_not_inferred_or_overwritten() -> None:
    """The rendered map carries a catalog entry's limits verbatim — no
    inferred or synthesized token fields."""
    from onyx.llm import model_catalog

    catalog = {
        "openai": {
            "models": {
                "gpt-6.1-sol": {
                    "name": "GPT-6.1 Sol",
                    "limit": {"context": 922000, "output": 128000},
                },
                "gpt-6-sol": {
                    "name": "GPT-6 Sol",
                    "limit": {"context": 1048000, "output": 128000},
                },
            },
            "aliases": {},
        }
    }
    with patch.object(model_catalog, "_catalog", return_value=catalog):
        model_catalog.build_model_map.cache_clear()
        try:
            model_map = model_catalog.build_model_map()
        finally:
            model_catalog.build_model_map.cache_clear()

    sol = model_map["openai/gpt-6.1-sol"]
    assert sol["max_input_tokens"] == 922000
    assert sol["max_output_tokens"] == 128000
    terra = model_map["openai/gpt-6-sol"]
    assert terra["max_input_tokens"] == 1048000
    assert terra["max_output_tokens"] == 128000
    assert "max_context_tokens" not in sol
    # Models absent from the catalog do not appear in the map.
    assert "gpt-6-luna" not in model_map


class TestLlmMaxInputTokens:
    def test_prefers_max_input_tokens(self) -> None:
        model_map = {
            "openai/gpt-6-astra": {"max_input_tokens": 128000, "max_tokens": 4096}
        }
        assert (
            llm_max_input_tokens(
                model_map=model_map,
                model_name="gpt-6-astra",
                model_provider="openai",
            )
            == 128000
        )

    def test_falls_back_to_max_tokens(self) -> None:
        model_map = {"openai/gpt-6-astra": {"max_tokens": 4096}}
        assert (
            llm_max_input_tokens(
                model_map=model_map,
                model_name="gpt-6-astra",
                model_provider="openai",
            )
            == 4096
        )

    def test_model_not_found_returns_fallback(self) -> None:
        assert (
            llm_max_input_tokens(
                model_map={},
                model_name="nonexistent",
                model_provider="openai",
            )
            == GEN_AI_MODEL_FALLBACK_MAX_TOKENS
        )

    def test_model_has_no_token_keys_returns_fallback(self) -> None:
        model_map = {"openai/gpt-6-astra": {"input_cost_per_token": 0.0001}}
        assert (
            llm_max_input_tokens(
                model_map=model_map,
                model_name="gpt-6-astra",
                model_provider="openai",
            )
            == GEN_AI_MODEL_FALLBACK_MAX_TOKENS
        )

    def test_none_max_input_tokens_falls_through(self) -> None:
        # Regression: litellm 1.83.0 ships entries like ollama_chat/gpt-oss:20b-cloud
        # with `max_input_tokens: None` — previously returned None and crashed callers.
        model_map = {
            "ollama_chat/gpt-oss:20b-cloud": {
                "max_input_tokens": None,
                "max_tokens": 131072,
            }
        }
        assert (
            llm_max_input_tokens(
                model_map=model_map,
                model_name="gpt-oss:20b-cloud",
                model_provider="ollama_chat",
            )
            == 131072
        )

    def test_all_none_falls_back_to_default(self) -> None:
        model_map = {
            "ollama_chat/gpt-oss:20b-cloud": {
                "max_input_tokens": None,
                "max_tokens": None,
            }
        }
        assert (
            llm_max_input_tokens(
                model_map=model_map,
                model_name="gpt-oss:20b-cloud",
                model_provider="ollama_chat",
            )
            == GEN_AI_MODEL_FALLBACK_MAX_TOKENS
        )

    def test_override_env_var_wins(self) -> None:
        model_map = {"openai/gpt-6-astra": {"max_input_tokens": 128000}}
        with patch("onyx.llm.model_capabilities.GEN_AI_MAX_TOKENS", 5000):
            assert (
                llm_max_input_tokens(
                    model_map=model_map,
                    model_name="gpt-6-astra",
                    model_provider="openai",
                )
                == 5000
            )


class TestGetLlmMaxOutputTokens:
    def test_prefers_max_output_tokens(self) -> None:
        model_map = {
            "openai/gpt-6-astra": {"max_output_tokens": 16384, "max_tokens": 128000}
        }
        assert (
            get_llm_max_output_tokens(
                model_map=model_map,
                model_name="gpt-6-astra",
                model_provider="openai",
            )
            == 16384
        )

    def test_falls_back_to_ten_percent_of_max_tokens(self) -> None:
        model_map = {"openai/gpt-6-astra": {"max_tokens": 100000}}
        assert (
            get_llm_max_output_tokens(
                model_map=model_map,
                model_name="gpt-6-astra",
                model_provider="openai",
            )
            == 10000
        )

    def test_lookup_without_provider_prefix(self) -> None:
        model_map = {"gpt-6-astra": {"max_output_tokens": 4096}}
        assert (
            get_llm_max_output_tokens(
                model_map=model_map,
                model_name="gpt-6-astra",
                model_provider="openai",
            )
            == 4096
        )

    def test_lookup_strips_proxy_provider_prefix(self) -> None:
        model_map = {"azure/gpt-6.2-sol": {"max_output_tokens": 128000}}
        assert (
            get_llm_max_output_tokens(
                model_map=model_map,
                model_name="openai/gpt-6.2-sol",
                model_provider="azure",
            )
            == 128000
        )

    def test_model_not_found_returns_fallback(self) -> None:
        assert get_llm_max_output_tokens(
            model_map={},
            model_name="nonexistent",
            model_provider="openai",
        ) == int(GEN_AI_MODEL_FALLBACK_MAX_TOKENS)

    def test_none_max_output_tokens_falls_through(self) -> None:
        # Regression — same None-in-model_cost shape as litellm 1.83.0 produces.
        model_map = {
            "ollama_chat/gpt-oss:20b-cloud": {
                "max_output_tokens": None,
                "max_tokens": 131072,
            }
        }
        assert get_llm_max_output_tokens(
            model_map=model_map,
            model_name="gpt-oss:20b-cloud",
            model_provider="ollama_chat",
        ) == int(131072 * 0.1)

    def test_all_none_falls_back_to_default(self) -> None:
        model_map = {
            "ollama_chat/gpt-oss:20b-cloud": {
                "max_output_tokens": None,
                "max_tokens": None,
            }
        }
        assert get_llm_max_output_tokens(
            model_map=model_map,
            model_name="gpt-oss:20b-cloud",
            model_provider="ollama_chat",
        ) == int(GEN_AI_MODEL_FALLBACK_MAX_TOKENS)


class TestGetMaxInputTokens:
    def test_subtracts_reserved_output_tokens(self) -> None:
        model_map = {"openai/gpt-6-astra": {"max_input_tokens": 128000}}
        with patch("onyx.llm.model_capabilities.get_model_map", return_value=model_map):
            assert (
                get_max_input_tokens(
                    model_name="gpt-6-astra",
                    model_provider="openai",
                    output_tokens=1024,
                )
                == 128000 - 1024
            )

    def test_non_positive_budget_falls_back(self) -> None:
        model_map = {"tiny/model": {"max_input_tokens": 100}}
        with patch("onyx.llm.model_capabilities.get_model_map", return_value=model_map):
            assert (
                get_max_input_tokens(
                    model_name="model",
                    model_provider="tiny",
                    output_tokens=100,
                )
                == GEN_AI_MODEL_FALLBACK_MAX_TOKENS
            )

    def test_does_not_raise_when_litellm_returns_none_values(self) -> None:
        # This is the exact path that 500'd the nightly provider chat test
        # for ollama_chat/gpt-oss:20b-cloud on litellm 1.83.0.
        model_map = {
            "ollama_chat/gpt-oss:20b-cloud": {
                "max_input_tokens": None,
                "max_tokens": None,
            }
        }
        with patch("onyx.llm.model_capabilities.get_model_map", return_value=model_map):
            result = get_max_input_tokens(
                model_name="gpt-oss:20b-cloud",
                model_provider="ollama_chat",
            )
        assert isinstance(result, int)
        assert result > 0


def test_openrouter_glm_5_4_resolves_from_supplement() -> None:
    """GLM 5.4 is the OpenRouter default but missing from the models.dev feed;
    without the supplement entry it falls back to the generic token limits."""
    from onyx.llm.model_capabilities import (
        catalog_model_supports_image_input,
        get_model_map,
        model_is_reasoning_model,
    )

    model_map = get_model_map()
    provider = "openrouter"
    model_name = "z-ai/glm-5.4"
    assert llm_max_input_tokens(model_map, model_name, provider) == 1048576
    assert get_llm_max_output_tokens(model_map, model_name, provider) == 131072
    assert catalog_model_supports_image_input(model_name, provider) is True
    assert model_is_reasoning_model(model_name, provider) is True
    entry = model_map[f"{provider}/{model_name}"]
    assert entry["supports_function_calling"] is True
    assert entry["supports_response_schema"] is True
