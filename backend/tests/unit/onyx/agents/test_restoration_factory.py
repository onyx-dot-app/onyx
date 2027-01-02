"""Rebuild feature configuration and resources without replacing saved conversation state."""

from collections.abc import Callable
from functools import partial
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.agent_coordination import MAX_CHILD_DEPTH
from onyx.agents.models import (
    AgentState,
    AgentStep,
    ExecutionCheckpoint,
    RunFailureKind,
    RunProgress,
    RunState,
    RunStatus,
    StepInput,
    ToolCallContext,
)
from onyx.agents.runtime import Agent
from onyx.agents.tool_execution import STOPPED_CALL_MESSAGE
from onyx.agents.tools import (
    HumanToolAnswer,
    InputDecision,
    InputMode,
    PendingToolInput,
    ToolInvocation,
)
from onyx.chat.agent import ChatFeature
from onyx.chat.checkpoint import CheckpointVersionError
from onyx.chat.models import DelegatedChild, PersonaPromptConfig
from onyx.chat.prompt_utils import callable_tools
from onyx.chat.restoration import restore_chat_agent
from onyx.chat.run_store import RESUME_UPDATED_MESSAGE, resume_failure
from onyx.context.models import UserInfo, UserMemoryContext
from onyx.db.models import User
from onyx.file_store.models import ExtractedContextFiles
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.interfaces import LLM
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.model_response import Delta
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    ReasoningEffort,
    TextContent,
    ToolCall,
    ToolChoiceOptions,
    ToolResult,
    ToolResultMessage,
    UserMessage,
)
from onyx.skills.models import AgentDefinition, ChatSkill
from onyx.skills.naming import DELEGATED_AGENT_PREFIX
from onyx.tools.constants import EXECUTE_CODE_TOOL_NAME, WAIT_TOOL_NAME
from onyx.tools.interface import Tool
from onyx.tools.models import CapabilityEntry, CodeModeExposure, ToolContext
from onyx.tools.tool_implementations.code_mode.shapes import CODE_MODE_SHAPES
from onyx.tools.tool_implementations.question.question_tool import QuestionTool
from onyx.tools.tool_implementations.question.shapes import (
    QUESTION_SHAPES,
    QuestionShape,
)
from onyx.tools.tool_implementations.scheduled_tasks.scheduled_task_tools import (
    scheduled_task_tools,
)
from onyx.tools.tool_implementations.scheduled_tasks.shapes import SCHEDULE_TOOL_NAMES
from onyx.tools.tool_implementations.skills.skill_tools import (
    SKILL_READ_SHAPES,
    SkillsListTool,
    SkillsReadTool,
)
from onyx.tools.tool_implementations.subagents.subagent_tools import AgentType
from tests.unit.onyx.agents.fakes import (
    EchoTool,
    FakeModelClient,
    ScriptedLLM,
    run_agent,
)
from tests.unit.onyx.tools.code_mode.fakes import FakeTool


def feature(llm: LLM, context: AgentState) -> tuple[ChatFeature, Agent]:
    chat = ChatFeature(
        messages=context.messages,
        tools=[EchoTool()],
        preferred_tool=CapabilityEntry(tool_id=1),
        custom_agent_prompt="Hello {{user.name}}",
        additional_context="Use the current request context.",
        base_system_prompt="Base instructions",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=PersonaPromptConfig(
            system_prompt="Help {{user.name}}",
            task_prompt="Task instructions",
            datetime_aware=False,
            replace_base_system_prompt=True,
        ),
        user_memory_context=UserMemoryContext(
            user_info=UserInfo(
                placeholder_values={
                    "name": "{{user.role}}",
                    "role": "Engineer",
                }
            ),
        ),
        llm=llm,
        reasoning_effort=ReasoningEffort.LOW,
        include_citations=False,
        inject_memories_in_prompt=False,
        reminders_enabled=False,
    )
    chat.has_called_search_tool = True
    return chat, chat.agent(context, agent_id="retained-agent")


