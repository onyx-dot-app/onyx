import pytest

from onyx.llm.api_surfaces import LlmApiSurface
from onyx.llm.constants import LlmProviderNames
from onyx.llm.model_capabilities import (
    ReasoningParamStyle,
    anthropic_identity_is_always_thinking,
    anthropic_thinking_is_always_on,
    anthropic_turns_thinking_off_between_tools,
    gemini_lowest_thinking_level_is_low,
    glm_lowest_reasoning_level_is_low,
    is_openai_registry_model_name,
    kimi_lowest_reasoning_level_is_low,
    model_supports_named_tool_choice,
    openai_chat_tools_require_reasoning_none,
    parse_anthropic_model_version,
    parse_gemini_version,
    parse_glm_version,
    parse_kimi_version,
    parse_openai_gpt_version,
    resolve_reasoning_param_style,
    supported_reasoning_efforts,
)
from onyx.llm.models import ReasoningEffort

CHAT_COMPLETIONS = LlmApiSurface.OPENAI_CHAT_COMPLETIONS
RESPONSES = LlmApiSurface.OPENAI_RESPONSES


@pytest.mark.parametrize(
    "model_name, expected",
    [
        # Tier-first, hyphenated
        ("claude-opus-4-8", (4, 8)),
        ("claude-opus-4-7", (4, 7)),
        ("claude-sonnet-4-6", (4, 6)),
        ("claude-sonnet-4-5", (4, 5)),
        # Tier-first, dot-separated
        ("claude-opus-4.8", (4, 8)),
        ("claude-opus-4.7", (4, 7)),
        # Version-first (litellm_proxy / reversed schemes)
        ("claude-4-8-opus", (4, 8)),
        ("claude-4.8-opus", (4, 8)),
        ("claude-4-7-opus", (4, 7)),
        ("claude-4.7-opus", (4, 7)),
        ("claude-sonnet-5", (5, 0)),
        ("claude-5-sonnet", (5, 0)),
        ("claude-fable-5", (5, 0)),
        ("claude-5-fable", (5, 0)),
        ("claude-mythos-5", (5, 0)),
        ("claude-5-mythos", (5, 0)),
        ("claude-opus-5", (5, 0)),
        ("claude-5-opus", (5, 0)),
        ("claude-opus-4-8@20260101", (4, 8)),
        ("claude-sonnet-5@20260203", (5, 0)),
        ("claude-opus-4-5@20251101", (4, 5)),
        ("claude-3-5-sonnet-20241022", (3, 5)),
        # Legacy naming
        ("claude-3-7-sonnet", (3, 7)),
        ("anthropic/claude-opus-4-8", (4, 8)),
        ("bedrock/anthropic.claude-opus-4-7", (4, 7)),
        ("us.anthropic.claude-opus-4-7-20260101-v1:0", (4, 7)),
        ("global.anthropic.claude-opus-4-8-20260301-v1:0", (4, 8)),
        ("anthropic.claude-sonnet-4-20250514-v1:0", (4, 0)),
        ("gpt-5.2", None),
        ("gemini-2.5-pro", None),
    ],
)
def test_parse_anthropic_model_version(
    model_name: str, expected: tuple[int, int] | None
) -> None:
    assert parse_anthropic_model_version(model_name) == expected


@pytest.mark.parametrize(
    "model_name, expected",
    [
        ("gpt-5.1", True),
        ("o3", True),
        # Aggregators address models as "vendor/model"
        ("openai/gpt-5.1", True),
        ("openai/o3", True),
        ("anthropic/claude-opus-4-7", False),
        ("google/gemini-3-pro", False),
        ("llama3.1", False),
        ("", False),
    ],
)
def test_is_openai_registry_model_name(model_name: str, expected: bool) -> None:
    assert is_openai_registry_model_name(model_name) is expected


