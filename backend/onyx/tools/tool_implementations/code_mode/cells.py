"""Cells: code mode programs that keep running across the tool calls of a response.

A cell is one running program. Each call of the run or wait tool is one
observation: it reports what the cell did in one time window. `CodeCells` owns the
cells of one response: ids, limits, store commit order and the closing records.
`CodeCell` owns one program: its driver thread, tool calls, output window and
observer.
"""

import json
import re
import threading
import time
import weakref
from collections.abc import Callable, Collection, Mapping, Sequence
from copy import deepcopy
from functools import partial
from typing import Literal, cast

import pydantic_monty
from pydantic import BaseModel, ConfigDict, JsonValue

from onyx.agents.models import ReleaseFailed, ToolResultAmendment
from onyx.agents.tool_execution import (
    CHANGED_CALL_MESSAGE,
    DENIED_CALL_MESSAGE,
    UNAVAILABLE_CALL_MESSAGE,
)
from onyx.agents.tools import (
    BeforeToolCallFailed,
    InputDecision,
    InputKind,
    NestedCallGate,
    NestedInputAnswer,
    NestedInputRequest,
    NestedInputWait,
    ToolInvocation,
    ToolOutcome,
    ToolProgress,
)
from onyx.chat.tool_results import merged_chat_files
from onyx.context.search.models import SearchDocsResponse
from onyx.file_store.file_store import get_default_file_store
from onyx.llm.cancellation import AgentCancelled, CancellationSignal, cancellation_scope
from onyx.llm.models import (
    Message,
    ToolCall,
    ToolResult,
    ToolResultFields,
    ToolResultMessage,
)
from onyx.server.metrics import code_mode as metrics
from onyx.tools.constants import DEFAULT_MAX_OUTPUT_CHARS
from onyx.tools.file_snapshot import SavedChatFile
from onyx.tools.interface import CITATIONS_PER_TOOL_CALL, Tool
from onyx.tools.models import (
    ChatFile,
    CustomToolCallSummary,
    FileReadResult,
    ToolCallException,
    ToolContext,
    ToolExecutionError,
)
from onyx.tools.tool_implementations.code_mode.models import (
    CODE_MODE_CALL_DETAIL_TYPES,
    MAX_SHOWN_IMAGES,
    STOPPED_BEFORE_END,
    CellCallRecord,
    CellClosing,
    CellClosingReason,
    CellEvent,
    CellObserver,
    CellWindow,
    ClosedStatus,
    CodeModeCall,
    CodeModeCallDetails,
    CodeModeCallFinished,
    CodeModeCallProgress,
    CodeModeCallStarted,
    CodeModeExecutionResult,
    CodeModeStatus,
    CodeModeStdout,
    DiscardedWrites,
    ExternalCall,
    LostStoreWrites,
    ObservationCut,
    ParkedProgram,
    ProgramImage,
    SandboxLimits,
    SandboxResult,
    SavedCodeCell,
    SavedObserver,
    SavedProgram,
    ShownImage,
    StoreCommit,
    StoreSnapshot,
    code_mode_results,
    entry_bytes,
    json_text,
    nested_call_id,
    shown_in,
)
from onyx.tools.tool_implementations.code_mode.prompt import (
    closed_cell_text,
    closing_heading,
    format_content,
    observation_heading,
)
from onyx.tools.tool_implementations.code_mode.sandbox import (
    AWAITS_INPUT,
    BUSY_MESSAGE,
    CHECKOUT_POLL_SECONDS,
    IMAGE_FUNCTION,
    MAX_RUNNING_CELLS,
    TOOLS_NAMESPACE,
    StdoutCollector,
    execute_program,
    suspended_bytes,
)
from onyx.tools.tool_implementations.code_mode.shapes import CodeModeShape
from onyx.tools.tool_implementations.code_mode.store import (
    ProgramStore,
    changed_writes,
    commit_limit_error,
    json_value,
    lost_store_writes,
    store_snapshot,
)
from onyx.tools.tool_implementations.code_mode.stubs import (
    MAX_TOOL_ARGUMENT_BYTES,
    ToolFunction,
    ToolStubs,
    program_value,
    tool_arguments,
)
from onyx.tools.tool_implementations.mcp.file_references import (
    FileReferenceError,
    ImageResolver,
)
from onyx.tools.tool_implementations.sandbox.models import (
    CommandApprovalRequest,
    CommandApprovalResolved,
    SandboxExecResult,
)
from onyx.tools.tool_implementations.search.models import SearchPlanningResult
from onyx.tools.tool_implementations.utils import truncate_output
from onyx.tracing.framework.create import function_span
from onyx.utils.logger import setup_logger
from onyx.utils.pydantic_util import as_base
from onyx.utils.threadpool_concurrency import start_thread_future

logger = setup_logger()

CANCELLED_CALL_MESSAGE = "The tool call was cancelled."
# The last line of the error of a program that used a function that `tools`
# does not have.
_MISSING_FUNCTION = re.compile(
    rf"AttributeError: module '{TOOLS_NAMESPACE}' has no attribute '(?P<name>[^']*)'\s*\Z"
)
TERMINATED_MESSAGE = "The cell was terminated."
# The result of a program call that waits for the user's input when its
# program cannot pause, so the program continues without it.
PARK_REFUSED_MESSAGE = (
    "The {name} call needs the user's approval, and this program holds too "
    "much data to pause for it, so the call did not run. Make the call from a "
    "program that keeps less data."
)
# The result of a parked program that another Monty version cannot load.
# Bump when the values that programs get from the host change, so a program
# parked before the change stops instead of reading the new values.
_HOST_INTERFACE_VERSION = 3
PROGRAM_VERSION = f"{pydantic_monty.__version__}+host{_HOST_INTERFACE_VERSION}"
PROGRAM_VERSION_MESSAGE = (
    "The program that waited for approval could not continue after a server "
    "update, so it stopped and its calls that waited did not run. Run the "
    "program again."
)
# Text kept for each call in saved and streamed results. The program receives the
# full result; later calls get less once the cell's budget is spent.
MAX_SAVED_CALL_CHARS = 10_000
MIN_SAVED_CALL_CHARS = 500
MAX_SAVED_EXECUTION_CHARS = 200_000
MAX_OPEN_CELLS = 4
# Progress events kept for an observer while none is attached; call starts and
# ends, and command approval cards, are always kept.
MAX_BUFFERED_PROGRESS_EVENTS = 1_000
# How long the end of the response waits for a stopped cell's program to end,
# counted from the cell's first stop request (Stop or the end of the response).
STOP_GRACE_SECONDS = 5.0
# The tracing span of a cell, from its start to its program's end.
CELL_SPAN_NAME = "code_mode_cell"
# The statuses that a cell's result and its span report as an error.
_ERROR_STATUSES = ("failed", "timed_out", "cancelled")

LIVE_OUTPUT_CHARS = DEFAULT_MAX_OUTPUT_CHARS
# Printed text for an attached observer goes out in batches: at this size, after
# STDOUT_FLUSH_SECONDS, before the next call event, and when the observation ends.
STDOUT_FLUSH_CHARS = 4_096
STDOUT_FLUSH_SECONDS = 0.05

StopReason = Literal["cancelled", "terminated"]


class OtherProgramWaitsForInput(Exception):
    """A sequence's turn belongs to another program's call that waits for
    the user's input. Only the calls of that program wait behind it: a
    program without a request of its own could not wait for an answer."""