def test_factory_rebuilds_feature_and_preserves_saved_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = FakeModelClient(
        lambda _request, _signal: AssistantMessage(content=[TextContent(text="done")])
    )
    context = AgentState(messages=[UserMessage(content="Retained conversation")])
    original, original_agent = feature(llm, context)
    context = original_agent.state
    state = original.capture_state()
    checkpoint = ExecutionCheckpoint(
        agent_state=context,
        run_state=RunState(
            run_id="suspended-run",
            agent_id=original_agent.id,
            status=RunStatus.SUSPENDED,
            steps=[],
            progress=RunProgress(
                step_limit=3,
                feature_state=state.model_dump(mode="json"),
            ),
        ),
    )
    checkpoint = ExecutionCheckpoint.model_validate_json(checkpoint.model_dump_json())
    saved = checkpoint.model_copy(deep=True)
    monkeypatch.setattr(
        "onyx.llm.factory.get_llm_tokenizer_encode_func",
        lambda _model: pytest.fail("Restored chat loaded a tokenizer for telemetry"),
    )
    rebuilt_agent = restore_chat_agent(
        checkpoint,
        0,
        llm=llm,
        tools=[EchoTool()],
        user_identity=None,
        subagent_factory=lambda _depth: pytest.fail("No agent tools"),
    )
    assert rebuilt_agent is not original_agent
    assert rebuilt_agent.id == original_agent.id
    assert rebuilt_agent.state == context
    rebuilt = rebuilt_agent.feature
    assert isinstance(rebuilt, ChatFeature)
    assert rebuilt is not original
    rebuilt.restore_state(state.model_dump(mode="json"))
    restored = rebuilt.capture_state()
    assert restored.model_dump(exclude={"elapsed_seconds"}) == state.model_dump(
        exclude={"elapsed_seconds"}
    )
    assert rebuilt.custom_agent_prompt == original.custom_agent_prompt
    assert rebuilt.persona == original.persona
    prepared = rebuilt._prepare_step(
        StepInput(
            history=context.messages,
            input_messages=[],
            messages=[],
            step=AgentStep(index=0, limit=2),
        )
    )
    request = prepared.generation_request(context.messages)
    retained = next(
        msg for msg in request.messages if msg.text == "Retained conversation"
    )
    assert retained.estimated_tokens == 6
    assert request.messages[0].text.startswith("Help {{user.role}}")
    assert (
        "The user selected these operations for this request: echo."
        in request.messages[-1].text
    )
    assert not request.messages[-1].cacheable
    assert checkpoint == saved
    message = checkpoint.agent_state.messages[0]
    assert isinstance(message, UserMessage)
    message.content = "Changed after restoration"
    assert rebuilt_agent.state == saved.agent_state


def test_restore_drops_an_old_preferred_tool_id_that_no_tool_offers() -> None:
    llm = FakeModelClient(
        lambda _request, _signal: AssistantMessage(content=[TextContent(text="done")])
    )
    original, original_agent = feature(llm, AgentState())
    state = original.capture_state().model_dump(mode="json")
    del state["preferred_tool"]
    # An MCP tool id from a run saved before tool options; MCP tools have no id now.
    state["preferred_tool_id"] = 999
    checkpoint = ExecutionCheckpoint(
        agent_state=original_agent.state,
        run_state=RunState(
            run_id="legacy-run",
            agent_id=original_agent.id,
            status=RunStatus.SUSPENDED,
            steps=[],
            progress=RunProgress(step_limit=3, feature_state=state),
        ),
    )
    rebuilt = restore_chat_agent(
        checkpoint,
        0,
        llm=llm,
        tools=[EchoTool()],
        user_identity=None,
        subagent_factory=lambda _depth: pytest.fail("No agent tools"),
    ).feature
    assert isinstance(rebuilt, ChatFeature)
    rebuilt.restore_state(state)
    assert rebuilt.preferred_tool is None
    rebuilt._prepare_step(
        StepInput(
            history=[UserMessage(content="Question")],
            input_messages=[],
            messages=[],
            step=AgentStep(index=0, limit=2),
        )
    )


