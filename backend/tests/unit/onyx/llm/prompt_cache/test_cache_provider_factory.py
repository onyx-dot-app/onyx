from __future__ import annotations

from typing import Any

import pytest
from litellm.llms.anthropic.chat.transformation import AnthropicConfig
from litellm.llms.azure_ai.anthropic.transformation import AzureAnthropicConfig
from litellm.llms.vertex_ai.vertex_ai_partner_models.anthropic.transformation import (
    VertexAIAnthropicConfig,
)

from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_request import ChatCompletionMessage, SystemMessage, UserMessage
from onyx.llm.prompt_cache.processor import process_with_prompt_cache
from onyx.llm.prompt_cache.providers.anthropic import AnthropicPromptCacheProvider
from onyx.llm.prompt_cache.providers.base import PromptCacheProvider
from onyx.llm.prompt_cache.providers.factory import get_provider_adapter
from onyx.llm.prompt_cache.providers.noop import NoOpPromptCacheProvider
from onyx.llm.prompt_cache.providers.openai import OpenAIPromptCacheProvider
from onyx.llm.well_known_providers.constants import AZURE_AI_PROVIDER_NAME


def _config(
    provider: str,
    model_name: str,
    custom_config: dict[str, str] | None = None,
    deployment_name: str | None = None,
) -> LLMConfig:
    return LLMConfig(
        model_provider=provider,
        model_name=model_name,
        temperature=0,
        max_input_tokens=200_000,
        custom_config=custom_config,
        deployment_name=deployment_name,
    )


def test_gateway_anthropic_model_gets_anthropic_adapter() -> None:
    for provider in ("litellm_proxy", "bifrost", "openai_compatible", "portkey"):
        adapter: PromptCacheProvider = get_provider_adapter(
            _config(provider, "claude-sonnet-5")
        )
        assert isinstance(adapter, AnthropicPromptCacheProvider), provider


def test_gateway_prefixed_anthropic_model_gets_anthropic_adapter() -> None:
    adapter: PromptCacheProvider = get_provider_adapter(
        _config("bifrost", "anthropic/claude-sonnet-4-5")
    )
    assert isinstance(adapter, AnthropicPromptCacheProvider)


def test_portkey_messages_surface_gets_anthropic_adapter() -> None:
    adapter: PromptCacheProvider = get_provider_adapter(
        _config("portkey", "any-model", custom_config={"portkey_api_mode": "messages"})
    )
    assert isinstance(adapter, AnthropicPromptCacheProvider)


def test_gateway_non_anthropic_model_stays_noop() -> None:
    for provider in ("litellm_proxy", "bifrost", "openai_compatible", "portkey"):
        adapter: PromptCacheProvider = get_provider_adapter(
            _config(provider, "gpt-6-luna")
        )
        assert isinstance(adapter, NoOpPromptCacheProvider), provider


def test_gateway_unknown_model_stays_noop() -> None:
    adapter: PromptCacheProvider = get_provider_adapter(
        _config("litellm_proxy", "my-deployment")
    )
    assert isinstance(adapter, NoOpPromptCacheProvider)


def test_gateway_substring_lookalikes_stay_noop() -> None:
    for name in ("claudio-fast", "myanthropic-proxy"):
        adapter: PromptCacheProvider = get_provider_adapter(
            _config("litellm_proxy", name)
        )
        assert isinstance(adapter, NoOpPromptCacheProvider), name


def test_bedrock_cache_capable_models_get_anthropic_adapter() -> None:
    # LiteLLM translates cache_control into Converse cachePoint blocks, so the
    # Anthropic-style marker works for any cache-capable Bedrock model.
    for provider in ("bedrock", "bedrock_converse"):
        adapter: PromptCacheProvider = get_provider_adapter(
            _config(provider, "anthropic.claude-sonnet-4-5-20250929-v1:0")
        )
        assert isinstance(adapter, AnthropicPromptCacheProvider), provider

        # Cross-region inference profile names resolve too.
        adapter = get_provider_adapter(
            _config(provider, "us.anthropic.claude-sonnet-4-5-20250929-v1:0")
        )
        assert isinstance(adapter, AnthropicPromptCacheProvider), provider


def test_bedrock_nova_models_get_anthropic_adapter() -> None:
    for provider in ("bedrock", "bedrock_converse"):
        adapter: PromptCacheProvider = get_provider_adapter(
            _config(provider, "amazon.nova-pro-v1:0")
        )
        assert isinstance(adapter, AnthropicPromptCacheProvider), provider


def test_bedrock_non_cacheable_models_stay_noop() -> None:
    # Claude 3.5 Sonnet v1 predates prompt caching — a name-substring match
    # would mark it anyway and the Converse call would fail on cachePoint.
    for provider in ("bedrock", "bedrock_converse"):
        for name in (
            "anthropic.claude-3-5-sonnet-20240620-v1:0",
            "meta.llama3-3-70b-instruct-v1:0",
        ):
            adapter: PromptCacheProvider = get_provider_adapter(_config(provider, name))
            assert isinstance(adapter, NoOpPromptCacheProvider), (provider, name)


def test_bedrock_unknown_model_stays_noop() -> None:
    adapter: PromptCacheProvider = get_provider_adapter(
        _config("bedrock", "some.custom-fine-tune")
    )
    assert isinstance(adapter, NoOpPromptCacheProvider)


