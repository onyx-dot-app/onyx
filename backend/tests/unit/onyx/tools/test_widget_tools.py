"""The widget guide and show_widget: arguments, guide output, the names that
each tool family sees, code mode exposure, packets, and root-only use."""

import json
from unittest.mock import Mock

import pytest
from pydantic import JsonValue

from onyx.agents.events import (
    AgentEndEvent,
    MessageEndEvent,
    MessageStartEvent,
    MessageUpdateEvent,
)
from onyx.agents.models import ExecutionStatus, RunStatus, StepRecord
from onyx.agents.tools import ToolInvocation
from onyx.chat.agent import ChatFeature
from onyx.chat.emitter import Emitter
from onyx.chat.models import (
    ChatTurnSetup,
    MessageRendering,
    ResponseRecord,
    RunDocuments,
    SavedAgentContext,
)
from onyx.chat.presentation import ResponsePresenter, replay_response
from onyx.chat.renderer import (
    MAX_DISPLAYED_ARGUMENT_CHARS,
    MessageRenderer,
    ResponseLayout,
    ToolRenderer,
)
from onyx.chat.restoration import restore_subagent
from onyx.file_store.models import ExtractedContextFiles
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.interfaces import LLMUserIdentity
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import (
    AssistantMessage,
    ReasoningEffort,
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
    ToolCallArgumentDelta,
    WidgetGuideStart,
)
from onyx.tools.interface import Tool
from onyx.tools.models import CodeModeExposure, ToolContext
from onyx.tools.tool_implementations.code_mode.code_mode_tool import with_code_mode
from onyx.tools.tool_implementations.code_mode.shapes import CODE_MODE_SHAPES
from onyx.tools.tool_implementations.subagents.models import ChatConfiguration
from onyx.tools.tool_implementations.widgets.models import (
    MAX_WIDGET_CODE_BYTES,
    WIDGET_MODULES,
)
from onyx.tools.tool_implementations.widgets.shapes import (
    WIDGET_GUIDE_TOOL_NAMES,
    WIDGET_SHAPES,
)
from onyx.tools.tool_implementations.widgets.widget_tools import (
    WIDGET_GUIDANCE,
    WIDGET_GUIDANCE_PATH,
    ShowWidgetTool,
    WidgetGuideTool,
)
from tests.unit.onyx.agents.fakes import EchoTool, FakeModelClient

SVG = '<svg viewBox="0 0 10 10" role="img"><title>Dot</title><circle r="4"/></svg>'


def _widget_tools(family: ToolFamily) -> list[Tool]:
    shape = WIDGET_SHAPES[family]
    return [WidgetGuideTool(shape), ShowWidgetTool(shape)]


def _run(tool: Tool, arguments: dict[str, JsonValue]) -> ToolResult:
    result = tool.run(
        ToolInvocation(
            call_id="call",
            arguments=arguments,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        Mock(spec=ToolContext),
    )
    assert isinstance(result, ToolResult)
    return result


def _context_files() -> ExtractedContextFiles:
    return ExtractedContextFiles(
        file_texts=[],
        image_files=[],
        use_as_search_filter=False,
        total_token_count=0,
        file_metadata=[],
        uncapped_token_count=None,
    )


def _feature(family: ToolFamily, *, is_subagent: bool) -> ChatFeature:
    return ChatFeature(
        messages=[],
        tools=[EchoTool(), *_widget_tools(family)],
        custom_agent_prompt=None,
        base_system_prompt="",
        context_files=_context_files(),
        persona=None,
        user_memory_context=None,
        llm=FakeModelClient(lambda _r, _s: AssistantMessage(), family=family),
        is_subagent=is_subagent,
    )


# Arguments


def test_show_widget_accepts_a_title_and_code() -> None:
    shown = _run(
        ShowWidgetTool(WIDGET_SHAPES[ToolFamily.OPENAI]),
        {"title": "sales_by_region", "widget_code": SVG},
    )
    assert not shown.is_error
    assert (
        shown.text
        == "Shown to the user as `sales_by_region`. Continue the reply: say what it shows."
    )


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"title": "Sales by region", "widget_code": SVG}, "snake_case title"),
        ({"title": "1st_chart", "widget_code": SVG}, "snake_case title"),
        ({"title": "a" * 65, "widget_code": SVG}, "snake_case title"),
        ({"title": "chart", "widget_code": "  "}, "Give the SVG or HTML code"),
        (
            {"title": "chart", "widget_code": "<div>" + "é" * MAX_WIDGET_CODE_BYTES},
            "the limit is 64 KB",
        ),
    ],
)
def test_show_widget_refuses_bad_arguments_with_a_fix(
    arguments: dict[str, JsonValue], message: str
) -> None:
    result = _run(ShowWidgetTool(WIDGET_SHAPES[ToolFamily.OPENAI]), arguments)
    assert result.is_error
    assert message in result.text