@pytest.mark.parametrize(
    "state",
    [
        {
            "kind": "deep_research.state.v1",
            "language_section": "",
            "reasoning_effort": "low",
            "file_metadata": None,
            "skip_clarification": True,
            "request_context": None,
            "context_files": None,
            "elapsed_seconds": 12.5,
            "citation_mapping": {},
        },
        {
            "kind": "research.state.v1",
            "elapsed_seconds": 3.0,
            "configuration": {"language_section": "", "reasoning_effort": "low"},
            "citation_sources": {},
            "citation_mapping": {},
            "search_context": {},
        },
    ],
    ids=["deep-research-root", "research-child"],
)
def test_a_parked_run_of_the_retired_research_agents_ends_as_updated(
    state: dict[str, JsonValue],
) -> None:
    llm = ScriptedLLM([])
    parked = _suspended(_chat_feature(llm).agent(AgentState()), state)
    with pytest.raises(CheckpointVersionError, match="changed shape") as refusal:
        restore_chat_agent(
            parked,
            0,
            llm=llm,
            tools=[EchoTool()],
            user_identity=None,
            subagent_factory=lambda _depth: pytest.fail("No agent tools"),
        )
    # The callers of a failed resume save this failure on the response.
    failure = resume_failure(refusal.value)
    assert failure.kind is RunFailureKind.EXECUTION
    assert failure.message == RESUME_UPDATED_MESSAGE
    assert "Onyx was updated" in failure.message


def test_factory_reports_feature_state_of_another_shape_as_a_version_error() -> None:
    llm = ScriptedLLM([])
    original = _chat_feature(llm)
    state = original.capture_state().model_dump(mode="json")
    del state["persona"]
    with pytest.raises(CheckpointVersionError, match="changed shape"):
        restore_chat_agent(
            _suspended(original.agent(AgentState()), state),
            0,
            llm=llm,
            tools=[EchoTool()],
            user_identity=None,
            subagent_factory=lambda _depth: pytest.fail("No agent tools"),
        )


def test_a_parked_agent_whose_type_is_gone_ends_as_updated() -> None:
    llm = ScriptedLLM([])
    original = _chat_feature(llm)
    state = original.capture_state().model_dump(mode="json")
    state["agent_type"] = "onyx:gone:agent"
    with pytest.raises(CheckpointVersionError, match="type is no longer available"):
        restore_chat_agent(
            _suspended(original.agent(AgentState()), state),
            1,
            llm=llm,
            tools=[EchoTool()],
            user_identity=None,
            subagent_factory=lambda _depth: pytest.fail("Not built"),
        )


def test_a_restored_delegated_child_gets_its_agents_connections() -> None:
    """The child loads the integrations that the user connects during its
    task by its own agent's links, not by the root's."""
    llm = ScriptedLLM([])
    original = _chat_feature(llm)
    checkpoint = _suspended(
        original.agent(AgentState()),
        original.capture_state().model_dump(mode="json"),
    )
    checkpoint.run_state.parent_run_id = "root-run"
    connections = MagicMock()
    child = DelegatedChild(
        MagicMock(), MagicMock(agent_definitions=()), llm, [], None, connections
    )

    rebuilt = restore_chat_agent(
        checkpoint,
        1,
        llm=llm,
        tools=[EchoTool()],
        user_identity=None,
        subagent_factory=lambda _depth: pytest.fail("The owner builds children"),
        connections=MagicMock(),
        delegate=lambda _address: child,
        delegated_owner=lambda _agent_id: "agent:5",
    ).feature

    assert isinstance(rebuilt, ChatFeature)
    assert rebuilt._connections is connections


def test_factory_rejects_checkpoint_without_supported_feature_state() -> None:
    checkpoint = ExecutionCheckpoint(
        agent_state=AgentState(),
        run_state=RunState(
            run_id="unsupported-run",
            agent_id="unsupported-agent",
            status=RunStatus.SUSPENDED,
            steps=[],
            progress=RunProgress(step_limit=3),
        ),
    )
    llm = FakeModelClient(
        lambda _request, _signal: AssistantMessage(content=[TextContent(text="done")])
    )
    with pytest.raises(ValueError, match="no supported chat feature state"):
        restore_chat_agent(
            checkpoint,
            0,
            llm=llm,
            tools=[],
            user_identity=None,
            subagent_factory=lambda _depth: pytest.fail("No agent tools"),
        )


def _offered(llm: ScriptedLLM) -> tuple[list[str], ToolChoiceOptions, str]:
    [request] = llm.requests
    return (
        [tool["function"]["name"] for tool in request["tools"]],
        request["tool_choice"],
        str(request),
    )


