# Mobile App

> The React Native and Expo client, and the bearer-token auth gateway it signs
> in through. It is a second client of the chat backend, built apart from the
> web chat frontend, with its own copy of the stream parser and packet enum.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE

---

## User experience

A user installs a development build, enters the URL of an Onyx instance, and
signs in with email and password or with Google in the system browser. Other
SSO providers (OIDC, SAML) have no mobile sign-in.

The user can then:
- start a chat or open a past session from the sidebar, and open a project;
- pick an agent and a model, attach a document or a photo from the library,
  turn on deep research, prefer an Action, and turn tools and sources on or off;
- watch the answer stream, open its citations in a sources sheet, and stop
  the answer.
- approve or reject a tool call, and answer the agent's questions on their
  card or with a typed message.

A tool disabled on mobile is also disabled on web, because the server saves
the setting per agent. The preferred tool, the deep-research switch and the
source selection stay on the device.

The user cannot regenerate or edit a message, give feedback, compare models,
use voice, or take a photo with the camera. Tool activity (search, code,
image generation, deep research, memory) shows as an empty step in the
timeline. A code mode program has no step; each tool call it makes shows as its
own step. Answer text and reasoning render. Generated images from all steps
appear once above the answer, with their full contents visible.

After an answer ends, Send stays disabled until the server confirms that the
session is idle. A send that the server does not accept keeps its draft.

On failure: a stream error shows in the message. The next message continues
after the failed answer, as on web. A send that the server rejects before it
sends message IDs (an error packet, or an HTTP status below 500 other than
408) leaves no turn: the tree returns to its state before the send, a toast
shows the error, and the composer keeps the draft. A failed token refresh signs
the user out only when the server rejects the token. A network failure keeps
the session. When the user switches instance, the app never shows data or
uses a token from the previous instance.

---

## Scope

This component holds the mobile app and the mobile auth gateway on the
backend: bearer login, refresh and logout, and the Google sign-in hand-off
through a one-time code. The mobile standards file holds the coding rules
(see Architecture).

The backend endpoints the app calls belong to their own components:
[[core-chat-loop]], [[chat-persistence]], [[agents-personas]], [[projects]] and
[[auth-and-identity]]. The packet contract belongs to [[streaming-protocol]].

---

## Architecture

`mobile/AGENTS.md` is the standards file. It does not inherit `web/AGENTS.md`.
Read it before you write mobile code.

```
AuthGate (components/auth/AuthGate.tsx) ── resolveAuthGate ── redirect or render
  └─ (app)/_layout.tsx: ChatSurface overlay + Stack + AppSidebar
       └─ useChatController.onSubmit (hooks/useChatController.ts)
            ├─ chatSessionStore (one entry per session, never persisted)
            └─ streamChatMessage (api/chat/stream.ts, expo/fetch)
                 └─ NDJSON buffer (chat/ndjson.ts) → messageProcessor → findRenderer
```

**One chat surface.** `mobile/src/app/(app)/_layout.tsx` mounts `ChatSurface`
as an opaque overlay beside the expo-router `Stack`. Chat routes render
`null`. `chat/chatFocus.ts:deriveFocus` maps the path to the empty state, a
chat or a project. The header and composer stay mounted across these changes,
and the URL still changes for deep links and the back stack. On other routes
`deriveFocus` returns `null`, and the Stack screen shows.

**Auth, client side.** `api/auth/sessionManager.ts` owns sign-in, refresh and
sign-out. `installSession` bumps `sessionEpoch`, stores the token, purges every
cache, and then marks the session signed in. `refreshToken` shares one
in-flight refresh across callers (`api/auth/refreshState.ts`). The token lives
in `expo-secure-store`, keyed by instance URL.

**Auth, server side.** `server/auth/mobile.py` builds login, refresh and logout
from `mobile_auth_backend` (`backend/onyx/auth/users.py`). That backend uses the
same session strategy as the web cookie backend with a bearer transport, so
mobile gets the same token the web gets in a cookie. Google sign-in uses a
separate OAuth router at `/auth/mobile/oauth`, which `backend/onyx/main.py`
mounts only when `OAUTH_ENABLED`. After the IdP callback,
`auth/mobile_sso/sso_completion.py:complete_mobile_sso` stores the token behind
a one-time code (`auth/mobile_sso/code_store.py:store_sso_code`, TTL
`MOBILE_SSO_CODE_TTL_SECONDS`) and redirects to the app deep link with the code
only. The app trades the code and its PKCE verifier at
`/auth/mobile/sso/exchange`.

