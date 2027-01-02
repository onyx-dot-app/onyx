"""The normalized model adapter works without Onyx chat types."""

import threading
from collections.abc import Generator, Iterator
from typing import override

import pytest

from onyx.agents.events import AgentEvent
from onyx.agents.models import PreparedStep, RunStatus
from onyx.agents.runtime import Agent, RunFailed
from onyx.agents.tools import AgentTool
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.llm.interfaces import GenerationContext
from onyx.llm.model_request import ToolMessage
from onyx.llm.model_response import (
    ChatCompletionDeltaToolCall,
    Delta,
    MessageAccumulator,
    ModelResponseStream,
    ResponseFunctionCall,
    StreamingChoice,
    recover_tool_calls,
)
from onyx.llm.models import (
    AssistantMessage,
    GenerationEvent,
    GenerationOptions,
    GenerationRequest,
    TextDeltaEvent,
    ToolCallDeltaEvent,
    ToolCallStartEvent,
    ToolChoiceOptions,
    ToolDefinition,
    ToolResult,
    ToolResultMessage,
    UserMessage,
)
from onyx.tracing.flows import LLMFlow
from tests.unit.onyx.agents.fakes import FakeModelClient, ScriptedLLM


def test_agent_rejects_context_without_operation_tag() -> None:
    llm = FakeModelClient(lambda *_: AssistantMessage())
    with pytest.raises(ValueError, match="LLMFlow"):
        Agent(llm, generation_context=GenerationContext())


def test_agent_passes_operation_tag_to_model() -> None:
    flows: list[LLMFlow | None] = []

    class TaggedModel(FakeModelClient):
        def stream(
            self, request: GenerationRequest, context: GenerationContext | None = None
        ) -> Generator[GenerationEvent, None, None]:
            assert context is not None
            flows.append(context.flow)
            yield from super().stream(request, context)

    run = Agent(
        TaggedModel(lambda *_: AssistantMessage()),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
    ).start(max_steps=1, background=False)
    assert run.result().stop_reason == RunStatus.COMPLETE
    assert flows == [LLMFlow.CHAT_RESPONSE]


def tool() -> AgentTool:
    return AgentTool(
        definition=ToolDefinition(
            name="echo", description="Echo", parameters={"type": "object"}
        ),
        execute=lambda invocation: ToolResult(
            content=str(invocation.arguments["value"])
        ),
    )


def test_model_and_agent_share_transcript_and_stream_events() -> None:
    llm = ScriptedLLM(
        [
            Delta(
                tool_calls=[
                    ChatCompletionDeltaToolCall(
                        index=0,
                        id="call",
                        function=ResponseFunctionCall(
                            name="echo", arguments='{"value":3}'
                        ),
                    )
                ]
            ),
            Delta(content="done"),
        ]
    )
    agent = Agent(
        llm,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=[tool()],
    )
    events: list[AgentEvent] = []
    run = agent.start(
        messages=[UserMessage(content="Echo 3")], max_steps=2, on_event=events.append
    )
    result = run.result()
    assert run.wait_for_idle(2)
    assert result.output.text == "done"
    assert isinstance(llm.requests[-1]["prompt"][-1], ToolMessage)
    assert llm.requests[-1]["prompt"][-1].content == "3"
    assert len([event for event in events if event.type == "message_update"]) >= 2
    assert len([event for event in events if event.type == "message_start"]) == 2
    assert len([event for event in events if event.type == "message_end"]) == 2
    assert all(
        event.generation_event.type not in {"start", "done", "error"}
        for event in events
        if event.type == "message_update"
    )


@pytest.mark.parametrize("cancelled", [False, True])
def test_partial_message_closes_before_run_completion(cancelled: bool) -> None:
    signal = CancellationSignal()

    class InterruptedModel(FakeModelClient):
        def stream(
            self, request: GenerationRequest, context: GenerationContext | None = None
        ) -> Generator[GenerationEvent, None, None]:
            assert not request.messages
            assert context is not None and context.cancellation is not None
            assert context.cancellation is not signal
            yield TextDeltaEvent(content_index=0, text="Partial output")
            if cancelled:
                signal.cancel()
                context.cancellation.check()
            raise ValueError("Provider disconnected")

    events: list[AgentEvent] = []
    run = Agent(
        InterruptedModel(lambda _request, _signal: AssistantMessage()),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
    ).start(max_steps=1, cancellation=signal, on_event=events.append)
    with pytest.raises(AgentCancelled if cancelled else RunFailed):
        run.result()
    assert run.wait_for_idle(2)
    assert signal.cancelled == cancelled
    ends = [event for event in events if event.type == "message_end"]
    assert len(ends) == 1
    terminal = ends[0]
    assert terminal.status == (RunStatus.CANCELLED if cancelled else RunStatus.ERROR)
    saved_message = run.snapshot().messages[0]
    assert isinstance(saved_message, AssistantMessage)
    assert terminal.message.text == saved_message.text == "Partial output"
    assert terminal.message_id == saved_message.id
    assert events.index(terminal) < next(
        index for index, event in enumerate(events) if event.type == "agent_end"
    )