def _chat_feature(
    llm: ScriptedLLM,
    *,
    code_mode: bool = False,
    tools: list[Tool] | None = None,
    create_subagent: Callable[[], Agent] | None = None,
    chat_skills: list[ChatSkill] | None = None,
) -> ChatFeature:
    return ChatFeature(
        create_subagent=create_subagent,
        chat_skills=chat_skills or [],
        messages=[],
        tools=tools or [EchoTool()],
        code_mode=code_mode,
        custom_agent_prompt=None,
        base_system_prompt="Base instructions",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=None,
        llm=llm,
        preferred_tool=CapabilityEntry(tool_id=EchoTool().id),
    )


def _suspended(agent: Agent, state: dict[str, JsonValue]) -> ExecutionCheckpoint:
    return ExecutionCheckpoint(
        agent_state=agent.state,
        run_state=RunState(
            run_id="suspended-run",
            agent_id=agent.id,
            status=RunStatus.SUSPENDED,
            steps=[],
            progress=RunProgress(
                step_limit=3,
                tools=[tool.definition for tool in agent.tools],
                feature_state=state,
            ),
        ),
    )


_CODE_MODE_ECHO = "tools.echo (a function in `execute_code` programs)"
_AGENT_TOOLS = [
    "spawn_agent",
    "list_agents",
    "interrupt_agent",
    "send_message",
    "wait_agent",
]


@pytest.mark.parametrize(
    ("saved_code_mode", "offered", "preferred"),
    [
        (
            True,
            [EXECUTE_CODE_TOOL_NAME, WAIT_TOOL_NAME, *_AGENT_TOOLS],
            _CODE_MODE_ECHO,
        ),
        # The echo tool ranks as an integration, after the agent tools.
        (False, [*_AGENT_TOOLS, EchoTool().name], EchoTool().name),
    ],
)
def test_restored_chat_keeps_the_saved_code_mode(
    saved_code_mode: bool,
    offered: list[str],
    preferred: str,
) -> None:
    # Restoration reads only the saved state, never the deployment setting.
    llm = ScriptedLLM([Delta(content="done")])
    original = _chat_feature(
        llm,
        code_mode=saved_code_mode,
        create_subagent=lambda: _chat_feature(llm).agent(AgentState()),
    )
    state = original.capture_state().model_dump(mode="json")
    rebuilt = restore_chat_agent(
        _suspended(original.agent(AgentState()), state),
        0,
        llm=llm,
        tools=[EchoTool()],
        user_identity=None,
        subagent_factory=lambda _depth: lambda: _chat_feature(llm).agent(AgentState()),
    )
    rebuilt_feature = rebuilt.feature
    assert isinstance(rebuilt_feature, ChatFeature)
    assert (rebuilt_feature.code_cells is not None) == saved_code_mode
    rebuilt_feature.restore_state(state)
    run_agent(rebuilt, max_steps=3, messages=[UserMessage(content="Go")])
    names, choice, request_text = _offered(llm)
    assert names == offered
    assert choice == ToolChoiceOptions.AUTO
    assert f"selected these operations for this request: {preferred}." in request_text


