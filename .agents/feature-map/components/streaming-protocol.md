# Streaming Protocol

> The wire contract between the chat backend and every client: the packet
> vocabulary, the `Placement` coordinates, the path from a worker thread to the
> HTTP body, and the buffer that lets a client resume a stream it lost.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE

---

## User experience

- **An end user** sees reasoning appear token by token, a tool block open before
  its results arrive, parallel tool calls in separate tabs, code that types
  itself while the model writes the tool arguments, and, in a multi-model turn,
  one column per model.
- **Reload or reconnect.** When the page reloads during an answer, the client
  replays everything the run has buffered and then follows the live run. When
  the buffer is gone or broken, the client shows the saved message instead.
  Closing the connection does not stop the run. Stop, the execution deadline
  (`CHAT_EXECUTION_TIMEOUT_S`) and lost session admission stop it.
- **Quiet phases.** During a long tool call the connection stays open, because
  the server sends heartbeats. The user does not see them.
- **When this layer breaks** on the server, live output loses packets and the
  user sees a `STREAM_GAP` error that asks for a reload. A packet type that a
  client does not know renders nothing, and no error appears.
- **An API caller** reads one JSON object per line. The response says
  `text/event-stream`, but the body is NDJSON, not SSE. Most lines are packets
  with `placement` and `obj`. Some lines are not: the session and message IDs
  at the start, and `StreamingError` objects ([[#not-every-line-is-a-packet]]).
  After a reload, the caller gets the stream ID from `current_stream` in the
  session detail response. To resume, the caller calls
  `GET /chat/chat-session/{id}/resume-stream?stream_id=<id>&cursor=0`. A 404
  means that nothing can be served at that cursor: no run with that stream ID,
  or a buffer that is gone or has a gap there. Only the owner can resume,
  unless the call adds `is_shared=True`, as `get-chat-session` does: then any
  reader of a public shared chat can, and the stream is redacted as a shared
  read. A private chat with `is_shared=True` returns 404. The tail asks again
  every 2 seconds whether a shared reader may still read (`reader_allowed`)
  and ends the stream once the owner made the chat private. A 200 stream starts with a
  `StreamCursor` line. While the turn is in
  preparation, the session reports `is_processing: true` but `current_stream`
  is null, and resume returns 404. Before the next send,
  the caller waits until `GET /chat/chat-session/{id}/status` reports
  `is_processing: false` ([[#stream-end-is-not-idle]]). The public guide is
  `documentation/developers/guides/chat_new_guide.mdx`.
- **A CLI user** gets the same stream through the Onyx CLI, which parses each
  line in `cli/internal/parser/parser.go:ParseStreamLine`. A type the CLI does
  not know becomes an `UnknownEvent` and shows nothing. A line that is not JSON
  shows as an error.

---

## Scope

This component owns the packet vocabulary, `Placement`, the line framing, the
path from the emitter to the HTTP body, the resume buffer and the resume
endpoint's read rules, the client mirrors of the vocabulary, the rule that a
stream's end does not mean the session is idle, and the rule that API
middleware keeps request context through a streamed body. It shares the
emitter and the delivery with [[core-chat-loop]], which owns when they run and
the session admission behind the status endpoint.

It does not own:
- the producers: [[core-chat-loop]] and each tool ([[tools-framework]]);
- the renderers: [[chat-frontend]] and [[mobile-app]];
- the saved-session replay, which rebuilds packets from saved rows:
  [[chat-persistence]];
- what `CitationInfo` means and its ordering rule: [[citations]].

---

## Architecture

```
send-chat-message -> chat/process_message.py:_stream_chat_turn   prepare, start_chat_turn, read the reader
  -> one chat-response thread per model: agent runtime events
  -> ChatDelivery.events (EventDispatcher worker)   one thread for every model
  -> chat/presentation.py:ResponsePresenter.consume -> chat/renderer.py MessageRenderer, ToolRenderer
  -> chat/emitter.py:Emitter.emit                   stamps model_index
  -> chat/execution.py:ChatTurnExecution._publish   drops packets once the turn is cancelled
  -> chat/stream_buffer.py:ChatDelivery.publish     one lock orders live and replay output
       -> ChatStream (reader) -> HTTP body          heartbeat after CHAT_HEARTBEAT_INTERVAL_S idle;
                                                    closing it detaches only the reader
       -> pending replay lines -> flush on the same EventDispatcher worker (50 ms or 32 KiB)
            -> StreamBufferWriter                   zlib chunks in the cache

resume-stream: get_processing_stream (must match stream_id) -> read_stream_chunks(cursor, 32 per read)
  before the response starts (404 when it finds no buffer or a gap)
  -> StreamCursor line, then blocks + StreamCursor line per batch
  -> poll until done, with heartbeats; the turn releases the chat before its final
     flush, so after the owner lapses it waits up to 10 s for done (a dead writer)

background subagent run (chat/agent_stream.py:BackgroundRunStream, from ChatRunStore.register)
  -> its own ResponsePresenter -> StreamBufferWriter(agent session ID, stream_id = ms at start)
       flushed every 250 ms by its own ticker; a resumed run first replays its saved output
  -> pointer chatagentstream_{response_id} = {stream_id, activity_tool}
  -> its own AgentEnd: OverallStop + mark_done; ChatRunStore.release closes it and drops the pointer
agents/{agent_id}/stream: the same tailing (_tail_stream_buffer) while the pointer names the stream
```

A background run's events never reach its parent's stream (only foreground
children forward to the parent, `EventDelivery.forwards_to_parent`), so each
execution writes its own buffer in the shared cache, and any pod serves it.
`GET /chat/chat-session/{id}/agents` returns each live agent's `stream_id`
and `activity_tool` (the tool it last started) from the pointer, and
`GET .../agents/{agent_id}/history` returns its saved conversation with the
live `stream`, read before the messages.

`chat/execution.py:start_chat_turn` publishes the ID lines and starts the turn
on its own threads, then returns the reader. `_stream_chat_turn` closes the
reader when the client disconnects; the run, its save and its buffer continue.
It turns a failure in setup or start into one `StreamingError` line.

**No thread per open stream.** Starlette runs each step of a sync body on the
API threadpool (40 threads by default), so a step that waits for the next
packet would hold a thread. `server/stream_body.py:stream_body` sends both the
live stream and the resumed streams: the sync generator yields a `StreamPause`
where it would wait, the event loop waits, and one step serializes what is
ready and sends it as one body chunk, so a chunk can hold several lines. The
step runs on the event loop only when `StreamPause.next_is_short` says so: live
packets with a short line. Long packets, the preparation, the end of the turn
and every cache read of a resumed stream run in a thread. The preparation of a
turn can wait for a database slot, so it has its own threads
(`server/query_and_chat/chat_backend.py:_preparation_threads`) and a burst of sends does not stop the
other routes. `ChatDelivery.publish`
ends a pause early through `server/stream_body.py:NotifyingQueue`. A new long
body that waits must use `stream_body`. In-process callers read the same
`ChatStream` as a blocking iterator.

**Line kinds.** `chat/models.py:AnswerStreamPart` lists what the backend
writes: `Packet`, `MessageResponseIDInfo`, `MultiModelMessageResponseIDInfo`,
`CreateChatSessionID` and `StreamingError`. Only `Packet` has a placement.
The two ID lines also carry `mentions`, what the saved question tagged with
`/` or `@` as its turn recorded it ([[skills]]). Each mention has a `type`: `skill`,
`integration` or `agent` (an agent that the question named, its `persona_id`
and `name`). A queued or interrupting turn sends them in the first line
of its own stream. Session history returns the
same field on the question. A shared view keeps only the `agent` mentions on
question details and on replayed `user_message` packets, so a viewer sees
whose answer each named answer is, and a shared resume (`is_shared=True`)
does the same on live `user_message` packets and ID lines
(`server/query_and_chat/chat_backend.py:_shared_mentions`,
`_redact_shared_lines`); skill and integration mentions are removed. Packets and ID lines carry
only the record of a pick (type, name, version id and skill path), never its skill text. A
per-model error puts `model_index` in `StreamingError.details`. The resume
endpoint adds a sixth kind,
`backend/onyx/server/query_and_chat/streaming_models.py:StreamCursor`, first and after each batch. It
is never buffered. When the send route itself fails
(`server/query_and_chat/chat_backend.py:handle_send_chat_message`), it writes
one `StreamingError` line from `chat/errors.py:unhandled_stream_error`. Only an
`OnyxError` detail reaches the client. Other exceptions get a generic message
with code `INTERNAL_ERROR`, and the full exception goes to the server log.
A request that fails before it saves its question gets one `StreamingError`
and no ID lines. A send whose preparation fails after it saved the question
and reserved its responses gets their ID lines first
(`chat/process_message.py:prepare_chat_turn` `on_reserved`):
`CreateChatSessionID` when the request created its session, then the
message IDs, then the `StreamingError`. The same holds when
`start_chat_turn` fails before it returns its reader. A usage-only incognito
question saves no text, so its failure has no ID lines. ID lines mean a saved turn. A stream that ends with an
error and no ID lines means a rejected send. If the connection fails before
the client reads the ID lines, the client cannot know whether the turn was
saved. A non-streaming caller still gets the error as an HTTP status.

**`Placement`.** `turn_index` is the rendering block. `tab_index` separates
parallel tool calls in one block. `sub_turn_index` is set for packets from a
tool that runs its own loop, such as the research agent of a saved deep research response. `model_index` is the
model column. It is `None` on packets that no `Emitter` tagged, such as
heartbeats. `chat/renderer.py:ResponseLayout.next_section` hands out turn and
sub-turn indexes.

**The v2 wire.** A client that sends `protocol_version=2` gets the same
stream as ACP updates (`backend/onyx/server/query_and_chat/acp_stream.py:ChatAcpTranslator`).
Text and reasoning become message and thought chunks. A tool's start packet
opens a `tool_call`, later packets at its placement are updates that carry the
v1 packet in `_meta.onyx.packet`, and `section_end` closes it, `failed` when an
error or a result reported failure. `stop` closes the calls still open
before its `_onyx/stop` notification: `failed` when the user stopped (with
`cancelled`) or a deadline cut them off (`timed_out`), otherwise `completed`.
A stream that ends on an error closes them as `failed` before its
`_onyx/error` notification.
`message_start` and every packet outside a call go out as `_onyx/<type>`
notifications, so no v1 data is lost. v1 stays the default.

**Packet families.**
`backend/onyx/server/query_and_chat/streaming_models.py:StreamingType` holds every type string, and `PacketObj` is the union that `Packet.obj` is
validated against. Families are control (`stop`, `section_end`, `error`,
`chat_heartbeat`), reasoning, answer (`message_start`, `message_delta`),
citations, one family per tool, tool approval, tool question, and deep research.
The visuals tools' packets carry the stable identity in their type, never a
model-facing name: `widget_guide_start` (`modules`) for a guide call of
either family's name, and `show_widget_start` (`title`, `widget_code`,
`complete`) for `show_widget`, built from the call arguments, so replay gives
the same packet. `complete` is false for a call that stopped while the model
wrote it. Neither tool has a result packet; the step ends with `section_end`.
`tool_approval_request` and `tool_approval_resolved`
come from the runtime's `input_required` and `input_ended` events
(`chat/renderer.py:ToolRenderer.consume`) at the call's placement, only for
requests that `ToolApprovals` opened (`PendingToolInput.approval`). A
background agent's request or question shows at the card of the root
response's call that started the agent, with `agent_name` set
([[mcp-and-custom-tools#chat-approval-records-replay]]).
`app_name` is the action's integration name, live (`chat/tool_approvals.py`)
and on replay (`db/chat_response.py`), so the card reads "{action} in {app}".
A shared view clears it (`backend/onyx/server/query_and_chat/chat_backend.py:_redact_shared_packet`,
for `get_chat_session` and a shared `resume-stream`): the viewer may
not have access to the integration.
`can_approve_for_chat` is false for an action that asks each time
(`integrations/policy.py:always_asks`): the other-request action of an app,
a new scheduled task of an agent (`onyx:scheduled_tasks.create`), an
agent's update that turns a paused task on (`onyx:scheduled_tasks.resume`), and
a publish of a published artifact's data requests (`onyx:pages.data_requests`): the
card offers no approval for the chat, no saved grant skips its card, and the
decision route saves such an approval as a single one. An exec_command or
write_stdin call also sends both packets, from its progress, for an app
request of its command that the egress proxy holds
(`CommandApprovalRequest`, `CommandApprovalResolved`;
[[sandbox-egress-proxy#chat-command-approvals]]): `can_approve_for_command`,
`app_name` and `expires_at` (the proxy's wait deadline,
`action_approval.wait_deadline`) are set. These packets go through the stream
buffer, so a client that reconnects to a live stream gets them again from its
cursor. Saved-session replay does not rebuild them, because they have no
`approval_request` row.
`tool_approval_resolved` carries an `outcome`
(`chat/renderer.py:approval_outcome`): `approved`,
`approved_for_chat` (a session grant decided it, from this request or an
earlier one), `approved_for_command` (a command grant; command requests
only), `rejected` (also a user Stop of a live turn), `disabled` (an
approval of a tool that the policy now disables, or a request deleted with its
tool's server), `cancelled` for a call that stopped waiting without a
decision. The Auto Approve Model's approval is `approved` with
`auto_approved: true` and a `reason` field (null: the decision model gives
none), so a client that does not know
the flag shows a usual approval. An auto-approved call sends its request and
its resolution together, live from a `ToolAutoApproval` progress update and on
replay from its `AUTO_MODEL` row. Tool requests have no deadline. A command request expires after
`SANDBOX_APPROVAL_WAIT_TIMEOUT_SECONDS` (180 s by default) and resolves as
`cancelled` in the same stream; it never suspends the turn. A turn whose run has
nothing left but tool approval waits ends its stream with its requests, then
`stop(awaiting_user)` (`chat/presentation.py:overall_stop` maps
`SUSPENDED`); after the decisions the response continues in a new stream,
under a new stream ID, that clients follow from cursor 0: it replays the saved
response, then the decisions and the rest live
([[mcp-and-custom-tools#chat-approval-durable-wait]]). A `replay_end` packet
(`ReplayEnd`, top-level placement) ends the replayed prefix, also when the
resume fails before its run starts or is cancelled (`ChatTurnExecution._publish`
sends it and the replay before it after a Stop, as it sends resolutions)
(`chat/presentation.py:ResponsePresenter.replay`). A background agent's stream
writes its saved output to the buffer before it saves the stream pointer that
readers find it by (`chat/agent_stream.py:BackgroundRunStream`). The replay sends every saved
resolution, so a decision that the run then applies sends its resolution again
live; clients read resolutions by `approval_id`. The replay also shows the
requests of the background agents that the response started, with their
resolutions; only a live stream never sends an agent's request. The decision
route names the new stream in its `continuation` only when the processing
stream is a resume turn that writes the response
(`chat/chat_processing_checker.py:ProcessingStream.resumed`). That can be the
stream that the client already reads, when a resumed answer asks again and is
decided during its resident wait; clients ignore a continuation that names
their current stream. A decision while the response's first turn still runs,
or while a multi-model sibling still runs, gets null. A response that parks stays in its stream's `response_ids`,
which keep the turn's model order for the stream's life, so a packet's
`model_index` indexes them; the parked response's packets end with its
`stop(awaiting_user)`. A run that ends publishes
`input_ended` for every request still open, direct or nested, before
`agent_end` (`agents/runtime.py:Run._withdraw_pending_inputs`), with the answer
that the run recorded, such as a Stop's rejection. Every request that the
server ends gets its `tool_approval_resolved`, live and in replay, `cancelled`
when it has no decision, so clients read outcomes from the server and never
from a stop. A turn-level Stop drops packets after it, except
`tool_approval_resolved` (`chat/execution.py:ChatTurnExecution._publish`), so
each request's resolution precedes the `stop` packet. For a code mode
program's call, the events carry `nested_call`, and the packet sits on that
call, at the run or wait card's placement with `sub_turn_index` = the call's
index (`chat/renderer.py:CodeModeRenderer._request_placement`), with the
nested call's name. The index comes from the nested call's ID
(`tools/tool_implementations/code_mode/models.py:nested_call_index`). The
program's call keeps its request's ID (`CodeModeCall.approval_id`, and
`CodeModeCall.question_request_ids` for its questions and forms), so replay
places the saved request on the same call, found in any observation of the
response, since a wait call can report a call whose request belongs to the
call that started the program
(`chat/presentation.py:_program_calls_by_request`). A parked program has
saved no result that names its waiting call: the parked cell in the
checkpoint records the call and its request
(`db/chat_response.py:_waiting_program_calls`, read into
`SavedToolApproval.waiting_call` and `SavedToolQuestion.waiting_call`), so
the reload starts that call with its
tool, as the live stream did, and shows its request on it. The load reads
only the parked code cells; a checkpoint that this version cannot read names
no call, and its requests show on the program. A result saved
before calls kept it shows the request on the card. Clients keep a call's
approval packets when a later observation reports the call
(`web/src/lib/timeline/chat/transformers.ts:expandCodeModeSteps`). A
continued response's resolution goes on the call where the replay showed
its request. A request's `arguments` is the tool's approval payload
(`Tool.approval_details`), or the call's arguments when the tool gives none.
Every client gets them
([[mcp-and-custom-tools#chat-approval-needs-waiting-client]]); web, mobile,
the widget and the CLI mirror them. A question call
(`chat/renderer.py:QuestionToolRenderer`) sends only `tool_question_request`
(its questions) and `tool_question_resolved` (`answered` with `answered_via`
`card` and `answers`, or `message` and the typed `message`; else
`cancelled`) at its placement, through the same wait, Stop, stop reason and
replay rules. Saved-session replay sends the request,
and its resolution once decided, for each request of an ended or suspended
response from its `approval_request` row, and a suspended response ends with
`stop(awaiting_user)` ([[mcp-and-custom-tools#chat-approval-records-replay]]). `ToolCallArgumentDelta` streams the code of the tools in
`chat/renderer.py:CODE_ARGUMENT_TOOLS` (the code mode run tool of
every shape), and the string arguments of the tools in `chat/renderer.py:TEXT_ARGUMENT_TOOLS`
(the image prompt of `generate_image`, and the `title` and `widget_code` of
`show_widget`), while the model writes them, with the tool name as `tool_type`; the code
mode run tool of every shape is `execute_code` (backend
`tools/constants.py:EXECUTE_CODE_TOOL_NAME`), the type that clients know (client `CODE_MODE_TOOL_TYPE`). Web and mobile draw the visual from the deltas until `show_widget_start` supplies the saved code. The image step shows
the prompt until the revised prompts arrive. Native model reasoning streams
as reasoning packets.

Each call's streamed arguments report at most once per
`chat/renderer.py:ARGUMENT_REPORT_INTERVAL_SECONDS`
(`chat/renderer.py:_ArgumentStream` holds the fragments and decides when to
report). The first fragment
reports. A later fragment that arrives within the interval is held. There is
no timer: held fragments report with the next fragment that arrives after the
interval, at the next content block boundary, or at the call's end. A block
boundary is the start of another content block of the message (another call,
text or thinking), so live sections come in the same order as on replay.
The call's end is the end of the model's stream, which ends every call of the
message (`ToolCallEndEvent`). It reports the complete arguments, or, for
invalid arguments, what the fragments parse to. A stream that stops without an
end reports the held fragments when its message completes or its agent ends
(`MessageRenderer.complete`, `MessageRenderer.finish`). The file tools (`write`, `edit`, `apply_patch`)
report `file_tool_progress` instead of their arguments: `tool_name` and the
whole `paths` so far without repeats (`chat/renderer.py:file_tool_progress`).
The `FileToolProgress` docstring in `server/query_and_chat/streaming_models.py`
says what each card shows. A report sends a packet only when its `paths`
change, so the file text sends no packets. Replay sends no progress.

Pre-start packets: `tool_call_argument_delta` and `file_tool_progress` open a
call before its start packet, and clients do not count them as its start
(`server/query_and_chat/acp_stream.py:_PRE_STARTS`,
`web/src/lib/timeline/chat/hooks/packetProcessor.ts`). The call's start
packet, such as `apply_patch_start`, follows them at the same placement. If
the stream stops first, no start follows, and clients close the call on the
stop.

Code mode (`code_mode_start`,
`code_mode_delta`) renders each tool call its program makes with that tool's
own packets at `sub_turn_index` = call index, inside the code mode tab. A
call that runs across observations keeps its `sub_turn_index` in each tab, so
clients identify it by `cell_id` and `sub_turn_index` and show its latest
report. A
final `code_mode_delta` with `replace_stdout` replaces live output that stopped
at the output limit, so live output matches replay. The final delta also
lists `stored_keys`, the keys the program saved with `store()`, and
`tool_call_count`, the calls the cell started so far (the model's text reports
the same count). Each call of the run or wait tool is its own code
mode tab. `code_mode_start` carries `cell_id` and `observation` from the call
arguments (`None` and 0 for the run tool, `execute_code`, the cell id and
1 for the wait tool, `wait` or `poll`, whose `code` is empty), so live and replay send the same start.
The final delta of a saved observation carries the exact `cell_id` and
`observation`; a call that failed or was cancelled before it saved one leaves
them `None`. Its `status` adds `running` (the cell still runs; the final delta
does not complete its open nested calls) and `terminated`. A cell's closing record goes to the tab of its last
observation: the nested calls after the observation, a `code_mode_delta` with
the new stdout when there is any, then a final delta with `result`, `error`, `status`,
`tool_call_count`, `stored_keys` and `response_ended=True` (`chat/renderer.py:tool_renderer`
picks `CodeModeRenderer` by tool name). It follows that tab's `section_end`,
live and on replay: `ToolRenderer.complete` renders the part of a result that
an amendment added (`_amendment_packets`) after the section end, and
`ToolRenderer.amend` of an ended tab renders only that part. Live, it comes from
`ToolResultAmendedEvent` after the answer, before the stop. The client adds
packets of an ended tab to that tab. When the observation was recorded
before a restore, the live stream has no tab for it, so the closing record
follows the observation's packets and section end in a new tab. The sandbox
tools ([[code-execution]]) start with `exec_command_start`, `write_stdin_start`
or `apply_patch_start`, stream the command output in `exec_output_delta`, and
end with `exec_end` or `apply_patch_end`. A tool with its own end packet
(`chat/renderer.py:OWN_END_PACKETS`: the sandbox tools, each with its end
packet type; and every call that shows the publish card,
`publish_card_files`) always sends its own start packet. The renderer
picks the end packet with the start packet, so an `artifact` call
gets the publish card only for a publish (a missing or null `action`, as
`parse_tool_arguments` reads it), and a failed list or read ends
on the generic card. When its arguments are not valid, for
example cut off or of a wrong type, the start packet has empty values (a file
tool's patch is empty, with no file header), so the end packet never lands on a
generic card (`ToolRenderer.start`). A failed call ends with that end packet's
`error`. A failed `postgres_query` call (an error result with no details, and
not a denied approval) sends `postgres_tool_documents` with no documents and
`error` set, live and on replay (`ToolRenderer._result_packets`): the result
text for the tool's own rejection, or an empty string for any other failure,
whose text is a raw exception (`tools/interface.py:UNEXPECTED_FAILURE_PREFIX`).
The web step then reads as failed, with the text as its body when there is one (`web/src/lib/timeline/chat/transformers.ts:isFailurePacket`); a client that does not
know the field shows a query with no rows. An `edit` or `write` call also
renders as a patch card: `chat/renderer.py` builds `apply_patch_start.patch`
from its arguments (`patch.display_patch`: an update of the old lines to the
new ones, or an added file), live and on replay, and its `apply_patch_end`
says whether `write` added or updated the file. `apply_patch_start.tool_name`
names the file tool. `exec_end.output` is the output
that the model got (cut to its character budget), which replaces the streamed
preview. When the output went to a file in the sandbox VM, it is the head and
tail of the output with a plain note instead ([[code-execution]]); `session_id` is set while the command runs, and `error` (with no
output) when the call failed. A replayed call sends the start and `exec_end`
only (`chat/renderer.py:ToolRenderer._sandbox_packets`). A `library_create_library_file`, `library_replace_library_file`, `publish_page` or
`publish_page_version` call, or an `artifact` publish without `path` (its `file_path` and `title`, or each of its
`file_paths`, as the entries), starts with `publish_files_start`: `files`, the `{path, title}` entries
as the model wrote them, and `description`. An `artifact` publish with `path`
copies a stored file as a version (an update) and shows the generic card
(`chat/renderer.py:publish_card_files`). It ends with
`publish_files_end`:
`files`, one `PublishedFile` per entry in the same order, or `error` and no
files when the call published none (it publishes all or none). A publish to
a published artifact (`publish_page`, `publish_page_version`) also sets `page`, the
version that it made: `page_id`, `name`, `title`, `version_number` and `url`
(`tools/tool_implementations/sandbox/models.py:PublishedPageVersion`). `page`
is null for every other publish. An editor's publish of another user's page
has `page` and no files, because the file stays in the owner's chat, so a
client that reads only `files` shows a publish of nothing. A
`PublishedFile` has `file_id` (download it from `/chat/file/{file_id}`; each
publish gives a new one), `artifact_id` and `version` (every publish of one
`path` in the chat is a version of one artifact, numbered from 1; both are
null in details saved without them, and such a file is an artifact of its
own), `chat_id` (the root chat that owns the artifact, which a replace from
another chat keeps; null in details saved without it), `name` (the file name,
which the download keeps), `title` (null when the model gave none; a replace
without one keeps the newest version's title), `path` (absolute and normalized in the VM),
`display_path` (the path to show: relative
to the chat's working directory, or the whole path outside it; derived from
`path`), `size` in bytes, `mime_type` and `thumbnail_file_id` (a JPEG of the
first page of a PDF, PowerPoint or Word file that rendered, from
`/chat/file/{thumbnail_file_id}`; else null). Live and replay send the same two packets. The
`publish_files_end` packets of a response list its published files. The
session load's `published_files` lists the latest version of each artifact in
the whole chat, by first publish, also of messages outside a paged load's page ([[chat-persistence]]). A sandbox call that
a Stop ended has no end packet; the client shows it as stopped. So does any
nested call that its program left unfinished (state `unfinished`,
`CodeModeRenderer._complete_child`). An `exec_end` with `completion`
`canceled` comes from a Ctrl-C (`write_stdin` with "\x03"). Other tools show their
arguments when they start. `chat/renderer.py:ToolRenderer.start` emits
`ToolCallDebug` before the start packet, only with `INTEGRATION_TESTS_MODE`.

**Buffer.** The key is the session ID plus the stream ID (the reserved assistant
message ID, or the user message ID in a multi-model turn). Keys live in the
cache backend (`cache/factory.py:get_cache_backend`): Redis, or Postgres when
`CACHE_BACKEND=postgres`. Chunks expire after `CHAT_STREAM_BUFFER_TTL_S`, and
after `CHAT_STREAM_BUFFER_DONE_TTL_S` once the run is done. A run over
`CHAT_STREAM_BUFFER_MAX_BYTES`, a replay backlog over 4 MiB, a cache error, or
a live delivery gap marks the buffer `truncated`. The run continues without
resume. Cache writes run outside the publication lock, so the ID lines, errors
and the user-cancel stop, which other threads publish, do not wait for the
cache. Answer, reasoning and tool packets come from the EventDispatcher worker
that also flushes the buffer, so a slow cache delays them. When live delivery
loses output (a presenter failure, failed run cleanup, or a dispatcher that
cannot close), `ChatDelivery.report_gap` sends a `StreamingError` with
`STREAM_GAP` that asks the user to reload. That error goes only to the live
reader, not to the buffer.

**Middleware.** The API server's middleware runs as pure ASGI callables, so a
context variable that a middleware sets stays set until the streamed body and
its background task end ([[#pure-asgi-middleware]]).

---

## Contracts and traps

1. `vocabulary-mirrored-by-hand` **The vocabulary is mirrored by hand, and no
   build step checks it.** The backend `StreamingType` and `PacketObj` are the
   source. These copy it: the web and mobile enums
   (`web/src/app/app/services/streamingModels.ts`,
   `mobile/src/chat/streamingModels.ts`), the
   renderer dispatch
   (`web/src/lib/timeline/chat/message/messageComponents/renderMessageComponent.tsx:findRenderer`,
   `mobile/src/components/chat/renderers/findRenderer.ts`), the widget
   (`widget/src/services/stream-parser.ts`), the Onyx CLI
   (`cli/internal/parser/parser.go`, `cli/internal/models/events.go`), the
   load-test parser (`tools/loadtest/onyx_client/stream_parser.py`) and the
   public developer docs (`documentation/developers/`). To find the current
   set, run `git grep -l reasoning_delta`. A
   missing entry is a silent break. `context_compaction` and `quiet_end` are on
   web only: the other clients ignore them, so they show no compaction divider,
   and they show the read-only steps of a chat agent that ended quietly after
   the named agents' answers.
2. `old-bytes-across-deploy` **A rename or framing change meets old bytes.**
   `server/query_and_chat/chat_backend.py:resume_chat_stream` yields the
   buffered blocks without re-encoding, so a
   client that resumes across a deploy reads lines that the previous version
   wrote while that version's run still owns the session: until the run ends,
   or about 60 s after its pod dies, when the session admission lease lapses. Mobile builds and CLI binaries
   in the field keep the old vocabulary much longer. Accept the old name or
   framing, or add the new one beside it.
3. `unknown-packet-renders-nothing` **An unknown packet renders nothing.**
   `web/src/lib/timeline/chat/message/messageComponents/renderMessageComponent.tsx:findRenderer`
   returns `null` when no predicate matches. Keep that path for
   new families: an unguarded cast can throw instead.
4. `emitter-sets-model-index` **`chat/emitter.py:Emitter.emit` sets a producer's
   `model_index`.** It overwrites what the producer set. The turn's direct
   cancellation fallbacks also set `Placement.model_index`, one per response
   without a delivered stop. Direct `STREAM_GAP` errors and heartbeats have no
   `model_index`.
5. `not-every-line-is-a-packet` **Not every line is a packet, and heartbeats are
   the consumer's job.** Clients must check for `obj` before they read it, as
   `web/src/hooks/useChatSessionController.ts` does on resume. A
   `ChatSessionNameInfo` line has no `obj` either; the server sends it only
   when the request sets `accepts_chat_session_name`, so older readers such as
   the widget never see it. On web, the name
   `PacketType` means two things: the enum of type strings in
   `web/src/app/app/services/streamingModels.ts`, and the union of line shapes in
   `web/src/app/app/services/lib.tsx`. `web/src/app/app/services/lib.tsx:sendMessage`
   drops heartbeats with `withoutHeartbeats`.
   `web/src/app/app/services/lib.tsx:resumeStream` keeps them, because its
   caller uses them as liveness ticks, and also yields `StreamCursor` lines. A
   new consumer of `web/src/lib/search/streamingUtils.ts:handleSSEStream` sees
   both. `mobile/src/api/chat/stream.ts:resumeChatMessage` sends `stream_id`
   and yields `StreamCursor` lines, which
   `mobile/src/hooks/useChatSessionController.ts:recoverChatSession` uses to
   commit packets and to reattach from the last cursor; only a 404 stops it
   from requesting that stream again ([[#buffer-gap-ends-resume]]).
   `cli/internal/api/stream.go:ResumeChatStream` delivers events only in
   complete batches, each ending with its `StreamCursor` line, so the CLI chat
   can continue from the last cursor without a repeated packet. It reports a
   404 as `StreamUnavailableEvent`; only that stops the CLI from requesting
   the response again, and a clean end before the first cursor is retried.
   After a `stop` with `stop_reason` `awaiting_user`, `cli/cmd/ask.go`
   and `cli/internal/tui/app.go` keep the approval and question cards and
   stop reading. They follow the stream that a decision or answers response
   names in `continuation` from cursor 0. When it is `null`, or after another client's decision, and
   no stream that they read writes the response,
   `cli/internal/api/client.go:FollowResponse` reads the status while
   `is_processing` until a `current_stream` lists the response in
   `response_ids`, and they follow it. When the session goes idle first, the
   saved session shows the response. `ask` drops the replayed events up to
   the `replay_end` packet, except outcomes of requests it asked, and keeps
   the replayed text as the text it showed. From the saved session it shows
   only the text after that prefix, because the saved packets render the
   response as a replay does. The TUI loads the session. The TUI keeps a card until a
   resolution or a session load gives its outcome, and loads the session
   again when the status reports a new `approvals_version`. After a decision
   on a background agent's card, it reads the status at once and again while
   `has_active_subagents` is true.
6. `turn-index-is-not-a-turn` **`turn_index` is not a backend turn.** It is a
   rendering block. `chat/renderer.py:ResponseLayout.next_section` gives each
   answer, reasoning or tool section its own index, so reasoning and the tool
   call from one inference are two blocks. Under a parent tool,
   `sub_turn_index` advances instead. Do not use `turn_index` to count LLM
   calls.
7. `tab-index-depends-on-narration` **`tab_index` depends on narration.** Only
   consecutive top-level tool calls in one model message share a `turn_index`
   as tabs (`chat/renderer.py:MessageRenderer.tool_placement`). Answer text or
   reasoning between two calls starts a new section, so the second call opens
   a new block at tab 0. A call in a later model step always opens a new
   block. Calls under a parent tool always take a new
   `sub_turn_index`. Saved-session replay uses the same renderer, so a change
   here changes reloads too. An accepted human instruction gets a `user_message`
   packet in its own section before the next model step. The packet carries
   the `mentions` that the instruction's acceptance recorded, live and on
   replay; a shared view keeps only its `agent` mentions. Its placement orders
   the user bubble relative to assistant and tool output, both live and on replay.
8. `no-answer-end-packet` **The answer stream has no end packet, and errors are
   separate lines.** `AgentResponseDelta` ends at `OverallStop`. Each model's
   presenter sends one `OverallStop` with `stop_reason` `finished`, tagged with
   its `model_index`. `OverallStop` does not mean success: response errors
   arrive as `StreamingError`. After cancellation of the turn,
   `ChatTurnExecution._publish` drops producer packets, including stops and
   `SectionEnd`. Each response run first cancels itself at its deadline while
   turn delivery stays open. Its presenter can still send `timed_out`.
   A user Stop or deadline backstop cancels the turn. After all work drains,
   the control thread sends one tagged fallback for each model without a delivered
   stop. It uses the saved response outcome when available, including `finished`
   for a completed response. Otherwise it uses the turn's reason: `user_cancelled`
   for Stop or `timed_out` for the deadline backstop. This includes preparation
   and runs that finish after the backstop. Lost admission or a control failure
   can still end the body with no stop and no error. Clients must treat the end of
   the body as the end of rendering and close open sections there. A tool
   failure sends
   `backend/onyx/server/query_and_chat/streaming_models.py:PacketException` in
   its tab (`chat/renderer.py:ToolRenderer.complete`) only when the tool
   raised `ToolExecutionException` with `emit_error_packet=True`; other tool
   errors go only to the model. A call on the generic card that failed without
   details gets a `custom_tool_delta` with `response_type: "error"` instead. Its `exception` field is excluded from
   serialization, so the client gets a bare `error` packet with no message.
9. `tab-packets-interleave` **Tabs finish in any order.** Parallel calls run
   on their own threads, so packets of different tabs interleave and results
   arrive in completion order. Calls that a tool merges into one execution get
   the same packets in each tab. When a run ends,
   `chat/presentation.py:ResponsePresenter.consume` closes each open tab with
   its start packet, if not yet sent, and a bare `SectionEnd`. Key client state
   on `tab_index`. A new `ToolRenderer` branch must keep `start` and `complete`
   idempotent.
10. `replay-order-not-live-order` **Replay order is not live order.**
   Saved-session replay
   (`server/query_and_chat/session_loading.py:translate_assistant_message_to_packets`)
   rebuilds a turn in its own order. A message with an execution record replays
   through `chat/presentation.py:replay_response` and the live renderer; an
   older row replays every `CitationInfo` after the answer
   ([[citations#citation-info-any-order]]). Do not add a packet whose meaning
   depends on its position.
11. `buffer-gap-ends-resume` **A buffer gap ends the resume, and the cursor
    counts chunks.** `chat/stream_buffer.py:read_stream_chunks` reports `gap`
    for a missing chunk, a bad chunk or a truncated buffer.
    `server/query_and_chat/chat_backend.py:resume_chat_stream` reads once
    before the response starts and returns 404 for a gap at the requested
    cursor, so a 200 stream always starts with a `StreamCursor` line and only
    a 404 means "do not resume this stream again". For that to hold,
    `chat/execution.py:start_chat_turn` saves the empty buffer
    (`StreamBufferWriter.open`) before `ChatTurnAdmission.publish` makes the
    stream ID visible, so a missing buffer always means expired or deleted. A
    failed open makes the run non-resumable (truncated). A later gap ends the
    stream without the stop packet; a resume from its last cursor then gets
    output or 404, and after a 404 the client refetches the session. A capped read can say `done` with
    chunks still pending: read until `blocks` is empty. The cursor counts chunks,
    not packets. A client may keep a `StreamCursor.next_cursor` only together
    with every packet before it, and must send the matching `stream_id`, or it
    replays a cursor from another response. The first read fixes the restore
    boundary; `replay_complete` marks the end of the backlog. On a stream that
    continues a suspended response (`ProcessingStream.resumed`) it also waits
    for the end of the replay: `ChatDelivery` ends a chunk at `ReplayEnd` and
    `StreamBufferWriter.end_replay` records that chunk count in the buffer
    meta, and `server/query_and_chat/chat_backend.py:_tail_stream_buffer` reads no further than it
    until it is sent. The resume writes its replay after the stream is named,
    so without this wait a reader that attaches first would restore an empty
    backlog and show the saved output again as live output. A buffer that ends
    before the replay end completes the replay at its end. Lines that the
    writer has not flushed cannot be read.
12. `stream-end-is-not-idle` **The end of a stream does not mean the session
    is idle.** The body stays open after `OverallStop` until each response's
    save reports an outcome; a failed save sends `RESPONSE_SAVE_ERROR`. After
    the body closes, the turn keeps the session owner key until the final
    buffer flush and `chat/chat_processing_checker.py:ChatTurnAdmission.release`
    finish. A streamed send in that window gets HTTP 200 with one
    `StreamingError` (`error_code` `CONFLICT`, not retryable) and no ID lines,
    not an HTTP 409. Clients poll
    `server/query_and_chat/chat_backend.py:get_chat_session_processing_status`
    before releasing input. Web also follows `current_stream` when a queued
    turn starts, through
    `web/src/lib/chat/sessionReadiness.ts:waitForChatResponseEnd`.
    Background children can remain active after the root response becomes
    idle. `has_active_subagents` controls the activity indicator, not input
    availability; it is true while a child on the selected branch runs, its
    results are about to wake the root, or a parked agent run of the chat
    whose waits all ended waits to resume (`ChatInbox.resumable_runs`). A
    decision commits before its route returns, so the next status read after
    it shows the decided agent. When a running child has no owner, the
    endpoint schedules dispatch, which saves the child as failed so its result
    wakes the root. `has_startable_input` is true when queued text or unread
    root results can start a turn now; a queue that Stop or a failure paused
    reports false. `approvals_version` is an opaque marker that changes when a
    request of the chat opens, is decided or is removed
    (`db/approval_request.py:approvals_version`); the session load returns the
    same value, and clients reload the session when it changes. It is empty
    while the chat has no request, and a client that loaded nothing compares
    against the empty value, so a clean send never reloads. A parked agent
    that still waits for the user does not count as active. `current_stream`
    carries the stream ID and the `response_ids` the stream writes; a stream
    that continues a parked response has an ID that no message has. The route
    is in the public API (`PUBLIC_API_TAGS`). The
    endpoint always reads the selected branch, and it reads inputs before
    admission. A turn claims admission before it consumes
    input, so a starting turn shows as startable input or as processing. Web
    polls while `has_startable_input` or `has_active_subagents` is true, and
    checks `current_stream` and `latest_response_id` (the newest response on
    the selected branch) to follow automatic replies, including replies that
    finish between polls. The same branch read supplies `latest_response_status`.
    A continuation can finish between polls and keep its response ID.
    An automatic reply's
    `MessageResponseIDInfo` has no `user_message_id`; session history returns
    its hidden parent with `message_type: "agent_results"`.
    Other clients wait for the session to become idle. Mobile's
    `mobile/src/chat/sessionReadiness.ts:waitForSessionIdle` also reports
    `current_stream` (stream id and `response_ids`), so mobile follows a
    stream that runs instead of its send. Its idle result counts
    `has_startable_input` as background work and reloads when the chat does
    not show `latest_response_id` ([[mobile-app]]). The others are
    `cli/internal/api/client.go:ChatSessionStatus` and
    `widget/src/services/api-service.ts`. The CLI chat also reads
    `current_stream` to follow a response whose stream it lost or that started
    after a 404 from `resume-stream`. The CLI and widget stop with an error
    when an older server has no status endpoint. An old client in the field
    that sends as soon as the stream closes can meet the `CONFLICT` error.
13. `pure-asgi-middleware` **API middleware must be pure ASGI.** Each middleware
    on the API server is a function or class that wraps
    `await app(scope, receive, send)`, such as
    `utils/middleware.py:request_id_middleware`,
    `server/auth/captcha_api.py:CaptchaCookieMiddleware` and
    `backend/ee/onyx/server/middleware/tier_gate.py:tier_gate_middleware`. Do not
    use `BaseHTTPMiddleware` or `@app.middleware("http")`. That base class
    relays every body chunk through an AnyIO memory channel and a separate task,
    which costs CPU on each chunk of a long chat stream. A pure ASGI middleware
    sets its context variable around the whole call, so the request ID, tenant
    and endpoint context hold until the streamed body and its background task
    end, and reset on completion or cancellation. A middleware that measures or
    logs must wrap `send`: `server/middleware/latency_logging.py:latency_logging_middleware`
    logs at `http.response.start`, before the body. The MCP server is a separate
    app and uses `@app.middleware("http")` for its health check; do not copy it.
14. `cli-json-event-names` **The CLI event names are an output contract.**
    `ask --json` prints each event as `{type, event}`, with `type` from the
    event's `EventType()` in `cli/internal/models/events.go`. Scripts read
    these names and fields. Keep a name when you rename the wire type, or
    accept both, as [[#old-bytes-across-deploy]] requires for clients.

---

## Known issues

- Only the web client knows `publish_files_start` and `publish_files_end`, so
  the mobile, widget and CLI clients show nothing for a publishing call
  ([[#unknown-packet-renders-nothing]]).
- The web enum keeps `MESSAGE_END`. The mobile enum keeps `MESSAGE_END` and
  `TOP_LEVEL_BRANCHING`. The backend sends neither. Mobile drops
  `top_level_branching` so that it can talk to older servers. The
  `MESSAGE_END` in `backend/onyx/agents/events.py` belongs to the runtime event
  model, not to this protocol. `image_generation_heartbeat` is in the backend
  vocabulary, but no code sends it.
- **A resumed content-free incognito run loses its tail.**
  `chat/stream_buffer.py:StreamBufferWriter.mark_done` with `delete_on_done`
  deletes the keys right after the final flush. A `resume-stream` reader that
  has not read to the end stops when the meta key disappears, and shows the
  saved message. Incognito teardown
  (`chat/incognito_context.py:_finish_incognito_teardown`) deletes all buffer
  keys of the session, which ends any open resume.
- **A resume after a pod dies hangs, then ends with no error.** No other pod
  continues the run. `resume_chat_stream` sends heartbeats until the session
  admission lease lapses (the `chat/chat_processing_checker.py:ChatTurnAdmission`
  owner key: 60 s after publish, 120 s during preparation), not the response
  owner lease in `ChatRunStore`, and then waits 10 s more for a done marker
  (`_WRITER_FINAL_FLUSH_GRACE_S`). It then ends with no done marker and no error line. The client
  must reload the saved session.
- **The parse fallback cannot recover a packet.** When a line fails to parse,
  `handleSSEStream` and the mobile buffer extract flat `{...}` objects. Every
  packet is nested, so the fallback yields fragments such as a bare `placement`.
  On web, parse failures go only to the console.

---

## Dependencies

- [[core-chat-loop]]: owns the emitter, delivery and buffer lifecycle per run,
  and the session admission that the status endpoint reads.
- [[citations]]: produces `CitationInfo`.
- [[tools-framework]]: each tool's packet sequence.
- [[multi-tenancy]]: the tenant middleware and the tenant-aware cache that holds
  the buffer.

---

## Recipes

- `packet-type` **A packet type.** Copy the file reader packets
  (`FileReaderStart`, `FileReaderResult`). List every place that knows them
  with `git grep -il file_reader`. The search must ignore case: the web
  renderers and hooks switch on the enum member `PacketType.FILE_READER_START`,
  not on the wire string.
  1. Add the value to `StreamingType`, the model class beside the other packet
     models, and the model to `PacketObj`.
  2. Build it in a `chat/renderer.py:ToolRenderer` branch (`start` for the
     arguments, `update` for a `details` type, `complete` for the final
     result), or in `MessageRenderer` for message content. If a new runtime
     `AgentEvent` produces it, add a branch in
     `chat/presentation.py:ResponsePresenter.consume`, which ignores event types
     it has no branch for. Do not build a `Placement` or call the `Emitter`
     directly. One branch serves the live stream and runtime replay.
  3. Add the type and interface to the web and mobile enums from
     [[#vocabulary-mirrored-by-hand]].
  4. Add a renderer case on web and on mobile. On web, follow
     [[chat-frontend#packet-type-web-sets]]. Mobile keeps its own copies of the
     grouping sets ([[mobile-app]]).
  5. For reload, follow [[chat-persistence#replay-new-tool]]. Runtime replay
     (`chat/presentation.py:replay_response`) calls `ToolRenderer.complete` with
     the saved result only, so the final `details` alone must produce the
     packet; packets built from progress-only details do not replay. A non-tool
     packet replays only if the saved response record keeps its data. The
     builders in `translate_assistant_message_to_packets` serve only legacy
     rows (NULL `response_status`), so a new packet needs no builder there.
  6. Update the other consumers from [[#vocabulary-mirrored-by-hand]]. The
     non-streaming API (`chat/process_message.py:gather_stream_full`) builds
     `ChatFullResponse` from the saved response snapshot, not from packets, so
     decide whether the snapshot needs the new data. It reads the approval
     packets and the last `stop`: when that is `awaiting_user`, the
     unresolved requests become `pending_tool_approvals`, and the unresolved
     questions `pending_tool_questions`.
  7. If a test mocks the stream, update `web/tests/e2e/utils/chatMock.ts`.
- `cli-packet-type` **A packet type in the CLI.** Copy the search start event:
  list every place that knows it with `git grep -n SearchStartEvent -- cli`. A
  parser case alone shows nothing. Add the event struct and its `EventType()`
  name in `cli/internal/models/events.go`, the case in
  `cli/internal/parser/parser.go:ParseStreamLine`, then a render case in the
  interactive view (`cli/internal/tui/app.go`) and in the `ask` text output
  (`cli/cmd/ask.go`). The `--json` output carries the event with no extra code
  ([[#cli-json-event-names]]).
- `api-middleware` **A new API middleware.** Copy
  `utils/middleware.py:request_id_middleware`. List the registered middleware
  with `git grep -n "add_middleware" -- backend/onyx backend/ee/onyx`. Add a
  case to `backend/tests/unit/onyx/server/middleware/test_streaming_context.py`,
  which fails when a `BaseHTTPMiddleware` is in the stack
  ([[#pure-asgi-middleware]]).
- `investigate-missing-block` **Investigate a missing block or a bad resume.**
  In the browser network tab, copy the `send-chat-message` request as cURL and
  run it with `curl -N` against
  `http://localhost:3000/api/chat/send-chat-message`. Each line must be JSON;
  find the packet with its `placement`. If the line is there, the fault is in a
  renderer ([[chat-frontend]], [[mobile-app]]). If it is not, the fault is in
  the producer. For a resume, call
  `/api/chat/chat-session/<id>/resume-stream?cursor=0` while the run is live. A
  404 means the session owner key or the processing fence is missing, the
  `stream_id` does not match the fence, or the buffer meta key
  (`chatstream_<session_id>_<stream_id>:meta`) is missing or has a gap at the
  cursor. A stream that ends early without the stop packet means a later gap
  ([[#buffer-gap-ends-resume]]). If the input stays busy
  after the stream ends, call `/api/chat/chat-session/<id>/status`
  ([[#stream-end-is-not-idle]]).

---

## Verification

- Unit: `backend/tests/unit/onyx/chat/` (emitter, stream buffer, renderer,
  replay, argument deltas) and `backend/tests/unit/onyx/server/middleware/`
  (context through a streamed body).
- Integration: `backend/tests/integration/tests/streaming_endpoints/`.
- Clients: `cli/internal/parser/parser_test.go`, the readiness tests beside
  each client's readiness code, and `web/tests/e2e/chat/stream_recovery.spec.ts`.
- Playwright: `web/tests/e2e/chat/`. The helpers in
  `web/tests/e2e/utils/chatStream.ts` parse a real body, and
  `web/tests/e2e/utils/chatMock.ts` builds mock bodies.
- By hand: in the browser network tab, each line of the `send-chat-message`
  body is JSON. Reload during an answer: the client must call `resume-stream`
  and show the same answer. Wait through a long tool call: heartbeat lines
  arrive and never render.
