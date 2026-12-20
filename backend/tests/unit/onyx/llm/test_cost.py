"""Unit tests for split input/output cost and admin per-model overrides (SQLite)."""

import logging
from collections.abc import Generator
from typing import Any, cast

import pytest
from sqlalchemy import Table, create_engine
from sqlalchemy.dialects.postgresql import JSONB as PGJSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.engine import Engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from onyx.db.models import (
    LLMModelFlow,
    LLMProvider,
    ModelConfiguration,
    ModelCostOverride,
)
from onyx.llm import cost as cost_mod
from onyx.llm import cost_overrides
from onyx.llm.cost import (
    compute_cost_cents,
    context_tier_below,
    default_context_tier,
    get_model_price_per_million,
)
from onyx.llm.model_catalog import find_model_cost
from onyx.tracing.flows import LLMFlow
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR


@compiles(PGUUID, "sqlite")
def _compile_pguuid_sqlite(_element: object, _compiler: object, **_kw: object) -> str:
    return "CHAR(36)"


@compiles(PGJSONB, "sqlite")
def _compile_jsonb_sqlite(_element: object, _compiler: object, **_kw: object) -> str:
    return "JSON"


def _new_session() -> Session:
    engine: Engine = create_engine("sqlite://")
    for model in (LLMProvider, ModelConfiguration, LLMModelFlow, ModelCostOverride):
        cast(Table, model.__table__).create(bind=engine)
    return sessionmaker(bind=engine)()


def _seed_config(db_session: Session, model: str, provider: str = "openai") -> int:
    """Adds a provider with one model configuration; returns the config id."""
    llm_provider = LLMProvider(name=f"{provider}-{model}", provider=provider)
    db_session.add(llm_provider)
    db_session.flush()
    config = ModelConfiguration(
        llm_provider_id=llm_provider.id, name=model, is_enabled=True
    )
    db_session.add(config)
    db_session.commit()
    return config.id


def _add_override(
    db_session: Session,
    model_configuration_id: int,
    input_rate: float,
    output_rate: float,
    cache_read: float | None = None,
) -> None:
    db_session.add(
        ModelCostOverride(
            model_configuration_id=model_configuration_id,
            input_cost_per_mtok=input_rate,
            output_cost_per_mtok=output_rate,
            cache_read_cost_per_mtok=cache_read,
        )
    )
    db_session.commit()


@pytest.fixture
def db_session() -> Generator[Session, None, None]:
    session = _new_session()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def _clear_override_cache() -> Generator[None, None, None]:
    # Clear process-global override cache.
    cost_overrides._cache.clear()
    cost_overrides._last_known_cache.clear()
    yield
    cost_overrides._cache.clear()
    cost_overrides._last_known_cache.clear()