# Guide output


def test_every_module_has_a_guidance_file_and_back() -> None:
    files = {path.stem for path in WIDGET_GUIDANCE_PATH.glob("*.md")}
    assert files == {"core", *WIDGET_MODULES}
    assert all(WIDGET_GUIDANCE[name] for name in files)


def test_guide_joins_core_and_modules_in_order_once() -> None:
    guide = WidgetGuideTool(WIDGET_SHAPES[ToolFamily.OPENAI])
    text = _run(guide, {"modules": ["elicitation", "chart", "elicitation"]}).text
    assert text == "\n\n".join(
        [
            WIDGET_GUIDANCE["core"],
            WIDGET_GUIDANCE["chart"],
            WIDGET_GUIDANCE["elicitation"],
        ]
    )


def test_guide_without_modules_lists_them() -> None:
    text = _run(WidgetGuideTool(WIDGET_SHAPES[ToolFamily.OPENAI]), {}).text
    assert text.startswith(WIDGET_GUIDANCE["core"] + "\n\n## Modules")
    assert all(f"`{module}`" in text for module in WIDGET_MODULES)
    assert WIDGET_GUIDANCE["chart"] not in text


# Names per family


@pytest.mark.parametrize("family", list(ToolFamily))
def test_each_family_sees_only_its_own_guide_name(family: ToolFamily) -> None:
    own = WIDGET_SHAPES[family].guide_name
    others = WIDGET_GUIDE_TOOL_NAMES - {own}
    definitions = json.dumps(
        [tool.tool_definition().model_dump() for tool in _widget_tools(family)]
    )
    assert own in definitions
    assert not any(other in definitions for other in others)
    guide_text = _run(
        WidgetGuideTool(WIDGET_SHAPES[family]),
        {"modules": list(WIDGET_MODULES)},
    ).text
    assert not any(name in guide_text for name in WIDGET_GUIDE_TOOL_NAMES)


@pytest.mark.parametrize("family", list(ToolFamily))
def test_descriptions_state_what_the_model_needs(family: ToolFamily) -> None:
    guide, show = (
        tool.tool_definition().model_dump() for tool in _widget_tools(family)
    )
    guide_text = json.dumps(guide)
    assert "internal setup step" in guide_text
    assert "without mentioning it to the user" in guide_text
    show_text = json.dumps(show)
    assert "scripts run after the code finishes streaming" in show_text
    assert "sendPrompt(text)" in show_text
    assert "background transparent" in show_text
    assert "q4_revenue_by_product_line" in show_text
    assert "download" not in show_text + guide_text


def test_families_differ_only_in_the_guide_name() -> None:
    assert {shape.guide_name for shape in WIDGET_SHAPES.values()} == {
        "read_me",
        "read_widget_guide",
    }
    claude, openai = (_widget_tools(family) for family in ToolFamily)
    for claude_tool, openai_tool in zip(claude, openai, strict=True):
        assert (
            claude_tool.tool_definition().parameters
            == openai_tool.tool_definition().parameters
        )
    claude_guide, openai_guide = (
        _run(
            WidgetGuideTool(WIDGET_SHAPES[family]), {"modules": list(WIDGET_MODULES)}
        ).text
        for family in ToolFamily
    )
    assert claude_guide == openai_guide


# Code mode


@pytest.mark.parametrize("family", list(ToolFamily))
def test_code_mode_offers_both_tools_directly(family: ToolFamily) -> None:
    widgets = _widget_tools(family)
    assert all(tool.code_mode_exposure is CodeModeExposure.DIRECT for tool in widgets)
    offered, cells = with_code_mode([EchoTool(), *widgets], CODE_MODE_SHAPES[family])
    assert all(any(tool is widget for tool in offered) for widget in widgets)
    run_tool = next(tool for tool in offered if tool.inner_tools)
    assert cells is not None
    assert not any(
        inner is widget for inner in run_tool.inner_tools for widget in widgets
    )