**Streaming.** `api/chat/stream.ts` is the one module that does not use
`apiFetch`, because only `expo/fetch` exposes a readable body on React Native.
`streamChatMessage` yields packets, the message-id object and stream errors,
told apart by field presence. It drops heartbeats. `resumeChatMessage` keeps
them as liveness ticks, and its cursor objects (`isStreamCursor`). Stop calls
`stop-chat-session` with the response id from the message-id packet, because a
client abort alone leaves the backend generating. The app aborts the local
`AbortController` only after the server confirms Stop. A failed Stop keeps the
stream and shows an error, so a waiting approval request stays pending and
decidable. Recovery sets the session's `streamId` to each stream it follows,
so Stop targets that stream. Before that
packet arrives, `mobile/src/hooks/useChatController.ts:stop` waits for it
(`STOP_ACK_TIMEOUT_MS`), then aborts locally and never sends an unscoped Stop.
The cut stream does not deliver the resolutions that the server's Stop gives
the waiting tool approval requests. So when the stopped response still shows
a request without an outcome, the send reloads the saved session once the
server is idle. The device never marks a card rejected by itself.

**Visuals and diagrams.** `chat/messageProcessor.ts` collects `show_widget`
argument deltas by placement in `widgets`. Direct calls and guide calls have
no timeline step. `MessageRow` places visuals by turn with `orderCardsByTurn`.
`MessageTextRenderer` uses the Markdown syntax tree in `chat/splitFences.ts` to
separate closed top-level Mermaid and `dil` fences and preserve reference links across cards.
`components/chat/widgets/DilCard.tsx` draws a `dil` answer card with the server's
`/widget-libs/dil-frame.js`, the web card renderer. An open `dil` fence shows `Drawing` while the answer
streams. The document carries the user's question, for the dollar-scale check. The frame sends each change of
a control (`cardState`), and `VisualCard` gives the last values to the next document, so the controls in the answer and in the
full screen view agree. A chart's zoom, hidden series and table view stay in one document. `Download CSV` sends `csv`, which opens the share sheet: a file on iOS, text on Android.
Web and mobile use `parseCodeFence` to read fence languages and file names.
`components/chat/widgets/WidgetFrame.tsx` loads each document in a WebView.
Web and mobile use the same `@onyx-ai/shared/widgets` document and message
contract. The runtime, libraries and policy use `widget-libs/` under the
instance URL, including its path prefix. Only API calls add the API prefix.
Expo web points readers to the web app. If the server lacks the frame runtime,
the native app links to the web app for visuals and shows the source for Mermaid diagrams
and answer cards.
On a missing runtime, the native prologue signals `unavailable` before any visual code runs.

A link in an answer opens in the in-app browser
(`chat/openSource.ts:openUrl`). The app has no view for a published artifact
([[hosted-pages]]), so the page's path on the Onyx server
(`/artifacts/{artifact_id}`) also opens there, as the page's full address does.
Any other path does not open.

The WebView loads a blank document with no bearer token. The host validates the
document secret and requires a recent touch for each direct send. Keyboard
sends and links require native confirmation. `ChatSurface` submits visual
text without draft files. `useChatController` reports acceptance on the
message ID. If the stream ends before that ID arrives, the controller restores
the previous transcript. Recovery can then load a saved turn.
`VisualCard` owns Retry across frame replacements and offers
it only after a confirmed refusal. An uncertain result asks the user to
check the chat. The Android patch in `mobile/patches/`
blocks navigation even if the JS callback times out. A new native build
must include the WebView module and patch.

**Readiness.** When delivery ends, the session goes to `settling` and
`chat/sessionReadiness.ts:waitForSessionIdle` polls
`GET /chat/chat-session/{id}/status` until `is_processing` is `false`. Only
then does the chat state return to `input`. A resumed stream in
`hooks/useChatSessionController.ts` also waits for idle before it loads the
saved history. The poll also reports the running stream id. A send whose
delivery ends before the run's stop, or a send the server refuses while
another response runs (such as `APPROVAL_PENDING`), hands the session to
`recoverChatSession` when the poll reports that stream. Recovery loads the
saved session when the response is not in the local tree, then follows the
stream through resume-stream with `stream_id`. It commits packets only at
cursor objects. A replay from cursor 0 replaces the shown packets only at
`replay_complete`, so a replay that fails partway keeps a waiting approval
card on screen. Delivery that ends before the run's stop (a clean end, a
network error, a 5xx or a 429), or a failed load of the unseen response,
reattaches from the last cursor while the poll reports the same stream,
paced by `SESSION_POLL_INTERVAL_MS`. Only a 404 marks a stream as having no
buffer; recovery then waits for a new stream id or for idle. A lost send
whose first poll is already idle still reloads the saved session before it
returns to `input`. So does a send that the server refuses with
`APPROVAL_PENDING`, and a send whose idle poll is `stale`. The idle result of
`waitForSessionIdle` has two flags:

