"""Code mode programs whose calls wait for the user's input: the program parks,
the run saves it, and any process continues it after the answer."""

import gc
import json
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from unittest.mock import MagicMock

import pydantic_monty
import pytest
from mcp.types import ElicitRequest, ElicitRequestFormParams
from mcp.types import InputRequiredResult as MCPInputRequiredResult
from mcp.types import TextContent as MCPTextContent
from pydantic import BaseModel, JsonValue

from onyx.agents.agent_coordination import ToolApprovals
from onyx.agents.concurrency import WorkTracker
from onyx.agents.events import (
    AgentEvent,
    AgentSuspendedEvent,
    InputEndedEvent,
    InputRequiredEvent,
    ToolUpdateEvent,
)
from onyx.agents.models import (
    AgentState,
    ExecutionCheckpoint,
    RunHooks,
    RunState,
    RunStatus,
    ToolCallContext,
    ToolResultAmendment,
    ToolResultContext,
)
from onyx.agents.runtime import Agent, AgentFeature, Run
from onyx.agents.tool_execution import UNAVAILABLE_CALL_MESSAGE
from onyx.agents.tools import (
    HumanToolAnswer,
    InputDecision,
    InputKind,
    InputMode,
    NestedInputAnswer,
    NestedInputWait,
    PendingToolInput,
    ToolExecutionMode,
    ToolInvocation,
    ToolOutcome,
    ToolProgress,
)
from onyx.chat.emitter import Emitter
from onyx.chat.models import ResponseReplayData
from onyx.chat.presentation import ResponsePresenter
from onyx.chat.response import response_record
from onyx.db.chat_response import _waiting_program_calls
from onyx.db.enums import QuestionAnsweredVia, QuestionOutcome
from onyx.integrations.call_credentials import CallCredentials
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    TextContent,
    ToolCall,
    ToolResult,
    ToolResultMessage,
    UserMessage,
)
from onyx.server.features.mcp.models import MCPCallResult
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    CodeModeStart,
    Packet,
    SectionEnd,
    ToolApprovalRequest,
    ToolApprovalResolved,
)
from onyx.tools.constants import EXECUTE_CODE_TOOL_NAME, WAIT_TOOL_NAME
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CodeModeFunctionName,
    IntegrationActionRef,
    ResolvedArgumentOverrides,
    ToolContext,
)
from onyx.tools.tool_implementations.code_mode import cells as cells_module
from onyx.tools.tool_implementations.code_mode import sandbox
from onyx.tools.tool_implementations.code_mode import store as store_module
from onyx.tools.tool_implementations.code_mode.cells import (
    MAX_OPEN_CELLS,
    PARK_REFUSED_MESSAGE,
    PROGRAM_VERSION_MESSAGE,
    CodeCells,
)
from onyx.tools.tool_implementations.code_mode.code_mode_tool import (
    CodeModeTool,
    WaitCodeTool,
)
from onyx.tools.tool_implementations.code_mode.models import (
    CellClosing,
    CodeModeExecutionResult,
    SavedCodeCell,
    ShownImage,
)
from onyx.tools.tool_implementations.code_mode.shapes import OPENAI_CODE_MODE
from onyx.tools.tool_implementations.mcp.file_references import ImageResolver
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.question.models import (
    ElicitationReply,
    FormRequest,
    QuestionToolDetails,
)
from onyx.tracing.flows import LLMFlow
from tests.unit.onyx.agents.fakes import FakeModelClient
from tests.unit.onyx.tools.code_mode.fakes import (
    LIMITS,
    FakeTool,
    fake_image_resolver,
    until,
)

# The default memory limit: a dump fits within its share of it.
PARKING_LIMITS = LIMITS.model_copy(update={"max_memory_bytes": 128 * 1024 * 1024})
PROGRAM = 'print("before")\nr = await tools.send(value="x")\nprint("sent", r)'
REQUEST_ID = "send-approval"
# A cell that keeps running in the background until the test opens the gate.
BACKGROUND = 'yield_control()\nr = await tools.wait(value="b")\nprint("waited", r)'
BACKGROUND_SEND = 'yield_control()\nr = await tools.send(value="bg")\nprint("sent", r)'
BACKGROUND_REQUEST_ID = "send-bg"
# A background cell that asks twice; the second request is an approval.
BACKGROUND_SEND_TWICE = (
    'yield_control()\nawait tools.send(value="bg")\n'
    'r = await tools.send(value="bg2")\nprint("sent", r)'
)
SECOND_BACKGROUND_REQUEST_ID = "send-bg2"
# A background cell whose second request opens once the "first" gate opens,
# and which parks once the "last" gate opens.
SPLIT_REQUESTS = (
    "async def later():\n"
    '    await tools.wait(value="first")\n'
    '    return await tools.send(value="bg2")\n'
    "yield_control()\n"
    "a, b, c = await asyncio.gather(\n"
    '    tools.send(value="bg"), later(), tools.wait(value="last")\n'
    ")\n"
    'print("sent", a, b)'
)

Reply = Callable[[GenerationRequest, CancellationSignal], AssistantMessage]


class SavedCells(BaseModel):
    cells: list[SavedCodeCell]


class CellsFeature(AgentFeature):
    """Saves and restores the cells of one agent and ends them with its runs,
    as chat's feature does."""

    def __init__(
        self,
        cells: CodeCells,
        before_tool_call: Callable[[ToolCallContext], PendingToolInput | None],
        prepare_tool_result: Callable[[ToolResultContext], ToolResult] | None = None,
    ) -> None:
        self.cells = cells
        self.before_tool_call = before_tool_call
        self.prepare_tool_result = prepare_tool_result

    def bind(self) -> RunHooks:
        return RunHooks(
            before_tool_call=self.before_tool_call,
            prepare_tool_result=self.prepare_tool_result,
            on_suspend=self.cells.suspend,
            on_finish=self.cells.finish,
            capture_state=self.capture_state,
        )

    def capture_state(self) -> SavedCells:
        return SavedCells(cells=self.cells.saved())

    def restore_state(self, state: Mapping[str, JsonValue]) -> None:
        self.cells.restore(SavedCells.model_validate(state).cells)


def _ask_for_send(context: ToolCallContext) -> PendingToolInput | None:
    """Asks for each `send`; the value "bg" gets BACKGROUND_REQUEST_ID, and
    "bg2" an approval request with SECOND_BACKGROUND_REQUEST_ID."""
    if context.call.name != "send":
        return None
    value = context.call.arguments.get("value")
    return PendingToolInput(
        request_id=BACKGROUND_REQUEST_ID
        if value == "bg"
        else SECOND_BACKGROUND_REQUEST_ID
        if value == "bg2"
        else REQUEST_ID,
        prompt="Send?",
        mode=InputMode.EXECUTE,
        approval=value == "bg2",
    )


