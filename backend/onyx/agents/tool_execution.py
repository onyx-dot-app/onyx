"""Advance parallel tools and finalize completed results on the execution thread."""

import threading
from collections.abc import Sequence
from concurrent.futures import Future
from copy import deepcopy
from typing import TYPE_CHECKING

from pydantic import BaseModel, JsonValue

from onyx.agents.events import ToolUpdateEvent
from onyx.agents.models import (
    AgentStep,
    RunProgress,
    RunState,
    StepRecord,
    ToolCallContext,
)
from onyx.agents.tools import (
    AgentTool,
    BeforeToolCallFailed,
    ChildRunWait,
    InputDecision,
    InputMode,
    InputRequests,
    NestedCallGate,
    NestedInputAnswer,
    NestedInputRequest,
    NestedInputWait,
    PendingToolInput,
    ToolExecutionMode,
    ToolInvocation,
    ToolOutcome,
    ToolProgress,
)
from onyx.llm.models import (
    Message,
    NamedToolChoice,
    ToolCall,
    ToolChoiceOptions,
    ToolResult,
    ToolResultMessage,
)
from onyx.utils.logger import setup_logger

if TYPE_CHECKING:
    from onyx.agents.runtime import Run

logger = setup_logger()

NO_TOOL_CAN_RUN_RESULT = (
    "No more tools can run in this response. Write your final answer now."
)


MAX_TOOL_CALLS_PER_STEP = 64
# What the model sees for a call whose request was denied without a result.
DENIED_CALL_MESSAGE = "The tool call was not approved, so it did not run."
UNAVAILABLE_CALL_MESSAGE = "This tool is no longer available, so this call did not run."
# What the model sees for an approved call whose tool now prepares its
# arguments, so the approved arguments are not the arguments of a run.
CHANGED_CALL_MESSAGE = (
    "The settings of this tool changed while the call waited for approval, so "
    "this call did not run. Make the call again."
)
# What the model sees for a call that started, then waited for input or lost
# its owner, and whose tool was removed: its effects so far are not known.
STOPPED_CALL_MESSAGE = (
    "This tool is no longer available, so this call stopped before it finished "
    "and was not run again. It may have had effects: check before you retry."
)


def too_many_calls_result(count: int) -> ToolResult:
    """The result of each call of a step that sent more calls than
    `MAX_TOOL_CALLS_PER_STEP`."""
    return ToolResult(
        content=(
            f"This step sent {count} tool calls. The limit is "
            f"{MAX_TOOL_CALLS_PER_STEP} tool calls in one step, so none of them "
            f"ran. Send at most {MAX_TOOL_CALLS_PER_STEP} tool calls in a step."
        ),
        is_error=True,
    )


def cannot_ask_result(tool_name: str) -> ToolResult:
    """The result of a call that needs the user's approval in a run that
    cannot ask for it."""
    return ToolResult(
        content=(
            f"The {tool_name} call needs the user's approval, and this "
            "run cannot ask for it, so it did not run."
        ),
        is_error=True,
    )


