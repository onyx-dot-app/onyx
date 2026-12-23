"""Run the SDK through real LiteLLM requests to the deterministic HTTP provider."""

from collections.abc import Generator
from unittest.mock import patch
from uuid import uuid4

import pytest

from onyx.agents.compaction import context_budget
from onyx.agents.models import AgentState
from onyx.agents.runtime import Agent, RunFailed
from onyx.agents.tools import AgentTool
from onyx.llm.constants import LlmProviderNames
from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import (
    AssistantMessage,
    GenerationOptions,
    Message,
    ReasoningEffort,
    TextContent,
    ToolDefinition,
    ToolResult,
    UserMessage,
)
from onyx.llm.multi_llm import LitellmLLM
from onyx.prompts.compression_prompts import AGENT_COMPACTION_BATCH_PROMPT
from onyx.tracing.flows import LLMFlow
from tests.integration.common_utils.managers.mock_llm import (
    MOCK_LLM_API_KEY,
    MOCK_LLM_MODEL_NAME,
    MockLLMScript,
)
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    Script,
    ToolCall,
)
from tests.integration.mock_services.mock_llm_server.server import run_in_thread


@pytest.fixture
def script() -> Generator[MockLLMScript, None, None]:
    with (
        run_in_thread() as url,
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False),
    ):
        handle = MockLLMScript(url, uuid4().hex, Script(default_reply=None))
        try:
            yield handle
        finally:
            handle.close()


def model(script: MockLLMScript, input_limit: int = 20000) -> LitellmLLM:
    return LitellmLLM(
        api_key=MOCK_LLM_API_KEY,
        model_provider=LlmProviderNames.OPENAI_COMPATIBLE,
        model_name=MOCK_LLM_MODEL_NAME,
        max_input_tokens=input_limit,
        api_base=script.api_base,
    )


def test_tool_result_reaches_next_provider_request(script: MockLLMScript) -> None:
    script.conversation(
        "lookup",
        Reply(tool_calls=[ToolCall(id="lookup-1", name="lookup", arguments={})]),
        Reply(
            text="The answer is 42.",
            conditions=RequestConditions(has_results_for=["lookup-1"]),
        ),
    )
    agent = Agent(
        model(script),
        tools=[
            AgentTool(
                definition=ToolDefinition(
                    name="lookup",
                    description="Read the answer",
                    parameters={"type": "object", "properties": {}},
                ),
                execute=lambda _invocation: ToolResult(content="42"),
            )
        ],
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
    )
    run = agent.start(
        max_steps=3,
        messages=[UserMessage(content="Look up the answer")],
        background=False,
    )
    assert run.result().output.text == "The answer is 42."
    assert script.requests[-1].tool_result("lookup-1") == "42"
    script.verify()


def test_compaction_summary_is_used_without_replacing_recorded_history(
    script: MockLLMScript,
) -> None:
    llm = model(script, input_limit=3000)
    # The history is not marked cacheable, so the summary uses transcript
    # batches with their own system prompt.
    script.conversation(
        "summaries",
        *[
            Reply(
                text="Earlier messages establish that the answer is 42.", required=False
            )
            for _ in range(8)
        ],
        conditions=RequestConditions(
            has_tools=False,
            prompt_contains=[
                AGENT_COMPACTION_BATCH_PROMPT.format(
                    summary_tokens=context_budget(llm).summary
                )
            ],
        ),
    )
    script.conversation(
        "answer",
        Reply(text="42"),
        conditions=RequestConditions(
            has_tools=False, prompt_contains=["What is the answer now?"]
        ),
    )
    history: list[Message] = []
    for index in range(5):
        history.extend(
            [
                UserMessage(id=f"question-{index}", content="Archived context " * 120),
                AssistantMessage(
                    id=f"answer-{index}",
                    content=[TextContent(text="The answer is 42. " * 100)],
                ),
            ]
        )
    agent = Agent(
        llm,
        state=AgentState(messages=history),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
    )
    run = agent.start(
        max_steps=1,
        messages=[UserMessage(content="What is the answer now?")],
        background=False,
    )
    assert run.result().output.text == "42"
    assert agent.state.checkpoint is not None
    assert agent.state.messages[: len(history)] == history
    assert script.requests_in("summaries")
    assert "Earlier messages establish" in script.requests_in("answer")[0].prompt_text
    script.verify()


def test_provider_failure_retains_completed_tool_output(script: MockLLMScript) -> None:
    script.conversation(
        "lookup",
        Reply(tool_calls=[ToolCall(id="lookup-1", name="lookup", arguments={})]),
    )
    agent = Agent(
        model(script),
        tools=[
            AgentTool(
                definition=ToolDefinition(
                    name="lookup",
                    description="Read the answer",
                    parameters={"type": "object", "properties": {}},
                ),
                execute=lambda _invocation: ToolResult(content="accepted output"),
            )
        ],
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
    )
    run = agent.start(
        max_steps=3,
        messages=[UserMessage(content="Look up the answer")],
        background=False,
    )
    with pytest.raises(RunFailed):
        run.result()
    snapshot = run.snapshot()
    result = snapshot.steps[0].tools["lookup-1"].result
    assert result is not None
    assert result.text == "accepted output"
    assert snapshot.failure is not None


def test_reused_agent_keeps_http_history_with_a_fresh_budget(
    script: MockLLMScript,
) -> None:
    script.conversation(
        "reuse",
        Reply(text="cedar"),
        Reply(
            text="cedar",
            conditions=RequestConditions(
                prompt_contains=[
                    "Remember that the project code is cedar",
                    "What project code did I give you?",
                ]
            ),
        ),
        conditions=RequestConditions(has_tools=False),
    )
    agent = Agent(
        model(script),
        options=GenerationOptions(
            reasoning_effort=ReasoningEffort.LOW, max_tokens=1024
        ),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
    )
    runs = [
        agent.start(max_steps=1, messages=[UserMessage(content=text)], background=False)
        for text in (
            "Remember that the project code is cedar. Reply only with the project code.",
            "What project code did I give you? Reply only with that code.",
        )
    ]

    first, following = (run.result() for run in runs)
    assert first.steps == following.steps == 1
    assert first.output.text == following.output.text == "cedar"
    assert runs[1].previous_run_id == runs[0].id
    assert len(script.requests) == 2
    script.verify()
