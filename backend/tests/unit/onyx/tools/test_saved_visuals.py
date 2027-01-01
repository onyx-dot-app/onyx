"""The visuals of saved chats: Onyx no longer offers the tools that drew them,
and a reload still renders their saved calls."""

import json

import pytest

from onyx.agents.events import (
    AgentEndEvent,
    MessageEndEvent,
    MessageStartEvent,
    MessageUpdateEvent,
)
from onyx.agents.models import ExecutionStatus, RunStatus, StepRecord
from onyx.chat.agent import ChatFeature
from onyx.chat.emitter import Emitter
from onyx.chat.models import (
    ResponseRecord,
)
from onyx.chat.presentation import ResponsePresenter, replay_response
from onyx.chat.renderer import (
    MAX_DISPLAYED_ARGUMENT_CHARS,
    ToolRenderer,
)
from onyx.file_store.models import ExtractedContextFiles
from onyx.llm.models import (
    AssistantMessage,
    ToolCall,
    ToolCallDeltaEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
    ToolResult,
)
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    CustomToolArgs,
    CustomToolDelta,
    CustomToolStart,
    Packet,
    SectionEnd,
    ShowWidgetStart,
    WidgetGuideStart,
)
from onyx.tools.constants import WIDGET_GUIDE_TOOL_NAMES
from tests.unit.onyx.agents.fakes import FakeModelClient

SVG = '<svg viewBox="0 0 10 10" role="img"><title>Dot</title><circle r="4"/></svg>'


@pytest.mark.parametrize("name", sorted(WIDGET_GUIDE_TOOL_NAMES))
def test_each_guide_name_renders_the_same_guide_step(name: str) -> None:
    call = ToolCall(id="g", name=name, arguments={"modules": ["chart"]})
    packets = ToolRenderer(call, Placement(turn_index=0)).complete(None)
    assert [packet.obj for packet in packets] == [
        WidgetGuideStart(modules=["chart"]),
        SectionEnd(),
    ]


def test_a_guide_call_with_null_modules_renders_the_guide_step() -> None:
    call = ToolCall(id="g", name="read_me", arguments={"modules": None})
    packets = ToolRenderer(call, Placement(turn_index=0)).complete(None)
    assert packets[0].obj == WidgetGuideStart(modules=[])


def test_a_complete_call_renders_the_whole_visual() -> None:
    call = ToolCall(
        id="w", name="show_widget", arguments={"title": "dot", "widget_code": SVG}
    )
    packets = ToolRenderer(call, Placement(turn_index=0)).complete(
        ToolResult(
            content="Shown to the user as `dot`. Continue the reply: say what it shows."
        )
    )
    assert [packet.obj for packet in packets] == [
        ShowWidgetStart(title="dot", widget_code=SVG, complete=True),
        SectionEnd(),
    ]


def test_a_stopped_call_renders_its_partial_code() -> None:
    raw = '{"title": "dot", "widget_code": "<svg viewBox'
    call = ToolCall(
        id="w",
        name="show_widget",
        arguments={},
        raw_arguments=raw,
        arguments_complete=False,
    )
    [start, end] = [
        packet.obj
        for packet in ToolRenderer(call, Placement(turn_index=0)).complete(None)
    ]
    assert start == ShowWidgetStart(
        title="dot", widget_code="<svg viewBox", complete=False
    )
    assert end == SectionEnd()


def test_a_refused_call_shows_its_error_and_only_the_start_of_its_code() -> None:
    code = "<div>" + "x" * 64 * 1024
    call = ToolCall(
        id="w",
        name="show_widget",
        arguments={"title": "Not Snake", "widget_code": code},
    )
    objects = [
        packet.obj
        for packet in ToolRenderer(call, Placement(turn_index=0)).complete(
            ToolResult(content="Use a snake_case title", is_error=True)
        )
    ]
    assert not any(isinstance(obj, ShowWidgetStart) for obj in objects)
    assert any(isinstance(obj, CustomToolStart) for obj in objects)
    [arguments] = [obj for obj in objects if isinstance(obj, CustomToolArgs)]
    shown = arguments.tool_args["widget_code"]
    assert shown.startswith("<div>x") and len(shown) < 2 * MAX_DISPLAYED_ARGUMENT_CHARS
    [delta] = [obj for obj in objects if isinstance(obj, CustomToolDelta)]
    assert delta.response_type == "error"