class ToolBatch:
    """Schedule tools using borrowed step data; Run owns all recorded changes."""

    def __init__(
        self,
        run: "Run",
        *,
        tools: Sequence[AgentTool],
        progress: RunProgress,
        record: StepRecord,
        history: list[Message],
        recorded: Sequence[Message],
        compacted: Sequence[Message] = (),
    ) -> None:
        if progress.options is None:
            raise ValueError("Saved step is missing generation options")
        self.run = run
        self.progress = progress
        self.record = record
        self.step = AgentStep(index=progress.step_index, limit=progress.step_limit)
        self.message = record.message
        if self.message.id is None:
            raise ValueError("Tool execution requires a message ID")
        self.message_id = self.message.id
        self.options = progress.options
        self.context_messages = tuple(history)
        self.compacted_messages = tuple(compacted)
        # Every recorded tool result before this step.
        self.recorded_results = tuple(
            message for message in recorded if isinstance(message, ToolResultMessage)
        )
        self.calls = self.message.tool_calls
        # Results, records and events use the call ID as their key, so calls
        # that share an ID cannot get a result each.
        if len({call.id for call in self.calls}) != len(self.calls):
            raise ValueError("A step requires unique tool call IDs")
        self.tools = {tool.name: tool for tool in tools}
        self.call_indices = {call.id: index for index, call in enumerate(self.calls)}
        self.futures: dict[str, Future[ToolOutcome]] = {}

    def _context(self, call: ToolCall) -> ToolCallContext:
        return ToolCallContext.model_construct(
            step=self.step,
            call=call,
            options=self.options,
            messages=self.context_messages,
        )

    def decide_call(
        self, tool_call: ToolCall, nested_call: ToolCall | None
    ) -> ToolResult | PendingToolInput | None:
        """The decision on `tool_call`, a call of this step, or on `nested_call`,
        a call that its tool makes for the model, such as a program's: the
        run's before_tool_call hook, then the user's approval when the call
        requires it."""
        call = nested_call or tool_call
        if self.run.config.hooks.before_tool_call is not None:
            decision = self.run.config.hooks.before_tool_call(self._context(call))
            if decision is not None:
                return decision
        gated = self.run.config.approval_tool(call.name)
        if gated is None:
            return None
        approvals = self.run.approvals
        if approvals is None:
            return cannot_ask_result(call.name)
        decision = approvals.request_approval(self.run, tool_call, nested_call, gated)
        if isinstance(decision, PendingToolInput):
            return decision.model_copy(update={"approval": True})
        if isinstance(decision, ToolProgress):
            self.run.publish_event(
                ToolUpdateEvent(
                    **self.run.event_context,
                    message_id=self.message_id,
                    step_index=self.step.index,
                    tool_call=tool_call,
                    progress=decision,
                )
            )
            return None
        return decision

    def _recorded_before(self) -> tuple[ToolResultMessage, ...]:
        """Recorded tool results before a call: earlier steps, then this step's
        completed results in call order."""
        with self.run.execution_lock:
            results = [
                execution.result
                for call in self.calls
                if (execution := self.record.tools.get(call.id)) is not None
                and execution.result is not None
            ]
        return (*self.recorded_results, *results)

    def _was_started(self, call: ToolCall) -> bool:
        with self.run.execution_lock:
            return call.id in self.record.tools

    def _completed_call_ids(self) -> set[str]:
        with self.run.execution_lock:
            return {
                call_id
                for call_id, execution in self.record.tools.items()
                if execution.result is not None
            }

    def _start(
        self,
        calls: list[ToolCall],
        *,
        approved: bool = False,
        approval_id: str | None = None,
        children: list[RunState] | None = None,
        nested_answers: list[NestedInputAnswer] | None = None,
        merged_arguments: dict[str, JsonValue] | None = None,
    ) -> None:

        def operation() -> ToolOutcome:
            outcome = self._execute_tool(
                calls=calls,
                approved=approved,
                approval_id=approval_id,
                children=children,
                nested_answers=nested_answers,
                merged_arguments=merged_arguments,
            )
            if len(calls) > 1 and not isinstance(outcome, ToolResult):
                raise ValueError("Batched tools must return a completed result")
            if isinstance(outcome, ToolResult):
                self.run.record_tool_results(outcome, calls)
            return outcome

        future = self.run.work.start(operation)
        for member in calls:
            self.futures[member.id] = future

    def _collect_results(self) -> None:
        for call_id, future in tuple(self.futures.items()):
            if not future.done():
                continue
            del self.futures[call_id]
            result = future.result()
            index = self.call_indices[call_id]
            call = self.calls[index]
            if not isinstance(result, ToolResult):
                self.run.record_pending_tool(call, result)

    def _refuse_calls_over_limit(self) -> None:
        """Record an error result for each call of a step that is over the
        limit. The number of calls decides it, so a restored step refuses the
        calls that the live step refused."""
        if len(self.calls) <= MAX_TOOL_CALLS_PER_STEP:
            return
        completed_call_ids = self._completed_call_ids()
        result = too_many_calls_result(len(self.calls))
        for call in self.calls:
            if call.id in completed_call_ids:
                continue
            tool = self.tools.get(call.name)
            self.run.start_tool_calls([call], tool.display_name if tool else None)
            self.run.record_tool_results(result, [call])

    def execute(self) -> bool:
        try:
            with self.run.cancellation_signal.on_cancel(self.run.work.notify_activity):
                self._refuse_calls_over_limit()
                while True:
                    self.run.cancellation_signal.check()
                    self.run.begin_work_cycle()
                    self._collect_results()
                    completed_call_ids = self._completed_call_ids()
                    for call in self.calls:
                        if (
                            call.id in self.progress.finalized_tool_call_ids
                            or call.id not in completed_call_ids
                        ):
                            continue
                        self.run.finish_tool(
                            call,
                            self._context(call)
                            if self.run.config.hooks.after_tool_call is not None
                            else None,
                        )
                    completed_call_ids = self._completed_call_ids()
                    if len(self.progress.finalized_tool_call_ids) == len(self.calls):
                        return True
                    blocked_sequences: set[str] = set()
                    for index, call in enumerate(self.calls):
                        if call.id in self.progress.finalized_tool_call_ids:
                            continue
                        tool = self.tools.get(call.name)
                        if tool and tool.execution_mode == ToolExecutionMode.SEQUENTIAL:
                            sequence = tool.sequence_group or call.name
                            if sequence in blocked_sequences:
                                continue
                            # Pending input and child waits retain their place in order.
                            blocked_sequences.add(sequence)
                        if call.id in completed_call_ids or call.id in self.futures:
                            continue
                        with self.run.execution_lock:
                            pending = self.progress.pending_tool_calls.get(call.id)
                            suspend = self.run.suspension_requested
                        if suspend:
                            continue
                        if (
                            tool is None
                            and not isinstance(pending, PendingToolInput)
                            and self._was_started(call)
                        ):
                            # The call started, then waited for input or child
                            # runs or lost its owner, and its tool was removed.
                            if pending is not None:
                                self.run.resolve_tool_wait(call)
                            self.run.record_tool_results(
                                ToolResult(content=STOPPED_CALL_MESSAGE, is_error=True),
                                [call],
                            )
                            continue
                        if isinstance(pending, (PendingToolInput, NestedInputWait)):
                            self._continue_input_wait(call, pending)
                            continue
                        if isinstance(pending, ChildRunWait):
                            self._continue_child_wait(call, pending)
                            continue
                        self._start_compatible_calls(call, index, completed_call_ids)
                    if not self.run.suspension_requested:
                        self._continue_open_inputs()
                    if not self.futures:
                        if len(self._completed_call_ids()) > len(completed_call_ids):
                            continue
                        # See ToolInvocation.run_work. Work that ended since
                        # the cycle began, such as a program that parked
                        # after its offer, gets another cycle.
                        if self.run.work.tool_phase_idle:
                            return False
                    self.run.wait_for_tool_activity()
        except BaseException:
            self.run.cancellation_signal.cancel()
            self.run.work.notify_activity()
            raise

    def _continue_child_wait(self, call: ToolCall, pending: ChildRunWait) -> None:
        """Continue a call once its child runs completed, or watch them."""
        if self.run.coordination is None:
            raise ValueError("Child dependency requires an execution coordinator")
        children = self.run.coordination.completed_child_states(pending.run_ids)
        if children is None:
            self.run.watch_children(pending.run_ids)
            return
        self.run.resolve_tool_wait(call)
        self._start([call], children=children)

    def _continue_input_wait(
        self, call: ToolCall, pending: PendingToolInput | NestedInputWait
    ) -> None:
        """Continue a call once each of its requests has an answer: run it,
        record its denial, or continue its tool with the answers."""
        requests = (
            [nested.request for nested in pending.requests]
            if isinstance(pending, NestedInputWait)
            else [pending]
        )
        with self.run.execution_lock:
            answers = self.progress.human_tool_answers
            found = [
                answer
                for request in requests
                if (answer := answers.get(request.request_id)) is not None
            ]
        if len(found) < len(requests):
            return
        self.run.resolve_tool_wait(call)
        if isinstance(pending, PendingToolInput) and (
            found[0].decision != InputDecision.APPROVE
        ):
            self.run.record_tool_results(
                found[0].result
                or ToolResult(content=DENIED_CALL_MESSAGE, is_error=True),
                [call],
            )
        elif call.name not in self.tools:
            self.run.record_tool_results(
                ToolResult(content=UNAVAILABLE_CALL_MESSAGE, is_error=True), [call]
            )
        elif isinstance(pending, PendingToolInput):
            self._start(
                [call],
                approved=True,
                approval_id=pending.request_id if pending.approval else None,
            )
        else:
            self._start(
                [call],
                nested_answers=[
                    NestedInputAnswer(request=request, answer=answer)
                    for request, answer in zip(pending.requests, found, strict=True)
                ],
            )

    def _continue_open_inputs(self) -> None:
        """Give the answers of open requests to the tools that made their
        calls, one call's requests at a time; see
        AgentTool.continue_open_input."""
        with self.run.execution_lock:
            answers = self.progress.human_tool_answers
            by_call: dict[str, list[NestedInputAnswer]] = {}
            for request_id, request in self.progress.open_inputs.items():
                answer = answers.get(request_id)
                if answer is not None:
                    by_call.setdefault(request.tool_call.id, []).append(
                        NestedInputAnswer(request=request, answer=answer)
                    )
        for answered in by_call.values():
            opened = answered[0].request
            call = opened.tool_call
            tool = self.tools.get(call.name)
            if tool is None or tool.continue_open_input is None:
                continue
            invocation = ToolInvocation(
                call_id=call.id,
                call_index=self.call_indices.get(call.id, 0),
                arguments=deepcopy(call.arguments),
                cancellation=self.run.cancellation_signal,
                update=lambda _progress: None,
                messages=self.context_messages,
                recorded_results=self._recorded_before(),
                compacted_messages=self.compacted_messages,
                nested_calls=_NestedCallGate(
                    self, call, opened.message_id, opened.step_index
                ),
                run_work=self.run.work,
                input_requests=_InputRequests(
                    self, call, opened.message_id, opened.step_index
                ),
                run_id=self.run.id,
            )
            try:
                taken = tool.continue_open_input(invocation, answered)
            except Exception:
                logger.exception("Tool %s did not take its answers", call.name)
                continue
            self.run.resolve_open_inputs(taken)

    def _start_compatible_calls(
        self, call: ToolCall, index: int, completed_call_ids: set[str]
    ) -> None:
        tool = self.tools.get(call.name)
        if (
            tool is not None
            and tool.interrupted_result is not None
            and self._was_started(call)
        ):
            # A lost execution owner left the call running. The result ends the
            # call through `finish_tool`, as a completed call does.
            self.run.record_tool_results(tool.interrupted_result, [call])
            return
        if (
            tool is None
            or tool.merge_arguments is None
            or tool.prepare_arguments is not None
            or self.run.config.hooks.before_tool_call is not None
            or self.run.config.approval_tool(call.name) is not None
            or not call.arguments_complete
            or call.argument_error
            or self.message.stop_reason == "length"
        ):
            self._start([call])
            return
        group = [call]
        arguments = deepcopy(call.arguments)
        for candidate in self.calls[index + 1 :]:
            if candidate.name != call.name:
                continue
            eligible = (
                candidate.id not in completed_call_ids
                and candidate.id not in self.futures
                and candidate.id not in self.progress.pending_tool_calls
                and candidate.arguments_complete
                and not candidate.argument_error
            )
            if not eligible:
                if tool.execution_mode == ToolExecutionMode.SEQUENTIAL:
                    break
                continue
            merged = tool.merge_arguments(arguments, deepcopy(candidate.arguments))
            if merged is None:
                if tool.execution_mode == ToolExecutionMode.SEQUENTIAL:
                    break
                continue
            arguments = merged
            group.append(candidate)
        self._start(
            group,
            merged_arguments=arguments if len(group) > 1 else None,
        )

    def _prepared_arguments(
        self, tool: AgentTool, call: ToolCall, *, approved: bool
    ) -> dict[str, JsonValue] | ToolResult | None:
        """The arguments that the call runs with, from the tool's
        `prepare_arguments`, or the result that replaces the call. None: the
        call runs with its own arguments."""
        if approved:
            # The arguments that the user saw, also when the tool lost its
            # step while the call waited.
            saved = self.run.executed_arguments(call)
            if saved is not None or tool.prepare_arguments is None:
                return saved
            # The tool got its step while the call waited. Its arguments
            # would not be the arguments that the user approved.
            return ToolResult(content=CHANGED_CALL_MESSAGE, is_error=True)
        if tool.prepare_arguments is None:
            return None
        outcome = tool.prepare_arguments(
            self.run.id,
            call.id,
            deepcopy(call.arguments),
            self.run.cancellation_signal,
        )
        if not isinstance(outcome, ToolResult):
            self.run.record_executed_arguments(call, outcome)
        return outcome

    def _decide_prepared(
        self, call: ToolCall, prepared: dict[str, JsonValue] | None
    ) -> ToolOutcome | None:
        """`decide_call` for a direct call, with its prepared arguments."""
        if prepared is None:
            return self.decide_call(call, None)
        decision = self.decide_call(
            call.model_copy(update={"arguments": deepcopy(prepared)}), None
        )
        if isinstance(decision, ToolResult):
            # The call does not run, so it has no arguments of a run.
            self.run.clear_executed_arguments(call)
        return decision

    def _execute_tool(
        self,
        *,
        calls: list[ToolCall],
        approved: bool = False,
        approval_id: str | None = None,
        children: list[RunState] | None = None,
        nested_answers: list[NestedInputAnswer] | None = None,
        merged_arguments: dict[str, JsonValue] | None = None,
    ) -> ToolOutcome:
        """`approved` starts a call whose request the user approved;
        `approval_id` names that request when the run's approvals opened it.
        `nested_answers` continue a call that waited for the requests of calls
        that its tool made.

        A tool's `prepare_arguments` runs first. The run's hook and the user's
        approval get its arguments, and the record of the call saves them. An
        approved call runs with the saved arguments, so it runs with the
        arguments that the user saw and does not prepare them again."""
        call = calls[0]
        cancellation_signal = self.run.cancellation_signal
        step = self.step
        options = self.options
        tool = self.tools.get(call.name)
        self.run.start_tool_calls(calls, tool.display_name if tool else None)
        cancellation_signal.check()
        if (
            tool is None
            or options.tool_choice == ToolChoiceOptions.NONE
            or (
                isinstance(options.tool_choice, NamedToolChoice)
                and call.name != options.tool_choice.name
            )
        ):
            content = (
                NO_TOOL_CAN_RUN_RESULT
                if options.tool_choice == ToolChoiceOptions.NONE
                else f"Tool {call.name} is unavailable for this step."
            )
            # The agent's hint can say what to call instead of an unknown
            # tool, such as a code mode function or its own name for a tool.
            if (
                tool is None
                and options.tool_choice != ToolChoiceOptions.NONE
                and self.run.config.hooks.unknown_tool_hint is not None
            ):
                content = self.run.config.hooks.unknown_tool_hint(call.name) or content
            return ToolResult(content=content, is_error=True)
        if (
            call.argument_error
            or not call.arguments_complete
            or self.message.stop_reason == "length"
        ):
            return ToolResult(
                content=call.argument_error or "Tool arguments were truncated.",
                is_error=True,
            )
        if children is None and nested_answers is None:
            outcome = self._prepared_arguments(tool, call, approved=approved)
            if isinstance(outcome, ToolResult):
                return outcome
            prepared = outcome
        else:
            # A continuation runs with the arguments that its call started with.
            prepared = self.run.executed_arguments(call)
        if not approved and children is None and nested_answers is None:
            decision = self._decide_prepared(call, prepared)
            if decision is not None:
                return decision
        cancellation_signal.check()
        active = threading.Event()
        active.set()

        def update(progress: ToolProgress) -> None:
            with self.run.execution_lock:
                if not active.is_set() or not self.run.is_accepting:
                    logger.debug("Ignoring late tool progress: %s", call.id)
                    return
                cancellation_signal.check()
                for member in calls:
                    self.run.publish_event(
                        ToolUpdateEvent(
                            **self.run.event_context,
                            message_id=self.message_id,
                            step_index=step.index,
                            tool_call=member,
                            progress=progress,
                        )
                    )

        invocation = ToolInvocation(
            call_id=call.id,
            call_index=self.call_indices[call.id],
            arguments=prepared
            if prepared is not None
            else merged_arguments
            if merged_arguments is not None
            else deepcopy(call.arguments),
            arguments_prepared=prepared is not None,
            cancellation=cancellation_signal,
            update=update,
            messages=self.context_messages,
            recorded_results=self._recorded_before(),
            compacted_messages=self.compacted_messages,
            agents=self.run.coordination.for_tool(call.id, self.message_id, active)
            if self.run.coordination
            else None,
            nested_calls=_NestedCallGate(self, call, self.message_id, self.step.index)
            if self.run.config.hooks.before_tool_call is not None
            or self.run.config.approval_tools
            else None,
            run_work=self.run.work,
            input_requests=_InputRequests(self, call, self.message_id, self.step.index),
            run_id=self.run.id,
            approval_id=approval_id,
        )
        try:
            if children is not None:
                if tool.result_from_children is None:
                    raise ValueError(
                        "Tool does not support completing child dependencies"
                    )
                try:
                    result = tool.result_from_children(invocation, children)
                except Exception as error:
                    logger.exception("Tool completion failed for %s", call.name)
                    result = ToolResult(
                        content=f"Tool failed with error: {error}", is_error=True
                    )
                if self.run.coordination is not None:
                    self.run.coordination.observe_children(
                        [child.run_id for child in children]
                    )
                return result
            try:
                if nested_answers is None:
                    outcome = tool.execute(invocation)
                elif tool.resume_with_input is None:
                    raise ValueError("Tool does not support continuing after input")
                else:
                    outcome = tool.resume_with_input(invocation, nested_answers)
            except BeforeToolCallFailed as failed:
                raise failed.error
            except Exception as error:
                logger.exception("Tool execution failed for %s", call.name)
                return ToolResult(
                    content=f"Tool failed with error: {error}", is_error=True
                )
            if (
                isinstance(outcome, PendingToolInput)
                and outcome.mode == InputMode.EXECUTE
            ):
                raise ValueError("Execution approval belongs in before_tool_call")
            return outcome
        finally:
            with self.run.execution_lock:
                active.clear()


