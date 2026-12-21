# Agent runtime

`onyx/agents` runs tool-using LLM agents for chat.
A feature brings a system prompt, a set of tools, and an optional next-step decision. The runtime
handles the rest: the generation loop, tool execution, subagents, context compaction,
streaming events, cancellation, and record-keeping.

| File | Contents |
| --- | --- |
| `runtime.py` | Agent configuration and history, run lifecycle, and model-step execution functions. |
| `models.py` | Conversation context, step decisions, and run records. |
| `concurrency.py` | Tracked threads, update acceptance, and event delivery. |
| `agent_coordination.py` | Optional child discovery, execution control, and archive access. |
| `tool_execution.py` | Parallel tool execution, pending input, and result finalization. |
| `tools.py` | `AgentTool`, `ToolInvocation`, and the `AgentControl` interface. |
| `events.py` | Typed execution events. |
| `compaction.py` | Token budgets, checkpoints, and history summarization. |
| `execution_records.py` | Model-history replay and input message identities. |

Message and request types, and `CancellationSignal`, come from [`onyx/llm`](../llm/README.md).

## The model

Three ideas cover most of the runtime.

An **agent** holds the configuration and conversation state used to execute a run.
Chat creates a fresh `Agent` for each request from saved history.
`AgentState` holds the in-memory messages and compaction checkpoint.
SDK callers can also reuse an `Agent` across runs; each run appends to its history.
Tools are fixed at agent construction. Instructions, execution permissions, and generation settings can change in `PreparedStep`.

A **run** is one execution of an agent, with a step budget. It drives the agent until the
model produces a final answer (`COMPLETE`), the budget runs out (`LIMIT`), someone cancels it
(`CANCELLED`), or something breaks (`ERROR`).
It can also suspend (`SUSPENDED`) while awaiting input, then continue with the same identity and remaining budget.

`Run` owns its live state, thread startup, cancellation, suspension, resumption, and completion.
The agent and coordinator retain references to that execution. `RunState` holds its current data.
`run.snapshot()` returns an independent `RunState` copy for inspection and storage.
Execution functions prepare model calls, compact history, and advance steps using the run's state.
`ToolBatch` schedules one step's tools and finalizes each result when it becomes ready.
It reads and updates the run's recorded step; the run tracks workers until they finish.
Execution returns when it reaches a suspension or completion boundary.
`Agent` combines preceding history with its latest run when starting another execution.
A new run can start after the previous run saves its output and its owned work drains.
Cancellation rejects late output. Running tools retain ownership until they return.
Work already started can still produce external side effects. Cancellation does not undo that work.

A **step** is one model generation together with the results of any tool calls it made. A run
is a loop over steps: generate, execute tools, decide whether to continue.

During a run, the agent emits typed `AgentEvent` values to `on_event`:

| Event types | What they report |
| --- | --- |
| `agent_start`, `agent_end` | The run starts or ends. The end event includes its outcome. |
| `input_required`, `input_ended`, `agent_suspended` | A call awaits identified input, the call stops waiting (with the applied answer, or none when its run or scope stopped), or execution releases its workers at a supported boundary. |
| `message_start`, `message_update`, `message_end` | An assistant message starts, receives content updates, or ends with its accepted content and outcome. |
| `tool_start`, `tool_update`, `tool_end` | A tool call starts, reports progress, or returns a result. |
| `tool_result_amended` | A finish or suspend hook set the final result of a call of this run. |

Each event carries a run ID so consumers can distinguish concurrent executions.
The run applies generation updates under its state lock before notifying listeners.
Cancellation preserves accepted partial output; `snapshot()` copies that state for independent inspection.
Message events carry an explicit message ID. Updates reuse the LLM content delta types.
Tool-call starts carry the call ID and name; argument updates carry only new raw text.
The runtime retains incomplete arguments for snapshots. The tool-call end supplies parsed arguments or an argument error.
Provider retries happen within this message lifecycle; they do not start another agent message.
Chat converts these events into frontend packets for text, reasoning, tool activity, and response completion.
For durable chat, the run ID is the reserved assistant chat message ID, represented as a string.
Message IDs identify the individual model messages within that response.
Standalone and temporary incognito runs use generated run IDs.

## Quick start

```python
from onyx.agents.runtime import Agent
from onyx.agents.tools import AgentTool, ToolInvocation
from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import ToolDefinition, ToolResult, UserMessage
from onyx.tracing.flows import LLMFlow


def get_weather(invocation: ToolInvocation) -> ToolResult:
    return ToolResult(content=f"Sunny in {invocation.arguments['city']}")


agent = Agent(
    llm,  # any LLM, e.g. onyx.llm.factory.get_default_llm()
    generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
    system_prompt="You are a weather assistant.",
    tools=[
        AgentTool(
            definition=ToolDefinition(
                name="get_weather",
                description="Get the weather for a city.",
                parameters={
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                },
            ),
            execute=get_weather,
        )
    ],
)
run = agent.start(
    background=False, messages=[UserMessage(content="Weather in Oslo?")], max_steps=5
)
result = run.result()
print(result.output.text)
```

`start(background=False)` runs on the calling thread until execution suspends or finishes.
Call `run.result()` to wait for the final result; it also waits through suspension.
An application can attach a `RunStore` through the coordinator to save terminal output on the execution thread.
`start()` defaults to `background=True`: it starts a worker thread and returns immediately. Register event delivery when starting:

```python
run = agent.start(
    messages=[UserMessage(content="Weather in Oslo?")],
    max_steps=5,
    on_event=render_event,
)
result = run.result(timeout=60)
```

`on_event` receives events from the first step. A later `subscribe()` receives subsequent events.
`run.result(timeout=60)` returns `RunResult`,
containing the final assistant message, step count, and stop reason.
`agent.state` returns an isolated view of conversation history and its compaction checkpoint.
Pass the current question, attachments, and request context together to `start(messages=...)`.
Compaction protects that input group until the model responds. Earlier failed input remains recorded but can be compacted for a new request.
An Agent accepts another run after its previous run finishes and releases execution ownership.
Execution ownership remains reserved until tools, callbacks, and event delivery drain.
A suspended run keeps its conversation reserved, even after its workers become idle.

Run lifecycle notifications have distinct meanings:

| Notification | Meaning |
| --- | --- |
| Result ready | The final output and outcome are available. Saving and cleanup can still be running. |
| Saved completion | The coordinator has saved terminal output, or reports a storage failure. |
| Settled | The current execution has suspended or produced a final result. |
| Idle | Tool work and event delivery have drained. A suspended run can resume or transfer ownership. |

Initial execution and resumption use the same thread-launch path. `Run` owns startup rollback,
terminal output, and cleanup. The coordinator resolves child results by run ID; a `Run` represents local execution.
The coordinator calls its `RunStore` to save output after the result becomes available.

## Features and hooks

An agent's application state and step decisions live in its feature, an `AgentFeature` (`Agent(feature=...)`).
`bind()` returns the `RunHooks` of each run when it starts: its tools and its hooks.
`RunHooks` is the only place hooks are declared. A hook that is `None` is absent, which differs from one that changes nothing:
without `prepare_step` the run uses its defaults, and without `before_tool_call` it can merge calls.
A feature decides at `bind()` which hooks a run has, for example `prepare_tool_result` only with a sandbox turn.
`RunHooks.bind()` returns itself, so an agent without feature state passes `feature=RunHooks(...)`.
The run holds one `RunConfig` for its execution: the model, the default step, the tools and phases, the hooks and `on_drained`.
It releases the configuration when a finished run's work drains or when the run hands off.
A suspended run keeps it, because `Run.resume()` continues with it.
A feature never holds its Agent or a Run, and an agent holds no callable bound to itself.
A finished agent, its runs and its feature are therefore freed by reference counting, without a garbage collection pass.