def test_model_event_rechecks_cancellation_before_recording(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pause_next_check = threading.Event()
    check_passed = threading.Event()
    continue_check = threading.Event()

    class PausingSignal(CancellationSignal):
        @override
        def check(self) -> None:
            super().check()
            if pause_next_check.is_set():
                pause_next_check.clear()
                check_passed.set()
                assert continue_check.wait(5)

    class StreamingModel(FakeModelClient):
        @override
        def stream(
            self, request: GenerationRequest, context: GenerationContext | None = None
        ) -> Generator[GenerationEvent, None, None]:
            yield TextDeltaEvent(content_index=0, text="Accepted")
            pause_next_check.set()
            yield TextDeltaEvent(content_index=0, text=" late output")

    events: list[AgentEvent] = []
    signal = CancellationSignal()
    monkeypatch.setattr("onyx.agents.runtime.CancellationSignal", PausingSignal)
    run = Agent(
        StreamingModel(lambda *_: AssistantMessage()),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
    ).start(max_steps=1, cancellation=signal, on_event=events.append)
    try:
        assert check_passed.wait(2)
        with run.execution_lock:
            signal.cancel()
            continue_check.set()
        with pytest.raises(AgentCancelled):
            run.result(2)
        assert run.wait_for_idle(2)
        assert run.snapshot().messages[0].text == "Accepted"
        text_updates = [
            event.generation_event.text
            for event in events
            if event.type == "message_update"
            and isinstance(event.generation_event, TextDeltaEvent)
        ]
        assert text_updates == ["Accepted"]
    finally:
        continue_check.set()
        run.cancel()
        assert run.wait_for_idle(2)


def test_cancelled_argument_stream_retains_partial_snapshot_without_executing() -> None:
    reached_partial = threading.Event()
    resume = threading.Event()
    continued = threading.Event()
    stop_read = threading.Event()
    executed: list[str] = []

    class InterruptedModel(FakeModelClient):
        @override
        def stream(
            self, request: GenerationRequest, context: GenerationContext | None = None
        ) -> Generator[GenerationEvent, None, None]:
            assert context is not None and context.cancellation is not None
            yield ToolCallStartEvent(
                content_index=0, tool_call_id="call", tool_name="echo"
            )
            yield ToolCallDeltaEvent(content_index=0, arguments_delta='{"value":"par')
            reached_partial.set()
            assert resume.wait(5)
            yield ToolCallDeltaEvent(content_index=0, arguments_delta='tial"}')
            continued.set()
            assert stop_read.wait(5)
            context.cancellation.check()

    echo = AgentTool(
        definition=ToolDefinition(name="echo", description="Echo", parameters={}),
        execute=lambda invocation: (
            executed.append(invocation.call_id) or ToolResult(content="executed")
        ),
    )
    run = Agent(
        InterruptedModel(lambda _request, _signal: AssistantMessage()),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=[echo],
    ).start(max_steps=2)
    try:
        assert reached_partial.wait(5)
        saved = run.snapshot()
        assert saved.steps[0].message.tool_calls[0].raw_arguments == '{"value":"par'
        resume.set()
        assert continued.wait(5)
        run.cancel()
        stop_read.set()
        with pytest.raises(AgentCancelled):
            run.result()
        assert run.wait_for_idle(5)
        interrupted = run.snapshot().steps[0].message.tool_calls[0]
        assert interrupted.id == "call"
        assert interrupted.raw_arguments == '{"value":"partial"}'
        assert interrupted.arguments == {}
        assert not interrupted.arguments_complete
        assert saved.steps[0].message.tool_calls[0].raw_arguments == '{"value":"par'
        assert not executed
    finally:
        resume.set()
        stop_read.set()
        run.cancel()
        assert run.wait_for_idle(5)


def test_tool_recovery_happens_before_events() -> None:
    llm = ScriptedLLM(
        [
            Delta(content='{"name":"echo","arguments":{"value":"recovered"}}'),
            Delta(content="done"),
        ]
    )
    agent = Agent(
        llm,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=[tool()],
        options=GenerationOptions(tool_choice=ToolChoiceOptions.REQUIRED),
    )
    events: list[AgentEvent] = []
    run = agent.start(max_steps=2, on_event=events.append)
    run.result()
    assert run.wait_for_idle(2)
    response = agent.state.messages[1]
    assert isinstance(response, ToolResultMessage) and response.content == "recovered"
    first = next(
        event.generation_event for event in events if event.type == "message_update"
    )
    assert first is not None
    tool_event = next(
        event.generation_event
        for event in events
        if event.type == "message_update"
        and isinstance(event.generation_event, ToolCallStartEvent)
    )
    assert isinstance(tool_event, ToolCallStartEvent)
    assert tool_event.tool_call_id == response.tool_call_id


def test_native_calls_keep_precedence_and_missing_id_is_stable() -> None:
    def chunks() -> Iterator[ModelResponseStream]:
        for arguments in ['{"value":', "3}"]:
            yield ModelResponseStream(
                id="m",
                created="1",
                choice=StreamingChoice(
                    delta=Delta(
                        tool_calls=[
                            ChatCompletionDeltaToolCall(
                                index=0,
                                function=ResponseFunctionCall(
                                    name="echo" if arguments.startswith("{") else None,
                                    arguments=arguments,
                                ),
                            )
                        ]
                    )
                ),
            )

    accumulator = MessageAccumulator()
    events = list(
        accumulator.consume(
            chunks(), PreparedStep().generation_request([], tools=[tool().definition])
        )
    )
    starts = [event for event in events if isinstance(event, ToolCallStartEvent)]
    assert len(starts) == 1 and starts[0].tool_call_id
    assert accumulator.message.tool_calls[0].id == starts[0].tool_call_id
    accumulator.finalize()
    assert accumulator.message.tool_calls[0].arguments == {"value": 3}


def test_model_honors_cancelled_signal() -> None:
    signal = CancellationSignal()
    signal.cancel()
    llm = ScriptedLLM([])

    with pytest.raises(AgentCancelled):
        Agent(
            llm, generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE)
        ).start(background=False, max_steps=1, cancellation=signal).result()
    assert not llm.requests


