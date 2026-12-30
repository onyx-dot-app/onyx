import os
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any
from unittest.mock import ANY, MagicMock, patch

import litellm
import pytest
from litellm.types.utils import (
    ChatCompletionDeltaCustomToolCall,
    ChatCompletionDeltaToolCall,
    Delta,
    StreamingChoices,
)
from litellm.types.utils import Function as LiteLLMFunction
from pydantic import JsonValue

import onyx.llm.model_request
import onyx.llm.model_response
import onyx.llm.models
from onyx.llm.cancellation import CancellationSignal, cancellation_scope
from onyx.llm.constants import LlmProviderNames
from onyx.llm.cost_overrides import CostOverrideRates
from onyx.llm.factory import get_llm
from onyx.llm.interfaces import LLMUserIdentity
from onyx.llm.model_capabilities import get_max_input_tokens
from onyx.llm.model_request import (
    AssistantMessage,
    ChatCompletionMessage,
    RequestFunctionCall,
    ToolCall,
    ToolMessage,
    UserMessage,
)
from onyx.llm.model_response import ModelResponse, ModelResponseStream
from onyx.llm.models import (
    GenerationRequest,
    NamedToolChoice,
    ReasoningEffort,
    ToolChoiceOptions,
    Usage,
)
from onyx.llm.models import UserMessage as AppUserMessage
from onyx.llm.multi_llm import (
    LitellmLLM,
    LLMRateLimitError,
    LLMTimeoutError,
    _consume_stream_until_deadline,
    temporary_env_and_lock,
)
from onyx.llm.well_known_providers.constants import AZURE_AI_PROVIDER_NAME
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from onyx.tracing.framework.create import generation_span, trace

VERTEX_OPUS_MODELS_REJECTING_STREAM_OPTIONS = [
    "claude-opus-4-5@20251101",
    "claude-opus-4-6",
    "claude-opus-4-7",
    "claude-opus-4-8",
]


def _create_delta(
    role: str | None = None,
    content: str | None = None,
    tool_calls: (
        list[ChatCompletionDeltaToolCall | ChatCompletionDeltaCustomToolCall] | None
    ) = None,
) -> Delta:
    delta = Delta(role=role, content=content)
    # NOTE: for some reason, if you pass tool_calls to the constructor, it doesn't actually
    # get set, so we have to do it this way
    delta.tool_calls = tool_calls
    return delta


def _model_response_to_assistant_message(response: ModelResponse) -> AssistantMessage:
    """Convert a ModelResponse to an AssistantMessage for testing."""
    message = response.choice.message
    tool_calls = None
    if message.tool_calls:
        tool_calls = [
            ToolCall(
                id=tc.id,
                function=RequestFunctionCall(
                    name=tc.function.name or "",
                    arguments=tc.function.arguments or "",
                ),
            )
            for tc in message.tool_calls
        ]
    return AssistantMessage(
        content=message.content,
        tool_calls=tool_calls,
    )


def _accumulate_stream_to_assistant_message(
    stream_chunks: list[ModelResponseStream],
) -> AssistantMessage:
    """Accumulate streaming deltas into a final AssistantMessage for testing."""
    accumulated_content = ""
    tool_calls_map: dict[int, dict[str, str]] = {}

    for chunk in stream_chunks:
        delta = chunk.choice.delta

        if delta.content:
            accumulated_content += delta.content

        if delta.tool_calls:
            for tool_call_delta in delta.tool_calls:
                index = tool_call_delta.index

                if index not in tool_calls_map:
                    tool_calls_map[index] = {
                        "id": "",
                        "name": "",
                        "arguments": "",
                    }

                if tool_call_delta.id:
                    tool_calls_map[index]["id"] = tool_call_delta.id

                if tool_call_delta.function:
                    if tool_call_delta.function.name:
                        tool_calls_map[index]["name"] = tool_call_delta.function.name
                    if tool_call_delta.function.arguments:
                        tool_calls_map[index]["arguments"] += (
                            tool_call_delta.function.arguments
                        )

    tool_calls = None
    if tool_calls_map:
        tool_calls = [
            ToolCall(
                type="function",
                id=tc_data["id"],
                function=RequestFunctionCall(
                    name=tc_data["name"],
                    arguments=tc_data["arguments"],
                ),
            )
            for index in sorted(tool_calls_map.keys())
            for tc_data in [tool_calls_map[index]]
            if tc_data["id"] and tc_data["name"]
        ]

    return AssistantMessage(
        content=accumulated_content or None,
        tool_calls=tool_calls,
    )


@pytest.fixture
def default_multi_llm() -> LitellmLLM:
    model_provider = LlmProviderNames.OPENAI
    model_name = "gpt-3.5-turbo"

    return LitellmLLM(
        api_key="test_key",
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=model_provider,
            model_name=model_name,
        ),
    )


def test_multiple_tool_calls(default_multi_llm: LitellmLLM) -> None:
    with patch("litellm.completion") as mock_completion:
        mock_stream_chunks = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(
                            tool_calls=[
                                ChatCompletionDeltaToolCall(
                                    id="call_1",
                                    function=LiteLLMFunction(
                                        name="get_weather",
                                        arguments='{"location": "New York"}',
                                    ),
                                    type="function",
                                    index=0,
                                ),
                                ChatCompletionDeltaToolCall(
                                    id="call_2",
                                    function=LiteLLMFunction(
                                        name="get_time",
                                        arguments='{"timezone": "EST"}',
                                    ),
                                    type="function",
                                    index=1,
                                ),
                            ],
                        ),
                        finish_reason="tool_calls",
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
        ]
        mock_completion.return_value = litellm.stream_chunk_builder(mock_stream_chunks)

        messages: list[ChatCompletionMessage] = [
            UserMessage(content="What's the weather and time in New York?")
        ]

        tools: list[dict[str, JsonValue]] = [
            {
                "type": "function",
                "function": {
                    "name": "get_weather",
                    "description": "Get the current weather for a location",
                    "parameters": {
                        "type": "object",
                        "properties": {"location": {"type": "string"}},
                        "required": ["location"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_time",
                    "description": "Get the current time for a timezone",
                    "parameters": {
                        "type": "object",
                        "properties": {"timezone": {"type": "string"}},
                        "required": ["timezone"],
                    },
                },
            },
        ]

        result = default_multi_llm.invoke_raw(messages, tools)

        assert isinstance(result, ModelResponse)

        assistant_msg = _model_response_to_assistant_message(result)

        assert assistant_msg.content is None or assistant_msg.content == ""

        assert assistant_msg.tool_calls is not None
        assert len(assistant_msg.tool_calls) == 2

        # Assert the details of the first tool call
        assert assistant_msg.tool_calls[0].id == "call_1"
        assert assistant_msg.tool_calls[0].function.name == "get_weather"
        assert (
            assistant_msg.tool_calls[0].function.arguments == '{"location": "New York"}'
        )

        assert assistant_msg.tool_calls[1].id == "call_2"
        assert assistant_msg.tool_calls[1].function.name == "get_time"
        assert assistant_msg.tool_calls[1].function.arguments == '{"timezone": "EST"}'

        mock_completion.assert_called_once_with(
            model="openai/responses/gpt-3.5-turbo",
            api_key="test_key",
            base_url=None,
            api_version=None,
            custom_llm_provider=None,
            messages=[
                {"role": "user", "content": "What's the weather and time in New York?"}
            ],
            tools=tools,
            stream=False,
            temperature=0.0,  # Default value from GEN_AI_TEMPERATURE
            timeout=pytest.approx(60, abs=1),
            max_tokens=None,
            client=ANY,  # HTTPHandler instance created per-request
            parallel_tool_calls=True,
            allowed_openai_params=["tool_choice"],
        )


def test_multiple_tool_calls_streaming(default_multi_llm: LitellmLLM) -> None:
    with patch("litellm.completion") as mock_completion:
        mock_response = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(
                            tool_calls=[
                                ChatCompletionDeltaToolCall(
                                    id="call_1",
                                    function=LiteLLMFunction(
                                        name="get_weather", arguments='{"location": '
                                    ),
                                    type="function",
                                    index=0,
                                )
                            ],
                        ),
                        finish_reason=None,
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(
                            tool_calls=[
                                ChatCompletionDeltaToolCall(
                                    id="",
                                    function=LiteLLMFunction(arguments='"New York"}'),
                                    type="function",
                                    index=0,
                                )
                            ]
                        ),
                        finish_reason=None,
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(
                            tool_calls=[
                                ChatCompletionDeltaToolCall(
                                    id="call_2",
                                    function=LiteLLMFunction(
                                        name="get_time", arguments='{"timezone": "EST"}'
                                    ),
                                    type="function",
                                    index=1,
                                )
                            ]
                        ),
                        finish_reason="tool_calls",
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
        ]
        mock_completion.return_value = mock_response

        # Define input messages and tools (same as in the non-streaming test)
        messages: list[ChatCompletionMessage] = [
            UserMessage(content="What's the weather and time in New York?")
        ]

        tools: list[dict[str, JsonValue]] = [
            {
                "type": "function",
                "function": {
                    "name": "get_weather",
                    "description": "Get the current weather for a location",
                    "parameters": {
                        "type": "object",
                        "properties": {"location": {"type": "string"}},
                        "required": ["location"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_time",
                    "description": "Get the current time for a timezone",
                    "parameters": {
                        "type": "object",
                        "properties": {"timezone": {"type": "string"}},
                        "required": ["timezone"],
                    },
                },
            },
        ]

        stream_result = list(default_multi_llm.stream_raw(messages, tools))

        assert len(stream_result) == 3

        for chunk in stream_result:
            assert isinstance(chunk, ModelResponseStream)

        final_result = _accumulate_stream_to_assistant_message(stream_result)

        # Assert that the final result matches our expectations
        assert isinstance(final_result, AssistantMessage)
        assert final_result.content is None or final_result.content == ""
        assert final_result.tool_calls is not None
        assert len(final_result.tool_calls) == 2
        assert final_result.tool_calls[0].id == "call_1"
        assert final_result.tool_calls[0].function.name == "get_weather"
        assert (
            final_result.tool_calls[0].function.arguments == '{"location": "New York"}'
        )
        assert final_result.tool_calls[1].id == "call_2"
        assert final_result.tool_calls[1].function.name == "get_time"
        assert final_result.tool_calls[1].function.arguments == '{"timezone": "EST"}'

        mock_completion.assert_called_once_with(
            model="openai/responses/gpt-3.5-turbo",
            api_key="test_key",
            base_url=None,
            api_version=None,
            custom_llm_provider=None,
            messages=[
                {"role": "user", "content": "What's the weather and time in New York?"}
            ],
            tools=tools,
            stream=True,
            temperature=0.0,  # Default value from GEN_AI_TEMPERATURE
            timeout=pytest.approx(60, abs=1),
            max_tokens=None,
            client=ANY,  # HTTPHandler instance created per-stream
            stream_options={"include_usage": True},
            parallel_tool_calls=True,
            allowed_openai_params=["tool_choice"],
        )


ANTHROPIC_MODELS_OMITTING_SAMPLING_PARAMS = [
    "claude-opus-4-7",
    "claude-opus-4-7@20260101",
    "claude-opus-4.7",
    "claude-4-7-opus",
    "claude-4.7-opus",
    "claude-opus-4-8",
    "claude-opus-4-8@20260101",
    "claude-opus-4.8",
    "claude-4-8-opus",
    "claude-4.8-opus",
    "claude-fable-5",
    "claude-fable-5@20260101",
    "claude-5-fable",
    "claude-mythos-5",
    "claude-5-mythos",
    "claude-sonnet-5",
    "claude-sonnet-5@20260203",
    "claude-5-sonnet",
    "claude-opus-5",
    "claude-opus-5@20260101",
    "claude-5-opus",
]


@pytest.mark.parametrize("model_name", ANTHROPIC_MODELS_OMITTING_SAMPLING_PARAMS)
def test_omits_temperature_for_no_sampling_params_models(model_name: str) -> None:
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.LITELLM_PROXY,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.LITELLM_PROXY,
            model_name=model_name,
        ),
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages))

        kwargs = mock_completion.call_args.kwargs
        assert "temperature" not in kwargs


def test_empty_tools_list_is_omitted(default_multi_llm: LitellmLLM) -> None:
    # Some OpenAI-compatible servers reject requests carrying `tools: []`;
    # an empty list must be dropped from the request entirely.
    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(default_multi_llm.stream_raw(messages, tools=[]))

        assert mock_completion.call_args.kwargs["tools"] is None


def test_claude_only_in_deployment_name_omits_temperature_and_reasons() -> None:
    # Custom providers (e.g. Azure AI Foundry) may carry the model identity only
    # in the deployment alias — the string actually sent to LiteLLM — while
    # model_name is an opaque label. Detection must consider both, including for
    # the reasoning path: model_is_reasoning_model is deliberately NOT patched
    # here, since the litellm registry can't know the opaque alias — adaptive
    # thinking must be inferred from the Claude version alone.
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.LITELLM_PROXY,
        model_name="foundry-deploy-1",
        deployment_name="claude-opus-5",
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.LITELLM_PROXY,
            model_name="foundry-deploy-1",
        ),
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.HIGH))

        kwargs = mock_completion.call_args.kwargs
        assert "temperature" not in kwargs
        assert kwargs["thinking"] == {"type": "adaptive", "display": "summarized"}
        assert kwargs["output_config"] == {"effort": "high"}


def test_openai_only_in_deployment_name_uses_responses_bridge() -> None:
    # is_openai_model must also check deployment_name: an Azure Foundry model
    # identified only by its alias must still route through the responses
    # bridge (and get the api-version override), not the plain chat surface.
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.AZURE,
        model_name="foundry-deploy-4",
        deployment_name="gpt-5.1",
        api_base="https://my-resource.openai.azure.us",
        api_version="2025-03-01-preview",
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.AZURE,
            model_name="foundry-deploy-4",
        ),
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []
        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.HIGH))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["model"] == "azure/responses/gpt-5.1"
        assert kwargs["api_version"] is None
        assert kwargs["reasoning"]["effort"] == "high"


@pytest.mark.parametrize(
    "model_name",
    [
        "claude-opus-4-7",
        "claude-opus-5-5",
        "claude-opus-4-8",
        "claude-fable-5",
        "claude-5-fable",
        "claude-mythos-5",
        "claude-5-mythos",
        "claude-sonnet-5",
        "claude-5-sonnet",
        "claude-opus-5",
        "claude-5-opus",
    ],
)
@pytest.mark.parametrize(
    "reasoning_effort, expected_effort",
    [
        (ReasoningEffort.AUTO, "medium"),
        (ReasoningEffort.LOW, "low"),
        (ReasoningEffort.HIGH, "high"),
    ],
)
def test_claude_adaptive_thinking_uses_output_config(
    model_name: str, reasoning_effort: ReasoningEffort, expected_effort: str
) -> None:
    # Non-Vertex providers must use the adaptive thinking API for these models
    # (thinking.type=adaptive + output_config.effort) rather than the legacy
    # thinking.type.enabled + budget_tokens path, which they reject with a 400.
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.LITELLM_PROXY,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.LITELLM_PROXY,
            model_name=model_name,
        ),
    )

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
    ):
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=reasoning_effort))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["thinking"] == {"type": "adaptive", "display": "summarized"}
        assert kwargs["output_config"] == {"effort": expected_effort}
        assert "budget_tokens" not in kwargs["thinking"]


def test_claude_adaptive_thinking_stays_on_after_tool_call() -> None:
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.LITELLM_PROXY,
        model_name="claude-sonnet-5",
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.LITELLM_PROXY,
            model_name="claude-sonnet-5",
        ),
    )

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
    ):
        mock_completion.return_value = []

        list(llm.stream_raw(_tool_cycle_prompt(), reasoning_effort=ReasoningEffort.LOW))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["thinking"] == {"type": "adaptive", "display": "summarized"}
        assert kwargs["output_config"] == {"effort": "low"}


@pytest.mark.parametrize(
    "model_name, expected_thinking",
    [
        ("claude-sonnet-5", {"type": "disabled"}),
        ("claude-opus-5", {"type": "disabled"}),
        ("claude-opus-4-7", {"type": "disabled"}),
        ("claude-sonnet-5-5", {"type": "between_tools"}),
        ("us.anthropic.claude-sonnet-5-5", {"type": "between_tools"}),
        # Pre-adaptive Claude only thinks when the param asks for it.
        ("claude-3-7-sonnet", None),
    ],
)
def test_reasoning_off_disables_adaptive_thinking(
    model_name: str, expected_thinking: dict[str, str] | None
) -> None:
    # The Claude 5 line thinks unless told not to, so off has to be sent.
    # Older adaptive models take the same param, pre-adaptive ones take none.
    kwargs = _anthropic_completion_kwargs(model_name, ReasoningEffort.OFF)
    assert kwargs.get("thinking") == expected_thinking
    assert "output_config" not in kwargs


