"""The cost rule for compaction before the prompt cache expires."""

from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from onyx.agents.compaction import count_tokens, message_tokens
from onyx.agents.models import ContextBudget
from onyx.agents.runtime import Run
from onyx.chat import cache_expiry
from onyx.chat.cache_expiry import (
    compaction_before_expiry_pays,
    follow_up_tokens,
    provider_token_scale,
)
from onyx.chat.models import PromptMetadata
from onyx.llm.cost import context_tier_below
from onyx.llm.interfaces import LLMConfig
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    TextContent,
    Usage,
    UserMessage,
)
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
    # The summary is priced at 1.5 * 100 = 150, so L = 2 * (summarized - 150).
    # The compaction writes the 100 uncached prompt tokens and the 50-token
    # answer and outputs 150 + 50, so C = 2 * 150 + 200 and L = 2C exactly
    # at 650.
    config = _config("anthropic", "claude-haiku-4-5")
    assert compaction_before_expiry_pays(config, _usage(1250, 50), budget, 650)
    assert not compaction_before_expiry_pays(config, _usage(1250, 50), budget, 649)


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
    # P = 1300 prompt tokens, of which H = 1200 are cached. The summary is
    # priced at 1.5 * 100 = 150. Uncompacted next request: 5 * 4 * 1300 =
    # 26000. Compaction: 5 * (1200 read + 4 * 100 written + 150 summary) =
    # 8750, so the rewrite must save 17500. The compacted request has
    # c = 1450 - summarized tokens. Below the tier it costs 4c <= 4000 and
    # saves at least 22000; above it, it saves 20 * (summarized - 150), at
    # most 20 * 299 = 5980. So it pays exactly when c reaches the tier.
    assert compaction_before_expiry_pays(config, usage, budget, 450)
    assert not compaction_before_expiry_pays(config, usage, budget, 449)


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


def _haiku_usage(prompt: int, cached: int, output: int) -> Usage:
    return Usage(
        prompt_tokens=prompt,
        completion_tokens=output,
        total_tokens=prompt + output,
        cache_read_input_tokens=cached,
        cache_creation_input_tokens=0,
    )


@pytest.mark.parametrize(
    ("prompt", "output", "summarized"),
    [
        # 120K cached and 3K uncached: removing 22K of the cache leaves 98K
        # cached, but the next request still holds 101.5K.
        (123_000, 500, 24_048),
        # The 5K answer of the last request is input on the next turn, so
        # the compacted request is 102_048 tokens.
        (120_000, 5000, 25_000),
    ],
)
def test_the_next_request_holds_the_whole_prompt_and_the_answer(
    prompt: int, output: int, summarized: int
) -> None:
    usage = _haiku_usage(prompt, 120_000, output)
    config = _config("anthropic", "claude-haiku-5-5")
    assert not compaction_before_expiry_pays(config, usage, BUDGET, summarized)
    assert compaction_before_expiry_pays(config, usage, BUDGET, summarized + 5000)


def test_the_summary_budget_is_in_provider_tokens() -> None:
    usage = _haiku_usage(120_000, 120_000, 0)
    config = _config("anthropic", "claude-haiku-5-5")
    # The summary is priced at 1.5 * 2048 = 3072 tokens. At a scale of 1 it
    # takes the request to 99_072; at a scale of 2 it is 6144 provider
    # tokens, and the request is 102_144.
    assert compaction_before_expiry_pays(config, usage, BUDGET, 24_000)
    assert not compaction_before_expiry_pays(
        config, usage, BUDGET, 24_000, token_scale=2.0
    )


def test_the_instruction_can_take_the_summary_request_above_a_tier() -> None:
    usage = _haiku_usage(99_000, 99_000, 0)
    config = _config("anthropic", "claude-haiku-5-5")
    assert compaction_before_expiry_pays(config, usage, BUDGET, 60_000)
    # The 99K cached prefix and a 2K instruction cost the 5x rates.
    assert not compaction_before_expiry_pays(
        config, usage, BUDGET, 60_000, instruction_tokens=2000
    )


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


def test_the_next_message_can_take_the_compacted_request_above_a_tier() -> None:
    usage = _haiku_usage(120_000, 120_000, 0)
    config = _config("anthropic", "claude-haiku-5-5")
    # The compacted request is 99_072 tokens; a 2K follow-up takes it to
    # 101_072, which costs the 5x rates.
    assert compaction_before_expiry_pays(config, usage, BUDGET, 24_000)
    assert not compaction_before_expiry_pays(
        config, usage, BUDGET, 24_000, follow_up_tokens=2000
    )
    assert compaction_before_expiry_pays(
        config, usage, BUDGET, 26_000, follow_up_tokens=2000
    )


def test_the_summary_is_priced_at_its_longest_accepted_length() -> None:
    usage = _haiku_usage(120_000, 120_000, 0)
    config = _config("anthropic", "claude-haiku-5-5")
    # At the 2048-token target the request would be 99_048, but compaction
    # accepts a summary of up to 3072 tokens, which makes it 100_072.
    assert not compaction_before_expiry_pays(config, usage, BUDGET, 23_000)


def test_the_follow_up_is_the_question_and_a_new_reminder() -> None:
    """The step's reminder comes after the question; it does not stand in
    for the user's next message, but the next turn sends one too."""
    question = "Question " * 300
    reminder = "Remember " * 20
    messages = [
        UserMessage(content="Earlier question " * 1000),
        AssistantMessage(content=[TextContent(text="Earlier answer")]),
        UserMessage(content=question),
        AssistantMessage(content=[TextContent(text="Searching")]),
        UserMessage(content=reminder, metadata=PromptMetadata(is_reminder=True)),
    ]
    assert follow_up_tokens(messages, count_tokens) == message_tokens(
        UserMessage(content=question), count_tokens
    ) + message_tokens(UserMessage(content=reminder), count_tokens)