class SequentialCalls:
    """The program calls of one sequential tool, or sequence group, in a turn.
    They run one at a time, in the order that the programs make them, as
    direct calls of the tool do: each call prepares its arguments, asks for
    its approval and runs in its own turn. A call that waits for the user's
    input keeps the turn, so the later calls of its program wait for input
    too and run after it; a call of another program fails
    (OtherProgramWaitsForInput). A call that waits for its turn ends with
    AgentCancelled once its cancellation is set.

    A call that waits for its turn holds one of the process's tool call
    threads (sandbox.py:MAX_TOOL_CALL_THREADS) while it waits, so a long run
    of one group's calls can delay the calls of other programs."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        # The calls that the programs made, in order, as (program call ID,
        # call ID); the first one has the turn.
        self._queue: list[tuple[str, str]] = []
        # The call with the turn waits for the user's input.
        self._awaiting_input = False
        # The call that took the turn and has not released it.
        self._running: str | None = None
        # A running call whose program ended: it leaves the queue when it
        # releases, as no answer can continue its program.
        self._ended: str | None = None

    def queue(self, program_id: str, call_id: str) -> None:
        """Add a call that a program made, in program order. A call that is
        queued again runs again: a program that waited for its input
        continues."""
        with self._changed:
            entry = (program_id, call_id)
            if entry not in self._queue:
                self._queue.append(entry)
            elif self._queue[0] == entry:
                self._awaiting_input = False
            self._changed.notify_all()

    def take(
        self, program_id: str, call_id: str, cancellation: CancellationSignal
    ) -> bool:
        """Wait for the call's turn; False when an earlier call of its
        program waits for the user's input, so this call waits for input
        too. Raises OtherProgramWaitsForInput when another program's call
        waits for input."""

        def wake() -> None:
            with self._changed:
                self._changed.notify_all()

        entry = (program_id, call_id)
        with cancellation.on_cancel(wake), self._changed:
            if entry not in self._queue:
                self._queue.append(entry)
            self._changed.wait_for(
                lambda: (
                    cancellation.cancelled
                    or entry not in self._queue
                    or self._queue[0] == entry
                    or self._awaiting_input
                )
            )
            cancellation.check()
            if entry not in self._queue:
                # Its program ended, so the call left the sequence.
                raise AgentCancelled()
            if self._queue[0] == entry:
                self._awaiting_input = False
                self._running = call_id
                return True
            if self._queue[0][0] == program_id:
                return False
            self._queue.remove(entry)
            self._changed.notify_all()
            raise OtherProgramWaitsForInput(
                "An earlier call of this function in another program waits for "
                "the user's answer, so this call did not run. Call it again "
                "after the user answers."
            )

    def release(self, call_id: str, *, awaits_input: bool) -> None:
        """End the call's turn. A call that waits for input keeps it; a call
        that waits behind one stays queued."""
        with self._changed:
            if self._running == call_id:
                self._running = None
            if self._ended == call_id:
                self._ended = None
                awaits_input = False
            index = next(
                (i for i, (_, queued) in enumerate(self._queue) if queued == call_id),
                None,
            )
            if awaits_input:
                if index == 0:
                    self._awaiting_input = True
            elif index is not None:
                if index == 0:
                    self._awaiting_input = False
                del self._queue[index]
            self._changed.notify_all()

    def drop(self, call_ids: Collection[str]) -> None:
        """Remove the calls of a program that ended. A call that still runs
        keeps the turn until its own release, so no two calls of the group
        run at once."""
        with self._changed:
            if (
                self._queue
                and self._queue[0][1] in call_ids
                and self._queue[0][1] != self._running
            ):
                self._awaiting_input = False
            if self._running in call_ids:
                self._ended = self._running
            self._queue = [
                (program_id, call_id)
                for program_id, call_id in self._queue
                if call_id not in call_ids or call_id == self._running
            ]
            self._changed.notify_all()


def durable_details(details: BaseModel | None) -> CodeModeCallDetails | None:
    """The inner details that a saved code mode result can hold, as their saved type.

    Subclasses can carry state that the saved union cannot hold, so they become
    their saved base type.
    """
    for kind in CODE_MODE_CALL_DETAIL_TYPES:
        if isinstance(details, kind):
            durable = as_base(details, kind)
            if (
                isinstance(durable, CustomToolCallSummary)
                and durable.call_result is not None
            ):
                # Saved results exclude it; cleared so that the cell's call records
                # do not hold it for the rest of the run. A copy, since `as_base`
                # can return the live details.
                durable = durable.model_copy(update={"call_result": None})
            return cast(CodeModeCallDetails, durable)
    return None


def _bounded(text: str, max_chars: int) -> str:
    return truncate_output(text, max_chars, label="code mode call", keep_tail=True)


def _saved_window[Window: CellWindow](
    window: Window, stdout: StdoutCollector, max_chars: int
) -> Window:
    """Bound each output field for history. The collector accounts for dropped stdout."""
    return window.model_copy(
        update={
            "stdout": stdout.cut(max_chars),
            "result": None
            if window.result is None
            else _bounded(window.result, max_chars),
            "error": None
            if window.error is None
            else _bounded(window.error, max_chars),
        }
    )


def _bounded_details(
    details: CodeModeCallDetails | None, max_chars: int
) -> CodeModeCallDetails | None:
    if isinstance(details, CustomToolCallSummary) and details.copies_output:
        value = details.tool_result
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        if len(text) <= max_chars:
            return details
        return details.model_copy(update={"tool_result": _bounded(text, max_chars)})
    if isinstance(details, SandboxExecResult):
        output = _bounded(details.output, max_chars)
        return details.model_copy(
            update={
                "output": output,
                "truncated": details.truncated or output != details.output,
            }
        )
    if isinstance(details, FileReadResult):
        return details.model_copy(
            update={
                "preview_start": _bounded(details.preview_start, max_chars),
                "preview_end": _bounded(details.preview_end, max_chars),
            }
        )
    if isinstance(details, ToolExecutionError):
        return details.model_copy(
            update={"message": _bounded(details.message, max_chars)}
        )
    return details


def _bounded_arguments(
    arguments: dict[str, JsonValue], max_chars: int, text: str | None = None
) -> dict[str, JsonValue]:
    """`arguments`, whose `json_text` may be given, within about `max_chars` of
    JSON: a value over an equal share becomes its text, cut in the middle."""
    if len(json_text(arguments) if text is None else text) <= max_chars:
        return arguments
    share = max(1, max_chars // len(arguments))
    bounded: dict[str, JsonValue] = {}
    for key, value in arguments.items():
        text = value if isinstance(value, str) else json_text(value)
        bounded[key] = value if len(text) <= share else _bounded(text, share)
    return bounded


def _bounded_call(call: CodeModeCall, max_chars: int) -> CodeModeCall:
    """The call with its arguments, content and large detail text cut to about
    `max_chars` each."""
    return call.model_copy(
        update={
            "arguments": _bounded_arguments(call.arguments, max_chars),
            "content": _bounded(call.content, max_chars),
            "details": _bounded_details(call.details, max_chars),
        }
    )


def _saved_call_chars(call: CodeModeCall) -> int:
    """Characters a call adds to a saved result; documents are saved separately."""
    details = call.details
    detail_chars = (
        0
        if details is None or isinstance(details, SearchDocsResponse)
        else len(details.model_dump_json())
    )
    return len(json_text(call.arguments)) + len(call.content) + detail_chars


class CitationAllocator:
    """Citation number blocks for the nested calls of one response.

    Calls in flight at the same time get separate blocks. Once none is in flight,
    the next block starts after the highest number used.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next = 1
        self._window_start = 1
        self._in_flight = 0
        self._max_used = 0
        self._mapping: dict[int, str] = {}

    def reserve(self, floor: int) -> int:
        with self._lock:
            start = max(self._next, floor)
            if self._in_flight == 0:
                self._window_start = start
            self._next = start + CITATIONS_PER_TOOL_CALL
            self._in_flight += 1
            return start

    def release(self, citation_mapping: dict[int, str]) -> None:
        with self._lock:
            self._mapping.update(citation_mapping)
            self._max_used = max([self._max_used, *citation_mapping])
            self._in_flight -= 1
            if self._in_flight == 0:
                self._next = max(self._max_used + 1, self._window_start)

    def mapping(self) -> dict[int, str]:
        with self._lock:
            return dict(self._mapping)

    def add(self, citation_mapping: dict[int, str]) -> None:
        """Take over the numbers that a saved cell's calls used."""
        with self._lock:
            self._mapping.update(citation_mapping)
            self._max_used = max([self._max_used, *citation_mapping])
            self._next = max(self._next, self._max_used + 1)


def _call_result(
    tool: Tool,
    invocation: ToolInvocation,
    context: ToolContext,
    resumed: NestedInputAnswer | None,
) -> ToolResult | NestedInputRequest:
    """The call's result, or the request that it opened while it ran, such as
    an MCP server's form. `resumed` continues the call with the answer to
    that request."""
    outcome = (
        tool.run(invocation, context)
        if resumed is None
        else tool.resume(invocation, context, [resumed])
    )
    if isinstance(outcome, NestedInputWait) and len(outcome.requests) == 1:
        return outcome.requests[0]
    if not isinstance(outcome, ToolResult):
        # Tools that wait for child runs are DIRECT, never program functions.
        raise TypeError(f"{tool.name} returned no result inside a program")
    return outcome


class _RunningCells:
    """The process-wide budget of running cells (MAX_RUNNING_CELLS).

    Programs that continue wait for a slot; new cells do not, and take none
    while a program waits, so new cells cannot starve continuing programs.
    """

    def __init__(self, limit: int) -> None:
        self._freed = threading.Condition()
        self._limit = limit
        self._running = 0
        self._waiting = 0

    def acquire(
        self, tenant_id: str, *, wait: CancellationSignal | None = None
    ) -> bool:
        """Take a slot if one is free; with `wait`, wait for one until `wait`
        is cancelled."""
        with self._freed:
            if wait is None:
                if self._running >= self._limit or self._waiting:
                    metrics.CELL_BUSY_REJECTIONS.labels(tenant_id=tenant_id).inc()
                    return False
            else:
                self._waiting += 1
                try:
                    while self._running >= self._limit:
                        if wait.cancelled:
                            return False
                        # Cancellation sets no event, so the wait rechecks it.
                        self._freed.wait(CHECKOUT_POLL_SECONDS)
                finally:
                    self._waiting -= 1
            self._running += 1
            metrics.CELLS_RUNNING.set(self._running)
            return True

    def release(self, tenant_id: str, held_seconds: float) -> None:
        """Free a slot that a cell of `tenant_id` held for `held_seconds`."""
        with self._freed:
            self._running -= 1
            metrics.CELLS_RUNNING.set(self._running)
            self._freed.notify()
        metrics.CELL_SECONDS.labels(tenant_id=tenant_id).inc(held_seconds)


_running_cells = _RunningCells(MAX_RUNNING_CELLS)


def _rejected(text: str) -> ToolCallException:
    return ToolCallException(message=text, llm_facing_message=text)


def _recorded_cell_ids(messages: Sequence[Message]) -> set[int]:
    """Ids of the cells that saved results in `messages`."""
    return {details.cell_id for _, details in code_mode_results(messages)}


def _closing_amendment(
    call_id: str,
    result: ToolResultFields,
    details: CodeModeExecutionResult,
    closing: CellClosing,
    *,
    max_chars: int,
    wait_name: str,
    saved_closing: CellClosing | None = None,
    cell_calls: Sequence[CodeModeCall] = (),
    end: SandboxResult | None = None,
    discarded: DiscardedWrites | None = None,
    elided_chars: int = 0,
) -> ToolResultAmendment:
    """The saved result of a cell's observation, with the cell's closing record.

    The closing record reads like an observation of what the cell did after
    this one, cut to `max_chars`; the details save `saved_closing`, its parts
    cut, when it is set. `cell_calls`, `end`, `discarded`, `elided_chars` and
    `wait_name` are as for `format_content`.
    """
    closing_content = format_content(
        closing,
        heading=closing_heading(details.cell_id, closing),
        status=closing.status,
        cell_id=details.cell_id,
        wait_name=wait_name,
        cell_calls=cell_calls,
        max_chars=max_chars,
        end=end,
        discarded=discarded,
        elided_chars=elided_chars,
    )
    return ToolResultAmendment(
        call_id=call_id,
        result=ToolResult(
            content=f"{result.content}\n\n{closing_content.text}",
            details=details.model_copy(
                update={"closing": closing if saved_closing is None else saved_closing}
            ),
            is_error=result.is_error,
            # The full value that the content bounds: the recorded result and
            # the closing record's output uncut.
            full_value=None
            if closing_content.full_value is None
            else f"{result.content}\n\n{closing_content.full_value}",
        ),
    )