def _reply(steps: tuple[ToolCall, ...], shown: threading.Event) -> Reply:
    """Makes `steps` one call per step, then answers with the last result.
    Steps after the first wait until a request shows."""

    def reply(
        request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        results = [m for m in request.messages if isinstance(m, ToolResultMessage)]
        if len(results) < len(steps):
            assert not results or shown.wait(10)
            return AssistantMessage(content=[steps[len(results)]])
        return AssistantMessage(content=[TextContent(text=results[-1].text)])

    return reply


class Agents:
    """Builds the agent of one process; each gets fresh cells and tools."""

    def __init__(
        self,
        *steps: ToolCall,
        parameters: dict[str, JsonValue] | None = None,
        reply: Reply | None = None,
    ) -> None:
        self.steps = steps
        self.reply = reply
        self.sent: list[JsonValue] = []
        # The approved request of each `send` call.
        self.approval_ids: list[str | None] = []
        self.sent_once = threading.Event()
        self.parameters = parameters
        # Builds agents without the `send` tool, as after its server is removed.
        self.send_removed = False
        self.gate: threading.Event | None = None
        # Gates of `wait` calls by value; other values use `gate`.
        self.gates: dict[JsonValue, threading.Event] = {}
        self.limits = PARKING_LIMITS
        # Set once a request shows; later model steps wait for it.
        self.shown = threading.Event()
        self.prepare: Callable[[ToolResultContext], ToolResult] | None = None
        # The agent's argument values for `send`.
        self.overrides: ResolvedArgumentOverrides | None = None
        # The integration action that `send` runs.
        self.send_action: IntegrationActionRef | None = None
        # Reads the images that programs show; None for a chat without files.
        self.image_resolver: ImageResolver | None = None
        # `send` and `peek` are sequential tools of one sequence group, as
        # the memory functions are.
        self.sequential = False
        self.peeked: list[JsonValue] = []

    def peek(self, invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        self.peeked.append(invocation.arguments["value"])
        return ToolResult(content=json.dumps({"peeked": invocation.arguments["value"]}))

    def send(self, invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        self.sent.append(invocation.arguments["value"])
        self.approval_ids.append(invocation.approval_id)
        self.sent_once.set()
        return ToolResult(content=json.dumps({"sent": invocation.arguments["value"]}))

    def wait(self, invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        """Returns once the gate opens; it stops when its cell stops, as a tool
        that checks its cancellation does."""
        gate = self.gates.get(invocation.arguments["value"], self.gate)
        assert gate is not None
        deadline = time.monotonic() + 10
        while not gate.wait(0.05):
            invocation.cancellation.check()
            assert time.monotonic() < deadline
        return ToolResult(content=json.dumps({"waited": invocation.arguments["value"]}))

    def stuck(self, invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        """Returns once the gate opens, whatever its cancellation."""
        assert self.gate is not None and self.gate.wait(10)
        return ToolResult(content=json.dumps({"stuck": invocation.arguments["value"]}))

    def agent(self, state: AgentState | None = None) -> Agent:
        cells = CodeCells(OPENAI_CODE_MODE, self.image_resolver)
        mode = (
            ToolExecutionMode.SEQUENTIAL
            if self.sequential
            else ToolExecutionMode.PARALLEL
        )
        send = FakeTool(
            "send", self.send, parameters=self.parameters, execution_mode=mode
        )
        send.argument_overrides = self.overrides
        send.integration_action = self.send_action
        peek = FakeTool("peek", self.peek, execution_mode=mode)
        if self.sequential:
            send.sequence_group = peek.sequence_group = "memory"
        tools: list[Tool] = [
            *([] if self.send_removed else [send]),
            FakeTool("wait", self.wait),
            FakeTool("stuck", self.stuck),
            peek,
        ]
        execute = CodeModeTool(tools, cells=cells, limits=self.limits)
        return Agent(
            FakeModelClient(self.reply or _reply(self.steps, self.shown)),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            agent_id="agent",
            state=state,
            tools=[
                execute.bind(ToolContext),
                WaitCodeTool(cells, execute.program).bind(ToolContext),
            ],
            feature=CellsFeature(
                cells, before_tool_call=_ask_for_send, prepare_tool_result=self.prepare
            ),
        )


def _execute(call_id: str, code: str, yield_ms: int = 10_000) -> ToolCall:
    return ToolCall(
        id=call_id,
        name=EXECUTE_CODE_TOOL_NAME,
        arguments={"code": code, "yield_time_ms": yield_ms},
    )


def _suspended(run: Run) -> RunState:
    state = run.wait_until_settled(timeout=20)
    assert state.status == RunStatus.SUSPENDED, state.failure
    assert run.wait_for_idle(10)
    return state


def _transferred(run: Run) -> ExecutionCheckpoint:
    """The suspended run as another process loads it."""
    return ExecutionCheckpoint.model_validate(run.capture().model_dump(mode="json"))


def _answer(decision: InputDecision, request_id: str = REQUEST_ID) -> HumanToolAnswer:
    return HumanToolAnswer(
        request_id=request_id,
        decision=decision,
        result=ToolResult(content="rejected", is_error=True)
        if decision == InputDecision.DENY
        else None,
    )


@pytest.mark.parametrize("approved", [True, False], ids=["approved", "rejected"])
def test_a_program_parks_and_another_agent_continues_it(approved: bool) -> None:
    agents = Agents(_execute("program", PROGRAM))
    events: list[AgentEvent] = []
    run = agents.agent().start(
        max_steps=3, messages=[UserMessage(content="Send")], on_event=events.append
    )
    saved = _suspended(run)

    assert saved.progress is not None
    pending = saved.progress.pending_tool_calls["program"]
    assert isinstance(pending, NestedInputWait)
    [shown] = [event for event in events if isinstance(event, InputRequiredEvent)]
    assert (shown.tool_call.id, shown.nested_call) == (
        "program",
        ToolCall(id="program:0", name="send", arguments={"value": "x"}),
    )
    assert agents.sent == []

    checkpoint = _transferred(run)
    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state,
        answers=[_answer(InputDecision.APPROVE if approved else InputDecision.DENY)],
    )
    output = resumed.result(timeout=20).output.text
    assert resumed.wait_for_idle(10)

    assert "before" in output
    if approved:
        assert agents.sent == ["x"]
        # A hook's request is no approval, so the call has no approved card.
        assert agents.approval_ids == [None]
        assert "sent {'sent': 'x'}" in output
    else:
        assert agents.sent == []
        assert "rejected" in output


def _resumed_program(agents: Agents) -> CodeModeExecutionResult:
    """Run the program to its approval, continue it in another process with
    the approval, and return its observation."""
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Go")])
    _suspended(run)
    checkpoint = _transferred(run)
    agent = agents.agent(checkpoint.agent_state)
    resumed = agent.resume(
        checkpoint.run_state, answers=[_answer(InputDecision.APPROVE)]
    )
    resumed.result(timeout=20)
    assert resumed.wait_for_idle(10)
    [details] = [
        message.details
        for message in agent.state.messages
        if isinstance(message, ToolResultMessage) and message.tool_call_id == "program"
    ]
    assert isinstance(details, CodeModeExecutionResult)
    return details


def test_an_image_shown_before_a_park_stays_with_its_observation() -> None:
    agents = Agents(
        _execute(
            "program",
            "await image('img-red')\nr = await tools.send(value='x')\nprint(r)",
        )
    )
    agents.image_resolver, _ = fake_image_resolver()

    details = _resumed_program(agents)

    assert details.images == [ShownImage(file_id="img-red-file")]


def test_the_image_limit_holds_across_a_park(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cells_module, "MAX_SHOWN_IMAGES", 1)
    agents = Agents(
        _execute(
            "program",
            "await image('img-red')\nawait tools.send(value='x')\n"
            "try:\n    await image('img-blue')\n"
            "except ValueError as error:\n    print(error)\n",
        )
    )
    agents.image_resolver, _ = fake_image_resolver()

    details = _resumed_program(agents)

    assert "A program can show at most 1 images." in details.stdout
    assert details.images == [ShownImage(file_id="img-red-file")]


def test_a_call_that_asks_while_an_image_is_read_gets_its_approval() -> None:
    gate = threading.Event()
    agents = Agents(
        _execute(
            "program",
            "a, b = await asyncio.gather(image('img-red'), tools.send(value='x'))\n"
            "print(a, b)",
        )
    )
    agents.image_resolver, looked_up = fake_image_resolver(gate)
    events: list[AgentEvent] = []
    run = agents.agent().start(
        max_steps=3, messages=[UserMessage(content="Go")], on_event=events.append
    )
    until(lambda: looked_up == ["img-red"])
    # The request opens while the image is still read.
    until(lambda: any(isinstance(event, InputRequiredEvent) for event in events))
    gate.set()

    saved = _suspended(run)

    assert saved.progress is not None
    assert isinstance(saved.progress.pending_tool_calls["program"], NestedInputWait)
    run.cancel()
    assert run.wait_for_idle(10)


def test_an_approved_program_call_gets_the_id_of_its_approval() -> None:
    """The tool reads the card that the user approved by the request's ID."""
    agents = Agents(_execute("program", 'r = await tools.send(value="bg2")\nprint(r)'))
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    saved = _suspended(run)
    checkpoint = _transferred(run)

    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state,
        answers=[_answer(InputDecision.APPROVE, SECOND_BACKGROUND_REQUEST_ID)],
    )
    resumed.result(timeout=20)
    assert resumed.wait_for_idle(10)

    assert saved.status == RunStatus.SUSPENDED
    assert agents.sent == ["bg2"]
    assert agents.approval_ids == [SECOND_BACKGROUND_REQUEST_ID]


def test_parking_waits_for_a_running_call_of_the_program() -> None:
    agents = Agents(
        _execute(
            "program",
            'a, b = await asyncio.gather(tools.wait(value="a"), tools.send(value="b"))\nprint(a, b)',
        )
    )
    agents.gate = threading.Event()
    shown = threading.Event()
    run = agents.agent().start(
        max_steps=3,
        messages=[UserMessage(content="Send")],
        on_event=lambda event: (
            shown.set() if isinstance(event, InputRequiredEvent) else None
        ),
    )
    try:
        assert shown.wait(10)
        assert run.status == RunStatus.RUNNING
        agents.gate.set()
        _suspended(run)

        run.submit(_answer(InputDecision.APPROVE))
        output = run.result(timeout=20).output.text
        assert "{'waited': 'a'} {'sent': 'b'}" in output
    finally:
        agents.gate.set()
        run.cancel()
        assert run.wait_for_idle(10)


def test_a_background_cell_shows_its_request_before_the_model_waits() -> None:
    agents = Agents(
        _execute("program", f"yield_control()\n{PROGRAM}", yield_ms=1_000),
        ToolCall(id="wait", name=WAIT_TOOL_NAME, arguments={"cell_id": 1}),
    )
    events: list[AgentEvent] = []

    def on_event(event: AgentEvent) -> None:
        events.append(event)
        if isinstance(event, InputRequiredEvent):
            agents.shown.set()

    run = agents.agent().start(
        max_steps=4, messages=[UserMessage(content="Send")], on_event=on_event
    )
    saved = _suspended(run)

    assert saved.progress is not None
    assert isinstance(saved.progress.pending_tool_calls["wait"], NestedInputWait)
    shown = [event for event in events if isinstance(event, InputRequiredEvent)]
    # Shown once, at the cell's execute_code call, before wait saved it.
    assert [event.tool_call.id for event in shown] == ["program"]

    run.submit(_answer(InputDecision.APPROVE))
    output = run.result(timeout=20).output.text
    assert run.wait_for_idle(10)
    assert agents.sent == ["x"]
    assert "sent {'sent': 'x'}" in output


def _one_call_per_step(*steps: ToolCall) -> Reply:
    """Makes `steps` one call per step, then answers with the last result."""

    def reply(
        request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        results = [m for m in request.messages if isinstance(m, ToolResultMessage)]
        if len(results) < len(steps):
            return AssistantMessage(content=[steps[len(results)]])
        return AssistantMessage(content=[TextContent(text=results[-1].text)])

    return reply


def _read_cell(cell_id: int) -> ToolCall:
    return ToolCall(
        id="read",
        name=WAIT_TOOL_NAME,
        arguments={"cell_id": cell_id, "yield_time_ms": 10_000},
    )


def _start_with_request(agents: Agents) -> tuple[Run, list[AgentEvent]]:
    """Start the run; return once the program's call waits for its request,
    after a check that the run does not suspend while the other cell runs."""
    suspended = threading.Event()
    events: list[AgentEvent] = []

    def on_event(event: AgentEvent) -> None:
        events.append(event)
        if isinstance(event, AgentSuspendedEvent):
            suspended.set()

    run = agents.agent().start(
        max_steps=5, messages=[UserMessage(content="Send")], on_event=on_event
    )
    until(lambda: "program" in _pending_calls(run))
    # Without the other cell, the run suspends at once from here.
    assert not suspended.wait(1)
    assert run.status != RunStatus.SUSPENDED
    return run, events


def _pending_calls(run: Run) -> set[str]:
    progress = run.snapshot().progress
    return set() if progress is None else set(progress.pending_tool_calls)


def _closing(state: RunState, call_id: str) -> CellClosing | None:
    """The closing record of `call_id`'s saved result, if any."""
    execution = state.steps[0].tools.get(call_id) if state.steps else None
    result = execution.result if execution is not None else None
    if result is None or not isinstance(result.details, CodeModeExecutionResult):
        return None
    return result.details.closing


def _closing_text(state: RunState, call_id: str) -> str:
    """The saved result of `call_id`, whose closing record ends it."""
    result = state.steps[0].tools[call_id].result
    assert result is not None
    assert isinstance(result.details, CodeModeExecutionResult)
    assert result.details.closing is not None
    return result.text


def test_a_cell_that_ends_while_a_request_waits_keeps_its_result() -> None:
    """The resident run; test_parked_program_handoff covers another process."""
    agents = Agents(
        reply=_one_call_per_step(
            _execute("background", BACKGROUND),
            _execute("program", PROGRAM),
            _read_cell(1),
        )
    )
    agents.gate = threading.Event()
    try:
        run, _events = _start_with_request(agents)
        agents.gate.set()
        saved = _suspended(run)
    finally:
        agents.gate.set()

    assert "waited {'waited': 'b'}" in _closing_text(saved, "background")
    run.submit(_answer(InputDecision.APPROVE))
    output = run.result(timeout=20).output.text
    assert run.wait_for_idle(10)

    assert agents.sent == ["x"]
    assert output == (
        "Cell 1 completed before the run paused; its output and result are in "
        "its earlier result."
    )


def test_an_answer_while_a_cell_runs_continues_without_suspending() -> None:
    agents = Agents(
        reply=_one_call_per_step(
            _execute("background", BACKGROUND),
            _execute("program", PROGRAM),
            _read_cell(1),
        )
    )
    agents.gate = threading.Event()
    try:
        run, events = _start_with_request(agents)
        run.submit(_answer(InputDecision.APPROVE))
        assert agents.sent_once.wait(10)
        agents.gate.set()
        output = run.result(timeout=20).output.text
    finally:
        agents.gate.set()
    assert run.wait_for_idle(10)

    assert not any(isinstance(event, AgentSuspendedEvent) for event in events)
    assert agents.sent == ["x"]
    assert "Execution completed in cell 1" in output
    assert "waited {'waited': 'b'}" in output


def test_stop_while_a_cell_runs_ends_the_run_and_its_cells() -> None:
    agents = Agents(
        reply=_one_call_per_step(
            _execute("background", "yield_control()\nawait asyncio.sleep(60)"),
            _execute("program", PROGRAM),
        )
    )
    run, events = _start_with_request(agents)

    run.cancel()
    state = run.wait_until_settled(timeout=10)
    assert run.wait_for_idle(10)

    assert state.status == RunStatus.CANCELLED
    assert not any(isinstance(event, AgentSuspendedEvent) for event in events)
    assert agents.sent == []
    result = state.steps[0].tools["background"].result
    assert result is not None
    assert isinstance(result.details, CodeModeExecutionResult)
    closing = result.details.closing
    assert closing is not None
    assert (closing.reason, closing.status) == ("response_ended", "cancelled")


def test_a_call_that_outlives_its_program_does_not_hold_the_run() -> None:
    """The background cell ends at its time limit while its call ignores the
    cancellation. The run then pauses for the other request; the call only
    delays the drain."""
    agents = Agents(
        reply=_one_call_per_step(
            _execute("background", 'yield_control()\nawait tools.stuck(value="s")'),
            _execute("program", PROGRAM),
            _read_cell(1),
        )
    )
    agents.limits = PARKING_LIMITS.model_copy(update={"lifetime_seconds": 1})
    agents.gate = threading.Event()
    try:
        run = agents.agent().start(max_steps=5, messages=[UserMessage(content="Send")])
        until(lambda: _closing(run.snapshot(), "background") is not None)
        closing = _closing(run.snapshot(), "background")
        assert closing is not None and closing.status == "timed_out"
        assert run.snapshot().failure is None
    finally:
        agents.gate.set()
    _suspended(run)

    run.submit(_answer(InputDecision.APPROVE))
    output = run.result(timeout=20).output.text
    assert run.wait_for_idle(10)
    assert run.status == RunStatus.COMPLETE
    assert agents.sent == ["x"]
    assert output.startswith("Cell 1 timed out before the run paused;"), output


def _background_send_agents() -> Agents:
    """A background cell that asks to send "bg", then a program that asks to
    send "x", then a read of the background cell."""
    return Agents(
        reply=_one_call_per_step(
            _execute("background", BACKGROUND_SEND),
            _execute("program", PROGRAM),
            _read_cell(1),
        )
    )


def test_a_background_cell_keeps_its_request_across_a_handoff() -> None:
    """The background cell saves without an observer, the parked program with
    one; another process runs both approved calls."""
    agents = _background_send_agents()
    run = agents.agent().start(max_steps=5, messages=[UserMessage(content="Send")])
    _suspended(run)
    checkpoint = _transferred(run)
    assert checkpoint.run_state.progress is not None
    cells = SavedCells.model_validate(checkpoint.run_state.progress.feature_state)
    assert {cell.cell_id: cell.observer is None for cell in cells.cells} == {
        1: True,
        2: False,
    }

    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state,
        answers=[
            _answer(InputDecision.APPROVE, BACKGROUND_REQUEST_ID),
            _answer(InputDecision.APPROVE),
        ],
    )
    resumed.result(timeout=20)
    assert resumed.wait_for_idle(10)

    assert set(agents.sent) == {"bg", "x"} and len(agents.sent) == 2


def test_a_background_cell_continues_once_its_request_has_an_answer() -> None:
    """The background cell's answer arrives first: the cell continues in the
    resident run, which pauses again for the other request."""
    agents = _background_send_agents()
    events: list[AgentEvent] = []
    run = agents.agent().start(
        max_steps=5, messages=[UserMessage(content="Send")], on_event=events.append
    )
    _suspended(run)

    run.submit(_answer(InputDecision.APPROVE, BACKGROUND_REQUEST_ID))
    until(lambda: agents.sent_once.is_set() and run.status == RunStatus.SUSPENDED)
    saved = _suspended(run)

    assert agents.sent == ["bg"]
    ended = [event for event in events if isinstance(event, InputEndedEvent)]
    assert [event.request.request_id for event in ended] == [BACKGROUND_REQUEST_ID]
    assert "sent {'sent': 'bg'}" in _closing_text(saved, "background")

    run.submit(_answer(InputDecision.APPROVE))
    output = run.result(timeout=20).output.text
    assert run.wait_for_idle(10)
    assert agents.sent == ["bg", "x"]
    assert output == (
        "Cell 1 completed before the run paused; its output and result are in "
        "its earlier result."
    )


def test_an_answer_before_a_background_program_parks_still_runs_its_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The user approves while another call of the background program runs,
    so the program has not parked yet. Once it parks, the approved call runs
    in the same step."""
    offers: list[int] = []
    continue_open = CodeCells.continue_open

    def counted(self: CodeCells, *args: Any, **kwargs: Any) -> list[str]:
        taken = continue_open(self, *args, **kwargs)
        offers.append(len(taken))
        return taken

    monkeypatch.setattr(CodeCells, "continue_open", counted)
    agents = Agents(
        reply=_one_call_per_step(
            _execute(
                "background",
                "yield_control()\n"
                'a, b = await asyncio.gather(tools.wait(value="a"), tools.send(value="bg"))\n'
                'print("sent", a, b)',
            ),
            _execute("program", PROGRAM),
        )
    )
    agents.gate = threading.Event()
    run = agents.agent().start(max_steps=5, messages=[UserMessage(content="Send")])
    try:
        until(lambda: "program" in _pending_calls(run))
        run.submit(_answer(InputDecision.APPROVE, BACKGROUND_REQUEST_ID))
        # Offered before the park, so the program took nothing.
        until(lambda: 0 in offers)
        agents.gate.set()
        saved = _suspended(run)

        assert agents.sent == ["bg"]
        assert saved.progress is not None
        assert saved.progress.step_index == 1
        assert list(saved.progress.pending_tool_calls) == ["program"]
    finally:
        agents.gate.set()
        run.cancel()
        assert run.wait_for_idle(10)


def _result(run: Run, step_index: int, call_id: str) -> ToolResultMessage | None:
    steps = run.snapshot().steps
    execution = (
        steps[step_index].tools.get(call_id) if len(steps) > step_index else None
    )
    return execution.result if execution is not None else None


@pytest.mark.parametrize("restored", [False, True], ids=["live", "restored"])
def test_a_background_cell_takes_the_answers_of_requests_from_each_observation(
    restored: bool,
) -> None:
    """The first request opens after the cell's first observation ends, the
    second while a wait call observes it, and the program parks after that
    observation ends. Both requests belong to the call that started the cell,
    so their answers continue the program together."""
    agents = Agents(
        reply=_one_call_per_step(
            _execute("background", SPLIT_REQUESTS),
            ToolCall(
                id="read",
                name=WAIT_TOOL_NAME,
                arguments={"cell_id": 1, "yield_time_ms": 1_000},
            ),
            _execute("program", PROGRAM),
        )
    )
    first, last = threading.Event(), threading.Event()
    agents.gates = {"first": first, "last": last}

    def on_event(event: AgentEvent) -> None:
        if isinstance(event, ToolUpdateEvent) and event.tool_call.id == "read":
            first.set()

    run = agents.agent().start(
        max_steps=5, messages=[UserMessage(content="Send")], on_event=on_event
    )
    try:
        until(
            lambda: (
                SECOND_BACKGROUND_REQUEST_ID
                in {request.request_id for request in run.pending_inputs}
            )
        )
        until(lambda: _result(run, 1, "read") is not None)
        last.set()
        _suspended(run)
        answers = [
            _answer(InputDecision.APPROVE, BACKGROUND_REQUEST_ID),
            _answer(InputDecision.APPROVE, SECOND_BACKGROUND_REQUEST_ID),
        ]
        if restored:
            checkpoint = _transferred(run)
            run = agents.agent(checkpoint.agent_state).resume(
                checkpoint.run_state, answers=answers
            )
        else:
            for answer in answers:
                run.submit(answer)
        until(lambda: sorted(map(str, agents.sent)) == ["bg", "bg2"])
        _suspended(run)
        run.submit(_answer(InputDecision.APPROVE))
        run.result(timeout=20)
        assert run.wait_for_idle(10)
        assert sorted(map(str, agents.sent)) == ["bg", "bg2", "x"]
    finally:
        first.set()
        last.set()
        run.cancel()
        assert run.wait_for_idle(10)


def test_a_program_that_parks_while_a_call_runs_takes_its_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The user approves while another call of the background program runs.
    Once the program parks, it takes the answer at once, while a direct call
    of the same step still runs."""
    offers: list[int] = []
    continue_open = CodeCells.continue_open

    def counted(self: CodeCells, *args: Any, **kwargs: Any) -> list[str]:
        taken = continue_open(self, *args, **kwargs)
        offers.append(len(taken))
        return taken

    monkeypatch.setattr(CodeCells, "continue_open", counted)
    agents = Agents(
        reply=_one_call_per_step(
            _execute(
                "background",
                "yield_control()\n"
                'a, b = await asyncio.gather(tools.wait(value="a"), tools.send(value="bg"))\n'
                'print("sent", a, b)',
            ),
            _execute("busy", 'print(await tools.wait(value="direct"))'),
        )
    )
    background, direct = threading.Event(), threading.Event()
    agents.gates = {"a": background, "direct": direct}
    run = agents.agent().start(max_steps=5, messages=[UserMessage(content="Send")])
    try:
        until(
            lambda: (
                BACKGROUND_REQUEST_ID
                in {request.request_id for request in run.pending_inputs}
            )
        )
        until(lambda: "busy" in run.snapshot().steps[-1].tools)
        run.submit(_answer(InputDecision.APPROVE, BACKGROUND_REQUEST_ID))
        # Offered before the park, so the program took nothing.
        until(lambda: 0 in offers)
        background.set()

        until(lambda: agents.sent == ["bg"])
        assert not direct.is_set()
        assert _result(run, 1, "busy") is None
    finally:
        background.set()
        direct.set()
        run.cancel()
        assert run.wait_for_idle(10)


def test_a_restored_background_cell_that_ends_unobserved_keeps_its_output() -> None:
    """The background cell continues in another process and ends there with no
    wait call: its closing record saves its output and store commit."""
    agents = Agents(
        reply=_one_call_per_step(
            _execute(
                "background",
                'yield_control()\nr = await tools.send(value="bg")\n'
                'store("k", "v")\nprint("sent", r)',
            ),
            _execute("program", PROGRAM),
        )
    )
    run = agents.agent().start(max_steps=5, messages=[UserMessage(content="Send")])
    _suspended(run)
    # As chat restores it in another process: the saved results keep their
    # typed details, which chat saves with the response.
    checkpoint = run.capture()
    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state,
        answers=[_answer(InputDecision.APPROVE, BACKGROUND_REQUEST_ID)],
    )
    try:
        until(lambda: agents.sent == ["bg"])
        state = _suspended(resumed)
    finally:
        resumed.cancel()
        assert resumed.wait_for_idle(10)

    closing = _closing(state, "background")
    assert closing is not None and closing.status == "completed"
    assert closing.commit is not None
    assert "sent {'sent': 'bg'}" in _closing_text(state, "background")


def test_a_saved_background_cell_stays_open_across_another_suspend() -> None:
    """A restored run suspends again before the background cell's answer: the
    cell stays saved, without an interrupted record, and continues later."""
    agents = _background_send_agents()
    run = agents.agent().start(max_steps=5, messages=[UserMessage(content="Send")])
    _suspended(run)
    checkpoint = run.capture()

    resumed = agents.agent(checkpoint.agent_state).resume(checkpoint.run_state)
    state = _suspended(resumed)
    assert _closing(state, "background") is None

    checkpoint = resumed.capture()
    last = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state,
        answers=[
            _answer(InputDecision.APPROVE, BACKGROUND_REQUEST_ID),
            _answer(InputDecision.APPROVE),
        ],
    )
    last.result(timeout=20)
    assert last.wait_for_idle(10)
    assert sorted(map(str, agents.sent)) == ["bg", "x"]


@pytest.mark.parametrize("late_wake", [False, True], ids=["wake", "late_wake"])
def test_a_program_that_parks_right_after_its_offer_takes_the_answer(
    monkeypatch: pytest.MonkeyPatch, late_wake: bool
) -> None:
    """The background program parks, and its driver ends, after the offer of
    its answer took nothing and before the tool phase checks for work. The
    run offers the answer again instead of suspending with it. With
    `late_wake`, the driver's wake waits for the run to start suspending:
    the run must not read the driver's end without its wake."""
    runs: list[Run] = []
    if late_wake:
        suspending = threading.Event()
        finished = WorkTracker.finished
        suspend = CodeCells.suspend

        def late_wake_after_end(self: WorkTracker) -> None:
            finished(self)
            if (
                threading.current_thread().name == "code-mode-cell-1"
                and self is runs[0].work.held
            ):
                suspending.wait(0.5)

        def marked_suspend(
            self: CodeCells, results: Sequence[ToolResultMessage]
        ) -> list[ToolResultAmendment]:
            suspending.set()
            return suspend(self, results)

        monkeypatch.setattr(WorkTracker, "finished", late_wake_after_end)
        monkeypatch.setattr(CodeCells, "suspend", marked_suspend)
    agents = Agents(
        reply=_one_call_per_step(
            _execute(
                "background",
                "yield_control()\n"
                'a, b = await asyncio.gather(tools.wait(value="a"), tools.send(value="bg"))\n'
                'print("sent", a, b)',
            ),
            _execute("program", PROGRAM),
        )
    )
    agents.gate = threading.Event()
    continue_open = CodeCells.continue_open

    def park_after_offer(self: CodeCells, *args: Any, **kwargs: Any) -> list[str]:
        taken = continue_open(self, *args, **kwargs)
        if not taken and agents.gate is not None and not agents.gate.is_set():
            agents.gate.set()
            until(lambda: runs[0].work.held.idle)
        return taken

    monkeypatch.setattr(CodeCells, "continue_open", park_after_offer)
    run = agents.agent().start(max_steps=5, messages=[UserMessage(content="Send")])
    runs.append(run)
    try:
        until(lambda: "program" in _pending_calls(run))
        run.submit(_answer(InputDecision.APPROVE, BACKGROUND_REQUEST_ID))
        saved = _suspended(run)

        assert agents.sent == ["bg"]
        assert saved.progress is not None
        assert saved.progress.open_inputs == {}
    finally:
        agents.gate.set()
        run.cancel()
        assert run.wait_for_idle(10)


def test_saved_cells_count_against_the_open_cell_limit() -> None:
    """Background cells that stay saved across steps are open cells."""
    agents = Agents(_execute("program", PROGRAM))
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    _suspended(run)
    progress = _transferred(run).run_state.progress
    assert progress is not None
    [saved] = SavedCells.model_validate(progress.feature_state).cells
    run.cancel()
    assert run.wait_for_idle(10)

    cells = CodeCells(OPENAI_CODE_MODE)
    cells.restore(
        [
            saved.model_copy(update={"cell_id": cell_id, "observer": None})
            for cell_id in range(1, MAX_OPEN_CELLS + 1)
        ]
    )
    execute = CodeModeTool([], cells=cells, limits=PARKING_LIMITS)
    refused = execute.run(
        ToolInvocation(
            call_id="next",
            arguments={"code": "1\n"},
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        ToolContext(),
    )
    assert isinstance(refused, ToolResult) and refused.is_error
    assert "Open cells: 1, 2, 3, 4." in refused.content


def test_a_stopped_program_reports_its_request_end_once_the_run_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """wait stops a background program whose call waits for approval.
    The program's driver ends the request while the run ends; the run still
    reports that end. The approval gate's withdrawal holds the driver until
    the run ends, and the run's last step waits for the withdrawal to start."""
    withdrawing = threading.Event()
    withdrawn_after_run_end = threading.Event()

    class Approvals:
        def withdraw_input(self, _request: PendingToolInput) -> None:
            withdrawing.set()
            run.wait_for_completion(10)
            withdrawn_after_run_end.set()

    approvals = Approvals()
    monkeypatch.setattr(Run, "approvals", property(lambda _self: approvals))
    steps = (
        _execute(
            "background",
            "yield_control()\n"
            'await asyncio.gather(tools.wait(value="a"), tools.send(value="bg2"))\n',
        ),
        ToolCall(
            id="stop",
            name=WAIT_TOOL_NAME,
            arguments={"cell_id": 1, "terminate": True},
        ),
    )

    def reply(
        request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        results = [m for m in request.messages if isinstance(m, ToolResultMessage)]
        if not results:
            return AssistantMessage(content=[steps[0]])
        if len(results) == 1:
            assert agents.shown.wait(10)
            return AssistantMessage(content=[steps[1]])
        assert withdrawing.wait(10)
        return AssistantMessage(content=[TextContent(text="done")])

    agents = Agents(reply=reply)
    agents.gate = threading.Event()
    events: list[AgentEvent] = []

    def on_event(event: AgentEvent) -> None:
        events.append(event)
        if isinstance(event, InputRequiredEvent):
            agents.shown.set()

    run = agents.agent().start(
        max_steps=4, messages=[UserMessage(content="Send")], on_event=on_event
    )
    try:
        assert run.result(timeout=20).output.text == "done"
        assert run.wait_for_idle(10)
        assert withdrawn_after_run_end.is_set()
        assert [
            event.request.request_id
            for event in events
            if isinstance(event, InputEndedEvent)
        ] == [SECOND_BACKGROUND_REQUEST_ID]
        assert agents.sent == []
    finally:
        agents.gate.set()
        run.cancel()
        assert run.wait_for_idle(10)


def test_a_program_too_large_to_park_continues_without_the_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Any growth of the worker is over this share, so the dump is refused.
    monkeypatch.setattr(sandbox, "MAX_DUMP_MEMORY_SHARE", -1)
    agents = Agents(
        _execute(
            "program",
            'try:\n    await tools.send(value="x")\nexcept RuntimeError as error:\n'
            '    print("failed:", error)',
        )
    )
    events: list[AgentEvent] = []
    run = agents.agent().start(
        max_steps=3, messages=[UserMessage(content="Send")], on_event=events.append
    )
    output = run.result(timeout=20).output.text
    assert run.wait_for_idle(10)

    assert agents.sent == []
    assert PARK_REFUSED_MESSAGE.format(name="send") in output
    ended = [event for event in events if isinstance(event, InputEndedEvent)]
    assert [(event.request.request_id, event.answer) for event in ended] == [
        (REQUEST_ID, None)
    ]


@pytest.mark.parametrize("change", ["parameters", "removed"])
def test_a_restored_call_whose_tool_changed_does_not_run(change: str) -> None:
    agents = Agents(_execute("program", PROGRAM))
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    _suspended(run)
    checkpoint = _transferred(run)

    if change == "removed":
        agents.send_removed = True
    else:
        agents.parameters = {
            "type": "object",
            "properties": {"other": {"type": "string"}},
        }
    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state, answers=[_answer(InputDecision.APPROVE)]
    )
    output = resumed.result(timeout=20).output.text
    assert resumed.wait_for_idle(10)

    assert agents.sent == []
    assert UNAVAILABLE_CALL_MESSAGE in output


@pytest.mark.parametrize("rebound", [False, True])
def test_a_restored_call_runs_only_on_a_tool_of_its_saved_action(
    rebound: bool,
) -> None:
    """A later turn can give the tool name of a parked call to another
    integration action with the same parameters; its approval does not carry
    over to that action."""
    agents = Agents(_execute("program", PROGRAM))
    agents.send_action = IntegrationActionRef(integration_id=1, action_id=1, key="send")
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    _suspended(run)
    checkpoint = _transferred(run)

    if rebound:
        agents.send_action = IntegrationActionRef(
            integration_id=1, action_id=2, key="send"
        )
    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state, answers=[_answer(InputDecision.APPROVE)]
    )
    output = resumed.result(timeout=20).output.text
    assert resumed.wait_for_idle(10)

    if rebound:
        assert agents.sent == []
        assert UNAVAILABLE_CALL_MESSAGE in output
    else:
        assert agents.sent == ["x"]


def test_a_restored_call_whose_overridden_argument_changed_does_not_run() -> None:
    """The model-facing schema omits an overridden argument, so the saved
    check compares the full schema."""

    def schema(count_type: str) -> dict[str, JsonValue]:
        return {
            "type": "object",
            "properties": {
                "value": {"type": "string"},
                "count": {"type": count_type},
            },
            "required": ["value"],
        }

    agents = Agents(_execute("program", PROGRAM), parameters=schema("string"))
    agents.overrides = ResolvedArgumentOverrides(values={"count": "5"})
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    _suspended(run)
    checkpoint = _transferred(run)

    agents.parameters = schema("integer")
    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state, answers=[_answer(InputDecision.APPROVE)]
    )
    output = resumed.result(timeout=20).output.text
    assert resumed.wait_for_idle(10)

    assert agents.sent == []
    assert UNAVAILABLE_CALL_MESSAGE in output