## Preparing and completing steps

`prepare_step(StepInput)` returns a `PreparedStep` for an allowed model call.
It receives conversation history, this run's input and output, the step budget, and the previous completed step.
It also receives the compaction checkpoint that the history has before the step (`StepInput.checkpoint`).
The runtime records when it sent each step's request, and to which provider, model and tool family, on the step's assistant message (`AssistantMessage.request`).
`StepInput.received_inputs` contains submitted instructions and unread background results.
The runtime accepts them before the next model call, including when no preparation callback exists.
A feature can return `PreparedStep.input_messages` to transform their content, for example to remap citations.
Preserve each input's identity, provenance, and order. The runtime records accepted inputs with their step.
Each input needs `InputMessageMetadata`; the runtime rejects untagged input, because compaction keeps the latest untagged user message as the task.
`InputMessageMetadata.content_metadata` reaches preparation only; accepted history keeps the source and source run.
Acceptance belongs to `RunOwnership.accept_inputs`; if it declines, the runtime prepares the step again.
The input holds the run's recorded messages, not copies. A frozen model holds them in tuples.
A hook that replaces a field or changes a sequence gets an error, and the run fails.
The messages are not frozen: read them and their nested data, and do not change them.
`previous` references the matching messages within that input.
Without this callback, the agent uses its configured instructions, tools, and model options.
A custom callback supplies the step's instructions and generation options; the runtime does not merge those defaults into it.
Pass executable tools to `Agent(tools=...)`. Construction snapshots their definitions and fixes their order.
A feature's tools (`RunHooks.tools`) follow them; they are bound to the feature's live state for each run. `Agent.start` checks the names of the combined tools and the phases.
`Agent.tools` returns detached inspection copies; changing those copies cannot change the configured tools.
`PreparedStep.allowed_tool_names` restricts execution without changing the advertised definitions.
`None` allows every tool in the active phase; an empty set disables tool execution.
The runtime rejects unknown permission names and contradictory required or named tool choices before generation.

For deliberate schema changes, register named subsets with `Agent(tool_phases=...)` and select `PreparedStep.tool_phase`.
Each phase preserves the configured tool order.
Ordinary step restrictions should use permissions instead of creating a phase.
The LLM adapter handles provider exceptions that require narrower advertised definitions.
Saved steps retain both advertised declarations and execution permissions. Restoration validates the declarations before using those permissions.

`after_step(StepResult)` processes each completed step, including the last allowed step.
`StepResult` holds the recorded step under the same rules as `StepInput`.
Return `True` to continue or `False` to finish. Without this callback, the agent continues after tool calls
unless all results request termination. It stops after a final answer.
A continuation request at the step limit produces `LIMIT`; it does not prepare or execute another step.
The runtime decides the outcome of a step that declares tools and allows none; `after_step` still runs for it.
A call on that step does not run. It gets the error result `NO_TOOL_CAN_RUN_RESULT`, which asks for the final answer, and shows as a tool error.
If the step has calls, with or without text, the run takes one extra step.
The runtime resets the step limit so that the extra step is the run's last step.
Agents that answer on their last step therefore prepare it the same way.
This can go past `max_steps`, or lower the limit when the step came before it. A run takes at most one extra step.
A step without calls ends the run `COMPLETE` with its text as the answer. A step without calls or non-blank text fails the run.
Raise from `after_step` when output validation fails. The run retains the completed output and records the failure.

Both callbacks run on the execution thread. Request assembly and compaction use that thread too.
Compaction does not repeat either callback.
Callbacks must use bounded I/O and check cancellation during long operations.
Cancellation waits for a synchronous callback or model read to return before execution can finish.
`PreparedStep.assemble_messages` must be pure and repeatable: compaction can call it again with shorter history.
It borrows a read-only `Sequence[Message]`. Do not modify its messages or nested data; return replacements for changes.
The sequence is a tuple, but nested objects are not immutable. The model request shares the returned messages, the tool definitions and the options,
except a shallow copy of each assistant message with its replayable content; the model adapter does not change them.
Capture instructions and other step decisions during preparation. Assemble them around the history supplied by the runtime.
Do not fetch settings, advance feature state, or capture the original history inside the assembler.

`Agent` requires a `GenerationContext` with an explicit `LLMFlow` operation tag.
This context supplies tracing identity, content policy, and execution timeouts for every step.
The run copies these defaults at startup and owns its cancellation signal.
Caller cancellation propagates into the run. Run failure or cancellation does not cancel the caller's signal.
Each model call receives a separate context copy. Compaction applies its own tracing flow and timeout.
`PreparedStep.stall_timeout_s` overrides the stream's idle timeout; `None` uses the agent's setting.
Generation options remain part of `PreparedStep`, since tool choice and token limits can change between steps.
The executor enforces step permissions, `NONE`, and `NamedToolChoice` before tool approval or execution.
Other tool definitions remain in the request for cache reuse; the LLM adapter sends `AUTO` where a provider cannot take `NONE`.
Explicit calls recovered from model text follow the same permission checks as native calls.
A forbidden call returns a tool error so the model can retry; generation alone does not authorize execution.

`on_finish(results)` runs once when the run ends, for every outcome, on the execution thread.
It receives the run's recorded tool results, not copies, and must not change them.
It returns `ToolResultAmendment` values: each one replaces the recorded result of a call this run
started, or gives a call that ended without a result (such as on Stop) its result.
The call keeps its execution status.
The run applies them and publishes `tool_result_amended` before `agent_end` and before it saves output.
A hook that raises `ReleaseFailed` gives its amendments, and the run then fails with its error.
On suspend, the run fails instead of suspending.
A cancelled run (Stop or deadline) stays cancelled; the hook's error is only logged.
A hook that fails otherwise or stops for cancellation is logged; the run keeps its outcome and recorded results.
An amended result inside the compaction checkpoint drops the checkpoint, so the next request summarizes the new result.
`on_suspend(results)` has the same contract; it runs when the run suspends, before the run captures its state.
Chat code mode uses these hooks to close its cells and save what they did, also for a call that Stop interrupted.
`on_drained()`, an `Agent` argument rather than a feature hook, runs after each finish or suspension, once the run's work has drained:
its tool threads, including calls that ignored a Stop, and the work of its foreground children.
Background children do not hold it back.
A suspension calls the hook only when no foreground child waits or works; otherwise the run's later end calls it.
A run that hands off in that state calls no hook: an early call could end state that a child still uses. The owner that restores the run calls the hook at the run's end.
It runs on the thread that ended that work, so it must be short. It returns nothing and cannot change results.
Errors, including `AgentCancelled`, are logged; the run still becomes idle and reusable.
Chat's root agent gets it from `create_chat_agent`, or from `bind_run_store` when it is restored, to end per-run tool state; subagents share the root's tools and install no `on_drained` hook.
The sandbox tools end their sandbox turn there, which starts the session save.

Optional tool callbacks cover interception and enrichment:

| Callback | Contract |
| --- | --- |
| `before_tool_call` | Return a `ToolResult` to skip execution, `PendingToolInput` to await input, or `None` to proceed. |
| `after_tool_call` | Enrich an already accepted result. Failure preserves that result and fails the run. |
| `prepare_tool_result` | Replace a completed result before the run records and streams it. Failure fails the run. An amendment's preparation runs under the run's cancellation signal; when it fails or stops, the amendment applies as the release hook made it. |
| `unknown_tool_hint` | Give the result of a call of a tool that the agent does not offer; `None` keeps the default result. Chat agents say how to call a code mode function from a program, and name the tool that they offer for another tool family's name. |