@pytest.mark.parametrize(
    "model_name, expected",
    [
        ("gpt-5.6-sol", (5, 6)),
        ("gpt-5.4-mini", (5, 4)),
        ("gpt-5", (5, 0)),
        ("gpt-6-luna", (6, 0)),
        # Gateway vendor prefixes and Azure deployment aliases
        ("azure/gpt-5.6-sol", (5, 6)),
        ("bedrock_mantle/openai.gpt-5.6-luna", (5, 6)),
        ("gpt-5.6-sol-01-ptu", (5, 6)),
        # Azure spells GPT-3.5 without the dot
        ("gpt-35-turbo", (3, 5)),
        ("gpt-35-turbo-16k", (3, 5)),
        # "gpt-" glued to another word, or with no version after it, is not GPT
        ("chatgpt-6-luna", None),
        ("gpt-oss-120b", None),
        ("claude-sonnet-5", None),
        ("o3", None),
    ],
)
def test_parse_openai_gpt_version(
    model_name: str, expected: tuple[int, int] | None
) -> None:
    assert parse_openai_gpt_version(model_name) == expected


@pytest.mark.parametrize(
    "model_name, expected",
    [
        # gpt-5.4 is the first release to reject tools alongside reasoning
        # over chat completions. Its -mini and -nano variants do too.
        ("gpt-5.4", True),
        ("gpt-5.4-mini", True),
        ("gpt-5.4-nano", True),
        ("gpt-5.5", True),
        ("gpt-5.6-sol", True),
        ("gpt-5.2", False),
        ("gpt-5", False),
        ("gpt-6-luna", True),
        ("gpt-35-turbo", False),
        ("claude-sonnet-5", False),
    ],
)
def test_openai_chat_tools_require_reasoning_none(
    model_name: str, expected: bool
) -> None:
    assert openai_chat_tools_require_reasoning_none(model_name) is expected


@pytest.mark.parametrize(
    "provider, model_name, api_surface, expected_style",
    [
        (LlmProviderNames.OPENAI, "gpt-5.1", None, ReasoningParamStyle.OPENAI),
        (LlmProviderNames.AZURE, "gpt-5.1", None, ReasoningParamStyle.OPENAI),
        (
            LlmProviderNames.LITELLM_PROXY,
            "gpt-5.1",
            None,
            ReasoningParamStyle.OPENAI,
        ),
        (
            LlmProviderNames.BIFROST,
            "openai/gpt-5.1",
            CHAT_COMPLETIONS,
            ReasoningParamStyle.OPENAI,
        ),
        (
            LlmProviderNames.BIFROST,
            "openai/gpt-5.1",
            RESPONSES,
            ReasoningParamStyle.OPENAI,
        ),
        (
            LlmProviderNames.OPENAI_COMPATIBLE,
            "gpt-5.1",
            CHAT_COMPLETIONS,
            ReasoningParamStyle.OPENAI,
        ),
        # Claude behind such a gateway: format follows the surface, not the vendor.
        (
            LlmProviderNames.BIFROST,
            "anthropic/claude-opus-4-7",
            CHAT_COMPLETIONS,
            ReasoningParamStyle.OPENAI,
        ),
        (
            LlmProviderNames.ANTHROPIC,
            "claude-opus-4-7",
            None,
            ReasoningParamStyle.ANTHROPIC_ADAPTIVE,
        ),
        (
            LlmProviderNames.BEDROCK,
            "us.anthropic.claude-opus-4-7-20260101-v1:0",
            None,
            ReasoningParamStyle.ANTHROPIC_ADAPTIVE,
        ),
        (
            LlmProviderNames.ANTHROPIC,
            "claude-3-7-sonnet",
            None,
            ReasoningParamStyle.ANTHROPIC_BUDGET,
        ),
        (
            LlmProviderNames.BEDROCK,
            "anthropic.claude-sonnet-4-20250514-v1:0",
            None,
            ReasoningParamStyle.ANTHROPIC_BUDGET,
        ),
        # Bedrock's GPT-5+ take reasoning.effort; gpt-oss keeps LiteLLM's mapping.
        (
            LlmProviderNames.BEDROCK,
            "us.openai.gpt-6-sol",
            None,
            ReasoningParamStyle.OPENAI,
        ),
        (
            LlmProviderNames.BEDROCK,
            "global.openai.gpt-5.6-luna",
            None,
            ReasoningParamStyle.OPENAI,
        ),
        (
            LlmProviderNames.BEDROCK_CONVERSE,
            "us.openai.gpt-5.6-terra",
            None,
            ReasoningParamStyle.OPENAI,
        ),
        (
            LlmProviderNames.BEDROCK,
            "openai.gpt-oss-120b-1:0",
            None,
            ReasoningParamStyle.LITELLM_EFFORT,
        ),
        (
            LlmProviderNames.VERTEX_AI,
            "gemini-3-pro",
            None,
            ReasoningParamStyle.LITELLM_EFFORT,
        ),
        (
            LlmProviderNames.BIFROST,
            "google/gemini-3-pro",
            CHAT_COMPLETIONS,
            ReasoningParamStyle.LITELLM_EFFORT,
        ),
        (
            LlmProviderNames.OPENROUTER,
            "openai/gpt-5.1",
            None,
            ReasoningParamStyle.LITELLM_EFFORT,
        ),
    ],
)
def test_resolve_reasoning_param_style(
    provider: str,
    model_name: str,
    api_surface: LlmApiSurface | None,
    expected_style: ReasoningParamStyle,
) -> None:
    assert (
        resolve_reasoning_param_style(provider, [model_name], api_surface)
        == expected_style
    )


