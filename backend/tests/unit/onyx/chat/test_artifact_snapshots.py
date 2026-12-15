"""Accepted artifacts survive cancellation of their parent or sibling operation."""

from queue import Queue
from threading import Event

import pytest

from onyx.agents.agent_coordination import AgentCoordinator
from onyx.agents.events import AgentEvent
from onyx.agents.runtime import Agent, Run
from onyx.agents.tools import AgentTool, ChildRunWait, ToolInvocation
from onyx.chat.emitter import Emitter
from onyx.chat.presentation import ResponsePresenter, project_response
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import AssistantMessage, ToolCall, ToolDefinition, ToolResult
from onyx.server.query_and_chat.streaming_models import Packet
from onyx.tools.models import LlmPythonExecutionResult, PythonExecutionFile
from onyx.tracing.flows import LLMFlow
from tests.unit.onyx.agents.fakes import FakeModelClient


@pytest.mark.parametrize("child_run", [False, True])
@pytest.mark.parametrize("render", [False, True])
def test_stop_preserves_accepted_file_and_unfinished_parent(
    child_run: bool, render: bool
) -> None:
    accepted = Event()
    waiting = Event()
    release = Event()
    generated = PythonExecutionFile(
        filename="result.csv", file_link="/files/result.csv"
    )

    def write(_invocation: ToolInvocation) -> ToolResult:
        return ToolResult(
            content="Created result.csv",
            details=LlmPythonExecutionResult(
                stdout="",
                stderr="",
                exit_code=0,
                timed_out=False,
                generated_files=[generated],
            ),
        )

    def wait(invocation: ToolInvocation) -> ToolResult:
        waiting.set()
        assert release.wait(5)
        invocation.cancellation.check()
        return ToolResult(content="Finished waiting")

    worker = Agent(
        FakeModelClient(
            lambda _request, _signal: AssistantMessage(
                content=[
                    ToolCall(id="file", name="write", arguments={}),
                    ToolCall(id="pending", name="wait", arguments={}),
                ]
            )
        ),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=[
            AgentTool(
                definition=ToolDefinition(name="write", description="", parameters={}),
                execute=write,
            ),
            AgentTool(
                definition=ToolDefinition(name="wait", description="", parameters={}),
                execute=wait,
            ),
        ],
    )

    def on_event(event: AgentEvent) -> None:
        if event.type == "tool_end" and event.tool_call.id == "file":
            accepted.set()

    if child_run:

        def research(invocation: ToolInvocation) -> ChildRunWait:
            submission = invocation.agents.spawn_agent(
                worker,
                name="research",
                description="Research",
                max_steps=1,
                messages=[],
            )
            return ChildRunWait(run_ids=[submission.run_id])

        agent = Agent(
            FakeModelClient(
                lambda _request, _signal: AssistantMessage(
                    content=[ToolCall(id="parent", name="research", arguments={})]
                )
            ),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            tools=[
                AgentTool(
                    definition=ToolDefinition(
                        name="research", description="", parameters={}
                    ),
                    execute=research,
                    result_from_children=lambda _invocation, children: ToolResult(
                        content=children[0].messages[-1].text
                    ),
                )
            ],
        )
    else:
        agent = worker
    signal = CancellationSignal()

    coordinator = AgentCoordinator() if child_run else None

    def exercise() -> Run:
        presenter = ResponsePresenter(Emitter(Queue[Packet]().put_nowait))

        def observe(event: AgentEvent) -> None:
            on_event(event)
            if render:
                presenter.consume(event)

        run = agent.start(
            max_steps=2, cancellation=signal, coordinator=coordinator, on_event=observe
        )
        try:
            # The parallel wait call must be running, or Stop skips it and the
            # run has nothing left to finish.
            assert accepted.wait(5) and waiting.wait(5)
            signal.cancel()
            with pytest.raises(AgentCancelled):
                run.result(timeout=2)
            assert not run.wait_for_idle(timeout=0)
        finally:
            release.set()
            assert run.wait_for_idle(timeout=3)
            if coordinator is not None:
                assert coordinator.close(timeout=3)
        return run

    run = exercise()
    for _ in range(2):
        snapshot = project_response(
            run.snapshot(),
            tool_ids={"write": 1, "wait": 2, "research": 7},
            registrations=coordinator.registrations() if coordinator else (),
        )
        assert snapshot.response is not None
        file_record = next(
            record for record in snapshot.tool_calls if record.tool_call_id == "file"
        )
        assert file_record.generated_files == [generated]
        assert file_record.tool_call_response == "Created result.csv"
        file_response = (
            snapshot.response.child_runs[0] if child_run else snapshot.response
        )
        file_result = file_response.steps[0].tools["file"].result
        assert file_result is not None
        assert isinstance(file_result.details, LlmPythonExecutionResult)
        assert file_result.details.generated_files == [generated]
        if child_run:
            parent = next(
                record
                for record in snapshot.tool_calls
                if record.tool_call_id == "parent"
            )
            assert file_record.parent_execution_key == parent.execution_key
            assert parent.tool_call_response == ""
            assert snapshot.response.child_runs
        file_record.generated_files = []
        file_result.details.generated_files.clear()
