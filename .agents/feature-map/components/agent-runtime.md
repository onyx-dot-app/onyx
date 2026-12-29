# Shared Agent Runtime

> A Python engine that runs chat agents
> through model steps and parallel tools, with child agents, cancellation,
> compaction and suspension. This document is the one record of which chat
> adapters implement its interfaces, and which runtime features no product path
> reaches.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE

---

## Callers

**Interface.** A caller creates an `Agent` with an `LLM` and a
`GenerationContext` that names an `LLMFlow`, starts a `Run`, and reads typed
events and a `RunResult`. Tools receive a `ToolInvocation` and can start child
agents through it. The application supplies storage and ownership through the
`RunStore`, `RunOwnership` and `AgentDirectory` interfaces.
`backend/onyx/agents/README.md` is the full contract: run lifecycle, events,
child agents, compaction, saving and restoring, and the chat integration. This
document does not repeat it.

**Who calls it.**
- [[core-chat-loop]]: `chat/execution.py:create_chat_agent` builds a
  `ChatFeature` for each new response and, with
  its `agent()`, the `Agent` that runs it. The response thread starts that
  agent with `background=False` ([[#context-captured-at-start]]).
- **Foreground children.** A tool can start a child through
  `ToolInvocation.agents.spawn_agent`, return a `ChildRunWait` and set
  `result_from_children` instead of blocking. The parent run then suspends
  until the child ends. `AskMentionedAgentTool` does this for each agent that
  a question names with `@` ([[#wire-module]]).
- **Independent children.** Chat agents and their children expose controls from
  `tools/tool_implementations/subagents/subagent_tools.py` to spawn, list, message, and interrupt children. Incognito chats have no child agents: they omit these controls. Children survive
  the root response. A subagent must incorporate the results of children it spawns before
  completing; `RunOwnership.delegated_runs` lists the unread ones. `WAIT_CHILDREN` releases its execution thread while results are pending and reserves
  the last model step for synthesis. Dependencies belong to the current run, not the
  agent's entire history. Failure and cancellation remain terminal outcomes.
- **Typed children.** A chat's spawn tool can name an agent definition
  (`skills/models.py:AgentDefinition`), which a built-in ships as
  `agents/<name>.md` ([[skills]]). The turn's definitions are
  `ChatTurnSetup.agent_definitions`. The spawn call names one by its address
  (`agent_type`, or `subagent_type` in the Claude shape), and the tool lists
  them only in a chat that has some. The child's `ChatFeature` gets the
  definition: it keeps only the tools the definition offers, also among the
  agent and skill tools, takes the definition's body as its role prompt, and
  binds `RunHooks.step_limit` from `maxTurns`, which lowers `max_steps` when
  each run of the child starts. The limit acts as `max_steps` does: a run can
  take the one extra answer step, and a resumed run keeps the limit it
  started with. As in the Claude Code subagent format, a definition bounds
  only its own agent: a child of a typed agent is built from the chat's
  tools, with its own definition when the spawn call names a type. A
  definition keeps its agent from starting agents by leaving the spawn tool
  out of `tools`. The
  address is saved in the child's `chat_session.agent_type` column, not in
  `restoration_config`: `ChatConfiguration.agent_type` only carries it to the
  row and is never serialized, so a release from before the column still
  reads the chat and treats the child as untyped. A
  suspended run saves the address in its `ChatFeatureState`. Both restore
  paths rebuild the agent from the definition that the code ships now
  (`skills/built_in.py:built_in_agent_definition`).
- **Delegated agents.** An Onyx root turn outside a project also offers, as
  type `agent:<persona id>`, the agents that turn on `allow_delegation` and
  that are active for the user (`chat/delegation.py`,
  `db/persona_access.py:get_active_persona_ids_for_user`). A reminder lists
  them, with each name and description capped and framed as data. The list
  fits `DELEGATED_AGENTS_TOKEN_BUDGET`; a last line counts the agents left
  out. Only the root gets the
  `delegate` builder (`chat/execution.py:_delegate_builder`). It checks the
  agent again on each start, restore and inbox start, and builds the child's
  turn setup, model and tools from that agent, on the root's sandbox turn.
  The child's `ChatConnections` (`agent_id`) load an integration that the
  user connects during the task by that agent's links and access, on start
  and on restore. The child's connector directory (`ConnectorTurn.agent_id`)
  also uses that agent's links, and its connect cards save the agent in
  `ConnectTarget.agent_id`. A Connect answer to such a card checks that the
  user can still use the agent and that the agent links the integration;
  the chat's tool options do not apply.
  The builder adds the agent's files to that turn
  (`SandboxTurn.add_vm_chat_files`, in attachments/agents/<persona id>/), and
  the child's session file list names them. The copy of the first turn
  after the agent's run finished (not running, not suspended) deletes them.
  The run store gates the child's tools too. The agent's own children use
  its resources: `db/chat_subagents.py:delegated_owners` finds the owner of
  a restored agent. A failed check raises `DelegatedAgentUnavailableError`,
  whose message ends the queued or resumed run, so Onyx receives it as the
  child's result.
  Later turns use the branch-scoped directory and run store to access children. Before a model
  call the runtime reads submitted messages and finished child results through
  `RunOwnership.receive_inputs`; chat reads both with one query and formats results with
  `chat/run_store.py:agent_result_message`. `RunOwnership.accept_inputs` marks them read. Results reach only the
  spawner; any agent in the visible tree can message another, and messages to the root never
  start a root run. Chat can remap citations through `PreparedStep.input_messages`.
  Each input message between steps must carry `InputMessageMetadata` or be input
  context (`agents/compaction.py:is_input_context`), such as the `<skill>`
  message after a send that picked a skill (`chat/models.py:accepted_input_messages`);
  the runtime rejects other messages. Accepted inputs retain their identity and source in saved history.
  `MessageStartEvent.input_messages` contains the inputs durably accepted by
  that step; it excludes instructions still queued or withdrawn before acceptance.
  `send_message` stores the instruction through `RunOwnership.submit_message`; it targets the next step or starts
  an idle child with fresh limits. Messaging requires run ownership.
  `send_message(delivery="queue")` waits for normal completion or the step limit; Stop and failure
  pause queued work. `interrupt_agent` cancels one agent's active run, including its in-flight
  tool calls and foreground children; agents it started in the background keep running. The run
  reports no result (`RunOwnership.withdraw_result`), and its conversation remains. The caller
  and the root cannot be interrupted. `list_agents` shows unfinished agents and agents of the
  current user turn, and marks the caller; `include_finished` lists the whole branch tree.
  Chat starts a follow-up response when an idle parent has unread child results; a root
  wait call (`wait_agent`, or `wait_agents` in the Claude tool shape) batches them ([[chat-persistence]], `db/chat_inputs.py:wakes_for_results`).
  Queued messages and follow-ups start through one entry,
  `AgentCoordinator.start_message_run`, which restores the agent through its
  spawner whoever sent the work.
- [[tools-framework]]: `tools/interface.py:Tool.bind` turns each chat `Tool`
  into an `AgentTool`.
- **A backend developer who builds a feature on the runtime.** Start from the
  package README and [[#run-by-hand]].

**What a caller must keep:** [[#result-before-storage]],
[[#restored-tools-must-match]], [[#context-captured-at-start]],
[[#run-input-protected]] and [[#stable-message-ids]].

---

## Scope

This component owns the runtime package: agents, runs, steps, tool scheduling,
child coordination, compaction, events and execution records. It also owns the
record of how chat implements the runtime's interfaces and which runtime
features are not wired.

Neighbours: [[core-chat-loop]] owns the turn, the chat agent's step policy and
the chat adapters' use in a turn. [[chat-persistence]] owns the tables and the
history stores that the adapters write. [[llm-providers]] owns the `LLM`
interface that the runtime calls. [[context-assembly]] owns what each chat
prompt holds and the compaction prompt text.

---

## Architecture

```
Agent (history, checkpoint, tools, feature, on_drained)
  feature.bind() -> RunHooks (the feature's tools; prepare_step / after_step /
       accepts_empty_answer,
       before_tool_call / prepare_tool_result / after_tool_call /
       on_finish / on_suspend hooks; capture_state)
  start() -> Run (one request, step budget, own cancellation signal,
                  one RunConfig: model, tools, phases, RunHooks, on_drained)
    step: prepare_step -> _compact_context -> model generation
          -> ToolBatch -> after_step: continue or finish
          ToolBatch waits on ChildRunWait, PendingToolInput and NestedInputWait
            -> _suspend (on_suspend amendments, capture_state)
            -> child ends -> _wake_execution on a new "agent-run" thread
  AgentCoordinator: children, RunStore / RunOwnership / AgentDirectory adapters
  handoff(save=...) -> ExecutionCheckpoint -> Agent.resume(snapshot) elsewhere
  end of run: on_finish(results) -> ToolResultAmendment list
            -> recorded results replaced, ToolResultAmendedEvent each
            -> AgentEndEvent -> save
```

- `backend/onyx/agents/runtime.py` holds `Agent`, `Run` and the step loop
  (`_advance_step`). `Agent.start(max_steps=...)` sets the step budget; chat
  passes `ChatFeature.max_steps`, and the run store's follow-up runs use the
  same `MAX_LLM_CYCLES` limit in both modes.
- `RunHooks.on_finish`, when a feature supplies it, runs once at the end of
  the run, without the execution lock, with the run's recorded tool results.
  `backend/onyx/agents/runtime.py:Run._release_amendments` collects its
  `agents/models.py:ToolResultAmendment` list, and `Run._apply_amendments`
  sets those results and publishes `ToolResultAmendedEvent` for each,
  after the partial messages end and before `AgentEndEvent` and the save. An
  amendment can also give a call that Stop interrupted its result. An
  amendment that names no started call is logged and skipped. An amendment
  inside the span of the compaction checkpoint drops the checkpoint, so the
  next request builds its context from the amended result, and compacts only
  when that context is over budget. A hook that fails or stops for
  cancellation sets no results; the run still ends.
  The tool phase suspends only when the run is idle; the rule is in
  "Suspend and accept input" in `agents/README.md`, and
  `agents/tool_execution.py:ToolBatch.execute` waits on
  `ExecutionWork.held`. `ExecutionWork` owns the activity flag that wakes it:
  each held job that ends sets it (`ExecutionWork.notify_activity` for a call
  that ends or a cancellation), and each cycle clears it.
  Open requests of calls that tools made for the model stay open while the
  run suspends (`RunProgress.open_inputs`); `ToolBatch._continue_open_inputs`
  gives their answers to `AgentTool.continue_open_input`, one call's
  requests together.
  `RunHooks.on_suspend` runs before each suspension; `Run._suspend` applies its
  amendments before it captures state. A suspend hook that fails sets no
  results and the run still suspends. A suspend hook that stops for
  cancellation finishes the run as cancelled. Chat uses both hooks to close
  code mode cells ([[code-execution#code-mode-interrupted-run]]).
  `Agent.on_drained`, when a caller supplies it, runs after each finish or
  suspension once the run's work drains (`Run._work_drained`, from `_drain_workers` and `_suspend`): its tool
  threads, work that a tool added through `ToolInvocation.run_work` (a code
  mode cell's driver, and its tool call threads through `track_detached`), and its foreground
  children's work (`Run.track_child_work`), not background children. A suspension calls it only when no foreground child
  waits or works (`RunCoordination.pending_children`,
  `AgentCoordinator.children_idle`, read only); otherwise the run's later end does.
  A run that hands off in that state calls no hook; the restoring owner's
  run end does. It cannot change results. Errors, `AgentCancelled`
  included, are logged and the run still becomes idle and reusable. Only the
  root `chat/agent.py:ChatFeature` installs it, to end per-run tool state
  (`create_chat_agent` passes it to a new root, and `bind_run_store` to a
  restored root), such as the sandbox turn
  ([[code-execution]]); subagents share the root's tools and install none.
  `chat/presentation.py:ResponsePresenter` renders each amendment with
  `chat/renderer.py:ToolRenderer.amend`. A call without an ended card
  completes with the amended result. An ended card renders only what the
  amendment added (`_amendment_packets`), after its section end; the generic
  display adds nothing. `ToolRenderer.complete` renders that part after the
  section end too. Live, the closing record follows the answer; replay places
  it before the answer's `message_start`. Both orders give the same groups.
  A replayed card, ended or open and in child runs too, takes the later
  events of its call. A call that no part of this stream drew gets an open
  card, which closes when its run ends. A continued program's requests keep the message and step
  of the call that started it (`agents/tool_execution.py:_NestedCallGate`).
- `backend/onyx/agents/runtime.py:_compact_context` fits each request before the
  model call: it applies the saved checkpoint and summarizes through
  `agents/compaction.py:compact_history` above the trigger. `compact_history`
  selects the cutoff once, then asks for the summary with the cacheable prefix
  of the step request plus one instruction message, so the provider reads the
  cache. When that request does not apply or gives no usable summary
  (`agents/compaction.py:_summarize_from_step_request`; `agents/README.md`,
  "Compaction", lists the conditions), it uses transcript batches. If the summary
  fails while the request still fits the input limit, it sends the request
  unchanged. `_truncate_context` runs only when the request, or the summarized
  request, does not fit. It runs for every agent, child and model of a turn. A
  provider context-limit error before any output streams compacts and retries
  once.
- `backend/onyx/agents/tool_execution.py:ToolBatch` runs a step's calls in
  parallel. `ToolExecutionMode.SEQUENTIAL` serializes calls to one tool name, or
  to the tools of one `sequence_group`, and `merge_arguments` merges compatible calls into one worker. It records
  results as they complete. Each pass of `ToolBatch.execute` then ends the
  completed calls in call order, and model history replays them in call order. A step with more than `MAX_TOOL_CALLS_PER_STEP` (64) calls runs none of them:
  `ToolBatch._refuse_calls_over_limit` records an error result for each call, without `before_tool_call` or an approval request, and the run goes on to
  the next step. A repeated call ID fails the whole run.
- `backend/onyx/agents/agent_coordination.py:AgentCoordinator` runs children and
  calls the application's storage and ownership adapters. Explicit discovery
  refreshes directory metadata so later turns can find newly spawned children.
- `backend/onyx/agents/execution_records.py:messages_for_model` filters history
  for the model. It drops incomplete tool exchanges, orphaned results, calls
  that repeat an ID in one message (with their results) and thinking that
  cannot be replayed. Recorded output stays intact.

**Chat adapters.** This table is the one record of how chat plugs in.

| Runtime interface | Chat implementation |
|---|---|
| `RunStore` | `chat/persistence.py:ChatResponsePersistence` saves the root response at the end and skips child runs. In a session that keeps content, `chat/run_store.py:ChatRunStore` wraps it: it saves the parent's partial record before each child reservation and saves each child when it ends. Incognito sessions have no children. |
| `RunOwnership` | `ChatRunStore`, with cache leases that the turn's control thread renews. It also owns the inbox: received inputs, unread results, withdrawn results and submitted messages. A `FULL_HISTORY` incognito run also has it; a `USAGE_ONLY` incognito run has no run ownership. |
| `AgentDirectory` | `chat/run_store.py:ChatRunStore`, limited to the selected branch of a chat that keeps content, including a `FULL_HISTORY` incognito chat. It lists the branch's agent tree and accepts messages for any agent in it; lookup, restore, and run reads go through each agent's spawner. A `USAGE_ONLY` incognito run has no directory. |
| Event listener | `chat/presentation.py:ResponsePresenter`. |
| `AgentFeature` | `ChatFeature`. It builds its agent with `agent()`; `bind()` gives each run its `RunHooks`, and the run calls `RunHooks.capture_state` at each suspension. `chat/restoration.py:restore_chat_agent` rebuilds it for `ChatRunStore.resume`, and `Agent.resume` calls `restore_state` before the run starts. A checkpoint whose feature state is not `ChatFeatureState`, such as a parked run of the retired deep research agents, raises `CheckpointVersionError`. The resume then saves the response as failed with `RESUME_UPDATED_MESSAGE` (`chat/run_store.py:resume_failure`). |
| `AgentTool` | `tools/interface.py:Tool.bind`. |

**Live paths.** One product tool returns `ChildRunWait`: the root's
`ask_mentioned_agent` (`tools/tool_implementations/subagents/mention_tools.py`)
waits on a foreground child per agent that the question names
([[core-chat-loop#mentioned-agents]]).
Checkpoint transfer is live for chat tool approvals and the root's
questions: the runtime gates each call that a run tool's
`AgentTool.approval_tool` names (read per call, so a code mode function that
joins the run is gated too) through the coordinator's `ToolApprovals`
(`chat/run_store.py:ChatRunStore.request_approval`), the question tool returns
a `RESULT` request (`chat/tool_questions.py:open_tool_question`), an MCP server's form is a `FORM`
request that a call opens while it runs (`ToolInvocation.input_requests`,
`ToolApprovals.request_input`), held in a `NestedInputWait`, whose answer
continues the tool's call (`AgentTool.resume_with_input`; a background
agent's form shows on the root's call that started the agent,
[[mcp-and-custom-tools#chat-approval-records-replay]]), and any run
whose waits are all on people hands off in one park pass of
`ChatRunStore.poll_control` after `ChatRunStore.may_park`, the root included;
the root reports its park to its turn through the store's `on_root_parked`
callback. A parent
hands off after its waiting foreground children hand off
(`agents/agent_coordination.py:RunCoordination.validate_handoff`). Decisions
resume each run on any pod through chat dispatch (`ChatRunStore.resume` with
the saved answers), the leaf first
([[mcp-and-custom-tools#chat-approval-durable-wait]]). A code mode program's
call waits in a saved `NestedInputWait`
([[mcp-and-custom-tools#program-call-waits-in-cell]]). No product code calls
`Run.suspend`. On a user Stop,
`ChatRunStore.reject_waiting_inputs` cancels each live run with its saved
rejections and question cancellations (`Run.cancel(answers=...)`). The run
records them and marks itself cancelled under its execution lock, and runs
the cancellation callbacks after it releases the lock. `chat/run_store.py:ChatRunStore.restore_agent`
loads a saved child for a new run, and `chat/restoration.py:restore_subagent`
rebuilds it with the current request's tools and settings, or a delegated
agent's own ones (see Delegated agents under Callers). It rebuilds chat
children only, and raises `ValueError` for a research agent of a saved deep
research response, and for a child whose agent type the code no longer
ships. A suspended run of such a child ends with the message that Onyx was
updated (`restore_chat_agent`). Product saves lock
the response, check the checkpoint owner and delete any row at a terminal
status.
To check again, run
`git grep -n "\.handoff(\|\.suspend()\|\.resume(\|\.submit(\|PendingToolInput" -- backend/onyx ':!backend/onyx/agents' ':!backend/onyx/chat/run_store.py'`
and ignore thread-pool and job `submit` calls and the code mode `resume`
calls (`state.resume`, `CodeCells.resume`). Expect only `chat/execution.py`
(`resume`), `chat/tool_approvals.py:open_tool_approval` and
`chat/tool_questions.py:open_tool_question`.

---

## Contracts and traps

1. `result-before-storage` **`run.result()` can return before storage and
   cleanup finish.** Wait on
   `backend/onyx/agents/agent_coordination.py:AgentCoordinator.completion` for
   saved completion; only a storage failure shows there. Wait on
   `backend/onyx/agents/runtime.py:Run.wait_for_idle` before reuse or handoff;
   it raises when ownership release fails, and returns `False` on timeout.
   Neither failure shows in `run.result()`. The table in the package README lists what each
   wait means.
2. `no-side-effect-wiring` **Do not reach human input or checkpoint transfer
   from a product path as a side effect.** A new tool, hook or `ToolApprovals`
   that returns a `PendingToolInput`, or a caller of `Run.suspend`, `ChatRunStore.handoff` or
   `ChatRunStore.resume`, makes that path live without review of its storage, ownership and display.
   Chat tool approvals, the root's question tool and the root's connect
   requests ([[mcp-and-custom-tools]]) are the reviewed sources
   of `PendingToolInput`; a new source needs its own saved requests and
   resume trigger, as
   [[mcp-and-custom-tools#chat-approval-durable-wait]] has. Update the
   Live paths paragraph in the same change ([[#wire-module]]).
3. `restored-tools-must-match` **A restored run needs the same tools and
   configuration.** A checkpoint holds data only. It does not serialize clients,
   callbacks or other resources, so the new owner rebuilds them, possibly in
   another process or after a deploy. A saved call runs only when the agent
   still has its tool with the same `parameters` schema and the same
   binding (`backend/onyx/agents/runtime.py:_execute_tools`). A binding
   (`agents/tools.py:AgentTool.binding`, such as
   `integration_action:<id>`) names what the tool runs beyond its name; the
   run saves the binding of each declared tool in `RunProgress.tool_bindings`,
   so a name that a later turn gives another action does not run that
   action. An approved call whose
   tool is gone or changed gets `agents/tool_execution.py:UNAVAILABLE_CALL_MESSAGE`,
   and later steps use the current tools. Descriptions, other tools, their
   order and phases can differ. Saved execution permissions are separate from
   advertised definitions; restoration must not enable a tool merely because it
   was advertised, and it drops permitted names that the agent lacks.
   The chat feature rebuilds its prompt, files, memory and
   settings from the saved feature state (`chat/restoration.py:restore_chat_agent`),
   so `restore_state` only restores the accumulated state.
4. `context-captured-at-start` **A run copies the caller's context when it
   starts.** `backend/onyx/agents/runtime.py:Run._start` calls `copy_context()`,
   and the run's worker threads use that copy. So set the tenant and open the
   root trace before `Agent.start` or `Agent.resume`. A trace that opens later,
   or a tenant that a tool sets, does not reach the run. `start(background=False)`
   returns at the first suspension. Children and later parent steps still run on
   the copied context. A Celery task or a
   process that resumes a checkpoint ([[#restored-tools-must-match]]) must do
   both first ([[multi-tenancy#threads-copy-context]],
   [[observability#root-trace-required]]).
5. `run-input-protected` **Pass the whole current input in one `start` call.**
   The question and its attachment text go in
   `start(messages=...)`, with the question after its attachments. The
   `<skill>` messages of the question's picked skills follow it: they are
   recorded input context (`CompactionMetadata.is_input_context`), not a
   user turn, so compaction never takes one as the task.
   Chat supplies request-only context through prompt assembly, outside compacted history.
   Compaction and truncation keep the input group until the
   model's first step in the run answers it, and input that cannot fit fails the
   run with a `CONTEXT_TOO_LONG` error (`_truncate_context`) instead of losing an
   attachment. Later steps can summarize or cut the attachment text;
   only the latest user message, the question, stays verbatim. Text put in the agent's history can be
   summarized away at any step. Chat splits the
   two in `chat/process_message.py:prepare_chat_turn` (`input_messages`).
6. `stable-message-ids` **Message IDs must be stable across reloads.** A
   compaction checkpoint names its cutoff by message ID
   (`covered_through_message_id`). When the cutoff is absent from reloaded
   history, or splits a tool call from its result,
   `agents/compaction.py:checkpoint_boundary` rejects it and the runtime
   silently drops the summary. Chat builds IDs such as `chat:<message id>` in
   `chat/chat_utils.py`; a change to that scheme discards every saved summary.
   Keep transient request context outside recorded history. [[context-assembly]]
   owns its placement in the uncached suffix, separate from summary input.
7. `run-id-is-message-id` **A durable chat run ID is the assistant message ID.**
   The run ID is the reserved `ChatMessage.id` as a string, and child responses
   are reserved before their runs start. `ChatRunStore` and the Postgres history
   store refuse IDs that are not decimal. A root run needs the chat session ID
   as its agent ID and an assistant response with no status, so each response
   starts one run. A saved child needs exactly one `UserMessage` as input. Standalone and content-free incognito
   runs use generated IDs.
8. `deadline-cause` **Run deadlines preserve cancellation cause.**
   `Agent.start(deadline_at=...)` saves the deadline in `RunProgress`. A deadline
   cancellation records `RunFailureKind.DEADLINE` and publishes it on
   `AgentEndEvent`. The first cancellation signal wins, so a later deadline
   cannot relabel a user Stop.
9. `shared-recorded-objects` **Hooks and tools get the run's objects, not
   copies.** `StepInput`, `StepResult` and `ToolCallContext`
   (`backend/onyx/agents/models.py`) are frozen and hold tuples, so a hook
   that replaces a field or changes a sequence fails the run. The messages
   inside them, `ToolInvocation.messages`, and the model request's messages,
   tool definitions and options are the run's objects and are not frozen.
   `llm/model_request.py:serialize_tools` copies each tool schema, because
   LiteLLM's Vertex AI route changes a schema in place. Read them, and build a
   replacement with `model_copy(update=...)` for a change. Changing one in
   place changes the saved history, later requests and other readers.
   Published events follow the same rule: `EventDispatcher` gives every
   listener the published object, so a producer never changes an event or
   its payload after publishing it. A tool sends a new `ToolProgress` value
   for each update (`tools/tool_implementations/search/search_tool.py:SearchTool`
   builds a new `SearchDocsResponse` for each one).

---

## Decisions

- **The runtime holds no chat code.** Applications supply the model,
  instructions, tools and storage adapters (package README). The chat display,
  citation and persistence adapters live in the chat and database modules.
- **Storage and ownership are interfaces** (`RunStore`, `RunOwnership`,
  `AgentDirectory`), so each application chooses its durability and
  authorization.
- **Compaction belongs to each run, not to the turn.** Each agent fits its own
  request against its own model, so a comparison turn and child agents need no
  shared compaction step.

---

## Known issues

- **Total generation deadlines are checked between stream events.** They do not
  interrupt a blocked synchronous provider read, so cancellation and timeouts
  wait for the read to return or time out.

---

## Dependencies

- [[llm-providers]]: messages, generation events and the shared `LLM` client.
- [[observability]]: every `Agent` needs an explicit `LLMFlow` tag, and the
  run needs a root trace from its caller.
- [[multi-tenancy]]: the run copies the caller's tenant context.
- [[context-assembly]]: the compaction instruction in
  `prompts/compression_prompts.py`.

---

## Recipes

- `run-by-hand` **Run the runtime by hand.** Copy the "Quick start" example in
  `backend/onyx/agents/README.md`. For a run against a fake model and fake tools,
  copy `backend/tests/unit/onyx/agents/fakes.py`. For real LiteLLM requests to a
  mock HTTP provider, copy
  `backend/tests/unit/onyx/llm/test_agent_runtime_http.py`.
- `measure-runtime-cost` **Measure the runtime's cost under load.** Run
  `backend/scripts/benchmark_agent_runtime.py` before and after a change to the
  runtime, chat hooks or event delivery. It runs concurrent long chats on the
  real chat agent with a scripted model and search tool, and reports CPU,
  latency, peak memory, garbage collection time and what stays alive.
- `new-feature` **Build a new feature on the runtime.** Start from
  [[#run-by-hand]], then settle these:
  - For a foreground child inside chat, `AskMentionedAgentTool`
    (`tools/tool_implementations/subagents/mention_tools.py`) is the example.
    Return `ChildRunWait` and set `result_from_children`. The chat adapters then
    save and own the child for one run. Incognito chats have no children. To
    rerun it, add a `restoration_config` and a branch in
    `chat/restoration.py:restore_subagent`. `ChatRunStore` authorizes and
    loads saved history; this factory rebuilds Chat children with
    the current request's authorized resources. For suspended execution, add
    an `AgentFeature` whose `RunHooks.capture_state` saves its state, and a
    branch in `restore_chat_agent`, which rebuilds Chat agents only.
  - Outside chat, only tests implement `RunStore`, `RunOwnership` and
    `AgentDirectory` without chat storage
    (`backend/tests/unit/onyx/agents/fakes.py`). Children and durable completion
    need adapters of your own.
  - Chat tools reach the runtime through `Tool.bind`. A plain `AgentTool` is
    enough for a feature-only tool.
  - A run that a user starts is an LLM entry point and needs the budget checks.
- `wire-module` **Wire suspension or checkpoint transfer into another product path.**
  Add an integration test that suspends, hands off and resumes a real turn on
  another process, compare its packets with the live stream
  ([[streaming-protocol]]), update the Live paths paragraph, and update the
  [[core-chat-loop]] and [[chat-persistence]] documents in the same change.
  `ChatRunStore.handoff` accepts only a `SUSPENDED`, idle run whose child runs
  have ended or parked (else `RunNotTransferable`), and it needs the live owner, so
  hand off as soon as the run suspends, as chat approvals do. A crash in the
  middle of a tool call leaves no checkpoint, so it cannot resume and needs a
  rerun policy. The trigger must call `ChatRunStore.resume` with a bound
  coordinator and the rebuilt agent state, as chat dispatch does for
  approvals; nothing claims checkpoints on its own.

---

## Verification

- Unit: `backend/tests/unit/onyx/agents/` covers lifecycle, child coordination,
  compaction, checkpoints, restoration and execution records with fake models
  and tools. `backend/tests/unit/onyx/chat/` covers the chat agent and adapters.
  `backend/tests/unit/onyx/llm/test_agent_runtime_http.py` runs the runtime
  through real LiteLLM requests to a mock HTTP provider.
- External dependency: `backend/tests/external_dependency_unit/chat/test_run_store.py`
  covers ownership, handoff and resume against the real cache and database.
  `backend/tests/external_dependency_unit/db/` covers response storage and
  checkpoint rows.
  `backend/tests/external_dependency_unit/llm/test_agent_compaction.py` calls a
  real provider.