def _interrupted_amendments(
    results: Sequence[ToolResultMessage],
    live_cell_ids: Collection[int],
    wait_name: str,
) -> list[ToolResultAmendment]:
    """Closing records for cells of a restored run: their last saved observation
    reports them running, and no live cell continues them.

    Each record lists the calls that the cell's saved observations hold; a call
    saved as running is unfinished.
    """
    last: dict[int, tuple[ToolResultMessage, CodeModeExecutionResult]] = {}
    calls: dict[int, dict[int, CodeModeCall]] = {}
    for message, details in code_mode_results(results):
        last[details.cell_id] = (message, details)
        calls.setdefault(details.cell_id, {}).update(
            (call.index, call) for call in details.calls
        )
    return [
        _closing_amendment(
            message.tool_call_id,
            message,
            details,
            CellClosing(reason="interrupted", status="cancelled"),
            # The saved results do not keep the observation's budget.
            max_chars=DEFAULT_MAX_OUTPUT_CHARS,
            wait_name=wait_name,
            cell_calls=[
                call if call.state != "running" else call.unfinished()
                for _, call in sorted(calls[cell_id].items())
            ],
        )
        for cell_id, (message, details) in last.items()
        if cell_id not in live_cell_ids
        and details.status == "running"
        and details.closing is None
    ]


def _unresumed_amendment(
    saved: SavedCodeCell, results: Sequence[ToolResultMessage], wait_name: str
) -> ToolResultAmendment | None:
    """The final record of a saved cell when the run ends before the cell
    resumes. The program stops as a live parked cell does, keeping its output
    and calls: the observation that waits for it, which only the run's
    cancellation ends, reports it cancelled; a program that waits in the
    background gets the closing record of its last saved observation."""
    records = sorted(saved.calls, key=lambda record: record.call.index)
    calls = [
        record.call.unfinished() if record.ended_in is None else record.call
        for record in records
    ]
    window_calls = [
        call
        for call, record in zip(calls, records, strict=True)
        if record.in_window(saved.window)
    ]
    stdout = StdoutCollector(
        saved.limits.max_output_chars, live_chars=LIVE_OUTPUT_CHARS
    )
    stdout.write(saved.stdout)
    end = SandboxResult(
        status="cancelled", duration_seconds=saved.program.state.elapsed_seconds
    )
    discarded = DiscardedWrites(
        keys=tuple(changed_writes(saved.store.values, saved.store_writes)),
        reason=STOPPED_BEFORE_END,
    )
    observer = saved.observer
    if observer is None:
        last = [
            observation
            for observation in code_mode_results(results)
            if observation[1].cell_id == saved.cell_id
        ]
        if not last or last[-1][1].closing is not None:
            return None
        message, last_details = last[-1]
        closing = CellClosing(
            reason="response_ended",
            status="terminated",
            stdout=stdout.text,
            calls=window_calls,
            tool_call_count=len(calls),
            images=shown_in(saved.images, saved.window),
        )
        return _closing_amendment(
            message.tool_call_id,
            message,
            last_details,
            closing,
            # The saved results do not keep the observation's budget.
            max_chars=DEFAULT_MAX_OUTPUT_CHARS,
            wait_name=wait_name,
            saved_closing=_saved_window(closing, stdout, DEFAULT_MAX_OUTPUT_CHARS),
            cell_calls=calls,
            end=end,
            discarded=discarded,
            elided_chars=stdout.dropped,
        )
    first = observer.number == 0
    details = CodeModeExecutionResult(
        cell_id=saved.cell_id,
        observation=observer.number,
        code=saved.code if first else "",
        status="cancelled",
        stdout=stdout.text,
        result=None,
        error=None,
        duration_seconds=end.duration_seconds,
        calls=window_calls,
        commit=None,
        tool_call_count=len(calls),
        images=shown_in(saved.images, saved.window),
        lost_store_writes=saved.lost_store_writes if first else None,
    )
    content = format_content(
        details,
        heading=observation_heading(details),
        status=details.status,
        cell_id=saved.cell_id,
        wait_name=wait_name,
        cell_calls=calls,
        max_chars=observer.max_chars,
        end=end,
        discarded=discarded,
        elided_chars=stdout.dropped,
        lost_store_writes=details.lost_store_writes,
    )
    return ToolResultAmendment(
        call_id=observer.call_id,
        result=ToolResult(
            content=content.text,
            details=_saved_window(details, stdout, observer.max_chars),
            is_error=True,
            full_value=content.full_value,
        ),
    )


class StoreLimitError(Exception):
    """A commit that would exceed a store limit, with the keys of the writes that
    would change the store at commit time."""

    def __init__(self, reason: str, keys: Sequence[str]) -> None:
        super().__init__(reason)
        self.keys = tuple(keys)


class _StoreCommits:
    """Store commits of one response.

    Each commit gets the next ordinal of the branch when its cell ends, so
    the fold over saved records gives the store of the live completion order in
    any message order. A commit stays here until a saved result reports it; it
    names the commit it follows, so a server stop before then also drops the
    saved commits that depend on it (`store_snapshot`). No cell waits for
    another cell's commit to be saved.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._commits: list[StoreCommit] = []
        # The highest ordinal of the dropped commits that a started cell of
        # this response reports; the report covers the dropped commits below it.
        self._reported_through = 0

    def snapshot(self, recorded_results: Sequence[Message]) -> StoreSnapshot:
        """The store for a new cell. The commits it lists as dropped stay listed
        until `reported` marks them."""
        with self._lock:
            return store_snapshot(
                recorded_results,
                self._commits,
                reported_through=self._reported_through,
            )

    def reported(self, snapshot: StoreSnapshot) -> None:
        """A cell started with `snapshot` and reports its dropped commits, so
        later cells do not."""
        with self._lock:
            self._reported_through = max(
                [self._reported_through, *(c.ordinal for c in snapshot.dropped)]
            )

    def commit(
        self, writes: Mapping[str, JsonValue], recorded_results: Sequence[Message]
    ) -> StoreCommit | None:
        """Raises StoreLimitError if the commit would exceed a store limit."""
        with self._lock:
            # Against the store at commit time: another cell may have changed it
            # since this one started.
            current = store_snapshot(recorded_results, self._commits)
            writes = changed_writes(current.values, writes)
            if not writes:
                return None
            error = commit_limit_error(current, writes)
            if error is not None:
                raise StoreLimitError(error, list(writes))
            commit = StoreCommit(
                ordinal=current.last_ordinal + 1,
                follows=current.last_applied,
                writes=writes,
            )
            self._commits.append(commit)
            return commit


class Program(BaseModel):
    """A program to run as a cell, with the tools it can call. It stays here, not
    in models.py: ToolStubs and SequentialCalls import models.py."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    code: str
    stubs: ToolStubs
    limits: SandboxLimits
    sequential_calls: Mapping[str, SequentialCalls]