@pytest.mark.parametrize(
    "model_name", ["claude-fable-5", "claude-mythos-5-1", "claude-opus-5-5"]
)
def test_reasoning_off_floors_always_thinking_models_at_low(model_name: str) -> None:
    # These reject disabled thinking, so off lands on the least they accept
    # instead of silence, which the API would fill with its own default.
    kwargs = _anthropic_completion_kwargs(model_name, ReasoningEffort.OFF)
    assert kwargs["thinking"]["type"] == "adaptive"
    assert kwargs["output_config"] == {"effort": "low"}


@pytest.mark.parametrize(
    "model_name, drops_mismatched_thinking",
    [
        ("claude-fable-5-2", True),
        ("claude-mythos-5-1", True),
        ("claude-opus-5-5", True),
        ("claude-sonnet-5-5", True),
        ("claude-fable-5", False),
        ("claude-opus-5", False),
        ("claude-sonnet-5", False),
    ],
)
def test_thinking_bound_to_the_conversation_drops_mismatched_blocks(
    model_name: str, drops_mismatched_thinking: bool
) -> None:
    # A replayed block after a changed message fails these models' requests.
    kwargs = _anthropic_completion_kwargs(model_name, ReasoningEffort.MEDIUM)
    beta = (kwargs.get("extra_headers") or {}).get("anthropic-beta", "")
    if drops_mismatched_thinking:
        assert kwargs["thinking"] == {
            "type": "adaptive",
            "display": "summarized",
            "block_binding": {"prefix_mismatch_behavior": "drop_block"},
        }
        assert "thinking-binding-controls-2026-08-01" in beta.split(",")
    else:
        assert "block_binding" not in kwargs["thinking"]
        assert "thinking-binding-controls" not in beta


@pytest.mark.parametrize(
    "model_name, deployment_name, expected_thinking",
    [
        # Opus 5 accepts disabled thinking where Fable never does.
        ("claude-fable-5", "claude-opus-5", {"type": "disabled"}),
        ("claude-sonnet-5", "claude-sonnet-5-5", {"type": "between_tools"}),
    ],
)
def test_reasoning_off_follows_deployment_alias_over_model_name(
    model_name: str, deployment_name: str, expected_thinking: dict[str, str]
) -> None:
    kwargs = _anthropic_completion_kwargs(
        model_name, ReasoningEffort.OFF, deployment_name=deployment_name
    )
    assert kwargs["thinking"] == expected_thinking
    assert "output_config" not in kwargs


def _anthropic_completion_kwargs(
    model_name: str,
    reasoning_effort: ReasoningEffort,
    deployment_name: str | None = None,
) -> Mapping[str, Any]:
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.ANTHROPIC,
        model_name=model_name,
        deployment_name=deployment_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.ANTHROPIC,
            model_name=model_name,
        ),
    )
    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []
        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=reasoning_effort))
        return mock_completion.call_args.kwargs


@pytest.mark.parametrize(
    "model_provider, model_name, expected_effort",
    [
        (LlmProviderNames.VERTEX_AI, "gemini-3.8-flash", "low"),
        (LlmProviderNames.VERTEX_AI, "gemini-3.7-flash", "low"),
        (LlmProviderNames.OPENROUTER, "google/gemini-3.8-flash", "low"),
        (LlmProviderNames.VERTEX_AI, "gemini-3.5-flash", None),
        (LlmProviderNames.VERTEX_AI, "gemini-3-flash-preview", None),
        (LlmProviderNames.VERTEX_AI, "gemini-3.1-pro-preview", None),
    ],
)
def test_reasoning_off_for_gemini_uses_lowest_accepted_level(
    model_provider: str, model_name: str, expected_effort: str | None
) -> None:
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=model_provider,
            model_name=model_name,
        ),
    )
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
    ):
        mock_completion.return_value = []
        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.OFF))
        kwargs = mock_completion.call_args.kwargs
        assert kwargs.get("reasoning_effort") == expected_effort
        assert "reasoning" not in kwargs


@pytest.mark.parametrize(
    "model_name, expected_effort",
    [
        ("z-ai/glm-5.3-flash", "low"),
        ("z-ai/glm-5.4", "low"),
        ("z-ai/glm-5.2", None),
    ],
)
def test_reasoning_off_for_openrouter_glm_uses_lowest_accepted_level(
    model_name: str, expected_effort: str | None
) -> None:
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.OPENROUTER,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.OPENROUTER,
            model_name=model_name,
        ),
    )
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
    ):
        mock_completion.return_value = []
        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.OFF))
        assert mock_completion.call_args.kwargs.get("reasoning_effort") == (
            expected_effort
        )


def test_keeps_temperature_for_other_models(
    default_multi_llm: LitellmLLM,
) -> None:
    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(default_multi_llm.stream_raw(messages))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["temperature"] == 0.0


@pytest.mark.parametrize(
    "model_name",
    [
        "claude-sonnet-4-5",
        "claude-sonnet-4-6",
        "claude-3-5-sonnet-20241022",
    ],
)
def test_keeps_temperature_for_older_sonnet_models(model_name: str) -> None:
    # The no-sampling-params match is substring-based; make sure sonnet-5
    # entries don't catch older sonnets, which still accept temperature.
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.LITELLM_PROXY,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.LITELLM_PROXY,
            model_name=model_name,
        ),
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages))

        kwargs = mock_completion.call_args.kwargs
        assert "temperature" in kwargs


@pytest.mark.parametrize("is_reasoning", [True, False])
@pytest.mark.parametrize(
    "model_name, sends_temperature",
    [
        ("us.openai.gpt-6-sol", False),
        ("global.openai.gpt-6-luna", False),
        ("us.openai.gpt-5.6-sol", False),
        # gpt-oss has no version, so the GPT-5+ check leaves it alone.
        ("openai.gpt-oss-120b-1:0", True),
    ],
)
def test_bedrock_openai_gpt_omits_temperature(
    model_name: str, sends_temperature: bool, is_reasoning: bool
) -> None:
    # Converse rejects the field at any value, 1 included. LiteLLM may not
    # know a new model yet, so this must hold when it isn't seen as reasoning.
    llm = LitellmLLM(
        api_key=None,
        model_provider=LlmProviderNames.BEDROCK,
        model_name=model_name,
        max_input_tokens=128000,
    )
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=is_reasoning),
    ):
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages))

        kwargs = mock_completion.call_args.kwargs
        assert ("temperature" in kwargs) is sends_temperature


@pytest.mark.parametrize(
    "model_provider", [LlmProviderNames.BEDROCK, LlmProviderNames.BEDROCK_CONVERSE]
)
@pytest.mark.parametrize(
    "effort, wire_effort",
    [(ReasoningEffort.HIGH, "high"), (ReasoningEffort.XHIGH, "xhigh")],
)
def test_bedrock_openai_gpt_sends_reasoning_effort(
    model_provider: str, effort: ReasoningEffort, wire_effort: str
) -> None:
    llm = LitellmLLM(
        api_key=None,
        model_provider=model_provider,
        model_name="us.openai.gpt-6-sol",
        max_input_tokens=128000,
    )
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
    ):
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=effort))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["reasoning"] == {"effort": wire_effort, "summary": "auto"}
        assert "reasoning_effort" not in kwargs
        assert "thinking" not in kwargs
        assert "temperature" not in kwargs


def test_bedrock_gpt_oss_keeps_litellm_reasoning_effort() -> None:
    llm = LitellmLLM(
        api_key=None,
        model_provider=LlmProviderNames.BEDROCK,
        model_name="openai.gpt-oss-120b-1:0",
        max_input_tokens=128000,
    )
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
    ):
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.HIGH))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["reasoning_effort"] == "high"
        assert "reasoning" not in kwargs


@pytest.mark.parametrize("model_name", VERTEX_OPUS_MODELS_REJECTING_STREAM_OPTIONS)
def test_vertex_stream_omits_stream_options(model_name: str) -> None:
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.VERTEX_AI,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.VERTEX_AI,
            model_name=model_name,
        ),
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages))

        kwargs = mock_completion.call_args.kwargs
        assert "stream_options" not in kwargs


def test_openai_auto_reasoning_effort_maps_to_medium() -> None:
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.OPENAI,
        model_name="gpt-5.2",
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.OPENAI,
            model_name="gpt-5.2",
        ),
    )

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
        patch("onyx.llm.multi_llm.is_true_openai_model", return_value=True),
    ):
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.AUTO))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["reasoning"]["effort"] == "medium"


@pytest.mark.parametrize("model_name", VERTEX_OPUS_MODELS_REJECTING_STREAM_OPTIONS)
def test_vertex_opus_still_sends_thinking(model_name: str) -> None:
    """Rejecting stream_options must not cost these models their reasoning:
    thinking is still sent."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.VERTEX_AI,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.VERTEX_AI,
            model_name=model_name,
        ),
    )

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
    ):
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.HIGH))

        kwargs = mock_completion.call_args.kwargs
        assert "thinking" in kwargs


def test_claude_via_openai_compatible_proxy_uses_reasoning_param() -> None:
    """The wire format follows the API surface, not the model vendor: Claude
    behind an OpenAI-shaped gateway asks for reasoning the OpenAI way, never
    Anthropic's thinking/output_config."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.BIFROST,
        model_name="anthropic/claude-sonnet-4-5",
        api_base="https://gateway.example/v1",
        max_input_tokens=200000,
        custom_config={"bifrost_api_mode": "chat_completions"},
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.HIGH))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["reasoning"] == {"effort": "high", "summary": "auto"}
        assert "thinking" not in kwargs
        assert "output_config" not in kwargs


@pytest.mark.parametrize("api_mode", ["chat_completions", "responses"])
def test_openai_via_openai_compatible_proxy_reaches_xhigh(api_mode: str) -> None:
    """An OpenAI model behind a gateway is still an OpenAI model: it takes the
    OpenAI reasoning param, and xhigh reaches it instead of being clamped to
    high by the LiteLLM fallback."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.BIFROST,
        model_name="openai/gpt-5.1",
        api_base="https://gateway.example/v1",
        max_input_tokens=200000,
        custom_config={"bifrost_api_mode": api_mode},
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.XHIGH))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["reasoning"] == {"effort": "xhigh", "summary": "auto"}
        assert "reasoning_effort" not in kwargs


def test_gateway_chat_alias_only_silences_openai_models() -> None:
    """The "-chat" rule is an OpenAI quirk (their chat models reject reasoning
    params). A Claude alias that happens to contain it must still reason."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.BIFROST,
        model_name="anthropic/claude-sonnet-4-5-chat",
        api_base="https://gateway.example/v1",
        max_input_tokens=200000,
        custom_config={"bifrost_api_mode": "chat_completions"},
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.HIGH))

        assert mock_completion.call_args.kwargs["reasoning"] == {
            "effort": "high",
            "summary": "auto",
        }


def test_aliased_claude_model_still_reasons() -> None:
    """A gateway alias the litellm registry doesn't know still reasons: the
    version parsed off the name decides, not the registry."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.VERTEX_AI,
        model_name="gateway-claude-sonnet-4-5-prod",
        max_input_tokens=100000,
    )

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=False),
    ):
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.HIGH))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["thinking"] == {"type": "enabled", "budget_tokens": 4096}


@pytest.mark.parametrize(
    "max_tokens, expected_thinking",
    [
        (None, {"type": "enabled", "budget_tokens": 4096}),
        (8000, {"type": "enabled", "budget_tokens": 4096}),
        (5000, {"type": "enabled", "budget_tokens": 3976}),
        (2048, {"type": "enabled", "budget_tokens": 1024}),
        (2000, None),
    ],
)
def test_legacy_claude_thinking_budget_fits_inside_max_tokens(
    max_tokens: int | None,
    expected_thinking: dict[str, int | str] | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("onyx.llm.multi_llm.GEN_AI_NUM_RESERVED_OUTPUT_TOKENS", 1024)
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.VERTEX_AI,
        model_name="claude-sonnet-4-5",
        max_input_tokens=100000,
    )

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=False),
        patch("onyx.llm.multi_llm.logger.warning") as warning,
    ):
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(
            llm.stream_raw(
                messages, reasoning_effort=ReasoningEffort.HIGH, max_tokens=max_tokens
            )
        )

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["max_tokens"] == max_tokens
        if expected_thinking is None:
            assert "thinking" not in kwargs
            warning.assert_called_once()
            assert "Skipping Anthropic thinking" in warning.call_args.args[0]
            assert warning.call_args.args[1] == max_tokens
        else:
            assert kwargs["thinking"] == expected_thinking
            warning.assert_not_called()


def test_openai_chat_omits_reasoning_params() -> None:
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.OPENAI,
        model_name="gpt-5-chat",
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.OPENAI,
            model_name="gpt-5-chat",
        ),
    )

    with (
        patch("litellm.completion") as mock_completion,
        patch(
            "onyx.llm.multi_llm.model_is_reasoning_model", return_value=True
        ) as mock_is_reasoning,
        patch(
            "onyx.llm.multi_llm.is_true_openai_model", return_value=True
        ) as mock_is_openai,
    ):
        mock_stream_chunks = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="gpt-5-chat",
            ),
        ]
        mock_completion.return_value = litellm.stream_chunk_builder(mock_stream_chunks)

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        llm.invoke_raw(messages)

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["model"] == "openai/responses/gpt-5-chat"
        assert "reasoning" not in kwargs
        assert "reasoning_effort" not in kwargs
        assert mock_is_reasoning.called
        assert mock_is_openai.called


def test_chat_variant_only_in_deployment_name_omits_reasoning() -> None:
    """The "-chat" guard reads the wire string (deployment_name takes
    priority), so a real gpt-5-chat model hidden behind an opaque alias
    must still have reasoning omitted or OpenAI 400s it."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.AZURE,
        model_name="gpt-5-chat",
        deployment_name="prod-deploy-1",
        api_base="https://my-resource.openai.azure.us",
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.AZURE, model_name="gpt-5-chat"
        ),
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []
        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.HIGH))

        kwargs = mock_completion.call_args.kwargs
        assert "reasoning" not in kwargs


def test_coincidental_chat_alias_does_not_silence_reasoning() -> None:
    """A deployment alias merely containing "-chat" (not a real gpt-5-chat
    registry model) must not silently suppress reasoning for a model that
    otherwise supports it."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.AZURE,
        model_name="gpt-5.1",
        deployment_name="prod-chat-1",
        api_base="https://my-resource.openai.azure.us",
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.AZURE, model_name="gpt-5.1"
        ),
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []
        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.HIGH))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["reasoning"]["effort"] == "high"


def _azure_llm(model_name: str, api_version: str | None) -> LitellmLLM:
    return LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.AZURE,
        model_name=model_name,
        api_base="https://my-resource.openai.azure.us",
        api_version=api_version,
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.AZURE,
            model_name=model_name,
        ),
    )


def _stream_and_get_completion_kwargs(
    llm: LitellmLLM, is_openai: bool
) -> dict[str, Any]:
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.is_true_openai_model", return_value=is_openai),
    ):
        mock_completion.return_value = []
        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages))
        return dict(mock_completion.call_args.kwargs)


@pytest.mark.parametrize(
    "configured_api_version", ["2025-03-01-preview", "2024-08-01-preview"]
)
def test_azure_responses_bridge_drops_dated_api_version(
    configured_api_version: str,
) -> None:
    """Responses-bridge calls must target the v1 surface: a dated api-version
    makes LiteLLM build the legacy /openai/responses URL, which sovereign
    clouds (e.g. Azure Government) do not serve (#11420). Dropping it defers
    to LiteLLM's responses default (AZURE_DEFAULT_RESPONSES_API_VERSION)."""
    llm = _azure_llm("gpt-5.1", api_version=configured_api_version)
    kwargs = _stream_and_get_completion_kwargs(llm, is_openai=True)
    assert kwargs["model"] == "azure/responses/gpt-5.1"
    assert kwargs["api_version"] is None


@pytest.mark.parametrize("configured_api_version", ["preview", "latest", "v1"])
def test_azure_responses_bridge_keeps_v1_api_version(
    configured_api_version: str,
) -> None:
    llm = _azure_llm("gpt-5.1", api_version=configured_api_version)
    kwargs = _stream_and_get_completion_kwargs(llm, is_openai=True)
    assert kwargs["api_version"] == configured_api_version


def test_azure_responses_bridge_leaves_none_api_version() -> None:
    """None must stay None so LiteLLM's AZURE_DEFAULT_RESPONSES_API_VERSION
    env override keeps working."""
    llm = _azure_llm("gpt-5.1", api_version=None)
    kwargs = _stream_and_get_completion_kwargs(llm, is_openai=True)
    assert kwargs["api_version"] is None


def test_azure_chat_completions_keeps_dated_api_version() -> None:
    """Non-bridge Azure calls keep the admin-configured dated api-version."""
    llm = _azure_llm("mistral-large", api_version="2025-03-01-preview")
    kwargs = _stream_and_get_completion_kwargs(llm, is_openai=False)
    assert kwargs["model"] == "azure/mistral-large"
    assert kwargs["api_version"] == "2025-03-01-preview"


def test_non_azure_responses_bridge_keeps_api_version() -> None:
    """The upgrade is Azure-only: a LiteLLM proxy fronting Azure manages its
    own upstream routing, so its configured api-version passes through."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.LITELLM_PROXY,
        model_name="gpt-5.1",
        api_base="https://my-proxy.internal",
        api_version="2025-03-01-preview",
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.LITELLM_PROXY,
            model_name="gpt-5.1",
        ),
    )
    kwargs = _stream_and_get_completion_kwargs(llm, is_openai=True)
    assert kwargs["model"] == "litellm_proxy/responses/gpt-5.1"
    assert kwargs["api_version"] == "2025-03-01-preview"


@pytest.mark.parametrize("model_name", ["o1-mini", "o1-preview", "o1-mini-2024-09-12"])
@pytest.mark.parametrize("routed_via_responses", [True, False])
def test_reasoning_effort_omitted_for_models_rejecting_it(
    model_name: str, routed_via_responses: bool
) -> None:
    """o1-mini / o1-preview reject the reasoning-effort parameter on every API
    surface; neither the nested responses param nor the root-level one may be
    sent, regardless of routing."""
    llm = _azure_llm(model_name, api_version="2025-03-01-preview")

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
        patch(
            "onyx.llm.multi_llm.is_true_openai_model",
            return_value=routed_via_responses,
        ),
    ):
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.AUTO))

        kwargs = mock_completion.call_args.kwargs
        assert "reasoning" not in kwargs
        assert "reasoning_effort" not in kwargs


def test_reasoning_effort_sent_for_o1() -> None:
    """The o1-mini/o1-preview deny-list must not catch the bare o1 model."""
    llm = _azure_llm("o1", api_version="2025-03-01-preview")

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
        patch("onyx.llm.multi_llm.is_true_openai_model", return_value=True),
    ):
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.AUTO))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["reasoning"]["effort"] == "medium"


def test_o1_mini_only_in_deployment_name_omits_reasoning_effort() -> None:
    """The o1-mini/o1-preview rejection guard is name-only by design and must
    consider the deployment alias too, not just model_name. Same identity
    gap as test_claude_only_in_deployment_name_omits_temperature_and_reasons."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.AZURE,
        model_name="foundry-deploy-2",
        deployment_name="o1-mini",
        api_base="https://my-resource.openai.azure.us",
        api_version="2025-03-01-preview",
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.AZURE,
            model_name="foundry-deploy-2",
        ),
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []
        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages, reasoning_effort=ReasoningEffort.AUTO))

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["temperature"] == 1  # confirms is_reasoning resolved True
        assert "reasoning" not in kwargs
        assert "reasoning_effort" not in kwargs


