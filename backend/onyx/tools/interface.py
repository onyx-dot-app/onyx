import abc
import copy
import traceback
from collections.abc import Callable, Collection, Sequence
from functools import cache, partial
from typing import TYPE_CHECKING, ClassVar, final

from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError
from sqlalchemy.orm import Session

from onyx.agents.tools import (
    AgentTool,
    NestedInputAnswer,
    ToolExecutionMode,
    ToolInvocation,
    ToolOutcome,
)
from onyx.chat.prompt_formatting import prompt_metadata
from onyx.configs.constants import MessageType
from onyx.llm.cancellation import CancellationSignal, cancellation_scope
from onyx.llm.models import Message, ToolDefinition, ToolResult
from onyx.tools.action_call_limit import count_action_call
from onyx.tools.argument_overrides import (
    flatten_root_schema,
    override_value,
    strip_overridden_arguments,
)
from onyx.tools.models import (
    DEFAULT_CODE_MODE_RESULT,
    CapabilityEntry,
    ChatMinimalTextMessage,
    CodeModeExposure,
    CodeModeFunctionName,
    CodeModeResultSpec,
    IntegrationActionRef,
    ResolvedArgumentOverrides,
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolCallException,
    ToolContext,
    ToolExecutionError,
    ToolExecutionException,
    ToolPreference,
)
from onyx.tools.ordering import ToolRank
from onyx.tracing.framework.create import function_span
from onyx.tracing.framework.spans import SpanError
from onyx.utils.fleet_query_telemetry import CURRENT_QUERY_OBSERVATION
from onyx.utils.fleet_telemetry import ToolKind
from onyx.utils.logger import setup_logger

if TYPE_CHECKING:
    from onyx.agents.models import RunState
    from onyx.tools.plugin_hooks import ToolPreToolUse


logger = setup_logger()

UNEXPECTED_FAILURE_PREFIX = "Tool failed with error: "

CITATIONS_PER_TOOL_CALL = 100

# The span's output holds the whole result; its error is a short label.
_SPAN_ERROR_MESSAGE_CHARS = 1000


_MESSAGE_TYPES = {
    "user": MessageType.USER,
    "assistant": MessageType.ASSISTANT,
    "system": MessageType.SYSTEM,
    "tool_result": MessageType.TOOL_CALL_RESPONSE,
}


def tool_message_history(
    messages: Sequence[Message],
) -> list[ChatMinimalTextMessage]:
    return [
        ChatMinimalTextMessage(
            message=message.text,
            message_type=MessageType.USER_REMINDER
            if prompt_metadata(message).is_reminder
            else _MESSAGE_TYPES[message.role],
        )
        for message in messages
    ]


@cache
def _accepts_null(annotation: object) -> bool:
    try:
        TypeAdapter(annotation).validate_python(None)
    except ValidationError:
        return False
    return True


def parse_tool_arguments[T: BaseModel](
    model: type[T], arguments: dict[str, JsonValue]
) -> T:
    """Validate a call with the model of `tool_definition_from_arguments`. Null
    for a defaulted argument whose type does not accept null selects the
    default, as strict definitions ask."""
    try:
        return model.model_validate(
            {
                key: value
                for key, value in arguments.items()
                if value is not None
                or (field := model.model_fields.get(key)) is None
                or field.is_required()
                or _accepts_null(field.annotation)
            }
        )
    except ValidationError as error:
        message = "; ".join(
            f"{'.'.join(map(str, item['loc']))}: {item['msg']}"
            if item["loc"]
            else item["msg"]
            for item in error.errors(include_input=False, include_url=False)
        )
        raise ToolCallException(
            message=f"Invalid tool arguments: {message}",
            llm_facing_message=f"Invalid tool arguments: {message}",
        ) from error