class CodeCell:
    """One running program and its observations.

    The driver runs on its own thread. Each event (printed text, call start,
    progress, call end) goes to the attached observer, or waits in the window for
    the next one. The lock orders events with observer changes.

    A program call that waits for the user's input does not block: the program
    parks once it waits only for such calls (`_park`). The observation then
    ends with NestedInputWait, the cell is saved with the run (`saved`), and a
    continuation of that observation resumes the program (`resume`), in this
    process or another one. A program that parks with no observation waits in
    the background: it is saved the same way, and continues there once each of
    its requests has an answer (`continue_background`).
    """

    def __init__(
        self,
        *,
        cell_id: int,
        program: Program,
        shape: CodeModeShape,
        citations: CitationAllocator,
        store: _StoreCommits,
        invocation: ToolInvocation,
        context: ToolContext,
        image_resolver: ImageResolver | None,
        saved: SavedCodeCell | None = None,
    ) -> None:
        """A new cell, or with `saved` a parked one saved in another process,
        which `invocation` continues or observes. `shape` names the tools in
        the text the model reads."""
        self.id = cell_id
        self._image_resolver = image_resolver
        self._program = program
        self._shape = shape
        self._citations = citations
        self._store = store
        # The run call that started the cell; nested call ids use it.
        self._call_id = invocation.call_id
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._stopping = CancellationSignal()
        self._started_at = time.monotonic()
        self._tenant_id = metrics.current_tenant_id()
        self._calls: dict[int, CellCallRecord] = {}
        self._saved_chars = 0
        # The current window: its number, printed text, and events kept for the
        # next observer while none is attached.
        self._window = 0
        self._stdout = self._collector()
        # The images that the program showed, in order, once per file.
        self._images: list[ProgramImage] = []
        # image() calls that read a file now; with `_images`, they count
        # toward MAX_SHOWN_IMAGES.
        self._reading_images = 0
        self._events: list[CellEvent] = []
        self._progress_events = 0
        self._pending_stdout: list[str] = []
        self._pending_stdout_chars = 0
        # When the oldest pending text was printed; the observer's thread sends it
        # STDOUT_FLUSH_SECONDS later.
        self._pending_since = 0.0
        # The attached observer. After Stop it stays attached; `close` saves it.
        self._observer: CellObserver | None = None
        self._observations = 0
        self._source = invocation
        self._context = context
        # Decides the program's calls. It stays the gate of the call that
        # started the cell, or that rebuilt it in this process, so every
        # request of the cell belongs to that call and the run offers their
        # answers together. before_tool_call sees the step of the call that
        # started the cell, or for a cell rebuilt from a saved run, the step in
        # which it continued.
        self._gate: NestedCallGate | None = invocation.nested_calls
        self._staged_files: list[ChatFile] = []
        # Commits the store dropped before the cell started; observation 0
        # reports them.
        self._lost_store_writes: LostStoreWrites | None = None
        self._yielded: ObservationCut | None = None
        self._stop: StopReason | None = None
        # When the first stop was requested; the grace to end counts from it.
        self._stopped_at: float | None = None
        # The program's end, how the cell ended, and the keys of its store()
        # writes that did not commit; set together.
        self._end: SandboxResult | None = None
        self._ended_as: ClosedStatus | None = None
        self._discarded: DiscardedWrites | None = None
        self._commit: StoreCommit | None = None
        # The before_tool_call hook raised for a call of the program, until it
        # fails the run: the observation that reports the program's end raises
        # it, or else the cell's closing does.
        self._hook_failure: BeforeToolCallFailed | None = None
        # The final result was returned, or the response ended; events are dropped.
        self._closed = False
        # The last saved observation while it reports the cell running: its
        # call id, its result without the full value, its saved details and its
        # output budget; `_closing` amends it. A rebuilt cell takes it from the
        # recorded results.
        self._last: (
            tuple[str, ToolResultFields, CodeModeExecutionResult, int] | None
        ) = None
        # Observations taken but not yet formatted; `close` waits for them.
        self._formatting = 0
        self._program_store: ProgramStore | None = None
        # The parked program: it waits only for calls that wait for input. It
        # holds no worker and no running-cell slot.
        self._parked: SavedProgram | None = None
        # The observation that ended with NestedInputWait while the program is
        # parked; its continuation resumes the program.
        self._waiting: CellObserver | None = None
        # The requests that calls wait for, by call index, until the program
        # resumes with their answers.
        self._requests: dict[int, NestedInputRequest] = {}
        self._answers: dict[int, NestedInputAnswer | ToolResult] = {}
        # The IDs of the program's calls that wait in the turn's sequences.
        self._sequenced: set[str] = set()
        self._running_cells = _running_cells
        self._holds_slot = saved is None
        if saved is not None:
            self._restore(saved)
            return
        # Last, so a cell that exists holds a running-cell slot; `_end_program`
        # releases it.
        if not self._running_cells.acquire(self._tenant_id):
            raise _rejected(BUSY_MESSAGE)

    def _restore(self, saved: SavedCodeCell) -> None:
        """Take the state of a parked cell saved in another process."""
        self._call_id = saved.call_id
        self._started_at = time.monotonic() - saved.program.state.elapsed_seconds
        self._calls = {record.call.index: record for record in saved.calls}
        self._requests = dict(saved.requests)
        self._saved_chars = saved.saved_chars
        self._window = saved.window
        self._stdout.write(saved.stdout)
        self._images = list(saved.images)
        self._observations = saved.observations
        if saved.observer is not None:
            self._waiting = CellObserver(
                invocation=self._source,
                number=saved.observer.number,
                max_chars=saved.observer.max_chars,
            )
        self._staged_files = [file.restore() for file in saved.staged_files]
        self._lost_store_writes = saved.lost_store_writes
        self._program_store = ProgramStore(saved.store)
        # The final writes, those that shrink the store first: the store then
        # never holds more than at the program's start or at its park.
        for key, value in sorted(
            saved.store_writes.items(),
            key=lambda write: (
                entry_bytes(write[0], write[1])
                - entry_bytes(write[0], saved.store.values.get(write[0]))
            ),
        ):
            self._program_store.store(key, value)
        self._parked = saved.program
        observations = [
            observation
            for observation in code_mode_results(self._source.recorded_results)
            if observation[1].cell_id == self.id
        ]
        if observations:
            message, details = observations[-1]
            if details.status == "running" and details.closing is None:
                # The saved results do not keep the observation's budget.
                self._last = (
                    message.tool_call_id,
                    message,
                    details,
                    DEFAULT_MAX_OUTPUT_CHARS,
                )

    def saved(self) -> SavedCodeCell | None:
        """The cell's saved form while its program is parked for input."""
        with self._lock:
            waiting, parked, store = self._waiting, self._parked, self._program_store
            if parked is None or store is None:
                return None
            return SavedCodeCell(
                cell_id=self.id,
                call_id=self._call_id,
                code=self._program.code,
                limits=self._program.limits,
                observations=self._observations,
                window=self._window,
                observer=None
                if waiting is None
                else SavedObserver(
                    call_id=waiting.invocation.call_id,
                    number=waiting.number,
                    max_chars=waiting.max_chars,
                ),
                calls=list(self._calls.values()),
                requests=dict(self._requests),
                saved_chars=self._saved_chars,
                stdout=self._stdout.text,
                images=list(self._images),
                lost_store_writes=self._lost_store_writes,
                store=store.snapshot,
                store_writes=store.writes,
                citations=self._citations.mapping(),
                staged_files=[
                    SavedChatFile.capture(file) for file in self._staged_files
                ],
                program=parked,
            )

    def _collector(self) -> StdoutCollector:
        return StdoutCollector(
            self._program.limits.max_output_chars, live_chars=LIVE_OUTPUT_CHARS
        )

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def start(
        self, snapshot: StoreSnapshot, *, yield_seconds: float, max_chars: int
    ) -> ToolOutcome:
        """Run the program; returns observation 0 to the call that started it."""
        with self._lock:
            if self._observations:
                raise RuntimeError(f"Cell {self.id} already started")
            self._lost_store_writes = lost_store_writes(snapshot.dropped)
            self._program_store = ProgramStore(snapshot)
            observer = self._attach(self._source, self._context, max_chars)
        self._start_driver(observer.invocation, None)
        return self._observe(observer, yield_seconds)

    def resume(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        answers: list[NestedInputAnswer],
        *,
        yield_seconds: float,
    ) -> ToolOutcome:
        """Continue the observation that waited for the answers."""
        with self._lock:
            waiting, parked = self._waiting, self._parked
            if waiting is None or parked is None:
                raise _rejected(f"Cell {self.id} is not waiting for input.")
            self._take_answers(
                parked,
                {answered.request.request.request_id: answered for answered in answers},
            )
            self._waiting = None
            observer = self._attach(
                invocation, context, waiting.max_chars, number=waiting.number
            )
        self._start_driver(invocation, parked)
        return self._observe(observer, yield_seconds)

    def continue_background(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        answers: Mapping[str, NestedInputAnswer],
    ) -> list[str]:
        """Continue a program that waits in the background once `answers`, by
        request ID, answer each of its requests; returns those IDs, or none
        when it does not continue."""
        with self._lock:
            parked = self._parked
            request_ids = [
                request.request.request_id for request in self._requests.values()
            ]
            if (
                parked is None
                or self._observer is not None
                or self._waiting is not None
                or not request_ids
                or any(request_id not in answers for request_id in request_ids)
            ):
                return []
            self._take_answers(parked, answers)
            self._source = invocation
            self._context = context
        self._start_driver(invocation, parked)
        return request_ids

    def _take_answers(
        self, parked: SavedProgram, answers: Mapping[str, NestedInputAnswer]
    ) -> None:
        """Set how each waiting call runs when the parked program resumes;
        the caller holds the lock."""
        functions = self._program.stubs.functions
        for index, request in self._requests.items():
            answered = answers[request.request.request_id]
            record = self._calls[index]
            function = functions.get(record.call.function_name)
            action = function.tool.integration_action if function is not None else None
            unchanged = (
                function is not None
                and function.tool.name == record.call.tool_name
                and function.tool.id == record.call.tool_id
                and (action.action_id if action is not None else None)
                == record.call.integration_action_id
                and function.tool.tool_definition().parameters
                == parked.parameters.get(record.call.tool_name)
            )
            # A denial stands; an approval runs, and a form's answer
            # continues, only an unchanged tool.
            self._answers[index] = (
                answered
                if unchanged
                or (
                    answered.answer.decision != InputDecision.APPROVE
                    and answered.request.request.input_kind is not InputKind.FORM
                )
                else ToolResult(content=UNAVAILABLE_CALL_MESSAGE, is_error=True)
            )
        self._requests.clear()
        self._parked = None

    def _start_driver(
        self, invocation: ToolInvocation, parked: SavedProgram | None
    ) -> None:
        """The driver joins the run's work while the program runs, and each of
        its tool call threads until it ends (`track_detached`): the run drains
        only after calls that outlive the program end."""
        try:
            driver = start_thread_future(
                partial(self._drive, invocation, parked),
                name=f"code-mode-cell-{self.id}",
            )
            if invocation.run_work is not None:
                invocation.run_work.track_operation(driver)
        except Exception as error:
            logger.exception("Code mode cell %s could not start", self.id)
            self._end_program(
                SandboxResult(
                    status="failed",
                    error=f"The cell could not start: {type(error).__name__}: {error}",
                )
            )

    def observe(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        *,
        yield_seconds: float,
        max_chars: int,
        terminate: bool,
    ) -> ToolOutcome:
        """A wait observation: new output, the final result, or termination."""
        shape = self._shape
        with self._lock:
            if self._closed:
                raise _rejected(
                    closed_cell_text(
                        self.id, None, returned_end=True, run_name=shape.run_name
                    )
                )
            if self._observer is not None or self._waiting is not None:
                raise _rejected(
                    f"Cell {self.id} already has an active {shape.wait_name} call."
                )
            observer = self._attach(invocation, context, max_chars)
        if terminate:
            self.stop("terminated")
        return self._observe(observer, yield_seconds)

    def stop(self, reason: StopReason) -> None:
        """Stop the program; the first reason wins. No-op once it ended. A
        parked program ends at once."""
        with self._lock:
            if self._stop is not None or self._end is not None:
                return
            self._stop = reason
            self._stopped_at = time.monotonic()
            parked, self._parked = self._parked, None
            self._changed.notify_all()
        self._stopping.cancel()
        if parked is not None:
            self._end_program(
                SandboxResult(
                    status="cancelled", duration_seconds=parked.state.elapsed_seconds
                )
            )

    @property
    def parked(self) -> bool:
        """Whether the program is parked: it waits only for calls that wait
        for input."""
        with self._lock:
            return self._parked is not None

    @property
    def waiting_call_id(self) -> str | None:
        """The call whose observation ended with NestedInputWait while the
        parked program waits for its answers."""
        with self._lock:
            return None if self._waiting is None else self._waiting.invocation.call_id

    def wait_ended(self) -> None:
        """Wait for the program to end, at most STOP_GRACE_SECONDS after the first
        stop request."""
        with self._lock:
            stopped_at = (
                time.monotonic() if self._stopped_at is None else self._stopped_at
            )
            self._changed.wait_for(
                lambda: self._end is not None,
                max(0.0, stopped_at + STOP_GRACE_SECONDS - time.monotonic()),
            )

    def running_calls(self) -> list[str]:
        """Nested calls whose thread has not returned, as `[index] name`."""
        with self._lock:
            return [
                f"[{index}] {record.call.function_name}"
                for index, record in sorted(self._calls.items())
                if record.thread_alive
            ]

    def close(
        self, reason: CellClosingReason, recorded: Mapping[str, ToolResultMessage]
    ) -> ToolResultAmendment | None:
        """The final record of the cell when the response ends or the run pauses.

        An observation that Stop interrupted gets its result: the cell's end, or
        how it stopped. Otherwise the last saved observation, when it reports the
        cell running, gets the closing record after its result as the run
        recorded it (`recorded`, by call ID), which can differ from the result
        that the cell returned. None for a cell that already reported its end.
        """
        with self._lock:
            if self._closed:
                return None
            observer = self._observer or self._waiting
            taken = (
                self._take(observer, final=True)
                if observer is not None
                else self._closing(reason, recorded)
            )
        if isinstance(taken, ObservationCut):
            return ToolResultAmendment(
                call_id=taken.call_id, result=self._formatted(taken)
            )
        return taken

    def take_hook_failure(self) -> BeforeToolCallFailed | None:
        """The hook failure that no observation raised; it is then raised."""
        with self._lock:
            failure, self._hook_failure = self._hook_failure, None
            return failure

    def _closing(
        self, reason: CellClosingReason, recorded: Mapping[str, ToolResultMessage]
    ) -> ToolResultAmendment | None:
        """Close the cell: the closing record for its last saved observation, when
        that reports it running. The caller holds the lock."""
        # An observation being formatted may still report the cell running.
        self._changed.wait_for(lambda: self._formatting == 0)
        self._closed = True
        if self._last is None:
            return None
        call_id, result, details, budget = self._last
        result = recorded.get(call_id, result)
        if isinstance(result.details, CodeModeExecutionResult):
            details = result.details
        status = self._final_status()
        end = self._end
        # A terminated cell's heading says that it stopped; its end adds nothing.
        ended = end if end is not None and status != "terminated" else None
        closing = CellClosing(
            reason=reason,
            status=status,
            stdout=self._stdout.text,
            calls=self._window_calls(final=True),
            commit=self._commit,
            tool_call_count=len(self._calls),
            images=shown_in(self._images, self._window),
            result=None if ended is None else ended.result,
            error=None if ended is None else ended.error,
        )
        return _closing_amendment(
            call_id,
            result,
            details,
            closing,
            max_chars=budget,
            wait_name=self._shape.wait_name,
            saved_closing=_saved_window(closing, self._stdout, budget),
            cell_calls=self._cell_calls(final=True),
            end=end,
            discarded=self._discarded,
            elided_chars=self._stdout.dropped,
        )

    def _attach(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        max_chars: int,
        *,
        number: int | None = None,
    ) -> CellObserver:
        """Make `invocation` the observer and send it the window so far; the
        caller holds the lock. A `number` continues that observation."""
        observer = CellObserver(
            invocation=invocation,
            number=self._observations if number is None else number,
            max_chars=max_chars,
        )
        if number is None:
            self._observations += 1
        self._observer = observer
        self._source = invocation
        self._context = context
        self._yielded = None
        for _, record in sorted(self._calls.items()):
            if record.started_in < self._window and record.in_window(self._window):
                self._publish(CodeModeCallStarted(call=record.call))
        for event in self._events:
            self._publish(event)
        self._events.clear()
        return observer

    def _observe(self, observer: CellObserver, yield_seconds: float) -> ToolOutcome:
        """The observation's result, or NestedInputWait once the program parks:
        the requests of its calls, which the run saves."""
        deadline = time.monotonic() + yield_seconds
        cancellation = observer.invocation.cancellation

        def wake() -> None:
            with self._lock:
                self._changed.notify_all()

        with cancellation.on_cancel(wake), self._lock:
            while not (
                self._end is not None
                or self._yielded is not None
                or self._parked is not None
                or cancellation.cancelled
            ):
                now = time.monotonic()
                if now >= deadline:
                    break
                if self._pending_stdout:
                    flush_at = self._pending_since + STDOUT_FLUSH_SECONDS
                    if now >= flush_at:
                        self._flush_stdout()
                        continue
                    self._changed.wait(min(deadline, flush_at) - now)
                else:
                    self._changed.wait(deadline - now)
            cut, self._yielded = self._yielded, None
            if cut is None:
                if cancellation.cancelled:
                    raise AgentCancelled()
                if self._parked is not None:
                    self._flush_stdout()
                    # The window so far stays for the continuation's result.
                    self._observer = None
                    self._waiting = observer
                    return NestedInputWait(
                        requests=[
                            request for _, request in sorted(self._requests.items())
                        ]
                    )
                cut = self._take(observer, final=False)
            failure = None
            if cut.end is not None:
                failure, self._hook_failure = self._hook_failure, None
        result = self._formatted(cut)
        if failure is not None:
            raise failure
        return result

    def _final_status(self) -> ClosedStatus:
        """How the cell ended, or how it is stopping; the caller holds the lock."""
        if self._ended_as is not None:
            return self._ended_as
        return "cancelled" if self._stop == "cancelled" else "terminated"

    def _window_calls(self, *, final: bool) -> list[CodeModeCall]:
        """Calls that ended in the window, and calls still running; the caller
        holds the lock."""
        return [
            call
            for call in self._cell_calls(final=final)
            if self._calls[call.index].in_window(self._window)
        ]

    def _cell_calls(self, *, final: bool) -> list[CodeModeCall]:
        """Every call of the cell in index order. A call still running is
        unfinished when nothing reports it later; the caller holds the lock."""
        return [
            record.call.unfinished()
            if record.ended_in is None and final
            else record.call
            for _, record in sorted(self._calls.items())
        ]

    def _take(self, observer: CellObserver, *, final: bool) -> ObservationCut:
        """End the observation and start a new window. `final` reports the cell's
        end even when its program has not ended. The caller holds the lock and
        passes the cut to `_formatted`."""
        self._flush_stdout()
        end = self._end
        status: CodeModeStatus = (
            self._final_status() if final else (self._ended_as or "running")
        )
        budget = observer.max_chars
        details = CodeModeExecutionResult(
            cell_id=self.id,
            observation=observer.number,
            code=self._program.code if observer.number == 0 else "",
            status=status,
            stdout=self._stdout.text,
            result=None if end is None else end.result,
            error=TERMINATED_MESSAGE
            if status == "terminated"
            else (None if end is None else end.error),
            duration_seconds=time.monotonic() - self._started_at
            if end is None
            else end.duration_seconds,
            calls=self._window_calls(final=final),
            commit=self._commit,
            tool_call_count=len(self._calls),
            images=shown_in(self._images, self._window),
            lost_store_writes=self._lost_store_writes if observer.number == 0 else None,
        )
        cut = ObservationCut(
            call_id=observer.invocation.call_id,
            details=details,
            saved=_saved_window(details, self._stdout, budget),
            max_chars=budget,
            cell_calls=self._cell_calls(final=final),
            end=end,
            discarded=self._discarded,
            elided_chars=self._stdout.dropped,
        )
        self._window += 1
        self._stdout = self._collector()
        self._progress_events = 0
        self._observer = None
        if end is not None or final:
            self._closed = True
        self._formatting += 1
        return cut

    def _formatted(self, cut: ObservationCut) -> ToolResult:
        """The result of a taken observation; formats outside the lock."""
        status = cut.details.status
        formatted: ToolResult | None = None
        try:
            content = format_content(
                cut.details,
                heading=observation_heading(cut.details),
                status=status,
                cell_id=cut.details.cell_id,
                wait_name=self._shape.wait_name,
                cell_calls=cut.cell_calls,
                max_chars=cut.max_chars,
                end=cut.end,
                discarded=cut.discarded,
                elided_chars=cut.elided_chars,
                lost_store_writes=cut.details.lost_store_writes,
            )
            formatted = ToolResult(
                content=content.text,
                details=cut.saved,
                is_error=status in _ERROR_STATUSES,
                full_value=content.full_value,
            )
            return formatted
        finally:
            with self._lock:
                if formatted is not None and status == "running":
                    self._last = (
                        cut.call_id,
                        formatted.model_copy(update={"full_value": None}),
                        cut.saved,
                        cut.max_chars,
                    )
                self._formatting -= 1
                self._changed.notify_all()

    # Events; `_publish` and `_emit` need the lock.

    def _publish(self, details: CellEvent) -> None:
        if self._observer is None:
            return
        try:
            self._observer.invocation.update(ToolProgress(details=details))
        except AgentCancelled:
            pass

    def _emit(self, details: CellEvent) -> None:
        if self._closed:
            return
        if self._observer is not None:
            if isinstance(details, CodeModeStdout):
                self._buffer_stdout(details.text)
            else:
                self._flush_stdout()
                self._publish(details)
            return
        events = self._events
        if isinstance(details, CodeModeStdout) and events:
            previous = events[-1]
            if isinstance(previous, CodeModeStdout):
                events[-1] = CodeModeStdout(text=previous.text + details.text)
                return
        # An approval card shows once, so it is always kept.
        if isinstance(details, CodeModeCallProgress) and not isinstance(
            details.details, (CommandApprovalRequest, CommandApprovalResolved)
        ):
            if self._progress_events >= MAX_BUFFERED_PROGRESS_EVENTS:
                return
            self._progress_events += 1
        events.append(details)

    def _buffer_stdout(self, text: str) -> None:
        self._pending_stdout.append(text)
        self._pending_stdout_chars += len(text)
        if self._pending_stdout_chars >= STDOUT_FLUSH_CHARS:
            self._flush_stdout()
        elif len(self._pending_stdout) == 1:
            self._pending_since = time.monotonic()
            self._changed.notify_all()

    def _flush_stdout(self) -> None:
        """Send the buffered printed text to the attached observer."""
        if not self._pending_stdout:
            return
        text = "".join(self._pending_stdout)
        self._pending_stdout.clear()
        self._pending_stdout_chars = 0
        self._publish(CodeModeStdout(text=text))

    def _send(self, details: CellEvent) -> None:
        with self._lock:
            self._emit(details)

    # Driver

    def _drive(self, invocation: ToolInvocation, parked: SavedProgram | None) -> None:
        """Run the program, or continue the parked one once the cell takes a
        running-cell slot, which it waits for, until it ends or parks."""
        # The cell's span is the parent of its nested tool spans.
        with (
            invocation.cancellation.on_cancel(lambda: self.stop("cancelled")),
            function_span(CELL_SPAN_NAME, input=self._program.code) as span,
        ):
            end: SandboxResult | ParkedProgram
            if parked is None:
                end = self._execute(invocation, None)
            elif parked.monty_version != PROGRAM_VERSION:
                end = SandboxResult(status="failed", error=PROGRAM_VERSION_MESSAGE)
            elif self._running_cells.acquire(self._tenant_id, wait=self._stopping):
                with self._lock:
                    self._holds_slot = True
                    self._started_at = time.monotonic() - parked.state.elapsed_seconds
                end = self._execute(invocation, parked)
            else:
                end = SandboxResult(
                    status="cancelled", error="The execution was cancelled."
                )
            if isinstance(end, ParkedProgram):
                span.span_data.output = "parked"
                return
            self._end_program(end)
            with self._lock:
                status = self._final_status()
                span.span_data.output = status
                if status in _ERROR_STATUSES:
                    span.set_error({"message": end.error or status, "data": None})
                span.span_data.metadata = {
                    "code_mode.cell_id": self.id,
                    "code_mode.status": status,
                    "code_mode.duration_seconds": end.duration_seconds,
                    "code_mode.tool_call_count": len(self._calls),
                    "code_mode.tool_names": sorted(
                        {record.call.tool_name for record in self._calls.values()}
                    ),
                }

    def _execute(
        self, invocation: ToolInvocation, parked: SavedProgram | None
    ) -> SandboxResult | ParkedProgram:
        program = self._program
        store = self._program_store
        if store is None:
            raise RuntimeError(f"Cell {self.id} has no store")
        try:
            ended = execute_program(
                program.code,
                stubs=program.stubs.program_text(program.code),
                function_names=frozenset(program.stubs.functions),
                plain_functions=store.functions,
                async_functions=program.stubs.async_functions,
                blocking_functions={IMAGE_FUNCTION: self._image},
                global_values=program.stubs.global_values,
                handler=self._call,
                cancellation=self._stopping,
                limits=program.limits,
                on_print=self._print,
                on_yield=self._yield_control,
                # While the program runs, its driver holds the run's work.
                on_call_started=None
                if invocation.run_work is None
                else invocation.run_work.track_detached,
                on_call_queued=self._queue_call,
                park=self._park,
                parked=ParkedProgram(
                    state=parked.state, snapshot=parked.dump.restore().content
                )
                if parked is not None
                else None,
            )
        except BaseException as error:
            logger.exception("Code mode cell %s stopped with an error", self.id)
            return SandboxResult(
                status="failed", error=f"{type(error).__name__}: {error}"
            )
        if isinstance(ended, SandboxResult) and ended.error is not None:
            missing = _MISSING_FUNCTION.search(ended.error)
            hint = (
                None
                if missing is None
                else program.stubs.missing_function_hint(missing["name"])
            )
            if hint is not None:
                return ended.model_copy(update={"error": f"{ended.error}\n{hint}"})
        return ended

    def _park(self, parked: ParkedProgram | None) -> bool:
        """Keep the program while it waits only for calls that wait for input.
        Refuse it when it could not be dumped or its dump does not fit
        MAX_SUSPENDED_BYTES (None), its calls' arguments cannot be saved, or
        the cell stops: then each such call ends its request and fails, and
        the program continues. The dump's reservation of that budget, which
        the sandbox passes on, ends when nothing holds the saved program."""
        with self._lock:
            if parked is not None and not self._stopping.cancelled:
                functions = self._program.stubs.functions
                try:
                    saved = SavedProgram(
                        # A JSON copy of each call's keyword arguments, to save;
                        # the resumed call converts them to tool arguments.
                        state=parked.state.model_copy(
                            update={
                                "waiting": {
                                    call_id: external.model_copy(
                                        update={
                                            "kwargs": json_value(
                                                external.kwargs,
                                                f"The arguments of {external.function_name}()",
                                                MAX_TOOL_ARGUMENT_BYTES,
                                            ).value
                                        }
                                    )
                                    for call_id, external in parked.state.waiting.items()
                                }
                            }
                        ),
                        dump=SavedChatFile(
                            filename=f"code-cell-{self.id}.dump",
                            content=parked.snapshot,
                        ),
                        monty_version=PROGRAM_VERSION,
                        # The full schema: a saved call can carry overridden
                        # arguments that the model-facing schema omits.
                        parameters={
                            record.call.tool_name: functions[record.call.function_name]
                            .tool.tool_definition()
                            .parameters
                            for record in (
                                self._calls[index] for index in self._requests
                            )
                        },
                    )
                except (TypeError, ValueError):
                    # The copy of the keyword arguments can exceed the bound
                    # that their tool arguments met; refused like a dump that
                    # does not fit.
                    saved = None
            else:
                saved = None
            if saved is not None and parked is not None:
                weakref.finalize(saved, suspended_bytes.release, len(parked.snapshot))
                self._parked = saved
                self._release_slot()
                self._changed.notify_all()
                return True
            requests = list(self._requests.values())
            for index in self._requests:
                self._answers[index] = ToolResult(
                    content=PARK_REFUSED_MESSAGE.format(
                        name=self._calls[index].call.function_name
                    ),
                    is_error=True,
                )
            self._requests.clear()
        ender = self._gate or self._source.input_requests
        if ender is not None:
            for request in requests:
                ender.withdraw(request)
        return False

    def _release_slot(self) -> None:
        """Give back the running-cell slot; the caller holds the lock."""
        if self._holds_slot:
            self._holds_slot = False
            self._running_cells.release(
                self._tenant_id, time.monotonic() - self._started_at
            )

    def _end_program(self, end: SandboxResult) -> None:
        """Commit the program's store writes, make its end visible, end the
        requests of calls that still wait, and release the cell's running-cell
        slot."""
        requests: list[NestedInputRequest] = []
        try:
            # Calls the program never awaited stop with it.
            self._stopping.cancel()
            with self._lock:
                sequenced, self._sequenced = self._sequenced, set()
            for sequential in self._program.sequential_calls.values():
                sequential.drop(sequenced)
            with self._lock:
                store = self._program_store
                # Under the lock with the end, so the observation that reports the
                # end has the commit. A cell whose closing record was already
                # saved reported that it stopped, so it commits nothing: no saved
                # record would hold the commit, and later commits that follow it
                # would be dropped.
                commit: StoreCommit | None = None
                commits = end.commits_store and not self._closed and store is not None
                discarded = (
                    None
                    if commits or store is None
                    else DiscardedWrites(
                        keys=tuple(store.changed_writes), reason=STOPPED_BEFORE_END
                    )
                )
                if commits and store is not None:
                    try:
                        commit = self._store.commit(
                            store.writes, self._source.recorded_results
                        )
                    except StoreLimitError as error:
                        discarded = DiscardedWrites(keys=error.keys, reason=str(error))
                self._commit = commit
                self._discarded = discarded
                requests = list(self._requests.values())
                self._requests.clear()
                for record in self._calls.values():
                    if record.ended_in is None:
                        self._record(record.call.unfinished())
                self._ended_as = (
                    "terminated"
                    if end.status == "cancelled" and self._stop == "terminated"
                    else end.status
                )
                self._end = end
                metrics.observe_program_end(
                    self._tenant_id, self._ended_as, end.duration_seconds
                )
                self._changed.notify_all()
        finally:
            with self._lock:
                self._release_slot()
            ender = self._gate or self._source.input_requests
            if ender is not None:
                for request in requests:
                    ender.withdraw(request)

    def _print(self, text: str) -> None:
        with self._lock:
            live = self._stdout.write(text)
            if live:
                self._emit(CodeModeStdout(text=live))

    def _yield_control(self) -> None:
        """End the observation at the yield, so output after it goes to the next
        observation, however soon the observer wakes."""
        with self._lock:
            if self._observer is not None:
                self._yielded = self._take(self._observer, final=False)
                self._changed.notify_all()

    def _image(self, ref: object) -> str:
        """Answer a program's image() call, on a call thread: the model gets
        the image that `ref` names with the observation of the window in
        which it is shown. Returns its chat file ID."""
        if not isinstance(ref, str) or not ref.strip():
            raise TypeError(
                "image() takes the ID of a file of this chat or the path of a "
                "file in your VM, as a str."
            )
        if self._image_resolver is None:
            raise ValueError("This chat keeps no files, so it shows no images.")
        reference = ref.strip()
        with self._lock:
            # A chat file does not change, so a repeated ID reuses its image;
            # a VM file can change, so each call reads its path again.
            known = next(
                (
                    image.image.file_id
                    for image in self._images
                    if image.image.file_id == reference
                    or (image.reference == reference and not image.image.saved)
                ),
                None,
            )
            if known is not None:
                return known
            if len(self._images) + self._reading_images >= MAX_SHOWN_IMAGES:
                raise ValueError(
                    f"A program can show at most {MAX_SHOWN_IMAGES} images."
                )
            self._reading_images += 1
            reader = self._context.sandbox_read_file
        try:
            found = self._image_resolver(reference, reader, self._stopping)
        except BaseException as error:
            with self._lock:
                self._reading_images -= 1
            if isinstance(error, FileReferenceError):
                raise ValueError(str(error)) from error
            if isinstance(error, AgentCancelled):
                raise RuntimeError(CANCELLED_CALL_MESSAGE) from error
            raise
        with self._lock:
            # The read gives its slot to its image in one step, so a parallel
            # call cannot take the slot.
            self._reading_images -= 1
            # A stopped program, or one that ended without awaiting the call,
            # shows nothing more.
            shown = not self._stopping.cancelled
            if shown and all(
                image.image.file_id != found.file_id for image in self._images
            ):
                self._images.append(
                    ProgramImage(
                        reference=reference,
                        window=self._window,
                        image=ShownImage(
                            file_id=found.file_id, saved=found.saved_from_vm
                        ),
                    )
                )
        if not shown and found.saved_from_vm:
            # The chat's delete finds only the files that its images list.
            get_default_file_store().delete_file(found.file_id, error_on_missing=False)
        return found.file_id

    def _queue_call(self, external: ExternalCall) -> None:
        """Queue a call of a sequential tool in its sequence, in program
        order."""
        function = self._program.stubs.functions.get(external.function_name)
        sequential = (
            None
            if function is None
            else self._program.sequential_calls.get(function.tool.name)
        )
        if sequential is None:
            return
        call_id = nested_call_id(self._call_id, external.index)
        with self._lock:
            self._sequenced.add(call_id)
        sequential.queue(self._call_id, call_id)

    def _call(self, external: ExternalCall) -> object:
        with self._lock:
            record = self._calls.get(external.index)
            answered = self._answers.pop(external.index, None)
        resumed = (
            answered
            if isinstance(answered, NestedInputAnswer)
            and answered.request.request.input_kind is InputKind.FORM
            else None
        )
        answer: ToolResult | None = (
            answered
            if isinstance(answered, ToolResult)
            else answered.answer.result
            or ToolResult(content=DENIED_CALL_MESSAGE, is_error=True)
            if answered is not None
            and resumed is None
            and answered.answer.decision != InputDecision.APPROVE
            else None
        )
        approval_id = (
            answered.request.request.request_id
            if isinstance(answered, NestedInputAnswer)
            and answered.request.request.approval
            and answer is None
            else None
        )
        function = self._program.stubs.functions.get(external.function_name)
        if function is None:
            # Only a resumed call can name a tool that is gone; `resume`
            # answered it.
            text = (answer or ToolResult(content=UNAVAILABLE_CALL_MESSAGE)).content
            if record is not None:
                with self._lock:
                    self._record(
                        _bounded_call(record.call.failed(text), MAX_SAVED_CALL_CHARS)
                    )
            raise RuntimeError(text)
        sequential = self._program.sequential_calls.get(function.tool.name)
        # The tool gets all of the arguments; the cell keeps a bounded copy.
        try:
            copied = tool_arguments(function, external.kwargs)
        except Exception:
            # The call never takes its turn, so it leaves the sequence.
            if sequential is not None:
                sequential.release(
                    nested_call_id(self._call_id, external.index), awaits_input=False
                )
            raise
        arguments = cast(dict[str, JsonValue], copied.value)
        with self._lock:
            if record is None:
                record = CellCallRecord(
                    call=CodeModeCall(
                        index=external.index,
                        id=nested_call_id(self._call_id, external.index),
                        tool_name=function.tool.name,
                        tool_id=function.tool.id,
                        integration_action_id=(
                            function.tool.integration_action.action_id
                            if function.tool.integration_action is not None
                            else None
                        ),
                        display_name=function.tool.display_name,
                        function_name=function.function_name,
                        arguments=_bounded_arguments(
                            arguments, MAX_SAVED_CALL_CHARS, copied.text
                        ),
                        state="running",
                    ),
                    started_in=self._window,
                )
                self._calls[external.index] = record
                self._emit(CodeModeCallStarted(call=record.call))
            else:
                record.thread_alive = True
            started = record.call
            context = self._context.model_copy(
                update={
                    "chat_files": merged_chat_files(
                        self._context.chat_files, self._staged_files
                    )
                }
            )
            source = self._source
        gate = self._gate
        # The arguments that the tool runs with, and whether they are the
        # result of the tool's `prepare_arguments`. The record of the call
        # keeps the program's arguments.
        run_arguments = arguments
        prepared = False
        behind_waiting_call = False
        try:
            if sequential is not None and not sequential.take(
                self._call_id, started.id, self._stopping
            ):
                behind_waiting_call = True
                return AWAITS_INPUT
            if (
                isinstance(answered, NestedInputAnswer)
                and answer is None
                and answered.request.request.arguments_prepared
                and answered.request.nested_call is not None
            ):
                # An approved call runs with the arguments that the user saw.
                run_arguments = deepcopy(answered.request.nested_call.arguments)
                prepared = True
            elif (
                answered is not None
                and answer is None
                and function.tool.prepares_arguments
            ):
                # The tool got its step while the call waited: its arguments
                # would not be the arguments that the user approved.
                answer = ToolResult(content=CHANGED_CALL_MESSAGE, is_error=True)
            elif answer is None and function.tool.prepares_arguments:
                # As for a direct call: before the run's hook and the
                # user's approval, which get the prepared arguments.
                try:
                    run_arguments = function.tool.prepare_arguments(
                        started.id,
                        arguments,
                        self._stopping,
                        run_id=gate.run_id if gate is not None else None,
                    )
                    prepared = True
                except ToolCallException as error:
                    logger.warning(
                        "Tool call rejected by %s: %s", function.tool.name, error
                    )
                    answer = ToolResult(content=error.llm_facing_message, is_error=True)
            # An answered call runs, or gets its answer's result; others ask
            # the run's hook, then the user's approval, as a direct call does.
            decided = (
                answer
                if answered is not None or answer is not None or gate is None
                else gate.decide(
                    ToolCall(
                        id=started.id, name=function.tool.name, arguments=run_arguments
                    ),
                    arguments_prepared=prepared,
                )
            )
            if isinstance(decided, NestedInputRequest):
                with self._lock:
                    self._requests[external.index] = decided
                    # The call keeps its request's ID through its end, so
                    # replay shows the request on the call.
                    waiting = self._calls[external.index]
                    waiting.call = waiting.call.model_copy(
                        update={"approval_id": decided.request.request_id}
                        if decided.request.approval
                        else {
                            "question_request_ids": [
                                *waiting.call.question_request_ids,
                                decided.request.request_id,
                            ]
                        }
                    )
                return AWAITS_INPUT
            return self._run_call(
                function,
                started,
                run_arguments,
                context,
                source,
                decided,
                arguments_prepared=prepared,
                resumed=resumed,
                approval_id=approval_id,
            )
        except AgentCancelled as error:
            # The program sees an error; the cell's end records the call as
            # unfinished.
            raise RuntimeError(CANCELLED_CALL_MESSAGE) from error
        except BeforeToolCallFailed as failed:
            # A policy failure: the program stops without seeing it, and the
            # observation that reports its end fails the run.
            with self._lock:
                if self._hook_failure is None:
                    self._hook_failure = failed
                self._record(
                    _bounded_call(started.failed(str(failed)), MAX_SAVED_CALL_CHARS)
                )
            self._stopping.cancel()
            raise
        except Exception as error:
            failed = started.failed(str(error) or type(error).__name__)
            with self._lock:
                if self._calls[external.index].ended_in is None:
                    self._record(_bounded_call(failed, MAX_SAVED_CALL_CHARS))
            raise
        finally:
            with self._lock:
                self._calls[external.index].thread_alive = False
                awaits_input = behind_waiting_call or external.index in self._requests
            if sequential is not None:
                sequential.release(started.id, awaits_input=awaits_input)

    def _run_call(
        self,
        function: ToolFunction,
        started: CodeModeCall,
        arguments: dict[str, JsonValue],
        context: ToolContext,
        source: ToolInvocation,
        decided: ToolResult | None,
        *,
        arguments_prepared: bool = False,
        resumed: NestedInputAnswer | None = None,
        approval_id: str | None = None,
    ) -> object:
        cites = function.result.cites and decided is None
        start = (
            self._citations.reserve(context.next_citation_num)
            if cites
            else context.next_citation_num
        )
        used: dict[int, str] = {}
        try:
            if decided is not None:
                result = decided
            else:
                outcome = self._tool_result(
                    function,
                    started,
                    arguments,
                    context,
                    source,
                    start,
                    arguments_prepared=arguments_prepared,
                    resumed=resumed,
                    approval_id=approval_id,
                )
                if isinstance(outcome, NestedInputRequest):
                    with self._lock:
                        self._requests[started.index] = outcome
                        waiting = self._calls[started.index]
                        waiting.call = waiting.call.model_copy(
                            update={
                                "question_request_ids": [
                                    *waiting.call.question_request_ids,
                                    outcome.request.request_id,
                                ]
                            }
                        )
                    return AWAITS_INPUT
                result = outcome
            details = durable_details(result.details)
            if isinstance(details, SearchDocsResponse):
                used = dict(details.citation_mapping)
        finally:
            if cites:
                self._citations.release(used)
        # Bounded before the lock; `_record` cuts it further once the cell's
        # budget is spent.
        ended = _bounded_call(
            started.model_copy(
                update={
                    "content": result.content,
                    "state": "error" if result.is_error else "ok",
                    "details": details,
                    "metadata": result.metadata
                    if isinstance(result.metadata, SearchPlanningResult)
                    else None,
                }
            ),
            MAX_SAVED_CALL_CHARS,
        )
        with self._lock:
            if self._calls[started.index].ended_in is None:
                self._record(ended)
        return program_value(function, result)

    def _tool_result(
        self,
        function: ToolFunction,
        started: CodeModeCall,
        arguments: dict[str, JsonValue],
        context: ToolContext,
        source: ToolInvocation,
        citation_start: int,
        *,
        arguments_prepared: bool = False,
        resumed: NestedInputAnswer | None = None,
        approval_id: str | None = None,
    ) -> ToolResult | NestedInputRequest:
        inner_tool = function.tool
        inner_context = context.model_copy(
            update={
                "program_call": True,
                "next_citation_num": citation_start,
                "citation_mapping": {
                    **context.citation_mapping,
                    **self._citations.mapping(),
                },
            }
        )
        inner_invocation = ToolInvocation(
            call_id=started.id,
            call_index=0,
            arguments=arguments,
            arguments_prepared=arguments_prepared,
            in_program=True,
            approval_id=approval_id,
            input_requests=source.input_requests,
            run_id=source.run_id,
            cancellation=self._stopping,
            update=lambda progress: self._send(
                CodeModeCallProgress(
                    index=started.index,
                    content=progress.content,
                    details=progress.details,
                )
            ),
            messages=source.messages,
            recorded_results=source.recorded_results,
            agents=None,
            run_work=source.run_work,
            trace_metadata={
                "code_mode.call_id": self._call_id,
                "code_mode.cell_id": self.id,
                "code_mode.index": started.index,
                "code_mode.function_name": started.function_name,
            },
        )
        with cancellation_scope(self._stopping):
            return _call_result(inner_tool, inner_invocation, inner_context, resumed)

    def _record(self, call: CodeModeCall) -> None:
        """Bound, keep and send an ended call; the caller holds the lock."""
        remaining = MAX_SAVED_EXECUTION_CHARS - self._saved_chars
        limit = min(MAX_SAVED_CALL_CHARS, max(MIN_SAVED_CALL_CHARS, remaining))
        if limit < MAX_SAVED_CALL_CHARS:
            call = _bounded_call(call, limit)
        self._saved_chars += _saved_call_chars(call)
        record = self._calls[call.index]
        record.call = call
        record.ended_in = self._window
        self._emit(CodeModeCallFinished(call=call))