def test_user_identity_metadata_enabled(default_multi_llm: LitellmLLM) -> None:
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.utils.SEND_USER_METADATA_TO_LLM_PROVIDER", True),
    ):
        mock_stream_chunks = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
        ]
        mock_completion.return_value = litellm.stream_chunk_builder(mock_stream_chunks)

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        identity = LLMUserIdentity(user_id="user_123", session_id="session_abc")

        default_multi_llm.invoke_raw(messages, user_identity=identity)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert kwargs["user"] == "user_123"
        assert kwargs["metadata"]["session_id"] == "session_abc"


def test_user_identity_user_id_truncated_to_64_chars(
    default_multi_llm: LitellmLLM,
) -> None:
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.utils.SEND_USER_METADATA_TO_LLM_PROVIDER", True),
    ):
        mock_stream_chunks = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
        ]
        mock_completion.return_value = litellm.stream_chunk_builder(mock_stream_chunks)

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        long_user_id = "u" * 82
        identity = LLMUserIdentity(user_id=long_user_id, session_id="session_abc")

        default_multi_llm.invoke_raw(messages, user_identity=identity)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert kwargs["user"] == long_user_id[:64]


def test_user_identity_metadata_disabled_omits_identity(
    default_multi_llm: LitellmLLM,
) -> None:
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.utils.SEND_USER_METADATA_TO_LLM_PROVIDER", False),
    ):
        mock_stream_chunks = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
        ]
        mock_completion.return_value = litellm.stream_chunk_builder(mock_stream_chunks)

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        identity = LLMUserIdentity(user_id="user_123", session_id="session_abc")

        default_multi_llm.invoke_raw(messages, user_identity=identity)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert "user" not in kwargs
        assert "metadata" not in kwargs


def test_user_identity_forwarded_via_extra_body(
    default_multi_llm: LitellmLLM,
) -> None:
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.utils.SEND_USER_METADATA_TO_LLM_PROVIDER", True),
    ):
        mock_completion.return_value = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
        ]

        messages: LanguageModelInput = [UserMessage(content="Hi")]
        identity = LLMUserIdentity(user_id="user_123", session_id="session_abc")

        default_multi_llm.invoke(messages, user_identity=identity)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert kwargs["user"] == "user_123"
        assert kwargs["metadata"]["session_id"] == "session_abc"
        assert kwargs["extra_body"]["user"] == "user_123"
        assert kwargs["extra_body"]["chat_session_id"] == "session_abc"


def test_user_identity_extra_body_respects_caller_provided_extra_body() -> None:
    model_provider = LlmProviderNames.OPENAI
    model_name = "gpt-3.5-turbo"

    llm = LitellmLLM(
        api_key="test_key",
        timeout=30,
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=model_provider,
            model_name=model_name,
        ),
        model_kwargs={
            "extra_body": {"custom_key": "v", "user": "caller_set"},
        },
    )

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.utils.SEND_USER_METADATA_TO_LLM_PROVIDER", True),
    ):
        mock_completion.return_value = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
        ]

        messages: LanguageModelInput = [UserMessage(content="Hi")]
        identity = LLMUserIdentity(user_id="user_123", session_id="session_abc")

        llm.invoke(messages, user_identity=identity)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert kwargs["extra_body"]["custom_key"] == "v"
        assert kwargs["extra_body"]["user"] == "caller_set"
        assert kwargs["extra_body"]["chat_session_id"] == "session_abc"


def test_user_identity_extra_body_truncates_long_user_id(
    default_multi_llm: LitellmLLM,
) -> None:
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.utils.SEND_USER_METADATA_TO_LLM_PROVIDER", True),
    ):
        mock_completion.return_value = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
        ]

        messages: LanguageModelInput = [UserMessage(content="Hi")]
        long_user_id = "u" * 82
        identity = LLMUserIdentity(user_id=long_user_id, session_id="session_abc")

        default_multi_llm.invoke(messages, user_identity=identity)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert kwargs["extra_body"]["user"] == long_user_id[:64]


def test_user_identity_disabled_omits_extra_body_identity_keys() -> None:
    model_provider = LlmProviderNames.OPENAI
    model_name = "gpt-3.5-turbo"

    llm = LitellmLLM(
        api_key="test_key",
        timeout=30,
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=model_provider,
            model_name=model_name,
        ),
        model_kwargs={"extra_body": {"custom_key": "v"}},
    )

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.utils.SEND_USER_METADATA_TO_LLM_PROVIDER", False),
    ):
        mock_completion.return_value = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
        ]

        messages: LanguageModelInput = [UserMessage(content="Hi")]
        identity = LLMUserIdentity(user_id="user_123", session_id="session_abc")

        llm.invoke(messages, user_identity=identity)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert kwargs["extra_body"] == {"custom_key": "v"}


def test_existing_metadata_pass_through_when_identity_disabled() -> None:
    model_provider = LlmProviderNames.OPENAI
    model_name = "gpt-3.5-turbo"

    llm = LitellmLLM(
        api_key="test_key",
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=model_provider,
            model_name=model_name,
        ),
        model_kwargs={"metadata": {"foo": "bar"}},
    )

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.utils.SEND_USER_METADATA_TO_LLM_PROVIDER", False),
    ):
        mock_stream_chunks = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
        ]
        mock_completion.return_value = litellm.stream_chunk_builder(mock_stream_chunks)

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        identity = LLMUserIdentity(user_id="user_123", session_id="session_abc")

        llm.invoke_raw(messages, user_identity=identity)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert "user" not in kwargs
        assert kwargs["metadata"]["foo"] == "bar"


def test_openai_model_invoke_uses_httphandler_client(
    default_multi_llm: LitellmLLM,
) -> None:
    """Test that OpenAI models get an HTTPHandler client passed for invoke()."""
    from litellm import HTTPHandler

    with patch("litellm.completion") as mock_completion:
        mock_stream_chunks = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="gpt-3.5-turbo",
            ),
        ]
        mock_completion.return_value = litellm.stream_chunk_builder(mock_stream_chunks)

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        default_multi_llm.invoke_raw(messages)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert isinstance(kwargs["client"], HTTPHandler)


def test_openai_model_stream_uses_httphandler_client(
    default_multi_llm: LitellmLLM,
) -> None:
    """Test that OpenAI models get an HTTPHandler client passed for stream()."""
    from litellm import HTTPHandler

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(default_multi_llm.stream_raw(messages))

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert isinstance(kwargs["client"], HTTPHandler)


@pytest.mark.parametrize(
    "model_provider", [LlmProviderNames.ANTHROPIC, AZURE_AI_PROVIDER_NAME]
)
def test_anthropic_model_passes_isolated_client(model_provider: str) -> None:
    """Anthropic Messages routes get a per-call HTTPHandler so abandoned streams
    can't deadlock litellm's shared module_level_client pool (see
    _uses_isolated_client)."""
    from litellm import HTTPHandler

    llm = LitellmLLM(
        api_key="test_key",
        model_provider=model_provider,
        model_name="claude-3-opus-20240229",
        max_input_tokens=200000,
    )

    with patch("litellm.completion") as mock_completion:
        mock_stream_chunks = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="claude-3-opus-20240229",
            ),
        ]
        mock_completion.return_value = litellm.stream_chunk_builder(mock_stream_chunks)

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        llm.invoke_raw(messages)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert isinstance(kwargs["client"], HTTPHandler)


@pytest.mark.parametrize(
    "model_provider",
    [LlmProviderNames.BEDROCK, LlmProviderNames.BEDROCK_CONVERSE],
)
def test_bedrock_model_passes_isolated_client(model_provider: str) -> None:
    """Bedrock gets a per-call HTTPHandler so abandoned streams can't deadlock
    litellm's shared module_level_client pool (see _uses_isolated_client)."""
    from litellm import HTTPHandler

    llm = LitellmLLM(
        api_key=None,
        model_provider=model_provider,
        model_name="anthropic.claude-3-sonnet-20240229-v1:0",
        max_input_tokens=200000,
    )

    with patch("litellm.completion") as mock_completion:
        mock_stream_chunks = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="anthropic.claude-3-sonnet-20240229-v1:0",
            ),
        ]
        mock_completion.return_value = litellm.stream_chunk_builder(mock_stream_chunks)

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        llm.invoke_raw(messages)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert isinstance(kwargs["client"], HTTPHandler)


def test_azure_openai_model_uses_httphandler_client() -> None:
    """Test that Azure OpenAI models get an HTTPHandler client passed.

    Azure OpenAI uses the same responses API as OpenAI, so it needs
    the same HTTPHandler isolation to avoid connection pool conflicts.
    """
    from litellm import HTTPHandler

    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.AZURE,
        model_name="gpt-6-luna",
        api_base="https://my-resource.openai.azure.com",
        api_version="2024-02-15-preview",
        max_input_tokens=128000,
    )

    with patch("litellm.completion") as mock_completion:
        mock_stream_chunks = [
            litellm.ModelResponse(
                id="chatcmpl-123",
                choices=[
                    litellm.Choices(
                        delta=_create_delta(role="assistant", content="Hello"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="gpt-6-luna",
            ),
        ]
        mock_completion.return_value = litellm.stream_chunk_builder(mock_stream_chunks)

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        llm.invoke_raw(messages)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert isinstance(kwargs["client"], HTTPHandler)


def test_openai_only_in_deployment_name_gets_isolated_client() -> None:
    """_uses_isolated_client() must also check deployment_name: an Azure
    Foundry model identified solely by its alias still needs the per-call
    HTTPHandler, or it silently rejoins litellm's shared connection pool."""
    from litellm import HTTPHandler

    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.AZURE,
        model_name="foundry-deploy-5",
        deployment_name="gpt-5.1",
        api_base="https://my-resource.openai.azure.us",
        api_version="2025-03-01-preview",
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.AZURE,
            model_name="foundry-deploy-5",
        ),
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []
        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        list(llm.stream_raw(messages))

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert isinstance(kwargs["client"], HTTPHandler)


def test_temporary_env_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    EXPECTED_ENV_VARS = {
        "ONYX_TEST_API_KEY": "test_value",
        "ONYX_TEST_TOKEN": "1",
        "ONYX_TEST_THIRD_KEY": "2",
    }

    CUSTOM_CONFIG = {
        "ONYX_TEST_API_KEY": "fdsfsdf",
        "ONYX_TEST_TOKEN": "3",
        "ONYX_TEST_RANDOM_SECRET": "123213",
    }

    for env_var, value in EXPECTED_ENV_VARS.items():
        monkeypatch.setenv(env_var, value)

    model_provider = LlmProviderNames.OPENAI
    model_name = "gpt-3.5-turbo"

    llm = LitellmLLM(
        api_key="test_key",
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=model_provider,
            model_name=model_name,
        ),
        model_kwargs={"metadata": {"foo": "bar"}},
        custom_config=CUSTOM_CONFIG,
    )

    # When custom_config is set, env injection forces stream=True and
    # reassembles via stream_chunk_builder, so the mock must return stream chunks.
    mock_stream_chunks = [
        litellm.ModelResponse(
            id="chatcmpl-123",
            choices=[
                litellm.Choices(
                    delta=_create_delta(role="assistant", content="Hello"),
                    finish_reason="stop",
                    index=0,
                )
            ],
            model="gpt-3.5-turbo",
        ),
    ]

    def on_litellm_completion(
        **kwargs: dict[str, Any],  # noqa: ARG001
    ) -> list[litellm.ModelResponse]:
        for env_var, value in CUSTOM_CONFIG.items():
            assert env_var in os.environ
            assert os.environ[env_var] == value

        return mock_stream_chunks

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.utils.SEND_USER_METADATA_TO_LLM_PROVIDER", False),
    ):
        mock_completion.side_effect = on_litellm_completion

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        identity = LLMUserIdentity(user_id="user_123", session_id="session_abc")

        llm.invoke_raw(messages, user_identity=identity)

        mock_completion.assert_called_once()
        kwargs = mock_completion.call_args.kwargs
        assert kwargs["stream"] is True
        assert "user" not in kwargs
        assert kwargs["metadata"]["foo"] == "bar"

        for env_var, value in EXPECTED_ENV_VARS.items():
            assert env_var in os.environ
            assert os.environ[env_var] == value

        assert "ONYX_TEST_RANDOM_SECRET" not in os.environ