# Packets


@pytest.mark.parametrize("name", sorted(WIDGET_GUIDE_TOOL_NAMES))
def test_each_guide_name_renders_the_same_guide_step(name: str) -> None:
    call = ToolCall(id="g", name=name, arguments={"modules": ["chart"]})
    packets = ToolRenderer(call, Placement(turn_index=0)).complete(None)
    assert [packet.obj for packet in packets] == [
        WidgetGuideStart(modules=["chart"]),
        SectionEnd(),
    ]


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
    code = "<div>" + "x" * MAX_WIDGET_CODE_BYTES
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


def test_widget_code_streams_while_the_model_writes_it() -> None:
    renderer = MessageRenderer(MessageRendering(), RunDocuments(), ResponseLayout())
    raw = json.dumps({"title": "dot", "widget_code": SVG})
    call = ToolCall(
        id="w", name="show_widget", arguments={"title": "dot", "widget_code": SVG}
    )
    packets = renderer.consume(
        ToolCallStartEvent(content_index=0, tool_call_id="w", tool_name="show_widget")
    )
    for offset in range(0, len(raw), 7):
        packets += renderer.consume(
            ToolCallDeltaEvent(
                content_index=0, arguments_delta=raw[offset : offset + 7]
            )
        )
    packets += renderer.consume(ToolCallEndEvent(content_index=0, tool_call=call))
    packets += renderer.complete(AssistantMessage(content=[call]))
    deltas = [
        packet.obj
        for packet in packets
        if isinstance(packet.obj, ToolCallArgumentDelta)
    ]
    assert deltas and all(delta.tool_type == "show_widget" for delta in deltas)
    assert "".join(str(d.argument_deltas.get("widget_code", "")) for d in deltas) == SVG
    assert "".join(str(d.argument_deltas.get("title", "")) for d in deltas) == "dot"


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


# Root agent only


@pytest.mark.parametrize("family", list(ToolFamily))
def test_only_the_root_agent_gets_the_widget_tools(family: ToolFamily) -> None:
    widget_names = {tool.name for tool in _widget_tools(family)}
    root = {tool.name for tool in _feature(family, is_subagent=False).application_tools}
    child = {tool.name for tool in _feature(family, is_subagent=True).application_tools}
    assert widget_names <= root
    assert not widget_names & child
    assert "echo" in child


def test_a_restored_subagent_does_not_get_the_widget_tools() -> None:
    setup = Mock(spec=ChatTurnSetup)
    setup.search_only = False
    setup.chat_session_id = None
    setup.new_msg_req = Mock(
        deep_research=False, include_citations=True, timezone="UTC"
    )
    setup.custom_agent_prompt = None
    setup.session_files_prompt = None
    setup.extracted_context_files = _context_files()
    setup.persona = None
    setup.base_system_prompt = ""
    setup.files_section = None
    setup.user_memory_context = None
    setup.user_identity = LLMUserIdentity()
    setup.chat_files_for_tools = []
    setup.reasoning_effort = ReasoningEffort.AUTO
    setup.chat_skills = []
    setup.agent_definitions = ()
    setup.all_injected_file_metadata = {}
    setup.incognito_record_mode = None
    restored = restore_subagent(
        SavedAgentContext(
            agent_id="child",
            configuration=ChatConfiguration(kind="chat"),
            messages=[],
        ),
        1,
        setup=setup,
        llm=FakeModelClient(lambda _r, _s: AssistantMessage()),
        tools=[EchoTool(), *_widget_tools(ToolFamily.OPENAI)],
        inject_memories=False,
    )
    feature = restored.feature
    assert isinstance(feature, ChatFeature)
    configured = {tool.name for tool in feature.configured_tools}
    offered = {tool.name for tool in feature.application_tools}
    assert "echo" in configured
    assert not (configured | offered) & {"show_widget", *WIDGET_GUIDE_TOOL_NAMES}


def test_a_call_of_the_other_familys_guide_points_to_the_own_guide() -> None:
    feature = _feature(ToolFamily.OPENAI, is_subagent=False)
    hint = feature._unknown_tool_hint("read_me")
    assert hint is not None and "read_widget_guide" in hint