def merge_tool_arguments(
    first: dict[str, JsonValue],
    second: dict[str, JsonValue],
    *,
    field: str,
    max_items: int | None = None,
) -> dict[str, JsonValue] | None:
    """Combine nonempty string lists when all other arguments match."""
    if {key: value for key, value in first.items() if key != field} != {
        key: value for key, value in second.items() if key != field
    }:
        return None
    left, right = first.get(field), second.get(field)
    if not isinstance(left, list) or not isinstance(right, list):
        return None
    if (
        not left
        or not right
        or (max_items is not None and len(left) + len(right) > max_items)
        or any(not isinstance(value, str) for value in left + right)
    ):
        return None
    merged_args = first.copy()
    merged_args[field] = left + right
    return merged_args


def _tool_span_error(
    name: str, invocation: ToolInvocation, error: Exception
) -> SpanError:
    return {
        "message": str(error),
        "data": {
            "tool_name": name,
            "tool_call_id": invocation.call_id,
            "error_type": type(error).__name__,
            "stack_trace": traceback.format_exc(),
        },
    }


def _invoke_tool[T: ToolOutcome](
    name: str, invocation: ToolInvocation, execute: Callable[[], T]
) -> T | ToolResult:
    """Apply application tracing, error conversion, and cancellation to a callback."""
    invocation.cancellation.check()
    with function_span(name, metadata=invocation.trace_metadata) as span:
        span.span_data.input = str(invocation.arguments)
        try:
            result = execute()
        except ToolCallException as error:
            logger.warning("Tool call rejected by %s: %s", name, error)
            span.set_error(_tool_span_error(name, invocation, error))
            result = ToolResult(content=error.llm_facing_message, is_error=True)
        except Exception as error:
            logger.exception("Tool execution failed for %s", name)
            span.set_error(_tool_span_error(name, invocation, error))
            result = ToolResult(
                content=f"{UNEXPECTED_FAILURE_PREFIX}{error}",
                is_error=True,
                details=ToolExecutionError(message=str(error))
                if isinstance(error, ToolExecutionException) and error.emit_error_packet
                else None,
            )
        else:
            # A tool reports most failures by returning them, not by raising.
            if isinstance(result, ToolResult) and result.is_error:
                span.set_error(
                    {
                        "message": result.text[:_SPAN_ERROR_MESSAGE_CHARS],
                        "data": {
                            "tool_name": name,
                            "tool_call_id": invocation.call_id,
                        },
                    }
                )
        span.span_data.output = (
            result.text if isinstance(result, ToolResult) else result.model_dump_json()
        )
    invocation.cancellation.check()
    return result


@cache
def _tool_kind_classes() -> tuple[tuple[type["Tool"], ToolKind], ...]:
    # Local imports break the Tool / implementation inheritance cycle.
    from onyx.tools.tool_implementations.api_app.rest_tool import RestTool
    from onyx.tools.tool_implementations.code_mode.code_mode_tool import (
        CodeModeTool,
        WaitCodeTool,
    )
    from onyx.tools.tool_implementations.images.image_generation_tool import (
        ImageGenerationTool,
    )
    from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
    from onyx.tools.tool_implementations.open_url.open_url_tool import OpenURLTool
    from onyx.tools.tool_implementations.sandbox.browser_tools import BrowserTool
    from onyx.tools.tool_implementations.sandbox.sandbox_tools import SandboxTool
    from onyx.tools.tool_implementations.search.search_tool import SearchTool
    from onyx.tools.tool_implementations.web_search.web_search_tool import (
        WebSearchTool,
    )

    return (
        (SearchTool, ToolKind.SEARCH),
        (WebSearchTool, ToolKind.WEB_SEARCH),
        (OpenURLTool, ToolKind.OPEN_URL),
        (MCPTool, ToolKind.MCP),
        (RestTool, ToolKind.CUSTOM),
        (ImageGenerationTool, ToolKind.IMAGE),
        (CodeModeTool, ToolKind.CODE_MODE),
        (WaitCodeTool, ToolKind.CODE_MODE),
        (SandboxTool, ToolKind.SANDBOX),
        (BrowserTool, ToolKind.SANDBOX),
    )


