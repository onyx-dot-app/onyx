"""The code mode run and wait tools: model-written Python programs that call
other tools, run as cells of the response (code_mode/cells.py). Each tool
family gets its own shape of them (code_mode/shapes.py)."""

import copy
import threading
from collections.abc import Callable, Sequence
from functools import partial
from typing import NamedTuple

from onyx.agents.tools import (
    NestedInputAnswer,
    ToolExecutionMode,
    ToolInvocation,
    ToolOutcome,
)
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    ToolCallException,
    ToolCallStyle,
    ToolContext,
    ToolPreference,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.code_mode.cells import (
    CodeCells,
    Program,
    SequentialCalls,
)
from onyx.tools.tool_implementations.code_mode.models import SandboxLimits
from onyx.tools.tool_implementations.code_mode.prompt import (
    INNER_CALL_MESSAGE,
    OTHER_OPERATION_MESSAGE,
    PROGRAM_FUNCTION_USE,
    WAIT_DESCRIPTION,
    code_mode_description,
    program_function_operation,
)
from onyx.tools.tool_implementations.code_mode.sandbox import TOOLS_NAMESPACE
from onyx.tools.tool_implementations.code_mode.shapes import (
    CodeModeShape,
)
from onyx.tools.tool_implementations.code_mode.stubs import ToolStubs, build_tool_stubs
from onyx.tools.tool_implementations.mcp.file_references import ImageResolver

RESTORED_RUNNING_MESSAGE = (
    "Execution was interrupted before it finished and was not run again. Its tool "
    "calls are not known: calls it made may have run and had effects. Check before "
    "you retry. Its store writes were discarded."
)
RESTORED_WAIT_MESSAGE = (
    "{wait} was interrupted when the server stopped, and the cell stopped. Its "
    "calls after its last output are not known: they may have run and had effects. "
    "Check before you retry."
)

# The saved result of a run call that stopped before it returned. A program's
# tool calls can have effects, so it never runs twice.
INTERRUPTED_PROGRAM_RESULT = ToolResult(content=RESTORED_RUNNING_MESSAGE, is_error=True)


class CodeModeFunctions(NamedTuple):
    """The functions of a run tool's programs: their tools, by name, stubs
    and the order of sequential calls, replaced together."""

    tools: dict[str, Tool]
    stubs: ToolStubs
    sequential_calls: dict[str, SequentialCalls]


def require_deferred(tools: Sequence[Tool]) -> None:
    """Raises ValueError for a tool of `tools` that is not DEFERRED: only
    deferred functions can join a run."""
    for tool in tools:
        if tool.code_mode_exposure is not CodeModeExposure.DEFERRED:
            raise ValueError(f"{tool.name} is not a deferred code mode tool.")