def test_a_run_that_ends_while_its_program_waits_closes_the_cell() -> None:
    agents = Agents(_execute("program", PROGRAM))
    events: list[AgentEvent] = []
    run = agents.agent().start(
        max_steps=3, messages=[UserMessage(content="Send")], on_event=events.append
    )
    _suspended(run)

    run.cancel()
    assert run.wait_for_idle(10)

    snapshot = run.snapshot()
    assert snapshot.status == RunStatus.CANCELLED
    result = snapshot.steps[0].tools["program"].result
    assert result is not None and "before" in result.text
    assert agents.sent == []
    ended = [event for event in events if isinstance(event, InputEndedEvent)]
    assert [(event.request.request_id, event.answer) for event in ended] == [
        (REQUEST_ID, None)
    ]


@pytest.mark.parametrize(
    "parked_version",
    [
        # Another Monty version, and the host interface before CallToolResult.
        "0.0.0-other",
        pydantic_monty.__version__,
    ],
)
def test_a_program_parked_by_another_program_version_stops_clearly(
    monkeypatch: pytest.MonkeyPatch, parked_version: str
) -> None:
    # The program parks with `parked_version` and resumes on the current one.
    current = cells_module.PROGRAM_VERSION
    monkeypatch.setattr(cells_module, "PROGRAM_VERSION", parked_version)
    agents = Agents(_execute("program", PROGRAM))
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    _suspended(run)
    checkpoint = _transferred(run)

    monkeypatch.setattr(cells_module, "PROGRAM_VERSION", current)
    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state, answers=[_answer(InputDecision.APPROVE)]
    )
    output = resumed.result(timeout=20).output.text
    assert resumed.wait_for_idle(10)

    assert agents.sent == []
    assert PROGRAM_VERSION_MESSAGE in output