Tool callbacks receive the run's objects, not copies, since history and results can be large. `ToolCallContext` is frozen.
It holds the recorded call and the step's options. Its history is the step's model-view tuple, which the step's tools also get.
`after_tool_call` gets a new `ToolResult` whose content and details are the recorded ones. `ToolResultContext`, like
`ToolInvocation.recorded_results`, references the recorded results. Hooks must not change these objects: they return a
new result instead, for example with `model_copy(update=...)`.
`Run.record_tool_results` calls it for every result, one at a time in the order the calls complete, with the results of the step that the run recorded before.
Its result is what the live `tool_update` event, the saved history and the model get. `ToolResult.full_value` reaches the hook; the recorded `ToolResultMessage` has no such field (both share `ToolResultFields`).
The amendments of the finish and suspend hooks go through it too, with `amended=True`.
A batch that completes after the run closed reaches neither the hook nor the record.
It runs under the run's result lock: while it works, the run's other results, and Stop handling on the execution thread, wait for it.
Chat uses it to save large results to a file in the sandbox VM (`tools/tool_implementations/sandbox/spill.py`).
Transformations of a tool's own meaning belong inside the tool, before it returns a valid result.
A tool that calls other tools for the model, such as a code mode program, gets `ToolInvocation.nested_calls`, a `NestedCallGate`.
`NestedCallGate.decide` applies `before_tool_call`, then the approval gate below, to each of those calls.
A decision that waits for input is an open `NestedInputRequest`: the run publishes `input_required` at once, with the outer call as `tool_call` and the waiting call as `nested_call`.
The waiting call does not block a thread.
The tool returns its open requests in `NestedInputWait`, which the run saves as the outer call's pending entry, like `ChildRunWait`, so the run can suspend and transfer.
When every request has an answer, the runtime calls `AgentTool.resume_with_input` with the answers instead of repeating `execute`.
An approved request runs its call; a denied one gives the call the answer's result.
The continuation returns a result, or another `NestedInputWait`.
A tool that stops waiting, for example because its program ended, ends the request with `NestedCallGate.withdraw`.
`NestedCallGate.run_id` names the run whose calls the gate decides, so a tool can key per-call state to that run.
A call can also open a request while it runs, such as an MCP server's form: `ToolInvocation.input_requests` asks the run's `ToolApprovals.request_input` and opens the request (`InputKind.FORM`) at the place of the call, also for a call that a tool makes for the model. The call returns it in a `NestedInputWait`, and its answer continues the call with its tool's `resume_with_input`, with the arguments that the call ran with.
A request that no `NestedInputWait` holds stays open: the run saves it in `RunProgress.open_inputs`, also while it suspends.
Its answer goes to `AgentTool.continue_open_input` of the tool that made the call, such as for a program that waits in the background.
The tool returns the requests that it took; the run ends those, and offers the others again at its next wake.
The run offers one call's answered requests together, so a tool keeps all requests that one task waits for under one call.
For example, a code cell opens all of its requests under the call that started it, also while a wait call observes it.
The `before_tool_call` hook then sees the step of that call; for a cell rebuilt from a saved run, it sees the step in which the cell continued.
Open requests end with the run.
A hook that raises fails the run, as for a direct call: `decide` raises `BeforeToolCallFailed`, which the tool lets leave `execute`.
A code mode program stops at the failure; the observation that reports its end raises it.
When no observation reports that end, the cells' finish or suspend hook raises `ReleaseFailed`.

Approval is separate from the callbacks. An `AgentTool` can have an `approval_tool` lookup. For the name of a call, its own call or a call that it makes for the model, the lookup gives the value that `ToolApprovals` asks the user's approval with, or `None` for a call that runs without approval.
The runtime reads the lookup for each call, so a call of a function that joins the run during a turn is gated too.
The runtime gates those calls through the coordinator's `ToolApprovals` (`AgentCoordinator(approvals=...)`).
A call whose `before_tool_call` request the user approves runs without asking `ToolApprovals`.
`ToolApprovals.request_approval(run, tool_call, nested_call, tool)` returns a `PendingToolInput` to wait for, a `ToolResult` for a call that cannot wait, or `None` when a standing grant approves the call or the call needs no approval. `tool_call` is the call of the run's step; `nested_call` is the call that its tool makes for the model, or `None` for a direct call. `tool` is the value that the `approval_tool` lookup gave for the call.
`ToolApprovals.withdraw_input(request)` ends the request of a call that a tool made for the model when that call stops waiting while the run goes on: its program ended or its park was refused. An approval ends as expired, and a question or form ends as cancelled unless it already has an answer.
The runtime logs a `withdraw_input` that raises, so the waiting call still ends.
The requests of a run that ends are the application's to close; the run store does it when it releases the run.
Answers live in `RunProgress.human_tool_answers`. A request ends with the answer recorded there, or none, and the run reports it in `input_ended`.
To stop a run with answers, such as the user's rejection on Stop, submit them and cancel while holding `Run.execution_lock`; the run applies them only after it sees the cancellation.
A direct call whose answer denies it or supplies its result keeps that result, so the model sees it in later runs.
The runtime sets `PendingToolInput.approval` on the requests that `ToolApprovals` opens. That owner answers and withdraws only those requests; hook and question-tool requests do not have it.
`PendingToolInput.display_name` and `display_arguments` carry the application's name for the action and what it shows of the call to the card that shows the request.
Without `ToolApprovals`, such a call returns an error result.

The runtime records a tool's raw result before calling `after_tool_call`.
That callback can replace the result; its failure preserves the raw result and fails the run.
A tool's operation status describes its recorded result, not whether its callback has finished.
The runtime waits for tool callbacks, then `after_step`, before preparing another model call.

## Tools

An `AgentTool` pairs a `ToolDefinition` with a synchronous `execute` function. Each tool call runs on its own tracked thread.
The `ToolInvocation` argument provides everything the tool needs:

- `arguments` — the parsed JSON arguments.
- `call_id`, `call_index`, `messages` — the call's identity and logical working history: one tuple that all calls
  of the step share, of the run's messages, tool results with their details. Read only.
- `recorded_results` — every recorded tool result before the call, with details and without
  compaction: earlier steps, then this step's completed results in call order. Read only.
- `cancellation` — a `CancellationSignal`; long-running tools should call `check()` often.
- `update(ToolProgress(...))` — the current partial output and typed result details.
  The details type defines snapshot or delta semantics. Return the complete value in `ToolResult`.
  The run publishes the object as is: do not change it after the call, and send a new one for each update.
- `agents` — the subagent coordinator (next section).
- `run_work` — the run's work. A tool that starts work which outlives the call, such as a code mode
  program's driver, adds it with `run_work.track_operation(future)`, which holds the tool phase and
  the drain. Its end wakes the tool phase, which then offers open answers again, for example to a
  program that parked. `run_work.track_detached(future)` holds only the drain, for work such as a tool call that
  a program left running when it ended.

Tool calls run in parallel by default. `SEQUENTIAL` orders calls to the same registered tool name
within one step. Sequential tools with the same `sequence_group`, such as the sandbox file tools,
share one order. The next call waits for the previous call and its completion hook to finish.
A call waiting for input or children also holds that place in order. Other tool names can run concurrently.
This setting does not coordinate separate runs or API requests.
Results are accepted in whatever order tools finish, but model history keeps the original call order.
Result enrichment and final tool events run as results become ready. A slow tool does not delay
another tool's completion event. Callbacks still run serially on the run execution thread.