- `stale` comes from `chat/sessionReadiness.ts:savedSessionChanged`. It is
  true when the status `approvals_version` differs from the session's
  `approvalsVersion`, or when the chat tree does not hold
  `latest_response_id`, such as a reply that started and finished between two
  polls. `approvalsVersion` is the version of the load that the chat shows.
  Only `state/chatSessionStore.ts:hydrateSession` sets it, when it applies a
  loaded snapshot. A status read or a load that the chat discards does not
  change it. The server reports `""` while the chat has no approval request.
  A chat with no applied load, such as one this device created, has that empty
  baseline, so its first poll reloads only when an agent already asked.
- `backgroundWork` is `has_active_subagents` or `has_startable_input`. A
  finished agent's unread result makes the server report startable input
  before the root's turn processes. Then the send or recovery starts
  `mobile/src/hooks/useChatSessionController.ts:watchBackgroundAgents`.

The watch reads status while its chat stays open and idle. It reloads the
saved session when `savedSessionChanged` is true and follows a stream that
starts. A failed read or reload retries at the next poll. The watch ends when
`is_processing`, `has_active_subagents` and `has_startable_input` are all
false and no reload waits. It does a last reload when its caller knew of agent
work, such as a decision, or when a read found work. A chat that opens idle
with no `current_stream` starts a watch at once with `knownWork` false, so a
quiet chat costs one status read. A chat has at most one watch. Recovery follows a stream into the response that
`current_stream.response_ids` names, never into a message with the stream id.
A multi-model stream names several responses; recovery does not stream it and
settles from the saved session. A retained cursor belongs to one stream id;
a new stream id restarts at cursor 0. `hooks/useChatController.ts` sets
`currentSessionId` to the chat on screen. On other screens, such as Home, a
project or Settings, the chat surface stays mounted and `currentSessionId` is
null. Recovery and the watch stop when their chat is not the open one. When the
user leaves the chat, `useChatSessionController` aborts and releases the
session's recovery, including one a send started, so reopening attaches a new
one.