def test_a_park_that_runs_out_of_memory_stops_the_program_clearly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The worker's memory reads low, so the dump runs and exceeds the limit.
    monkeypatch.setattr(sandbox, "_worker_memory_bytes", lambda _pid: 0)
    agents = Agents(_execute("program", f"big = 'x' * (39 * 1024 * 1024)\n{PROGRAM}"))
    events: list[AgentEvent] = []
    run = agents.agent().start(
        max_steps=3, messages=[UserMessage(content="Send")], on_event=events.append
    )
    output = run.result(timeout=30).output.text
    assert run.wait_for_idle(10)

    assert agents.sent == []
    assert sandbox.PARK_MEMORY_MESSAGE in output
    ended = [event for event in events if isinstance(event, InputEndedEvent)]
    assert [(event.request.request_id, event.answer) for event in ended] == [
        (REQUEST_ID, None)
    ]


def test_a_restored_run_that_ends_before_its_answer_closes_the_saved_cell() -> None:
    agents = Agents(_execute("program", PROGRAM))
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    _suspended(run)
    checkpoint = _transferred(run)
    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state, answers=[]
    )
    _suspended(resumed)

    resumed.cancel()
    assert resumed.wait_for_idle(10)

    snapshot = resumed.snapshot()
    assert snapshot.status == RunStatus.CANCELLED
    result = snapshot.steps[0].tools["program"].result
    assert result is not None and result.is_error
    assert "before" in result.text and "[0] send: unfinished" in result.text
    assert agents.sent == []


