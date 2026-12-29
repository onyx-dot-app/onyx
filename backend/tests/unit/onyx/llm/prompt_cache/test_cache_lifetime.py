"""The prompt cache adapter of a model owns its cache lifetime."""

import pytest

from onyx.llm.interfaces import LLMConfig
from onyx.llm.prompt_cache.providers.factory import get_provider_adapter


@pytest.mark.parametrize(
    ("provider", "model", "api_base", "custom_config", "lifetime"),
    [
        ("anthropic", "claude-haiku-4-5", None, None, 300),
        ("vertex_ai", "claude-sonnet-4-6", None, None, 300),
        ("openai", "gpt-5.6-luna", None, None, 1800),
        ("azure", "gpt-5.6-luna", "https://team.openai.azure.com", None, 1800),
        (
            "azure",
            "gpt-5.6-luna",
            None,
            {"AZURE_API_BASE": "https://team.openai.azure.com"},
            1800,
        ),
        # An endpoint without explicit breakpoints caches implicitly.
        ("openai", "gpt-5.6-luna", "https://llm-proxy.example.com/v1", None, None),
        (
            "openai",
            "gpt-5.6-luna",
            None,
            {"OPENAI_API_BASE": "https://llm-proxy.example.com/v1"},
            None,
        ),
        ("azure", "gpt-5.6-luna", "https://llm-proxy.example.com", None, None),
        # Older OpenAI models and Gemini cache implicitly, without a lifetime.
        ("openai", "gpt-5.5", None, None, None),
        ("vertex_ai", "gemini-3.8-flash", None, None, None),
    ],
)
def test_cache_lifetime(
    provider: str,
    model: str,
    api_base: str | None,
    custom_config: dict[str, str] | None,
    lifetime: int | None,
) -> None:
    config = LLMConfig(
        model_provider=provider,
        model_name=model,
        api_base=api_base,
        custom_config=custom_config,
        temperature=0,
        max_input_tokens=200_000,
    )
    assert get_provider_adapter(config).cache_lifetime_seconds(config) == lifetime