class CodeModeTool(Tool):
    rank = ToolRank.CODE_MODE_RUN
    code_mode_exposure = CodeModeExposure.DIRECT
    DISPLAY_NAME = "Code"
    DESCRIPTION = "Run a Python program that calls tools."
    interrupted_result = INTERRUPTED_PROGRAM_RESULT

    def __init__(
        self,
        inner_tools: list[Tool],
        *,
        cells: CodeCells,
        limits: SandboxLimits,
        direct_tools: frozenset[str] = frozenset(),
    ) -> None:
        self.shape = cells.shape
        self._direct_tools = direct_tools
        self._cells = cells
        self._limits = limits
        # Each sequence group's order, which the functions added later share.
        self._sequences: dict[str, SequentialCalls] = {}
        self.functions = CodeModeFunctions(
            tools={tool.name: tool for tool in inner_tools},
            stubs=build_tool_stubs(self.shape, inner_tools, direct_tools),
            sequential_calls=self._sequential(inner_tools),
        )
        self._adding = threading.Lock()
        self.resume_with_input = self._resume_with_input
        self.continue_open_input = partial(cells.continue_open, programs=self.program)

    def _sequential(self, tools: Sequence[Tool]) -> dict[str, SequentialCalls]:
        return {
            tool.name: self._sequences.setdefault(
                tool.sequence_group or tool.name, SequentialCalls()
            )
            for tool in tools
            if tool.execution_mode == ToolExecutionMode.SEQUENTIAL
        }

    def add_deferred_tools(self, tools: Sequence[Tool]) -> None:
        """Make `tools` DEFERRED functions of this tool's programs, for
        example the tools of an integration that the user connects while the
        run goes on. Programs that start after this call can call them, and
        the program search finds them. The tool's definition does not change;
        the next step's prompt tells the model of the new functions
        (`ToolStubs.deferred_namespaces`).

        A tool whose name is already the name of a function's tool is
        skipped, so a repeated call adds nothing. Raises ValueError for a tool
        that is not DEFERRED, or whose function name would rename an existing
        function. Safe to call from another thread while the run goes on."""
        require_deferred(tools)
        with self._adding:
            current = self.functions
            added = [tool for tool in tools if tool.name not in current.tools]
            if not added:
                return
            inner_tools = [*current.tools.values(), *added]
            stubs = build_tool_stubs(self.shape, inner_tools, self._direct_tools)
            renamed = sorted(
                name
                for name, called in current.stubs.called_names.items()
                if stubs.called_names.get(name) != called
            )
            if renamed:
                raise ValueError(
                    f"Added tools change the function names of {renamed}; give "
                    "them names that no function of this run has."
                )
            # One assignment, so a program that starts reads the stubs and
            # the call order of the same functions, and keeps them.
            self.functions = CodeModeFunctions(
                tools={tool.name: tool for tool in inner_tools},
                stubs=stubs,
                sequential_calls={
                    **current.sequential_calls,
                    **self._sequential(added),
                },
            )

    def program(self, code: str, limits: SandboxLimits) -> Program:
        """A program that calls this tool's functions."""
        functions = self.functions
        return Program(
            code=code,
            stubs=functions.stubs,
            limits=limits,
            sequential_calls=functions.sequential_calls,
        )

    @property
    def inner_tools(self) -> list[Tool]:
        return list(self.functions.tools.values())

    def approval_tool(self, name: str) -> Tool | None:
        function = self.functions.tools.get(name)
        if function is None:
            return super().approval_tool(name)
        return function.approval_tool(name)

    def operation_names(self, preference: ToolPreference) -> list[str]:
        return [
            program_function_operation(
                function.called_name, self.shape, deferred=function.deferred
            )
            for function in self.functions.stubs.functions.values()
            if function.tool.matches(preference)
        ]

    def called_name(self, tool_name: str) -> str:
        """The name that the model calls the tool named `tool_name` by:
        `tools.<function>` for a function of this tool's programs, else the
        tool's own name."""
        return self.functions.stubs.called_names.get(tool_name, tool_name)

    def inner_call_hint(self, name: str, tool_name: str | None = None) -> str | None:
        """For a call of `name` as a tool of its own: how to call it from a
        program; None when it is none of the programs' functions. `name` is a
        function name, as the description lists it, or the name of its tool,
        also after `tools.` or `tools_`. `tool_name` is the tool that the call
        means, when `name` is another tool family's name for it."""
        candidates = (
            [tool_name]
            if tool_name is not None
            else [
                name,
                name.removeprefix(f"{TOOLS_NAMESPACE}."),
                name.removeprefix(f"{TOOLS_NAMESPACE}_"),
            ]
        )
        function = next(
            (
                function
                for candidate in candidates
                for function in self.functions.stubs.functions.values()
                if candidate in (function.function_name, function.tool.name)
            ),
            None,
        )
        if function is None:
            return None
        # The arguments that a call must give: a strict schema also requires
        # the optional ones, which accept null.
        arguments = (
            ", ".join(
                f"{argument}=..."
                for argument in sorted(
                    function.required_arguments - function.nullable_arguments
                )
            )
            or "..."
        )
        if tool_name is not None:
            return OTHER_OPERATION_MESSAGE.format(
                name=name,
                use=PROGRAM_FUNCTION_USE.format(
                    function=function.called_name,
                    arguments=arguments,
                    run=self.shape.run_name,
                ),
            )
        return INNER_CALL_MESSAGE.format(
            name=name,
            run=self.shape.run_name,
            called_name=function.called_name,
            arguments=arguments,
        )

    @property
    def id(self) -> None:
        return None

    @property
    def name(self) -> str:
        return self.shape.run_name

    @property
    def description(self) -> str:
        return self.DESCRIPTION

    @property
    def display_name(self) -> str:
        return self.DISPLAY_NAME

    @property
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.SEQUENTIAL

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name,
            code_mode_description(self.functions.stubs, self._limits),
            self.shape.run_arguments,
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolOutcome:
        request = parse_tool_arguments(
            self.shape.run_arguments, invocation.arguments
        ).request()
        if not request.code.strip():
            raise ToolCallException(
                message=f"{self.shape.run_name} received an empty program",
                llm_facing_message="The `code` argument is empty. Provide a Python program.",
            )
        return self._cells.start(
            self.program(request.code, self._limits),
            invocation,
            context,
            yield_seconds=request.yield_seconds,
            max_chars=request.max_chars,
        )

    def _resume_with_input(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        answers: list[NestedInputAnswer],
    ) -> ToolOutcome:
        request = parse_tool_arguments(
            self.shape.run_arguments, invocation.arguments
        ).request()
        return self._cells.resume(
            invocation,
            context,
            answers,
            programs=self.program,
            yield_seconds=request.yield_seconds,
        )