**Approval waits.** A response that waits for tool approvals ends its stream
with `stop` and reason `awaiting_user`. The session goes to `input`. Before a
send, the app checks only for a waiting question card (see Question waits),
not for waiting approval cards. The server refuses the send with 409
`APPROVAL_PENDING`; the app then keeps the draft, scrolls to the card
(`useToolApprovalUi.nudge`, without animation when the OS reduces motion) and
shows a toast. The same refusal covers a question that the device does not
show yet. A suspended turn has no Stop; the user decides
each card. That stop does not finish the response in
`chat/messageProcessor.ts`. No stop closes a card: a card's outcome comes from
a `tool_approval_resolved` packet or a reload. Before that, the device shows
the status of its own decision, or "No longer waiting" after a 404 or 409
(`chat/toolApprovals.ts:useToolApprovalUi`). The
client clears the response's `streamingStartedAt`, so the wait is not timed.
After a decision, `components/chat/ToolApprovalCard.tsx` follows the
`continuation` that the decision response names, from cursor 0, when no
reader runs. The server names one only for a suspended response; for a live
response it is null and the running reader keeps its stream. The card acts
only for the chat that made the decision, while that chat stays open. When a
reader owns the chat, it can be past its last status read. So the card queues
the continuation, or a status read when there is none, on the session
(`queueFollow`). The reader takes it (`takeQueuedFollow`) before it releases
the chat: recovery after its settle load, and a send after its idle poll. Both
hand it to a new recovery. A reader whose
stream stops with `awaiting_user` reads status while the server
processes, such as for a sibling response, and follows the next new
`current_stream` from cursor 0. It never reads the paused stream again. The
recovery reader drops a continuation's `replay_end` packet. A repeated
`tool_approval_resolved` is harmless, since cards key outcomes by `approval_id`. A root decision with no `continuation`, or a 404 or 409,
starts `recoverChatSession` with no stream when no reader runs. Another turn
can hold the chat until this response resumes, such as a multi-model sibling's
resume. The recovery reads status while the server processes, follows each new
`current_stream`, and reloads the saved session once the server is idle. A request from a scheduled task tool (`CronCreate` or
`automations_create` with `kind: "scheduled_task_create"`, or
`automations_update` with `kind: "scheduled_task_resume"`, an agent that
turns a paused task on) shows a compact scheduled-task card
(`components/chat/ScheduledTaskApproval.tsx:scheduledTaskApproval`). The
card does not collapse. Its title is "Create scheduled task" or "Resume
scheduled task"; the subtitle gives the server's schedule description and the
timezone, after the task name for a resume. A two-line prompt preview
expands only itself. The footer row has one meta line on the left and the
buttons on the right; on a narrow card the meta line wraps above them. The
meta line counts the integrations (with a logo stack and a sign-in warning
glyph) and the skills; each count opens a bottom sheet that lists the items.
A resume adds a link to the task page in the browser. The buttons are Create
or Resume (one approval) and Reject. A decided card's record ("Approved:
Create scheduled task") opens the schedule, prompt and meta line. Other tools, other arguments, or
a payload that does not match show the generic `ApprovalPayload`. Approval
text shows without bidi controls (`@onyx-ai/shared/utils:stripBidiControls`). A subagent's request (`agent_name`) shows the label "{agent}
wants to run {tool}". It and its outcome arrive only in the session replay,
never live in the answer's stream, and it never blocks a send. A decided agent
that waits to resume counts in `has_active_subagents`, so a decision on an
agent's card, which names no `continuation`, starts `watchBackgroundAgents`.
It reads status until the agents stop and shows their later requests. A later
decision makes the running watch read again.

**Question waits.** The agent's questions wait the same way: the stream stops
with `awaiting_user`, and the timeline header reads "Waiting for your answer".
`mobile/src/chat/toolQuestions.ts:readToolQuestions` reads
`tool_question_request` and `tool_question_resolved` packets, which name no
timeline step. `mobile/src/components/chat/ToolQuestionCard.tsx` shows one
question per page with its options and an "Other" choice. A single-select
question takes one choice: Other answers with typed text in place of an
option. A question with `multi_select` shows checkboxes: the user toggles any
options and can add an Other note without clearing them, and the answer sends
every chosen label and the note. A card with more than one question shows "Question N of M" and
Back and Next buttons; choices and notes stay when the user changes pages.
Submit replaces Next on the last page, is enabled when each question has an
option or a note, and names the unanswered questions. The card
posts the answers to `POST /chat/question-requests/{id}/answers`
(`mobile/src/api/chat/questions.ts`). While the selected reply shows a waiting
question card, the composer placeholder reads "Type your answer…", and
`mobile/src/hooks/useChatController.ts:answerQuestionsWithMessage` sends the
text to the same route as `message` instead of starting a turn, whatever the
chat state. That text answers every waiting question of the response. A send
with attachments, a 409 `APPROVAL_PENDING` (an approval of the response
waits) or another refusal keeps the draft; a 404 or 409 closes the questions
and reloads the session. The card and the composer follow the `continuation`
through `mobile/src/hooks/followUserAnswer.ts`, as an approval decision does.
A subagent's question card (`agent_name`) shows the label "{agent} wants
your answer" and takes answers only on the card, not from the composer; its card answer, which names no `continuation`, starts
`watchBackgroundAgents`, as a decision on an agent's approval card does.
An answer made on the device shows until its resolution packet arrives
(`mobile/src/chat/toolQuestions.ts:useToolQuestionUi`); a question that
already has a local status keeps it, so the answer that the server took
wins a card and composer race. A record keeps the answers, "Answered in
chat" with the typed text as a user message bubble, or "No longer waiting"
for a cancelled question. `mobile/src/hooks/useToolCards.ts` reads both kinds
of card with the specs in `mobile/src/chat/toolCards.ts`, and
`mobile/src/chat/toolCards.ts:orderCardsByTurn` places them after the display
groups of their turn.

