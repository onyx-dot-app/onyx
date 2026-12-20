"""The cost rule for compaction before the prompt cache expires."""

from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from onyx.agents.models import ContextBudget
from onyx.agents.runtime import Run
from onyx.chat import cache_expiry
from onyx.chat.cache_expiry import (
    compaction_before_expiry_pays,
    provider_token_scale,
)
from onyx.llm.cost import context_tier_below
from onyx.llm.interfaces import LLMConfig
from onyx.llm.models import GenerationRequest, Usage
from onyx.llm.prompt_cache.providers.factory import get_provider_adapter

BUDGET = ContextBudget(
    input_limit=190_000, trigger=161_500, recent=38_000, summary=2048
)


def _config(provider: str, model: str) -> LLMConfig:
    return LLMConfig(
        model_provider=provider,
        model_name=model,
        temperature=0,
        max_input_tokens=200_000,
    )


def _usage(cached: int, output: int = 500) -> Usage:
    return Usage(
        prompt_tokens=cached + 100,
        completion_tokens=output,
        total_tokens=cached + 100 + output,
        cache_read_input_tokens=cached - 1000,
        cache_creation_input_tokens=1000,
    )


@pytest.mark.parametrize(
    ("summarized", "output", "pays"),
    [
        # Most of a long cached chat is summarized; the summary is short.
        (110_000, 500, True),
        # The summary replaces little of the cached prefix.
        (20_000, 500, False),
        (BUDGET.summary, 0, False),
        # The last request wrote a long answer, so the summary's reasoning
        # estimate outweighs the saved write.
        (110_000, 30_000, False),
    ],
)
def test_claude_cost_rule(summarized: int, output: int, pays: bool) -> None:
    assert (
        compaction_before_expiry_pays(
            _config("anthropic", "claude-haiku-4-5"),
            _usage(150_000, output),
            BUDGET,
            summarized,
        )
        is pays
    )


@pytest.mark.parametrize(
    "config",
    [
        _config("anthropic", "claude-unpriced-test-model"),
        _config("ollama_chat", "llama3"),
    ],
)
def test_models_without_cache_prices_never_qualify(config: LLMConfig) -> None:
    assert not compaction_before_expiry_pays(config, _usage(150_000), BUDGET, 110_000)


def test_rewrite_must_cost_twice_the_compaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Per-token prices: input 1, cache read 0, cache write 2, output 1.
    def cents(
        _model: str,
        _provider: str | None,
        prompt_tokens: int,
        completion_tokens: int,
        *,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
        **_: object,
    ) -> tuple[float, float]:
        uncached = prompt_tokens - cache_read_tokens - cache_creation_tokens
        return float(uncached + 2 * cache_creation_tokens), float(completion_tokens)

    monkeypatch.setattr(cache_expiry, "compute_cost_cents", cents)
    budget = ContextBudget(input_limit=10_000, trigger=9000, recent=1000, summary=100)
    # L = 2 * (summarized - 100) and C = 100 + 50, so L = 2C exactly at 250.
    config = _config("anthropic", "claude-haiku-4-5")
    assert compaction_before_expiry_pays(config, _usage(1250, 50), budget, 250)
    assert not compaction_before_expiry_pays(config, _usage(1250, 50), budget, 249)


def test_openai_explicit_cache_model_qualifies_with_its_lifetime() -> None:
    # GPT-5.6 and later keep explicit cache entries for 1800 s, and the
    # catalog prices their cache reads and writes.
    config = _config("openai", "gpt-5.6-luna")
    assert get_provider_adapter(config).cache_lifetime_seconds(config) == 1800
    assert compaction_before_expiry_pays(config, _usage(150_000), BUDGET, 110_000)
    assert not compaction_before_expiry_pays(config, _usage(150_000), BUDGET, 6_000)


def test_cost_rule_opens_a_session_only_for_a_saved_model_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions: list[object] = []

    @contextmanager
    def session() -> Iterator[object]:
        sessions.append(object())
        yield sessions[-1]

    monkeypatch.setattr(cache_expiry, "get_session_with_current_tenant", session)
    config = _config("anthropic", "claude-haiku-4-5")
    compaction_before_expiry_pays(config, _usage(150_000), BUDGET, 110_000)
    # A summary as long as what it replaces is pointless; no prices are read.
    compaction_before_expiry_pays(
        config.model_copy(update={"model_configuration_id": 7}),
        _usage(150_000),
        BUDGET,
        BUDGET.summary,
    )
    assert not sessions
    compaction_before_expiry_pays(
        config.model_copy(update={"model_configuration_id": 7}),
        _usage(150_000),
        BUDGET,
        110_000,
    )
    assert len(sessions) == 1