def test_vertex_claude_models_get_anthropic_adapter() -> None:
    for config in (
        _config("vertex_ai", "claude-sonnet-5"),
        _config("vertex_ai", "claude-opus-4-5@20251101"),
        _config("vertex_ai", "sonnet-alias", deployment_name="claude-sonnet-5"),
    ):
        adapter: PromptCacheProvider = get_provider_adapter(config)
        assert isinstance(adapter, AnthropicPromptCacheProvider), config


def test_vertex_gemini_models_add_no_cache_markers() -> None:
    adapter: PromptCacheProvider = get_provider_adapter(
        _config("vertex_ai", "gemini-3-pro")
    )
    assert isinstance(adapter, NoOpPromptCacheProvider)


@pytest.mark.parametrize(
    ("provider", "litellm_config"),
    [
        ("vertex_ai", VertexAIAnthropicConfig),
        (AZURE_AI_PROVIDER_NAME, AzureAnthropicConfig),
    ],
)
def test_claude_request_body_carries_cache_control(
    provider: str, litellm_config: type[AnthropicConfig]
) -> None:
    from onyx.llm import models as app
    from onyx.llm.multi_llm import prepare_request_messages

    request = app.GenerationRequest(
        system_prompt="shared head",
        messages=[
            app.SystemMessage(content="user info", cacheable=True),
            app.UserMessage(content="earlier question", cacheable=True),
            app.AssistantMessage(
                content=[app.TextContent(text="earlier answer")], cacheable=True
            ),
            app.UserMessage(content="new question"),
        ],
    )
    messages, _ = prepare_request_messages(
        request, _config(provider, "claude-sonnet-5")
    )
    body: dict[str, Any] = litellm_config().transform_request(
        model="claude-sonnet-5",
        messages=[message.model_dump(exclude_none=True) for message in messages],
        optional_params={"max_tokens": 32},
        litellm_params={},
        headers={},
    )

    ephemeral = {"type": "ephemeral"}
    assert [block["text"] for block in body["system"]] == ["shared head", "user info"]
    assert body["system"][0]["cache_control"] == ephemeral
    # The context breakpoint ends before the newest question in the prefix.
    assert body["system"][1]["cache_control"] == ephemeral
    earlier_question, earlier_answer, new_question = body["messages"]
    assert "cache_control" not in earlier_question["content"][-1]
    assert earlier_answer["content"][-1]["cache_control"] == ephemeral
    assert all("cache_control" not in block for block in new_question["content"])


def test_azure_ai_claude_models_get_anthropic_adapter() -> None:
    # LiteLLM routes on the deployment alias when one is set.
    for config in (
        _config(AZURE_AI_PROVIDER_NAME, "claude-sonnet-4-5"),
        _config(AZURE_AI_PROVIDER_NAME, "sonnet", deployment_name="claude-sonnet-4-5"),
    ):
        adapter: PromptCacheProvider = get_provider_adapter(config)
        assert isinstance(adapter, AnthropicPromptCacheProvider), config


def test_azure_ai_non_claude_routes_add_no_cache_markers() -> None:
    for config in (
        _config(AZURE_AI_PROVIDER_NAME, "gpt-6-luna"),
        _config(
            AZURE_AI_PROVIDER_NAME, "claude-sonnet-4-5", deployment_name="my-deployment"
        ),
    ):
        adapter: PromptCacheProvider = get_provider_adapter(config)
        assert isinstance(adapter, NoOpPromptCacheProvider), config


def test_direct_providers_unchanged() -> None:
    assert isinstance(
        get_provider_adapter(_config("openai", "gpt-6-luna")),
        OpenAIPromptCacheProvider,
    )
    assert isinstance(
        get_provider_adapter(_config("anthropic", "claude-sonnet-5")),
        AnthropicPromptCacheProvider,
    )
    assert isinstance(
        get_provider_adapter(_config("openrouter", "anthropic/claude-sonnet-5")),
        AnthropicPromptCacheProvider,
    )
    assert isinstance(
        get_provider_adapter(_config("openrouter", "openai/gpt-6-luna")),
        OpenAIPromptCacheProvider,
    )
    assert isinstance(
        get_provider_adapter(_config("ollama", "llama3")),
        NoOpPromptCacheProvider,
    )


def test_anthropic_marks_head_context_and_tail_breakpoints() -> None:
    prefix: list[ChatCompletionMessage] = [
        SystemMessage(content="system prompt"),
        UserMessage(content="earlier turn"),
        UserMessage(content="latest cached turn"),
    ]
    suffix: list[ChatCompletionMessage] = [UserMessage(content="new request")]

    processed = process_with_prompt_cache(
        llm_config=_config("anthropic", "claude-sonnet-5"),
        cacheable_prefix=prefix,
        suffix=suffix,
        continuation=False,
    )

    assert processed[0].cache_control == {"type": "ephemeral"}
    assert processed[1].cache_control == {"type": "ephemeral"}
    assert processed[2].cache_control == {"type": "ephemeral"}
    assert processed[3].cache_control is None


def test_anthropic_single_message_prefix_marks_one_breakpoint() -> None:
    prefix: list[ChatCompletionMessage] = [SystemMessage(content="system prompt")]
    suffix: list[ChatCompletionMessage] = [UserMessage(content="new request")]

    processed = process_with_prompt_cache(
        llm_config=_config("anthropic", "claude-sonnet-5"),
        cacheable_prefix=prefix,
        suffix=suffix,
        continuation=False,
    )

    assert processed[0].cache_control == {"type": "ephemeral"}
    assert processed[1].cache_control is None