Application tools implement `_run(invocation, context)`. Public `run()` adds tracing,
cancellation checks, and expected-error handling.
`Tool.bind(get_context)` creates an SDK tool.
The binding resolves context during execution and calls public `run()`.
Chat retains search planning decisions in its feature state. Each search receives
that context and returns its new decisions as result metadata. After the step, the feature folds
those decisions in model-call order. Sibling searches can run in parallel without changing each
other's planning context. Compatible merged calls contribute one planning update.

Retrieval tools combine compatible query or URL lists before execution. One worker runs
that batch; each original call retains its ID and receives the pooled result and progress.
Other arguments must match. Merging can skip unrelated tool names. For a sequential tool,
merging stops at the first incompatible or blocked call to that same tool.
Shared retrieval uses the tool's existing combined-result limits.

Retrieval tools declare `merge_list_argument` using their query or URL parameter name.
Tools with a per-call item cap also set `merge_list_limit`; larger groups execute separately.
`Tool.bind` supplies the merger to the SDK, which does not inspect search fields.
Steps with a `before_tool_call` hook, calls that require approval, and calls waiting for input execute individually.
Batch results are recorded together before checkpoint capture; resumed runs skip completed calls.
Prompt assembly replaces exact repeated passages within a step with references to earlier results.


Tools return `ToolResult(is_error=True)` when the model can respond to a failure.
The runtime also logs ordinary tool exceptions and converts them to error results. Cancellation propagates.
A cancelled call returns no result; the run's finish hook can supply one (see `on_finish`).
On restore, a call that a lost owner left running runs again, unless the tool sets
`interrupted_result`; then the run saves that result as the call's result instead (status `error` for an error result).
Errors in runtime coordination or tool hooks can fail the run.
The runtime produces error results for unknown tool names, malformed arguments, and
arguments the model truncated. A step whose results all set `terminate=True` ends the run, whatever `after_step` returns,
and its unread messages wait for the next run.
A custom `after_step` function chooses whether to continue.

## Subagents

Pass an application-owned `AgentCoordinator` to `Agent.start` when tools need delegation.
The coordinator retains execution handles independently of the parent. Tools use `invocation.agents` to control authorized children.

```python
def delegate(invocation: ToolInvocation) -> ChildRunWait:
    child = invocation.agents.spawn_agent(
        child_agent,
        name="research",
        description="Investigate sources",
        max_steps=10,
        messages=task_messages,
    )
    return ChildRunWait(run_ids=[child.run_id])
```

Set `AgentTool.result_from_children` to convert the terminal child snapshots into a `ToolResult`.
The runtime suspends the parent while it waits, then calls this function without repeating `delegate`.
The function receives failed and cancelled snapshots too, so the feature can choose how to report them.
A successful completion callback marks those child failures as handled.

Spawning returns an `agent_id` for later messages and a `run_id` for that execution.
Agents nest at most `MAX_CHILD_DEPTH` levels below the root: the root, its children, and their children.
An agent at that depth is built without the spawn tool; it keeps the tools that reach existing agents.
An active background agent is an unfinished run (running or suspended) with a result row; only the spawn tool's runs have one.
Chat runs at most `MAX_RUNNING_AGENTS` active background agents on a branch; a spawn beyond that is a tool error,
and inbox work for an idle agent waits until a run finishes.
Every run checks the chat owner's token rate limits: a user's turn when it is sent or leaves the queue,
and a run that an agent starts when the run store reserves it. Inbox work checks capacity first, so it waits while the branch is full;
work over the limit becomes a failed run that its sender sees.
`POST /chat/chat-session/{session_id}/stop-subagents` takes the chat lock, drops pending work for agents below the root,
and stops every active background agent on the selected branch. The root turn and its foreground workers keep running.
A body `{"agent_id": ...}` limits the drop and the stop to that agent and the agents below it.
A parent's Stop blocks its later spawns. A stopped run records `RunFailureKind.STOPPED_BY_USER`,
also when it finishes or reaches its deadline after Stop returns and before its owner's control poll reads the Stop,
because its terminal save reads the Stop too:
`list_agents` shows "stopped by the user", and its result wakes no agent; the root reads it as a notice at its next step.
Return `ChildRunWait` to wait for results without holding a tool thread.
An agent's path is its parent's path plus its name, and it names one agent on the branch:
`register_child` refuses a name whose path a visible agent holds, finished agents included.
Chat's agent tools address agents by that path, or by `..` for the caller's parent; models never see agent IDs.

Foreground children are the default. The parent waits for their terminal results and cancels them on failure or cancellation.
Failed child cancellation records an error without skipping sibling cancellation or releasing locally owned work before it drains.
A suspended foreground child releases the parent's worker without cancelling its siblings.
Pass `lifetime=AgentLifetime.BACKGROUND` to let a child continue after its parent finishes.
Background children do not hold the parent's cleanup open. The application must retain their coordinator.
`ChildRunWait` can observe a background child without changing its lifetime.
Stopping that parent stops the wait; `interrupt_agent` stops the child.

`invocation.agents.discover_agents()` lists the visible agent tree, including the root and the caller, with each agent's parent.
An agent can message any other agent in that tree. Results still go only to the spawner, whichever agent started the run.
`invocation.agents.send_message(agent_id, message=..., max_steps=...)` stores an instruction through `RunOwnership.submit_message`.
The application delivers it: a running agent receives it before its next model step, and an idle agent starts a fresh run with the supplied step limit.
`send_message(..., delivery=MessageDelivery.QUEUE)` requests a later run. Normal completion and the step limit drain the queue; Stop and errors pause it.
An explicit send can start fresh work after a pause.
Messages to the root wait in its inbox until a root run reads them at a model step; they never start a root run.
A message run continues the recipient's latest run on the selected branch. When the sender's turn is older than that run, the new run belongs to the newer turn.
Chat prefixes a message with its sender's path unless the sender spawned the recipient.
`invocation.agents.interrupt_agent(agent_id)` cancels the agent's current run, including its in-flight tool calls and foreground children.
Agents it started in the background keep running.
Any agent except the caller and the root can be interrupted.
The interrupted run reports no result: `RunOwnership.withdraw_result` drops it before the cancellation, so it wakes no agent.
A spawner waiting on that run stops waiting. Conversations remain, and queued messages stay paused until an explicit send.
Messaging requires run ownership. Pending input is distinct from accepted conversation history.

Background results arrive automatically before the spawner's next model step.
`RunOwnership.receive_inputs` reads sent messages and the finished results of children the agent spawned;
the application formats each result as a message. `RunOwnership.accept_inputs` marks them read when a step accepts them.
Chat starts a follow-up response when an idle parent has unread child results.
`AgentCoordinator.start_message_run` starts an agent's next run, from a message or its results, through the agent's spawner;
it returns None while the previous run drains.
`RunOwnership.delegated_runs` lists the children whose results a subagent has not accepted, with their statuses.
A subagent waits for those results before finishing, or before its last step, and suspends while they are pending;
this releases its execution thread until it can incorporate the results.
The root can finish its response while background children continue.

Chat's root can also end its turn with its wait tool (`wait_agent`, or `wait_agents` in the Claude tool shape) and get one follow-up for those children. A root that ends its turn without it answers each result as its agent finishes. Each result names the agents that still run.
`.agents/feature-map/components/chat-persistence.md` describes the wait rule.
Foreground tools retain their `ChildRunWait` result path.

Application integration uses `Run.add_idle_callback` and `Run.wait_for_idle` to observe when local work has drained.
A suspended run can be idle without being complete.
A terminal run permits agent reuse only after its owned work drains and ownership is released.
Coordinator shutdown waits for these workers too, including those from earlier runs.

Subscribe to a run for progress. Foreground child events also reach its ancestors; background runs require their own subscription.
`completion(run_id)` returns a future for terminal handling and preserves storage failures.
`run(run_id)` retains the logical control handle after execution ends.
These interfaces work even when the spawning parent no longer observes the child.