**Timeline.** `chat/messageProcessor.ts` and `hooks/timeline/` port the packet
processor of the web app. Packets group by `getGroupKey` (`turn_index` and
`tab_index`). The backend closes each answer, reasoning and tool group with
`section_end`, also on Stop. `injectSectionEnd` closes groups that are still
open when a new turn starts or on `stop`, for a stream that ends on a root
error or a dropped connection. As on web ([[chat-frontend]]), after the answer
starts only a tool packet of a tool that has not started takes the answer
back; a late packet of a started tool, such as a code mode closing record, does
not. Code
mode steps, `codeModeWorking` and the turn group keys follow the web rules. Two hooks
differ from web because the mobile
lint forbids reading refs during render: `usePacketProcessor` regroups in a
`useMemo`, and `usePacedTurnGroups` keeps pacing state in effects.

**Composer tools.** `state/ComposerToolsProvider.tsx` holds the tool state.
`resolveToolOptions` gives the controller `deep_research`, the allowed entries,
the preferred tool and the search filters at send time; the controller sends
them as `tool_options`. An OpenAPI or MCP tool is on or off through its plugins
(`plugin_ids` from `GET /tool`), which the agent preferences save in
`disabled_plugin_ids`; a built-in tool stays in `disabled_tool_ids`. The
allow-list names every plugin of the agent (`api/plugins.ts:useAgentPluginIds`,
`GET /plugins/agents/{id}`), because `GET /tool` lists no MCP plugins. Each
"plugin id" that the app holds is an integration id as text: the backend
keeps `plugin_ids`, `GET /plugins/agents/{id}`, `disabled_plugin_ids` and the
`plugin` tool option as aliases for this app
(`backend/onyx/tools/models.py:ToolOptions._read_plugin_entries`). Sources
are tied to the search tool: turning a source on prefers search, and turning
search off clears the sources.

---

## Contracts and traps

1. `install-token-before-purge` **Install the token before the cache purge.**
   `api/auth/sessionManager.ts:installSession` calls `setToken` and then
   `purgeCache`. In the other order, a query that fires during the purge fills
   the cache again with the data of the previous user.
2. `auth-guard-epoch-and-url` **Every async auth result must check both
   `sessionEpoch` and the stored server URL.**
   `api/auth/sessionManager.ts:sameSession` does this for refresh. The epoch
   alone misses an instance switch. A late refresh would then file the bearer
   of one instance under the key of another, and every later request would
   send it to the wrong server. A new async auth flow must use the same guard.
3. `sign-out-only-on-auth-error` **Sign out only on an auth error.**
   `api/auth/sessionManager.ts:refreshToken` calls `clearLocalSession` only when `isAuthError` is true. A
   transient failure throws and keeps the token.
4. `purge-clears-every-store` **`purgeCache` must clear every client store.**
   `userFileStore` lives outside the Query cache, so
   `api/auth/sessionManager.ts:purgeCache` resets it by hand. A new store that holds user data must join `purgeCache`.
5. `mmkv-snapshot-unencrypted` **The MMKV query snapshot is unencrypted.**
   `query/client.ts:isNonPersistedKey` keeps every `chat-*` key and the keys in
   `NON_PERSISTED_KEY_PREFIXES` (identity, agents, agent states, workspace
   settings, projects, recent files) out of it. A new key with chat content, the name of a person
   or a file name must start with `chat-` or join that list.
6. `token-in-secure-store` **The token stays in `expo-secure-store`.** Do not
   put it in MMKV, Query state or a store. Read and write it only through
   `api/auth/tokenStore.ts`.
7. `no-renderer-renders-nothing` **A packet with no renderer renders
   nothing.** `components/chat/renderers/RendererComponent.tsx` falls back to
   empty content when `findRenderer` returns `null`. A new backend tool appears
   to do nothing on mobile, with no error.
8. `keep-null-tool-predicates` **Keep the `null` tool predicates in
   `components/chat/renderers/findRenderer.ts:findRenderer`.** The reasoning check is last and matches `section_end` and
   `error`. If you delete a tool predicate that returns `null`, the reasoning
   renderer claims the closed group of that tool and shows a search or image
   step as "Thinking". To add a renderer, replace one `null`.
9. `packet-enum-mirrored` **The packet enum is mirrored by hand.**
   `mobile/src/chat/streamingModels.ts` copies the backend `StreamingType`
   apart from web. [[streaming-protocol]] owns the list of mirrors that a new
   packet type must update.