class TestComputeCostCents:
    def test_known_model_splits_input_and_output(self) -> None:
        in_cents, out_cents = compute_cost_cents(
            model="gpt-6-sol",
            provider="openai",
            prompt_tokens=1000,
            completion_tokens=1000,
        )
        assert in_cents == pytest.approx(0.2)
        assert out_cents == pytest.approx(1.0)

    def test_unknown_model_returns_zero_no_raise(self) -> None:
        result = compute_cost_cents(
            model="totally-made-up-model-xyz",
            provider="nobody",
            prompt_tokens=1000,
            completion_tokens=1000,
        )
        assert result == (0.0, 0.0)

    def test_unknown_model_uses_configurable_fallback_rates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_INPUT_COST_PER_MTOK", 2.0)
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_OUTPUT_COST_PER_MTOK", 6.0)
        in_cents, out_cents = compute_cost_cents(
            model="totally-made-up-model-xyz",
            provider="nobody",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            cache_read_tokens=0,
        )
        assert in_cents == pytest.approx(200.0)  # 1M * $2/Mtok = $2.00 = 200c
        assert out_cents == pytest.approx(600.0)  # 1M * $6/Mtok = $6.00 = 600c

    def test_cache_read_tokens_priced_as_input(self) -> None:
        # gpt-6-sol $2.00/Mtok in, $0.20/Mtok cache-read:
        # 1000*2e-6 + 2000*0.2e-6 = $0.0024 = 0.24c
        cache_in, cache_out = compute_cost_cents(
            "gpt-6-sol",
            "openai",
            prompt_tokens=3000,
            completion_tokens=500,
            cache_read_tokens=2000,
        )
        assert cache_in == pytest.approx(0.24)
        # Output (500 tok @ $10/Mtok) is unaffected by cache reads.
        assert cache_out == pytest.approx(0.5)

    def test_cache_creation_tokens_priced_at_the_write_premium(self) -> None:
        # claude-sonnet-4-5 $3/Mtok in, $3.75/Mtok cache-write:
        # 1000*3e-6 + 2000*3.75e-6 = $0.0105 = 1.05c. The plain input rate
        # would yield 0.9c.
        cents_in, _ = compute_cost_cents(
            "claude-sonnet-4-5",
            "anthropic",
            prompt_tokens=3000,
            completion_tokens=0,
            cache_creation_tokens=2000,
        )
        assert cents_in == pytest.approx(1.05)

    def test_cache_write_costs_more_than_an_equivalent_read(self) -> None:
        """Asserts a direction, not exact cents, so a price-table refresh
        cannot break it."""
        write_cents, _ = compute_cost_cents(
            "claude-sonnet-4-5", "anthropic", 1000, 0, cache_creation_tokens=1000
        )
        read_cents, _ = compute_cost_cents(
            "claude-sonnet-4-5", "anthropic", 1000, 0, cache_read_tokens=1000
        )
        plain_cents, _ = compute_cost_cents("claude-sonnet-4-5", "anthropic", 1000, 0)
        assert write_cents > plain_cents > read_cents > 0

    def test_inconsistent_cache_counts_warn_instead_of_billing_silently(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            compute_cost_cents(
                "claude-sonnet-4-5",
                "anthropic",
                100,
                0,
                cache_read_tokens=80,
                cache_creation_tokens=80,
            )

        assert "Cache subsets exceed the reported prompt total" in caplog.text

    def test_cache_inclusive_prompt_total_prices_each_segment(self) -> None:
        input_cents, output_cents = compute_cost_cents(
            model="claude-sonnet-4-5",
            provider="anthropic",
            prompt_tokens=4000,
            completion_tokens=0,
            cache_read_tokens=1000,
            cache_creation_tokens=2000,
        )

        assert input_cents == pytest.approx(1.08)
        assert output_cents == 0

    def test_long_context_tier_rates_apply_above_the_threshold(self) -> None:
        """claude-haiku-5-5 bills 5x above 100k context tokens. Below it,
        base rates apply."""
        base_in, base_out = compute_cost_cents(
            "claude-haiku-5-5",
            "anthropic",
            prompt_tokens=90_000,
            completion_tokens=1_000,
        )
        assert base_in == pytest.approx(0.9)
        assert base_out == pytest.approx(0.05)

        tiered_in, tiered_out = compute_cost_cents(
            "claude-haiku-5-5",
            "anthropic",
            prompt_tokens=150_000,
            completion_tokens=1_000,
        )
        assert tiered_in == pytest.approx(7.5)
        assert tiered_out == pytest.approx(0.25)

    def test_explicit_tier_threshold_beats_legacy_200k_block(self) -> None:
        """Entries vendoring both `context_over_200k` and a `tiers` block with
        a different threshold bill the explicit tier — the legacy block only
        fills in when no context tiers exist."""
        cost = {
            "input": 2.0,
            "output": 10.0,
            "context_over_200k": {"input": 4.0, "output": 15.0},
            "tiers": [
                {
                    "tier": {"type": "context", "size": 272_000},
                    "input": 4.0,
                    "output": 15.0,
                }
            ],
        }
        # 250k clears the stale 200k legacy claim but not the real 272k tier.
        in_cents, out_cents = cost_mod._catalog_cost_cents(
            cost,
            prompt_tokens=250_000,
            completion_tokens=1_000,
            cache_read_tokens=0,
            cache_creation_tokens=0,
        )
        assert in_cents == pytest.approx(250_000 * 2.0 / 1_000_000 * 100)
        assert out_cents == pytest.approx(1_000 * 10.0 / 1_000_000 * 100)

        in_cents, out_cents = cost_mod._catalog_cost_cents(
            cost,
            prompt_tokens=300_000,
            completion_tokens=1_000,
            cache_read_tokens=0,
            cache_creation_tokens=0,
        )
        assert in_cents == pytest.approx(300_000 * 4.0 / 1_000_000 * 100)
        assert out_cents == pytest.approx(1_000 * 15.0 / 1_000_000 * 100)

    def test_legacy_200k_block_applies_when_no_tier_entries(self) -> None:
        cost = {
            "input": 2.0,
            "output": 10.0,
            "context_over_200k": {"input": 4.0, "output": 15.0},
        }
        in_cents, _ = cost_mod._catalog_cost_cents(
            cost,
            prompt_tokens=250_000,
            completion_tokens=1_000,
            cache_read_tokens=0,
            cache_creation_tokens=0,
        )
        assert in_cents == pytest.approx(250_000 * 4.0 / 1_000_000 * 100)

    def test_negative_tier_rate_defers_to_base_rate(self) -> None:
        """A -1 'unknown price' sentinel in a tier rate behaves like a missing
        rate — the base rate applies instead of recording zero."""
        cost = {
            "input": 2.0,
            "output": 10.0,
            "tiers": [
                {"tier": {"type": "context", "size": 100}, "input": -1, "output": -1}
            ],
        }
        in_cents, out_cents = cost_mod._catalog_cost_cents(
            cost,
            prompt_tokens=1_000,
            completion_tokens=1_000,
            cache_read_tokens=0,
            cache_creation_tokens=0,
        )
        assert in_cents == pytest.approx(1_000 * 2.0 / 1_000_000 * 100)
        assert out_cents == pytest.approx(1_000 * 10.0 / 1_000_000 * 100)

    def test_bedrock_model_priced_via_provider(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Bedrock names aren't self-identifying, so the cost must resolve
        # through the provider's catalog section rather than collapse to $0.
        # The vendored price drifts with each sync, so read it instead of
        # pinning it.
        import litellm

        model = "anthropic.claude-haiku-4-5-20251001-v1:0"
        catalog_cost = find_model_cost("bedrock", model)
        assert catalog_cost is not None

        def _unexpected_cost_per_token(**_kw: object) -> tuple[float, float]:
            raise AssertionError("a catalogued Bedrock model fell back to litellm")

        monkeypatch.setattr(litellm, "cost_per_token", _unexpected_cost_per_token)
        in_cents, out_cents = compute_cost_cents(
            model=model,
            provider="bedrock",
            prompt_tokens=1000,
            completion_tokens=1000,
        )
        assert in_cents == pytest.approx(1000 * catalog_cost["input"] / 1_000_000 * 100)
        assert out_cents == pytest.approx(
            1000 * catalog_cost["output"] / 1_000_000 * 100
        )


class TestAliasedImageDeployment:
    def test_image_call_is_priced_as_the_served_model(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            cost_mod,
            "find_model_cost",
            lambda _provider, model: (
                {"image": 0.05} if model == "gpt-image-1" else None
            ),
        )
        aliased = compute_cost_cents(
            model="team-images",
            served_model="gpt-image-1",
            provider="azure",
            prompt_tokens=0,
            completion_tokens=0,
            flow=LLMFlow.IMAGE_GENERATION,
        )

        assert aliased == compute_cost_cents(
            model="gpt-image-1",
            provider="azure",
            prompt_tokens=0,
            completion_tokens=0,
            flow=LLMFlow.IMAGE_GENERATION,
        )
        assert aliased != compute_cost_cents(
            model="team-images",
            provider="azure",
            prompt_tokens=0,
            completion_tokens=0,
            flow=LLMFlow.IMAGE_GENERATION,
        )


class TestUnmappedGatewayModels:
    """Gateway-hosted names that the catalog does not carry fall back to the
    configured default rates instead of silently recording zero."""

    GATEWAY_CASES = [
        ("acme/sonnet-9-ultra", "portkey"),
        ("acme/gpt-77", "openai_compatible"),
        ("acme/gemini-9.9-pro", "bifrost"),
        ("acme/claude-42-opus", "nebius_tokenfactory"),
    ]

    @pytest.mark.parametrize("model,provider", GATEWAY_CASES)
    def test_unmapped_gateway_model_uses_fallback_rates_not_zero(
        self, model: str, provider: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_INPUT_COST_PER_MTOK", 2.0)
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_OUTPUT_COST_PER_MTOK", 6.0)
        in_cents, out_cents = compute_cost_cents(
            model=model,
            provider=provider,
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
        )
        assert in_cents == pytest.approx(200.0)
        assert out_cents == pytest.approx(600.0)

    @pytest.mark.parametrize("model,provider", GATEWAY_CASES)
    def test_unmapped_gateway_model_reports_unknown_rates(
        self, model: str, provider: str
    ) -> None:
        price = get_model_price_per_million(model, provider)
        assert price.input_per_mtok is None
        assert price.output_per_mtok is None

    def test_unmapped_gateway_model_warns_when_no_fallback_configured(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_INPUT_COST_PER_MTOK", 0.0)
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_OUTPUT_COST_PER_MTOK", 0.0)
        with caplog.at_level(logging.WARNING):
            result = compute_cost_cents(
                model="acme/sonnet-9-ultra",
                provider="portkey",
                prompt_tokens=1_000_000,
                completion_tokens=1_000_000,
            )
        assert result == (0.0, 0.0)
        assert "No price for model" in caplog.text

    @pytest.mark.parametrize(
        "model,provider",
        [
            ("anthropic/claude-sonnet-4.5", "vercel_ai_gateway"),
            ("anthropic/claude-sonnet-4.5", "openrouter"),
        ],
    )
    def test_mapped_gateway_model_keeps_its_real_price(
        self, model: str, provider: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Gateways litellm does map must not be diverted to fallback rates."""
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_INPUT_COST_PER_MTOK", 2.0)
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_OUTPUT_COST_PER_MTOK", 6.0)
        in_cents, out_cents = compute_cost_cents(
            model=model,
            provider=provider,
            prompt_tokens=1000,
            completion_tokens=1000,
        )
        assert in_cents == pytest.approx(0.3)
        assert out_cents == pytest.approx(1.5)


class TestLocallyHostedProviders:
    """Self-hosted inference has no per-token vendor charge, so it must bill
    zero rather than pick up the unpriced-model fallback rates."""

    @pytest.mark.parametrize(
        "model,provider",
        [
            ("gpt-oss:20b", "ollama_chat"),
            ("llama3.3", "ollama"),
            ("qwen/qwen3-4b", "lm_studio"),
        ],
    )
    def test_local_provider_bills_zero_despite_fallback_rates(
        self, model: str, provider: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_INPUT_COST_PER_MTOK", 2.0)
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_OUTPUT_COST_PER_MTOK", 6.0)
        assert compute_cost_cents(
            model=model,
            provider=provider,
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
        ) == (0.0, 0.0)

    def test_local_provider_reports_zero_rates(self) -> None:
        price = get_model_price_per_million("gpt-oss:20b", "ollama_chat")
        assert price.input_per_mtok == 0.0
        assert price.output_per_mtok == 0.0

    @pytest.mark.parametrize(
        "model", ["gpt-oss:20b-cloud", "deepseek-v3.1:671b-cloud", "glm-4.6:cloud"]
    )
    def test_ollama_cloud_model_is_not_billed_as_local(
        self, model: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ollama Cloud is hosted, billable inference served under the same
        provider name as local Ollama. litellm has no `ollama_chat/*-cloud`
        entry, so it must reach the fallback rates, not the zero-cost path."""
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_INPUT_COST_PER_MTOK", 2.0)
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_OUTPUT_COST_PER_MTOK", 6.0)
        in_cents, out_cents = compute_cost_cents(
            model=model,
            provider="ollama_chat",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
        )
        assert in_cents == pytest.approx(200.0)
        assert out_cents == pytest.approx(600.0)

    def test_ollama_cloud_model_reports_unknown_rates(self) -> None:
        price = get_model_price_per_million("gpt-oss:20b-cloud", "ollama_chat")
        assert price.input_per_mtok is None
        assert price.output_per_mtok is None

    @pytest.mark.parametrize("model", ["gpt-oss:20b-cloud", "gpt-oss:120b-cloud"])
    def test_bare_ollama_cloud_model_reaches_fallback_rates(
        self, model: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The catalog carries no `ollama/*-cloud` entries, so cloud models
        fall back to the configured default rates rather than the zero-cost
        local path; an admin can pin a real price with a ModelCostOverride."""
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_INPUT_COST_PER_MTOK", 2.0)
        monkeypatch.setattr(cost_mod, "DEFAULT_LLM_OUTPUT_COST_PER_MTOK", 6.0)
        assert compute_cost_cents(
            model=model,
            provider="ollama",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
        ) == (200.0, 600.0)


class TestImageFlow:
    def test_image_flow_uses_image_pricing(self) -> None:
        in_cents, out_cents = compute_cost_cents(
            model="dall-e-3",
            provider="openai",
            prompt_tokens=0,
            completion_tokens=0,
            flow=LLMFlow.IMAGE_GENERATION,
        )
        assert (in_cents + out_cents) == pytest.approx(4.0)

    def test_unpriced_image_model_uses_flat_constant(self) -> None:
        in_cents, out_cents = compute_cost_cents(
            model="some-unpriced-image-model",
            provider="nobody",
            prompt_tokens=0,
            completion_tokens=0,
            flow=LLMFlow.IMAGE_EDIT,
        )
        from onyx.configs.app_configs import DEFAULT_IMAGE_COST_CENTS

        assert (in_cents + out_cents) == pytest.approx(DEFAULT_IMAGE_COST_CENTS)

    def test_image_count_multiplies_per_image_price(self) -> None:
        in_cents, out_cents = compute_cost_cents(
            model="dall-e-3",
            provider="openai",
            prompt_tokens=0,
            completion_tokens=0,
            flow=LLMFlow.IMAGE_GENERATION,
            image_count=3,
        )
        assert (in_cents + out_cents) == pytest.approx(12.0)

    def test_token_override_does_not_replace_image_price(
        self, db_session: Session
    ) -> None:
        config_id = _seed_config(db_session, "dall-e-3")
        _add_override(db_session, config_id, 0.0, 0.0)

        in_cents, out_cents = compute_cost_cents(
            model="dall-e-3",
            provider="openai",
            prompt_tokens=0,
            completion_tokens=0,
            flow=LLMFlow.IMAGE_GENERATION,
            db_session=db_session,
            model_configuration_id=config_id,
        )
        assert (in_cents + out_cents) == pytest.approx(4.0)


class TestOverride:
    def test_override_wins_over_litellm(self, db_session: Session) -> None:
        config_id = _seed_config(db_session, "gpt-6-sol")
        _add_override(db_session, config_id, 1.0, 2.0)

        in_cents, out_cents = compute_cost_cents(
            model="gpt-6-sol",
            provider="openai",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            db_session=db_session,
            model_configuration_id=config_id,
        )
        assert in_cents == pytest.approx(100.0)
        assert out_cents == pytest.approx(200.0)

    def test_no_override_without_model_configuration_id(
        self, db_session: Session
    ) -> None:
        config_id = _seed_config(db_session, "gpt-6-sol")
        _add_override(db_session, config_id, 1.0, 2.0)

        in_cents, out_cents = compute_cost_cents(
            model="gpt-6-sol",
            provider="openai",
            prompt_tokens=1000,
            completion_tokens=1000,
            db_session=db_session,
        )
        assert (in_cents, out_cents) == pytest.approx((0.2, 1.0))

    def test_override_applies_only_to_its_configuration(
        self, db_session: Session
    ) -> None:
        priced_id = _seed_config(db_session, "gpt-6-sol")
        other_id = _seed_config(db_session, "gpt-6-sol")
        _add_override(db_session, priced_id, 1.0, 2.0)

        in_cents, out_cents = compute_cost_cents(
            model="gpt-6-sol",
            provider="openai",
            prompt_tokens=1000,
            completion_tokens=1000,
            db_session=db_session,
            model_configuration_id=other_id,
        )
        # The catalog price, as without an override.
        assert (in_cents, out_cents) == pytest.approx((0.2, 1.0))

    @staticmethod
    def _served_catalog(_provider: str, model: str) -> dict[str, Any] | None:
        if model == "deepseek/deepseek-v4-flash":
            return {"input": 1.0, "output": 2.0}
        return None

    def test_served_model_prices_from_catalog(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("onyx.llm.cost.find_model_cost", self._served_catalog)
        router_id = _seed_config(db_session, "openrouter/auto", "openrouter")
        # An override on a configuration named like the served model does not
        # price a routed call; only the router's own configuration counts.
        served_id = _seed_config(db_session, "deepseek/deepseek-v4-flash", "openrouter")
        _add_override(db_session, served_id, 9.0, 9.0)

        in_cents, out_cents = compute_cost_cents(
            model="openrouter/auto",
            served_model="deepseek/deepseek-v4-flash",
            provider="openrouter",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            db_session=db_session,
            model_configuration_id=router_id,
        )
        assert in_cents == pytest.approx(100.0)
        assert out_cents == pytest.approx(200.0)

    def test_router_override_wins_over_served_model(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("onyx.llm.cost.find_model_cost", self._served_catalog)
        router_id = _seed_config(db_session, "openrouter/auto", "openrouter")
        _add_override(db_session, router_id, 5.0, 6.0)

        in_cents, out_cents = compute_cost_cents(
            model="openrouter/auto",
            served_model="deepseek/deepseek-v4-flash",
            provider="openrouter",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            db_session=db_session,
            model_configuration_id=router_id,
        )
        assert in_cents == pytest.approx(500.0)
        assert out_cents == pytest.approx(600.0)

    def test_override_counts_cache_reads_as_input(self, db_session: Session) -> None:
        config_id = _seed_config(db_session, "gpt-6-sol")
        _add_override(db_session, config_id, 1.0, 2.0)

        in_cents, _ = compute_cost_cents(
            model="gpt-6-sol",
            provider="openai",
            prompt_tokens=1_000_000,
            completion_tokens=0,
            cache_read_tokens=500_000,
            db_session=db_session,
            model_configuration_id=config_id,
        )
        assert in_cents == pytest.approx(100.0)

    def test_override_bills_cache_writes_at_the_input_rate(
        self, db_session: Session
    ) -> None:
        config_id = _seed_config(db_session, "gpt-6-sol")
        _add_override(db_session, config_id, 1.0, 2.0, cache_read=0.1)

        in_cents, _ = compute_cost_cents(
            model="gpt-6-sol",
            provider="openai",
            prompt_tokens=2_000_000,
            completion_tokens=0,
            cache_creation_tokens=1_000_000,
            db_session=db_session,
            model_configuration_id=config_id,
        )
        assert in_cents == pytest.approx(200.0)

    def test_override_cache_rate_applied_when_set(self, db_session: Session) -> None:
        config_id = _seed_config(db_session, "gpt-6-sol")
        # Cache reads 10x cheaper than input.
        _add_override(db_session, config_id, 1.0, 2.0, cache_read=0.1)

        in_cents, _ = compute_cost_cents(
            model="gpt-6-sol",
            provider="openai",
            prompt_tokens=2_000_000,
            completion_tokens=0,
            cache_read_tokens=1_000_000,
            db_session=db_session,
            model_configuration_id=config_id,
        )
        # 1M non-cached @ $1 = 100c + 1M cache reads @ $0.10 = 10c = 110 cents.
        assert in_cents == pytest.approx(110.0)

    def test_override_cache_is_tenant_scoped(self) -> None:
        # Both tenants have the same configuration id; only tenant A prices it.
        tenant_a, tenant_b = _new_session(), _new_session()
        a_config = _seed_config(tenant_a, "gpt-6-sol")
        b_config = _seed_config(tenant_b, "gpt-6-sol")
        assert a_config == b_config
        _add_override(tenant_a, a_config, 1.0, 2.0)

        token = CURRENT_TENANT_ID_CONTEXTVAR.set("tenant_a")
        try:
            a_in, a_out = compute_cost_cents(
                "gpt-6-sol",
                "openai",
                prompt_tokens=1_000_000,
                completion_tokens=1_000_000,
                db_session=tenant_a,
                model_configuration_id=a_config,
            )
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
        assert (a_in, a_out) == pytest.approx((100.0, 200.0))

        token = CURRENT_TENANT_ID_CONTEXTVAR.set("tenant_b")
        try:
            b_in, b_out = compute_cost_cents(
                "gpt-6-sol",
                "openai",
                prompt_tokens=1_000_000,
                completion_tokens=1_000_000,
                db_session=tenant_b,
                model_configuration_id=b_config,
            )
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
        assert (b_in, b_out) == pytest.approx((400.0, 1500.0))


class TestGetOverride:
    def test_returns_none_when_absent(self, db_session: Session) -> None:
        assert cost_overrides.get_override(db_session, 999) is None

    def test_returns_rates_when_present(self, db_session: Session) -> None:
        config_id = _seed_config(db_session, "claude-x", "anthropic")
        _add_override(db_session, config_id, 3.0, 15.0)

        rates = cost_overrides.get_override(db_session, config_id)
        assert rates is not None
        assert rates.input_cost_per_mtok == 3.0
        assert rates.output_cost_per_mtok == 15.0
        assert rates.cache_read_cost_per_mtok is None

    def test_cache_invalidation_picks_up_new_row(self, db_session: Session) -> None:
        config_id = _seed_config(db_session, "late-model")
        assert cost_overrides.get_override(db_session, config_id) is None
        _add_override(db_session, config_id, 4.0, 8.0)
        # Stale cache still says None until invalidated.
        assert cost_overrides.get_override(db_session, config_id) is None
        cost_overrides.invalidate_override_cache()
        assert cost_overrides.get_override(
            db_session, config_id
        ) == cost_overrides.CostOverrideRates(
            input_cost_per_mtok=4.0,
            output_cost_per_mtok=8.0,
            cache_read_cost_per_mtok=None,
        )

    def test_expired_snapshot_reloads(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now = 0.0
        loads = 0
        monkeypatch.setattr(
            cost_overrides,
            "_cache",
            cost_overrides.TTLCache(
                maxsize=10,
                ttl=60,
                timer=lambda: now,
            ),
        )

        def _load(_db_session: Session) -> dict[int, cost_overrides.CostOverrideRates]:
            nonlocal loads
            loads += 1
            return {
                1: cost_overrides.CostOverrideRates(
                    input_cost_per_mtok=float(loads),
                    output_cost_per_mtok=float(loads),
                    cache_read_cost_per_mtok=None,
                )
            }

        monkeypatch.setattr(cost_overrides, "_load_cache", _load)
        first = cost_overrides.get_override(db_session, 1)
        assert first is not None
        assert first.input_cost_per_mtok == 1.0

        now = 61.0
        second = cost_overrides.get_override(db_session, 1)
        assert second is not None
        assert second.input_cost_per_mtok == 2.0

        def _fail_load(_: Session) -> dict[int, cost_overrides.CostOverrideRates]:
            raise RuntimeError("database unavailable")

        monkeypatch.setattr(cost_overrides, "_load_cache", _fail_load)
        now = 122.0
        stale = cost_overrides.get_override(db_session, 1)
        assert stale == second

    def test_invalidation_during_reload_discards_stale_snapshot(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        loads = 0

        def _load(_db_session: Session) -> dict[int, cost_overrides.CostOverrideRates]:
            nonlocal loads
            loads += 1
            if loads == 1:
                cost_overrides.invalidate_override_cache()
                return {
                    1: cost_overrides.CostOverrideRates(
                        input_cost_per_mtok=1.0,
                        output_cost_per_mtok=1.0,
                        cache_read_cost_per_mtok=None,
                    )
                }
            return {
                1: cost_overrides.CostOverrideRates(
                    input_cost_per_mtok=2.0,
                    output_cost_per_mtok=2.0,
                    cache_read_cost_per_mtok=None,
                )
            }

        monkeypatch.setattr(cost_overrides, "_load_cache", _load)
        assert cost_overrides.get_override(
            db_session, 1
        ) == cost_overrides.CostOverrideRates(
            input_cost_per_mtok=2.0,
            output_cost_per_mtok=2.0,
            cache_read_cost_per_mtok=None,
        )


@pytest.mark.parametrize(
    ("model", "provider", "prompt", "tier"),
    [
        ("claude-haiku-5-5", "anthropic", 100_000, None),
        ("claude-haiku-5-5", "anthropic", 100_001, 100_000),
        ("gpt-6-sol", "openai", 272_000, None),
        ("gpt-6-sol", "openai", 900_000, 272_000),
        ("gemini-3.1-pro-preview", "gemini", 200_001, 200_000),
        # Two tiers: the highest one below the prompt.
        ("qwen/qwen3.7-flash", "openrouter", 40_000, 32_000),
        ("qwen/qwen3.7-flash", "openrouter", 300_000, 256_000),
        # Flat price across the context window.
        ("claude-sonnet-5-5", "anthropic", 900_000, None),
        ("llama3", "ollama_chat", 900_000, None),
        ("claude-unpriced-test-model", "anthropic", 900_000, None),
    ],
)
def test_context_tier_below(
    model: str, provider: str, prompt: int, tier: int | None
) -> None:
    assert context_tier_below(model, provider, prompt) == tier


def test_context_tier_below_reads_tiers_as_pricing_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocks: dict[str, dict[str, Any]] = {
        "legacy": {"input": 1, "context_over_200k": {"input": 2}},
        # Explicit tiers win over the legacy block, as in pricing.
        "both": {
            "input": 1,
            "context_over_200k": {"input": 2},
            "tiers": [{"tier": {"type": "context", "size": 128_000}, "input": 2}],
        },
    }
    monkeypatch.setattr(cost_mod, "find_model_cost", lambda _p, model: blocks[model])
    assert context_tier_below("legacy", "x", 200_001) == 200_000
    assert context_tier_below("legacy", "x", 150_000) is None
    assert context_tier_below("both", "x", 150_000) == 128_000
    assert compute_cost_cents("both", "x", 150_000, 0)[0] == pytest.approx(
        150_000 * 2 / 1_000_000 * 100
    )


@pytest.mark.parametrize(
    ("model", "provider", "tier"),
    [
        ("claude-haiku-5-5", "anthropic", 100_000),
        ("gpt-6-sol", "openai", 272_000),
        # A tier below 100K would compact almost every turn, so it is skipped.
        ("qwen/qwen3.7-flash", "openrouter", 256_000),
        ("claude-sonnet-5-5", "anthropic", None),
    ],
)
def test_default_context_tier(model: str, provider: str, tier: int | None) -> None:
    assert default_context_tier(model, provider) == tier