class WaitCodeTool(Tool):
    rank = ToolRank.CODE_MODE_WAIT
    code_mode_exposure = CodeModeExposure.DIRECT
    DISPLAY_NAME = "Code"
    DESCRIPTION = "Wait for a running code cell."

    def __init__(
        self, cells: CodeCells, programs: Callable[[str, SandboxLimits], Program]
    ) -> None:
        self.shape = cells.shape
        # The saved result of a call that stopped before it returned. The
        # cell's last saved observation keeps reporting it running, so the
        # run's finish adds the closing record there.
        self.interrupted_result = ToolResult(
            content=RESTORED_WAIT_MESSAGE.format(wait=self.shape.wait_name),
            is_error=True,
        )
        self._cells = cells
        self._programs = programs
        self.resume_with_input = self._resume_with_input
        self.continue_open_input = partial(cells.continue_open, programs=programs)

    @property
    def id(self) -> None:
        return None

    @property
    def name(self) -> str:
        return self.shape.wait_name

    @property
    def description(self) -> str:
        return self.DESCRIPTION

    @property
    def display_name(self) -> str:
        return self.DISPLAY_NAME

    @property
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.SEQUENTIAL

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name,
            WAIT_DESCRIPTION.format(run=self.shape.run_name, wait=self.shape.wait_name),
            self.shape.wait_arguments,
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolOutcome:
        request = parse_tool_arguments(
            self.shape.wait_arguments, invocation.arguments
        ).request()
        return self._cells.wait(
            request.cell_id,
            invocation,
            context,
            programs=self._programs,
            yield_seconds=request.yield_seconds,
            max_chars=request.max_chars,
            terminate=request.terminate,
        )

    def _resume_with_input(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        answers: list[NestedInputAnswer],
    ) -> ToolOutcome:
        request = parse_tool_arguments(
            self.shape.wait_arguments, invocation.arguments
        ).request()
        return self._cells.resume(
            invocation,
            context,
            answers,
            programs=self._programs,
            yield_seconds=request.yield_seconds,
        )


def _sequence_groups(tools: Sequence[Tool]) -> set[str]:
    return {
        tool.sequence_group
        for tool in tools
        if tool.sequence_group is not None
        and tool.execution_mode == ToolExecutionMode.SEQUENTIAL
    }


def with_code_mode(
    tools: list[Tool],
    shape: CodeModeShape,
    image_resolver: ImageResolver | None = None,
) -> tuple[list[Tool], CodeCells | None]:
    """Offer each tool as its `code_mode_exposure` declares: DIRECT tools stay
    direct, the others become Python functions inside programs of the shape's
    run tool. Programs show the images that `image_resolver` reads with
    image().

    The run and wait tools share the returned cells of each run; None when no
    tool is a function. Raises ValueError for a tool that waits for child runs
    but is not DIRECT, since a program cannot wait for them.
    """
    for tool in tools:
        if (
            tool.result_from_children is not None
            and tool.code_mode_exposure is not CodeModeExposure.DIRECT
        ):
            raise ValueError(
                f"{tool.name} waits for child runs, so its code mode exposure must "
                "be DIRECT."
            )
    inner = [
        tool for tool in tools if tool.code_mode_exposure is not CodeModeExposure.DIRECT
    ]
    if not inner:
        return tools, None
    # Copies: agents with other functions share the tools, and each names the
    # functions in its own way.
    direct = [
        copy.copy(tool)
        for tool in tools
        if tool.code_mode_exposure is CodeModeExposure.DIRECT
    ]
    cells = CodeCells(shape, image_resolver)
    code_tool = CodeModeTool(
        inner,
        cells=cells,
        limits=SandboxLimits(),
        direct_tools=frozenset(tool.name for tool in direct),
    )
    for tool in direct:
        tool.call_style = ToolCallStyle(called_name=code_tool.called_name)
    # A program takes turns with the DIRECT calls of a step that share an
    # order with its functions, such as a publish of the files it writes.
    shared = _sequence_groups(direct) & _sequence_groups(inner)
    if len(shared) > 1:
        raise ValueError(
            f"Programs can take turns with one sequence group only: {shared}."
        )
    code_tool.sequence_group = next(iter(shared), None)
    return [
        *direct,
        code_tool,
        WaitCodeTool(cells, code_tool.program),
    ], cells