class TestToolRecovery:
    def context(
        self, choice: ToolChoiceOptions = ToolChoiceOptions.REQUIRED
    ) -> GenerationRequest:
        return PreparedStep(
            options=GenerationOptions(tool_choice=choice)
        ).generation_request([], tools=[tool().definition])

    def test_recovery_is_independent_across_generations(self) -> None:
        from onyx.llm.models import AssistantMessage, TextContent, ToolCall

        native = AssistantMessage(
            content=[ToolCall(id="native", name="echo", arguments={"value": 1})]
        )
        assert recover_tool_calls(native, self.context()) is native
        missing = AssistantMessage(content=[TextContent(text="no payload")])
        assert recover_tool_calls(missing, self.context()) is missing
        payload = AssistantMessage(
            content=[TextContent(text='{"name":"echo","arguments":{"value":3}}')]
        )
        assert recover_tool_calls(payload, self.context()).tool_calls[0].arguments == {
            "value": 3
        }

    def test_reasoning_fallback_and_required_text(self) -> None:
        from onyx.llm.models import (
            AssistantMessage,
            TextContent,
            ThinkingContent,
        )

        for blocks in [
            [TextContent(text='{"name":"echo","arguments":{"value":3}}')],
            [
                ThinkingContent(text='{"name":"echo","arguments":{"value":3}}'),
                TextContent(text="Searching"),
            ],
        ]:
            result = recover_tool_calls(
                AssistantMessage(content=blocks), self.context()
            )
            assert result.tool_calls[0].arguments == {"value": 3}
            original = AssistantMessage(content=blocks)
            assert result.text == original.text
            assert result.thinking == original.thinking

    def test_auto_xml_and_disabled_tools(self) -> None:
        from onyx.llm.models import AssistantMessage, TextContent

        payload = AssistantMessage(
            content=[
                TextContent(
                    text='<function_calls><invoke name="echo"><parameter name="value">found</parameter></invoke></function_calls>'
                )
            ]
        )
        result = recover_tool_calls(payload, self.context(ToolChoiceOptions.AUTO))
        assert result.tool_calls[0].arguments == {"value": "found"}
        assert (
            recover_tool_calls(payload, self.context(ToolChoiceOptions.NONE)) is payload
        )
        prose = AssistantMessage(content=[TextContent(text="normal answer")])
        assert recover_tool_calls(prose, self.context(ToolChoiceOptions.AUTO)) is prose


def test_signed_thinking_survives_onyx_projection_and_details_serialize() -> None:
    from pydantic import BaseModel

    from onyx.llm.model_request import serialize_request
    from onyx.llm.models import (
        AssistantMessage,
        ThinkingBlock,
        ThinkingContent,
    )

    block = ThinkingBlock(thinking="reasoning", signature="signature")
    message = AssistantMessage(
        content=[ThinkingContent(text="reasoning", blocks=[block])]
    )
    history = [message]
    from onyx.llm.model_request import AssistantMessage as WireAssistantMessage

    wire_messages, _ = serialize_request(
        GenerationRequest(messages=history), ScriptedLLM([]).config
    )
    wire_message = wire_messages[0]
    assert isinstance(wire_message, WireAssistantMessage)
    assert wire_message.thinking_blocks == [block]

    class Details(BaseModel):
        source: str

    result = ToolResult(content="summary", details=Details(source="document"))
    assert result.model_dump()["details"] == {"source": "document"}


def test_local_stream_checks_cancellation_between_events() -> None:
    signal = CancellationSignal()
    client = FakeModelClient(lambda *_: AssistantMessage())
    events = client.stream(GenerationRequest(), GenerationContext(cancellation=signal))
    assert next(events).type == "start"
    signal.cancel()
    with pytest.raises(AgentCancelled):
        next(events)