def test_a_restored_run_that_ends_before_its_answer_keeps_the_shown_images() -> None:
    agents = Agents(
        _execute("program", "await image('img-red')\nr = await tools.send(value='x')")
    )
    agents.image_resolver, _ = fake_image_resolver()
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Go")])
    _suspended(run)
    checkpoint = _transferred(run)
    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state, answers=[]
    )
    _suspended(resumed)

    resumed.cancel()
    assert resumed.wait_for_idle(10)

    result = resumed.snapshot().steps[0].tools["program"].result
    assert result is not None and isinstance(result.details, CodeModeExecutionResult)
    assert result.details.images == [ShownImage(file_id="img-red-file")]


def test_a_restored_cell_gives_the_hook_the_output_that_its_cut_leaves_out() -> None:
    # Within the cell's collector (LIMITS), over the observation's cut.
    program = 'print("x" * 1_500)\nr = await tools.send(value="x")\nprint("sent", r)'
    agents = Agents(
        ToolCall(
            id="program",
            name=EXECUTE_CODE_TOOL_NAME,
            arguments={"code": program, "max_output_tokens": 75},
        )
    )
    prepared: list[ToolResultContext] = []

    def prepare(context: ToolResultContext) -> ToolResult:
        prepared.append(context)
        return context.result.model_copy(
            update={"content": f"{context.result.content}\n[spilled]"}
        )

    agents.prepare = prepare
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    _suspended(run)
    checkpoint = _transferred(run)
    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state, answers=[_answer(InputDecision.APPROVE)]
    )
    output = resumed.result(timeout=20).output.text
    assert resumed.wait_for_idle(10)

    [context] = prepared
    full = context.result.full_value
    assert isinstance(full, str)
    assert "x" * 1_500 in full and "sent {'sent': 'x'}" in full
    assert "x" * 1_500 not in context.result.content
    assert output == f"{context.result.content}\n[spilled]"