@pytest.mark.parametrize(
    "provider, model_name, api_surface, xhigh_supported",
    [
        (LlmProviderNames.OPENAI, "gpt-5.1", None, True),
        # The bug this replaced: an OpenAI model behind Bifrost was treated as
        # an unknown model, so xhigh was clamped away and greyed out.
        (LlmProviderNames.BIFROST, "openai/gpt-5.1", CHAT_COMPLETIONS, True),
        (LlmProviderNames.BIFROST, "anthropic/claude-opus-4-7", CHAT_COMPLETIONS, True),
        (LlmProviderNames.ANTHROPIC, "claude-opus-4-7", None, True),
        # Sonnet 5.5 can stop up-front thinking, so the picker keeps off.
        (LlmProviderNames.ANTHROPIC, "claude-sonnet-5-5", None, True),
        (LlmProviderNames.BEDROCK, "us.anthropic.claude-opus-4-8-v1:0", None, True),
        (LlmProviderNames.BEDROCK, "us.openai.gpt-6-luna", None, True),
        # Legacy Anthropic budgets make xhigh indistinguishable from high.
        (LlmProviderNames.ANTHROPIC, "claude-3-7-sonnet", None, False),
        # LiteLLM's per-provider mappings reject or drop xhigh.
        (LlmProviderNames.VERTEX_AI, "gemini-3-pro", None, False),
        (LlmProviderNames.OPENROUTER, "openai/gpt-5.1", None, False),
    ],
)
def test_supported_reasoning_efforts(
    provider: str,
    model_name: str,
    api_surface: LlmApiSurface | None,
    xhigh_supported: bool,
) -> None:
    efforts = supported_reasoning_efforts(provider, [model_name], api_surface)
    assert efforts[:4] == [
        ReasoningEffort.OFF,
        ReasoningEffort.LOW,
        ReasoningEffort.MEDIUM,
        ReasoningEffort.HIGH,
    ]
    assert (ReasoningEffort.XHIGH in efforts) is xhigh_supported


@pytest.mark.parametrize(
    "model_name, always_on",
    [
        ("claude-fable-5", True),
        ("claude-fable-5-1", True),
        ("claude-5-mythos", True),
        ("claude-opus-5", False),
        ("claude-opus-5-5", True),
        ("us.anthropic.claude-opus-5-5", True),
        ("claude-sonnet-5", False),
        ("claude-opus-4-7", False),
        # Pre-adaptive Claude only thinks when the param asks for it.
        ("claude-3-7-sonnet", False),
        # The leading tier word decides, whichever the tier list names first.
        ("claude-opus-4-7-mythos", False),
        ("claude-mythos-5-opus", True),
        ("fable-writer-v2", False),
    ],
)
def test_anthropic_thinking_is_always_on(model_name: str, always_on: bool) -> None:
    assert anthropic_thinking_is_always_on(model_name) is always_on


@pytest.mark.parametrize(
    "model_names, always_on",
    [
        (["claude-fable-5"], True),
        # The deployment alias reaches the provider, so it decides.
        (["claude-fable-5", "claude-opus-5"], False),
        (["claude-opus-5", "claude-fable-5"], True),
        (["my-deployment", "claude-mythos-5-1"], True),
        (["claude-fable-5", "prod-claude-alias"], True),
    ],
)
def test_anthropic_identity_is_always_thinking(
    model_names: list[str], always_on: bool
) -> None:
    assert anthropic_identity_is_always_thinking(model_names) is always_on