def test_temporary_env_cleanup_on_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify env vars are restored even when an exception occurs during LLM invocation."""
    EXPECTED_ENV_VARS = {
        "ONYX_TEST_API_KEY": "test_value",
        "ONYX_TEST_TOKEN": "1",
        "ONYX_TEST_THIRD_KEY": "2",
    }

    CUSTOM_CONFIG = {
        "ONYX_TEST_API_KEY": "fdsfsdf",
        "ONYX_TEST_TOKEN": "3",
        "ONYX_TEST_RANDOM_SECRET": "123213",
    }

    for env_var, value in EXPECTED_ENV_VARS.items():
        monkeypatch.setenv(env_var, value)

    model_provider = LlmProviderNames.OPENAI
    model_name = "gpt-3.5-turbo"

    llm = LitellmLLM(
        api_key="test_key",
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=model_provider,
            model_name=model_name,
        ),
        model_kwargs={"metadata": {"foo": "bar"}},
        custom_config=CUSTOM_CONFIG,
    )

    def on_litellm_completion_raises(
        **kwargs: dict[str, Any],  # noqa: ARG001
    ) -> None:  # noqa: ARG001
        for env_var, value in CUSTOM_CONFIG.items():
            assert env_var in os.environ
            assert os.environ[env_var] == value

        raise RuntimeError("Simulated LLM API failure")

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.utils.SEND_USER_METADATA_TO_LLM_PROVIDER", False),
    ):
        mock_completion.side_effect = on_litellm_completion_raises

        messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
        identity = LLMUserIdentity(user_id="user_123", session_id="session_abc")

        with pytest.raises(RuntimeError, match="Simulated LLM API failure"):
            llm.invoke_raw(messages, user_identity=identity)

        mock_completion.assert_called_once()

        for env_var, value in EXPECTED_ENV_VARS.items():
            assert env_var in os.environ
            assert os.environ[env_var] == value

        assert "ONYX_TEST_RANDOM_SECRET" not in os.environ


@pytest.mark.parametrize("use_stream", [False, True], ids=["invoke", "stream"])
def test_multithreaded_custom_config_isolation(
    monkeypatch: pytest.MonkeyPatch,
    use_stream: bool,
) -> None:
    """Verify the env lock prevents concurrent LLM calls from seeing each other's custom_config.

    Two LitellmLLM instances with different custom_config dicts call invoke/stream
    concurrently. Both hold the exclusive write side of the env rwlock in
    temporary_env_and_lock, which serializes their access so each call only ever
    sees its own env vars—never the other's.
    """
    # Ensure these keys start unset
    monkeypatch.delenv("SHARED_KEY", raising=False)
    monkeypatch.delenv("LLM_A_ONLY_TOKEN", raising=False)
    monkeypatch.delenv("LLM_B_ONLY_TOKEN", raising=False)

    CONFIG_A = {
        "SHARED_KEY": "value_from_A",
        "LLM_A_ONLY_TOKEN": "a_secret",
    }
    CONFIG_B = {
        "SHARED_KEY": "value_from_B",
        "LLM_B_ONLY_TOKEN": "b_secret",
    }

    all_env_keys = list(set(list(CONFIG_A.keys()) + list(CONFIG_B.keys())))

    model_provider = LlmProviderNames.OPENAI
    model_name = "gpt-3.5-turbo"

    llm_a = LitellmLLM(
        api_key="key_a",
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=model_provider,
            model_name=model_name,
        ),
        custom_config=CONFIG_A,
    )
    llm_b = LitellmLLM(
        api_key="key_b",
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=model_provider,
            model_name=model_name,
        ),
        custom_config=CONFIG_B,
    )

    # Both invoke (under env injection) and stream use stream=True at the
    # litellm level, so the mock must return stream chunks.
    mock_stream_chunks = [
        litellm.ModelResponse(
            id="chatcmpl-123",
            choices=[
                litellm.Choices(
                    delta=_create_delta(role="assistant", content="Hi"),
                    finish_reason="stop",
                    index=0,
                )
            ],
            model=model_name,
        ),
    ]

    # Track what each call observed inside litellm.completion.
    # Keyed by api_key so we can identify which LLM instance made the call.
    observed_envs: dict[str, dict[str, str | None]] = {}

    def fake_completion(**kwargs: Any) -> list[litellm.ModelResponse]:
        time.sleep(0.1)  # We expect someone to get caught on the lock
        api_key = kwargs.get("api_key", "")
        label = "A" if api_key == "key_a" else "B"

        snapshot: dict[str, str | None] = {}
        for key in all_env_keys:
            snapshot[key] = os.environ.get(key)
        observed_envs[label] = snapshot

        return mock_stream_chunks

    errors: list[Exception] = []

    def run_llm(llm: LitellmLLM) -> None:
        try:
            messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
            if use_stream:
                list(llm.stream_raw(messages))
            else:
                llm.invoke_raw(messages)
        except Exception as e:
            errors.append(e)

    with patch("litellm.completion", side_effect=fake_completion):
        t_a = threading.Thread(target=run_llm, args=(llm_a,))
        t_b = threading.Thread(target=run_llm, args=(llm_b,))

        t_a.start()
        t_b.start()
        t_a.join(timeout=10)
        t_b.join(timeout=10)

    assert not errors, f"Thread errors: {errors}"
    assert "A" in observed_envs and "B" in observed_envs

    # Thread A must have seen its own config for SHARED_KEY, not B's
    assert observed_envs["A"]["SHARED_KEY"] == "value_from_A"
    assert observed_envs["A"]["LLM_A_ONLY_TOKEN"] == "a_secret"
    # A must NOT see B's exclusive key
    assert observed_envs["A"]["LLM_B_ONLY_TOKEN"] is None

    # Thread B must have seen its own config for SHARED_KEY, not A's
    assert observed_envs["B"]["SHARED_KEY"] == "value_from_B"
    assert observed_envs["B"]["LLM_B_ONLY_TOKEN"] == "b_secret"
    # B must NOT see A's exclusive key
    assert observed_envs["B"]["LLM_A_ONLY_TOKEN"] is None

    # After both calls, env should be clean
    assert os.environ.get("SHARED_KEY") is None
    assert os.environ.get("LLM_A_ONLY_TOKEN") is None
    assert os.environ.get("LLM_B_ONLY_TOKEN") is None


def test_multithreaded_invoke_without_custom_config_does_not_inject_env() -> None:
    """invoke() without custom_config takes the shared read lock but injects no env vars.

    Every call goes through temporary_env_and_lock (so it participates in the
    env rwlock during its litellm call and can't observe a concurrent
    custom_config call's injected secrets). Calls without custom_config pass an
    empty mapping, so they take the read lock but never mutate os.environ.
    """
    from onyx.llm import multi_llm as multi_llm_module

    model_provider = LlmProviderNames.OPENAI
    model_name = "gpt-3.5-turbo"

    llm_a = LitellmLLM(
        api_key="key_a",
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=model_provider,
            model_name=model_name,
        ),
    )
    llm_b = LitellmLLM(
        api_key="key_b",
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=get_max_input_tokens(
            model_provider=model_provider,
            model_name=model_name,
        ),
    )

    call_kwargs: dict[str, dict[str, Any]] = {}

    def fake_completion(
        **kwargs: Any,
    ) -> litellm.ModelResponse | list[litellm.ModelResponse]:
        api_key = kwargs.get("api_key", "")
        label = "A" if api_key == "key_a" else "B"
        call_kwargs[label] = kwargs
        return _simple_completion_result(kwargs, model_name)

    errors: list[Exception] = []

    def run_llm(llm: LitellmLLM) -> None:
        try:
            messages: list[ChatCompletionMessage] = [UserMessage(content="Hi")]
            llm.invoke_raw(messages)
        except Exception as e:
            errors.append(e)

    with (
        patch("litellm.completion", side_effect=fake_completion),
        patch.object(
            multi_llm_module,
            "temporary_env_and_lock",
            wraps=multi_llm_module.temporary_env_and_lock,
        ) as mock_env_lock,
    ):
        t_a = threading.Thread(target=run_llm, args=(llm_a,))
        t_b = threading.Thread(target=run_llm, args=(llm_b,))

        t_a.start()
        t_b.start()
        t_a.join(timeout=10)
        t_b.join(timeout=10)

    assert not errors, f"Thread errors: {errors}"
    assert "A" in call_kwargs and "B" in call_kwargs

    # Calls without injection use plain requests under the shared read lock.
    assert call_kwargs["A"]["stream"] is False
    assert call_kwargs["B"]["stream"] is False

    # Each call takes the lock via temporary_env_and_lock but injects nothing.
    assert mock_env_lock.call_count == 2
    for call in mock_env_lock.call_args_list:
        assert call.args[0] == {}


def test_invokes_without_custom_config_run_concurrently() -> None:
    """Calls without custom_config must not serialize each other.

    They take the shared read side of the env rwlock, so two concurrent
    invoke() calls run their litellm completions in parallel. Pins the fix for
    the regression where a global mutex serialized every LLM call in the
    process (parallel secondary-flow calls ran one at a time).
    """
    model_provider = LlmProviderNames.OPENAI
    model_name = "gpt-3.5-turbo"

    def build_llm(api_key: str) -> LitellmLLM:
        return LitellmLLM(
            api_key=api_key,
            model_provider=model_provider,
            model_name=model_name,
            max_input_tokens=get_max_input_tokens(
                model_provider=model_provider,
                model_name=model_name,
            ),
        )

    llm_a = build_llm("key_a")
    llm_b = build_llm("key_b")

    a_inside = threading.Event()
    b_inside = threading.Event()

    def fake_completion(
        **kwargs: Any,
    ) -> litellm.ModelResponse | list[litellm.ModelResponse]:
        # Each call waits for the other to also be inside its completion. If
        # readers were serialized by an exclusive lock, the first call would
        # time out here because the second could never enter.
        api_key = kwargs.get("api_key", "")
        mine, other = (
            (a_inside, b_inside) if api_key == "key_a" else (b_inside, a_inside)
        )
        mine.set()
        assert other.wait(timeout=5), (
            "Concurrent no-custom-config calls were serialized by the env lock"
        )
        return _simple_completion_result(kwargs, model_name)

    errors: list[Exception] = []

    def run_llm(llm: LitellmLLM) -> None:
        try:
            llm.invoke_raw([UserMessage(content="Hi")])
        except Exception as e:
            errors.append(e)

    with patch("litellm.completion", side_effect=fake_completion):
        t_a = threading.Thread(target=run_llm, args=(llm_a,))
        t_b = threading.Thread(target=run_llm, args=(llm_b,))

        t_a.start()
        t_b.start()
        t_a.join(timeout=10)
        t_b.join(timeout=10)

    assert not errors, f"Thread errors: {errors}"
    assert a_inside.is_set() and b_inside.is_set()


def test_keyless_reader_cannot_observe_writer_injected_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cross-tenant credential isolation in the shared process os.environ.

    A "victim" Bedrock call injects an env-only custom_config secret into
    os.environ for the duration of its litellm call (its AWS creds have kwarg
    equivalents and never take the env path). It does so under the env write
    lock. A concurrent keyless "attacker" Bedrock call (no custom_config) takes
    the shared read lock, so it must block until the writer releases the lock and
    restores os.environ — it can therefore only ever read a clean environment.

    Before the fix the attacker took nullcontext() (no lock) and could read the
    victim's secret straight out of os.environ. This test pins that the reader is
    blocked during the writer's window and sees no secret.
    """
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("VICTIM_ENV_ONLY_SECRET", raising=False)

    VICTIM_SECRET = "victim-aws-secret-DO-NOT-LEAK-0001"
    VICTIM_ACCESS_KEY_ID = "victim-akid-0002"
    VICTIM_ENV_ONLY_VALUE = "victim-env-only-DO-NOT-LEAK-0003"

    # Victim: Bedrock provider whose creds live in custom_config (env-var
    # format, mapped to kwargs) plus an env-only key that has no kwarg
    # equivalent and is therefore injected under the write lock.
    victim_llm = LitellmLLM(
        api_key=None,
        model_provider=LlmProviderNames.BEDROCK,
        model_name="anthropic.claude-3-sonnet-20240229-v1:0",
        max_input_tokens=200000,
        custom_config={
            "AWS_SECRET_ACCESS_KEY": VICTIM_SECRET,
            "AWS_ACCESS_KEY_ID": VICTIM_ACCESS_KEY_ID,
            "AWS_REGION_NAME": "us-east-1",
            "VICTIM_ENV_ONLY_SECRET": VICTIM_ENV_ONLY_VALUE,
        },
    )
    # Attacker: keyless Bedrock provider, NO custom_config -> shared read lock.
    attacker_llm = LitellmLLM(
        api_key=None,
        model_provider=LlmProviderNames.BEDROCK,
        model_name="anthropic.claude-3-haiku-20240307-v1:0",
        max_input_tokens=200000,
    )

    writer_inside = threading.Event()
    release_writer = threading.Event()
    reader_ran = threading.Event()
    reader_env_snapshot: dict[str, str | None] = {}
    writer_env_snapshot: dict[str, str | None] = {}

    def fake_completion(
        **kwargs: Any,
    ) -> litellm.ModelResponse | list[litellm.ModelResponse]:
        # The victim's custom_config is mapped into explicit kwargs, so its
        # presence distinguishes the victim (writer) from the keyless attacker.
        is_writer = "aws_secret_access_key" in kwargs
        if is_writer:
            # Holding the env write lock here; the env-only secret is live in
            # os.environ, while the mapped AWS creds must NOT be (they travel
            # as kwargs only). Keep the window open until released (bounded so
            # a broken lock can't hang).
            writer_env_snapshot["AWS_SECRET_ACCESS_KEY"] = os.environ.get(
                "AWS_SECRET_ACCESS_KEY"
            )
            writer_env_snapshot["VICTIM_ENV_ONLY_SECRET"] = os.environ.get(
                "VICTIM_ENV_ONLY_SECRET"
            )
            writer_inside.set()
            release_writer.wait(timeout=5)
        else:
            reader_env_snapshot["VICTIM_ENV_ONLY_SECRET"] = os.environ.get(
                "VICTIM_ENV_ONLY_SECRET"
            )
            reader_env_snapshot["AWS_SECRET_ACCESS_KEY"] = os.environ.get(
                "AWS_SECRET_ACCESS_KEY"
            )
            reader_ran.set()
        return _simple_completion_result(kwargs, str(kwargs["model"]))

    errors: list[Exception] = []

    def run_llm(llm: LitellmLLM) -> None:
        try:
            llm.invoke_raw([UserMessage(content="Hi")])
        except Exception as e:
            errors.append(e)

    with patch("litellm.completion", side_effect=fake_completion):
        victim_thread = threading.Thread(target=run_llm, args=(victim_llm,))
        victim_thread.start()
        assert writer_inside.wait(timeout=5), (
            "victim never entered the write-locked section"
        )

        attacker_thread = threading.Thread(target=run_llm, args=(attacker_llm,))
        attacker_thread.start()

        # While the writer holds the env write lock, the reader must be blocked
        # on the read lock: it cannot have run its completion yet. A leak (no
        # lock for readers) would let it read os.environ immediately.
        reader_ran_during_window = reader_ran.wait(timeout=1.0)

        release_writer.set()
        victim_thread.join(timeout=10)
        attacker_thread.join(timeout=10)

    assert not errors, f"Thread errors: {errors}"
    assert reader_ran.is_set(), "attacker never completed"

    # Inside the writer's window: the env-only key was injected, the mapped
    # AWS creds never touched os.environ.
    assert writer_env_snapshot["VICTIM_ENV_ONLY_SECRET"] == VICTIM_ENV_ONLY_VALUE
    assert writer_env_snapshot["AWS_SECRET_ACCESS_KEY"] is None

    # The attacker was blocked during the writer's env window...
    assert not reader_ran_during_window, (
        "Cross-tenant leak: keyless reader ran concurrently with the victim's "
        "env injection"
    )
    assert reader_env_snapshot["VICTIM_ENV_ONLY_SECRET"] is None
    assert reader_env_snapshot["AWS_SECRET_ACCESS_KEY"] is None

    # Env fully restored after the writer finished.
    assert os.environ.get("VICTIM_ENV_ONLY_SECRET") is None
    assert os.environ.get("AWS_SECRET_ACCESS_KEY") is None
    assert os.environ.get("AWS_ACCESS_KEY_ID") is None


# ---- Tests for temporary_env_and_lock reader/writer permutations ----
#
# These exercise the env rwlock directly (no LitellmLLM plumbing) so each
# reader/writer interleaving is pinned explicitly:
#   - reader || reader: concurrent
#   - reader -> writer: writer waits for active readers to drain
#   - writer -> reader: reader waits for the writer (covered here and by
#     test_keyless_reader_cannot_observe_writer_injected_secret above)
#   - reader -> writer -> reader: a reader arriving behind a queued writer
#     waits for that writer (write preference), then sees a clean env
#   - writer || writer: mutually exclusive
#   - exceptions: lock released and env restored on both paths

_ENV_LOCK_TEST_KEY = "ENV_RWLOCK_TEST_KEY"


def test_env_lock_many_readers_hold_concurrently() -> None:
    """All readers must be inside the lock at the same time."""
    num_readers = 4
    barrier = threading.Barrier(num_readers)
    errors: list[Exception] = []

    def reader() -> None:
        try:
            with temporary_env_and_lock({}):
                # Completes only if every reader is inside simultaneously; an
                # exclusive lock would leave the first reader stuck here until
                # the barrier times out and breaks.
                barrier.wait(timeout=5)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=reader) for _ in range(num_readers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors, f"Thread errors: {errors}"


def test_env_lock_writer_waits_for_active_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A writer must block until in-flight readers finish, and readers never
    observe the writer's env vars."""
    monkeypatch.delenv(_ENV_LOCK_TEST_KEY, raising=False)

    reader_inside = threading.Event()
    release_reader = threading.Event()
    writer_inside = threading.Event()
    errors: list[Exception] = []

    def reader() -> None:
        try:
            with temporary_env_and_lock({}):
                reader_inside.set()
                assert release_reader.wait(timeout=5), "reader never released"
                # Writer is queued but must not have injected env yet.
                assert os.environ.get(_ENV_LOCK_TEST_KEY) is None
        except Exception as e:
            errors.append(e)

    def writer() -> None:
        try:
            with temporary_env_and_lock({_ENV_LOCK_TEST_KEY: "writer_value"}):
                writer_inside.set()
                assert os.environ.get(_ENV_LOCK_TEST_KEY) == "writer_value"
        except Exception as e:
            errors.append(e)

    reader_thread = threading.Thread(target=reader)
    reader_thread.start()
    assert reader_inside.wait(timeout=5), "reader never entered"

    writer_thread = threading.Thread(target=writer)
    writer_thread.start()

    # Writer must stay blocked while the read lock is held.
    assert not writer_inside.wait(timeout=0.3), (
        "writer entered while a reader held the lock"
    )

    release_reader.set()
    reader_thread.join(timeout=10)
    writer_thread.join(timeout=10)

    assert not errors, f"Thread errors: {errors}"
    assert writer_inside.is_set(), "writer never entered after readers drained"
    assert os.environ.get(_ENV_LOCK_TEST_KEY) is None


def test_env_lock_read_write_read_sequencing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """reader1 -> writer -> reader2: a reader arriving while a writer is queued
    must wait behind it (write preference, so writers can't starve), and once
    the writer finishes the late reader sees a clean environment."""
    monkeypatch.delenv(_ENV_LOCK_TEST_KEY, raising=False)

    r1_inside = threading.Event()
    release_r1 = threading.Event()
    writer_inside = threading.Event()
    release_writer = threading.Event()
    r2_inside = threading.Event()
    order: list[str] = []
    order_lock = threading.Lock()
    errors: list[Exception] = []

    def record(label: str) -> None:
        with order_lock:
            order.append(label)

    def reader1() -> None:
        try:
            with temporary_env_and_lock({}):
                record("r1")
                r1_inside.set()
                assert release_r1.wait(timeout=5), "r1 never released"
        except Exception as e:
            errors.append(e)

    def writer() -> None:
        try:
            with temporary_env_and_lock({_ENV_LOCK_TEST_KEY: "writer_value"}):
                record("w")
                writer_inside.set()
                assert os.environ.get(_ENV_LOCK_TEST_KEY) == "writer_value"
                assert release_writer.wait(timeout=5), "writer never released"
        except Exception as e:
            errors.append(e)

    def reader2() -> None:
        try:
            with temporary_env_and_lock({}):
                record("r2")
                r2_inside.set()
                # Writer restored the env before releasing the lock.
                assert os.environ.get(_ENV_LOCK_TEST_KEY) is None
        except Exception as e:
            errors.append(e)

    r1_thread = threading.Thread(target=reader1)
    r1_thread.start()
    assert r1_inside.wait(timeout=5), "r1 never entered"

    writer_thread = threading.Thread(target=writer)
    writer_thread.start()
    # Let the writer reach the blocked wlock acquisition before r2 arrives.
    assert not writer_inside.wait(timeout=0.3), "writer entered while r1 held the lock"

    r2_thread = threading.Thread(target=reader2)
    r2_thread.start()
    # r2 arrived after the writer queued, so it must wait behind the writer.
    assert not r2_inside.wait(timeout=0.3), (
        "late reader jumped ahead of a queued writer"
    )

    release_r1.set()
    assert writer_inside.wait(timeout=5), "writer never entered after r1 exited"
    # While the writer holds the lock, r2 must still be blocked.
    assert not r2_inside.wait(timeout=0.3), "reader entered during write section"

    release_writer.set()
    assert r2_inside.wait(timeout=5), "r2 never entered after the writer exited"

    r1_thread.join(timeout=10)
    writer_thread.join(timeout=10)
    r2_thread.join(timeout=10)

    assert not errors, f"Thread errors: {errors}"
    assert order == ["r1", "w", "r2"]
    assert os.environ.get(_ENV_LOCK_TEST_KEY) is None


def test_env_lock_writers_are_mutually_exclusive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent writers serialize; each sees only its own env value and the
    environment is fully restored afterwards."""
    monkeypatch.delenv(_ENV_LOCK_TEST_KEY, raising=False)

    active = 0
    max_active = 0
    counter_lock = threading.Lock()
    errors: list[Exception] = []

    def writer(value: str) -> None:
        nonlocal active, max_active
        try:
            with temporary_env_and_lock({_ENV_LOCK_TEST_KEY: value}):
                with counter_lock:
                    active += 1
                    max_active = max(max_active, active)
                assert os.environ.get(_ENV_LOCK_TEST_KEY) == value
                time.sleep(0.05)
                assert os.environ.get(_ENV_LOCK_TEST_KEY) == value
                with counter_lock:
                    active -= 1
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=writer, args=(f"value_{i}",)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors, f"Thread errors: {errors}"
    assert max_active == 1, "two writers held the lock at once"
    assert os.environ.get(_ENV_LOCK_TEST_KEY) is None


def test_env_lock_released_and_env_restored_on_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An exception inside either section releases the lock and, for writers,
    restores the pre-existing env value."""
    monkeypatch.setenv(_ENV_LOCK_TEST_KEY, "original")

    with pytest.raises(RuntimeError, match="writer boom"):
        with temporary_env_and_lock({_ENV_LOCK_TEST_KEY: "writer_value"}):
            assert os.environ.get(_ENV_LOCK_TEST_KEY) == "writer_value"
            raise RuntimeError("writer boom")
    assert os.environ.get(_ENV_LOCK_TEST_KEY) == "original"

    with pytest.raises(RuntimeError, match="reader boom"):
        with temporary_env_and_lock({}):
            raise RuntimeError("reader boom")

    with temporary_env_and_lock({_ENV_LOCK_TEST_KEY: "writer_value_2"}):
        assert os.environ.get(_ENV_LOCK_TEST_KEY) == "writer_value_2"
    assert os.environ.get(_ENV_LOCK_TEST_KEY) == "original"
    with temporary_env_and_lock({}):
        assert os.environ.get(_ENV_LOCK_TEST_KEY) == "original"


def test_messages_contain_tool_content_with_tool_role() -> None:
    from onyx.llm.multi_llm import _messages_contain_tool_content

    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "I'll search for that."},
        {"role": "tool", "content": "search results", "tool_call_id": "tc_1"},
    ]
    assert _messages_contain_tool_content(messages) is True


