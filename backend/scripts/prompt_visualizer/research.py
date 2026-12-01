"""Show the actual requests prepared by a Deep Research parent and its worker."""

from collections.abc import Mapping
from unittest.mock import Mock

from pydantic import BaseModel
from scripts.prompt_visualizer.preview import sample_exchange, sample_tools

from onyx.agents.models import AgentState, AgentStep, StepInput, StepResult
from onyx.agents.runtime import Run, _resolve_step_tools
from onyx.agents.tools import AgentTool
from onyx.chat.prompt_utils import build_language_section
from onyx.db.enums import SupportedLanguage
from onyx.deep_research.agent import (
    DEEP_RESEARCH_FORCE_REPORT_SECONDS,
    DeepResearchFeature,
)
from onyx.deep_research.models import ResearchMessageMetadata, ResearchPhase
from onyx.deep_research.research_agent import ResearchFeature
from onyx.deep_research.tool_definitions import (
    GENERATE_PLAN_TOOL_NAME,
    GENERATE_REPORT_TOOL_NAME,
    RESEARCH_AGENT_TOOL_NAME,
)
from onyx.llm.interfaces import LLM, LLMConfig
from onyx.llm.model_request import estimate_text_tokens
from onyx.llm.models import (
    AssistantMessage,
    GenerationOptions,
    Message,
    ReasoningEffort,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from onyx.llm.multi_llm import prepare_request_messages
from onyx.prompts.deep_research.research_agent import MAX_RESEARCH_CYCLES
from onyx.tools.tool_implementations.search.search_tool import SearchTool

RESEARCH_STAGES = (
    (
        "Clarification",
        "The parent can ask the user a question or call generate_plan.",
        {"Language": ("Match the question", "French")},
    ),
    (
        "Plan",
        "The parent writes a plan. No tools are offered for this request.",
        {
            "Planning route": (
                "Proceed to plan",
                "After user clarification",
                "Skip clarification",
            )
        },
    ),
    (
        "Delegate",
        "The parent assigns a research task to a worker or requests the final report.",
        {
            "Research sources": ("Web and workspace", "Web only", "Workspace only"),
            "Orchestration step": ("Assign first task", "After worker findings"),
        },
    ),
    (
        "Research worker",
        "The worker sees its assigned task and searches the available sources.",
        {"Worker step": ("Begin search", "After search", "Write findings")},
    ),
    (
        "Final report",
        "The parent writes the report using the plan and the findings returned by its worker.",
        {"Report trigger": ("Report requested", "Time limit")},
    ),
)

RESEARCH_SOURCES = (
    (DeepResearchFeature._next_phase, DeepResearchFeature._prepare_step),
    (DeepResearchFeature._next_phase, DeepResearchFeature._prepare_step),
    (DeepResearchFeature._prepare_step, DeepResearchFeature._research),
    (ResearchFeature.__init__, ResearchFeature._prepare_step),
    (DeepResearchFeature._next_phase, DeepResearchFeature._prepare_step),
)

QUESTION = "What should our release team check before expanding a canary rollout?"
TASK = "Find evidence for the health checks that should gate a canary rollout."
PLAN = "Review canary guidance, identify measurable health checks, and summarize the rollout gates."
FINDINGS = (
    "Compare the canary error rate with the baseline before expanding the rollout."
)


def research_preview(
    stage: int, choices: Mapping[str, str]
) -> tuple[list[BaseModel], list[AgentTool], LLMConfig, GenerationOptions]:
    config = LLMConfig(
        model_provider="openai",
        model_name="gpt-4.1",
        supports_images=True,
        max_input_tokens=128000,
        temperature=0,
    )
    llm = Mock(spec=LLM, config=config)
    sources = choices["Research sources"]
    tools = sample_tools(
        {
            "Tools": "Internal search" if sources == "Workspace only" else "Web search",
            "Preferred tool": "None",
            "Skills": "None",
            "Firecracker VMs": "Off",
        },
        config.tool_family,
        [SearchTool] if sources == "Web and workspace" else [],
        llm,
    )
    language = build_language_section(
        SupportedLanguage.FR if choices["Language"] == "French" else None
    )
    worker = stage == 3
    prior: list[Message] = []
    inputs: list[Message] = [UserMessage(content=TASK if worker else QUESTION)]
    outputs: list[Message] = []
    previous: StepResult | None = None
    index = 0

    def record(
        phase: ResearchPhase, response: AssistantMessage, *results: ToolResultMessage
    ) -> None:
        nonlocal previous, index
        response.metadata = ResearchMessageMetadata(phase=phase, is_intermediate=worker)
        previous = StepResult(
            step=AgentStep(index=index, limit=limit),
            message=response,
            tool_results=list(results),
            options=GenerationOptions(),
        )
        agent._after_step(previous)
        outputs.extend([response, *results])
        index += 1

    def record_call(phase: ResearchPhase, call: ToolCall, answer: str) -> None:
        record(
            phase,
            AssistantMessage(content=[call]),
            ToolResultMessage(
                tool_call_id=call.id, tool_name=call.name, content=answer
            ),
        )

    agent: DeepResearchFeature | ResearchFeature
    if worker:
        agent = ResearchFeature(
            tools, llm, estimate_text_tokens, None, language, ReasoningEffort.LOW
        )
        limit = MAX_RESEARCH_CYCLES + 1
        if choices["Worker step"] != "Begin search":
            search = sample_exchange(
                "Internal search" if sources == "Workspace only" else "Web search"
            )
            record(ResearchPhase.RESEARCH, search.assistant, *search.results)
        if choices["Worker step"] == "Write findings":
            record_call(
                ResearchPhase.RESEARCH,
                ToolCall(
                    id="worker_report", name=GENERATE_REPORT_TOOL_NAME, arguments={}
                ),
                "Ready to produce the research report.",
            )
    else:
        route = choices["Planning route"]
        skip = stage > 0 and route != "Proceed to plan"
        if skip and route == "After user clarification":
            prior = [
                *inputs,
                AssistantMessage(
                    content=[TextContent(text="Which service should the checks cover?")]
                ),
            ]
            inputs = [UserMessage(content="Focus on the customer-facing API.")]
        agent = DeepResearchFeature(
            tools,
            llm,
            estimate_text_tokens,
            None,
            language,
            ReasoningEffort.AUTO,
            None,
            skip_clarification=skip,
        )
        limit = agent.max_steps
        if stage >= 1 and not skip:
            record_call(
                ResearchPhase.CLARIFICATION,
                ToolCall(id="proceed", name=GENERATE_PLAN_TOOL_NAME, arguments={}),
                "Proceed to planning.",
            )
        if stage >= 2:
            record(
                ResearchPhase.PLANNING,
                AssistantMessage(content=[TextContent(text=PLAN)]),
            )
        if stage == 4 or (
            stage == 2 and choices["Orchestration step"] == "After worker findings"
        ):
            record_call(
                ResearchPhase.RESEARCH,
                ToolCall(
                    id="delegate",
                    name=RESEARCH_AGENT_TOOL_NAME,
                    arguments={"task": TASK},
                ),
                FINDINGS,
            )
        if stage == 4:
            if choices["Report trigger"] == "Report requested":
                record_call(
                    ResearchPhase.RESEARCH,
                    ToolCall(id="report", name=GENERATE_REPORT_TOOL_NAME, arguments={}),
                    "Ready to produce the final report.",
                )
            else:
                agent.started -= DEEP_RESEARCH_FORCE_REPORT_SECONDS + 1

    prepared = agent._prepare_step(
        StepInput(
            history=prior,
            input_messages=inputs,
            messages=outputs,
            previous=previous,
            step=AgentStep(index=index, limit=limit),
        )
    )
    # Bind the same phase table and tool order that Agent.start gives an executing run.
    runtime = agent.agent(AgentState(messages=prior))
    run = Mock(
        spec=Run,
        config=Mock(tools=agent.bind().tools, tool_phases=runtime._tool_phases),
    )
    offered, prepared = _resolve_step_tools(run, prepared)
    request = prepared.generation_request(
        [*prior, *inputs, *outputs], tools=[tool.definition for tool in offered]
    )
    messages, _ = prepare_request_messages(request, config)
    return list(messages), list(offered), config, request.options