class CodeCells:
    """The cells of the owning agent's current run (one response).

    Ids are unique in a conversation branch: 1 + the highest id in the recorded
    messages and in this response. When the response ends, `finish` stops every
    open cell and returns the final records; no new cell starts until `reopen`
    at the start of the agent's next run. A cell whose program waits for the
    user's input is saved when the run suspends (`saved`, `restore`).
    """

    def __init__(
        self, shape: CodeModeShape, image_resolver: ImageResolver | None = None
    ) -> None:
        """`image_resolver` reads the images that programs show with image();
        None for a chat that keeps no files."""
        self.shape = shape
        self.image_resolver = image_resolver
        self._lock = threading.Lock()
        self._open()

    def _open(self) -> None:
        self._cells: dict[int, CodeCell] = {}
        self._highest_id = 0
        self._finished = False
        self._citations = CitationAllocator()
        self._store = _StoreCommits()
        # Cells saved by a run that suspended in another process, by cell id;
        # `resume`, `continue_open` or `wait` builds each one.
        self._saved: dict[int, SavedCodeCell] = {}

    def start(
        self,
        program: Program,
        invocation: ToolInvocation,
        context: ToolContext,
        *,
        yield_seconds: float,
        max_chars: int,
    ) -> ToolOutcome:
        """Start `program` as a new cell and return its first observation."""
        with self._lock:
            if self._finished:
                raise _rejected("The response has ended; no new cell can start.")
            # Saved cells of a restored run stay open until they end.
            open_ids = sorted(
                {
                    *(
                        cell_id
                        for cell_id, cell in self._cells.items()
                        if not cell.closed
                    ),
                    *self._saved,
                }
            )
            if len(open_ids) >= MAX_OPEN_CELLS:
                names = ", ".join(str(cell_id) for cell_id in open_ids)
                wait = self.shape.wait_name
                raise _rejected(
                    f"At most {MAX_OPEN_CELLS} cells can be open in one response. "
                    f"Open cells: {names}. Get their results with {wait}, or stop "
                    f"one with {wait}(cell_id=N, terminate=true)."
                )
            history = _recorded_cell_ids(invocation.recorded_results)
            cell_id = max(self._highest_id, *history, 0) + 1
            snapshot = self._store.snapshot(invocation.recorded_results)
            cell = CodeCell(
                shape=self.shape,
                image_resolver=self.image_resolver,
                cell_id=cell_id,
                program=program,
                citations=self._citations,
                store=self._store,
                invocation=invocation,
                context=context,
            )
            # Only a cell that exists reports the dropped commits; one rejected
            # as busy leaves them for the next cell.
            self._store.reported(snapshot)
            self._highest_id = cell_id
            self._cells[cell_id] = cell
        return cell.start(snapshot, yield_seconds=yield_seconds, max_chars=max_chars)

    def wait(
        self,
        cell_id: int,
        invocation: ToolInvocation,
        context: ToolContext,
        *,
        programs: Callable[[str, SandboxLimits], Program],
        yield_seconds: float,
        max_chars: int,
        terminate: bool,
    ) -> ToolOutcome:
        """Observe a cell. A saved cell gets its program from `programs`, as
        for `resume`."""
        with self._lock:
            cell = self._cells.get(cell_id)
            saved = self._saved.get(cell_id)
            if cell is None and saved is not None:
                if saved.observer is not None:
                    raise _rejected(
                        f"Cell {cell_id} already has an active {self.shape.wait_name} call."
                    )
                cell = CodeCell(
                    shape=self.shape,
                    image_resolver=self.image_resolver,
                    cell_id=cell_id,
                    program=programs(saved.code, saved.limits),
                    citations=self._citations,
                    store=self._store,
                    invocation=invocation,
                    context=context,
                    saved=saved,
                )
                self._cells[cell_id] = cell
                del self._saved[cell_id]
        if cell is None or cell.closed:
            observations = [
                details
                for _, details in code_mode_results(invocation.recorded_results)
                if details.cell_id == cell_id
            ]
            if observations:
                raise _rejected(
                    closed_cell_text(
                        cell_id,
                        next(
                            (
                                details.closing
                                for details in observations
                                if details.closing is not None
                            ),
                            None,
                        ),
                        returned_end=observations[-1].status != "running",
                        run_name=self.shape.run_name,
                    )
                )
        if cell is None:
            raise _rejected(f"Cell {cell_id} does not exist.")
        return cell.observe(
            invocation,
            context,
            yield_seconds=yield_seconds,
            max_chars=max_chars,
            terminate=terminate,
        )

    def resume(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        answers: list[NestedInputAnswer],
        *,
        programs: Callable[[str, SandboxLimits], Program],
        yield_seconds: float,
    ) -> ToolOutcome:
        """Continue the observation of `invocation`'s call that waited for the
        answers. A saved cell gets its program from `programs`, which builds
        it with the current tools."""
        with self._lock:
            saved = next(
                (
                    saved
                    for saved in self._saved.values()
                    if saved.observer is not None
                    and saved.observer.call_id == invocation.call_id
                ),
                None,
            )
            if saved is not None:
                cell: CodeCell | None = CodeCell(
                    shape=self.shape,
                    image_resolver=self.image_resolver,
                    cell_id=saved.cell_id,
                    program=programs(saved.code, saved.limits),
                    citations=self._citations,
                    store=self._store,
                    invocation=invocation,
                    context=context,
                    saved=saved,
                )
                self._cells[saved.cell_id] = cell
                del self._saved[saved.cell_id]
            else:
                cell = next(
                    (
                        cell
                        for cell in self._cells.values()
                        if cell.waiting_call_id == invocation.call_id
                    ),
                    None,
                )
        if cell is None:
            raise _rejected("The program that waited for this decision stopped.")
        return cell.resume(invocation, context, answers, yield_seconds=yield_seconds)

    def continue_open(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        answers: list[NestedInputAnswer],
        *,
        programs: Callable[[str, SandboxLimits], Program],
    ) -> list[str]:
        """Continue each program that waits in the background once `answers`
        answer all of its requests (`CodeCell.continue_background`); returns
        the IDs of the requests that they took. A saved cell gets its program
        from `programs`, as for `resume`."""
        answered = {answer.request.request.request_id: answer for answer in answers}
        with self._lock:
            for saved in list(self._saved.values()):
                if saved.observer is None and all(
                    request.request.request_id in answered
                    for request in saved.requests.values()
                ):
                    self._cells[saved.cell_id] = CodeCell(
                        shape=self.shape,
                        image_resolver=self.image_resolver,
                        cell_id=saved.cell_id,
                        program=programs(saved.code, saved.limits),
                        citations=self._citations,
                        store=self._store,
                        invocation=invocation,
                        context=context,
                        saved=saved,
                    )
                    del self._saved[saved.cell_id]
            cells = list(self._cells.values())
        return [
            request_id
            for cell in cells
            for request_id in cell.continue_background(invocation, context, answered)
        ]

    def saved(self) -> list[SavedCodeCell]:
        """The cells whose programs wait for input, to save with the run."""
        with self._lock:
            cells = list(self._cells.values())
            unresumed = list(self._saved.values())
        return [
            *unresumed,
            *(saved for cell in cells if (saved := cell.saved()) is not None),
        ]

    def restore(self, saved: Sequence[SavedCodeCell]) -> None:
        """Take the saved cells of a suspended run; each waits until its
        observation continues (`resume`), or until its requests have answers
        or a wait call observes it when no observation waits."""
        with self._lock:
            for cell in saved:
                self._saved[cell.cell_id] = cell
                self._citations.add(cell.citations)
                self._highest_id = max(self._highest_id, cell.cell_id)

    @property
    def has_open(self) -> bool:
        """Whether a cell's end has not been observed yet; ending the run stops it."""
        with self._lock:
            return bool(self._saved) or any(
                not cell.closed for cell in self._cells.values()
            )

    def finish(self, results: Sequence[ToolResultMessage]) -> list[ToolResultAmendment]:
        """Stop every open cell and return the final records of the response's
        cells: the result of each observation that Stop interrupted, and the
        closing record of each cell whose last saved observation reports it
        running. A cell stopped by Stop reports `cancelled`.

        `results` are the recorded tool results of the run, which hold the running
        observations of a restored run. Each cell gets STOP_GRACE_SECONDS from its
        first stop request (Stop or this call) to end. Raises `ReleaseFailed` with
        the records when the before_tool_call hook raised for a program's call
        and no observation reported it.
        """
        with self._lock:
            self._finished = True
        return self._close_all(results, "response_ended")

    def reopen(self) -> None:
        """After `finish`, start empty for the agent's next run, as a newly
        built agent does. A run starts only after the previous run's work drained, so
        no call of the finished response remains."""
        with self._lock:
            if self._finished:
                self._open()

    def suspend(
        self, results: Sequence[ToolResultMessage]
    ) -> list[ToolResultAmendment]:
        """Close the cells when the run pauses, and return final records as
        `finish` does; "Suspend and accept input" in agents/README.md says when
        the run pauses. A cell whose program waits for input stays, to save with
        the run. Later calls can start new cells."""
        return self._close_all(results, "suspended")

    def _close_all(
        self, results: Sequence[ToolResultMessage], reason: CellClosingReason
    ) -> list[ToolResultAmendment]:
        with self._lock:
            cells = list(self._cells.values())
            saved_ids = set(self._saved)
            unresumed = [] if reason == "suspended" else list(self._saved.values())
            if unresumed:
                self._saved.clear()
        closing = [cell for cell in cells if reason != "suspended" or not cell.parked]
        for cell in closing:
            cell.stop("terminated")
        for cell in closing:
            cell.wait_ended()
        recorded = {result.tool_call_id: result for result in results}
        amendments = [
            amendment
            for cell in closing
            if (amendment := cell.close(reason, recorded)) is not None
        ]
        for cell in closing:
            running = cell.running_calls()
            if running:
                logger.warning(
                    "Code mode cell %s: calls still running after it closed (%s): %s",
                    cell.id,
                    reason,
                    ", ".join(running),
                )
        amendments = [
            *amendments,
            *(
                amendment
                for saved in unresumed
                if (
                    amendment := _unresumed_amendment(
                        saved, results, self.shape.wait_name
                    )
                )
                is not None
            ),
            *_interrupted_amendments(
                results,
                {*(cell.id for cell in cells), *saved_ids},
                self.shape.wait_name,
            ),
        ]
        # A hook failure that no observation raised fails the run, as for a
        # direct call; the first one wins.
        failures = [
            failure for cell in closing if (failure := cell.take_hook_failure())
        ]
        if failures:
            raise ReleaseFailed(failures[0].error, amendments)
        return amendments
