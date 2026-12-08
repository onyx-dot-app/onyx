"""Live replay of Claude's signed thinking on Azure AI Foundry."""

from unittest.mock import patch

import pytest

from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import (
    GenerationOptions,
    GenerationRequest,
    Message,
    ReasoningEffort,
    TextContent,
    ThinkingBlock,
    ThinkingContent,
    ToolCall,
    ToolDefinition,
    ToolResultMessage,
    UserMessage,
)
from onyx.llm.multi_llm import LitellmLLM
from onyx.tracing.flows import LLMFlow
from tests.utils.secret_names import TestSecret


@pytest.mark.secrets(
    TestSecret.AZURE_AI_CLAUDE_API_KEY, TestSecret.AZURE_AI_CLAUDE_API_BASE
)
def test_azure_ai_claude_replays_signed_thinking_in_tool_loop(
    azure_ai_claude_llm: LitellmLLM,
) -> None:
    """Claude on Azure AI Foundry gets its signed thinking back on the turn
    after a tool call, and Foundry accepts it."""
    import litellm

    weather_tool = ToolDefinition(
        name="get_weather",
        description="Get the weather for a city",
        parameters={
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    )
    options = GenerationOptions(reasoning_effort=ReasoningEffort.HIGH, max_tokens=4000)
    context = GenerationContext(flow=LLMFlow.CHAT_RESPONSE)
    messages: list[Message] = [
        UserMessage(
            content=(
                "Think carefully: which European capital has the largest "
                "population within city limits? Reason it out step by step, "
                "then call get_weather for that city, then answer in one sentence."
            )
        )
    ]
    first = azure_ai_claude_llm.invoke(
        GenerationRequest(messages=messages, tools=[weather_tool], options=options),
        context,
    )
    signatures = [
        block.signature
        for part in first.content
        if isinstance(part, ThinkingContent)
        for block in part.blocks or []
        if isinstance(block, ThinkingBlock)
    ]
    assert any(signatures), first.content
    call = next(part for part in first.content if isinstance(part, ToolCall))
    messages += [
        first,
        ToolResultMessage(
            tool_call_id=call.id, tool_name=call.name, content="22C and sunny"
        ),
    ]

    with patch.object(
        litellm, "completion", side_effect=litellm.completion
    ) as completion:
        second = azure_ai_claude_llm.invoke(
            GenerationRequest(messages=messages, tools=[weather_tool], options=options),
            context,
        )

    sent_assistant = next(
        message
        for message in completion.call_args.kwargs["messages"]
        if message["role"] == "assistant"
    )
    assert [
        block["signature"] for block in sent_assistant["thinking_blocks"]
    ] == signatures
    assert any(isinstance(part, TextContent) for part in second.content), second
