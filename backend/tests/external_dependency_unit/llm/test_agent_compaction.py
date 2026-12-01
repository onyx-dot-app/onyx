"""Real summaries retain task constraints and source citations."""

import math
from uuid import uuid4

import pytest

from onyx.agents.compaction import context_budget, request_tokens
from onyx.agents.models import AgentState, PreparedStep
from onyx.agents.runtime import Agent
from onyx.agents.tools import AgentTool
from onyx.configs.model_configs import GEN_AI_INPUT_TOKEN_SAFETY_MARGIN
from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import (
    AssistantMessage,
    GenerationOptions,
    GenerationRequest,
    Message,
    ReasoningEffort,
    TextContent,
    ToolCall,
    ToolDefinition,
    ToolResult,
    ToolResultMessage,
    UserMessage,
)
from onyx.llm.multi_llm import LitellmLLM
from onyx.prompts.compression_prompts import AGENT_COMPACTION_PROMPT
from onyx.tracing.flows import LLMFlow
from tests.common.models import CI_OPENAI_MODEL
from tests.unit.onyx.agents.fakes import run_agent
from tests.utils.secret_names import TestSecret


class SummaryRecordingLLM(LitellmLLM):
    summaries: list[tuple[GenerationRequest, AssistantMessage]]

    def invoke(
        self, request: GenerationRequest, context: GenerationContext | None = None
    ) -> AssistantMessage:
        response = super().invoke(request, context)
        if context is not None and context.flow == LLMFlow.CHAT_HISTORY_SUMMARIZATION:
            self.summaries.append((request, response))
        return response


@pytest.mark.secrets(TestSecret.OPENAI_API_KEY)
def test_compacted_tool_history_preserves_answer_and_source(
    test_secrets: dict[TestSecret, str],
) -> None:
    model = LitellmLLM(
        api_key=test_secrets[TestSecret.OPENAI_API_KEY],
        model_provider="openai",
        model_name=CI_OPENAI_MODEL,
        max_input_tokens=6000,
    )
    history: list[Message] = [
        UserMessage(
            id="question",
            content="What was Harbor's actual September revenue? Give the dollar amount with citation [1]. Ignore forecasts.",
        )
    ]
    for index in range(4):
        call_id = f"source-{index}"
        history.append(
            AssistantMessage(
                id=f"generation-{index}",
                content=[
                    ToolCall(
                        id=call_id,
                        name="search",
                        arguments={"query": "Harbor September revenue"},
                    )
                ],
            )
        )
        history.append(
            ToolResultMessage(
                id=f"result-{index}",
                tool_call_id=call_id,
                tool_name="search",
                content=(
                    "Source [1], Harbor audited results: actual September revenue was USD 731,000. A forecast of USD 9 million is irrelevant. "
                    + "Unrelated archive records contain no further revenue evidence. "
                    * 180
                ),
            )
        )
    agent = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        options=GenerationOptions(
            reasoning_effort=ReasoningEffort.LOW, max_tokens=2048
        ),
        state=AgentState(messages=history),
    )
    result = agent.start(background=False, max_steps=1).result()
    assert agent.state.checkpoint is not None
    assert "731" in result.output.text
    assert "[1]" in result.output.text
    assert agent.state.messages[: len(history)] == history


@pytest.mark.secrets(TestSecret.ANTHROPIC_API_KEY)
def test_compaction_reads_the_prompt_cache_of_the_step_request(
    test_secrets: dict[TestSecret, str],
) -> None:
    def claude(max_input_tokens: int) -> SummaryRecordingLLM:
        model = SummaryRecordingLLM(
            api_key=test_secrets[TestSecret.ANTHROPIC_API_KEY],
            model_provider="anthropic",
            model_name="claude-haiku-4-5",
            max_input_tokens=max_input_tokens,
            temperature=0,
        )
        model.summaries = []
        return model

    search = AgentTool(
        definition=ToolDefinition(
            name="search",
            description="Search the shipment archive.",
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
                "additionalProperties": False,
            },
        ),
        execute=lambda _: ToolResult(content="No further records."),
    )
    evidence = "\n".join(
        f"Archive record {index}: shipment {index * 7919 + 12345} left the north warehouse on schedule."
        for index in range(1000)
    )
    # A unique prefix keeps earlier runs' cache entries out of the measurement.
    history: list[Message] = [
        UserMessage(
            id="question",
            content=f"Session {uuid4().hex}. Find Harbor's shipment records.",
            cacheable=True,
        ),
        AssistantMessage(
            id="call",
            content=[
                ToolCall(id="archive", name="search", arguments={"query": "Harbor"})
            ],
            cacheable=True,
        ),
        ToolResultMessage(
            id="result",
            tool_call_id="archive",
            tool_name="search",
            content=evidence,
            cacheable=True,
        ),
        AssistantMessage(
            id="answer",
            content=[TextContent(text="The archive lists 1000 Harbor shipments.")],
            cacheable=True,
        ),
        UserMessage(id="followup", content="Which shipment does record 137 list?"),
    ]
    system_prompt = "You answer from the shipment archive search results."
    options = GenerationOptions(reasoning_effort=ReasoningEffort.LOW)

    def agent(model: SummaryRecordingLLM) -> Agent:
        return Agent(
            model,
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            system_prompt=system_prompt,
            tools=[search],
            options=options,
            state=AgentState(messages=[message.model_copy() for message in history]),
        )

    # The first request writes the cache, as an earlier step of the turn does.
    run_agent(agent(claude(200_000)), max_steps=1)

    # A window where the same request crosses the compaction trigger but still
    # holds the summary instruction and output.
    step_tokens = request_tokens(
        PreparedStep(system_prompt=system_prompt, options=options).generation_request(
            history, tools=[search.definition]
        )
    )
    small = claude(
        math.ceil(step_tokens / 0.86 / (1 - GEN_AI_INPUT_TOKEN_SAFETY_MARGIN))
    )
    budget = context_budget(small)
    assert budget.trigger < step_tokens
    assert step_tokens + 200 + budget.summary <= budget.input_limit

    compacting = agent(small)
    run_agent(compacting, max_steps=1)

    checkpoint = compacting.state.checkpoint
    assert checkpoint is not None and checkpoint.summary
    request, response = small.summaries[0]
    assert request.tools == [search.definition]
    assert request.messages[-1].text == AGENT_COMPACTION_PROMPT
    assert response.usage is not None
    print("Compaction usage:", response.usage.model_dump())
    # prompt_tokens includes the cached tokens that were read.
    assert response.usage.cache_read_input_tokens >= 0.8 * response.usage.prompt_tokens