Reuse a coordinator to retain children across root runs. Create a fresh `view` when parent resources or branch bindings change.
Each view uses an `AgentDirectory` to authorize lookups and restore saved agents while sharing local execution ownership.
`RunOwnership` owns the inbox: received inputs, unread results, withdrawn results and submitted messages.
Views authorize each archived run against their selected history, including runs already cached by another view.
The application can grant a new view access to live background runs with `visible_run_ids`.
A view without a new directory retains its source view’s access scope.
A different branch must supply its own directory before starting further work on a saved child.
The view reconstructs inactive children with current bindings and checks branch visibility before exposing their results.
It cannot replace a running or suspended child with another owner.

Call `Run.handoff` after suspension to release local execution. Resume the saved state with a new `Agent`.
Resumption creates a new `Run` object with the same ID, accepted input, and remaining step budget.
Parent dependencies use run IDs and completion records.
A coordinator rejects competing local owners, including while ownership release is in progress.
The application uses an atomic storage claim to exclude other API pods.
A new coordinator can load terminal child states through `read_run`.
A parent transfers while each pending foreground child executes elsewhere, for example after the child handed off; the application decides whether that child is durable.
A foreground child that still executes locally blocks transfer. Rejected transfers leave the local owner intact.
A released parent stops observing the runs it waited for, unless another local run waits for them.

`close()` cancels all owned runs and waits for execution and terminal handling.
A timeout leaves unfinished work owned. The coordinator is process-local; storage and cross-pod control belong to the application.

Chat creates coordination per response. Its directory rebuilds saved children from their feature configuration,
current authorized tools, and selected conversation history. It does not require a resident parent agent.

## Watching a run

Pass `on_event=listener` to `Agent.start()` to receive events from the start.
Later subscriptions receive future events. Each subscription returns an idempotent unsubscribe function.
Events describe run boundaries, steps, model output, and tool activity.
Execution and parent IDs connect child events to the root stream; readable labels belong to coordination metadata.

Unsubscription excludes future dispatches. A callback already selected for dispatch may still run.
Closing delivery stops new events and releases listeners after accepted events drain.
Observers must not wait for their own run to become idle.

Delivery is best-effort. Chat shares one dispatcher across a turn. Each event enters its queue once.
Foreground child events reach both child and ancestor listeners. Background runs have separate delivery.
Each run tracks its accepted events until delivery finishes. Listener failures affect that subscription channel, not execution or storage.
Published events are immutable. Every listener gets the published object, with no copy.
A producer must not change an event or its payload after it publishes it: a tool sends a new `ToolProgress` value for each update.
Events can hold the run's recorded objects, such as the message of `message_end` and the tool call of tool events.
Listeners only read events and must not change them.

The event queue is unbounded. Slow listeners or replay writes can increase retained memory.
Pending-event tracking includes queued events, active delivery, and buffered output awaiting its flush.

A slow listener does not block execution. Closing is nonblocking; idle tracking includes the remaining event delivery.
If a listener or its buffered-output flush fails, the runtime sets the affected run's
`delivery_failed` flag; the recorded state stays correct, and the consumer rebuilds its view
from the snapshot. Already queued callbacks may still drain.

## Chat stream

Model events describe one LLM request. Agent events add tool execution and run boundaries.
`ResponsePresenter` translates these events into chat browser packets.
It formats citations and assigns sections, tool tabs, and child sections through `Placement`.
The SDK does not use browser packets or layout coordinates.

Text and reasoning use start, delta, and end packets.
Tools use packets for their content: search queries and documents, Python output, images, or custom results.
`placement.model_index` selects the model panel. A root `stop` packet closes the response.
`chat_heartbeat` keeps the connection active during quiet work.

Tools return structured progress and results. Chat converts those values into browser packets.
`MessageRenderer` and `ToolRenderer` format both live output and saved response steps.
They exclude private tool state and provider-only fields, such as reasoning signatures.
Partial tool updates are transient. Saved history contains accepted tool results.

## Saving and restoring

A `RunState` is available at any moment — mid-run, after failure, after cancellation.
`run.snapshot()` returns an isolated record for that execution.
It holds the run's input messages and recorded steps, including partial output.
Each `StepRecord` contains received `input_messages`, an assistant `message`, its `generation_status`, and tool executions keyed by tool-call ID.
Each `ToolExecutionRecord` contains a status and an optional result. An unfinished tool can have no result.
A call without an execution entry has not started.
`ExecutionStatus` describes a generation or tool: running, complete, cancelled, or error.
`RunStatus` also describes run-level outcomes such as suspension and the step limit.

`RunState.messages` derives a flat view: each step's received inputs, assistant message, then available results in tool-call order.
Changing this list does not add or remove recorded messages. Its message objects belong to the state.
Use `run.snapshot()` to inspect an isolated copy while execution continues.
`AgentStep` supplies the current index and limit to callbacks; `StepRecord` stores what happened during that step.

Message content and execution status change under the run lock. Events hold recorded objects: listeners must not change them.
Child records are collected when the parent finishes; a parent snapshot is not a live view of every child.
Chat saves the same step structure in a detached `ResponseRecord`.
It removes transient metadata and stores search documents through database relations.
Saved rendering reads the recorded steps. Model-context loading excludes unfinished tool calls without changing saved output.

Archived child restoration rebuilds a conversation from messages, a compaction checkpoint, and the previous run identity.
Resuming a suspended execution instead requires its saved execution position and feature state.
`RunState.progress` retains the step budget, pending calls, completed callbacks, accepted input, generation options, and selected tool declarations.
A compaction checkpoint still describes summarized history; it does not replace execution progress.

### Suspend and accept input

`run.suspend()` requests suspension at a supported boundary.
The runtime finishes in-flight tools and callbacks before releasing its workers.
It can suspend during the tool phase with unanswered calls, or before the next step after its feature hooks finish.
Snapshots taken during provider I/O or arbitrary callbacks support inspection only.