@pytest.mark.parametrize(
    ("saved", "active", "max_input_tokens"),
    [
        (ToolFamily.OPENAI, ToolFamily.CLAUDE, 32_000),
        (ToolFamily.CLAUDE, ToolFamily.OPENAI, 32_000),
        # A model whose context is too small for the code mode tools.
        (ToolFamily.CLAUDE, ToolFamily.OPENAI, 4096),
    ],
)
def test_a_program_parked_under_one_family_ends_truthfully_under_the_other(
    saved: ToolFamily, active: ToolFamily, max_input_tokens: int
) -> None:
    """A run continues on the active model's tool shapes. The parked program's
    call, whose tool that shape does not have, says that its calls may have
    had effects; the run then completes."""
    sent: list[JsonValue] = []
    saved_shape, active_shape = CODE_MODE_SHAPES[saved], CODE_MODE_SHAPES[active]
    program = ToolCall(
        id="program",
        name=saved_shape.run_name,
        arguments={"code": 'print("before")\nprint(await tools.send(value="x"))'},
    )

    def send(invocation: ToolInvocation, _context: ToolContext) -> ToolResult:
        sent.append(invocation.arguments["value"])
        return ToolResult(content="sent")

    def first(
        _request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        return AssistantMessage(content=[program])

    results: list[str] = []

    def second(
        request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        results.extend(
            message.text
            for message in request.messages
            if isinstance(message, ToolResultMessage)
        )
        return AssistantMessage(content=[TextContent(text="done")])

    def question(response_id: int, shape: QuestionShape) -> QuestionTool:
        return QuestionTool(
            shape, tenant_id="tenant", chat_session_id=uuid4(), response_id=response_id
        )

    def ask_for_send(context: ToolCallContext) -> PendingToolInput | None:
        if context.call.name != "send":
            return None
        return PendingToolInput(
            request_id="send-approval", prompt="Send?", mode=InputMode.EXECUTE
        )

    feature = ChatFeature(
        messages=[],
        tools=[FakeTool("send", send)],
        code_mode=True,
        custom_agent_prompt=None,
        base_system_prompt="Base instructions",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=None,
        llm=FakeModelClient(first, saved, max_input_tokens=32_000),
        question_tool=partial(question, 1),
    )
    original = feature.agent(AgentState(), agent_id="parked-agent")
    original.feature = feature.bind().model_copy(
        update={"before_tool_call": ask_for_send}
    )
    run = original.start(max_steps=3, messages=[UserMessage(content="Send")])
    state = run.wait_until_settled(timeout=20)
    assert state.status == RunStatus.SUSPENDED, state.failure
    assert run.wait_for_idle(10)
    captured = run.capture().model_dump(mode="json")
    checkpoint = ExecutionCheckpoint.model_validate(
        {**captured, "run_state": {**captured["run_state"], "run_id": "7"}}
    )

    rebuilt = restore_chat_agent(
        checkpoint,
        0,
        llm=FakeModelClient(second, active, max_input_tokens=max_input_tokens),
        tools=[FakeTool("send", send)],
        user_identity=None,
        subagent_factory=lambda _depth: pytest.fail("No agent tools"),
        question_tool=question,
    )
    rebuilt_feature = rebuilt.feature
    assert isinstance(rebuilt_feature, ChatFeature)
    assert {tool.name for tool in rebuilt_feature.application_tools} == (
        {"send"}
        if max_input_tokens == 4096
        else {
            active_shape.run_name,
            active_shape.wait_name,
            QUESTION_SHAPES[active].name,
        }
    )
    resumed = rebuilt.resume(
        checkpoint.run_state,
        answers=[
            HumanToolAnswer(request_id="send-approval", decision=InputDecision.APPROVE)
        ],
    )
    assert resumed.result(timeout=20).output.text == "done"
    assert resumed.wait_for_idle(10)
    assert sent == []
    assert results == [STOPPED_CALL_MESSAGE]


_TRIAGE = ChatSkill(
    name="triage", folder="triage", description="Sort.", version_id=uuid4()
)


@pytest.fixture
def _user_skills(monkeypatch: pytest.MonkeyPatch) -> User:
    """A user whose current skills are one skill, as the skill tools and
    the catalog read them."""
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.skills.skill_tools.get_session_with_current_tenant",
        MagicMock(),
    )
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.skills.skill_tools.list_chat_skills",
        lambda _session, _user, **_kwargs: [_TRIAGE],
    )
    return User(id=uuid4())


def test_restored_chat_offers_the_skill_tools_once(_user_skills: User) -> None:
    llm = ScriptedLLM([Delta(content="done")])
    original = _chat_feature(
        llm,
        tools=[
            EchoTool(),
            SkillsListTool(
                _user_skills,
                SKILL_READ_SHAPES[ToolFamily.OPENAI],
                with_sandbox=False,
            ),
            SkillsReadTool(
                _user_skills, SKILL_READ_SHAPES[ToolFamily.OPENAI], with_sandbox=False
            ),
        ],
    )
    state = original.capture_state().model_dump(mode="json")

    rebuilt = restore_chat_agent(
        _suspended(original.agent(AgentState()), state),
        0,
        llm=llm,
        tools=original.configured_tools,
        user_identity=None,
        subagent_factory=lambda _depth: pytest.fail("No agent tools"),
    )
    rebuilt_feature = rebuilt.feature
    assert isinstance(rebuilt_feature, ChatFeature)
    rebuilt_feature.restore_state(state)
    run_agent(rebuilt, max_steps=3, messages=[UserMessage(content="Go")])

    names, _, _ = _offered(llm)
    assert names == ["skills_list", "skills_read", EchoTool().name]


