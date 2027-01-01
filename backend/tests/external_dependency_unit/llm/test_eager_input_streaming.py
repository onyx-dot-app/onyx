"""Claude streams a long tool argument to Onyx while the model writes it."""

import time

import pytest

from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import (
    GenerationOptions,
    GenerationRequest,
    ReasoningEffort,
    ToolCallDeltaEvent,
    ToolCallEndEvent,
    ToolChoiceOptions,
    ToolDefinition,
    UserMessage,
)
from onyx.llm.multi_llm import LitellmLLM
from onyx.tracing.flows import LLMFlow
from tests.common.models import CI_ANTHROPIC_EAGER_STREAMING_MODEL
from tests.utils.secret_names import TestSecret


@pytest.mark.secrets(TestSecret.ANTHROPIC_API_KEY)
def test_claude_streams_a_tool_argument_while_it_writes_it(
    test_secrets: dict[TestSecret, str],
) -> None:
    llm = LitellmLLM(
        api_key=test_secrets[TestSecret.ANTHROPIC_API_KEY],
        model_provider="anthropic",
        model_name=CI_ANTHROPIC_EAGER_STREAMING_MODEL,
        max_input_tokens=200000,
    )
    draw_tool = ToolDefinition(
        name="draw_svg",
        description="Draws an SVG for the user.",
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "svg_code": {"type": "string"},
            },
            "required": ["title", "svg_code"],
        },
    )
    request = GenerationRequest(
        messages=[
            UserMessage(
                content=(
                    "Draw an SVG bar chart titled monthly_sales of 12 monthly "
                    "values, with one labeled <rect> and <text> per month. "
                    "Call draw_svg directly; do not answer in text."
                )
            ),
        ],
        tools=[draw_tool],
        options=GenerationOptions(
            tool_choice=ToolChoiceOptions.AUTO,
            reasoning_effort=ReasoningEffort.OFF,
            max_tokens=8000,
        ),
    )

    written = ""
    # When each delta of the code arrived. A buffered input arrives all at
    # once after the model wrote it, split into small deltas.
    code_arrivals: list[float] = []
    ends: list[ToolCallEndEvent] = []
    for event in llm.stream(request, GenerationContext(flow=LLMFlow.CHAT_RESPONSE)):
        if isinstance(event, ToolCallDeltaEvent):
            if '"svg_code"' in written:
                code_arrivals.append(time.monotonic())
            written += event.arguments_delta
        elif isinstance(event, ToolCallEndEvent):
            ends.append(event)

    [end] = ends
    assert end.tool_call.name == "draw_svg"
    assert end.tool_call.arguments_complete
    assert len(code_arrivals) > 3
    assert code_arrivals[-1] - code_arrivals[0] > 1.0
