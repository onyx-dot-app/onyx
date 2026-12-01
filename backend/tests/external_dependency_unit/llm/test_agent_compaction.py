"""Real summaries retain task constraints and source citations."""

import math
from uuid import uuid4

import pytest

from onyx.agents.compaction import context_budget, request_tokens
from onyx.agents.models import AgentState, PreparedStep, RunHooks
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
from onyx.prompts.compression_prompts import (
    AGENT_COMPACTION_BATCH_PROMPT,
    AGENT_COMPACTION_PROMPT,
)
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
    model = SummaryRecordingLLM(
        api_key=test_secrets[TestSecret.OPENAI_API_KEY],
        model_provider="openai",
        model_name=CI_OPENAI_MODEL,
        max_input_tokens=6000,
    )
    model.summaries = []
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
    # The history is outside the cacheable prefix, so this summary uses the
    # transcript batches.
    batch_prompt = AGENT_COMPACTION_BATCH_PROMPT.format(
        summary_tokens=context_budget(model).summary
    )
    assert model.summaries
    assert all(
        not request.tools and request.system_prompt == batch_prompt
        for request, _ in model.summaries
    )
    assert "731" in result.output.text
    assert "[1]" in result.output.text
    assert agent.state.messages[: len(history)] == history


@pytest.mark.secrets(TestSecret.ANTHROPIC_API_KEY)
@pytest.mark.parametrize(
    ("mid_loop", "reminder"),
    [(False, False), (True, False), (True, True)],
    ids=["after-answer", "mid-tool-loop", "mid-tool-loop-with-reminder"],
)
def test_compaction_reads_the_prompt_cache_of_the_step_request(
    test_secrets: dict[TestSecret, str], mid_loop: bool, reminder: bool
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

    evidence = "\n".join(
        f"Archive record {index}: shipment {index * 7919 + 12345} left the north warehouse on schedule."
        for index in range(1000)
    )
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
        execute=lambda _: ToolResult(content=evidence),
    )
    system_prompt = "You answer from the shipment archive search results."
    # Thinking stays on, as in a chat step.
    options = GenerationOptions(reasoning_effort=ReasoningEffort.LOW)
    # Chat steps end with a reminder in the uncached tail.
    prepared = PreparedStep(
        system_prompt=system_prompt,
        options=options,
        assemble_messages=(
            lambda messages: [
                *messages,
                UserMessage(content="Prefer the search tool for archive questions."),
            ]
        )
        if reminder
        else None,
    )

    def agent(model: SummaryRecordingLLM, messages: list[Message]) -> Agent:
        return Agent(
            model,
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            system_prompt=system_prompt,
            tools=[search],
            options=options,
            feature=RunHooks(prepare_step=lambda _: prepared),
            state=AgentState(messages=[message.model_copy() for message in messages]),
        )

    # A unique prefix keeps earlier runs' cache entries out of the measurement.
    question = UserMessage(
        id="question",
        content=f"Session {uuid4().hex}. Search the archive for Harbor shipments, then say which shipment record 137 lists.",
        cacheable=True,
    )
    history: list[Message]
    if mid_loop:
        # A real step leaves signed thinking, the tool call and its result.
        loop = agent(claude(200_000), [question])
        run_agent(loop, max_steps=1)
        history = [
            message.model_copy(update={"cacheable": True})
            for message in loop.state.messages
        ]
        call = history[-2]
        assert isinstance(history[-1], ToolResultMessage)
        assert isinstance(call, AssistantMessage) and call.thinking_blocks
    else:
        history = [
            question,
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

    # The step request writes the cache, as an earlier step of the turn does.
    run_agent(agent(claude(200_000), history), max_steps=1)

    # A window where the same request crosses the compaction trigger but still
    # holds the summary instruction and output.
    step_tokens = request_tokens(
        prepared.generation_request(history, tools=[search.definition])
    )
    small = claude(
        math.ceil(step_tokens / 0.86 / (1 - GEN_AI_INPUT_TOKEN_SAFETY_MARGIN))
    )
    budget = context_budget(small)
    assert budget.trigger < step_tokens
    assert step_tokens + 300 + budget.summary <= budget.input_limit

    compacting = agent(small, history)
    run_agent(compacting, max_steps=1)

    checkpoint = compacting.state.checkpoint
    assert checkpoint is not None and checkpoint.summary
    request, response = small.summaries[0]
    assert response.usage is not None
    print("Compaction usage:", response.usage.model_dump())
    if mid_loop and not reminder:
        # A user message after the loop's thinking makes budget-thinking Claude
        # drop it, which misses the cache from there, so the summary uses
        # transcript batches.
        assert not request.tools
        assert request.system_prompt == AGENT_COMPACTION_BATCH_PROMPT.format(
            summary_tokens=budget.summary
        )
        return
    # The cached-prefix reply is the checkpoint.
    assert len(small.summaries) == 1
    assert checkpoint.summary == response.text.strip()
    assert request.tools == [search.definition]
    assert request.messages[-1].text == AGENT_COMPACTION_PROMPT.format(
        summary_tokens=budget.summary
    )
    # prompt_tokens includes the cached tokens that were read.
    assert response.usage.cache_read_input_tokens >= 0.8 * response.usage.prompt_tokens
