"""Tests for ModelConfigurationView.from_model.

These tests verify the flow plumbing:
- Stored flow takes precedence over the heuristic on the read path.
- Heuristic fires correctly when no flow is stored (legacy / static providers).
"""

from unittest.mock import MagicMock, patch

from onyx.db.enums import LLMModelFlowType
from onyx.db.llm import _stored_max_input_tokens
from onyx.llm.constants import LlmProviderNames
from onyx.llm.model_capabilities import get_max_input_tokens
from onyx.llm.models import ReasoningEffort
from onyx.server.manage.llm.models import (
    LLMProviderDescriptor,
    ModelConfigurationView,
)


class TestModelConfigurationViewFromModelDynamic:
    """Tests for the dynamic/custom-config branch of ModelConfigurationView.from_model."""

    DYNAMIC_PROVIDER = "lm_studio"

    def test_supports_reasoning_from_stored_flow(self) -> None:
        """Stored REASONING flow → supports_reasoning=True regardless of model name."""
        mc = _make_model_config(
            name="My Custom Bot",
            display_name="My Custom Bot",
            flow_types=[
                LLMModelFlowType.CHAT,
                LLMModelFlowType.REASONING,
            ],
        )

        view = ModelConfigurationView.from_model(mc, self.DYNAMIC_PROVIDER)

        assert view.supports_reasoning is True

    def test_supports_reasoning_falls_back_to_name_heuristic(self) -> None:
        """No stored flow but name matches heuristic → supports_reasoning=True."""
        mc = _make_model_config(
            name="deepseek-r1-8b",
            display_name="DeepSeek R1 8B",
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = ModelConfigurationView.from_model(mc, self.DYNAMIC_PROVIDER)

        assert view.supports_reasoning is True

    def test_supports_reasoning_false_when_no_flow_and_no_name_match(self) -> None:
        """No stored flow and generic name → supports_reasoning=False."""
        mc = _make_model_config(
            name="llama-3-8b",
            display_name="Llama 3 8B",
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = ModelConfigurationView.from_model(mc, self.DYNAMIC_PROVIDER)

        assert view.supports_reasoning is False

    def test_stored_flow_wins_over_non_matching_name(self) -> None:
        """Stored REASONING flow wins even when name wouldn't match the heuristic."""
        mc = _make_model_config(
            name="friendly-chat-bot",
            display_name="Friendly Chat Bot",
            flow_types=[
                LLMModelFlowType.CHAT,
                LLMModelFlowType.REASONING,
            ],
        )

        view = ModelConfigurationView.from_model(mc, self.DYNAMIC_PROVIDER)

        assert view.supports_reasoning is True


class TestModelConfigurationViewVisionFallback:
    """supports_image_input resolution in the dynamic/custom-config branch."""

    STRICT_DYNAMIC_PROVIDER = "lm_studio"
    CUSTOM_CONFIG_PROVIDER = "litellm_proxy"

    def _view(
        self,
        mc: MagicMock,
        provider: str,
        use_stored_display_name: bool,
        litellm_vision: bool,
    ) -> ModelConfigurationView:
        with patch(
            "onyx.server.manage.llm.models.catalog_model_supports_image_input",
            return_value=litellm_vision,
        ):
            return ModelConfigurationView.from_model(
                mc, provider, use_stored_display_name=use_stored_display_name
            )

    def test_stored_vision_flow_wins(self) -> None:
        """Stored VISION flow → True without consulting the cost map."""
        mc = _make_model_config(
            name="gpt-6-sol",
            display_name="GPT-6 Sol",
            flow_types=[LLMModelFlowType.CHAT, LLMModelFlowType.VISION],
        )

        view = self._view(mc, self.CUSTOM_CONFIG_PROVIDER, True, litellm_vision=False)

        assert view.supports_image_input is True

    def test_custom_config_falls_back_to_cost_map(self) -> None:
        """No VISION flow but cost map knows the model → True (the fix)."""
        mc = _make_model_config(
            name="gpt-6-sol",
            display_name="GPT-6 Sol",
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = self._view(mc, self.CUSTOM_CONFIG_PROVIDER, True, litellm_vision=True)

        assert view.supports_image_input is True

    def test_strict_dynamic_provider_falls_back_to_cost_map(self) -> None:
        """Dynamic/aggregator providers (e.g. Bifrost) also fall back to the cost
        map when no VISION flow is stored — a model synced before the source
        reported vision still resolves to True."""
        mc = _make_model_config(
            name="vertex/gemini-3-pro-image-preview",
            display_name="Gemini 3 Pro Image Preview",
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = self._view(mc, self.STRICT_DYNAMIC_PROVIDER, False, litellm_vision=True)

        assert view.supports_image_input is True

    def test_strict_dynamic_provider_false_when_cost_map_unaware(self) -> None:
        """Dynamic provider with no VISION flow and a cost map that doesn't know
        the model → False (no spurious vision support)."""
        mc = _make_model_config(
            name="my-internal-model",
            display_name="My Internal Model",
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = self._view(mc, self.STRICT_DYNAMIC_PROVIDER, False, litellm_vision=False)

        assert view.supports_image_input is False

    def test_custom_config_false_when_cost_map_unaware(self) -> None:
        """No VISION flow and cost map doesn't know the model → False."""
        mc = _make_model_config(
            name="my-internal-model",
            display_name="My Internal Model",
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = self._view(mc, self.CUSTOM_CONFIG_PROVIDER, True, litellm_vision=False)

        assert view.supports_image_input is False

    def test_deployment_alias_reveals_vision_support(self) -> None:
        """The model row's own name is opaque; only the deployment alias,
        left unpatched here, is what the real cost map recognizes."""
        mc = _make_model_config(
            name="friendly-deploy-6",
            display_name="Friendly Deploy",
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = ModelConfigurationView.from_model(
            mc,
            self.CUSTOM_CONFIG_PROVIDER,
            use_stored_display_name=True,
            deployment_name="gpt-6.1-sol",
        )

        assert view.supports_image_input is True


class TestModelConfigurationViewReasoningFallback:
    """supports_reasoning resolution in the dynamic/custom-config branch:
    stored flow → LiteLLM cost map → name-substring heuristic."""

    DYNAMIC_PROVIDER = "bifrost"

    def _view(self, mc: MagicMock, litellm_reasoning: bool) -> ModelConfigurationView:
        with patch(
            "onyx.server.manage.llm.models.model_is_reasoning_model",
            return_value=litellm_reasoning,
        ):
            return ModelConfigurationView.from_model(mc, self.DYNAMIC_PROVIDER)

    def test_stored_reasoning_flow_wins(self) -> None:
        """Stored REASONING flow → True without consulting the cost map."""
        mc = _make_model_config(
            name="friendly-chat-bot",
            display_name="Friendly Chat Bot",
            flow_types=[LLMModelFlowType.CHAT, LLMModelFlowType.REASONING],
        )

        view = self._view(mc, litellm_reasoning=False)

        assert view.supports_reasoning is True

    def test_falls_back_to_cost_map(self) -> None:
        """No REASONING flow but the cost map knows the model → True (the fix);
        vendor-prefixed IDs like this don't match the substring heuristic."""
        mc = _make_model_config(
            name="anthropic/claude-sonnet-4-5",
            display_name="Claude Sonnet 4.5",
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = self._view(mc, litellm_reasoning=True)

        assert view.supports_reasoning is True

    def test_falls_back_to_name_heuristic_when_cost_map_unaware(self) -> None:
        """No REASONING flow, cost map miss, but reasoning-named model → True."""
        mc = _make_model_config(
            name="DeepSeek-R1-Distill-Qwen-7B",
            display_name="DeepSeek R1 Distill Qwen 7B",
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = self._view(mc, litellm_reasoning=False)

        assert view.supports_reasoning is True

    def test_false_when_no_flow_and_both_fallbacks_miss(self) -> None:
        """No REASONING flow, cost map unaware, generic name → False."""
        mc = _make_model_config(
            name="openai/gpt-6-sol",
            display_name="GPT-6 Sol",
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = self._view(mc, litellm_reasoning=False)

        assert view.supports_reasoning is False

    def test_deployment_alias_reveals_reasoning_support(self) -> None:
        """The model row's own name is opaque; only the deployment alias,
        left unpatched here, is what the real registry recognizes."""
        mc = _make_model_config(
            name="friendly-deploy-3",
            display_name="Friendly Deploy",
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = ModelConfigurationView.from_model(
            mc, self.DYNAMIC_PROVIDER, deployment_name="gpt-6.1-sol"
        )

        assert view.supports_reasoning is True

    def test_unregistered_claude_alias_reasons_via_version_parse(self) -> None:
        """A Claude deployment alias that misses both LiteLLM's registry and
        the substring heuristic must still resolve True via the version
        parse multi_llm.py's request builder already relies on."""
        mc = _make_model_config(
            name="foundry-deploy-10",
            display_name="Foundry Deploy 10",
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = ModelConfigurationView.from_model(
            mc,
            self.DYNAMIC_PROVIDER,
            deployment_name="prod-deployment-claude-5-opus",
        )

        assert view.supports_reasoning is True


class TestModelConfigurationViewFromModelStatic:
    """Tests for the static provider branch of ModelConfigurationView.from_model."""

    STATIC_PROVIDER = "openai"

    def test_distinguishes_persisted_limit_from_capability_enrichment(self) -> None:
        persisted = self._patched_static_view(
            _make_model_config(
                name="gpt-6-sol",
                display_name=None,
                max_input_tokens=90_000,
            )
        )
        inferred = self._patched_static_view(
            _make_model_config(
                name="gpt-6-sol",
                display_name=None,
                max_input_tokens=None,
            )
        )

        assert persisted.max_input_tokens == 90_000
        assert persisted.configured_max_input_tokens == 90_000
        assert inferred.max_input_tokens == 128_000
        assert inferred.configured_max_input_tokens is None
        assert "configured_max_input_tokens" not in persisted.model_dump()

    def test_supports_reasoning_from_stored_flow(self) -> None:
        """Stored REASONING flow → True even when model_is_reasoning_model returns False."""
        mc = _make_model_config(
            name="o3",
            display_name=None,
            flow_types=[
                LLMModelFlowType.CHAT,
                LLMModelFlowType.REASONING,
            ],
        )

        view = self._patched_static_view(mc, model_is_reasoning=False)

        assert view.supports_reasoning is True

    def test_supports_reasoning_falls_back_to_litellm_heuristic(self) -> None:
        """No stored flow but model_is_reasoning_model returns True → True."""
        mc = _make_model_config(
            name="o3",
            display_name=None,
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = self._patched_static_view(mc, model_is_reasoning=True)

        assert view.supports_reasoning is True

    def test_supports_reasoning_false_when_no_flow_and_heuristic_returns_false(
        self,
    ) -> None:
        """No stored flow and model_is_reasoning_model returns False → False."""
        mc = _make_model_config(
            name="gpt-6-sol",
            display_name=None,
            flow_types=[LLMModelFlowType.CHAT],
        )

        view = self._patched_static_view(mc, model_is_reasoning=False)

        assert view.supports_reasoning is False

    def test_deployment_alias_reveals_reasoning_support(self) -> None:
        """The model row's own name is opaque; only the deployment alias
        (model_is_reasoning_model left unpatched) is what the registry knows."""
        mc = _make_model_config(
            name="foundry-deploy-3",
            display_name=None,
            flow_types=[LLMModelFlowType.CHAT],
        )

        with (
            patch(
                "onyx.server.manage.llm.models.configured_model_max_input_tokens",
                return_value=128000,
            ),
            patch(
                "onyx.server.manage.llm.models.catalog_model_supports_image_input",
                return_value=False,
            ),
            patch(
                "onyx.llm.model_name_parser.parse_litellm_model_name",
            ) as mock_parse,
        ):
            mock_parsed = MagicMock()
            mock_parsed.display_name = mc.name
            mock_parsed.provider_display_name = self.STATIC_PROVIDER
            mock_parsed.vendor = None
            mock_parsed.version = None
            mock_parsed.region = None
            mock_parse.return_value = mock_parsed

            view = ModelConfigurationView.from_model(
                mc, self.STATIC_PROVIDER, deployment_name="gpt-6.1-sol"
            )

        assert view.supports_reasoning is True

    def test_deployment_alias_reveals_vision_support(self) -> None:
        """The model row's own name is opaque; only the deployment alias
        (catalog_model_supports_image_input left unpatched) is what
        the cost map recognizes."""
        mc = _make_model_config(
            name="foundry-deploy-7",
            display_name=None,
            flow_types=[LLMModelFlowType.CHAT],
        )

        with (
            patch(
                "onyx.server.manage.llm.models.configured_model_max_input_tokens",
                return_value=128000,
            ),
            patch(
                "onyx.server.manage.llm.models.model_is_reasoning_model",
                return_value=False,
            ),
            patch(
                "onyx.llm.model_name_parser.parse_litellm_model_name",
            ) as mock_parse,
        ):
            mock_parsed = MagicMock()
            mock_parsed.display_name = mc.name
            mock_parsed.provider_display_name = self.STATIC_PROVIDER
            mock_parsed.vendor = None
            mock_parsed.version = None
            mock_parsed.region = None
            mock_parse.return_value = mock_parsed

            view = ModelConfigurationView.from_model(
                mc, self.STATIC_PROVIDER, deployment_name="gpt-6.1-sol"
            )

        assert view.supports_image_input is True

    def test_unregistered_claude_alias_reasons_via_version_parse(self) -> None:
        """Same gap as the dynamic branch's version above: a Claude alias
        LiteLLM's registry and model_is_reasoning_model both miss (patched
        False here) must still resolve True via the version parse."""
        mc = _make_model_config(
            name="foundry-deploy-11",
            display_name=None,
            flow_types=[LLMModelFlowType.CHAT],
        )

        with (
            patch(
                "onyx.server.manage.llm.models.configured_model_max_input_tokens",
                return_value=128000,
            ),
            patch(
                "onyx.server.manage.llm.models.model_is_reasoning_model",
                return_value=False,
            ),
            patch(
                "onyx.llm.model_name_parser.parse_litellm_model_name",
            ) as mock_parse,
        ):
            mock_parsed = MagicMock()
            mock_parsed.display_name = mc.name
            mock_parsed.provider_display_name = self.STATIC_PROVIDER
            mock_parsed.vendor = None
            mock_parsed.version = None
            mock_parsed.region = None
            mock_parse.return_value = mock_parsed

            view = ModelConfigurationView.from_model(
                mc,
                self.STATIC_PROVIDER,
                deployment_name="prod-deployment-claude-5-opus",
            )

        assert view.supports_reasoning is True

    def _patched_static_view(
        self,
        mc: MagicMock,
        model_is_reasoning: bool = False,
    ) -> ModelConfigurationView:
        """Call from_model with the LiteLLM-touching helpers patched out."""
        with (
            patch(
                "onyx.server.manage.llm.models.model_is_reasoning_model",
                return_value=model_is_reasoning,
            ),
            patch(
                "onyx.server.manage.llm.models.configured_model_max_input_tokens",
                return_value=128000,
            ),
            patch(
                "onyx.server.manage.llm.models.catalog_model_supports_image_input",
                return_value=False,
            ),
            patch(
                "onyx.llm.model_name_parser.parse_litellm_model_name",
            ) as mock_parse,
        ):
            mock_parsed = MagicMock()
            mock_parsed.display_name = mc.name
            mock_parsed.provider_display_name = self.STATIC_PROVIDER
            mock_parsed.vendor = None
            mock_parsed.version = None
            mock_parsed.region = None
            mock_parse.return_value = mock_parsed

            return ModelConfigurationView.from_model(mc, self.STATIC_PROVIDER)


# LLMProviderDescriptor.from_model — is_recommended_default marking
#
# This flag is the only signal the (non-admin) Craft model picker uses to badge
# and default-select the provider's recommended model on /llm/provider, so it
# must be set on exactly the recommended-default model.


class TestLLMProviderDescriptorRecommendedDefault:
    @staticmethod
    def _provider_model(provider: str = "anthropic") -> MagicMock:
        m = MagicMock()
        m.id = 1
        m.name = provider.title()
        m.provider = provider
        m.custom_config = None
        return m

    @staticmethod
    def _view(name: str) -> ModelConfigurationView:
        return ModelConfigurationView(
            name=name, is_enabled=True, supports_image_input=False
        )

    def _from_model(
        self,
        provider_model: MagicMock,
        views: list[ModelConfigurationView],
        default: str,
    ) -> LLMProviderDescriptor:
        with (
            patch(
                "onyx.server.manage.llm.models.filter_model_configurations",
                return_value=views,
            ),
            patch(
                "onyx.llm.well_known_providers.llm_provider_options."
                "fetch_default_model_for_provider",
                return_value=default,
            ),
        ):
            return LLMProviderDescriptor.from_model(
                provider_model, provider_model.model_configurations, None
            )

    def test_marks_only_the_recommended_default_model(self) -> None:
        descriptor = self._from_model(
            self._provider_model(),
            [self._view("claude-opus-4-8"), self._view("claude-sonnet-4-6")],
            default="claude-opus-4-8",
        )
        flags = {
            m.name: m.is_recommended_default for m in descriptor.model_configurations
        }
        assert flags == {"claude-opus-4-8": True, "claude-sonnet-4-6": False}

    def test_nothing_flagged_when_default_not_among_configured_models(self) -> None:
        # The recommended default isn't configured → no model flagged (the picker
        # falls back to the first visible model).
        descriptor = self._from_model(
            self._provider_model(),
            [self._view("claude-sonnet-4-6")],
            default="claude-opus-4-8",
        )
        assert all(
            not m.is_recommended_default for m in descriptor.model_configurations
        )

    def test_threads_provider_deployment_name_into_filter(self) -> None:
        # The provider row's deployment alias must reach
        # filter_model_configurations, or a model whose identity lives only
        # in that alias would silently lose its resolved reasoning efforts.
        provider_model = self._provider_model("azure")
        provider_model.deployment_name = "gpt-6.1-sol"
        provider_model.model_configurations = []

        with (
            patch(
                "onyx.server.manage.llm.models.filter_model_configurations",
                return_value=[],
            ) as mock_filter,
            patch(
                "onyx.llm.well_known_providers.llm_provider_options."
                "fetch_default_model_for_provider",
                return_value=None,
            ),
        ):
            LLMProviderDescriptor.from_model(
                provider_model, provider_model.model_configurations, None
            )

        assert mock_filter.call_args.kwargs["deployment_name"] == "gpt-6.1-sol"


class TestSupportedReasoningEfforts:
    """The picker offers exactly the levels the request builder can deliver, so
    the view has to resolve them from the provider and its wire protocol."""

    def test_openai_model_behind_a_gateway_offers_xhigh(self) -> None:
        """Bifrost addresses models as "vendor/model". Reading the vendor off
        the name is what keeps xhigh available here."""
        view = ModelConfigurationView.from_model(
            _make_model_config(name="openai/gpt-6.1-sol", display_name="GPT-6.1 Sol"),
            "bifrost",
            custom_config={"bifrost_api_mode": "chat_completions"},
        )

        assert ReasoningEffort.XHIGH in view.supported_reasoning_efforts

    def test_unknown_gateway_model_stops_at_high(self) -> None:
        """LiteLLM's fallback mapping clamps xhigh, so it must not be offered."""
        view = ModelConfigurationView.from_model(
            _make_model_config(name="google/gemini-3-pro", display_name="Gemini 3 Pro"),
            "bifrost",
            custom_config={"bifrost_api_mode": "chat_completions"},
        )

        assert view.supported_reasoning_efforts[-1] is ReasoningEffort.HIGH

    def test_static_provider_branch_populates_efforts(self) -> None:
        """The LiteLLM-enriched branch answers too, not just the dynamic one."""
        view = ModelConfigurationView.from_model(
            _make_model_config(name="gpt-6.1-sol", display_name=None), "openai"
        )

        assert ReasoningEffort.XHIGH in view.supported_reasoning_efforts

    def test_deployment_alias_reveals_openai_family_and_xhigh(self) -> None:
        """A custom provider (e.g. Azure AI Foundry) may carry the model
        identity only in the deployment alias, while the model row's own
        name is an opaque label. Mirrors the request builder's
        model_identity_names handling in multi_llm.py."""
        view = ModelConfigurationView.from_model(
            _make_model_config(name="foundry-deploy-1", display_name="Deploy 1"),
            "azure",
            deployment_name="gpt-6.1-sol",
        )

        assert ReasoningEffort.XHIGH in view.supported_reasoning_efforts


def _make_model_config(
    name: str = "some-model",
    display_name: str | None = "Some Model",
    flow_types: list[LLMModelFlowType] | None = None,
    max_input_tokens: int | None = None,
    is_enabled: bool = True,
    supports_image_input: bool | None = None,
    reasoning_effort_max: ReasoningEffort | None = None,
    reasoning_effort_default: ReasoningEffort | None = None,
    temperature_default: float | None = None,
    base_model: str | None = None,
) -> MagicMock:
    """Build a minimal mock ModelConfiguration DB row."""
    mc = MagicMock()
    mc.name = name
    mc.base_model = base_model
    mc.display_name = display_name
    mc.custom_display_name = None
    mc.max_input_tokens = max_input_tokens
    mc.is_enabled = is_enabled
    mc.supports_image_input = supports_image_input
    mc.reasoning_effort_max = reasoning_effort_max
    mc.reasoning_effort_default = reasoning_effort_default
    mc.temperature_default = temperature_default
    mc.llm_model_flow_types = (
        flow_types if flow_types is not None else [LLMModelFlowType.CHAT]
    )
    return mc


# ModelConfigurationView.from_model: TrueFoundry labels and limits


class TestModelConfigurationViewTrueFoundry:
    """A fabricated limit would be echoed back by the edit form and frozen, so
    a missing one must stay unset."""

    def test_stored_label_kept_and_missing_limit_stays_unset(self) -> None:
        mc = _make_model_config(
            name="openai-backup/gpt-4o-mini",
            display_name="openai-backup/gpt-4o-mini",
            max_input_tokens=None,
        )
        with patch(
            "onyx.server.manage.llm.models.configured_model_max_input_tokens",
            return_value=128_000,
        ) as catalog_lookup:
            view = ModelConfigurationView.from_model(mc, "truefoundry")

        assert view.display_name == "openai-backup/gpt-4o-mini"
        assert view.max_input_tokens is None
        assert view.configured_max_input_tokens is None
        catalog_lookup.assert_not_called()


def test_round_tripped_context_window_of_an_aliased_deployment_is_not_pinned() -> None:
    """The edit form echoes the view's resolved limit back; the save must see
    it as the same default, not pin it."""
    echoed = ModelConfigurationView.from_model(
        _make_model_config(
            name="my-opus", max_input_tokens=None, base_model="claude-opus-4-1"
        ),
        LlmProviderNames.AZURE,
    ).max_input_tokens

    assert (
        _stored_max_input_tokens(
            provider=LlmProviderNames.AZURE,
            deployment_name=None,
            model_name="my-opus",
            base_model="claude-opus-4-1",
            max_input_tokens=echoed,
            existing_max_input_tokens=None,
        )
        is None
    )


def test_aliased_claude_deployment_takes_its_base_model_identity() -> None:
    mc = _make_model_config(
        name="my-sonnet",
        display_name=None,
        max_input_tokens=None,
        base_model="claude-sonnet-4-5",
    )

    view = ModelConfigurationView.from_model(mc, LlmProviderNames.AZURE)

    assert view.base_model == "claude-sonnet-4-5"
    assert view.max_input_tokens == get_max_input_tokens(
        model_name="claude-sonnet-4-5", model_provider=LlmProviderNames.ANTHROPIC
    )
    assert view.supports_reasoning is True
    assert view.supports_image_input is True


# ModelConfigurationView.from_model: catalog-owned capabilities


def test_view_marks_a_catalog_model_on_a_custom_provider() -> None:
    """A custom provider row whose type and name the catalog knows takes its
    capabilities from the catalog, so the view says so."""
    mc = _make_model_config(name="claude-sonnet-4-5", display_name=None)

    view = ModelConfigurationView.from_model(mc, LlmProviderNames.ANTHROPIC)

    assert view.capabilities_from_catalog is True


def test_view_does_not_mark_a_model_the_catalog_does_not_know() -> None:
    mc = _make_model_config(name="my-private-finetune", display_name=None)

    view = ModelConfigurationView.from_model(mc, LlmProviderNames.ANTHROPIC)

    assert view.capabilities_from_catalog is False


def test_fixed_azure_picker_hides_conflicting_models_even_on_search() -> None:
    provider = MagicMock(
        id=1, provider="azure", deployment_name="gpt-5", custom_config=None
    )
    provider.name = "Production"
    actual = _make_model_config("gpt-5", is_enabled=False)
    other = _make_model_config("gpt-4o")
    provider.model_configurations = [actual, other, _make_model_config("gpt-4.1")]
    assert not LLMProviderDescriptor.from_model(
        provider, [other], None
    ).model_configurations
    provider.model_configurations = [other]
    assert [
        m.name
        for m in LLMProviderDescriptor.from_model(
            provider, [other], None
        ).model_configurations
    ] == ["gpt-4o"]
