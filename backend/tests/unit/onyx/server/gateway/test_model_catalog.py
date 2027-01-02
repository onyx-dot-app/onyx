from onyx.llm.constants import LlmProviderNames
from onyx.llm.model_capabilities import get_model_map, llm_max_input_tokens
from onyx.server.gateway.model_catalog import build_gateway_model_catalog
from onyx.server.manage.llm.models import LLMProviderView, ModelConfigurationView


def _model(
    name: str,
    *,
    visible: bool = True,
    supports_image_input: bool = False,
    supports_reasoning: bool = False,
) -> ModelConfigurationView:
    return ModelConfigurationView(
        name=name,
        display_name=name,
        is_enabled=visible,
        supports_image_input=supports_image_input,
        supports_reasoning=supports_reasoning,
    )


def _provider(
    provider_id: int,
    provider_type: str,
    display_name: str,
    models: list[ModelConfigurationView],
) -> LLMProviderView:
    return LLMProviderView(
        id=provider_id,
        name=display_name,
        provider=provider_type,
        api_key=None,
        model_configurations=models,
    )


def test_catalog_filters_and_resolves_effective_gateway_capabilities() -> None:
    later_provider = _provider(
        8,
        "openai",
        "Zulu",
        [
            _model("text-model"),
            _model("hidden-model", visible=False, supports_image_input=True),
        ],
    )
    earlier_provider = _provider(
        3,
        "anthropic",
        "Alpha",
        [
            _model(
                "vision-reasoner",
                supports_image_input=True,
                supports_reasoning=True,
            )
        ],
    )

    catalog = build_gateway_model_catalog([later_provider, earlier_provider])

    assert [model.id for model in catalog] == [
        "3/vision-reasoner",
        "8/text-model",
    ]

    vision_model, text_model = catalog
    assert vision_model.provider == "anthropic"
    assert vision_model.capabilities.input_modalities == ("text", "image")
    assert vision_model.capabilities.output_modalities == ("text",)
    assert vision_model.capabilities.supports_reasoning is True
    assert vision_model.capabilities.supports_tool_calls is True
    assert vision_model.capabilities.supports_temperature is False
    assert vision_model.capabilities.supports_interleaved_reasoning is False

    assert text_model.provider == "openai"
    assert text_model.capabilities.input_modalities == ("text",)
    assert text_model.capabilities.supports_reasoning is False


def test_catalog_excludes_decision_only_models_but_keeps_dual_capability() -> None:
    provider = _provider(
        3,
        "openrouter",
        "OpenRouter",
        [
            ModelConfigurationView(
                name="typesafe/system-one",
                supports_chat=False,
                supports_decisions=True,
                is_enabled=True,
                supports_image_input=False,
            ),
            ModelConfigurationView(
                name="openai/gpt-6-luna",
                supports_chat=True,
                supports_decisions=True,
                is_enabled=True,
                supports_image_input=False,
            ),
        ],
    )

    assert [model.id for model in build_gateway_model_catalog([provider])] == [
        "3/openai/gpt-6-luna"
    ]


def test_claude_deployment_on_azure_reports_the_foundry_context_window() -> None:
    (model,) = build_gateway_model_catalog(
        [_provider(4, LlmProviderNames.AZURE, "Azure", [_model("claude-opus-4-1")])]
    )

    assert model.max_input_tokens == llm_max_input_tokens(
        model_map=get_model_map(),
        model_name="claude-opus-4-1",
        model_provider=LlmProviderNames.ANTHROPIC,
    )


def test_an_uncataloged_base_model_reports_no_limits_of_its_alias() -> None:
    (model,) = build_gateway_model_catalog(
        [
            _provider(
                4,
                LlmProviderNames.AZURE,
                "Azure",
                [
                    ModelConfigurationView(
                        name="gpt-6-luna",
                        base_model="team-private-model",
                        display_name="gpt-6-luna",
                        is_enabled=True,
                        supports_image_input=False,
                    )
                ],
            )
        ]
    )

    assert model.max_input_tokens is None


def test_a_blank_model_name_does_not_break_the_catalog() -> None:
    models = build_gateway_model_catalog(
        [
            _provider(
                4, LlmProviderNames.AZURE, "Azure", [_model(""), _model("gpt-6-luna")]
            )
        ]
    )

    assert [model.id for model in models][-1] == "4/gpt-6-luna"
