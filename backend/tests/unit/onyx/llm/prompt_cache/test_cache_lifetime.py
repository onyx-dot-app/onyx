"""The prompt cache adapter of a model owns its cache lifetime."""

import pytest

from onyx.llm.interfaces import LLMConfig
from onyx.llm.prompt_cache.providers.factory import get_provider_adapter


@pytest.mark.parametrize(
    ("provider", "model", "lifetime"),
    [
        ("anthropic", "claude-haiku-4-5", 300),
        ("vertex_ai", "claude-sonnet-4-5", 300),
        ("openai", "gpt-5.6-luna", 1800),
        # Older OpenAI models and Gemini cache implicitly, without a lifetime.
        ("openai", "gpt-5.5", None),
        ("vertex_ai", "gemini-2.5-pro", None),
    ],
)
def test_cache_lifetime(provider: str, model: str, lifetime: int | None) -> None:
    config = LLMConfig(
        model_provider=provider,
        model_name=model,
        temperature=0,
        max_input_tokens=200_000,
    )
    assert get_provider_adapter(config).cache_lifetime_seconds(config) == lifetime