@pytest.mark.parametrize(
    "model_name", ["claude-fable-5", "claude-mythos-5-1", "claude-opus-5-5"]
)
def test_always_thinking_models_offer_no_off(model_name: str) -> None:
    """Off would promise a saving these models never honor: they reject both
    thinking.type=disabled and between_tools, so there is no off to send."""
    efforts = supported_reasoning_efforts(
        LlmProviderNames.ANTHROPIC, [model_name], None
    )
    assert ReasoningEffort.OFF not in efforts
    assert efforts[0] is ReasoningEffort.LOW


@pytest.mark.parametrize(
    "model_name, between_tools",
    [
        ("claude-sonnet-5-5", True),
        ("us.anthropic.claude-sonnet-5-5", True),
        ("claude-sonnet-5-5@20260928", True),
        ("claude-sonnet-5", False),
        ("claude-sonnet-4-6", False),
        ("claude-3-7-sonnet", False),
        ("claude-opus-5-5", False),
        ("claude-fable-5-1", False),
    ],
)
def test_anthropic_turns_thinking_off_between_tools(
    model_name: str, between_tools: bool
) -> None:
    assert anthropic_turns_thinking_off_between_tools(model_name) is between_tools


@pytest.mark.parametrize("model_name", ["o1-mini", "o1-preview", "o1-mini-2024-09-12"])
def test_models_rejecting_reasoning_effort_support_no_levels(model_name: str) -> None:
    """These models reason but take no effort parameter on any surface, so the
    picker must offer nothing rather than a slider that changes nothing."""
    assert supported_reasoning_efforts(LlmProviderNames.AZURE, [model_name], None) == []


@pytest.mark.parametrize("model_name", ["gpt-5-chat"])
def test_chat_variants_support_no_levels(model_name: str) -> None:
    """The request builder drops every reasoning param for GPT-5 "-chat"
    registry variants, so the picker must offer no levels either."""
    assert (
        supported_reasoning_efforts(LlmProviderNames.OPENAI, [model_name], None) == []
    )


@pytest.mark.parametrize(
    "model_name, expected",
    [
        ("gemini-3.8-flash", (3, 8)),
        ("vertex_ai/gemini-3.7-flash", (3, 7)),
        ("gemini-3-flash-preview", (3, 0)),
        ("gemini-2.5-pro", (2, 5)),
        ("google/gemini-3.1-pro-preview", (3, 1)),
        ("claude-sonnet-5", None),
        ("gpt-5.5", None),
    ],
)
def test_parse_gemini_version(
    model_name: str, expected: tuple[int, int] | None
) -> None:
    assert parse_gemini_version(model_name) == expected


@pytest.mark.parametrize(
    "model_name, expected",
    [
        ("gemini-3.8-flash", True),
        ("vertex_ai/gemini-3.8-flash", True),
        ("gemini-3.7-flash", True),
        ("gemini-3.6-flash", False),
        ("gemini-3.5-flash", False),
        ("gemini-3.5-flash-lite", False),
        ("gemini-3-flash-preview", False),
        ("gemini-3.1-pro-preview", False),
        ("gemini-2.5-flash", False),
        ("claude-sonnet-5", False),
    ],
)
def test_gemini_lowest_thinking_level_is_low(model_name: str, expected: bool) -> None:
    assert gemini_lowest_thinking_level_is_low(model_name) is expected


@pytest.mark.parametrize(
    "model_provider, model_name, offers_off",
    [
        (LlmProviderNames.VERTEX_AI, "gemini-3.8-flash", False),
        (LlmProviderNames.OPENROUTER, "google/gemini-3.8-flash", False),
        (LlmProviderNames.VERTEX_AI, "gemini-3.5-flash", True),
        (LlmProviderNames.VERTEX_AI, "gemini-3.1-pro-preview", True),
    ],
)
def test_gemini_flash_without_off_level_hides_off(
    model_provider: str, model_name: str, offers_off: bool
) -> None:
    efforts = supported_reasoning_efforts(model_provider, [model_name], None)
    assert (ReasoningEffort.OFF in efforts) is offers_off
    assert ReasoningEffort.XHIGH not in efforts
    assert efforts[-1] is ReasoningEffort.HIGH