The tool phase suspends only when no call of the step runs and no `run_work.track_operation` work runs (see `run_work` in [Tools](#tools)).
An answer, Stop, or the end of a call or held work wakes the wait.
A code cell's lifetime bounds its program; a tool call that the program left running does not hold the phase.
`OPERATION_TIMEOUT_SECONDS` bounds the wait as a backstop. The runtime does not stop work to suspend.
An answer that arrives first is applied in the same execution, without a suspension.
Foreground children are separate runs: suspension does not stop them, and the application keeps a suspended
parent resident while its children execute locally.

`before_tool_call` or `ToolApprovals` can return `PendingToolInput(mode=InputMode.EXECUTE)` to gate an action.
A question tool returns `PendingToolInput(mode=InputMode.RESULT)` to request its result from the caller.
Each request has a unique `request_id` within its run.
Submit a matching `HumanToolAnswer` through `run.submit()`, or pass saved answers to `Agent.resume(snapshot, answers=...)`; answers can arrive while sibling tools are still running.
A request takes answers once the run saves it, a direct call's request or one in a `NestedInputWait`, or while a tool holds it open.
A `standing` approval also approves later calls of the same action; the application that answers applies it to those calls.
Approval executes the exact pending call. A result answer completes the question without repeating its tool code.
The run publishes `input_ended` with the call and its answer when it applies the answer.
Repeated identical answers do not repeat actions; conflicting answers fail. An answer that only makes the recorded approval `standing` replaces it; one that only drops `standing` repeats it.

`run.wait_until_settled(timeout=...)` waits for suspension or terminal output.
`run.result()` remains terminal-only, so use the settled wait when the run can request input.
`run.resume()` continues a resident suspended run. Accepted input also wakes execution when work can proceed.

### Infrastructure: capture and restore execution

Tool authors do not manage checkpoints. Onyx binds response ownership through `ChatRunStore.bind()`.
The following operations support storage integrations and runtime tests.

Use `run.capture()` to copy the active run and its preceding `AgentState` together.
`ExecutionCheckpoint` names these values `run_state` and `agent_state`.
`agent.state` includes active output, so using it as the resume prefix would duplicate that output.
Only a suspended snapshot can resume. Wait for its workers to become idle before transferring execution ownership.

Chat stores accepted output as shared messages. `chat/checkpoint.py` serializes the extra data needed to resume:
step progress, application state, message metadata, and cache flags.
`serialize_checkpoint()` builds this data. `deserialize_checkpoint()` validates it against the selected history and reconstructs `ExecutionCheckpoint`.
The module registers message metadata and tool details with stable type tags. Unknown tags are rejected.
Feature state is a JSON object. Chat's feature discriminator selects the schema used to validate it.
`chat/restoration.py` constructs agents and persists the file resources needed for resumption.

`ChatRunStore.handoff()` saves this data in `ChatResponseCheckpoint.state` (JSONB) before releasing ownership.
`ChatRunStore.resume()` loads it, rebuilds the feature, and resumes the saved run.

`Run.handoff()` releases suspended execution. Discard the original Agent and Run afterward.
`run.result()` raises `RunReleased` after release; input must target a resumed execution.
The storage adapter uses `save` and `expected_revision` to save matching state before ownership is released.
If saving fails, the local execution remains owned and can accept input or retry the save.
A feature with private state saves it with `RunHooks.capture_state`, after the `on_suspend` amendments.
`capture_state()` returns a Pydantic model. Its nested values may borrow feature state until the runtime immediately serializes it.
`Agent.resume` calls the feature's `restore_state()` before the run starts. It borrows that JSON data as a read-only mapping, including its nested values.
Validate it with the feature's model before retaining or changing the data.
The fields survive a direct `ExecutionCheckpoint` JSON round trip without a feature-type registry in the SDK.

`spawn_agent(restoration_config=...)` accepts application-owned settings for rebuilding a saved child
for another run. Chat stores its child-kind marker; the SDK passes these settings to the application.
Handoff releases the ownership adapter's reservation after saving suspended state.
The SDK invokes release once; applications implement the storage operation.
If release fails, handoff, local waiters, and pending parent dependencies report the cleanup error.
A new execution owner can register the same run ID once ownership is released.

Pass executable tools to `Agent(tools=...)`; the runtime restores the saved step's declarations and execution permissions against them.
A saved call runs only when the agent still has its tool with the same `parameters` schema; descriptions, other tools, their order and phases can differ.
An approved call whose tool is gone or changed gets `UNAVAILABLE_CALL_MESSAGE` instead, and later steps use the current tools.
A call that already started, then waited for nested input or child runs or lost its owner, and whose tool is gone gets `STOPPED_CALL_MESSAGE`: it may have had effects.
`Agent.resume(..., deadline_at=...)` replaces the saved deadline.
Onyx tools receive application context when invoked. Chat derives it from feature state,
which changes after the tool phase.
Rebuild the feature agent and its live resources with `restored.agent_state` and the saved `agent_id`.
Call `Agent.resume(restored.run_state)` on that new agent.
Resumption restores feature state and tools without repeating completed generation, tool actions, or feature hooks.
The application must prevent the old owner and restored owner from executing concurrently.

Bindings identify the tenant, selected branch, and context version; comparing them does not authorize access.
The application validates the selected history and supplies authorized clients and resources.

The shared Onyx factory reconstructs feature configuration from these saved values:

| Feature | State needed beyond plain message text |
| --- | --- |
| Chat | Citation/artifact data, staged files, search-tool state, and current-run flags. |

Keep callbacks, credentials, and clients out of feature payload schemas. Application code reconstructs live resources.

### Chat archive

Chat saves messages at execution boundaries and adds display data when the response finishes.
Tool-call row identities remain stable, including links from child responses.
A safely paused response also needs supplemental execution progress in `ChatResponseCheckpoint`.
Its `ownership_version` guards checkpoint ownership and changes on publish or claim.
The runtime revision in the saved payload separately tracks execution changes.

If child cancellation cannot settle within its bound, the parent records an execution failure
and retains captured partial child content. Thread cleanup continues under the existing idle boundary.

Chat stores root and child conversations in `chat_session`. A child has its own history
and references the parent response that created it. The root controls access, sharing, and retention.
The runtime agent ID identifies this session.

An assistant `chat_message` owns one complete or partial response, its outcome, and feedback.
Its question parent owns the input: a `USER` message, or a hidden `AGENT_RESULTS` message with no text.
An `AGENT_RESULTS` question starts an automatic follow-up; that response's first step receives the results.
`chat_response_item` stores each assistant model generation in step order.
These items retain message identity, content, generation status, and provider metadata, including empty messages.
Each item's `inputs` column keeps the messages its generation accepted, with their identity and source.
An input accepted between steps belongs to the step that read it. It is stored in that step's
`chat_response_item.inputs` and does not become a `chat_message` row; the surrounding assistant
response is the only `chat_message`. History, replay, rendering, and exports must show the input at
the step where the model read it, and acceptance happens exactly once, in that step's transaction.
`.agents/feature-map/components/chat-persistence.md` gives the routing rule for each input.
Agent messages follow the same two paths. Child results go into the recipient's `inputs`. An
automatic follow-up starts under a hidden `AGENT_RESULTS` `chat_message` instead of a USER one.

`chat_input` is the inbox of pending messages and unread child results. Consuming a row deletes it.
A step deletes its rows in the transaction that saves the step, so each message is accepted once.
Starting a new run moves its instruction into the question tree in one transaction.
A child's result row exists from the reservation of its response and becomes readable when that response finishes.
The row names the root response of the spawning invocation. A result is visible only on branches that contain that root.
`tool_call` stores the result payload, execution status, and a queryable copy of the call arguments.
Argument parsing details remain in the saved assistant message; tool rows do not store another copy.

The runtime selects final-answer content when its completion decision finishes execution.
The application derives formatted answer text for existing clients from the selected assistant message.
Chat rendering settings belong to assistant rows and do not affect model input.

Every child question, including a follow-up, references its parent tool invocation and the child response it continues.
Restoring a child follows the selected root branch. Separate root branches can continue the
same child without combining their histories. Predecessor links must form one chain within
the selected branch; restoration selects its final response. Stored child instructions support text.
An active child is one shared execution: sending to it changes that run for every branch that can see it.
Root attachments use the existing user-message file associations.

## Compaction

Features never manage the context window; the runtime compacts on its own.
The working budget is `max_input_tokens × (1 - GEN_AI_INPUT_TOKEN_SAFETY_MARGIN)`.
Compaction triggers when a request reaches 85% of that budget. The runtime summarizes the oldest completed history into a
`CompactionCheckpoint` and keeps a recent tail of roughly 20% of the budget. Recorded
messages never change — a checkpoint only changes what the model sees: the retained system
messages, the summary, the latest user message, and the tail.

The summary request is the cacheable prefix of the step's request with one instruction message appended.
It keeps the system prompt, tools, tool choice, reasoning settings and output limit,
so the provider reads the prefix that earlier steps cached.
The uncached tail, such as request-only context, file notices and reminders, stays out of the summary.
The model summarizes the conversation messages in that prefix, including the previous summary, so the summary can repeat part of the kept tail.
The instruction states the summary target, `ContextBudget.summary` tokens.
The runtime summarizes the history in transcript batches instead when one of these applies:

- The cacheable prefix does not hold every summarized message.
- The step request cannot hold the instruction and the summary output within the input limit.
- The step has a required or named tool choice, or a response format.
- The runtime retries after the provider rejected the request for size.
- The model uses Anthropic budget thinking, such as Claude Haiku 4.5, and the step request has an assistant message with thinking blocks between its last user message and its last message.
  The appended instruction makes the provider drop that thinking, so the cache misses from there.
  A step request that ends with a user message, such as a chat reminder, already drops it, so its cache still applies.
  A final answer that ends the request was never sent, so dropping its thinking changes no cached bytes.
- The request raises an error, or the reply has tool calls, no text, or an error, aborted or length stop reason.
- The reply is longer than 1.5 times the summary target, or the summary does not make the context smaller.

When the runtime sets a new checkpoint (a summary or a cut), it publishes `ContextCompactedEvent`.
Chat streams it as a `context_compaction` packet for the top-level response.

### Long-context price tiers

Some models bill the whole request at higher rates when its prompt is above a size, such as 5x above 100K tokens for Claude Haiku 5.5 or 2x input and 1.5x output above 272K for GPT-6.
The catalog gives these tiers (`llm/cost.py:context_tier_below`).
By default a chat compacts to stay below its default tier when it can: the smallest tier at or above 100K tokens (`default_context_tier`).
Its trigger is 85% of that tier and its recent tail is 20% of it, both in provider tokens.
The runtime converts them with the provider's prompt tokens per counted token on the last request to the same model, from its usage and the counted size that `SentRequest.counted_tokens` keeps (`_history_token_scale`).
In this mode a run compacts only when the estimated request after the summary fits below the tier.
Otherwise the request goes out unchanged at the tier rates, because a summary would cost a request and the next step would try again.
A chat with Long Context on (`chat_session.long_context`, set in the model picker) uses the full input limit.
Its trigger is 85% of the limit, and above a tier the recent tail is 20% of the tier size, so a compacted request costs the lower rates.
Chat also uses the tiers when it compacts an idle chat before its prompt cache expires (`onyx/chat/COMPRESSION.md`).

A caller that compacts only to save cache writes passes `batch_fallback=False`; it then gets `ContextLimitError` instead of transcript batches.
Chat compaction before the prompt cache expires does this (`onyx/chat/COMPRESSION.md`).

All summary requests of one compaction share a time budget: the smaller of the caller's total timeout and 180 seconds.
If this budget expires, context fitting sends the request unchanged when it still fits the input limit.
Otherwise it uses its truncation fallback.

Trailing user messages stay together until an assistant response follows them.
This protects attachment text, request context, and the question during summarization and fallback truncation.
If that unread input cannot fit, the run fails with a context-limit error.

Each checkpoint identifies the last covered message with `covered_through_message_id`.
The SDK assigns IDs to messages that lack them. Applications must preserve IDs when reloading history.
Chat assigns stable IDs when loading messages, including file context and tool results.
History loading selects summaries from the chosen branch; the runtime discards a checkpoint
if its cutoff message is absent. Changes to message content do not invalidate the summary.
A summary records what the agent knew when it was created. It does not refresh when a
previously pending file becomes available; rereading requires an available file-access tool.

Applications can attach `CompactionMetadata` to a message to provide replacement `compaction_text` for batch summaries.
The summary request that extends the step's cacheable prefix sees the content as the model does.
Generation and recorded history keep the original content. Chat uses this for attachment names and IDs instead of full file text.
Set `allow_compaction_cutoff=False` for messages that disappear when history is reloaded.
Compaction can include them in a summary, but selects another message as its cutoff.

For chats that retain content, Chat stores new summaries as SUMMARY message rows.
The existing `last_summarized_message_id` column stores the cutoff as a string. Reusing a summary creates no new row.
Emergency truncation retains a cutoff in run state so suspended execution can resume.
Chat saves that cutoff as an empty SUMMARY row for content-retaining sessions.
Content-free temporary sessions keep the root cutoff in their temporary context.
Later turns reuse the selected cutoff instead of restoring discarded history.

If a provider still rejects a request for size,
the runtime compacts and retries the generation once, provided no partial output has
streamed. Instructions that cannot fit after compaction fail the run. Public waits raise `RunFailed` with safe failure data.

## Application integration

The SDK owns synchronous execution, typed events, safe suspension, and resumption.
Tools return a result or a pending request. They do not manage checkpoint storage or ownership.
Chat applies the MCP action policy through `Tool.approval_tool` and `ChatRunStore.request_approval` (`onyx/chat/tool_approvals.py`). The root chat agent's question tool returns a `RESULT` request that parks the run the same way (`onyx/chat/tool_questions.py`).
The SDK accepts new user messages between model steps through `RunOwnership.receive_inputs`; the feature decides how each step uses them.

A chat request follows this path:

1. The API checks the request and selects streaming or complete output.
2. `prepare_chat_turn` loads authorized history, selects models, and creates response records.
3. `ChatTurnExecution` starts a response worker for each selected model.
4. Each worker builds the agent of a `ChatFeature` and calls `start(background=False)`.
5. `Run` advances model and tool steps. The model step calls `LLM.stream`.
6. The LLM adapter calls the configured provider and returns typed generation updates.

`ChatTurnExecution` owns one user request, which can produce several model responses.
Its control loop checks Stop, response outcomes, worker cleanup, and delivery completion.
A suspended run can release its response worker without finishing the response.
`Agent` supplies configuration and history. `Run` owns each execution's state and controls.
The response worker executes the run directly; these objects do not each create a thread.

`ChatFeature` is a feature. Its `agent()` method builds the `Agent` that runs the feature with its model;
callers use the agent's `start()`, `resume()`, and `state`.
`application_tools` contains a feature's application tool objects; the agent's `tools` contains the bound SDK tools of a run that starts now.
`chat/prompt_utils.py` builds instructions and assembles history, reminders, and file context.
Its `build_chat_prompt` function selects chat instructions and reminders before assembly.
`chat/prompt_formatting.py` resolves attachments, reminder tags, and cache markers for model input.
Chat persistence receives the tool IDs and citation metadata needed to save their output.

Chat keeps accepted output in `ChatMessage`, `ChatResponseItem`, and `ToolCall`.
The assistant `ChatMessage.id` identifies its SDK run throughout execution, storage, and resumption.
Chat reserves child question and response rows before constructing their runs.
A reserved child response is running, and its execution lease is taken before the reservation commits,
so another reservation for that agent sees it and repair sees its owner.
The ownership implementation supplies that identity; the SDK treats it as an opaque string.
Ownership tokens and checkpoint versions distinguish execution owners across API pods.
`ResponseRecord` retains the run identity and ancestry from `RunState`.
Database operations use the integer assistant-message ID; execution records use its string form.
Chat uses one execution worker per active agent, one turn control worker, and one event-delivery worker.
The execution worker consumes model streams directly.
Cancellation takes effect when a blocked provider read returns or times out; the run retains ownership until then.
Total generation deadlines are checked between events. They do not interrupt a blocked synchronous read.
Stop puts the input in “Stopping…” until execution, foreground child work, tools, and saves finish.
Messages sent while a turn runs wait in the inbox; a queued message starts a later turn when the session is idle.
Chat agent tools start background children. The root response can finish while they run;
the turn's control worker keeps their leases until they release. Only callers that deliver follow-up responses,
for a client that shows them (`SendMessageRequest.accepts_follow_ups`, set by the web chat), offer agent tools,
and only in single-model turns: results follow one answer. Each step reads at most `MAX_AGENT_COMPLETIONS_PER_STEP` finished results;
a run whose read hit that bound, or a root follow-up that answers results, keeps stepping until it has read the rest, then answers. Other results start the recipient's next run. Loaded agents are evicted least recently used first; only idle ones leave memory.
The event worker also writes replay batches to the configured cache. Slow cache writes delay later events, but control polling remains independent.
The execution worker saves terminal output. Suspension releases the worker; new input can start another worker to resume execution.
One control worker per chat turn renews ownership, reads Stop, and refreshes the processing marker in sequence.
Root and child runs share this worker. Ownership cache calls use short timeouts and execute directly on it.
Slow cache calls delay cancellation and expiry checks until they return. PostgreSQL connection acquisition is outside the statement timeout.
Transient renewal failures retry within the last confirmed lease. Owner mismatch cancels immediately.
Control polling checks the five-second margin before the 60-second lease expires, including after cache calls return.
An expired lease cancels the run even if a late renewal reports success.
Renewal timing starts before the cache request, so response latency does not extend local ownership.
Stream-status refresh failures log and retry. Active session admission expires after 60 seconds without renewal.
Preparation renews its 120-second lease between stages. If one stage exceeds the lease, preparation fails at its next ownership check.
Ownership is checked before accepting the user message, reserving responses, and publishing the stream.
A process crash can block a new send until the last lease expires.
Chat releases session admission after workers and saves finish, before delivery finishes, so a client that sees the stream end can send at once. Save-timeout warnings do not release admission.
Admission is claimed before loading history. Another tab or pod cannot start a turn while that claim remains active.
The browser checks session readiness after stream errors and reloads; stream closure alone does not confirm completion.
Execution leases remain separate and retain ownership until work drains or is explicitly transferred.

`AgentCoordinator` keeps each run's execution handle, coordination, completion, and remote observer in one internal record.
Handoff releases the local execution while retaining completion tracking. Branch permissions remain separate from that record.

Its application interfaces provide access to saved data and execution ownership:

| Interface | Responsibility |
| --- | --- |
| `AgentDirectory` | List the branch's agent tree, authorize direct-child lookup, restore saved agents, and read or cancel runs. |
| `RunStore` | Save terminal output before dependent runs receive completion. |
| `RunOwnership` | Reserve execution before starting work and release it after workers drain. It owns the inbox: stored messages, step inputs and their acceptance, unread child results, pending delegations, and the withdrawn results of interrupted runs. |

Chat supplies `ChatRunStore` for both saving and ownership when durable checkpoints are enabled.
Without checkpoints, `ChatResponsePersistence` supplies saving alone. Saved output can be available before worker cleanup finishes.

Within the SDK, `RunCoordination` tracks one parent's foreground children, consumed child failures, and cancellation links.
Tools access child controls through their invocation. They do not construct this internal object.

`ChatRunStore` uses the tenant-scoped cache for live ownership and Stop delivery.
It allocates child responses before execution so another API pod can discover their history.
Database sessions and cache locks cover short state updates, never model or tool execution.

### Explicit checkpoint transfer

Bind authorized history lookup and the feature factory with
`ChatRunStore.bind(coordinator, directory=..., build_agent=...)`.
Application control calls `poll_control()` while `has_owned_work` is true, including during reconstruction.
Each poll scans the inbox after a notification and while children run on the branch.
`read_chat_inbox` reads the work: the next root turn, idle children's queued messages, and their result follow-ups.
A store starts inbox work only while its response is on the selected branch, so it starts that work from each agent's newest run.
It resumes the parked agent runs of its own branch whether or not that branch is selected.
A dispatch failure never stops the turn. Transient errors retry at a later poll. Work that cannot start becomes a failed run; if even that fails, the work is dropped.
When child work or a parked agent run can start but no running child keeps a store scanning, `dispatch_pending_chat_messages` starts an agent host.
The host prepares the configuration of the selected response, or of a parked run's root response, without a root run, starts the work, and holds the leases until the runs release.
It runs on the saved model of the first parked agent that it resumes. When it cannot start for any reason other than a transient error, a conflict or a rate limit, it ends the agents that it would resume; after a rate limit they stay parked for a later dispatch.
Any API pod can start it; chat admission keeps hosts and turns from starting the same work.
Every turn and agent host hands its admission to the resume of a parked root response that can continue, so the chat shows processing until that resume publishes its stream.
A resume that fails to start for a moment retries after a backoff.
`handoff()` requires a suspended, idle run and saves a `ChatResponseCheckpoint` beside its response history.
Its foreground children must have ended or parked before transfer.
Any run whose waits are all on people parks in one park pass of `poll_control`, the root included; the root reports its park to its turn through the store's `on_root_parked` callback.
A park that the run's change (`RunNotTransferable`) or a storage error stops keeps the run, and a later poll tries again.
The checkpoint row also names the foreground child runs that the run waits for and the program dumps that it owns.
An agent run's checkpoint binds to its agent's saved runs before it, so any pod rebuilds the same history.
The checkpoint contains execution progress and callback payloads omitted from normal conversation history.
It contains no repeated response text, full model requests, history prefix, or nested child transcripts.
The original step budget and applied-callback boundary survive transfer.
Before handoff, the adapter verifies that saved history can reconstruct the captured input and output.
Unsupported input representations fail while the original run still owns execution.

`resume(run_id, context=...)` requires authorized history reconstructed by the application; an agent run's comes from its agent's saved runs.
A run is parked while its response is `SUSPENDED` with a checkpoint row.
Dispatch resumes a parked run, on any branch, once its waits end, the leaf first: a root response in a turn, an agent run in the store of its branch or an agent host.
The adapter validates its history digest and compaction boundary, then restores the snapshot from saved messages and operation outcomes.
Only one process can claim a checkpoint. Conditional revision checks reject stale writers.
Reconstruction failure before execution releases the claim. Chat then ends the response as failed (`fail_suspended_response`), so no retry repeats the failure.
Completion removes the checkpoint while preserving chat history.

Live inspection snapshots are not transferable checkpoints. An in-flight tool must finish before ownership transfers.
The application must supply matching input history and supported feature reconstruction; snapshotting a Python client is not supported.

### Delivery and failure boundaries

There is no durable generic control ledger. Human messages sent to a running response are stored in `chat_input`, as described above.
Tool approval decisions are saved in `approval_request`, and answers to questions in `question_request`, before their API returns, which then dispatches.
A run that waits for them has handed off, so the resumed run reads the saved decisions and answers; requests have no deadline.
When a run ends, the run store closes its open requests as it releases the run; a program's call that stops waiting while its run goes on ends its request through `withdraw_input`.
The user's Stop first saves the user's rejection of the requests that the root run and its foreground descendants wait on, and the cancellation of the root's questions, then gives each of those runs its answers through `Run.submit` and cancels it, under the run's execution lock, so the requests end rejected, as with Reject, and each question call has a result.
The existing chat Stop route keeps its cache signal; child Stop requests also use tenant-scoped cache state.
An expired owner is reported as interrupted when its response is inspected. Uncertain external work is never automatically replayed.

Released runs have no local execution owner. Stop requests use the application’s run-ID route.
Closing the old coordinator does not cancel execution claimed by another pod.
Incognito runs have no child agents. `USAGE_ONLY` incognito runs keep only local ownership, have no directory, and write no durable execution checkpoints or child conversations to PostgreSQL. `FULL_HISTORY` incognito runs keep content, so `ChatRunStore` gives them run ownership and the agent directory.

Checkpoint file data uses existing file-store references. Generated files are stored under the chat session before transfer.
A parked program's dump gets a unique ID, and the checkpoint row owns it: ending or replacing the checkpoint, a failed transfer, and soft deleting the chat delete it.
Hard deleting the chat removes those files. Tool execution loads file contents when needed.