class _InputRequests(InputRequests):
    """Opens the requests that one direct call, or a call that it makes for
    the model, opens while it runs. They show at `message_id` and
    `step_index`, the place of the call."""

    def __init__(
        self, batch: ToolBatch, call: ToolCall, message_id: str, step_index: int
    ) -> None:
        self._batch = batch
        self._call = call
        self._message_id = message_id
        self._step_index = step_index

    def ask(
        self,
        request: BaseModel,
        *,
        nested_call: ToolCall | None = None,
        arguments_prepared: bool = False,
    ) -> NestedInputRequest | ToolResult:
        batch = self._batch
        approvals = batch.run.approvals
        if approvals is None:
            return ToolResult(
                content="The call needs the user's input, and this run cannot "
                "ask for it, so it did not run.",
                is_error=True,
            )
        outcome = approvals.request_input(batch.run, self._call, nested_call, request)
        if isinstance(outcome, ToolResult):
            return outcome
        nested = NestedInputRequest(
            message_id=self._message_id,
            step_index=self._step_index,
            tool_call=self._call,
            nested_call=nested_call,
            request=outcome.model_copy(
                update={"arguments_prepared": arguments_prepared}
            ),
        )
        batch.run.open_nested_input(nested)
        return nested

    def withdraw(self, request: NestedInputRequest) -> None:
        self._batch.run.withdraw_nested_input(request)


class _NestedCallGate(NestedCallGate):
    """Decides the calls that one direct call makes for the model. Its
    requests show at `message_id` and `step_index`, the place of the call."""

    def __init__(
        self, batch: ToolBatch, call: ToolCall, message_id: str, step_index: int
    ) -> None:
        self._batch = batch
        self._call = call
        self._message_id = message_id
        self._step_index = step_index

    @property
    def run_id(self) -> str:
        return self._batch.run.id

    def decide(
        self, call: ToolCall, *, arguments_prepared: bool = False
    ) -> ToolResult | NestedInputRequest | None:
        batch = self._batch
        try:
            decision = batch.decide_call(self._call, call)
        except Exception as error:
            raise BeforeToolCallFailed(error) from error
        if not isinstance(decision, PendingToolInput):
            return decision
        request = NestedInputRequest(
            message_id=self._message_id,
            step_index=self._step_index,
            tool_call=self._call,
            nested_call=call,
            request=decision.model_copy(
                update={"arguments_prepared": arguments_prepared}
            ),
        )
        batch.run.open_nested_input(request)
        return request

    def withdraw(self, request: NestedInputRequest) -> None:
        self._batch.run.withdraw_nested_input(request)