def tool_kind(tool: "Tool") -> ToolKind:
    """The tool's fixed telemetry class, from its type and never its name."""
    for tool_class, kind in _tool_kind_classes():
        if isinstance(tool, tool_class):
            return kind
    return ToolKind.OTHER


ToolResultFromChildren = Callable[
    [ToolInvocation, ToolContext, list["RunState"]], ToolResult
]
ToolResumeWithInput = Callable[
    [ToolInvocation, ToolContext, list[NestedInputAnswer]], ToolOutcome
]
ToolContinueOpenInput = Callable[
    [ToolInvocation, ToolContext, list[NestedInputAnswer]], Collection[str]
]


class Tool(abc.ABC):
    """An application tool with context, tracing, and an SDK binding."""

    result_from_children: ToolResultFromChildren | None = None
    # Continues a call that returned NestedInputWait; see AgentTool.
    resume_with_input: ToolResumeWithInput | None = None
    # Continues calls whose open requests have answers; see AgentTool.
    continue_open_input: ToolContinueOpenInput | None = None
    # Set by tools that must not run twice: the saved result of a call that
    # stopped before it finished. See AgentTool.
    interrupted_result: ToolResult | None = None
    merge_list_argument: str | None = None
    merge_list_limit: int | None = None
    sequence_group: str | None = None
    approval: ToolApprovalScope | None = None
    # Set on the tool of an integration action; a preference names it.
    integration_action: IntegrationActionRef | None = None
    # The PreToolUse plugin hooks of the turn that match this tool
    # (onyx/tools/plugin_hooks.py): the arguments a call runs with, for the
    # model's arguments. Raises ToolCallException when a hook refuses the
    # call. The model does not see what they change.
    pre_tool_use: "ToolPreToolUse | None" = None
    # chat/execution.py:_attach_plugin_hooks gave the tool its plugin hooks.
    plugin_hooks_attached: bool = False
    # The PostToolUse plugin hooks of the turn that match this tool: the
    # result the model reads, for a call that succeeded.
    post_tool_use: Callable[[dict[str, JsonValue], ToolResult], ToolResult] | None = (
        None
    )
    # The namespace (its MCP server's or its app's name), the own name and a
    # stable identity of an integration's tool. Its name is model_tool_name
    # of the first two, and model_tool_names renames the tools of a turn that
    # share one.
    model_name_source: tuple[str, str, str] | None = None
    # The arguments that the agent sets for this tool; the model does not
    # see them. See onyx/tools/argument_overrides.py.
    argument_overrides: ResolvedArgumentOverrides | None = None
    # The code mode namespace that groups the tool for the deferred functions'
    # list, and the line that describes the namespace there
    # (`code_mode_function_name`).
    code_mode_namespace: ClassVar[str | None] = None
    code_mode_namespace_description: ClassVar[str | None] = None
    # The function's name in its namespace, for a tool that programs call as
    # `<namespace>__<function>` instead of by its own name.
    code_mode_function: ClassVar[str | None] = None
    # The tool's slot in the order that the model reads the tools
    # (onyx/tools/ordering.py). Every concrete tool class sets it.
    rank: ClassVar[ToolRank]
    # True for tools that call out to a service the tenant added: each run
    # counts toward the playground's action call limit
    # (onyx/tools/action_call_limit.py).
    counts_as_action_call: ClassVar[bool] = False
    # True for tools that only the root agent of a chat gets; subagents drop
    # them (chat/agent.py:ChatFeature).
    root_agent_only: ClassVar[bool] = False
    # True for a tool whose calls only read: they change nothing for the user
    # or in a service. An integration action takes its read-only hint
    # (integrations/chat_tools.py). The chat hides a turn's steps that only
    # read when they end with no answer (chat/renderer.py).
    read_only: bool = False

    def credentials_changed(self) -> None:
        """The user signed in to this tool's integration again while the run
        holds the tool: its next call reads the new sign-in. A tool that reads
        no sign-in ignores it."""
        return None

    @property
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.PARALLEL

    @property
    def inner_tools(self) -> list["Tool"]:
        """Tools that run inside this tool's calls, such as code mode functions."""
        return []

    def matches(self, preference: ToolPreference) -> bool:
        if isinstance(preference, CapabilityEntry):
            return self.id == preference.tool_id
        return (
            self.integration_action is not None
            and self.integration_action.action_id == preference.action_id
        )

    def operation_names(self, preference: ToolPreference) -> list[str]:
        """How the model calls the preferred tool through this tool."""
        return [self.name] if self.matches(preference) else []

    @property
    @abc.abstractmethod
    def code_mode_exposure(self) -> CodeModeExposure:
        """How code mode offers the tool. Tools that wait for child runs
        (`result_from_children`) must be DIRECT."""
        raise NotImplementedError

    @property
    def code_mode_function_name(self) -> CodeModeFunctionName:
        """The tool's name; with `code_mode_namespace`, the namespace groups
        it for the deferred functions' list, and programs still call it by
        its own name, or as `<namespace>__<code_mode_function>` when that is
        set. A tool whose namespace depends on the instance overrides this."""
        if self.code_mode_namespace is None:
            return CodeModeFunctionName(name=self.name)
        return CodeModeFunctionName(
            name=self.code_mode_function or self.name,
            namespace=self.code_mode_namespace,
            namespace_description=self.code_mode_namespace_description,
            qualified_name=None if self.code_mode_function else self.name,
        )

    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        """The value and stub type a code mode program receives from the tool."""
        return DEFAULT_CODE_MODE_RESULT

    @property
    @abc.abstractmethod
    def id(self) -> int | None:
        """The tool row; None for a tool built per response without a row."""
        raise NotImplementedError

    @property
    @abc.abstractmethod
    def name(self) -> str:
        raise NotImplementedError

    def rename(self, name: str) -> None:
        """Give the tool another name for the model, when two tools of a turn
        share one (``tool_name.model_tool_names``). Only the tools of
        integrations take one."""
        raise NotImplementedError(f"{type(self).__name__} keeps its name")

    @property
    @abc.abstractmethod
    def description(self) -> str:
        raise NotImplementedError

    @property
    @abc.abstractmethod
    def display_name(self) -> str:
        raise NotImplementedError

    def describe(self, called_name: Callable[[str], str]) -> str | None:  # noqa: ARG002
        """The description, naming each other tool by the name that
        `called_name` gives for its tool name, such as its code mode
        function; None: the definition's description, which names no tool. A
        tool whose description names other tools overrides it, and its
        `description` names them as tools."""
        return None

    @classmethod
    def is_available(cls, db_session: Session) -> bool:  # noqa: ARG003
        return True

    def approval_tool(self, name: str) -> "Tool | None":
        """The gated tool of a call of `name`, this tool's own call or one
        that it makes for the model; None for a call that runs without
        approval."""
        return self if name == self.name and self.approval is not None else None

    def approval_details(
        self,
        arguments: dict[str, JsonValue],  # noqa: ARG002
        *,
        run_id: str,  # noqa: ARG002
        call_id: str,  # noqa: ARG002
    ) -> ToolApprovalDetails | None:
        """What the approval card of a call of this gated tool shows, or None
        when the call needs no approval. `arguments` are the ones the call
        runs with, and `run_id` and `call_id` are the `ToolInvocation.run_id`
        and `ToolInvocation.call_id` that it runs with. Called before the call runs, with no database session open:
        a tool that reads for its card opens a short session of its own. It
        must not raise: arguments that it cannot read and a read that fails
        return None, and the call reports its own error. The default shows
        the call's arguments."""
        return ToolApprovalDetails(display_name=self.display_name)

    @final
    def call_approval_details(
        self, run_id: str, call_id: str, arguments: dict[str, JsonValue]
    ) -> ToolApprovalDetails | None:
        """`approval_details`, and a card with the hook's reason when a
        PreToolUse plugin hook asked to confirm the call ``call_id`` of the
        run ``run_id``."""
        details = self.approval_details(arguments, run_id=run_id, call_id=call_id)
        ask = (
            self.pre_tool_use.ask_reason(run_id, call_id)
            if self.pre_tool_use is not None
            else None
        )
        if ask is None:
            return details
        return (
            details or ToolApprovalDetails(display_name=self.display_name)
        ).model_copy(update={"ask_reason": ask})

    @abc.abstractmethod
    def tool_definition(self) -> ToolDefinition:
        raise NotImplementedError

    @abc.abstractmethod
    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolOutcome:
        raise NotImplementedError

    @property
    def prepares_arguments(self) -> bool:
        """Whether a step changes the model's arguments before a call."""
        return self.argument_overrides is not None or self.pre_tool_use is not None

    @final
    def prepare_arguments(
        self,
        call_id: str,
        arguments: dict[str, JsonValue],
        cancellation: CancellationSignal,
        *,
        run_id: str | None,
    ) -> dict[str, JsonValue]:
        """The arguments that the call ``call_id`` of the run ``run_id`` runs
        with, for the model's ``arguments``: the preset argument values, then
        the PreToolUse plugin hooks' result, with the preset values kept. This
        runs before the user's approval, so the approval shows these
        arguments. `run_id` is None for a call that no run's step prepared
        (`_prepared`).
        Raises ToolCallException when a preset value is not available or a
        hook refuses the call."""
        arguments = self._with_argument_overrides(arguments)
        if self.pre_tool_use is None:
            return arguments
        with cancellation_scope(cancellation):
            hooked = self.pre_tool_use(arguments, run_id=run_id, call_id=call_id)
        # A hook cannot change a preset argument.
        return self._with_argument_overrides(hooked)

    def _prepared(self, invocation: ToolInvocation) -> ToolInvocation:
        """The invocation with the arguments that the call runs with. The
        run's hook step prepares them before the approval; a caller without
        that step gets them here."""
        if invocation.arguments_prepared or not self.prepares_arguments:
            return invocation
        prepared = copy.copy(invocation)
        prepared.arguments = self.prepare_arguments(
            invocation.call_id,
            invocation.arguments,
            invocation.cancellation,
            run_id=None,
        )
        prepared.arguments_prepared = True
        return prepared

    @final
    def model_tool_definition(self) -> ToolDefinition:
        """The definition that the model sees: without the overridden
        arguments."""
        definition = self.tool_definition()
        if self.argument_overrides is None:
            return definition
        names = self.argument_overrides.argument_names
        # The note names the arguments, never their values, so the model
        # does not ask the user for them.
        note = (
            "These arguments are set by the agent's configuration and are not "
            f"inputs: {', '.join(sorted(names))}."
        )
        return definition.model_copy(
            update={
                "description": f"{definition.description}\n\n{note}".strip(),
                "parameters": strip_overridden_arguments(definition.parameters, names),
            }
        )

    def _with_argument_overrides(
        self, model_arguments: dict[str, JsonValue]
    ) -> dict[str, JsonValue]:
        """The invocation with the agent's argument values in place of the
        model's. Raise ToolCallException when a value is not available."""
        overrides = self.argument_overrides
        if overrides is None:
            return model_arguments
        if overrides.conflicts:
            argument, sources = min(overrides.conflicts.items())
            raise ToolCallException(
                f"Argument {argument!r} of {self.name} is set by {', '.join(sources)}",
                f"This tool cannot run: more than one setting sets its {argument!r} "
                f"argument ({', '.join(sources)}).",
            )
        if overrides.ambiguous_presets:
            argument, sources = min(overrides.ambiguous_presets.items())
            raise ToolCallException(
                f"Preset of argument {argument!r} of {self.name} by "
                f"{', '.join(sources)} names more than one server",
                f"This tool cannot run: a preset hook of {', '.join(sources)} sets "
                f"its {argument!r} argument, and the hook's server name names more "
                "than one server.",
            )
        if overrides.missing_headers:
            argument, header = min(overrides.missing_headers.items())
            raise ToolCallException(
                f"Argument override {argument!r} of {self.name} needs header {header!r}",
                f"This tool cannot run: the {argument!r} argument needs the "
                f"{header!r} request header, which this chat request did not send.",
            )
        parameters = flatten_root_schema(self.tool_definition().parameters)
        properties = parameters.get("properties")
        schemas = properties if isinstance(properties, dict) else {}
        arguments = dict(model_arguments)
        for argument, value in overrides.values.items():
            try:
                arguments[argument] = override_value(
                    value, schemas.get(argument), parameters
                )
            except ValueError as error:
                raise ToolCallException(
                    f"Argument override {argument!r} of {self.name}: {error}",
                    f"This tool cannot run: the agent's value for the "
                    f"{argument!r} argument does not match its type.",
                ) from error
        return arguments

    @final
    def run(self, invocation: ToolInvocation, context: ToolContext) -> ToolOutcome:
        """Run with tracing and return tool errors to the model; cancellation propagates."""

        observation = CURRENT_QUERY_OBSERVATION.get()
        kind = tool_kind(self) if observation else ToolKind.OTHER

        def execute() -> ToolOutcome:
            if observation:
                observation.tool_started(kind)
            if self.counts_as_action_call:
                count_action_call()
            prepared = self._prepared(invocation)
            return _after_call(
                self, prepared, prepared.arguments, self._run(prepared, context)
            )

        result = _invoke_tool(self.name, invocation, execute)
        if observation and isinstance(result, ToolResult) and result.is_error:
            observation.tool_failed(kind)
        return result

    @final
    def resume(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        answers: list[NestedInputAnswer],
    ) -> ToolOutcome:
        """Continue a call that waited for input with `resume_with_input`,
        with tracing and error results as `run` has."""
        continue_with_input = self.resume_with_input
        if continue_with_input is None:
            raise ValueError(f"{self.name} does not continue after input")
        # A call that waited for nested input, such as an approval, completes
        # here, so its post hooks run here too.
        return _invoke_tool(
            self.name,
            invocation,
            lambda: _after_call(
                self,
                invocation,
                invocation.arguments,
                continue_with_input(invocation, context, answers),
            ),
        )

    def bind(self, get_context: Callable[[], ToolContext]) -> AgentTool:
        """Bind runtime callbacks; resolve application context only when they
        execute."""
        definition = self.model_tool_definition()
        convert_child_results = self.result_from_children
        result_from_children = None
        if convert_child_results is not None:

            def result_from_children(
                invocation: ToolInvocation, children: list["RunState"]
            ) -> ToolResult:
                context = get_context()
                return _invoke_tool(
                    self.name,
                    invocation,
                    lambda: convert_child_results(invocation, context, children),
                )

        resume_with_input = None
        if self.resume_with_input is not None:

            def resume_with_input(
                invocation: ToolInvocation, answers: list[NestedInputAnswer]
            ) -> ToolOutcome:
                return self.resume(invocation, get_context(), answers)

        take_open_input = self.continue_open_input
        continue_open_input = None
        if take_open_input is not None:

            def continue_open_input(
                invocation: ToolInvocation, answers: list[NestedInputAnswer]
            ) -> Collection[str]:
                return take_open_input(invocation, get_context(), answers)

        prepare_arguments = None
        if self.prepares_arguments:

            def prepare_arguments(
                run_id: str,
                call_id: str,
                arguments: dict[str, JsonValue],
                cancellation: CancellationSignal,
            ) -> dict[str, JsonValue] | ToolResult:
                try:
                    return self.prepare_arguments(
                        call_id, arguments, cancellation, run_id=run_id
                    )
                except ToolCallException as error:
                    logger.warning("Tool call rejected by %s: %s", self.name, error)
                    return ToolResult(content=error.llm_facing_message, is_error=True)

        return AgentTool(
            definition=definition,
            execute=lambda invocation: self.run(invocation, get_context()),
            prepare_arguments=prepare_arguments,
            execution_mode=self.execution_mode,
            sequence_group=self.sequence_group,
            merge_arguments=partial(
                merge_tool_arguments,
                field=self.merge_list_argument,
                max_items=self.merge_list_limit,
            )
            if self.merge_list_argument is not None
            else None,
            result_from_children=result_from_children,
            resume_with_input=resume_with_input,
            continue_open_input=continue_open_input,
            interrupted_result=self.interrupted_result,
            display_name=self.display_name,
            approval_tool=self.approval_tool,
            binding=(
                f"integration_action:{self.integration_action.action_id}"
                if self.integration_action is not None
                else None
            ),
        )