def test_messages_contain_tool_content_with_tool_calls() -> None:
    from onyx.llm.multi_llm import _messages_contain_tool_content

    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Hello"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "tc_1",
                    "type": "function",
                    "function": {"name": "search", "arguments": "{}"},
                }
            ],
        },
    ]
    assert _messages_contain_tool_content(messages) is True


def test_messages_contain_tool_content_without_tools() -> None:
    from onyx.llm.multi_llm import _messages_contain_tool_content

    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi there!"},
    ]
    assert _messages_contain_tool_content(messages) is False


def test_strip_tool_content_converts_assistant_tool_calls_to_text() -> None:
    from onyx.llm.multi_llm import _strip_tool_content_from_messages

    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Search for cats"},
        {
            "role": "assistant",
            "content": "Let me search.",
            "tool_calls": [
                {
                    "id": "tc_1",
                    "type": "function",
                    "function": {
                        "name": "search",
                        "arguments": '{"query": "cats"}',
                    },
                }
            ],
        },
        {
            "role": "tool",
            "content": "Found 3 results about cats.",
            "tool_call_id": "tc_1",
        },
        {"role": "assistant", "content": "Here are the results."},
    ]

    result = _strip_tool_content_from_messages(messages)

    assert len(result) == 4

    # First message unchanged
    assert result[0] == {"role": "user", "content": "Search for cats"}

    assert result[1]["role"] == "assistant"
    assert "tool_calls" not in result[1]
    assert isinstance(result[1]["content"], str)
    assert "Let me search." in result[1]["content"]
    assert isinstance(result[1]["content"], str)
    assert "[Tool Call]" in result[1]["content"]
    assert isinstance(result[1]["content"], str)
    assert "search" in result[1]["content"]
    assert isinstance(result[1]["content"], str)
    assert "tc_1" in result[1]["content"]

    assert result[2]["role"] == "user"
    assert isinstance(result[2]["content"], str)
    assert "[Tool Result]" in result[2]["content"]
    assert isinstance(result[2]["content"], str)
    assert "tc_1" in result[2]["content"]
    assert isinstance(result[2]["content"], str)
    assert "Found 3 results about cats." in result[2]["content"]

    assert result[3] == {"role": "assistant", "content": "Here are the results."}


def test_strip_tool_content_handles_assistant_with_no_text_content() -> None:
    from onyx.llm.multi_llm import _strip_tool_content_from_messages

    messages: list[dict[str, Any]] = [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "tc_1",
                    "type": "function",
                    "function": {"name": "search", "arguments": "{}"},
                }
            ],
        },
    ]

    result = _strip_tool_content_from_messages(messages)
    assert result[0]["role"] == "assistant"
    assert isinstance(result[0]["content"], str)
    assert "[Tool Call]" in result[0]["content"]
    assert "tool_calls" not in result[0]


def test_strip_tool_content_passes_through_non_tool_messages() -> None:
    from onyx.llm.multi_llm import _strip_tool_content_from_messages

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi!"},
    ]

    result = _strip_tool_content_from_messages(messages)
    assert result == messages


def test_strip_tool_content_handles_list_content_blocks() -> None:
    from onyx.llm.multi_llm import _strip_tool_content_from_messages

    messages: list[dict[str, Any]] = [
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "Searching now."}],
            "tool_calls": [
                {
                    "id": "tc_1",
                    "type": "function",
                    "function": {"name": "search", "arguments": "{}"},
                }
            ],
        },
        {
            "role": "tool",
            "content": [
                {"type": "text", "text": "result A"},
                {"type": "text", "text": "result B"},
            ],
            "tool_call_id": "tc_1",
        },
    ]

    result = _strip_tool_content_from_messages(messages)

    assert result[0]["role"] == "assistant"
    assert isinstance(result[0]["content"], str)
    assert "Searching now." in result[0]["content"]
    assert isinstance(result[0]["content"], str)
    assert "[Tool Call]" in result[0]["content"]
    assert isinstance(result[0]["content"], str)

    assert result[1]["role"] == "user"
    assert isinstance(result[1]["content"], str)
    assert "result A" in result[1]["content"]
    assert isinstance(result[1]["content"], str)
    assert "result B" in result[1]["content"]
    assert isinstance(result[1]["content"], str)


def test_strip_tool_content_merges_consecutive_tool_results() -> None:
    """Bedrock requires strict user/assistant alternation. Multiple parallel
    tool results must be merged into a single user message."""
    from onyx.llm.multi_llm import _strip_tool_content_from_messages

    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "weather and news?"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "tc_1",
                    "type": "function",
                    "function": {"name": "search_weather", "arguments": "{}"},
                },
                {
                    "id": "tc_2",
                    "type": "function",
                    "function": {"name": "search_news", "arguments": "{}"},
                },
            ],
        },
        {"role": "tool", "content": "sunny 72F", "tool_call_id": "tc_1"},
        {"role": "tool", "content": "headline news", "tool_call_id": "tc_2"},
        {"role": "assistant", "content": "Here are the results."},
    ]

    result = _strip_tool_content_from_messages(messages)

    assert len(result) == 4
    roles = [m["role"] for m in result]
    assert roles == ["user", "assistant", "user", "assistant"]

    merged = result[2]["content"]
    assert isinstance(merged, str)
    assert "tc_1" in merged
    assert "sunny 72F" in merged
    assert "tc_2" in merged
    assert "headline news" in merged


_BEDROCK_CLAUDE = "anthropic.claude-sonnet-4-20250514-v1:0"


def _weather_history() -> list[ChatCompletionMessage]:
    return [
        UserMessage(content="Weather?"),
        AssistantMessage(
            content="Checking",
            tool_calls=[
                ToolCall(
                    id="weather-call",
                    function=RequestFunctionCall(
                        name="get_weather", arguments='{"location":"Paris"}'
                    ),
                )
            ],
        ),
        ToolMessage(tool_call_id="weather-call", content="Sunny, 20C"),
    ]


@pytest.mark.parametrize(
    "model_provider, model_name",
    [
        (LlmProviderNames.BEDROCK, _BEDROCK_CLAUDE),
        (LlmProviderNames.BEDROCK_CONVERSE, _BEDROCK_CLAUDE),
        (LlmProviderNames.OLLAMA, "llama3.2"),
        (LlmProviderNames.OLLAMA_CHAT, "llama3.2"),
    ],
)
def test_raw_auto_request_keeps_native_tool_history(
    model_provider: str, model_name: str
) -> None:
    llm = LitellmLLM(
        api_key=None,
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=200000,
    )
    messages = _weather_history()
    original = [message.model_dump() for message in messages]
    with patch("litellm.completion", return_value=[]) as completion:
        list(
            llm.stream_raw(
                messages,
                tools=_TOOL_CHOICE_DOWNGRADE_TOOLS,
                tool_choice=ToolChoiceOptions.AUTO,
            )
        )
    sent = completion.call_args.kwargs
    assert sent["tools"]
    assert sent["tool_choice"] == ToolChoiceOptions.AUTO
    calls = [
        message["tool_calls"]
        for message in sent["messages"]
        if message.get("tool_calls")
    ]
    assert calls == [
        [
            {
                "id": "weather-call",
                "type": "function",
                "function": {
                    "name": "get_weather",
                    "arguments": '{"location":"Paris"}',
                },
            }
        ]
    ]
    results = [message for message in sent["messages"] if message["role"] == "tool"]
    assert results == [
        {"role": "tool", "tool_call_id": "weather-call", "content": "Sunny, 20C"}
    ]
    assert [message.model_dump() for message in messages] == original


@pytest.mark.parametrize(
    "model_provider, model_name, keeps_tools",
    [
        (LlmProviderNames.BEDROCK, _BEDROCK_CLAUDE, False),
        (LlmProviderNames.BEDROCK_CONVERSE, _BEDROCK_CLAUDE, False),
        (LlmProviderNames.OLLAMA, "llama3.2", False),
        (LlmProviderNames.OLLAMA_CHAT, "llama3.2", False),
        (LlmProviderNames.OPENROUTER, "z-ai/glm-5.3", True),
        (LlmProviderNames.OPENROUTER, "qwen/qwen3.7-plus", True),
    ],
)
def test_raw_none_request_omits_schemas_where_the_adapter_cannot_forbid_calls(
    model_provider: str, model_name: str, keeps_tools: bool
) -> None:
    """Gateway requests use the raw layer: NONE omits the schemas where the
    adapter cannot forbid calls, and goes to other models as sent."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=200000,
    )
    messages = _weather_history()
    original = [message.model_dump() for message in messages]
    with patch("litellm.completion", return_value=[]) as completion:
        list(
            llm.stream_raw(
                messages,
                tools=_TOOL_CHOICE_DOWNGRADE_TOOLS,
                tool_choice=ToolChoiceOptions.NONE,
            )
        )
    sent = completion.call_args.kwargs
    assert [message.model_dump() for message in messages] == original
    if keeps_tools:
        assert sent["tools"] == _TOOL_CHOICE_DOWNGRADE_TOOLS
        assert sent["tool_choice"] == ToolChoiceOptions.NONE
        return
    assert not sent.get("tools")
    assert "tool_choice" not in sent
    if model_provider in {LlmProviderNames.BEDROCK, LlmProviderNames.BEDROCK_CONVERSE}:
        assert all(
            message["role"] != "tool" and not message.get("tool_calls")
            for message in sent["messages"]
        )
    assert all(
        value in str(sent["messages"]) for value in ("get_weather", "Paris", "Sunny")
    )


@pytest.mark.parametrize(
    "model_provider, model_name, expected_choice",
    [
        (LlmProviderNames.OPENAI, "gpt-6-luna", ToolChoiceOptions.NONE),
        (LlmProviderNames.ANTHROPIC, "claude-sonnet-4-5", ToolChoiceOptions.NONE),
        (LlmProviderNames.VERTEX_AI, "gemini-2.5-pro", ToolChoiceOptions.NONE),
        (LlmProviderNames.BEDROCK, _BEDROCK_CLAUDE, ToolChoiceOptions.AUTO),
        (LlmProviderNames.BEDROCK_CONVERSE, _BEDROCK_CLAUDE, ToolChoiceOptions.AUTO),
        (LlmProviderNames.OLLAMA_CHAT, "llama3.2", ToolChoiceOptions.AUTO),
        (LlmProviderNames.OPENROUTER, "z-ai/glm-5.3", ToolChoiceOptions.AUTO),
        (LlmProviderNames.OPENROUTER, "qwen/qwen3.7-plus", ToolChoiceOptions.AUTO),
    ],
)
def test_final_step_keeps_tool_definitions_and_history(
    model_provider: str, model_name: str, expected_choice: ToolChoiceOptions
) -> None:
    """An agent step with no allowed tools sends the tools and history of the
    steps before it; providers that cannot send NONE receive AUTO."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=200000,
    )
    tools = [
        onyx.llm.models.ToolDefinition(
            name="get_weather",
            description="Get the current weather for a location",
            parameters={
                "type": "object",
                "properties": {"location": {"type": "string"}},
                "required": ["location"],
            },
        )
    ]
    history: list[onyx.llm.models.Message] = [
        AppUserMessage(content="Weather in Paris?"),
        onyx.llm.models.AssistantMessage(
            content=[
                onyx.llm.models.ToolCall(
                    id="weather-call",
                    name="get_weather",
                    arguments={"location": "Paris"},
                )
            ]
        ),
        onyx.llm.models.ToolResultMessage(
            tool_call_id="weather-call", tool_name="get_weather", content="Sunny, 20C"
        ),
    ]
    sent: list[Mapping[str, Any]] = []
    for allowed, choice in (
        (None, ToolChoiceOptions.AUTO),
        (frozenset[str](), ToolChoiceOptions.NONE),
    ):
        with patch("litellm.completion", return_value=[]) as completion:
            list(
                llm.stream(
                    GenerationRequest(
                        messages=history,
                        tools=tools,
                        allowed_tool_names=allowed,
                        options=onyx.llm.models.GenerationOptions(tool_choice=choice),
                    )
                )
            )
        sent.append(completion.call_args.kwargs)
    earlier, final = sent
    assert [tool["function"]["name"] for tool in final["tools"]] == ["get_weather"]
    assert final["tools"] == earlier["tools"]
    assert final["messages"] == earlier["messages"]
    assert final["tool_choice"] == expected_choice


