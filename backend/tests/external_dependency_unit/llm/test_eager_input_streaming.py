"""Claude streams a visual's code to Onyx while the model writes it."""

import time

import pytest

from onyx.llm.interfaces import GenerationContext
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import (
    GenerationOptions,
    GenerationRequest,
    ReasoningEffort,
    ToolCallDeltaEvent,
    ToolCallEndEvent,
    ToolChoiceOptions,
    UserMessage,
)
from onyx.llm.multi_llm import LitellmLLM
from onyx.tools.tool_implementations.widgets.shapes import WIDGET_SHAPES
from onyx.tools.tool_implementations.widgets.widget_tools import ShowWidgetTool
from onyx.tracing.flows import LLMFlow
from tests.common.models import CI_ANTHROPIC_EAGER_STREAMING_MODEL
from tests.utils.secret_names import TestSecret


@pytest.mark.secrets(TestSecret.ANTHROPIC_API_KEY)
def test_claude_streams_the_code_of_a_visual_while_it_writes_it(
    test_secrets: dict[TestSecret, str],
) -> None:
    llm = LitellmLLM(
        api_key=test_secrets[TestSecret.ANTHROPIC_API_KEY],
        model_provider="anthropic",
        model_name=CI_ANTHROPIC_EAGER_STREAMING_MODEL,
        max_input_tokens=200000,
    )
    tool = ShowWidgetTool(WIDGET_SHAPES[ToolFamily.CLAUDE]).tool_definition()
    request = GenerationRequest(
        messages=[
            UserMessage(
                content=(
                    "You have already read the visuals guide. Use the show_widget "
                    "tool now: draw an SVG bar chart titled "
                    "monthly_sales of 12 monthly values, with one labeled <rect> "
                    "and <text> per month. Do not answer in text."
                )
            )
        ],
        tools=[tool],
        options=GenerationOptions(
            tool_choice=ToolChoiceOptions.REQUIRED,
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
            if '"widget_code"' in written:
                code_arrivals.append(time.monotonic())
            written += event.arguments_delta
        elif isinstance(event, ToolCallEndEvent):
            ends.append(event)

    [end] = ends
    assert end.tool_call.name == "show_widget"
    assert end.tool_call.arguments_complete
    assert len(code_arrivals) > 3
    assert code_arrivals[-1] - code_arrivals[0] > 1.0