def _after_call(
    tool: Tool,
    invocation: ToolInvocation,
    arguments: dict[str, JsonValue],
    outcome: ToolOutcome,
) -> ToolOutcome:
    """The outcome after the PostToolUse hooks of a call that succeeded."""
    if (
        tool.post_tool_use is None
        or not isinstance(outcome, ToolResult)
        or outcome.is_error
    ):
        return outcome
    with cancellation_scope(invocation.cancellation):
        hooked = tool.post_tool_use(arguments, outcome)
    # A program reads the tool's own value; the hooks' feedback would change
    # it.
    return outcome if invocation.in_program else hooked


def tool_definition_from_arguments(
    name: str,
    description: str,
    arguments: type[BaseModel],
    *,
    strict: bool = False,
) -> ToolDefinition:
    """A tool definition whose parameters are the JSON schema of the Pydantic
    model that `parse_tool_arguments` validates the call with.

    A strict definition is closed and requires every argument, as OpenAI strict
    mode does: an argument with a default accepts null, which
    `parse_tool_arguments` reads as the default. Its argument types must be
    inline, so a nested model or an enum, which Pydantic emits as a `$defs`
    reference, is an error; use a `Literal` for an enum. An object argument,
    such as a mapping, is an error too, because strict mode requires every
    object to be closed."""
    schema = arguments.model_json_schema()
    # Titles repeat the names, and a model's docstring is for developers;
    # leave both out of the arguments model and its nested models.
    for model_schema in (schema, *schema.get("$defs", {}).values()):
        model_schema.pop("title", None)
        model_schema.pop("description", None)
        for field_schema in model_schema.get("properties", {}).values():
            field_schema.pop("title", None)
    properties = schema["properties"]
    if strict:
        if "$defs" in schema:
            raise ValueError(
                f"{arguments.__name__} has referenced types; a strict definition "
                "supports only inline argument types"
            )
        pending: list[object] = list(properties.values())
        while pending:
            node = pending.pop()
            if isinstance(node, dict):
                if node.get("type") == "object":
                    raise ValueError(
                        f"{arguments.__name__} has an object argument; a strict "
                        "definition supports only closed objects"
                    )
                pending.extend(node.values())
            elif isinstance(node, list):
                pending.extend(node)
        schema["additionalProperties"] = False
        for field_name in set(properties) - set(schema.get("required", [])):
            field_schema = properties[field_name]
            field_schema.pop("default", None)
            if {"type": "null"} not in field_schema.get("anyOf", []):
                nullable = {"anyOf": [field_schema, {"type": "null"}]}
                if "description" in field_schema:
                    nullable["description"] = field_schema.pop("description")
                properties[field_name] = nullable
        schema["required"] = list(properties)
    return ToolDefinition(
        name=name, description=description, parameters=schema, strict=strict
    )