def test_code_mode_offers_the_skill_tools_as_program_functions(
    _user_skills: User,
) -> None:
    llm = ScriptedLLM([Delta(content="done")])
    agent = _chat_feature(
        llm,
        code_mode=True,
        chat_skills=[_TRIAGE],
        tools=[
            SkillsListTool(
                _user_skills,
                SKILL_READ_SHAPES[ToolFamily.OPENAI],
                with_sandbox=False,
            ),
            SkillsReadTool(
                _user_skills, SKILL_READ_SHAPES[ToolFamily.OPENAI], with_sandbox=False
            ),
        ],
    ).agent(AgentState())
    run_agent(agent, max_steps=3, messages=[UserMessage(content="Go")])

    names, _, request = _offered(llm)
    assert names == ["execute_code", "wait"]
    assert "- triage: Sort." in request
    assert "`tools.skills_read`" in request
    assert "`tools.skills_list`" in request


@pytest.mark.parametrize(
    ("agent_tools", "depth"),
    [(False, 0), (True, 0), (True, 1), (True, MAX_CHILD_DEPTH)],
)
def test_restored_chat_keeps_its_agent_tools_at_its_depth(
    agent_tools: bool, depth: int
) -> None:
    # A root whose client offered no agent tools resumes without them, and a
    # child's children are one level deeper; at the limit it cannot spawn.
    llm = ScriptedLLM([Delta(content="done")])
    original = _chat_feature(
        llm,
        create_subagent=(lambda: _chat_feature(llm).agent(AgentState()))
        if agent_tools
        else None,
    )
    state = original.capture_state().model_dump(mode="json")
    child_depths: list[int] = []

    def subagent_factory(child_depth: int) -> Callable[[], Agent]:
        child_depths.append(child_depth)
        return lambda: _chat_feature(llm).agent(AgentState())

    rebuilt = restore_chat_agent(
        _suspended(original.agent(AgentState()), state),
        depth,
        llm=llm,
        tools=[EchoTool()],
        user_identity=None,
        subagent_factory=subagent_factory,
    )
    names = {tool.name for tool in rebuilt.tools}
    assert ("list_agents" in names) == agent_tools
    assert ("spawn_agent" in names) == (agent_tools and depth < MAX_CHILD_DEPTH)
    assert child_depths == ([depth + 1] if agent_tools else [])


@pytest.mark.parametrize("agent_tools", [True, False])
def test_a_restored_root_lists_agents_only_when_it_can_start_them(
    agent_tools: bool,
) -> None:
    llm = ScriptedLLM([Delta(content="done")])
    original = _chat_feature(
        llm,
        create_subagent=(lambda: _chat_feature(llm).agent(AgentState()))
        if agent_tools
        else None,
    )
    handbook = AgentType(
        AgentDefinition(
            address=f"{DELEGATED_AGENT_PREFIX}5",
            name="agent-5",
            description="Answers questions about the handbook.",
            prompt="Do the task.",
        ),
        lambda: pytest.fail("No agent starts"),
    )
    restored: list[ChatFeature] = []
    restore_chat_agent(
        _suspended(
            original.agent(AgentState()),
            original.capture_state().model_dump(mode="json"),
        ),
        0,
        llm=llm,
        tools=[EchoTool()],
        user_identity=None,
        subagent_factory=lambda _: lambda: pytest.fail("No agent starts"),
        agent_types=lambda _: [handbook],
        on_root_restored=restored.append,
    )
    [feature] = restored
    assert (feature.delegated_agents_reminder is not None) == agent_tools