def test_no_tool_choice_sent_when_no_tools(default_multi_llm: LitellmLLM) -> None:
    """Regression test for providers (e.g. Fireworks) that reject tool_choice=null.

    When no tools are provided, tool_choice must not be forwarded to
    litellm.completion() at all — not even as None.
    """
    messages: list[ChatCompletionMessage] = [UserMessage(content="Hello!")]

    mock_stream_chunks = [
        litellm.ModelResponse(
            id="chatcmpl-123",
            choices=[
                litellm.Choices(
                    delta=_create_delta(role="assistant", content="Hello!"),
                    finish_reason="stop",
                    index=0,
                )
            ],
            model="gpt-3.5-turbo",
        ),
    ]

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = litellm.stream_chunk_builder(mock_stream_chunks)

        default_multi_llm.invoke_raw(messages, tools=None)

        _, kwargs = mock_completion.call_args
        assert "tool_choice" not in kwargs, (
            "tool_choice must not be sent to providers when no tools are provided"
        )


_TOOL_CHOICE_DOWNGRADE_TOOLS: list[dict[str, JsonValue]] = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get the current weather for a location",
            "parameters": {
                "type": "object",
                "properties": {"location": {"type": "string"}},
                "required": ["location"],
            },
        },
    }
]


@pytest.mark.parametrize(
    "model_provider, model_name",
    [
        (LlmProviderNames.OPENROUTER, "qwen/qwen3.7-plus"),
        (LlmProviderNames.ANTHROPIC, "claude-sonnet-5"),
        (LlmProviderNames.OPENROUTER, "z-ai/glm-5.3"),
    ],
)
def test_required_tool_choice_downgraded_to_auto(
    model_provider: str, model_name: str
) -> None:
    """Claude, Qwen thinking, and GLM models reject/degrade required
    tool_choice, so it must be sent to the provider as AUTO instead."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=model_provider,
        model_name=model_name,
        max_input_tokens=32000,
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Weather in NYC?")]
        list(
            llm.stream_raw(
                messages,
                tools=_TOOL_CHOICE_DOWNGRADE_TOOLS,
                tool_choice=ToolChoiceOptions.REQUIRED,
            )
        )

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["tool_choice"] == ToolChoiceOptions.AUTO


def test_qwen_only_in_deployment_name_downgrades_tool_choice() -> None:
    """is_qwen_model must also check deployment_name, same identity gap as
    is_claude_model above it. A Qwen model reachable only by alias must
    still get the required->auto downgrade or the provider 400s."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.LITELLM_PROXY,
        model_name="foundry-deploy-3",
        deployment_name="qwen/qwen3.7-plus",
        max_input_tokens=32000,
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Weather in NYC?")]
        list(
            llm.stream_raw(
                messages,
                tools=_TOOL_CHOICE_DOWNGRADE_TOOLS,
                tool_choice=ToolChoiceOptions.REQUIRED,
            )
        )

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["tool_choice"] == ToolChoiceOptions.AUTO


def test_required_tool_choice_preserved_for_other_models(
    default_multi_llm: LitellmLLM,
) -> None:
    """Models without the thinking-mode constraint must keep required."""
    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Weather in NYC?")]
        list(
            default_multi_llm.stream_raw(
                messages,
                tools=_TOOL_CHOICE_DOWNGRADE_TOOLS,
                tool_choice=ToolChoiceOptions.REQUIRED,
            )
        )

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["tool_choice"] == ToolChoiceOptions.REQUIRED


def test_named_tool_choice_serialized_for_litellm(
    default_multi_llm: LitellmLLM,
) -> None:
    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Weather in NYC?")]
        list(
            default_multi_llm.stream_raw(
                messages,
                tools=_TOOL_CHOICE_DOWNGRADE_TOOLS,
                tool_choice=NamedToolChoice(name="get_weather"),
            )
        )

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["tool_choice"] == {
            "type": "function",
            "function": {"name": "get_weather"},
        }


def test_named_tool_choice_not_downgraded_for_claude_model() -> None:
    """Unlike REQUIRED, a NamedToolChoice must pass through unchanged even for
    models that downgrade tool_choice=required."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.ANTHROPIC,
        model_name="claude-sonnet-5",
        max_input_tokens=32000,
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Weather in NYC?")]
        list(
            llm.stream_raw(
                messages,
                tools=_TOOL_CHOICE_DOWNGRADE_TOOLS,
                tool_choice=NamedToolChoice(name="get_weather"),
            )
        )

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["tool_choice"] == {
            "type": "function",
            "function": {"name": "get_weather"},
        }


def test_named_tool_choice_skips_legacy_claude_thinking() -> None:
    """Anthropic rejects thinking.type=enabled combined with a forced tool, so
    a NamedToolChoice must suppress the legacy budget_tokens thinking param."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.ANTHROPIC,
        model_name="claude-sonnet-4-5",
        max_input_tokens=32000,
    )

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
    ):
        mock_completion.return_value = []

        messages: list[ChatCompletionMessage] = [UserMessage(content="Weather in NYC?")]
        list(
            llm.stream_raw(
                messages,
                tools=_TOOL_CHOICE_DOWNGRADE_TOOLS,
                tool_choice=NamedToolChoice(name="get_weather"),
                reasoning_effort=ReasoningEffort.HIGH,
            )
        )

        kwargs = mock_completion.call_args.kwargs
        assert "thinking" not in kwargs
        assert kwargs["tool_choice"] == {
            "type": "function",
            "function": {"name": "get_weather"},
        }


def test_bifrost_normalizes_api_base_in_model_kwargs() -> None:
    llm = LitellmLLM(
        api_key="test_key",
        api_base="https://bifrost.example.com/",
        model_provider=LlmProviderNames.BIFROST,
        model_name="anthropic/claude-sonnet-4-6",
        max_input_tokens=32000,
    )

    assert llm._custom_llm_provider == "openai"
    assert llm._api_base == "https://bifrost.example.com/v1"
    assert llm._model_kwargs["api_base"] == "https://bifrost.example.com/v1"


def _weather_tool_call_message() -> AssistantMessage:
    return AssistantMessage(
        content=None,
        tool_calls=[
            ToolCall(
                id="tc_1",
                function=RequestFunctionCall(name="get_weather", arguments="{}"),
            )
        ],
    )


def test_prompt_in_tool_loop_true() -> None:
    from onyx.llm.multi_llm import _prompt_in_tool_loop

    messages: list[ChatCompletionMessage] = [
        UserMessage(content="What's the weather?"),
        _weather_tool_call_message(),
        ToolMessage(content="sunny", tool_call_id="tc_1"),
    ]
    assert _prompt_in_tool_loop(messages) is True


def test_prompt_in_tool_loop_false_after_completed_tool_turn() -> None:
    """A tool call in an earlier, answered turn must not disable thinking."""
    from onyx.llm.multi_llm import _prompt_in_tool_loop

    messages: list[ChatCompletionMessage] = [
        UserMessage(content="What's the weather?"),
        _weather_tool_call_message(),
        ToolMessage(content="sunny", tool_call_id="tc_1"),
        AssistantMessage(content="It is sunny."),
        UserMessage(content="And tomorrow?"),
    ]
    assert _prompt_in_tool_loop(messages) is False


def test_prompt_in_tool_loop_false_no_tools() -> None:
    from onyx.llm.multi_llm import _prompt_in_tool_loop

    messages: list[ChatCompletionMessage] = [
        UserMessage(content="Hello"),
        AssistantMessage(content="Hi there!"),
    ]
    assert _prompt_in_tool_loop(messages) is False


def test_prompt_in_tool_loop_false_user_only() -> None:
    from onyx.llm.multi_llm import _prompt_in_tool_loop

    messages: list[ChatCompletionMessage] = [UserMessage(content="Hello")]
    assert _prompt_in_tool_loop(messages) is False


def test_bedrock_claude_keeps_thinking_when_thinking_blocks_missing() -> None:
    """Bedrock accepts a tool-call message without thinking blocks, so the
    requested thinking stays on through the tool loop."""
    llm = LitellmLLM(
        api_key=None,
        model_provider=LlmProviderNames.BEDROCK,
        model_name="anthropic.claude-sonnet-4-20250514-v1:0",
        max_input_tokens=200000,
    )

    messages: list[ChatCompletionMessage] = [
        UserMessage(content="What's the weather?"),
        AssistantMessage(
            content=None,
            tool_calls=[
                ToolCall(
                    id="tc_1",
                    function=RequestFunctionCall(
                        name="get_weather",
                        arguments='{"city": "Paris"}',
                    ),
                )
            ],
        ),
        onyx.llm.model_request.ToolMessage(
            content="22°C sunny",
            tool_call_id="tc_1",
        ),
    ]

    tools: list[dict[str, JsonValue]] = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get the weather",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                },
            },
        }
    ]

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
    ):
        mock_completion.return_value = []

        list(
            llm.stream_raw(messages, tools=tools, reasoning_effort=ReasoningEffort.HIGH)
        )

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["thinking"]["type"] == "enabled", (
            "thinking stays on when thinking_blocks are missing "
            "from assistant messages with tool_calls"
        )


def test_bedrock_claude_keeps_thinking_when_no_tool_history() -> None:
    """When thinking is enabled and there are no historical assistant messages
    with tool_calls, the thinking param should be preserved."""
    llm = LitellmLLM(
        api_key=None,
        model_provider=LlmProviderNames.BEDROCK,
        model_name="anthropic.claude-sonnet-4-20250514-v1:0",
        max_input_tokens=200000,
    )

    messages: list[ChatCompletionMessage] = [
        UserMessage(content="What's the weather?"),
    ]

    tools: list[dict[str, JsonValue]] = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get the weather",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                },
            },
        }
    ]

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.model_is_reasoning_model", return_value=True),
    ):
        mock_completion.return_value = []

        list(
            llm.stream_raw(messages, tools=tools, reasoning_effort=ReasoningEffort.HIGH)
        )

        kwargs = mock_completion.call_args.kwargs
        assert "thinking" in kwargs, (
            "thinking param should be preserved when no assistant messages "
            "with tool_calls exist in history"
        )
        assert kwargs["thinking"]["type"] == "enabled"


def test_aliased_claude_deployment_keeps_thinking() -> None:
    """LiteLLM drops thinking for a model name it does not know; the alias of a
    Claude deployment is such a name."""
    llm = LitellmLLM(
        api_key="test_key",
        api_base="https://my-resource.services.ai.azure.com/anthropic",
        model_provider=LlmProviderNames.ANTHROPIC,
        model_name="prod-chat",
        base_model="claude-sonnet-4-5",
        max_input_tokens=200000,
    )

    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False),
    ):
        mock_completion.return_value = []
        list(
            llm.stream_raw(
                [UserMessage(content="Hi")], reasoning_effort=ReasoningEffort.HIGH
            )
        )

    kwargs = mock_completion.call_args.kwargs
    assert kwargs["thinking"]["type"] == "enabled"
    assert "thinking" in kwargs["allowed_openai_params"]


def test_bifrost_claude_includes_allowed_openai_params() -> None:
    llm = LitellmLLM(
        api_key="test_key",
        api_base="https://bifrost.example.com",
        model_provider=LlmProviderNames.BIFROST,
        model_name="anthropic/claude-sonnet-4-6",
        max_input_tokens=32000,
    )

    messages: list[ChatCompletionMessage] = [
        UserMessage(content="Use a tool if needed")
    ]
    tools: list[dict[str, JsonValue]] = [
        {
            "type": "function",
            "function": {
                "name": "lookup",
                "description": "Look up data",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            },
        }
    ]
    mock_stream_chunks = [
        litellm.ModelResponse(
            id="chatcmpl-123",
            choices=[
                litellm.Choices(
                    delta=_create_delta(role="assistant", content="Done"),
                    finish_reason="stop",
                    index=0,
                )
            ],
            model="anthropic/claude-sonnet-4-6",
        ),
    ]

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = litellm.stream_chunk_builder(mock_stream_chunks)

        llm.invoke_raw(messages, tools=tools)

        kwargs = mock_completion.call_args.kwargs
        assert kwargs["model"] == "anthropic/claude-sonnet-4-6"
        assert kwargs["base_url"] == "https://bifrost.example.com/v1"
        assert kwargs["custom_llm_provider"] == "openai"
        assert kwargs["allowed_openai_params"] == ["tool_choice"]


def _simple_stream_chunks(model_name: str) -> list[litellm.ModelResponse]:
    return [
        litellm.ModelResponse(
            id="chatcmpl-123",
            choices=[
                litellm.Choices(
                    delta=_create_delta(role="assistant", content="Hi"),
                    finish_reason="stop",
                    index=0,
                )
            ],
            model=model_name,
        ),
    ]


def _simple_response(model_name: str) -> litellm.ModelResponse:
    return litellm.ModelResponse(
        id="chatcmpl-123",
        choices=[
            litellm.Choices(
                message=litellm.Message(role="assistant", content="Hi"),
                finish_reason="stop",
                index=0,
            )
        ],
        model=model_name,
    )


def _simple_completion_result(
    kwargs: Mapping[str, Any], model_name: str
) -> litellm.ModelResponse | list[litellm.ModelResponse]:
    """Return what litellm.completion returns for the requested stream mode."""
    if kwargs.get("stream"):
        return _simple_stream_chunks(model_name)
    return _simple_response(model_name)


def test_injection_disabled_maps_kwargs_and_never_touches_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cloud posture: mapped keys become litellm kwargs, unmapped keys are
    dropped, and os.environ is never mutated."""
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    monkeypatch.delenv("ENV_ONLY_KEY", raising=False)

    llm = LitellmLLM(
        api_key=None,
        model_provider=LlmProviderNames.BEDROCK,
        model_name="anthropic.claude-3-sonnet-20240229-v1:0",
        max_input_tokens=200000,
        custom_config={
            "AWS_ACCESS_KEY_ID": "akid",
            "AWS_SECRET_ACCESS_KEY": "secret",
            "AWS_REGION_NAME": "us-east-1",
            "ENV_ONLY_KEY": "env-only-value",
        },
    )

    env_during_call: dict[str, str | None] = {}

    def fake_completion(
        **kwargs: Any,
    ) -> litellm.ModelResponse | list[litellm.ModelResponse]:
        env_during_call["AWS_SECRET_ACCESS_KEY"] = os.environ.get(
            "AWS_SECRET_ACCESS_KEY"
        )
        env_during_call["ENV_ONLY_KEY"] = os.environ.get("ENV_ONLY_KEY")
        return _simple_completion_result(
            kwargs, "anthropic.claude-3-sonnet-20240229-v1:0"
        )

    from onyx.llm import multi_llm as multi_llm_module

    env_before = dict(os.environ)
    with (
        patch("litellm.completion", side_effect=fake_completion) as mock_completion,
        patch(
            "onyx.llm.multi_llm._env_injection_enabled",
            return_value=False,
        ),
        patch.object(
            multi_llm_module,
            "temporary_env_and_lock",
            wraps=multi_llm_module.temporary_env_and_lock,
        ) as mock_env_lock,
    ):
        llm.invoke_raw([UserMessage(content="Hi")])

    kwargs = mock_completion.call_args.kwargs
    assert kwargs["aws_access_key_id"] == "akid"
    assert kwargs["aws_secret_access_key"] == "secret"
    assert kwargs["aws_region_name"] == "us-east-1"
    # The env-only key is dropped: not a kwarg, not an env var.
    assert "ENV_ONLY_KEY" not in kwargs
    assert env_during_call["AWS_SECRET_ACCESS_KEY"] is None
    assert env_during_call["ENV_ONLY_KEY"] is None
    assert dict(os.environ) == env_before
    # With injection disabled there can be no env writers, so the call must
    # bypass the rwlock entirely.
    mock_env_lock.assert_not_called()


def test_injection_enabled_still_injects_env_only_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Self-hosted posture: env-only keys are injected during the call, while
    mapped keys still travel as kwargs only."""
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    monkeypatch.delenv("ENV_ONLY_KEY", raising=False)

    llm = LitellmLLM(
        api_key=None,
        model_provider=LlmProviderNames.BEDROCK,
        model_name="anthropic.claude-3-sonnet-20240229-v1:0",
        max_input_tokens=200000,
        custom_config={
            "AWS_SECRET_ACCESS_KEY": "secret",
            "ENV_ONLY_KEY": "env-only-value",
        },
    )

    env_during_call: dict[str, str | None] = {}

    def fake_completion(**kwargs: Any) -> list[litellm.ModelResponse]:  # noqa: ARG001
        env_during_call["AWS_SECRET_ACCESS_KEY"] = os.environ.get(
            "AWS_SECRET_ACCESS_KEY"
        )
        env_during_call["ENV_ONLY_KEY"] = os.environ.get("ENV_ONLY_KEY")
        return _simple_stream_chunks("anthropic.claude-3-sonnet-20240229-v1:0")

    with (
        patch("litellm.completion", side_effect=fake_completion) as mock_completion,
        patch(
            "onyx.llm.multi_llm._env_injection_enabled",
            return_value=True,
        ),
    ):
        llm.invoke_raw([UserMessage(content="Hi")])

    kwargs = mock_completion.call_args.kwargs
    assert kwargs["aws_secret_access_key"] == "secret"
    assert env_during_call["ENV_ONLY_KEY"] == "env-only-value"
    # Mapped keys never take the env path regardless of the flag.
    assert env_during_call["AWS_SECRET_ACCESS_KEY"] is None
    # Cleaned up after the call.
    assert os.environ.get("ENV_ONLY_KEY") is None


