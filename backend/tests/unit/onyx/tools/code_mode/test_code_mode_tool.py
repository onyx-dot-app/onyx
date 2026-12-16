import json
import re
import threading
import time

import pytest
from pydantic import BaseModel, JsonValue

from onyx.agents.concurrency import ExecutionWork
from onyx.agents.tools import (
    ChildRunWait,
    ToolExecutionMode,
    ToolInvocation,
    ToolOutcome,
    ToolProgress,
)
from onyx.chat.tool_results import ResultSources, tool_result_sources
from onyx.context.search.models import SearchDocsResponse
from onyx.llm.cancellation import (
    AgentCancelled,
    CancellationSignal,
    current_cancellation,
)
from onyx.llm.models import ToolResult
from onyx.tools.constants import (
    DEFAULT_MAX_OUTPUT_CHARS,
    MAX_OUTPUT_CHARS,
)
from onyx.tools.interface import CITATIONS_PER_TOOL_CALL
from onyx.tools.models import (
    CapabilityEntry,
    CodeModeExposure,
    CustomToolCallSummary,
    ToolContext,
    ToolExecutionError,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations import utils as tool_utils
from onyx.tools.tool_implementations.code_mode import cells
from onyx.tools.tool_implementations.code_mode.cells import (
    CELL_SPAN_NAME,
    MAX_SAVED_CALL_CHARS,
    CodeCells,
    durable_details,
)
from onyx.tools.tool_implementations.code_mode.code_mode_tool import (
    CodeModeTool,
    WaitCodeTool,
)
from onyx.tools.tool_implementations.code_mode.models import (
    UNFINISHED_CALL_MESSAGE,
    CellWindow,
    CodeModeCallFinished,
    CodeModeCallProgress,
    CodeModeCallStarted,
    CodeModeExecutionResult,
    CodeModeStatus,
    CodeModeStdout,
    SandboxLimits,
    json_text,
)
from onyx.tools.tool_implementations.code_mode.prompt import (
    deferred_namespaces_text,
    format_content,
)
from onyx.tools.tool_implementations.code_mode.shapes import (
    CLAUDE_CODE_MODE,
    OPENAI_CODE_MODE,
    ClaudeRunArguments,
    CodeModeShape,
    OpenAIRunArguments,
    PollArguments,
    RunRequest,
    WaitArguments,
    WaitRequest,
)
from onyx.tools.tool_implementations.search.models import SearchPlanningResult
from onyx.tracing.framework import set_trace_processors
from onyx.tracing.framework.create import trace
from onyx.tracing.framework.span_data import FunctionSpanData
from onyx.utils.threadpool_concurrency import start_thread_future
from tests.unit.onyx.tools.code_mode.fakes import (
    LIMITS,
    FakeMCPTool,
    FakeTool,
    FakeWebSearchTool,
    echo,
    search,
    search_result,
    until,
)
from tests.unit.onyx.tracing.capture import CaptureProcessor


class Progress(BaseModel):
    step: str


def _sources(details: CodeModeExecutionResult) -> ResultSources:
    sources = tool_result_sources(details)
    assert sources is not None
    return sources


def _web_search(invocation: ToolInvocation, context: ToolContext) -> ToolOutcome:
    invocation.update(ToolProgress(details=Progress(step="searching")))
    time.sleep(0.3)
    return search(invocation, context)


def _broken(_invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
    raise ValueError("backend unavailable")


def _make_tool(*tools: FakeTool | FakeWebSearchTool | FakeMCPTool) -> CodeModeTool:
    return CodeModeTool(
        [FakeWebSearchTool(_web_search), FakeTool("echo", echo), *tools],
        cells=CodeCells(OPENAI_CODE_MODE),
        limits=LIMITS,
    )


class Invocation:
    def __init__(self, code: str) -> None:
        self.events: list[BaseModel] = []
        self.cancellation = CancellationSignal()
        self.invocation = ToolInvocation(
            call_id="call_1",
            arguments={"code": code},
            cancellation=self.cancellation,
            update=self._update,
        )

    def _update(self, progress: ToolProgress) -> None:
        assert progress.details is not None
        self.events.append(progress.details)


def _run(
    tool: CodeModeTool,
    code: str,
    context: ToolContext | None = None,
) -> tuple[ToolResult, CodeModeExecutionResult, list[BaseModel]]:
    invocation = Invocation(code)
    outcome = tool.run(invocation.invocation, context or ToolContext())
    assert isinstance(outcome, ToolResult)
    assert isinstance(outcome.details, CodeModeExecutionResult)
    return outcome, outcome.details, invocation.events


def test_parallel_searches_get_separate_citation_blocks_and_merge() -> None:
    tool = _make_tool()
    result, details, events = _run(
        tool,
        "import asyncio\n"
        "a, b = await asyncio.gather(tools.web_search(queries=['x']), "
        "tools.web_search(queries=['y']))\n"
        "for doc in a['results'] + b['results']:\n"
        "    print(doc['document'], doc['title'])\n",
        ToolContext(next_citation_num=5),
    )
    assert not result.is_error
    assert details.status == "completed"
    numbers = sorted(_sources(details).citations)
    first_block = [5, 6]
    second_block = [5 + CITATIONS_PER_TOOL_CALL, 6 + CITATIONS_PER_TOOL_CALL]
    assert numbers == first_block + second_block
    assert {doc.document_id for doc in _sources(details).documents} == {
        "x-0",
        "x-1",
        "y-0",
        "y-1",
    }
    assert result.content.startswith("Execution completed in ")
    assert "with 2 tool calls." in result.content
    for number in numbers:
        assert f"{number} Title" in result.content
    assert [call.index for call in details.calls] == [0, 1]
    assert all(isinstance(call.details, SearchDocsResponse) for call in details.calls)

    # Nothing is in flight now: the next call starts after the highest used number.
    _, later, _ = _run(
        tool,
        "await tools.web_search(queries=['z'])\n",
        ToolContext(next_citation_num=5),
    )
    assert sorted(_sources(later).citations) == [
        7 + CITATIONS_PER_TOOL_CALL,
        8 + CITATIONS_PER_TOOL_CALL,
    ]
    assert sorted(
        e.call.index for e in events if isinstance(e, CodeModeCallStarted)
    ) == [0, 1]
    assert sorted(e.index for e in events if isinstance(e, CodeModeCallProgress)) == [
        0,
        1,
    ]
    finished = [e.call for e in events if isinstance(e, CodeModeCallFinished)]
    assert sorted(finished, key=lambda call: call.index) == details.calls


def test_progress_events_follow_call_order() -> None:
    _, details, events = _run(
        _make_tool(),
        "print('start')\nr = await tools.web_search(queries=['q'])\nprint('end')\n",
    )
    kinds = [
        (
            type(event).__name__,
            event.index
            if isinstance(event, CodeModeCallProgress)
            else event.call.index,
        )
        for event in events
        if isinstance(
            event, (CodeModeCallStarted, CodeModeCallProgress, CodeModeCallFinished)
        )
    ]
    assert kinds == [
        ("CodeModeCallStarted", 0),
        ("CodeModeCallProgress", 0),
        ("CodeModeCallFinished", 0),
    ]
    started = next(e for e in events if isinstance(e, CodeModeCallStarted))
    assert started.call.tool_name == "web_search"
    assert started.call.arguments == {"queries": ["q"]}
    progress = next(e for e in events if isinstance(e, CodeModeCallProgress))
    assert progress.details == Progress(step="searching")
    finished = next(e for e in events if isinstance(e, CodeModeCallFinished))
    assert finished.call == details.calls[0]
    stdout = "".join(e.text for e in events if isinstance(e, CodeModeStdout))
    assert stdout == "start\nend\n"
    assert details.stdout == "start\nend\n"


def test_untyped_tool_returns_parsed_json_and_records_the_call() -> None:
    result, details, _ = _run(_make_tool(), "(await tools.echo(value='hi'))['echo']\n")
    assert details.result == "'hi'"
    assert "Result:\n'hi'" in result.content
    [call] = details.calls
    assert call.tool_name == "echo"
    assert call.function_name == "echo"
    assert call.content == '{"echo": "hi"}'
    assert call.details is None


def test_tool_errors_are_raised_in_the_program() -> None:
    tool = _make_tool(FakeTool("broken", _broken))
    result, details, _ = _run(
        tool,
        "try:\n"
        "    await tools.broken(value='x')\n"
        "except Exception as error:\n"
        "    print('caught', error)\n",
    )
    assert details.status == "completed"
    assert "caught Tool failed with error: backend unavailable" in details.stdout
    assert details.calls[0].is_error
    assert not result.is_error


def test_failed_program_is_an_error_result_with_traceback() -> None:
    result, details, _ = _run(_make_tool(), "print('partial')\n1 / 0\n")
    assert result.is_error
    assert details.status == "failed"
    assert result.content.startswith("Execution failed in ")
    assert "Output:\npartial" in result.content
    assert "line 2" in result.content
    assert "ZeroDivisionError" in result.content


def test_a_tool_that_waits_for_child_runs_fails_inside_the_program() -> None:
    def wait_for_children(
        _invocation: ToolInvocation, _context: ToolContext
    ) -> ToolOutcome:
        return ChildRunWait(run_ids=["run"])

    tool = CodeModeTool(
        [FakeTool("waits", wait_for_children)],
        cells=CodeCells(OPENAI_CODE_MODE),
        limits=LIMITS,
    )
    _, details, _ = _run(
        tool,
        "try:\n    await tools.waits(value='x')\nexcept Exception as e:\n    print(e)\n",
    )
    assert "returned no result inside a program" in details.stdout
    # The call ended with the exception, before the program did.
    [call] = details.calls
    assert call.state == "error"
    assert isinstance(call.details, ToolExecutionError)
    assert "returned no result inside a program" in call.details.message


@pytest.mark.parametrize(
    ("mode", "overlaps"),
    [(ToolExecutionMode.SEQUENTIAL, False), (ToolExecutionMode.PARALLEL, True)],
)
def test_only_sequential_tools_do_not_overlap(
    mode: ToolExecutionMode, overlaps: bool
) -> None:
    active = 0
    overlap = False
    lock = threading.Lock()

    def remember(invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        nonlocal active, overlap
        with lock:
            active += 1
            overlap = overlap or active > 1
        time.sleep(0.1)
        with lock:
            active -= 1
        return ToolResult(content=str(invocation.arguments["value"]))

    tool = CodeModeTool(
        [FakeTool("add_memory", remember, execution_mode=mode)],
        cells=CodeCells(OPENAI_CODE_MODE),
        limits=LIMITS,
    )
    _, details, _ = _run(
        tool,
        "import asyncio\n"
        "await asyncio.gather(*[tools.add_memory(value=str(i)) for i in range(3)])\n",
    )
    assert details.status == "completed"
    assert overlap is overlaps


def test_a_sequential_call_with_bad_arguments_leaves_the_sequence() -> None:
    """A call whose arguments are not JSON data never takes its turn, so the
    program's next call of the tool runs."""

    def remember(invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        return ToolResult(content=str(invocation.arguments["value"]))

    tool = CodeModeTool(
        [FakeTool("add_memory", remember, execution_mode=ToolExecutionMode.SEQUENTIAL)],
        cells=CodeCells(OPENAI_CODE_MODE),
        limits=LIMITS,
    )
    _, details, _ = _run(
        tool,
        "from typing import Any\nbad: Any = {1}\n"
        "try:\n    await tools.add_memory(value=bad)\n"
        "except Exception:\n    print('refused')\n"
        "print(await tools.add_memory(value='saved'))\n",
    )
    assert details.status == "completed"
    assert details.stdout.split() == ["refused", "saved"]


def test_cancellation_stops_calls_and_raises() -> None:
    started = threading.Semaphore(0)
    stopped = threading.Semaphore(0)

    def slow(_invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        started.release()
        try:
            for _ in range(500):
                invocation.cancellation.check()
                time.sleep(0.02)
            return ToolResult(content="done")
        finally:
            stopped.release()

    tool = CodeModeTool(
        [FakeTool("slow", slow)], cells=CodeCells(OPENAI_CODE_MODE), limits=LIMITS
    )
    invocation = Invocation(
        "import asyncio\nawait asyncio.gather(tools.slow(value='a'), tools.slow(value='b'))\n"
    )

    def cancel_once_both_run() -> None:
        assert started.acquire(timeout=10) and started.acquire(timeout=10)
        invocation.cancellation.cancel()

    canceller = start_thread_future(cancel_once_both_run, name="test-cancel")
    with pytest.raises(AgentCancelled):
        tool.run(invocation.invocation, ToolContext())
    canceller.result(10)
    # Both calls observe the cancellation instead of running for 10 seconds.
    assert stopped.acquire(timeout=5) and stopped.acquire(timeout=5)

    def finished_calls() -> list[CodeModeCallFinished]:
        return [e for e in invocation.events if isinstance(e, CodeModeCallFinished)]

    # The cell records the calls when its program ends, after run() raised.
    until(lambda: len(finished_calls()) == 2)
    finished = finished_calls()
    assert {event.call.state for event in finished} == {"unfinished"}
    assert {event.call.content for event in finished} == {UNFINISHED_CALL_MESSAGE}
    assert {
        event.call.details.message
        for event in finished
        if isinstance(event.call.details, ToolExecutionError)
    } == {UNFINISHED_CALL_MESSAGE}
    assert isinstance(invocation.events[-1], CodeModeCallFinished)


def test_output_is_cut_to_the_character_budget_in_the_middle() -> None:
    invocation = Invocation("for i in range(500):\n    print('line', i)\n")
    invocation.invocation.arguments["max_output_tokens"] = 200
    result = _make_tool().run(invocation.invocation, ToolContext())
    assert isinstance(result, ToolResult)
    content = result.content
    assert content.startswith("Warning: truncated output (original character count: ")
    assert "\nTotal output lines: " in content
    assert "characters omitted] ...\n" in content
    assert "Execution completed" in content
    assert content.rstrip().endswith("line 499")
    assert len(content) < 1_000
    assert (
        "Output over the limit is cut in the middle, and the result gives the "
        "original character count."
    ) in _make_tool().tool_definition().description


def test_a_requested_budget_over_the_maximum_is_capped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tool_utils, "MAX_OUTPUT_CHARS", 800)
    invocation = Invocation("for i in range(500):\n    print('line', i)\n")
    invocation.invocation.arguments["max_output_tokens"] = 250_000
    result = _make_tool().run(invocation.invocation, ToolContext())
    assert isinstance(result, ToolResult)
    assert result.content.startswith("Warning: truncated output")
    assert len(result.content) < 1_000


def test_output_and_result_over_the_budget_are_cut_once_with_the_true_count() -> None:
    invocation = Invocation(
        "for i in range(150):\n    print('line', i)\n' '.join(['word'] * 300)\n"
    )
    invocation.invocation.arguments["max_output_tokens"] = 200
    result = _make_tool().run(invocation.invocation, ToolContext())
    assert isinstance(result, ToolResult)
    content = result.content
    assert content.count("Warning: truncated output") == 1
    match = re.search(r"original character count: (\d+)", content)
    assert match is not None
    # Both parts are within the collector's cap and over the budget.
    printed = "".join(f"line {i}\n" for i in range(150))
    result_text = repr(" ".join(["word"] * 300))
    assert int(match.group(1)) >= len(printed) + len(result_text)
    assert len(content) < 1_000


def _window_content(
    window: CellWindow, *, status: CodeModeStatus, max_chars: int
) -> tuple[str, str | None]:
    content = format_content(
        window,
        heading="Cell 1 heading",
        status=status,
        cell_id=1,
        wait_name="wait",
        cell_calls=[],
        max_chars=max_chars,
        end=None,
        discarded=None,
        elided_chars=0,
    )
    return content.text, content.full_value


@pytest.mark.parametrize(
    ("window", "status", "max_chars"),
    [
        (CellWindow(), "running", 100),
        # The cut drops only heading text and keeps the output whole.
        (CellWindow(stdout="ab"), "completed", 24),
    ],
)
def test_a_cut_that_keeps_every_section_gives_no_full_value(
    window: CellWindow, status: CodeModeStatus, max_chars: int
) -> None:
    text, full_value = _window_content(window, status=status, max_chars=max_chars)
    assert text.startswith("Warning: truncated output")
    assert full_value is None


def test_a_cell_at_exactly_its_budget_gives_no_full_value() -> None:
    window = CellWindow(stdout="x" * 50)
    whole, _ = _window_content(window, status="completed", max_chars=10_000)

    text, full_value = _window_content(window, status="completed", max_chars=len(whole))
    assert (text, full_value) == (whole, None)

    text, full_value = _window_content(
        window, status="completed", max_chars=len(whole) - 1
    )
    assert text.startswith("Warning: truncated output")
    assert full_value == "Output:\n" + "x" * 50


def test_cell_and_nested_tool_spans_carry_code_mode_attributes() -> None:
    capture = CaptureProcessor()
    set_trace_processors([capture])
    try:
        with trace("code_mode"):
            _run(
                _make_tool(),
                "import asyncio\n"
                "await asyncio.gather(tools.echo(value='a'), tools.echo(value='b'))\n",
            )
            until(
                lambda: any(
                    s.span_data.name == CELL_SPAN_NAME for s in capture.ended_spans
                )
            )
    finally:
        set_trace_processors([])
    spans = [
        s for s in capture.ended_spans if isinstance(s.span_data, FunctionSpanData)
    ]
    (cell,) = [s for s in spans if s.span_data.name == CELL_SPAN_NAME]
    metadata = dict(cell.span_data.metadata or {})
    assert metadata.pop("code_mode.duration_seconds") > 0
    assert metadata == {
        "code_mode.cell_id": 1,
        "code_mode.status": "completed",
        "code_mode.tool_call_count": 2,
        "code_mode.tool_names": ["echo"],
    }
    nested = sorted(
        (s for s in spans if s.span_data.name == "echo"),
        key=lambda s: (s.span_data.metadata or {})["code_mode.index"],
    )
    assert [s.parent_id for s in nested] == [cell.span_id, cell.span_id]
    assert [s.span_data.metadata for s in nested] == [
        {
            "code_mode.call_id": "call_1",
            "code_mode.cell_id": 1,
            "code_mode.index": index,
            "code_mode.function_name": "echo",
        }
        for index in (0, 1)
    ]


def test_failed_cell_marks_its_span_and_the_tool_span_as_errors() -> None:
    capture = CaptureProcessor()
    set_trace_processors([capture])
    try:
        with trace("code_mode"):
            tool = _make_tool()
            result, _, _ = _run(tool, "raise ValueError('boom')\n")
            until(
                lambda: any(
                    s.span_data.name == CELL_SPAN_NAME for s in capture.ended_spans
                )
            )
    finally:
        set_trace_processors([])
    assert result.is_error
    errors = {
        s.span_data.name: s.error
        for s in capture.ended_spans
        if isinstance(s.span_data, FunctionSpanData)
    }
    cell_error = errors[CELL_SPAN_NAME]
    assert cell_error is not None and "boom" in cell_error["message"]
    tool_error = errors[tool.name]
    assert tool_error is not None and "boom" in tool_error["message"]


def test_description_lists_stubs() -> None:
    first = _make_tool().tool_definition()
    assert first.name == "execute_code"
    assert first.parameters["required"] == ["code"]
    assert "asyncio.gather" in first.description
    assert "[n]" in first.description


def test_each_shape_s_arguments_become_the_same_requests() -> None:
    """Token budgets convert to the characters that the cells count, capped
    as character budgets are; the Claude shape has the default budget."""
    assert OpenAIRunArguments(code="x", max_output_tokens=200).request() == RunRequest(
        code="x", yield_seconds=30, max_chars=800
    )
    assert OpenAIRunArguments(
        code="x", max_output_tokens=10**9
    ).request().max_chars == (MAX_OUTPUT_CHARS)
    assert WaitArguments(cell_id=2, max_tokens=50, terminate=True).request() == (
        WaitRequest(cell_id=2, yield_seconds=15, max_chars=200, terminate=True)
    )
    assert ClaudeRunArguments(code="x", timeout=500_000).request() == RunRequest(
        code="x", yield_seconds=120, max_chars=DEFAULT_MAX_OUTPUT_CHARS
    )
    assert PollArguments(cell_id=2, timeout=10).request() == WaitRequest(
        cell_id=2, yield_seconds=1, max_chars=DEFAULT_MAX_OUTPUT_CHARS, terminate=False
    )


@pytest.mark.parametrize("shape", [OPENAI_CODE_MODE, CLAUDE_CODE_MODE])
def test_an_interrupted_wait_names_the_shape_s_wait_tool(shape: CodeModeShape) -> None:
    tool = WaitCodeTool(CodeCells(shape), _make_tool().program)
    assert tool.interrupted_result is not None
    assert tool.interrupted_result.content.startswith(
        f"{shape.wait_name} was interrupted when the server stopped"
    )


def test_parameters_come_from_arguments() -> None:
    max_output_tokens: JsonValue = {
        "type": "integer",
        "default": 10000,
        "description": "Token budget for the output this call returns; longer "
        "output is cut in the middle. Defaults to 10000 tokens, at most 40000.",
    }
    assert _make_tool().tool_definition().parameters == {
        "type": "object",
        "properties": {
            "code": {"type": "string", "description": "The Python program to run."},
            "yield_time_ms": {
                "type": "integer",
                "default": 30000,
                "description": "How long to wait for the program before returning "
                "its output so far while it keeps running. Defaults to 30000 ms, at "
                "most 120000 ms.",
            },
            "max_output_tokens": max_output_tokens,
        },
        "required": ["code"],
    }
    assert WaitCodeTool(
        CodeCells(OPENAI_CODE_MODE), _make_tool().program
    ).tool_definition().parameters == {
        "type": "object",
        "properties": {
            "cell_id": {
                "type": "integer",
                "description": "Identifier of the running cell.",
            },
            "yield_time_ms": {
                "type": "integer",
                "default": 15000,
                "description": "How long to wait for more output before returning. "
                "Defaults to 15000 ms, at most 300000 ms.",
            },
            "max_tokens": max_output_tokens,
            "terminate": {
                "type": "boolean",
                "default": False,
                "description": "True stops the running cell; false or omitted waits "
                "for output.",
            },
        },
        "required": ["cell_id"],
    }


def test_mcp_like_stub_runs_and_type_checks_its_arguments() -> None:
    def list_issues(_invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        return ToolResult(content='{"issues": [{"number": 1}]}')

    tool = CodeModeTool(
        [
            FakeTool(
                "github-list_issues",
                list_issues,
                description='List issues. Matches \\d+ and """quoted""" text.',
                parameters={
                    "type": "object",
                    "properties": {
                        "repo-name": {"type": "string"},
                        "state": {"enum": ["open", "closed"]},
                        "class": {"type": "boolean"},
                    },
                    "required": ["repo-name"],
                },
            )
        ],
        cells=CodeCells(OPENAI_CODE_MODE),
        limits=LIMITS,
    )
    _, details, _ = _run(
        tool,
        "r = await tools.github_list_issues(repo_name='onyx', state='open', class_=True)\n"
        "r['issues'][0]['number']\n",
    )
    assert details.status == "completed", details.error
    assert details.result == "1"

    _, rejected, _ = _run(
        tool, "await tools.github_list_issues(repo_name='onyx', state='x')\n"
    )
    assert rejected.status == "failed"
    assert rejected.error is not None
    assert "did not run" in rejected.error


def _list_tickets(invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
    time.sleep(0.1)
    service = invocation.arguments.get("service")
    return ToolResult(
        content=json.dumps(
            {"tool_result": {"tickets": [{"id": 1, "service": service}]}}
        )
    )


_TICKET_PARAMETERS: dict[str, JsonValue] = {
    "type": "object",
    "properties": {"service": {"type": "string"}},
    "required": ["service"],
}


def test_preferences_name_a_tool_as_its_program_function() -> None:
    tool = CodeModeTool(
        [FakeTool("list-issues", echo, exposure=CodeModeExposure.DEFERRED)],
        cells=CodeCells(OPENAI_CODE_MODE),
        limits=LIMITS,
    )
    assert tool.operation_names(CapabilityEntry(tool_id=7)) == [
        "tools.list_issues (a function in `execute_code` programs; find its stub with "
        "`await tool_search(query)`)"
    ]
    assert tool.operation_names(CapabilityEntry(tool_id=8)) == []


_DEFERRED_HEADING = "Deferred tool namespaces:"


def _deferred_lines(*tools: FakeTool | FakeMCPTool) -> list[str]:
    """The deferred namespace message of the OpenAI shape, heading first."""
    text = deferred_namespaces_text(
        _make_tool(*tools).functions.stubs.deferred_namespaces, OPENAI_CODE_MODE
    )
    assert text is not None
    return text.splitlines()


def _message_bytes(lines: list[str]) -> int:
    return len("\n".join(lines).encode())


class _PublishedFilesTool(FakeTool):
    """A deferred built-in tool, as the library tools are."""

    rank = ToolRank.PUBLISHED_FILES


def _deferred(
    name: str,
    namespace: str | None,
    namespace_description: str | None = None,
    *,
    built_in: bool = False,
) -> FakeTool:
    return (_PublishedFilesTool if built_in else FakeTool)(
        name,
        echo,
        exposure=CodeModeExposure.DEFERRED,
        namespace=namespace,
        namespace_description=namespace_description,
    )


def test_the_namespace_message_lists_each_deferred_namespace_with_its_description() -> (
    None
):
    lines = _deferred_lines(
        _deferred("refund", "billing", "Refund and bill customers.\nMore text."),
        _deferred("invoice", "billing", "Refund and bill customers.\nMore text."),
        _deferred("page", "alerts"),
        _deferred("ask", "chat", "\n\n  Ask a person.  \u2028More text."),
        _deferred("log", "events", "Read events.\rMore text."),
        _deferred("archive", None),
        _deferred("search", "docs", "x" * 300),
    )
    assert lines == [
        _DEFERRED_HEADING,
        "- alerts",
        "- billing: Refund and bill customers.",
        "- chat: Ask a person.",
        f"- docs: {'x' * 247}...",
        "- events: Read events.",
        # The OpenAPI-style function without a namespace.
        "Other deferred functions are in no namespace.",
    ]


def test_the_run_description_does_not_change_with_deferred_functions() -> None:
    def description(*tools: FakeTool | FakeMCPTool) -> str:
        return _make_tool(*tools).tool_definition().description

    without = description()
    assert without == description(_deferred("refund", "billing", "Bill customers."))
    assert without == description(
        FakeMCPTool("hello", echo, {"type": "object"}, server_description="Acme.")
    )
    assert "billing" not in without
    assert "mcp__acme" not in without


def test_deferred_namespace_names_take_the_budget_before_descriptions() -> None:
    # 40 names fit the budget; 250 characters of description each do not.
    lines = _deferred_lines(
        *(_deferred("f", f"group_{n:02}", "\u00e9" * 250) for n in range(40))
    )
    assert len(lines) == 41
    assert _message_bytes(lines) <= 4 * 1024
    assert lines[1] == f"- group_00: {'\u00e9' * 250}"
    # Descriptions fill the rest in order: one is cut at a character
    # boundary, and the later ones are bare.
    [cut] = [line for line in lines[1:] if line.endswith("...")]
    assert set(cut.split(": ", 1)[1][:-3]) == {"\u00e9"}
    assert lines[-1] == "- group_39"
    assert 4 * 1024 - 8 < _message_bytes(lines)


def test_built_in_namespaces_come_first_and_keep_their_descriptions() -> None:
    lines = _deferred_lines(
        FakeMCPTool("hello", echo, {"type": "object"}, server_description="m" * 200),
        _deferred("f", "zeta", "z" * 200, built_in=True),
        *(_deferred("f", f"group_{n:03}_{'n' * 4}", built_in=True) for n in range(225)),
    )
    assert lines[1] == "- group_000_nnnn"
    # The built-in namespace keeps its description; the MCP one loses it.
    assert lines[226] == f"- zeta: {'z' * 200}"
    assert lines[227].startswith("- mcp__acme")
    assert len(lines[227]) < len("- mcp__acme: ") + 50
    assert len(lines) == 228
    assert _message_bytes(lines) <= 4 * 1024


def test_deferred_namespaces_beyond_the_budget_are_counted() -> None:
    lines = _deferred_lines(
        *(_deferred("f", f"group_{n:03}_{'n' * 40}", "Unused.") for n in range(100))
    )
    listed = [line for line in lines[1:] if line.startswith("- ")]
    assert listed == [f"- group_{n:03}_{'n' * 40}" for n in range(len(listed))]
    assert lines[-1] == (f"... {100 - len(listed)} additional namespaces omitted.")
    assert _message_bytes(lines) <= 4 * 1024


def test_names_past_the_first_that_does_not_fit_are_omitted() -> None:
    long_name = "a" * 5_000
    assert _deferred_lines(_deferred("f", long_name)) == [
        _DEFERRED_HEADING,
        "... 1 additional namespace omitted.",
    ]
    # The list is the first namespaces in order, so built-in ones stay.
    assert _deferred_lines(
        _deferred("f", long_name), _deferred("f", "b"), _deferred("f", "c")
    ) == [_DEFERRED_HEADING, "... 3 additional namespaces omitted."]


def test_without_deferred_functions_programs_still_have_tool_search() -> None:
    tool = _make_tool()
    assert tool.functions.stubs.deferred_namespaces == ()
    assert deferred_namespaces_text((), OPENAI_CODE_MODE) is None
    result, details, _ = _run(tool, "print(await tool_search('x'))\n")
    assert not result.is_error, details.error
    assert details.stdout == "{'tools': []}\n"


@pytest.mark.parametrize(
    ("code", "rejected"),
    [("print([1)", True), ("import tools", True), ("raise TypeError('bad')", False)],
)
def test_only_pre_execution_errors_fail_validation(code: str, rejected: bool) -> None:
    result, details, _ = _run(_make_tool(), code)
    assert details.status == "failed"
    assert details.error and details.error in result.text
    assert details.validation_failed is rejected


def test_a_deferred_function_found_with_tool_search_is_type_checked() -> None:
    tool = _make_tool(FakeMCPTool("list-tickets", _list_tickets, _TICKET_PARAMETERS))
    _, found, _ = _run(
        tool, "print((await tool_search('tickets'))['tools'][0]['name'])\n"
    )
    assert found.stdout == "mcp__acme__list_tickets\n", found
    _, wrong, _ = _run(tool, "await tools.mcp__acme__list_tickets(servise='a')\n")
    assert wrong.status == "failed"
    assert "Type check failed" in (wrong.error or ""), wrong.error
    assert wrong.validation_failed
    assert wrong.calls == []
    _, right, _ = _run(
        tool,
        "result = await tools.mcp__acme__list_tickets(service='a')\n"
        "print(result['structuredContent']['tickets'][0])\n",
    )
    assert right.stdout == "{'id': 1, 'service': 'a'}\n", right


def test_an_mcp_tool_error_returns_its_call_result_and_other_failures_raise() -> None:
    def failing(invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        message = "No such ticket."
        return ToolResult(
            content=json.dumps({"error": message}),
            is_error=True,
            details=CustomToolCallSummary(
                tool_name="get-ticket",
                response_type="error",
                tool_result={"error": message},
                # Set for a server's own isError result; not for an auth failure.
                call_result=(
                    {"content": [{"type": "text", "text": message}], "isError": True}
                    if invocation.arguments["id"] == "server"
                    else None
                ),
            ),
        )

    parameters: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"id": {"type": "string"}},
        "required": ["id"],
    }
    tool = _make_tool(FakeMCPTool("get-ticket", failing, parameters))
    _, server, _ = _run(
        tool,
        "r = await tools.mcp__acme__get_ticket(id='server')\n"
        "print(r['isError'], r['content'][0]['text'])\n",
    )
    assert server.status == "completed", server
    assert server.stdout == "True No such ticket.\n"

    _, auth, _ = _run(tool, "await tools.mcp__acme__get_ticket(id='auth')\n")
    assert auth.status == "failed"
    assert "No such ticket." in (auth.error or "")


def test_a_program_filters_all_tools_to_find_a_deferred_function() -> None:
    tool = _make_tool(FakeMCPTool("list-tickets", _list_tickets, _TICKET_PARAMETERS))
    _, found, _ = _run(
        tool,
        "[match] = [t for t in ALL_TOOLS if 'tickets' in t['name']]\n"
        "print(match['name'], match['description'])\n"
        "result = await tools.mcp__acme__list_tickets(service='a')\n"
        "print(result['structuredContent']['tickets'][0]['id'])\n",
    )
    assert found.status == "completed", found
    assert found.stdout == ("mcp__acme__list_tickets MCP tool list-tickets.\n1\n")


def test_non_citing_calls_do_not_reserve_citation_numbers() -> None:
    tool = _make_tool(FakeMCPTool("list-tickets", _list_tickets, _TICKET_PARAMETERS))
    _, details, _ = _run(
        tool,
        "import asyncio\n"
        "t, s = await asyncio.gather(tools.mcp__acme__list_tickets(service='a'), "
        "tools.web_search(queries=['x']))\n",
        ToolContext(next_citation_num=1),
    )
    assert sorted(_sources(details).citations) == [1, 2]


def test_calls_record_tool_ids_and_search_planning() -> None:
    planning = SearchPlanningResult(original_queries=("x",), searched_sources=("web",))

    def search(invocation: ToolInvocation, context: ToolContext) -> ToolOutcome:
        result = _web_search(invocation, context)
        assert isinstance(result, ToolResult)
        return result.model_copy(update={"metadata": planning})

    tool = CodeModeTool(
        [FakeWebSearchTool(search)], cells=CodeCells(OPENAI_CODE_MODE), limits=LIMITS
    )
    _, details, events = _run(tool, "await tools.web_search(queries=['x'])\n")
    [call] = details.calls
    assert (call.tool_id, call.metadata) == (3, planning)
    [started] = [event for event in events if isinstance(event, CodeModeCallStarted)]
    assert started.call.tool_id == 3


def test_saved_calls_are_bounded_per_call_and_per_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cells, "MAX_SAVED_CALL_CHARS", 1_000)
    monkeypatch.setattr(cells, "MIN_SAVED_CALL_CHARS", 200)
    monkeypatch.setattr(cells, "MAX_SAVED_EXECUTION_CHARS", 5_000)

    def large(invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        text = str(invocation.arguments["value"]) * 10_000
        return ToolResult(
            content=json.dumps({"text": text}),
            details=CustomToolCallSummary(
                tool_name="large", response_type="json", tool_result={"text": text}
            ),
        )

    tool = _make_tool(FakeTool("large", large))
    result, details, events = _run(
        tool,
        "total = 0\n"
        "for _ in range(6):\n"
        "    r = await tools.large(value='a')\n"
        "    total += len(r['text'])\n"
        "print(total)\n",
    )
    assert "60000" in result.content
    assert len(details.calls) == 6
    for call in details.calls:
        assert len(call.content) < 1_200
        assert isinstance(call.details, CustomToolCallSummary)
        assert isinstance(call.details.tool_result, str)
        assert len(call.details.tool_result) < 1_200
        assert "characters omitted" in call.details.tool_result
    # Calls after the execution budget is spent keep less.
    assert len(details.calls[-1].content) < 400
    finished = [
        event.call for event in events if isinstance(event, CodeModeCallFinished)
    ]
    assert finished == details.calls


def _wait_for_cancellation(
    _invocation: ToolInvocation, _context: ToolContext
) -> ToolOutcome:
    """Runs until the ambient cancellation stops it, as nested LLM and HTTP work does."""
    signal = current_cancellation()
    assert signal is not None
    for _ in range(250):
        signal.check()
        time.sleep(0.02)
    return ToolResult(content="done")


SHORT_LIMITS = SandboxLimits(
    lifetime_seconds=0.5,
    max_tool_calls=20,
    max_output_chars=2_000,
    max_memory_bytes=32 * 1024 * 1024,
    max_cpu_seconds=2,
)


def test_failed_program_lists_each_call_and_warns_about_effects() -> None:
    result, details, _ = _run(
        _make_tool(FakeTool("broken", _broken)),
        "await tools.echo(value='a')\n"
        "try:\n    await tools.broken(value='b')\nexcept Exception:\n    pass\n"
        "1 / 0\n",
    )
    assert details.status == "failed"
    assert "[0] echo: ok\n[1] broken: error\n" in result.content
    assert "may have had effects" in result.content
    completed, _, _ = _run(_make_tool(), "await tools.echo(value='a')\n")
    assert "[0] echo" not in completed.content


def test_timeout_stops_nested_work_and_marks_it_unfinished() -> None:
    finished = threading.Event()

    def waits(invocation: ToolInvocation, context: ToolContext) -> ToolOutcome:
        try:
            return _wait_for_cancellation(invocation, context)
        finally:
            finished.set()

    tool = CodeModeTool(
        [FakeTool("echo", echo), FakeTool("waits", waits)],
        cells=CodeCells(OPENAI_CODE_MODE),
        limits=SHORT_LIMITS,
    )
    started = time.monotonic()
    result, details, _ = _run(
        tool, "await tools.echo(value='a')\nawait tools.waits(value='b')\n"
    )
    assert details.status == "timed_out"
    assert "[0] echo: ok\n[1] waits: unfinished\n" in result.content
    # The nested call ran in the program's cancellation scope, so it stops too;
    # otherwise it would run for 5 seconds.
    assert finished.wait(4)
    assert time.monotonic() - started < 4


def test_a_call_that_outlives_its_cell_keeps_the_run_busy() -> None:
    """The program ends while a call ignores cancellation: the call is
    unfinished, and the run's work drains only when the call returns."""
    leave = threading.Event()

    def slow(_invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        leave.wait(10)
        return ToolResult(content="late")

    tool = CodeModeTool(
        [FakeTool("slow", slow)],
        cells=CodeCells(OPENAI_CODE_MODE),
        limits=SHORT_LIMITS,
    )
    invocation = Invocation("await tools.slow(value='a')\n")
    work = ExecutionWork()
    invocation.invocation.run_work = work
    try:
        outcome = tool.run(invocation.invocation, ToolContext())
        assert isinstance(outcome, ToolResult)
        assert isinstance(outcome.details, CodeModeExecutionResult)
        assert outcome.details.status == "timed_out"
        [call] = outcome.details.calls
        assert call.state == "unfinished"
        assert not work.tracker.wait_idle(0.2)
    finally:
        leave.set()
    assert work.tracker.wait_idle(10)


def test_unawaited_calls_are_cancelled_and_reported() -> None:
    finished = threading.Event()

    def waits(invocation: ToolInvocation, context: ToolContext) -> ToolOutcome:
        try:
            return _wait_for_cancellation(invocation, context)
        finally:
            finished.set()

    tool = CodeModeTool(
        [FakeTool("echo", echo), FakeTool("waits", waits)],
        cells=CodeCells(OPENAI_CODE_MODE),
        limits=LIMITS,
    )
    started = time.monotonic()
    result, details, _ = _run(
        tool, "tools.waits(value='a')\nawait tools.echo(value='b')\nprint('end')\n"
    )
    assert details.status == "completed"
    assert not result.is_error
    # The program does not wait for the 5 seconds the unawaited call would run.
    assert time.monotonic() - started < 4
    assert (
        "1 tool call was started but never awaited: waits[0]. Its cancellation was "
        "requested; it may have had effects." in result.content
    )
    assert details.calls[0].state == "unfinished"
    assert finished.wait(4)


def test_failed_program_shows_type_checker_notes() -> None:
    result, details, _ = _run(_make_tool(), "x: int = 'a'\n1 / 0\n")
    assert details.status == "failed"
    assert "ZeroDivisionError" in result.content
    assert "Type checker notes:\n" in result.content


def test_arguments_that_are_not_json_fail_before_the_tool_runs() -> None:
    received: list[object] = []

    def record(invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        received.append(invocation.arguments)
        return ToolResult(content="{}")

    tool = CodeModeTool(
        [FakeTool("echo", record)], cells=CodeCells(OPENAI_CODE_MODE), limits=LIMITS
    )
    # An untyped helper keeps the type checker from rejecting the call first.
    result, details, _ = _run(
        tool,
        "def call(f, **kw):\n    return f(**kw)\nawait call(tools.echo, value={1, 2})\n",
    )
    assert details.status == "failed"
    assert "The argument dict of tools.echo() must be JSON data" in result.content
    assert "found set at ['value']" in result.content
    assert received == []
    assert details.calls == []


def test_the_tool_gets_whole_arguments_and_the_saved_call_a_bounded_copy() -> None:
    received: list[JsonValue] = []

    def record(invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        received.append(invocation.arguments["value"])
        return ToolResult(content="{}")

    tool = CodeModeTool(
        [FakeTool("echo", record)], cells=CodeCells(OPENAI_CODE_MODE), limits=LIMITS
    )
    _, details, _ = _run(
        tool,
        "big = 'x' * 100_000\n"
        "await tools.echo(value=big)\n"
        "try:\n"
        "    await tools.echo(value=big * 3)\n"
        "except ValueError as error:\n"
        "    print(error)\n",
    )
    assert details.status == "completed", details
    assert received == ["x" * 100_000]
    [call] = details.calls
    assert len(json_text(call.arguments)) < 2 * MAX_SAVED_CALL_CHARS
    assert details.stdout.startswith(
        "The argument dict of tools.echo() exceeds the limit of 262144 bytes as JSON"
    )


class _StagedSearch(SearchDocsResponse):
    staged: list[str]


def test_saved_calls_keep_only_the_saved_type_of_their_details() -> None:
    search = search_result(["a"], 1).details
    assert isinstance(search, SearchDocsResponse)
    staged = _StagedSearch(**dict(search), staged=["file.csv"])
    durable = durable_details(staged)
    assert type(durable) is SearchDocsResponse
    assert durable == search
    assert durable_details(Progress(step="x")) is None


def test_saving_details_leaves_the_live_call_result() -> None:
    live = CustomToolCallSummary(
        tool_name="lookup",
        response_type="json",
        tool_result={"a": 1},
        call_result={"a": 1},
    )
    durable_details(live)
    assert live.call_result == {"a": 1}