10. `stream-end-is-not-idle` **The end of a stream does not enable Send.**
    `chat/execution.py` releases the session admission lease after the
    turn's saves drain, before the stream ends. The app still returns the
    session to `input` only through the status poll in
    `chat/sessionReadiness.ts:waitForSessionIdle`, which also covers a send
    that another client started. A transient failure keeps polling. An auth error or a 404
    stops the poll and leaves the state `unconfirmed`. A server without the
    status route answers 404, so a new app on an older server cannot send a
    second message in a session. Keep each `stillOurs` guard in
    `hooks/useChatController.ts`: a stale callback must not release a newer
    send's controller.
11. `sso-exchange-uniform-failure` **The mobile SSO exchange fails the same way
    for every bad input.**
    `auth/mobile_sso/code_store.py:consume_sso_code` burns the code with
    `GETDEL` before it checks the PKCE verifier. A wrong, expired or replayed
    code and a bad verifier all return one 401. The deep link carries only the
    code, never the token. The app redirect URI must be in
    `MOBILE_ALLOWED_REDIRECT_URIS`.

---

## Decisions

- **The chat layer is not shared with web.** `mobile/src/chat/` duplicates
  the NDJSON parser, message tree and contracts of the web app. Sharing would
  need a shared util, a web change, a jest module mapper and coupling to a
  `dist` build. `mobile/AGENTS.md` ("Shared package") gives the full reason and
  the rule to extract again if the copies drift.
- **The bearer token is the web session token.** One session strategy serves
  both clients. Only the transport differs, so revocation works the same way.

---

## Known issues

- **Tool timeline details are not rendered.** Tool families fall through to
  `null` in `components/chat/renderers/findRenderer.ts`. Generated images
  render separately above the answer. Visuals render in the answer.
- **The mobile enum keeps packet types that the backend never sends**
  (`MESSAGE_END`, `TOP_LEVEL_BRANCHING`), and `chat/messageProcessor.ts` still
  checks `MESSAGE_END` for `isComplete` ([[streaming-protocol]]).
- **Mobile sign-in supports only password and env-configured Google.**
  `mobile/src/api/auth/providers.ts:PROVIDER_REGISTRY` lists no OIDC or SAML
  entry.

---

## Dependencies

- [[core-chat-loop]]: the send, resume, stop and session status endpoints.
- [[streaming-protocol]]: the packet set that the mobile enum mirrors.
- [[citations]]: `chat/messageProcessor.ts` folds `CitationInfo` into the citation map that the sources sheet reads.
- [[auth-and-identity]]: the session strategy and the IdP callback that `complete_mobile_sso` extends.
- [[chat-persistence]]: chat sessions and their messages.
- [[agents-personas]]: agents and the per-agent tool preferences.
- [[projects]]: projects and project files.

---

## Recipes

- `add-tool-renderer` **Add a renderer for a tool.** Copy
  `components/chat/renderers/ReasoningRenderer.tsx`, and port the web renderer
  from `web/src/lib/timeline/chat/renderers/` to the
  render-prop contract in `components/chat/renderers/timelineContract.ts`.
  Return it from the matching `null` slot in
  `components/chat/renderers/findRenderer.ts`
  ([[#keep-null-tool-predicates]]). For a new packet family, also add its
  types to each hand-written set that switches on `PacketType`. To find the
  sets, run `git grep -l 'PacketType.PYTHON_TOOL_START' mobile/src` and add the
  new type where a similar type appears. If the start type is missing from
  `chat/messageProcessor.ts:CONTENT_PACKET_TYPES_SET`, the group is dropped. A
  miss renders nothing and shows no error.
- `add-query-key` **Add a query key.** Copy an existing key in `api/query-keys.ts`, and decide
  whether it may persist ([[#mmkv-snapshot-unencrypted]]).
- `run-local` **Run the app against a local backend.** Follow `mobile/GETTING_STARTED.md`.
  The app needs a development build, not Expo Go.
- `investigate-empty-step` **Investigate an answer step that shows empty.** Find the packet types of
  the step, then check `findRenderer`. An empty step with no error means no
  renderer ([[#no-renderer-renders-nothing]]), not a stream failure.

---

## Verification

- `cd mobile && bun run typecheck && bun run lint && bunx jest`. Tests live in
  `__tests__/` folders next to the code, for example
  `mobile/src/api/auth/__tests__/` for the session rules.
- By hand: send a question that runs a search. The answer and citations must
  render, and the search step must be empty, not an error. Switch the instance
  URL and confirm that no data from the first instance shows.