def test_custom_config_bearer_token_clobbers_provider_api_key() -> None:
    llm = LitellmLLM(
        api_key="stored-key",
        model_provider=LlmProviderNames.BEDROCK,
        model_name="anthropic.claude-3-sonnet-20240229-v1:0",
        max_input_tokens=200000,
        custom_config={"AWS_BEARER_TOKEN_BEDROCK": "bearer-token"},
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = _simple_response(
            "anthropic.claude-3-sonnet-20240229-v1:0"
        )
        llm.invoke_raw([UserMessage(content="Hi")])

    assert mock_completion.call_args.kwargs["api_key"] == "bearer-token"


def test_generic_custom_provider_api_key_reaches_litellm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A custom provider keeping its key in custom_config (legacy env-var
    style) still authenticates via kwargs when injection is disabled."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    llm = LitellmLLM(
        api_key=None,
        model_provider="groq",
        model_name="llama-3.3-70b-versatile",
        max_input_tokens=8192,
        custom_config={"GROQ_API_KEY": "groq-key"},
    )

    env_during_call: dict[str, str | None] = {}

    def fake_completion(
        **kwargs: Any,
    ) -> litellm.ModelResponse | list[litellm.ModelResponse]:
        env_during_call["GROQ_API_KEY"] = os.environ.get("GROQ_API_KEY")
        return _simple_completion_result(kwargs, "llama-3.3-70b-versatile")

    with (
        patch("litellm.completion", side_effect=fake_completion) as mock_completion,
        patch(
            "onyx.llm.multi_llm._env_injection_enabled",
            return_value=False,
        ),
    ):
        llm.invoke_raw([UserMessage(content="Hi")])

    assert mock_completion.call_args.kwargs["api_key"] == "groq-key"
    assert env_during_call["GROQ_API_KEY"] is None


def test_ui_only_keys_never_injected_or_warned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """UI form-state keys are excluded from the env-only bucket: no injection
    when enabled, no drop warning when disabled."""
    monkeypatch.delenv("BEDROCK_AUTH_METHOD", raising=False)

    llm = LitellmLLM(
        api_key=None,
        model_provider=LlmProviderNames.BEDROCK,
        model_name="anthropic.claude-3-sonnet-20240229-v1:0",
        max_input_tokens=200000,
        custom_config={
            "BEDROCK_AUTH_METHOD": "long_term_api_key",
            "AWS_REGION_NAME": "us-east-1",
            "AWS_BEARER_TOKEN_BEDROCK": "bearer",
        },
    )
    assert llm._env_only_custom_config == {}

    env_during_call: dict[str, str | None] = {}

    def fake_completion(
        **kwargs: Any,
    ) -> litellm.ModelResponse | list[litellm.ModelResponse]:
        env_during_call["BEDROCK_AUTH_METHOD"] = os.environ.get("BEDROCK_AUTH_METHOD")
        return _simple_completion_result(
            kwargs, "anthropic.claude-3-sonnet-20240229-v1:0"
        )

    for injection_enabled in (True, False):
        with (
            patch("litellm.completion", side_effect=fake_completion),
            patch(
                "onyx.llm.multi_llm._env_injection_enabled",
                return_value=injection_enabled,
            ),
            patch("onyx.llm.multi_llm._warn_dropped_env_only_keys") as mock_warn,
        ):
            llm.invoke_raw([UserMessage(content="Hi")])
        assert env_during_call["BEDROCK_AUTH_METHOD"] is None
        mock_warn.assert_not_called()


def _invoke_stream_flag(
    llm: LitellmLLM,
    injection_enabled: bool,
    total_timeout_s: float = 60,
    tools: list[dict] | None = None,
) -> tuple[bool, ModelResponse]:
    """Run invoke() with litellm mocked and report the stream kwarg it sent."""
    model_name = llm.config.model_name

    def fake_completion(
        **kwargs: Any,
    ) -> litellm.ModelResponse | list[litellm.ModelResponse]:
        return _simple_completion_result(kwargs, model_name)

    with (
        patch("litellm.completion", side_effect=fake_completion) as mock_completion,
        patch(
            "onyx.llm.multi_llm._env_injection_enabled",
            return_value=injection_enabled,
        ) as mock_injection_setting,
    ):
        response = llm.invoke_raw(
            [UserMessage(content="Hi")],
            tools=tools,
            total_timeout_s=total_timeout_s,
        )

    # One snapshot drives both the stream choice and the env lock, so the two
    # cannot diverge if an admin flips the setting mid-call.
    assert mock_injection_setting.call_count == 1

    kwargs = mock_completion.call_args.kwargs
    if kwargs["stream"]:
        assert kwargs["stream_options"] == {"include_usage": True}
    else:
        assert "stream_options" not in kwargs
    return kwargs["stream"], response


def test_invoke_plain_request_by_default(default_multi_llm: LitellmLLM) -> None:
    """Cloud posture: invoke() sends one non-streamed request and takes the
    response as one body."""
    streamed, response = _invoke_stream_flag(default_multi_llm, injection_enabled=False)

    assert streamed is False
    assert response.choice.message.content == "Hi"
    assert response.choice.finish_reason == "stop"


def test_invoke_plain_request_even_for_a_long_timeout(
    default_multi_llm: LitellmLLM,
) -> None:
    """A long total timeout does not switch transports. Only env injection does."""
    streamed, response = _invoke_stream_flag(
        default_multi_llm, injection_enabled=False, total_timeout_s=600
    )

    assert streamed is False
    assert response.choice.message.content == "Hi"


def test_invoke_plain_request_when_injection_enabled_without_env_keys(
    default_multi_llm: LitellmLLM,
) -> None:
    """Permission to inject does not force ordinary calls to stream."""
    streamed, response = _invoke_stream_flag(default_multi_llm, injection_enabled=True)

    assert streamed is False
    assert response.choice.message.content == "Hi"


def test_invoke_plain_request_even_with_tools(
    default_multi_llm: LitellmLLM,
) -> None:
    """Tools do not force a transport. The responses bridge spreads one answer
    over several choices on a plain reply; from_litellm_model_response merges
    them."""
    streamed, _ = _invoke_stream_flag(
        default_multi_llm,
        injection_enabled=False,
        tools=[{"type": "function", "function": {"name": "search"}}],
    )

    assert streamed is False


def _openai_compatible_llm(
    model_name: str, deployment_name: str | None = None
) -> LitellmLLM:
    return LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.OPENAI,
        model_name=model_name,
        deployment_name=deployment_name,
        api_base="http://vllm.internal:8000/v1",
        max_input_tokens=32000,
    )


def _tool_cycle_prompt() -> list[ChatCompletionMessage]:
    return [
        UserMessage(content="What's the weather in Paris?"),
        AssistantMessage(
            content=None,
            tool_calls=[
                ToolCall(
                    type="function",
                    id="call_1",
                    function=RequestFunctionCall(name="get_weather", arguments="{}"),
                )
            ],
        ),
        ToolMessage(content="Sunny, 21C", tool_call_id="call_1"),
        UserMessage(content="Remember to cite your sources."),
    ]


def _completion_message_roles(llm: LitellmLLM) -> list[str]:
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.is_true_openai_model", return_value=False),
    ):
        mock_completion.return_value = []
        list(llm.stream_raw(_tool_cycle_prompt()))
        return [m["role"] for m in mock_completion.call_args.kwargs["messages"]]


@pytest.mark.parametrize(
    "model_name",
    ["mistralai/Mistral-Small-3.2-24B-Instruct", "Codestral-2501", "pixtral-large"],
)
def test_tool_user_bridge_for_mistral_family_behind_openai_compatible(
    model_name: str,
) -> None:
    """Mistral-family models served behind OpenAI-compatible endpoints (e.g.
    vLLM) reject user-after-tool ordering; the bridge must fire on the model
    name alone (#12503)."""
    roles = _completion_message_roles(_openai_compatible_llm(model_name))
    tool_idx = roles.index("tool")
    assert roles[tool_idx + 1 :] == ["assistant", "user"]


def test_tool_user_bridge_checks_model_name_despite_deployment_alias() -> None:
    """A non-Mistral deployment alias must not shadow a Mistral model name."""
    roles = _completion_message_roles(
        _openai_compatible_llm("mistral-small-2506", deployment_name="prod-chat")
    )
    tool_idx = roles.index("tool")
    assert roles[tool_idx + 1 :] == ["assistant", "user"]


def test_tool_user_bridge_not_inserted_for_other_models() -> None:
    roles = _completion_message_roles(_openai_compatible_llm("glm-4.7"))
    tool_idx = roles.index("tool")
    assert roles[tool_idx + 1 :] == ["user"]


_OPENAI_CALL_ID = "call_OJrFWAt12WXiZj4vIbUsxXrh"
_MISTRAL_CALL_ID = "D681PevKs"


def _mixed_provider_tool_prompt() -> list[ChatCompletionMessage]:
    """History from a chat that used GPT and Anthropic, then Mistral."""
    return [
        UserMessage(content="Find the docs."),
        AssistantMessage(
            content=None,
            tool_calls=[
                ToolCall(
                    id=call_id,
                    function=RequestFunctionCall(name="search", arguments="{}"),
                )
                for call_id in (_OPENAI_CALL_ID, "toolu_01A09q90qw90lq917835lq9")
            ],
        ),
        ToolMessage(content="doc 1", tool_call_id=_OPENAI_CALL_ID),
        ToolMessage(content="doc 2", tool_call_id="toolu_01A09q90qw90lq917835lq9"),
        AssistantMessage(
            content=None,
            tool_calls=[
                ToolCall(
                    id=_MISTRAL_CALL_ID,
                    function=RequestFunctionCall(name="search", arguments="{}"),
                )
            ],
        ),
        ToolMessage(content="doc 3", tool_call_id=_MISTRAL_CALL_ID),
    ]


def _sent_tool_call_ids(llm: LitellmLLM) -> tuple[list[str], list[str]]:
    """The assistant tool call IDs and tool result IDs sent to LiteLLM."""
    with (
        patch("litellm.completion") as mock_completion,
        patch("onyx.llm.multi_llm.is_true_openai_model", return_value=False),
        # Keeps the security-settings lookup (and its DB load) out of the test.
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False),
    ):
        mock_completion.return_value = []
        list(llm.stream_raw(_mixed_provider_tool_prompt()))
        messages = mock_completion.call_args.kwargs["messages"]
    call_ids = [
        call["id"]
        for message in messages
        if message["role"] == "assistant"
        for call in message.get("tool_calls") or []
    ]
    result_ids = [m["tool_call_id"] for m in messages if m["role"] == "tool"]
    return call_ids, result_ids


# Factories, not instances: building an LLM at collection time warms model
# map caches that other test modules rely on being cold.
@pytest.mark.parametrize(
    "make_llm",
    [
        lambda: _azure_llm("mistral-large-3", api_version="2025-03-01-preview"),
        lambda: _openai_compatible_llm("mistralai/Mistral-Small-3.2-24B-Instruct"),
    ],
    ids=["azure", "openai_compatible"],
)
def test_mistral_gets_valid_paired_tool_call_ids(
    make_llm: Callable[[], LitellmLLM],
) -> None:
    """Mistral accepts only 9-character alphanumeric tool call IDs, so IDs
    from other providers are mapped and stay paired with their results."""
    llm = make_llm()
    call_ids, result_ids = _sent_tool_call_ids(llm)

    assert all(re.fullmatch(r"[a-zA-Z0-9]{9}", call_id) for call_id in call_ids)
    assert len(set(call_ids)) == 3
    assert result_ids == call_ids
    assert call_ids[2] == _MISTRAL_CALL_ID
    # Same history, same IDs: the prompt prefix stays cacheable.
    assert _sent_tool_call_ids(llm) == (call_ids, result_ids)


def test_tool_call_ids_unchanged_for_other_models() -> None:
    call_ids, result_ids = _sent_tool_call_ids(_openai_compatible_llm("glm-4.7"))

    expected = [_OPENAI_CALL_ID, "toolu_01A09q90qw90lq917835lq9", _MISTRAL_CALL_ID]
    assert call_ids == expected
    assert result_ids == expected


class _PingStream:
    """A stream that emits an empty keepalive 'ping' forever, like a stalled LLM call."""

    def __iter__(self) -> "_PingStream":
        return self

    def __next__(self) -> object:
        time.sleep(0.005)  # a packet keeps arriving, resetting any per-read timeout
        return object()


def test_consume_stream_completes_within_budget() -> None:
    deadline = time.monotonic() + 5
    assert _consume_stream_until_deadline(iter([1, 2, 3]), deadline) == [1, 2, 3]


def test_consume_stream_ping_flood_trips_total_timeout() -> None:
    start = time.monotonic()

    with pytest.raises(LLMTimeoutError):
        _consume_stream_until_deadline(_PingStream(), time.monotonic() + 0.05)

    # unwound promptly via the raise, not blocked on the ping flood
    assert time.monotonic() - start < 2.0


def test_consume_stream_maps_a_mid_drain_rate_limit() -> None:
    """The request already succeeded, so _completion's mapper never sees this.
    litellm wraps the real cause in MidStreamFallbackError; unwrap and map it,
    or the same 429 looks different depending on the transport."""

    rate_limit = litellm.exceptions.RateLimitError(
        message="rate limited", model="gpt-4", llm_provider="openai"
    )

    def _rate_limited() -> Iterator[object]:
        yield object()
        raise litellm.exceptions.MidStreamFallbackError(
            message="rate limited",
            model="gpt-4",
            llm_provider="openai",
            original_exception=rate_limit,
        )

    with pytest.raises(LLMRateLimitError) as raised:
        _consume_stream_until_deadline(_rate_limited(), time.monotonic() + 5)

    assert raised.value.__cause__ is rate_limit


def test_consume_stream_keeps_the_real_cause_of_an_unmapped_error() -> None:
    """litellm puts only a message in the wrapper's args and leaves __cause__
    empty. Set __cause__, so chat's classifier sees the real 500, not the
    wrapper."""
    server_error = litellm.exceptions.InternalServerError(
        message="upstream exploded", model="gpt-4", llm_provider="openai"
    )

    def _failing() -> Iterator[object]:
        yield object()
        raise litellm.exceptions.MidStreamFallbackError(
            message="upstream exploded",
            model="gpt-4",
            llm_provider="openai",
            original_exception=server_error,
        )

    with pytest.raises(litellm.exceptions.MidStreamFallbackError) as raised:
        _consume_stream_until_deadline(_failing(), time.monotonic() + 5)

    assert raised.value.__cause__ is server_error


def _ladder_llm() -> LitellmLLM:
    # Sends thinking and temperature, so a 400 naming them walks the whole
    # retry ladder: as given, without reasoning keys, without both.
    return LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.LITELLM_PROXY,
        model_name="claude-haiku-4-5",
        max_input_tokens=100_000,
    )


def test_invoke_retries_share_one_total_timeout() -> None:
    """Each retry gets only the time left, not a fresh total_timeout_s."""
    sent_timeouts: list[float] = []

    def slow_rejection(**kwargs: Any) -> Any:
        sent_timeouts.append(kwargs["timeout"])
        time.sleep(0.2)
        raise litellm.exceptions.BadRequestError(
            "temperature is not supported", "claude-haiku-4-5", "litellm_proxy"
        )

    with (
        patch("litellm.completion", side_effect=slow_rejection),
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False),
        pytest.raises(litellm.exceptions.BadRequestError),
    ):
        _ladder_llm().invoke_raw([UserMessage(content="Hi")], total_timeout_s=30)

    assert len(sent_timeouts) == 3
    assert sent_timeouts[1] <= sent_timeouts[0] - 0.15
    assert sent_timeouts[2] <= sent_timeouts[1] - 0.15