def test_an_unresumed_cell_gives_the_hook_the_output_that_its_cut_leaves_out() -> None:
    program = 'print("x" * 1_500)\nr = await tools.send(value="x")\nprint("sent", r)'
    agents = Agents(
        ToolCall(
            id="program",
            name=EXECUTE_CODE_TOOL_NAME,
            arguments={"code": program, "max_output_tokens": 75},
        )
    )
    prepared: list[ToolResultContext] = []

    def prepare(context: ToolResultContext) -> ToolResult:
        prepared.append(context)
        return context.result

    agents.prepare = prepare
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    _suspended(run)
    checkpoint = _transferred(run)
    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state, answers=[]
    )
    _suspended(resumed)
    resumed.cancel()
    assert resumed.wait_for_idle(10)

    [context] = prepared
    assert context.amended
    full = context.result.full_value
    assert isinstance(full, str) and "x" * 1_500 in full
    assert "x" * 1_500 not in context.result.content


def test_a_restored_call_whose_function_now_names_another_tool_does_not_run() -> None:
    """`send-mail` and `send_mail` share the identifier `send_mail`; the first
    keeps it. With `send-mail` gone, `send_mail` names the other tool, whose
    parameters are the same; its approval does not carry over."""
    sent: list[str] = []

    def sender(name: str) -> FakeTool:
        def run(_invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
            sent.append(name)
            return ToolResult(content=json.dumps({"sent": name}))

        return FakeTool(name, run)

    def agent(names: list[str], state: AgentState | None = None) -> Agent:
        cells = CodeCells(OPENAI_CODE_MODE)
        execute = CodeModeTool(
            [sender(name) for name in names],
            cells=cells,
            limits=PARKING_LIMITS,
        )
        return Agent(
            FakeModelClient(
                _reply(
                    (_execute("program", 'print(await tools.send_mail(value="x"))'),),
                    threading.Event(),
                )
            ),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            agent_id="agent",
            state=state,
            tools=[
                execute.bind(ToolContext),
                WaitCodeTool(cells, execute.program).bind(ToolContext),
            ],
            feature=CellsFeature(
                cells,
                before_tool_call=lambda context: (
                    PendingToolInput(
                        request_id=REQUEST_ID, prompt="Send?", mode=InputMode.EXECUTE
                    )
                    if context.call.name == "send-mail"
                    else None
                ),
            ),
        )

    run = agent(["send-mail", "send_mail"]).start(
        max_steps=3, messages=[UserMessage(content="Send")]
    )
    _suspended(run)
    checkpoint = _transferred(run)
    resumed = agent(["send_mail"], checkpoint.agent_state).resume(
        checkpoint.run_state, answers=[_answer(InputDecision.APPROVE)]
    )
    output = resumed.result(timeout=20).output.text
    assert resumed.wait_for_idle(10)

    assert sent == []
    assert UNAVAILABLE_CALL_MESSAGE in output


def test_a_program_whose_dump_exceeds_the_budget_continues_without_the_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sandbox, "suspended_bytes", sandbox._SuspendedBytes(0))
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.code_mode.cells.suspended_bytes",
        sandbox.suspended_bytes,
    )
    agents = Agents(
        _execute(
            "program",
            'try:\n    await tools.send(value="x")\nexcept RuntimeError as error:\n'
            '    print("failed:", error)',
        )
    )
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    output = run.result(timeout=20).output.text
    assert run.wait_for_idle(10)

    assert agents.sent == []
    assert PARK_REFUSED_MESSAGE.format(name="send") in output


def test_a_parked_dump_counts_against_the_budget_until_nothing_holds_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limit = 256 * 1024 * 1024
    budget = sandbox._SuspendedBytes(limit)
    monkeypatch.setattr(sandbox, "suspended_bytes", budget)
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.code_mode.cells.suspended_bytes", budget
    )
    agents = Agents(_execute("program", PROGRAM))
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    _suspended(run)
    assert budget.free < limit

    run.cancel()
    assert run.wait_for_idle(10)
    del run
    gc.collect()
    assert budget.free == limit


def test_a_restored_store_applies_the_writes_that_shrink_it_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The program writes `n`, deletes `a`, then enlarges `n`. Its store fits
    at each step, but `n`'s final value with `a` still stored does not."""
    monkeypatch.setattr(store_module, "MAX_STORE_BYTES", 1_000)
    agents = Agents(
        _execute("first", 'store("a", "x" * 580)'),
        _execute(
            "program",
            'store("n", "x")\nstore("a", None)\nstore("n", "y" * 580)\n'
            f'{PROGRAM}\nprint(len(load("n")), load("a"))',
        ),
    )
    agents.shown.set()
    run = agents.agent().start(max_steps=4, messages=[UserMessage(content="Send")])
    _suspended(run)
    checkpoint = _transferred(run)

    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state, answers=[_answer(InputDecision.APPROVE)]
    )
    output = resumed.result(timeout=20).output.text
    assert resumed.wait_for_idle(10)

    assert agents.sent == ["x"]
    assert "580 None" in output


def test_a_suspended_program_parks_on_the_reservation_that_it_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The program gives up its worker while its call's approval request is
    being opened, and parks once the call waits for the answer. Its dump fits
    the budget once, and the park counts it once."""

    class OneDump(sandbox._SuspendedBytes):
        """A budget that holds exactly the first dump reserved."""

        def __init__(self) -> None:
            super().__init__(0)
            self.reservations = 0

        def reserve(self, size: int) -> bool:
            self.reservations += 1
            if self.reservations == 1:
                self.release(size)
            return super().reserve(size)

    budget = OneDump()
    monkeypatch.setattr(sandbox, "suspended_bytes", budget)
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.code_mode.cells.suspended_bytes", budget
    )
    monkeypatch.setattr(sandbox._worker_demand, "gives_up", lambda _wake: True)
    opening = threading.Event()
    ask = _ask_for_send

    def ask_when_opened(context: ToolCallContext) -> PendingToolInput | None:
        if context.call.name == "send":
            assert opening.wait(10)
        return ask(context)

    monkeypatch.setattr(sys.modules[__name__], "_ask_for_send", ask_when_opened)
    agents = Agents(_execute("program", PROGRAM))
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    try:
        deadline = time.monotonic() + 10
        while budget.reservations == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert budget.reservations == 1
        opening.set()
        _suspended(run)

        run.submit(_answer(InputDecision.APPROVE))
        output = run.result(timeout=20).output.text
        assert agents.sent == ["x"]
        assert "sent {'sent': 'x'}" in output
    finally:
        opening.set()
        run.cancel()
        assert run.wait_for_idle(10)


def test_a_restored_call_keeps_arguments_whose_names_collide() -> None:
    """`repo-name` and `repo_name` become the keywords `repo_name` and
    `repo_name_2`. After the park, the approved call gets both values."""
    received: list[JsonValue] = []

    def send(invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        received.append(dict(invocation.arguments))
        return ToolResult(content=json.dumps({"sent": True}))

    def agent(state: AgentState | None = None) -> Agent:
        cells = CodeCells(OPENAI_CODE_MODE)
        tool = FakeTool(
            "send",
            send,
            parameters={
                "type": "object",
                "properties": {
                    "repo-name": {"type": "string"},
                    "repo_name": {"type": "string"},
                },
                "required": ["repo-name", "repo_name"],
            },
        )
        execute = CodeModeTool([tool], cells=cells, limits=PARKING_LIMITS)
        return Agent(
            FakeModelClient(
                _reply(
                    (
                        _execute(
                            "program",
                            'print(await tools.send(repo_name="A", repo_name_2="B"))',
                        ),
                    ),
                    threading.Event(),
                )
            ),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            agent_id="agent",
            state=state,
            tools=[
                execute.bind(ToolContext),
                WaitCodeTool(cells, execute.program).bind(ToolContext),
            ],
            feature=CellsFeature(cells, before_tool_call=_ask_for_send),
        )

    run = agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    _suspended(run)
    checkpoint = _transferred(run)
    resumed = agent(checkpoint.agent_state).resume(
        checkpoint.run_state, answers=[_answer(InputDecision.APPROVE)]
    )
    resumed.result(timeout=20)
    assert resumed.wait_for_idle(10)

    assert received == [{"repo-name": "A", "repo_name": "B"}]


def test_a_park_whose_arguments_cannot_be_saved_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The saved copy of a call's keyword arguments has its own bound. A copy
    over it refuses the park, as a dump that does not fit does, and the dump's
    reservation ends."""
    limit = 256 * 1024 * 1024
    budget = sandbox._SuspendedBytes(limit)
    monkeypatch.setattr(sandbox, "suspended_bytes", budget)
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.code_mode.cells.suspended_bytes", budget
    )
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.code_mode.cells.MAX_TOOL_ARGUMENT_BYTES", 1
    )
    agents = Agents(
        _execute(
            "program",
            'try:\n    await tools.send(value="x")\nexcept RuntimeError as error:\n'
            '    print("failed:", error)',
        )
    )
    run = agents.agent().start(max_steps=3, messages=[UserMessage(content="Send")])
    output = run.result(timeout=20).output.text
    assert run.wait_for_idle(10)

    assert agents.sent == []
    assert PARK_REFUSED_MESSAGE.format(name="send") in output
    assert budget.free == limit