@pytest.mark.parametrize("had_them", [True, False])
@pytest.mark.parametrize("code_mode", [True, False])
def test_a_restored_root_keeps_its_scheduled_task_tools(
    code_mode: bool, had_them: bool
) -> None:
    """In code mode the scheduled task tools are deferred program functions,
    so the saved step does not name them; the saved state says that the root
    had them."""
    llm = ScriptedLLM([Delta(content="done")])
    schedule_tools = partial(scheduled_task_tools, user_id=uuid4(), can_ask=True)
    original = ChatFeature(
        messages=[],
        tools=[EchoTool()],
        code_mode=code_mode,
        custom_agent_prompt=None,
        base_system_prompt="Base instructions",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=None,
        llm=llm,
        schedule_tools=schedule_tools if had_them else None,
    )
    offered = {tool.name for tool in original.application_tools}
    scheduled = {
        tool.name: tool
        for tool in callable_tools(original.application_tools)
        if tool.name in SCHEDULE_TOOL_NAMES
    }
    assert bool(scheduled) == had_them
    if code_mode:
        assert not offered & SCHEDULE_TOOL_NAMES
        assert {tool.code_mode_exposure for tool in scheduled.values()} <= {
            CodeModeExposure.DEFERRED
        }
    state = original.capture_state().model_dump(mode="json")

    rebuilt = restore_chat_agent(
        _suspended(original.agent(AgentState()), state),
        0,
        llm=llm,
        tools=[EchoTool()],
        user_identity=None,
        subagent_factory=lambda _depth: pytest.fail("No agent tools"),
        schedule_tools=schedule_tools,
    )
    rebuilt_feature = rebuilt.feature
    assert isinstance(rebuilt_feature, ChatFeature)
    assert {
        tool.name
        for tool in callable_tools(rebuilt_feature.application_tools)
        if tool.name in SCHEDULE_TOOL_NAMES
    } == scheduled.keys()


@pytest.mark.parametrize("use_memories", [True, False])
def test_a_resumed_chat_reads_memory_only_while_this_turn_allows_it(
    use_memories: bool,
) -> None:
    """An admin or the user can turn memory off while a response waits for an
    approval; the resumed turn's setting wins over the saved one."""
    llm = FakeModelClient(
        lambda _request, _signal: AssistantMessage(content=[TextContent(text="done")])
    )
    context = AgentState(messages=[UserMessage(content="Hi")])
    chat = ChatFeature(
        messages=context.messages,
        tools=[],
        custom_agent_prompt=None,
        base_system_prompt="Base instructions",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=UserMemoryContext(user_info=UserInfo()),
        llm=llm,
        reasoning_effort=ReasoningEffort.LOW,
        include_citations=False,
        inject_memories_in_prompt=True,
        reminders_enabled=False,
    )
    agent = chat.agent(context, agent_id="memory-agent")
    checkpoint = ExecutionCheckpoint(
        agent_state=agent.state,
        run_state=RunState(
            run_id="suspended-run",
            agent_id=agent.id,
            status=RunStatus.SUSPENDED,
            steps=[],
            progress=RunProgress(
                step_limit=3,
                feature_state=chat.capture_state().model_dump(mode="json"),
            ),
        ),
    )
    rebuilt = restore_chat_agent(
        checkpoint,
        0,
        llm=llm,
        tools=[],
        user_identity=None,
        subagent_factory=lambda _depth: pytest.fail("No agent tools"),
        use_memories=use_memories,
    ).feature
    assert isinstance(rebuilt, ChatFeature)
    assert rebuilt.inject_memories is use_memories


def test_a_root_restored_for_a_restricted_key_gets_no_agent_or_scheduled_tools() -> (
    None
):
    """A run saved before its API key was restricted continues restricted:
    the turn passes no scheduled task tools and no agent tools."""
    llm = ScriptedLLM([Delta(content="done")])
    original = ChatFeature(
        create_subagent=lambda: _chat_feature(llm).agent(AgentState()),
        messages=[],
        tools=[EchoTool()],
        code_mode=False,
        custom_agent_prompt=None,
        base_system_prompt="Base instructions",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=None,
        llm=llm,
        schedule_tools=partial(scheduled_task_tools, user_id=uuid4(), can_ask=True),
    )
    saved = {tool.name for tool in callable_tools(original.application_tools)}
    assert "list_agents" in saved
    assert saved & SCHEDULE_TOOL_NAMES
    state = original.capture_state().model_dump(mode="json")

    rebuilt = restore_chat_agent(
        _suspended(original.agent(AgentState()), state),
        0,
        llm=llm,
        tools=[EchoTool()],
        user_identity=None,
        subagent_factory=lambda _depth: pytest.fail("No agent tools"),
        agent_types=lambda _depth: pytest.fail("No agent types"),
        schedule_tools=None,
        with_subagents=False,
    )

    rebuilt_feature = rebuilt.feature
    assert isinstance(rebuilt_feature, ChatFeature)
    assert {
        tool.name for tool in callable_tools(rebuilt_feature.application_tools)
    } == {EchoTool().name}
