"""The cost rule for compaction before the prompt cache expires, the expiry
marker, and the drain's choice of markers."""

from uuid import uuid4

import pytest

from onyx.agents.models import ContextBudget
from onyx.chat import cache_expiry
from onyx.chat.cache_expiry import (
    compaction_before_expiry_pays,
    triage_expiry_markers,
)
from onyx.chat.models import CacheExpiryMarker
from onyx.llm.interfaces import LLMConfig
from onyx.llm.models import Usage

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
    ("cached", "output", "pays"),
    [
        # Most of a long chat is cached; the summary is short.
        (150_000, 500, True),
        # Little beyond the summary and the kept tail is cached.
        (50_000, 500, False),
        # Nothing beyond the summary and the kept tail is cached.
        (BUDGET.summary + BUDGET.recent, 0, False),
        # The last request wrote a long answer, so the summary's reasoning
        # estimate outweighs the saved write.
        (150_000, 30_000, False),
    ],
)
def test_claude_cost_rule(cached: int, output: int, pays: bool) -> None:
    assert (
        compaction_before_expiry_pays(
            _config("anthropic", "claude-haiku-4-5"),
            _usage(cached, output),
            BUDGET,
            None,
        )
        is pays
    )


@pytest.mark.parametrize(
    "config",
    [
        _config("anthropic", "claude-unpriced-test-model"),
        # Self-hosted inference has no token price.
        _config("ollama_chat", "llama3"),
    ],
)
def test_models_without_cache_prices_never_qualify(config: LLMConfig) -> None:
    assert not compaction_before_expiry_pays(config, _usage(150_000), BUDGET, None)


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
    # L = 2 * (H - 1100) and C = 100 + 50, so L = 2C exactly at H = 1250.
    config = _config("anthropic", "claude-haiku-4-5")
    assert compaction_before_expiry_pays(config, _usage(1250, 50), budget, None)
    assert not compaction_before_expiry_pays(config, _usage(1249, 50), budget, None)


def test_marker_round_trip() -> None:
    marker = CacheExpiryMarker(
        tenant_id="tenant:with:separators",
        chat_session_id=uuid4(),
        response_id=42,
        started_at=1_700_000_000,
        lifetime_seconds=300,
    )
    assert CacheExpiryMarker.from_member(marker.member().encode()) == marker
    with pytest.raises(ValueError):
        CacheExpiryMarker.from_member(b"not-a-marker")


def _marker(started_at: int, lifetime: int) -> CacheExpiryMarker:
    return CacheExpiryMarker(
        tenant_id="public",
        chat_session_id=uuid4(),
        response_id=1,
        started_at=started_at,
        lifetime_seconds=lifetime,
    )


@pytest.mark.parametrize(
    ("lifetime", "elapsed", "outcome"),
    [
        (300, 0, "waiting"),
        (300, 209, "waiting"),
        (300, 210, "due"),
        (300, 299, "due"),
        (300, 300, "expired"),
        (1800, 1259, "waiting"),
        (1800, 1260, "due"),
        (1800, 1800, "expired"),
    ],
)
def test_drain_selects_due_and_expired_markers(
    lifetime: int, elapsed: int, outcome: str
) -> None:
    marker = _marker(1_700_000_000, lifetime)
    due, expired = triage_expiry_markers([marker], 1_700_000_000 + elapsed)
    assert (marker in due, marker in expired) == (
        outcome == "due",
        outcome == "expired",
    )