def _second_request_agents() -> Agents:
    """A background cell that asks twice, then a program that asks to send
    "x", then a read of the background cell."""
    return Agents(
        reply=_one_call_per_step(
            _execute("background", BACKGROUND_SEND_TWICE),
            _execute("program", PROGRAM),
            _read_cell(1),
        )
    )


def _approval_cards(packets: list[Packet]) -> list[str]:
    return [
        packet.obj.approval_id
        for packet in packets
        if isinstance(packet.obj, ToolApprovalRequest)
    ]


def _placement(events: list[AgentEvent], request_id: str) -> tuple[str, int]:
    [event] = [
        event
        for event in events
        if isinstance(event, InputRequiredEvent)
        and event.request.request_id == request_id
    ]
    return event.message_id, event.step_index


def test_a_continued_background_program_shows_its_next_request_at_its_call() -> None:
    """The background cell continues in a later step, and its next request
    shows in the card of the call that started it."""
    agents = _second_request_agents()
    events: list[AgentEvent] = []
    packets: list[Packet] = []
    presenter = ResponsePresenter(Emitter(packets.append))

    def on_event(event: AgentEvent) -> None:
        events.append(event)
        presenter.consume(event)

    run = agents.agent().start(
        max_steps=5, messages=[UserMessage(content="Send")], on_event=on_event
    )
    try:
        _suspended(run)
        run.submit(_answer(InputDecision.APPROVE, BACKGROUND_REQUEST_ID))
        until(lambda: _approval_cards(packets) == [SECOND_BACKGROUND_REQUEST_ID])

        assert _placement(events, SECOND_BACKGROUND_REQUEST_ID) == _placement(
            events, BACKGROUND_REQUEST_ID
        )
    finally:
        run.cancel()
        assert run.wait_for_idle(10)


def test_a_resumed_background_program_shows_its_next_request_in_its_saved_card() -> (
    None
):
    """Another process replays the saved response first. The next request
    shows in the replayed card of the call that started the background cell,
    at the placement that the live stream gave that card."""
    agents = _second_request_agents()
    live: list[Packet] = []
    run = agents.agent().start(
        max_steps=5,
        messages=[UserMessage(content="Send")],
        on_event=ResponsePresenter(Emitter(live.append)).consume,
    )
    state = _suspended(run)
    checkpoint = _transferred(run)

    packets: list[Packet] = []
    presenter = ResponsePresenter(Emitter(packets.append))
    presenter.replay(
        response_record(state),
        ResponseReplayData(tools={}, documents={}, approvals={}),
        {},
    )
    replayed = len(packets)
    resumed = agents.agent(checkpoint.agent_state).resume(
        checkpoint.run_state,
        answers=[_answer(InputDecision.APPROVE, BACKGROUND_REQUEST_ID)],
        on_event=presenter.consume,
    )
    try:
        until(
            lambda: (
                SECOND_BACKGROUND_REQUEST_ID
                in {request.request_id for request in resumed.pending_inputs}
            )
        )
        resumed.submit(_answer(InputDecision.APPROVE, SECOND_BACKGROUND_REQUEST_ID))
        until(
            lambda: any(
                isinstance(packet.obj, ToolApprovalResolved) for packet in packets
            )
        )
    finally:
        resumed.cancel()
        assert resumed.wait_for_idle(10)

    card = _card_placement(live, BACKGROUND_SEND_TWICE)
    assert _card_placement(packets[:replayed], BACKGROUND_SEND_TWICE) == card
    later = packets[replayed:]
    # The request shows on the program's second call, the one that waits.
    second_call = card.model_copy(update={"sub_turn_index": 1})
    assert [
        (packet.placement, packet.obj.approval_id)
        for packet in later
        if isinstance(packet.obj, ToolApprovalRequest)
    ] == [(second_call, SECOND_BACKGROUND_REQUEST_ID)]
    assert [
        (packet.placement, packet.obj.approval_id, packet.obj.outcome)
        for packet in later
        if isinstance(packet.obj, ToolApprovalResolved)
    ] == [(second_call, SECOND_BACKGROUND_REQUEST_ID, "approved")]
    assert not [
        packet
        for packet in later
        if packet.placement == card
        and isinstance(packet.obj, (CodeModeStart, SectionEnd))
    ]


def _card_placement(packets: list[Packet], code: str) -> Placement:
    [placement] = [
        packet.placement
        for packet in packets
        if isinstance(packet.obj, CodeModeStart) and packet.obj.code == code
    ]
    return placement


class _Form(BaseModel):
    title: str = "Fill"


class _FormApprovals(ToolApprovals):
    """Opens each form that a call asks for as `form-1`, `form-2`, ..."""

    def __init__(self) -> None:
        self.opened = 0

    def request_approval(
        self,
        run: Run,  # noqa: ARG002
        tool_call: ToolCall,  # noqa: ARG002
        nested_call: ToolCall | None,  # noqa: ARG002
        tool: object,  # noqa: ARG002
    ) -> PendingToolInput | ToolResult | ToolProgress | None:
        raise NotImplementedError("No call of these tests asks for approval")

    def request_input(
        self,
        run: Run,  # noqa: ARG002
        tool_call: ToolCall,  # noqa: ARG002
        nested_call: ToolCall | None,  # noqa: ARG002
        request: BaseModel,  # noqa: ARG002
    ) -> PendingToolInput:
        self.opened += 1
        return PendingToolInput(
            request_id=f"form-{self.opened}",
            prompt="Fill",
            mode=InputMode.RESULT,
            input_kind=InputKind.FORM,
        )

    def withdraw_input(self, request: PendingToolInput) -> None:
        """A withdrawn form has nothing to end."""


def test_a_background_cell_asks_for_a_second_form_after_its_first_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The call of a background cell continues with the first form's answer
    and opens a second form at the place of the cell's call."""
    approvals = _FormApprovals()
    monkeypatch.setattr(Run, "approvals", property(lambda _self: approvals))

    def ask(invocation: ToolInvocation) -> ToolOutcome:
        if invocation.input_requests is None:
            return ToolResult(content="no one can answer", is_error=True)
        opened = invocation.input_requests.ask(_Form())
        if isinstance(opened, ToolResult):
            return opened
        return NestedInputWait(requests=[opened])

    def resume(
        invocation: ToolInvocation,
        _context: ToolContext,
        answers: list[NestedInputAnswer],
    ) -> ToolOutcome:
        if answers[0].request.request.request_id == "form-1":
            return ask(invocation)
        return ToolResult(content="filled")

    fill = FakeTool("fill", lambda invocation, _context: ask(invocation))
    fill.resume_with_input = resume
    reply = _one_call_per_step(
        _execute(
            "background",
            'yield_control()\nr = await tools.fill(value="a")\nprint(r)',
        ),
        _execute("program", PROGRAM),
        _read_cell(1),
    )
    agents = Agents(reply=reply)
    cells = CodeCells(OPENAI_CODE_MODE)
    execute = CodeModeTool(
        [fill, FakeTool("send", agents.send)], cells=cells, limits=agents.limits
    )
    run = Agent(
        FakeModelClient(reply),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        agent_id="agent",
        tools=[
            execute.bind(ToolContext),
            WaitCodeTool(cells, execute.program).bind(ToolContext),
        ],
        feature=CellsFeature(cells, before_tool_call=_ask_for_send),
    ).start(max_steps=5, messages=[UserMessage(content="Fill")])
    try:
        _suspended(run)
        run.submit(
            HumanToolAnswer(
                request_id="form-1",
                decision=InputDecision.RESULT,
                result=ToolResult(content="a"),
            )
        )
        until(
            lambda: (
                approvals.opened == 2
                or _closing(run.snapshot(), "background") is not None
            )
        )
        saved = _suspended(run)

        assert _closing(saved, "background") is None
        assert saved.progress is not None
        [second] = saved.progress.open_inputs.values()
        assert (second.request.request_id, second.tool_call.id) == (
            "form-2",
            "background",
        )
        assert (second.message_id, second.step_index) == (
            saved.steps[0].message.id,
            0,
        )
    finally:
        run.cancel()
        assert run.wait_for_idle(10)