def test_invoke_stops_retrying_when_the_total_timeout_is_spent() -> None:
    calls = 0

    def slow_rejection(**_kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        time.sleep(0.3)
        raise litellm.exceptions.BadRequestError(
            "temperature is not supported", "claude-haiku-4-5", "litellm_proxy"
        )

    with (
        patch("litellm.completion", side_effect=slow_rejection),
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False),
        pytest.raises(LLMTimeoutError),
    ):
        _ladder_llm().invoke_raw([UserMessage(content="Hi")], total_timeout_s=0.2)

    assert calls == 1


def test_consume_stream_leaves_an_unmapped_error_unchanged() -> None:
    """An error with no Onyx equivalent is re-raised as-is, and never becomes
    its own cause."""
    failure = ValueError("boom")

    def _failing() -> Iterator[object]:
        yield object()
        raise failure

    with pytest.raises(ValueError) as raised:
        _consume_stream_until_deadline(_failing(), time.monotonic() + 5)

    assert raised.value is failure
    assert raised.value.__cause__ is None


@pytest.mark.parametrize("total_timeout_s", [30, 2.5, 600])
def test_invoke_read_timeout_is_the_time_left(total_timeout_s: float) -> None:
    """A plain request has one read, so its timeout is the whole budget that is
    left when the request is sent."""
    llm = LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.LITELLM_PROXY,
        model_name="claude-haiku-4-5",
        max_input_tokens=get_max_input_tokens(
            model_provider=LlmProviderNames.LITELLM_PROXY,
            model_name="claude-haiku-4-5",
        ),
    )
    chunk = litellm.ModelResponse(
        id="chatcmpl-1",
        choices=[
            litellm.Choices(
                delta=_create_delta(role="assistant", content="hi"),
                finish_reason="stop",
                index=0,
            )
        ],
        model="claude-haiku-4-5",
    )

    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = litellm.stream_chunk_builder([chunk])
        llm.invoke_raw([UserMessage(content="Hi")], total_timeout_s=total_timeout_s)
        sent_timeout = mock_completion.call_args.kwargs["timeout"]
        assert total_timeout_s - 1 < sent_timeout <= total_timeout_s


def test_policy_extra_body_keeps_deployment_siblings_under_the_same_key() -> None:
    """The OpenRouter retention policy sets one key under `provider`. The
    deployment's other keys under `provider` must survive that merge."""
    llm = LitellmLLM(
        api_key="or-test-key",
        model_provider=LlmProviderNames.OPENROUTER,
        model_name="openai/gpt-5.6",
        max_input_tokens=128_000,
        model_kwargs={"extra_body": {"provider": {"data_collection": "deny"}}},
        extra_body={"provider": {"order": ["Azure"], "allow_fallbacks": False}},
    )

    assert isinstance(llm._model_kwargs["extra_body"], dict)
    assert llm._model_kwargs["extra_body"]["provider"] == {
        "order": ["Azure"],
        "allow_fallbacks": False,
        "data_collection": "deny",
    }


def test_track_llm_cost_prices_cache_creation_at_write_rate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = LitellmLLM(
        api_key="managed-key",
        model_provider=LlmProviderNames.ANTHROPIC,
        model_name="claude-sonnet-4-5",
        max_input_tokens=200000,
    )
    db_session = MagicMock()

    @contextmanager
    def _fake_session() -> Iterator[Any]:
        yield db_session

    monkeypatch.setattr(
        "onyx.server.usage_limits.is_usage_limits_enabled", lambda: True
    )
    monkeypatch.setattr(
        "onyx.server.usage_limits.is_onyx_managed_provider", lambda *_: True
    )
    monkeypatch.setattr(
        "onyx.server.usage_limits.get_session_with_current_tenant", _fake_session
    )
    monkeypatch.setattr(
        "onyx.llm.cost.cost_overrides.get_override",
        lambda _session, _model_configuration_id: None,
    )
    increment_usage = MagicMock()
    monkeypatch.setattr("onyx.db.usage.increment_usage", increment_usage)

    llm._track_llm_cost(
        Usage(
            prompt_tokens=3000,
            completion_tokens=0,
            total_tokens=3000,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=2000,
        )
    )

    assert increment_usage.call_args.args[2] == pytest.approx(1.05)


def test_track_llm_cost_prices_an_aliased_deployment_as_its_base_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = LitellmLLM(
        api_key="managed-key",
        model_provider=LlmProviderNames.ANTHROPIC,
        model_name="my-sonnet",
        base_model="claude-sonnet-4-5",
        max_input_tokens=200000,
    )
    db_session = MagicMock()

    @contextmanager
    def _fake_session() -> Iterator[Any]:
        yield db_session

    monkeypatch.setattr(
        "onyx.server.usage_limits.is_usage_limits_enabled", lambda: True
    )
    monkeypatch.setattr(
        "onyx.server.usage_limits.is_onyx_managed_provider", lambda *_: True
    )
    monkeypatch.setattr(
        "onyx.server.usage_limits.get_session_with_current_tenant", _fake_session
    )
    monkeypatch.setattr(
        "onyx.llm.cost.cost_overrides.get_override",
        lambda _session, _model_configuration_id: None,
    )
    increment_usage = MagicMock()
    monkeypatch.setattr("onyx.db.usage.increment_usage", increment_usage)

    llm._track_llm_cost(
        Usage(
            prompt_tokens=3000,
            completion_tokens=0,
            total_tokens=3000,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=2000,
        )
    )

    # The same price as claude-sonnet-4-5 itself (see the test above).
    assert increment_usage.call_args.args[2] == pytest.approx(1.05)


@pytest.mark.parametrize(("playground", "counted"), [(True, True), (False, False)])
def test_track_llm_cost_counts_onyx_vertex_on_the_playground_only(
    monkeypatch: pytest.MonkeyPatch, playground: bool, counted: bool
) -> None:
    """Vertex carries Onyx's service account in custom_config, not an API key.
    The playground counts its spend; cloud does not."""
    service_account = '{"client_email": "onyx@playground"}'
    llm = LitellmLLM(
        api_key=None,
        model_provider=LlmProviderNames.VERTEX_AI,
        model_name="gemini-2.5-pro",
        max_input_tokens=200000,
        custom_config={"vertex_credentials": service_account},
    )
    db_session = MagicMock()

    @contextmanager
    def _fake_session() -> Iterator[Any]:
        yield db_session

    monkeypatch.setattr(
        "onyx.server.usage_limits.is_usage_limits_enabled", lambda: True
    )
    monkeypatch.setattr("onyx.server.usage_limits.IS_PLAYGROUND", playground)
    monkeypatch.setattr(
        "onyx.server.usage_limits.VERTEXAI_DEFAULT_CREDENTIALS", service_account
    )
    monkeypatch.setattr(
        "onyx.server.usage_limits.get_session_with_current_tenant", _fake_session
    )
    monkeypatch.setattr(
        "onyx.llm.cost.cost_overrides.get_override",
        lambda _session, _model_configuration_id: None,
    )
    increment_usage = MagicMock()
    monkeypatch.setattr("onyx.db.usage.increment_usage", increment_usage)

    llm._track_llm_cost(
        Usage(
            prompt_tokens=100_000,
            completion_tokens=0,
            total_tokens=100_000,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        )
    )

    assert increment_usage.called is counted
    if counted:
        # gemini-2.5-pro input is $1.25 per million tokens up to 200k
        # (price_table/vertex_ai.json), so 100k tokens cost 12.5 cents.
        assert increment_usage.call_args.args[2] == pytest.approx(12.5)


def test_track_llm_cost_applies_override_for_its_model_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = LitellmLLM(
        api_key="managed-key",
        model_provider=LlmProviderNames.OPENAI,
        model_name="gpt-6-luna",
        max_input_tokens=128000,
        model_configuration_id=42,
    )

    @contextmanager
    def _fake_session() -> Iterator[Any]:
        yield MagicMock()

    monkeypatch.setattr(
        "onyx.server.usage_limits.is_usage_limits_enabled", lambda: True
    )
    monkeypatch.setattr(
        "onyx.server.usage_limits.is_onyx_managed_provider", lambda *_: True
    )
    monkeypatch.setattr(
        "onyx.server.usage_limits.get_session_with_current_tenant", _fake_session
    )
    looked_up: list[int] = []

    def _get_override(
        _session: Any, model_configuration_id: int
    ) -> CostOverrideRates | None:
        looked_up.append(model_configuration_id)
        return CostOverrideRates(
            input_cost_per_mtok=1.0,
            output_cost_per_mtok=2.0,
            cache_read_cost_per_mtok=None,
        )

    monkeypatch.setattr("onyx.llm.cost.cost_overrides.get_override", _get_override)
    increment_usage = MagicMock()
    monkeypatch.setattr("onyx.db.usage.increment_usage", increment_usage)

    llm._track_llm_cost(
        Usage(
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            total_tokens=2_000_000,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        )
    )

    assert looked_up == [42]
    assert increment_usage.call_args.args[2] == pytest.approx(300.0)


def _router_llm() -> LitellmLLM:
    return LitellmLLM(
        api_key="test_key",
        model_provider=LlmProviderNames.OPENROUTER,
        model_name="openrouter/auto",
        max_input_tokens=100000,
        is_router=True,
        model_configuration_id=7,
    )


@pytest.mark.parametrize(
    ("response_model", "expected"),
    [
        ("deepseek/deepseek-v4-flash", "deepseek/deepseek-v4-flash"),
        ("openrouter/deepseek/deepseek-v4-flash", "deepseek/deepseek-v4-flash"),
        ("openrouter/auto", None),
        (None, None),
    ],
)
def test_routed_model_strips_provider_prefix_and_ignores_router_name(
    response_model: str | None, expected: str | None
) -> None:
    assert _router_llm()._routed_model(response_model) == expected


def test_routed_model_ignored_for_non_router_models(
    default_multi_llm: LitellmLLM,
) -> None:
    assert default_multi_llm._routed_model("gpt-6-luna") is None


def test_track_llm_cost_prices_routed_model(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def _fake_session() -> Iterator[MagicMock]:
        yield MagicMock()

    monkeypatch.setattr(
        "onyx.server.usage_limits.is_usage_limits_enabled", lambda: True
    )
    monkeypatch.setattr(
        "onyx.server.usage_limits.is_onyx_managed_provider", lambda *_: True
    )
    monkeypatch.setattr(
        "onyx.server.usage_limits.get_session_with_current_tenant", _fake_session
    )
    priced: list[tuple[str, str | None, int | None]] = []

    def _compute(**kwargs: Any) -> tuple[float, float]:
        priced.append(
            (kwargs["model"], kwargs["served_model"], kwargs["model_configuration_id"])
        )
        return 1.0, 1.0

    monkeypatch.setattr("onyx.llm.cost.compute_cost_cents", _compute)
    monkeypatch.setattr("onyx.db.usage.increment_usage", MagicMock())
    usage = Usage(
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
    )

    llm = _router_llm()
    llm._track_llm_cost(usage, "deepseek/deepseek-v4-flash")
    llm._track_llm_cost(usage)

    assert priced == [
        ("openrouter/auto", "deepseek/deepseek-v4-flash", 7),
        # An unrouted call is priced by the configured model itself.
        ("openrouter/auto", "openrouter/auto", 7),
    ]


def test_invoke_raw_stream_reassembly_keeps_served_model() -> None:
    chunk = litellm.ModelResponseStream(
        id="gen-1",
        created=1762544600,
        model="openrouter/auto",
        choices=[
            StreamingChoices(
                index=0,
                delta=_create_delta(role="assistant", content="Hello"),
                finish_reason="stop",
            )
        ],
    )
    chunk.provider_specific_fields = {"routed_model": "deepseek/deepseek-v4-flash"}

    with (
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=True),
        patch("litellm.completion", return_value=[chunk]),
        trace("test"),
        generation_span(model="openrouter/auto") as span,
    ):
        llm = _router_llm()
        llm._env_only_custom_config = {"ONYX_TEST_ENV_TOKEN": "value"}
        result = llm.invoke_raw([UserMessage(content="Hi")])

    assert result.model == "deepseek/deepseek-v4-flash"
    assert span.span_data.routed_model == "deepseek/deepseek-v4-flash"


@pytest.mark.parametrize("injection_enabled", [False, True])
@pytest.mark.parametrize(
    ("custom_config", "has_env_keys"),
    [
        ({}, False),
        ({"OPENAI_API_KEY": "mapped-key"}, False),
        ({"ONYX_TEST_ENV_TOKEN": "value"}, True),
    ],
)
def test_invoke_transport_depends_on_actual_injection(
    injection_enabled: bool,
    custom_config: dict[str, str],
    has_env_keys: bool,
) -> None:
    llm = LitellmLLM(
        api_key="test-key",
        model_provider=LlmProviderNames.OPENAI,
        model_name="gpt-3.5-turbo",
        max_input_tokens=16000,
        custom_config=custom_config,
    )
    streamed, response = _invoke_stream_flag(llm, injection_enabled)
    assert streamed is (injection_enabled and has_env_keys)
    assert response.choice.message.content == "Hi"


@pytest.mark.parametrize("env_variables", [{}, {"ONYX_TEST_ENV_TOKEN": "waiting"}])
def test_env_lock_deadline_and_recovery(env_variables: dict[str, str]) -> None:
    from onyx.llm import multi_llm as module

    # An exclusive holder blocks both readers and writers.
    with module._env_rwlock.gen_wlock():
        with pytest.raises(LLMTimeoutError, match="environment lock"):
            with temporary_env_and_lock(
                env_variables, deadline=time.monotonic() + 0.02
            ):
                pytest.fail("A blocked request must not enter the environment scope")

    # Failed acquisition must leave the lock usable.
    with temporary_env_and_lock(env_variables, deadline=time.monotonic() + 1):
        pass


def test_invoke_timeout_accounts_for_lock_wait(default_multi_llm: LitellmLLM) -> None:
    from onyx.llm import multi_llm as module

    now = 100.0

    @contextmanager
    def delayed_lock(
        env_variables: dict[str, str], *, deadline: float | None = None
    ) -> Iterator[None]:
        nonlocal now
        assert env_variables == {}
        assert deadline == 110.0
        now += 4.0
        yield

    with (
        patch.object(module, "_env_injection_enabled", return_value=True),
        patch.object(module, "temporary_env_and_lock", side_effect=delayed_lock),
        patch.object(module.time, "monotonic", side_effect=lambda: now),
        patch(
            "litellm.completion", return_value=_simple_response("gpt-3.5-turbo")
        ) as completion,
    ):
        default_multi_llm.invoke_raw([UserMessage(content="Hi")], total_timeout_s=10)
    assert completion.call_args.kwargs["timeout"] == 6.0


def test_cancellable_provider_setup_restores_environment_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(_ENV_LOCK_TEST_KEY, "deployment-value")
    transport = LitellmLLM(
        model_provider=LlmProviderNames.OPENAI,
        model_name="gpt-6-luna",
        max_input_tokens=10000,
        api_key="test-key",
        custom_config={_ENV_LOCK_TEST_KEY: "request-value"},
    )

    def fail_provider_setup(**_kwargs: JsonValue) -> None:
        assert os.environ[_ENV_LOCK_TEST_KEY] == "request-value"
        raise ValueError("Provider setup failed")

    with (
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=True),
        patch("litellm.completion", side_effect=fail_provider_setup) as completion,
        cancellation_scope(CancellationSignal()),
        pytest.raises(ValueError, match="Provider setup failed"),
    ):
        transport.invoke_raw([UserMessage(content="Hi")])

    completion.assert_called_once()
    assert os.environ[_ENV_LOCK_TEST_KEY] == "deployment-value"


@pytest.mark.parametrize(
    ("provider", "model", "strict"),
    [
        (LlmProviderNames.OPENAI, "gpt-5", True),
        (LlmProviderNames.AZURE, "gpt-5", False),
        (LlmProviderNames.LITELLM_PROXY, "gpt-5", False),
        (LlmProviderNames.OPENAI, "ft:gpt-6-luna:example:test", False),
        (LlmProviderNames.OPENAI, "unknown-model", False),
        (LlmProviderNames.ANTHROPIC, "claude-sonnet-4-5", False),
        # An OpenAI-compatible server, such as vLLM, serving a non-OpenAI model.
        (LlmProviderNames.OPENAI, "meta-llama/Llama-3.1-8B-Instruct", False),
    ],
)
def test_invoke_sends_strict_tool_schemas_to_openai(
    provider: str, model: str, strict: bool
) -> None:
    search_tool = SearchTool.__new__(SearchTool)
    llm = get_llm(
        provider=provider,
        model=model,
        deployment_name=None,
        max_input_tokens=4096,
        api_key="test_key",
    )
    with patch("litellm.completion") as mock_completion:
        mock_completion.return_value = litellm.ModelResponse(
            choices=[litellm.Choices(message=litellm.Message(content="ok"))]
        )
        llm.invoke(
            GenerationRequest(
                messages=[AppUserMessage(content="Find the roadmap")],
                tools=[search_tool.tool_definition()],
            )
        )

    function = mock_completion.call_args.kwargs["tools"][0]["function"]
    assert function["name"] == search_tool.name
    assert function.get("strict", False) is strict
    assert function["parameters"] == search_tool.tool_definition().parameters