@pytest.mark.parametrize(
    "model_name, expected",
    [
        ("z-ai/glm-5.3-flash", (5, 3)),
        ("z-ai/glm-5.4", (5, 4)),
        ("zai-glm-5-3", (5, 3)),
        ("glm-5v-turbo", (5, 0)),
        ("glm-5-20260101", (5, 0)),
        ("glm-4.5v", (4, 5)),
        ("gemini-3.8-flash", None),
    ],
)
def test_parse_glm_version(model_name: str, expected: tuple[int, int] | None) -> None:
    assert parse_glm_version(model_name) == expected


@pytest.mark.parametrize(
    "model_name, expected",
    [
        ("z-ai/glm-5.3-flash", True),
        ("z-ai/glm-5.4", True),
        ("glm-5.3", True),
        ("z-ai/glm-5.2", False),
        ("z-ai/glm-5-turbo", False),
        ("qwen/qwen4-35b-a3b", False),
    ],
)
def test_glm_lowest_reasoning_level_is_low(model_name: str, expected: bool) -> None:
    assert glm_lowest_reasoning_level_is_low(model_name) is expected


@pytest.mark.parametrize(
    "model_name, offers_off",
    [
        ("z-ai/glm-5.3-flash", False),
        ("z-ai/glm-5.4", False),
        ("z-ai/glm-5.2", True),
        ("qwen/qwen4-35b-a3b", True),
    ],
)
def test_openrouter_glm_with_mandatory_reasoning_hides_off(
    model_name: str, offers_off: bool
) -> None:
    efforts = supported_reasoning_efforts(
        LlmProviderNames.OPENROUTER, [model_name], None
    )
    assert (ReasoningEffort.OFF in efforts) is offers_off


@pytest.mark.parametrize(
    "model_name, expected",
    [
        ("moonshotai/kimi-k3.2-flash", (3, 2)),
        ("moonshotai/kimi-k3.1-pro", (3, 1)),
        ("moonshotai/kimi-k3", (3, 0)),
        ("kimi-k3-2-flash-20261221", (3, 2)),
        ("moonshotai/kimi-k2.7-code", (2, 7)),
        ("z-ai/glm-5.4", None),
    ],
)
def test_parse_kimi_version(model_name: str, expected: tuple[int, int] | None) -> None:
    assert parse_kimi_version(model_name) == expected


@pytest.mark.parametrize(
    "model_name, expected",
    [
        ("moonshotai/kimi-k3.2-flash", True),
        ("kimi-k3.2-flash", True),
        ("moonshotai/kimi-k3.3", True),
        ("moonshotai/kimi-k3.1-pro", False),
        ("moonshotai/kimi-k3", False),
        ("moonshotai/kimi-k2.6", False),
    ],
)
def test_kimi_lowest_reasoning_level_is_low(model_name: str, expected: bool) -> None:
    assert kimi_lowest_reasoning_level_is_low(model_name) is expected


@pytest.mark.parametrize(
    "model_name, offers_off",
    [
        ("moonshotai/kimi-k3.2-flash", False),
        ("moonshotai/kimi-k3.1-pro", True),
        ("moonshotai/kimi-k3", True),
    ],
)
def test_openrouter_kimi_with_mandatory_reasoning_hides_off(
    model_name: str, offers_off: bool
) -> None:
    efforts = supported_reasoning_efforts(
        LlmProviderNames.OPENROUTER, [model_name], None
    )
    assert (ReasoningEffort.OFF in efforts) is offers_off


@pytest.mark.parametrize(
    "model_names, expected",
    [
        (["moonshotai/kimi-k3.2-flash"], False),
        (["alias", "kimi-k3.2-flash"], False),
        (["moonshotai/kimi-k3.1-pro"], True),
        (["gpt-6.2-sol"], True),
    ],
)
def test_model_supports_named_tool_choice(
    model_names: list[str], expected: bool
) -> None:
    assert model_supports_named_tool_choice(model_names) is expected


def test_model_identity_taken_from_any_name() -> None:
    """Custom providers can carry the model identity only in the deployment
    alias, so every candidate name is considered."""
    assert (
        resolve_reasoning_param_style(
            LlmProviderNames.VERTEX_AI, ["prod-alias", "claude-opus-4-7"], None
        )
        is ReasoningParamStyle.ANTHROPIC_ADAPTIVE
    )