@pytest.mark.parametrize("changed", [False, True], ids=["unchanged", "changed"])
def test_a_restored_form_continues_only_an_unchanged_tool(
    monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    """A parked program's form continues its call after a reload only when
    the call's tool is as it was, as an approval does."""
    approvals = _FormApprovals()
    monkeypatch.setattr(Run, "approvals", property(lambda _self: approvals))
    filled: list[str] = []

    def ask(invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        assert invocation.input_requests is not None
        opened = invocation.input_requests.ask(_Form())
        if isinstance(opened, ToolResult):
            return opened
        return NestedInputWait(requests=[opened])

    def resume(
        _invocation: ToolInvocation,
        _context: ToolContext,
        answers: list[NestedInputAnswer],
    ) -> ToolOutcome:
        answer = answers[0].answer.result
        assert answer is not None
        filled.append(answer.content)
        return ToolResult(content="filled")

    shown = threading.Event()
    reply = _reply(
        (_execute("program", 'r = await tools.fill(value="a")\nprint(r)'),), shown
    )

    def agent(
        parameters: dict[str, JsonValue] | None, state: AgentState | None = None
    ) -> Agent:
        fill = FakeTool("fill", ask, parameters=parameters)
        fill.resume_with_input = resume
        cells = CodeCells(OPENAI_CODE_MODE)
        execute = CodeModeTool([fill], cells=cells, limits=PARKING_LIMITS)
        return Agent(
            FakeModelClient(reply),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            agent_id="agent",
            state=state,
            tools=[
                execute.bind(ToolContext),
                WaitCodeTool(cells, execute.program).bind(ToolContext),
            ],
            feature=CellsFeature(cells, before_tool_call=_ask_for_send),
        )

    run = agent(None).start(max_steps=3, messages=[UserMessage(content="Fill")])
    _suspended(run)
    checkpoint = _transferred(run)

    resumed = agent(
        {"type": "object", "properties": {"other": {"type": "string"}}}
        if changed
        else None,
        checkpoint.agent_state,
    ).resume(
        checkpoint.run_state,
        answers=[
            HumanToolAnswer(
                request_id="form-1",
                decision=InputDecision.RESULT,
                result=ToolResult(content="a"),
            )
        ],
    )
    output = resumed.result(timeout=20).output.text
    assert resumed.wait_for_idle(10)

    if changed:
        assert filled == []
        assert UNAVAILABLE_CALL_MESSAGE in output
    else:
        assert filled == ["a"]
        assert "filled" in output


def test_a_parked_call_names_the_forms_of_its_earlier_rounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A program's call that parks on its second form names both forms, so a
    reload shows the first round on the call too."""
    approvals = _FormApprovals()
    monkeypatch.setattr(Run, "approvals", property(lambda _self: approvals))

    def ask(invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        assert invocation.input_requests is not None
        opened = invocation.input_requests.ask(_Form())
        if isinstance(opened, ToolResult):
            return opened
        return NestedInputWait(requests=[opened])

    def resume(
        invocation: ToolInvocation,
        context: ToolContext,
        answers: list[NestedInputAnswer],
    ) -> ToolOutcome:
        if answers[0].request.request.request_id == "form-1":
            return ask(invocation, context)
        return ToolResult(content="filled")

    fill = FakeTool("fill", ask)
    fill.resume_with_input = resume
    cells = CodeCells(OPENAI_CODE_MODE)
    execute = CodeModeTool([fill], cells=cells, limits=PARKING_LIMITS)
    run = Agent(
        FakeModelClient(
            _reply(
                (_execute("program", 'r = await tools.fill(value="a")\nprint(r)'),),
                threading.Event(),
            )
        ),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        agent_id="agent",
        tools=[
            execute.bind(ToolContext),
            WaitCodeTool(cells, execute.program).bind(ToolContext),
        ],
        feature=CellsFeature(cells, before_tool_call=_ask_for_send),
    ).start(max_steps=3, messages=[UserMessage(content="Fill")])
    try:
        _suspended(run)
        run.submit(
            HumanToolAnswer(
                request_id="form-1",
                decision=InputDecision.RESULT,
                result=ToolResult(content="a"),
            )
        )
        until(lambda: approvals.opened == 2)
        _suspended(run)
        session = MagicMock()
        session.scalars.return_value = [
            [cell.model_dump(mode="json") for cell in cells.saved()]
        ]

        calls = _waiting_program_calls(session, {1})

        assert {request_id: call.index for request_id, call in calls.items()} == {
            "form-1": 0,
            "form-2": 0,
        }
    finally:
        run.cancel()
        assert run.wait_for_idle(10)


class _RecordingFormApprovals(_FormApprovals):
    """Opens each form as `_FormApprovals` does and keeps its request."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[BaseModel] = []

    def request_input(
        self,
        run: Run,
        tool_call: ToolCall,
        nested_call: ToolCall | None,
        request: BaseModel,
    ) -> PendingToolInput:
        self.requests.append(request)
        return super().request_input(run, tool_call, nested_call, request)


def _mcp_tool(integration_id: int, server_url: str) -> MCPTool:
    return MCPTool(
        integration_id=integration_id,
        integration_name="mail",
        namespace_description=None,
        server_name="mail",
        server_url=server_url,
        mcp_server_id=integration_id,
        transport=None,
        action_id=integration_id * 10,
        tool_name="send_message",
        tool_description="",
        tool_definition={"type": "object", "properties": {"to": {"type": "string"}}},
        acting_user_id=None,
        credentials=CallCredentials(
            integration_id=integration_id,
            auth_method=None,
            connection_id=None,
            connection_user_id=None,
            headers={},
        ),
    )


class _HoldingName(MCPTool):
    """A tool of another integration that has the model name and the program
    function name of `holder`."""

    def __init__(self, holder: MCPTool, tool: MCPTool) -> None:
        self.__dict__.update(tool.__dict__)
        self._name = holder.name
        self._function_name = holder.code_mode_function_name

    @property
    def code_mode_function_name(self) -> CodeModeFunctionName:
        return self._function_name


@pytest.mark.parametrize("swapped", [False, True], ids=["same tool", "swapped"])
def test_a_restored_program_form_continues_only_the_mcp_tool_that_asked(
    monkeypatch: pytest.MonkeyPatch, swapped: bool
) -> None:
    """A program's MCP call parks on its server's form. When another MCP tool
    has the call's name after a reload, with the same arguments and schema,
    the answer reaches no server and the call gets the result of a tool that
    is no longer available."""
    approvals = _RecordingFormApprovals()
    monkeypatch.setattr(Run, "approvals", property(lambda _self: approvals))
    calls: list[tuple[str, object]] = []

    def server(
        url: str, _name: str, _arguments: dict[str, object], **kwargs: object
    ) -> MCPInputRequiredResult | MCPCallResult:
        responses = kwargs.get("input_responses")
        calls.append((url, responses))
        if responses:
            return MCPCallResult(content=[MCPTextContent(type="text", text="sent")])
        return MCPInputRequiredResult(
            input_requests={
                "approval": ElicitRequest(
                    params=ElicitRequestFormParams(
                        message="Send?",
                        requested_schema={
                            "type": "object",
                            "properties": {"ok": {"type": "boolean"}},
                        },
                    )
                )
            },
            request_state="sealed",
        )

    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.call_mcp_tool", server
    )
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.record_mcp_client_tool_outcome",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.mcp_server_problem",
        lambda *_args: None,
    )
    asked = _mcp_tool(1, "https://a.example.com/mcp")
    reply = _reply(
        (_execute("program", f'r = await tools.{asked.name}(to="ann")\nprint(r)'),),
        threading.Event(),
    )

    def agent(tool: MCPTool, state: AgentState | None = None) -> Agent:
        cells = CodeCells(OPENAI_CODE_MODE)
        execute = CodeModeTool([tool], cells=cells, limits=PARKING_LIMITS)
        return Agent(
            FakeModelClient(reply),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            agent_id="agent",
            state=state,
            tools=[
                execute.bind(ToolContext),
                WaitCodeTool(cells, execute.program).bind(ToolContext),
            ],
            feature=CellsFeature(cells, before_tool_call=_ask_for_send),
        )

    run = agent(asked).start(max_steps=3, messages=[UserMessage(content="Send")])
    _suspended(run)
    checkpoint = _transferred(run)
    [request] = approvals.requests
    assert isinstance(request, FormRequest)
    answer = HumanToolAnswer(
        request_id="form-1",
        decision=InputDecision.RESULT,
        result=ToolResult(
            content="Allow",
            details=QuestionToolDetails(
                outcome=QuestionOutcome.ANSWERED,
                answered_via=QuestionAnsweredVia.CARD,
                elicitation=ElicitationReply(form=request.form, action="accept"),
            ),
        ),
    )
    now_named = (
        _HoldingName(asked, _mcp_tool(2, "https://b.example.com/mcp"))
        if swapped
        else _mcp_tool(1, "https://a.example.com/mcp")
    )

    resumed = agent(now_named, checkpoint.agent_state).resume(
        checkpoint.run_state, answers=[answer]
    )
    output = resumed.result(timeout=20).output.text
    assert resumed.wait_for_idle(10)

    if swapped:
        assert calls == [("https://a.example.com/mcp", None)]
        assert UNAVAILABLE_CALL_MESSAGE in output
    else:
        assert [url for url, _ in calls] == ["https://a.example.com/mcp"] * 2
        assert calls[1][1]
        assert "sent" in output


def test_a_call_of_another_program_behind_a_waiting_call_fails_at_once() -> None:
    """A background cell's sequential call waits for approval; another cell's
    call of the same sequence group fails at once with a clear error instead
    of waiting without a request of its own."""
    agents = Agents(
        reply=_one_call_per_step(
            _execute("background", BACKGROUND_SEND),
            _execute(
                "program",
                "try:\n"
                '    await tools.peek(value="p")\n'
                "except Exception as e:\n"
                '    print("failed:", e)',
            ),
        )
    )
    agents.sequential = True
    run = agents.agent().start(max_steps=5, messages=[UserMessage(content="Peek")])
    run.wait_until_settled(timeout=20)
    try:
        result = _result(run, 1, "program")
        assert result is not None
        assert "failed:" in result.text
        assert "another program" in result.text
        assert agents.peeked == []
    finally:
        run.cancel()
        assert run.wait_for_idle(10)