def test_unpriced_model_looks_up_its_price_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def cents(model: str, *_: object, **__: object) -> tuple[float, float]:
        calls.append(model)
        return 0.0, 0.0

    monkeypatch.setattr(cache_expiry, "compute_cost_cents", cents)
    assert not compaction_before_expiry_pays(
        _config("anthropic", "claude-unpriced-test-model"),
        _usage(150_000),
        BUDGET,
        110_000,
    )
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("cached", "summarized", "pays"),
    [
        # 120K is above Haiku 5.5's 100K tier and the compacted 92K is below
        # it, so the whole next request drops from 5x to base rates. The
        # old rule priced only the 28K saved write and declined.
        (120_000, 30_000, True),
        # The saving does not reach the tier.
        (120_000, 15_000, False),
        # The compacted 370K stays above the tier.
        (400_000, 30_000, False),
        (400_000, 320_000, True),
        # Below the tier, the saved write alone is too small.
        (90_000, 30_000, False),
    ],
)
def test_cost_rule_counts_a_next_turn_that_falls_below_a_price_tier(
    cached: int, summarized: int, pays: bool
) -> None:
    assert (
        compaction_before_expiry_pays(
            _config("anthropic", "claude-haiku-5-5"),
            _usage(cached),
            BUDGET,
            summarized,
        )
        is pays
    )


def _tiered_cents(
    _model: str,
    _provider: str | None,
    prompt_tokens: int,
    completion_tokens: int,
    *,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
    **_: object,
) -> tuple[float, float]:
    """Per-token prices: input 4, cache read 1, cache write 4, output 1, all
    5x for a prompt above 1000 tokens."""
    rate = 5 if prompt_tokens > 1000 else 1
    uncached = prompt_tokens - cache_read_tokens - cache_creation_tokens
    return (
        float(rate * (4 * uncached + cache_read_tokens + 4 * cache_creation_tokens)),
        float(rate * completion_tokens),
    )


def test_tier_break_even_is_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_expiry, "compute_cost_cents", _tiered_cents)
    budget = ContextBudget(input_limit=10_000, trigger=9000, recent=100, summary=100)
    config = _config("anthropic", "claude-haiku-5-5")
    usage = _usage(1200, 0)
    # H = 1200 cached tokens. Uncompacted next request: 5 * 4 * 1200 = 24000.
    # Compaction: 5 * (1200 read + 100 summary) = 6500, so the rewrite must
    # save 13000. The compacted request has c = 1300 - summarized tokens.
    # Below the tier it costs 4c <= 4000 and saves at least 20000; above it,
    # 20c saves at most 20 * 199 = 3980. So it pays exactly when c reaches
    # the tier.
    assert compaction_before_expiry_pays(config, usage, budget, 300)
    assert not compaction_before_expiry_pays(config, usage, budget, 299)


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("anthropic", "claude-haiku-5-5"),
        ("openai", "gpt-6-sol"),
        ("openai", "gpt-5.6-luna"),
        ("gemini", "gemini-3.1-pro-preview"),
        ("xai", "grok-4.3"),
    ],
)
def test_catalog_models_compact_an_idle_chat_only_below_their_tier(
    provider: str, model: str
) -> None:
    tier = context_tier_below(model, provider, 10**7)
    assert tier is not None
    config = _config(provider, model)
    budget = BUDGET.model_copy(update={"input_limit": 900_000, "trigger": 800_000})
    usage = _usage(int(tier * 1.2))
    # The compacted chat stays above the tier and saves only a small write.
    assert not compaction_before_expiry_pays(config, usage, budget, tier // 10)
    # It falls below the tier, so the next request costs the lower rates.
    assert compaction_before_expiry_pays(config, usage, budget, tier * 3 // 10)


def _run_with_request(text: str) -> Run:
    run = Run.__new__(Run)
    run._token_counts = {}
    run.last_request = GenerationRequest(system_prompt=text, messages=[])
    return run


@pytest.mark.parametrize(
    ("prompt_tokens", "scale"),
    [
        (1000, 1.0),
        # Claude counts about 1.68 tokens per cl100k token on source code.
        (1680, 1.68),
        # Outside the range of real tokenizers: the count is wrong.
        (3000, 1.0),
        (0, 1.0),
    ],
)
def test_provider_token_scale(prompt_tokens: int, scale: float) -> None:
    text = "word " * 1000
    run = _run_with_request(text)
    usage = Usage(
        prompt_tokens=prompt_tokens,
        completion_tokens=0,
        total_tokens=prompt_tokens,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
    )
    assert provider_token_scale(run, usage) == pytest.approx(scale, rel=0.01)