def test_a_call_whose_run_stopped_before_its_result_shows_stopped_live_and_on_reload() -> (
    None
):
    """The model finished the arguments, then the user stopped the run before
    the call ran: live and a reload both show the visual as stopped."""
    output: list[Packet] = []
    presenter = ResponsePresenter(Emitter(output.append))
    raw = json.dumps({"title": "dot", "widget_code": SVG})
    call = ToolCall(
        id="w",
        name="show_widget",
        arguments={"title": "dot", "widget_code": SVG},
        raw_arguments=raw,
    )
    message = AssistantMessage(id="m", content=[call])
    presenter.consume(MessageStartEvent(run_id="r", message_id="m", step_index=0))
    for update in (
        ToolCallStartEvent(content_index=0, tool_call_id="w", tool_name="show_widget"),
        ToolCallDeltaEvent(content_index=0, arguments_delta=raw),
        ToolCallEndEvent(content_index=0, tool_call=call),
    ):
        presenter.consume(
            MessageUpdateEvent(
                run_id="r", message_id="m", step_index=0, generation_event=update
            )
        )
    presenter.consume(
        MessageEndEvent(
            run_id="r",
            message_id="m",
            step_index=0,
            message=message,
            status=ExecutionStatus.CANCELLED,
        )
    )
    presenter.consume(AgentEndEvent(run_id="r", outcome=RunStatus.CANCELLED))
    replayed = replay_response(
        ResponseRecord(
            run_id="r",
            status=RunStatus.CANCELLED,
            steps=[
                StepRecord(message=message, generation_status=ExecutionStatus.CANCELLED)
            ],
        ),
        {},
        {},
        {},
    )
    stopped = ShowWidgetStart(title="dot", widget_code=SVG, complete=False)
    for packets in (output, replayed):
        assert [
            packet.obj for packet in packets if isinstance(packet.obj, ShowWidgetStart)
        ] == [stopped]


def test_the_short_result_is_not_shown_as_tool_output() -> None:
    call = ToolCall(
        id="w", name="show_widget", arguments={"title": "dot", "widget_code": SVG}
    )
    packets = ToolRenderer(call, Placement(turn_index=0)).complete(
        ToolResult(
            content="Shown to the user as `dot`. Continue the reply: say what it shows."
        )
    )
    assert not any(isinstance(packet.obj, CustomToolDelta) for packet in packets)


def test_a_call_that_the_agent_refused_shows_no_visual_live() -> None:
    """A model can repeat the call that an old chat holds."""
    call = ToolCall(
        id="w", name="show_widget", arguments={"title": "dot", "widget_code": SVG}
    )
    renderer = ToolRenderer(call, Placement(turn_index=0))
    packets = renderer.start() + renderer.complete(
        ToolResult(content="`show_widget` is not a tool in this chat.", is_error=True)
    )
    assert not any(isinstance(packet.obj, ShowWidgetStart) for packet in packets)


@pytest.mark.parametrize("name", ["show_widget", *sorted(WIDGET_GUIDE_TOOL_NAMES)])
def test_a_repeated_widget_call_points_to_answer_cards(name: str) -> None:
    feature = ChatFeature(
        messages=[],
        tools=[],
        custom_agent_prompt=None,
        base_system_prompt="",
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
        llm=FakeModelClient(lambda _r, _s: AssistantMessage()),
        renders_diagrams=True,
    )
    hint = feature._unknown_tool_hint(name)
    assert hint is not None and "```dil answer card" in hint
