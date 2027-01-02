# Chat Frontend

> The web chat at `/app`: it sends a turn, reads the packet stream, keeps each
> session's message tree in a client store, and renders timeline steps and the
> answer. It also drives the actions that change the saved conversation, and
> owns the development proxy that forwards `/api` to the backend.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE

---

## User experience

- **A new user meets first-run onboarding** on the chat page. A user with no
  name gives one. An admin also connects an LLM provider, then sees optional
  setup cards and a final step. The chat input is locked only while there is
  no provider. An admin who leaves part way resumes at the saved step, or at the
  optional setup step when the required steps are done. Finishing or hiding
  the steps ends onboarding in that browser. A sent message does not: the chat
  hides the steps, and they show again on the next new session.
- **A user sends a message** and watches it work: reasoning, search and other
  tool steps appear as a timeline, then the answer streams with citation chips.
  The user can stop the answer until its stop packet arrives. The partial
  answer stays, marked as stopped. After the stop packet, Stop goes away while
  the answer finishes drawing. The input stays busy until the server confirms
  that the turn is saved. Text sent before then becomes pending input, which
  the server starts. If the
  client cannot confirm the turn, the send button changes to a manual check,
  and the typed text stays. A failed refresh of a server-started turn uses the
  same recovery action.
- **A user sees when the chat compacted its context.** A response that
  summarized older messages ends with a "Context compacted" divider
  (`lib/timeline/components/ContextCompactedDivider.tsx`), from its live
  `context_compaction` packet or the saved `context_compacted` field. The
  server can compact an idle chat in the background before its prompt cache
  expires. When the tab shows again or the window takes focus, an idle chat
  whose latest response ended at least 1 minute ago loads its latest page and
  only marks the compacted responses
  (`lib/chat/hooks.ts:useCompactionCheckOnReturn`). The packet processor drops
  `context_compaction` before grouping, because its `turn_index` would end
  the open tool steps early.
- **A user types while an answer streams.** Enter and the send arrow add text
  at the next model step by default. The account's Send Behavior setting can
  make them interrupt instead. Ctrl/Cmd+Enter always queues the next turn.
  Each pending message has Send now, which interrupts current work first.
  Arrow keys in the empty input highlight a pending message, and Enter sends
  it now. Otherwise Up on the composer's first line and Down on its last recall
  the chat's sent messages (`lib/chat/hooks.ts:useComposerHistory`); Down past
  the newest brings back the unsent draft, which stays the chat's saved draft
  while a sent message shows. Another chat starts over. Up and Down on the page itself, with
  no control focused, focus the composer and recall too
  (`lib/chat/typeToFocus.ts`). Interrupting also stops speech playback. Queued text survives reload
  and browser closure. A send that arrives
  after the response ends becomes a queued turn. One pending request runs at a
  time; text sent meanwhile stays in the input. Editing withdraws the pending
  message before its text returns to the input; accepted messages cannot be
  withdrawn. Stop and failed responses pause the queue; a step limit does not.
  A pending message carries the skills picked in it with `/`
  ([[skills]]): sent into the running response, they apply to that response.
  Pending submission takes no attached files and is unavailable in incognito
  and for anonymous users.
- **`@` names subagents, in a new chat and in an existing one.**
  A second `useEntryPicker` in `sections/input/AppInputBar.tsx`
  (`AGENT_TRIGGER`) opens the agent list (`mentionAgents` in
  `lib/chat/mentions.ts`): pinned agents, then added or own ones, then the
  rest, each by name. It lists only agents the user can add, so an admin does
  not see another user's private agent there (Admin → Agents still lists it);
  access does not change. Where `@` offers an agent, the composer's
  placeholder says so. A pick never changes
  the chat's agent, greeting, starter prompts, model, title or sidebar
  highlight. A new chat's agent comes only from an explicit choice: a pinned
  row, Chat on the agent page or in its row menu, a starter, or `/app?agentId=N`. That
  choice is the new
  chat's agent chip (`useAgentChip`, key `new:<agentId>`); the composer shows
  no chip. The chip's agent, else the session's, is the one current agent
  (`useActiveAgent`): the new chat's greeting, starter prompts and model
  follow it, and the chat is created with that agent. The empty new chat names
  the agent only in its greeting, whose avatar and name are one Stop Using
  button (`web/src/app/app/components/WelcomeMessage.tsx`);
  Backspace in the empty composer
  (no text, no files, not during IME composition), New Session and leaving
  the page (a kept page that another page hides) also drop the choice. A `/app?agentId=N` link to an agent
  that the user cannot read sets no chip: the session's agent answers, and a
  toast gives the agent page's not-available words, which do not tell whether
  the agent exists (`useAgentLinkNotice`). It waits for the agent list and
  shows nothing when that list fails. In a new chat and in a chat with
  messages alike, a pick inserts an inline agent tile (`@name`,
  `lib/chat/mentions.ts`, `web/src/lib/chat/types.ts:NamedAgentMention`)
  that sends an `agent` mention, at most
  `backend/onyx/chat/mention_models.py:MAX_AGENT_MENTIONS`; the list
  leaves out the chat's agent and agents already named, and is not offered in
  incognito, project chats, search mode or while a question of the agent
  waits. With several models picked, or in an answer to a waiting question
  (`sections/input/AppInputBar.tsx`, `lib/chat/submitUserText.ts`), a
  message with an agent tile shows a hint and does not send. An agent tile
  and its chip in the sent message show the agent's avatar
  (`lib/chat/components.tsx:AgentTileAvatars`). Each named
  agent's answer renders inline, in full and streaming, under its name and
  avatar, with the answer toolbar (copy, feedback on that agent's answer,
  which is its first response, `ChatSubagent.answer_run_id`, then a link
  into its subagent view)
  (`lib/timeline/chat/renderers/agent/MentionAnswerBlock.tsx`, from the
  `ask_mentioned_agent` calls' nested packets), before the chat agent's own
  text ([[core-chat-loop#mentioned-agents]]). An answer shows Completed only
  when its call has the agent's result, else Stopped. The export writes each
  answer under its agent's name in turn order with input sent during the
  turn, and a notice for a failed or a stopped agent
  (`lib/chat/exportChatSession.ts`, `lib/timeline/chat/renderers/agent/mentionAnswers.ts:mentionResponseParts`).
  The chat agent's text, also in a turn that names no agent, has its
  response's `persona_name` as its heading, else "Assistant"
  (`web/src/lib/chat/exportChatSession.ts:roleLabel`). After a quiet end, the
  export leaves out the chat agent's text after the last named answer, as the
  chat does. A chat agent that adds
  nothing shows nothing, also when its steps only read and the turn ends with
  a `quiet_end` packet: Regenerate for the whole message is the last control
  of the toolbar of the last named answer in any section, and an agent that the user named does
  not open the Activity card (`ChatSubagent.named_by_user`). Chat find searches the named
  answers (`lib/chatFind/match.ts`). A chat with messages names the
  agent in its title, `agent / chat`
  (`layouts/chromes/ChatTitle.tsx:AgentCrumb`), whose menu opens a new chat
  with the agent. Under the greeting,
  `app/app/components/AgentDescription.tsx` shows the agent's description and
  its integrations as logo tags, from the composer's
  `useAgentChatIntegrations` list. An answer shows its agent's name and
  avatar (`sections/chat/AnswerAgentLabel.tsx`) only in a chat that needs it:
  a question names another agent, or an answer comes from another agent
  (`chatNeedsAgentLabels` in `lib/timeline/chat/renderers/agent/mentionAnswers.ts`).
  A chat that only its own agent answers names it in the title only (`/app`
  passes `agentInTitle`); a shared chat and the extension have no such title,
  so their answers keep the label. Onyx answers show no label, except before
  the chat agent's own output after named agents' answers, also after input
  that the user sent below them.
  A message that names agents, sent during a response, waits in the queue for
  its own turn. Pages outside chat (the extension's new tab) offer no agents.
  Refusals map by error code (`lib/chat/mentions.ts:agentRejection`).
- **A user drives the chat from the keyboard.** Cmd/Ctrl+Shift+O starts a
  new session, Cmd/Ctrl+Shift+S folds the sidebar, Cmd/Ctrl+Shift+E opens or closes the shown chat's right panel (only while a chat is shown: the store keeps the last chat on other windows), Cmd/Ctrl+/ opens or closes the
  model picker, Alt+Up and Alt+Down open the previous or next Recents chat,
  and Cmd+Option on Mac or Ctrl+Alt with 1–9 opens the Nth Recents chat.
  Holding those modifiers shows the shortcut at the end of each chat row. All but
  Alt+Up and Alt+Down work from the chat input too, since those keys move
  the caret by paragraph on macOS. Only the sidebar shortcut runs while
  another modal is open.
  `web/src/lib/shortcuts/constants.ts` lists them;
  `sections/sidebar/ChatShortcuts.tsx` binds them with Opal's `useHotkey`.
  Cmd/Ctrl+K opens or closes the sidebar's search menu
  (`sections/sidebar/ChatSearchCommandMenu.tsx`). One menu wraps the
  sidebar in every app window (`AppSidebar`; Admin has no search menu), and the Chat sidebar's `ChatSearchTrigger` opens
  it, so a window switch or a docking peek keeps an open search. The menu
  shows Recent Sessions, Recent Artifacts and Shortcuts. Search matches chat sessions, published artifacts ([[hosted-pages]] "Finding a page") and shortcut labels.
  Shortcuts includes New Session and shows the keys for the user's platform.
  Each shortcut action runs after the menu closes.
- **A user finds text in the open chat.** Cmd/Ctrl+F opens a find bar
  (`sections/chat/ChatFind.tsx`) in the `overlay` slot of the chat's
  `ChatScrollContainer`; with no chat open, the browser's find stays. It
  searches the loaded messages' data, not the DOM: user text (a mention
  chip by the bare name it shows) and answer text, without tool steps or thinking (`lib/chatFind/match.ts`). It parses
  answers with `AnswerMarkdown`'s remark plugins
  (`lib/answerText/remarkPlugins.ts`), so the counts match the page. So it also
  finds rows that the windowed list has unmounted. A step scrolls the row
  near the view so it mounts, then the CSS Custom Highlight API paints the
  matches inside rows marked `data-chat-find-text`
  (`lib/chatFind/highlights.ts`, `lib/chatFind/hooks.ts`). Citation chips and
  callout titles are marked `data-chat-find-ignore`; footnotes are left out.
  A closed ```` ```mermaid ```` fence renders as a diagram, so find skips it
  like math (`data-chat-find-ignore` on the panel); a fence that has not
  closed yet shows, and is found, as code. A `dil` card is not found, also while its fence is open.
  It searches every answer of a multi-model turn and the user messages a
  reply shows in place. A match in a closed `<details>` opens it, and one
  below a long question's fold unfolds the bubble (`data-chat-find-fold`).
  The first search in a paged chat loads its older pages with
  `loadOlderChatMessages`, up to 20 (`lib/chatFind/olderPages.ts`); past the
  cap the bar says how many messages it searched. A search starts at the top
  row of the view.
  Enter and Shift+Enter step; Escape closes and returns focus. The command
  menu's Find item shows only while a bar is mounted (the store's `mounted`
  count). The matcher skips a link as a citation chip only when its label is
  plain text, as `MemoizedAnchor` does; keep the two rules the same.
- **A user types or pastes with no field focused.** On the chat page, a
  printable key with no Ctrl, Cmd or Alt moves focus to the chat input, and
  the browser types the character there. A paste goes to the input too. Keys
  in a field, Space on a button, and keys while a dialog, menu or listbox is
  open stay where they are (`web/src/lib/chat/typeToFocus.ts`). The handlers
  are React props on the page's root element in `views/AppPage.tsx`, which
  takes focus (`tabIndex={-1}`) on a click in empty space. Keys and pastes
  with focus outside the page (a sidebar tab after a click on it, or `body`)
  follow the same rules through a document listener
  (`useTypeToFocusOutsidePage`), which is on only while the page is shown.
  With no chat input on the page, the keys stay where they are.
- **The composer keeps a draft for each chat** and one for the new chat
  (`sections/input/AppInputBar.tsx`, `useDraft` with `storage: "local"`). The
  draft holds the text, its `/` picks and the uploaded files, and survives
  reload and browser closure. A send or an emptied input clears it, and
  logout removes all of them. Incognito keeps its composer text and files
  in memory. Persisted drafts are scoped to the signed-in account and tenant.
  Drafts from older tabs without an account or privacy mode are not restored.
  Input from before the user loads stays when the user loads, and so does a send
  of text that waits for the tool options. A waiting send of only files ends
  when the user loads or when a link fills the text; its files stay.
  If the link's skills and the tool options become ready in one commit, that
  send goes, with the files and without the link's text.
- **The composer styles Markdown as the user types**
  (`lib/richInputMarks.ts`, called from `hooks/useContentEditable.ts`): bold,
  italic, underline (`__`), strikethrough, code, links, headings, quotes
  (`> `), list markers and task boxes (`[ ]`, `[x]`). The message stays the
  typed source. `decorateMarks` only wraps
  text in `<span data-md>`; it never hides or moves a character, so a caret
  offset means one place. Keep those spans free of inline padding, margin
  and border (`app/css/content-editable.css`). With a `placeholders` check
  (`useContentEditable` option), each `{{name}}` token is marked
  `placeholder`, plus `unknown` when the prompt does not fill it in or
  `empty` when it does but the caller has no value now
  (`PlaceholderState`); its `{{` and `}}` also get `edge`. `PromptInput` takes the check by scope
  from `lib/agents/promptPlaceholders.ts` (agent and project instructions:
  user and system placeholders; admin system prompt: system only). On hover,
  or while the caret is in a token, it marks the whole token (`data-placeholder-hover`) and sets a tooltip
  with its value for the caller now (`GET /api/user/placeholder-values`,
  `previewPlaceholder`). Typing `{{` opens the placeholder menu
  (`lib/chat/hooks.ts:usePlaceholderMenu`, a second `useEntryPicker` whose
  entries come from `lib/agents/promptPlaceholders.ts:placeholderEntries`); a pick
  inserts the token as text. Plain words also work, except in an agent that
  overwrites the system prompt: the model reads the user's details from the
  user details block, which an empty base prompt still sends
  (`chat/prompt_utils.py:build_user_details_prompt`). Ctrl/Cmd+B, I, U and Shift+X
  toggle delimiters around the selection. Shift+Enter in a list item starts
  the next item, from any number, and an empty item leaves the list, one
  level at a time. Tab and Shift+Tab move a list item one level in or out,
  and do not move focus from a list item. Ctrl/Cmd+click opens a link
  (`linkTarget`); a plain click places the caret. A task box shows as an Opal
  `InputCheckbox` that React draws over its span
  (`lib/chat/components.tsx:TaskBoxes`, at the places that
  `readTaskBoxes` measures in the scroll container). The check box is not in
  the text: an element there puts a line break in the copied text. The hook
  measures the boxes after each sync, each resize of the input and each
  selection change. The check box is live in the input: a click checks or
  clears the box (`toggleTask`), and the input keeps the focus. A task box
  and the space after it are one unit: the caret steps over it
  (`leaveTaskBoxes`, on `selectionchange`), Backspace and Delete remove it
  whole (`deleteTaskBoxAtCaret`), and in selected text the check box has
  its hover look (`interaction="hover"`). The span stays inline text with
  no padding, so the line keys of the browser work at it; its letter spacing
  sets its width. The backticks of code
  have the code's background: `code-start` and `code-end` name the two
  delimiters of an inline span, and `fence` names each line of a fence. The
  sent bubble reads the same marks (`lib/chat/userMessageParts.ts`) but
  drops the delimiters, and a link with an `http(s)` target is an anchor.
  The bubble sets `data-md-view`: there a quote is one inline
  `[data-md-quote]` box with a bar, and `SentTaskBoxes` draws the same check
  box over each task box, which a click does not change.
  Find reads the same runs (`lib/chatFind/match.ts:userSegments`), so keep a
  mark an inline element in the bubble: a block element splits a find run.
- **A paste tile is a DOM host that React renders into.** The composer
  creates an empty `[data-rich-tile][data-tile-type="paste"]` node
  (`lib/richInputTile.ts`). `useContentEditable` lists these nodes as
  `pasteTiles`, and `lib/chat/components.tsx:PasteTiles` portals an Opal
  `Tag` with a hover `Popover` into each one. An undo snapshot keeps the
  host empty. A check that reads `textContent` to find an empty input must
  also look for tiles. Mention tiles are raw DOM, and
  `lib/chat/components.tsx:AgentTileAvatars` portals each agent tile's
  avatar into it; an undo snapshot removes those avatars too
  (`lib/contentEditable.ts`).
- **An answer with other versions swaps in place.** The row of such an
  answer has one React key for all its versions
  (`sections/chat/ChatUI.tsx:AnswerSwap`), so the left and right buttons
  swap the answer with Opal's `Presence.Swap` and do not remount the row.
  The row's DOM id is still the shown message's row id. The rows after it,
  which belong to the other version's branch, change at once.
- **Subagents can continue after the answer ends.** The header's activity
  card opens when agents start and lists each one with its run time and its
  own Stop button, which stops that agent and the agents below it. The
  composer shows no subagent status. The input stays usable. While
  subagents run, status polling finds automatic follow-up responses in an idle
  chat and loads them through the normal refresh and replay path. Internal
  agent results do not become user message bubbles. An automatic follow-up
  response continues the turn that spawned the agents, as T3 Code shows it: no
  divider, and the turn's actions show once, under its last answer. That
  response shows its model label but cannot be regenerated.
- **A tool call needs approval.** An approval card shows the payload that
  the tool gives for the call (`ToolApprovalRequest.arguments`), or the call's arguments
  when the tool gives none. A payload of `kind: "scheduled_task_create"` (a task
  that the agent wants to create) or `"scheduled_task_resume"` (a paused task
  that it wants to turn on again; the approval completes a task whose rule
  has ended) gets its own card
  (`sections/scheduledTasks/ScheduledTaskApprovalCard.tsx`, chosen by
  `lib/scheduledTasks/approval.ts:isScheduledTaskApproval` from the built-in
  tool name and the payload): the headline "Create scheduled task" or "Resume
  scheduled task", the schedule and time zone under it (a resume names the
  task first), and a two-line prompt preview. The footer counts the
  integrations and skills, which open popovers with the items, across from
  "Create" or "Resume" and "Reject"; a resume card also links to the task
  page. An empty list has no count, and a list that the server could not
  read (`null`) shows a load error. The card offers no approval for the chat. Any other request shows as the generic payload. Every request that waits
  for the user, approval or question, shows in the requests dock, on one shell
  (`sections/approvals/RequestCard.tsx`: a header that folds the details, open at first, and footer buttons), above the
  input bar and its model selector row (`sections/chat/ToolRequestsDock.tsx`,
  rendered by `views/AppPage.tsx`, also above `SubagentBar` in the subagent
  view, and by the extension page `app/nrf/NRFPage.tsx`): the requests of every reply of the chat, of their background
  subagents and of multi-model answers, newest first. Offers (`kind: "offer"`
  in `readToolRequests`, which pause nothing: connect cards, and browser
  switch cards, whose question has `browser_switch` set, whose `question` is
  the reason, and whose "Switch" answer makes the server change the chat's
  Chrome switch, after which the card rereads the chat's Chrome state and
  drops a saved choice for the other browser via `useOffer` in `lib/chat/hooks.ts` —
  `lib/timeline/chat/message/messageComponents/ToolConnectCard.tsx`;
  the server keeps one open connect card per app and the
  stream ends the one that a new offer supersedes, also when an earlier
  response holds it, since a question's resolution on any response of the
  branch counts) show only while
  no approval or question waits, so a request that pauses the turn always takes
  the dock's place over a card, and stepping stays among those requests. One selector decides
  where each request is (`lib/chat/toolApprovals.ts:toolRequestState`, from
  the packets and this client's local decisions): `waiting`, `decided`
  (this client decided or answered, the resolution has not arrived) or
  `ended` with the reason its call did not run. The dock, the steps, the
  timeline header (`lib/chat/hooks.ts:useAwaitingUser`), the activity
  panel, the sidebar run status (`lib/chat/runStatus.ts:liveRunStatus`) and
  the blocked-send nudge all read it, through `readWaitingToolRequests` or
  `useToolRequestStates`. A background agent's request waits in the dock and
  the activity panel, never on a step, in the header or as a blocked send.
  The dock shows one request at a time. With more than one request, a
  previous and a next button at the card's sides, and the Left and Right
  arrow keys while the focus is in the dock (not in a text field; under RTL
  each key steps to the button on its side), step through them; the card
  swaps in from that side and the focus moves to its title. A question
  card's unsent answers and page stay in `useToolRequestUi`
  (`questionDrafts`) while another request shows; an answer or the
  resolution drops them.
  A request that arrives never replaces the card on screen: it waits behind
  it, and a polite live region names the new request. A nudge (a blocked
  send or an activity panel row) shows the request that it points at. The
  requests that a chat's load brings are not new. With
  nothing on screen, the newest shows (`sections/chat/ToolRequestsDock.tsx:dockIndex`);
  each chat keeps its own selection, so another chat opens on its newest
  request. The dock, the activity panel, the composer's answers and the
  jump-to-latest reason share one read of the waiting requests
  (`lib/chat/hooks.ts:useWaitingToolRequests`).
  A decision or an answer moves to the next request; the focus moves to the
  next card's title (`data-request-title`, so Enter decides nothing), or to the input when none waits. A click whose
  press started on the previous card does not reach the next one. A long
  card scrolls inside its edge. Every card's one title line names who
  asks: "Onyx wants to run {headline}", with a background subagent's name
  (`agent_name` set) or a multi-model answer's model name in place of Onyx
  (`ApprovalCard` `requester`); a scheduled-task card reads "Onyx wants to
  create a scheduled task". A question card has no requester line: its title
  is the text of the question that its page shows. Every approval card
  (`sections/approvals/ApprovalCard.tsx`) puts Reject at the start of its
  footer and the approvals at the end: Approve once as a secondary button,
  then the broader approval (for this chat, or the rest of a command) as the
  primary one. A card without a broader approval makes Approve once primary.
  A scheduled-task card's summary sits above the decisions. The shared view has
  no dock.
  The transcript shows no approval or question cards and no records: the step
  of the call shows the request's state in place
  (`lib/chat/toolApprovals.ts:stepRequestState`, applied by
  `useStepPresentations` through the `RunStep` `note`). `RunStep` maps the status to the title in
  one place: a running step shows the running title, a done or failed step
  the done title, and a waiting or stopped step the call's name with no verb
  when it has one. One owner names it: `lib/chat/hooks.ts:useStepPresentations`
  takes the name from the call's own approval request, as the dock card
  names it ("{action} in {app}"), for every tool alike, and gives each step
  its status and note; `AgentTimeline` and the nested steps of
  `ResearchAgentRenderer` both read it. A step without such a request (a
  question, a call that the user stopped) keeps its running title. While the request waits, the step
  has the status `waiting` and the note "Waiting for your approval..." or
  "Waiting for your answer" (`sections/approvals/ApprovalStatus.tsx`; it
  turns blue while the dock shows that request); a decision moves the
  approval note out, and after an approval the call runs as usual. A call
  whose own request ended `rejected` is a stopped step with a red warning
  icon and no visible note (screen readers read "Not run: rejected"); one
  that ended `disabled` or `cancelled` is a stopped step with the note "Not
  run: blocked by policy" or "Not run: cancelled". A decision on a VM
  command's app request does not change the command's step. A code mode program's call shows its request on the
  call's own step, live and after a reload of a parked response
  ([[mcp-and-custom-tools#chat-approval-records-replay]]). A wait that no
  step shows keeps the run's waiting card. The request has no
  deadline. The user approves once, approves for the chat (except on a
  scheduled-task card), or rejects. A card
  with `can_approve_for_command` (an app request of a VM command,
  [[sandbox-egress-proxy#chat-command-approvals]]) offers "Approve for this
  command" (`ApprovalCard` `sessionScope="command"`, which sends
  `approve_command`) in place of the chat choice. Any card of a VM command's
  app request, also one that offers only approve once and reject, shows its
  `expires_at` deadline; it waits only while its call runs. A reconnect to the live stream
  buffer can send the request and its outcome again; a saved session does not
  rebuild it. A decision takes the request out of the dock at once (its local status in
  `useToolRequestUi`); the step's state then follows the resolution packet.
  A 409 or 404 means another client resolved the request: the card leaves
  with a short message, and the chat follows the running stream or loads its
  saved session once (`lib/chat/hooks.ts:useFollowUserInput`, `refused`).
  A code mode program's call that kept its request's ID shows its request at
  its own sub-turn, live and on reload. While the turn waits, its
  stream ends with
  `stop(awaiting_user)` and the chat goes idle. That stop pauses the
  answer: `processPackets` does not count it. No stop changes a card: the
  server sends `tool_approval_resolved` for every request that it ends, live
  and in replay, with `cancelled` when there is no decision. A step's state
  comes only from that outcome, or from this client's decision until the
  outcome arrives (`stepRequestState`). An `approved` outcome with
  `auto_approved` (the Auto Approve Model) arrives with its request; the
  call's step shows no trace of the approval. A
  continuation sends a resolution again live after its replay sent it; the
  read keeps one entry per `approval_id`. The decision response names the
  resume stream of a suspended answer in `continuation`
  (`lib/chat/hooks.ts:useToolApprovalDecision`, which `ToolApprovalCard` uses);
  for an answer that still runs it is null and the current reader keeps
  reading. The client does not decide which decision was the last: "Approve
  for this chat" can also approve sibling requests on the server. When
  `continuation` is set, `lib/chat/settleChatSession.ts:followChatStream`
  follows that stream from cursor 0 into the rows that its `response_ids`
  name, unless this browser already reads it (the send reader and every
  replay reader claim their stream, `claimStreamReader`) or those rows are
  not loaded. A claim also takes over the stream's answers: an older reader
  of an answer skips it (`writesAnswer`), even after the newer reader ends,
  and both the send reader and a
  replay reader merge their answers into the current tree. Without a `continuation`, an incognito chat waits for the next
  stream (`waitForChatResponseEnd`) and follows it. When none comes because
  the continuation already ended, the card refreshes the chat. An incognito
  chat has no server queue, but `useChatSessionQueue` still reads its status,
  so a background agent's request also refreshes it. An incognito refresh
  keeps local content: only answers whose saved copies hold approval
  requests take those copies, since only a chat that saves content can ask
  for approval. A loaded older answer outside the latest page that still
  shows a waiting request was resolved elsewhere, so the refresh reads it again
  from the page that ends at it (`fetchSettledChatSession` with
  `beforeMessageId`). A stream that ends
  with `stop(awaiting_user)` settles like any other: the status reads
  follow a new `current_stream` until the session is idle. After a 409 or
  404 decision, the card reads the status once and follows `current_stream`
  while the server processes it. A subagent's requests and resolutions
  arrive in the root reply that started it, at its `spawn_agent` or
  `send_message` card, through a load or a continuation's replay, never in a
  live stream. Each load records its `approvals_version` in the session
  store; in an idle chat `useChatSessionQueue` calls `refreshChatSession`
  when the status's version differs from the loaded one. The version is
  empty while the chat has no request, and a chat that this browser started
  compares against that empty version: a clean send keeps its streamed
  messages, and any request refreshes the chat. A decided agent
  request sets `has_active_subagents` until the agent finishes or waits
  again, so a decision on a subagent's card reads the status once; the
  status then polls while background work runs, and each version change
  refreshes the chat with the agent's later cards. A suspended turn has no Stop: the user decides each card. Stop shows only while the turn is live; the server then rejects every
  open request of the reply, and each call's step shows as rejected. A reload
  replays the request and the stop the same way.
  While a reply's own card waits, the timeline header reads "Waiting for your
  approval", also after a preamble and for parallel tool calls. The shared
  chat view sets `SharedChatContext` (`lib/chat/sharedChat.ts`) and has no dock, so
  its header and steps read "Waiting for the owner's approval" (or answer)
  instead. The server
  refuses new input with a 409 `APPROVAL_PENDING`; the client does not check
  first. On that 409 the composer keeps the draft, shows the reply's
  first waiting request in the dock, approval or question, shakes it and
  shows a toast that names what waits
  (`lib/chat/hooks.ts:useShowPendingRequest`). When the chat shows no such
  card, for example for a turn that another tab started, the saved session
  supplies it: a refused send's settlement loads it, and an idle chat
  refreshes. A subagent's card blocks no send.
  What each decision does is in [[mcp-and-custom-tools]].
- **The agent asks the user questions.** A question card
  (`ToolQuestionCard`) shows 1-4 questions, one per page; each offers its
  options in the model's order, recommended first, and an "Other" field
  for the user's own answer. A card with more than one question shows "Question N of M"
  and Back and Next buttons; the choices stay when the page changes, and
  picking an option does not change the page. For a single-select question
  the user picks one option (a radio group) or writes in Other; typing in
  Other clears the option and picking an option clears Other. A question
  with `multi_select` reads "Choose all that apply." and shows its options
  as checkboxes; the user toggles any of them and can also write in Other.
  The step joins several chosen options as a list. The user submits on the last page,
  where Submit replaces Next. Submit stays disabled, with a hint that
  names the unanswered questions, until each question has an answer.
  The form of an MCP server (`elicitation` on the request) names the
  server, shows its Markdown message with links as text, has up to 6
  options, no Other field, typed fields for text and numbers, defaults and
  optional questions, and a Decline button. A field shows its full title,
  and its description only when it says more (`description`, set by
  `tools/tool_implementations/mcp/elicitation.py`); the mobile card and the
  CLI do the same. A form waits on the step of the MCP call that asked,
  and that step (`CustomToolRenderer`) keeps a record of each form that
  the call asked, with its own outcome: each field with its value, a time in
  local time, or "Declined". The record
  (`lib/timeline/chat/renderers/question/QuestionRecord.tsx`) is shared with
  the question call's step.
  Waiting questions show in the requests dock with the approvals, the
  replies' own and their subagents' alike. A background subagent's card
  (`agent_name` set) names the subagent and takes answers only on the card;
  a foreground subagent's question has no `agent_name` and counts as the
  reply's own, so composer text can answer it. The question call is a step of the reply
  (`lib/timeline/chat/renderers/question/QuestionToolRenderer.tsx`):
  "Question" (or "N questions") with the note "Waiting for your answer" while
  it waits, then "Answered N questions", "Answered in the chat" or "Not
  answered"; it opens onto each question and its answer. A tool's own
  question (a connect request) waits on that tool's step. The packets,
  the answers route and the replay are in [[streaming-protocol]] and
  [[mcp-and-custom-tools]]. Questions share the approval reads and UI
  state in `lib/chat/toolApprovals.ts`: `readToolQuestions`
  (`lib/chat/toolQuestions.ts`) reads them
  with the same cache as `readToolApprovals`, `readWaitingToolRequests`
  lists both kinds on the selected branch, and `useToolRequestUi` holds
  the local statuses of both and the nudge. An answer takes the question out
  of the dock at once, and the card follows the continuation, or a 409 or
  404, exactly as an approval card does
  (`lib/chat/hooks.ts:useFollowUserInput`). While a question of the reply's
  own runs waits, the timeline header reads "Waiting for your answer"
  (`useAwaitingUser`). The options of a page are one radio
  group: one tab stop, arrow keys, Home and End move the choice. The
  composer and `useShowPendingRequest` read the waiting questions from
  `readWaitingToolRequests`, so a question that this client answered no
  longer waits for the user. While a question of a reply's own runs waits
  on the selected branch (a background subagent's question takes answers
  only on its card), text sent from the composer answers the waiting questions that the
  server names in `answered_question_request_ids` instead of
  starting a turn, also while a foreground part of the reply still runs
  (`useWaitingQuestionIds`, `useAnswerWithMessage`); the questions then
  show as answered until their resolution arrives. Stop stays next to the
  send button while the reply streams. An answer takes no files: with
  files attached, the composer holds the text and says why. The text
  leaves the composer and comes back if the server refuses it: a 409
  `APPROVAL_PENDING` nudges the reply's waiting approval in the dock,
  another 409 or a 404 takes the questions out of the dock, and any other refusal
  (a query-hook rejection, 413 for a long text) shows the server's reason
  in a toast. After the resolution, the question's step shows each card
  answer as "option (note)", "Answered in the chat", or "Not answered" for a
  question that a stop cancelled. A typed answer
  (`tool_question_resolved.message`) shows as the user's message bubble
  after the step, and later output follows it (`AgentMessage` splits the
  section there); a reload replays the same.
- **A user edits or regenerates** an earlier message. A switcher then moves
  between the versions, and the rest of the chat follows the chosen one. A
  reload shows the same version. Edit loads the message's text and files into
  the composer (`AppInputBarHandle.editMessage`) under an "Editing in the
  composer" banner, and sets the draft aside. Cancel, Escape or the send
  puts the draft back. The send resends with `messageIdToResend` and the
  composer's files; a kept file keeps its original descriptor.
- **A user sends one message to several models** and sees the answers side by
  side. They can pick one. If they send a follow-up without a pick, the chat
  continues from the answer they were looking at.
- **A user attaches files** by drag and drop, paste or the input bar. While
  files are dragged over the chat page, an overlay says "Drop files to
  attach" (`sections/input/FileDropOverlay.tsx`). If the
  active model has no vision support, an upload that contains an image is
  refused with a message, and none of its files attach.
- **A user reloads during an answer.** The buffered part appears at once,
  without animation, and the rest streams live. With several models, each
  answer gets its own part. If the stream drops while the run continues, the
  chat attaches again and later output, such as an approval request, still
  appears.
- **The model publishes files from its sandbox.** While a turn runs, its
  reply shows no file cards; the right panel and its toggle update live. When
  the turn ends (stopped and failed turns too), each file that the turn
  published shows as a download card after the answer, with its title (else
  its file name), type and size. A reply shows at most five
  cards of the chat's own files, then a "View all N files" button that opens
  the panel's Files list; a file of another chat, which that list leaves out,
  always shows as a card (`belongsToChat`, the chat ID from
  `PublishedFilesPanel`). A page without the panel shows every card. Every publish of one path in a chat is a version of one
  artifact (`artifact_id`, `version`). A click opens the card's version in
  its artifact's tab in the right panel; a page without the panel (NRF)
  opens it in the preview modal. Each card shows only its file; a later publish of the same path adds
  a card of its own. Cards that show one name also show their
  `display_path`, which the backend sends: relative to the chat's working
  directory, or the whole path outside it. The path shows under the title, before the type and size, in an
  LTR code span, and the type shows only for an extension of ASCII letters
  and digits. The timeline step lists the
  files that the call asked for and how it ended. Shared chats show the same
  cards.
- **Each page of the chat's sandbox browser is a tab of the right panel.**
  The page tabs sit together in the strip, at the place where the browser
  opened, with Files, Sources and the file tabs (display ID `browser:<page id>`; `RIGHT_PANEL_BROWSER_TAB` stands for the
  browser until the stream lists its pages). The browser service owns the
  page list and each viewer's selection: the `tabs` message's `selected`
  marks the active page tab, and a tab click sends `selectTab`, close sends
  `closeTab` (without a connection, close shuts the whole browser in the
  panel). The browser opens by itself when a live stream starts the
  agent's `browser_open` tool in the open chat, also on a followed
  continuation (`followChatSession`), but not on reload or replay,
  and from the strip's "+" menu (shown when
  `settings.chat_browser_available`), which sends `newTab`. Each time the
  panel opens on a chat whose browser is closed in the panel, a `resume`
  connect (`countRunningBrowserPages`) asks for the chat's pages without
  waking the VM or starting Chrome: if the running browser has pages, `resumeBrowser` opens
  the browser. It shows the browser when the user opened the panel and did
  not change the tab meanwhile; a panel that was already open, such as one
  that a reload restores, keeps its tab. It
  closes when the last page of a live browser closes. A page tab shows
  `SvgAgent` while the agent drives it (the `tabs` message's
  `controller`), else the globe. `ChatRightPanel` gets the stream
  and the page tabs from `useChatBrowserTabs`, which owns the stream
  (`useBrowserStream`) and the download and error toasts: its websocket
  (`/api/chat/sessions/{id}/browser/ws`, owner only) is open
  while the panel and the chat's browser are open. It authenticates with
  the session cookie. A page in a frame (`pageIsFramed`), such as the Chrome
  extension's side panel, may send no cookie on a websocket, so each of its
  connects sends a one-use token from `POST /api/voice/ws-token`
  (`fetchWebSocketToken`) instead. The api_server checks the viewer again
  by its session cookie when it has one, else by user ID. One view
  (`sections/chat/browser/`, ported from T3 Code) serves all page tabs; only
  the viewer that controls the tab can send input or navigate, and the
  service adds a missing URL scheme. Page dialogs and file choosers name
  the asking frame's origin when the service knows it. Close code 4403 shows the browser as
  off, 4404 and 4503 as unavailable with a retry; other drops reconnect,
  and six connects in a row that do not open stop with a retry. A
  page's download goes to the sandbox's `downloads/`, not to Files: its toast
  downloads it from `/api/chat/sessions/{id}/browser/downloads/{name}`. The
  admin switch is "Browser" on the chat preferences page
  (`browser_enabled`).
- **The activity menu shows the chat's use of the user's own Chrome.**
  `ChatActivity` reads `/api/chat/sessions/{id}/browser/chrome`
  (`useChromeBrowserState`, polled while a reply runs or the chat has
  access) and lists the agent's tab (`ChromeActivityRow`): its title, its
  site and "Chrome on your computer", a Show in Chrome button that posts
  `/browser/chrome/show` (the extension brings the tab and its window to the
  front), and Stop. Access that starts while the chat shows opens the menu.
  Onyx asks per site with the normal tool approval in the requests dock. A
  turn picks its browser when it starts (`backend/onyx/chat/process_message.py`),
  so a live `browser_open` start opens the sandbox's Browser tab only when the
  chat does not use Chrome (`lib/chat/browser/agentBrowser.ts` reads the
  chat's Chrome state), and while the chat uses Chrome the "+" menu offers no
  sandbox browser. A sandbox browser that was open before the access began
  stays until the next send starts a turn (`turnCount`, from the chat leaving
  `input`); then `ChatRightPanel` closes it.
  The agent can offer a browser change with `browser_switch` in a web chat.
  The dock shows `ToolBrowserSwitchCard` with the same priority as an app offer.
  The offer belongs to the latest reply and does not pause it. A card answer
  of Switch changes only this chat and starts a follow-up after the reply ends.
  Not now dismisses the offer. Site approval still applies.
  The Actions menu's "Your Chrome" switch (`ChromeSwitchLineItem`) is the
  chat's `ChatSession.use_chrome`, set with `PUT /browser/chrome`; off also
  ends access, and every stop (the activity menu, the popup, the debugging bar)
  turns it off. Every turn, queued ones too, reads it. A chat without one yet
  takes a grant it has or the default browser from Chat Preferences
  (`default_browser`) on its first turn. An automation run's chat never uses
  Chrome: the row is hidden there and `PUT /browser/chrome` refuses it. A new chat's flip waits in
  `useNewChatChrome`; `onSubmit` PUTs it once it creates the chat, and sends
  it as `browser` only if that PUT fails. Without a connected Chrome
  (`GET /chat/browser/chrome/installations`, which works before the chat
  exists), the row is disabled and shows a Chrome Web Store link instead of
  the switch; a switch that is on stays, so it can turn off. The extension
  side panel sends `chrome_context` (its window and tab, from
  `BROWSER_CONTEXT` messages) with each message.
- **A chat has a right panel, with a toggle at the far end of its header**
  (the same app chrome header for a shared chat), with or without published
  files. The toggle sits over the workspace's top end, so it stays at the
  same place over the header, the panel beside the page and a panel over it.
  The panel's controls keep out of its room
  (`--panel-toggle-reserve` in `app/globals.css`). The header keeps out of
  it only while the panel is closed; beside the open panel, which holds the
  toggle, the share button keeps only the header's padding. It has one label and
  `aria-expanded`, and it acts on what the user sees: on a shown panel it
  closes any tab, Sources too; on a hidden panel, also one whose stored state
  shows Sources that the page hides, it shows the last shown Files tab, else
  the Files list, whose empty state says that the chat has no files. The panel
  has no close button of its own. The right panel has a tab strip (Files,
  Sources, the browser's pages and a closable tab per opened file), a URL bar, and the active
  tab's content. The URL bar of a Files tab has a refresh button after its search field, which
  loads the chat's file list again
  (`lib/chat/pagedSession.ts:reloadChatPublishedFiles`, the latest page of
  `get-chat-session`, which has the server's list; a shared chat reads its
  `is_shared` page). An open file's tab keeps showing its file; the list shows
  the newer publishes. Every load of a chat page takes a sequence as its fetch
  starts (`lib/chat/publishedFiles.ts:startChatLoad`), and a load's list
  replaces the chat's list only when no load that started later gave it, so an
  older load never overwrites a newer list. The button is off while the reload
  runs, and a failure shows a toast. Settlement runs the same reload when a
  settled stream's answers hold a finished `library_manage_library` or
  `artifact` call (a `custom_tool_delta`), whose changes send no file packets,
  unless it loaded the saved history. A file tab's URL bar shows the file's
  path, then the preview's actions: source toggle, copy and download. It
  opens at half the page; the user drags its edge, or uses the arrow keys on
  the edge, to resize it. A reload keeps each chat's panel: its width, size,
  open tabs, active tab, history and the answer that Sources shows, but not the browser's pages, which come
  back from the browser (`resumeBrowser`). A stored active tab that is not
  restored, such as the browser, gives way to another tab. A
  button expands it over the whole page and back. A page too narrow for both
  the chat and the panel shows the panel over the page, without the size
  button. A panel over the page covers only the page column,
  not the sidebar, and the page under it cannot be focused. A new approval
  or question of the chat closes a panel that covers a narrow page, so the
  dock's card shows; requests that wait when the user opens the panel do not
  close it (`CloseOnNewRequest`). Every tab, Files,
  Sources and the browser too, opens at the end of the strip, in the order
  that it opened. The browser's page tabs stay together in the browser's
  place, so a later page does not open at the end. Files and Sources each have at most one tab, which
  stays while other tabs show; opening it again shows that tab in place. A citation's Sources control opens the panel on Sources. The
  Files tab shows output tiles for the files published in the chat,
  on every branch, also by answers that are not loaded and by subagents: one
  tile per artifact, its newest version, newest artifact first (a new
  version keeps its artifact's place), with its title or else its
  name, and a search in the URL bar. A text, markdown or CSV tile up to 256 KB
  shows the start of its file, scaled down, and an SVG tile draws its image
  from the same text, once it nears the view
  (`SWR_KEYS.chatFileTileText`), read through the preview's bounded
  `loadChatFilePreview`; it loads at most once per file and session,
  and a failure is kept as well, so a failed tile does not fetch its file
  again. A PDF, PowerPoint or Word tile shows the JPEG of its first page that
  the server drew when the file was published (`thumbnail_file_id`, lazy), and
  its icon when it has none or the image fails. Other tiles show an image
  thumbnail or the file's icon. The first time the panel shows Files, by
  any route, every listed file counts as seen; a file published later shows
  a new-file marker until the panel shows it, also as a new version
  in its open tab. Several files can be open at once; tabs switch
  with a click or the arrow keys, reorder by drag or Alt+arrow among the
  file tabs (on a touch screen, a swipe scrolls the strip and a press and
  hold starts the drag), and closing
  the active tab returns to the Files list, file tab or document tab used
  before it, else to its
  neighbor; with no tab left, the panel closes. Files, Sources and the
  browser close with their close buttons but cannot move, and a file tab
  cannot drop on them. File
  tabs of one shown name show their paths. An artifact has one tab, which
  follows its newest version: a reload's list or a live publish of a newer
  version updates an open tab. A card of an older version, or an artifact
  link that names a version, pins the tab to that version, labelled "v{version} of {latest}"; the newest version has no
  label. A tab's name comes from the list, so a reload after a rename
  updates it, also on a pinned tab. The five most recent file viewers stay
  mounted, so switching back does not load the file again; a hidden one
  leaves layout (`content-visibility: hidden`). During a drag of the panel's
  edge, the content follows the width live, under an overlay
  so the pointer hovers nothing in it. A file tab and
  the preview modal show a file the same way: markdown as a document, a CSV
  or workbook as a grid with a sheet bar, a PDF one page at a time with page
  thumbnails and zoom (each thumbnail in its page's shape), a PowerPoint deck
  or a Word file in the same PDF view, from the PDF that the server converts
  it to, an image fit to the
  panel, HTML as its page in a sandboxed frame, SVG as an image, and code,
  data and text as highlighted source with line numbers (plain text wraps
  instead, on the page background). Markdown, CSV, HTML and SVG have a "Show source" button that becomes "Show preview" (an eye) on the source. The PDF view
  has a toolbar and a resizable thumbnail column
  (`sections/file-preview/PreviewControls.tsx`). The column is one tab stop,
  the current page, and the arrow keys move it, with focus. A
  preview under 480 px wide, as on a phone, starts with the column hidden:
  `lib/filePreview/hooks.ts:useThumbnailColumn` measures the row that holds
  the column and the page when it mounts, before the first paint, then
  follows its width until the user toggles the column. The modal shows
  the counts, copy, download and source toggle over the content's bottom. In
  the panel, the visible file's actions move to the URL bar's row through
  `PreviewActionsSlotContext` (`sections/file-preview/FloatingFooter.tsx`);
  the counts and an image's actual-size toggle stay at the bottom. A loader shows only when a load takes over 300 ms;
  for a Word or PowerPoint file it also says, in a live region, that the
  preview is being prepared, because the first conversion can take a while.
  A file over its format's limit (5 MB of text, 100 MB for a PDF), a legacy
  `.ppt` and other types show one card with a download instead. So does a
  failed load, with a retry, a Word or PowerPoint file that the server cannot
  convert (its own "No preview for this file" copy), and a PDF or image that
  does not render, such as a HEIC image.
  Closing the panel
  keeps its tabs, so reopening it, or coming back to the chat, restores them.
  A closed panel cannot be focused, and closing it returns focus to the
  control that opened it, or that last switched it from outside the panel,
  also when the panel covered the page.
  Escape leaves full
  screen first, before a run's Escape stops the run; a narrow page has no
  full screen, so Escape skips that step. Then it closes the active file's
  tab, back on its tile, or on the Files tab for a file without one, or the
  active document's tab, then closes the panel. Multi-model turns have no sandbox, so they publish no files.
- **A user interacts with an answer.** For a turn with rich answers ([[context-assembly]]), the root agent's system
  prompt has a `# Interactive Answer Cards` section (`backend/onyx/prompts/answer_cards.md`,
  about 700 tokens, in the cached prefix). The [[mobile-app]] draws each closed card with this
  renderer in a WebView: `web/src/lib/widgets/dil-frame.tsx`, built by `web/tools/dilFrame.ts` into
  `/widget-libs/dil-frame.js`, runs compute with `@onyx-ai/dil/inlineComputeClient` because the
  frame's policy blocks workers; only that document's policy allows WebAssembly.
  `web/src/lib/answerText/interactive/answerCardPrompt.test.ts` parses the file's example card.
  `remarkMermaidFences` marks ```` ```dil ````
  fences and `AnswerCodeBlock` loads `DilAnswer` for streamed or saved cards. The language lives
  in the `web/lib/dil/` package, imported as `@onyx-ai/dil/<module>`; it imports nothing from
  Onyx and holds its own coverage floor (`bun run test:dil`). `createDilParser`
  reuses the completed prefix and `evaluateDil` resolves a bounded subset of JavaScript expressions
  against local state. A closed card with a compute block runs it in a fresh QuickJS context in a
  Web Worker (`web/lib/dil/src/computeClient.ts`) with scalar inputs, and the runtime validates the JSON result.
  Charts (`web/src/lib/answerText/interactive/AnswerChart.tsx`,
  `web/src/lib/answerText/interactive/Plot.tsx`) support column, line, area, stack, histogram, dot (numeric
  labels give an x scale) and waterfall series, one right axis with its own unit, and `min`/`max`
  for a fixed y range. A waterfall's last value equal to the running total draws as the end bar.
  The chart shares the selected range and series across the table and CSV export. `<heatmap>`,
  `<gantt>`, `<funnel>` and `<donut>` (`<pie>` without a hole; a chart with a `pie` or `donut`
  series also draws as one) each draw as one component, because `evaluateDil` stops a card at 960
  components. The runtime accepts common model variants instead of failing: an unknown series type
  draws as columns, a compute block without `return` returns its top-level constants, a `{@body}`
  with a top-level `return` runs as a compute block, `{@each}`, `{#for x in xs}`, keyed and
  destructured loops act as `{#each}`, and expressions can read `inputs.<id>`. A drag handle whose
  `cx` is a formula of its value, or an arrow handler such as `dragX={(x) => setN(f(x))}`, maps
  pointer position back to the value through a linear fit. A shape takes `onClick`
  and `onHover`. drawingProps drops unknown SVG presentation attributes and a harmless `style`
  (a cursor or a size); any other `style`, event, `href` or `src` attribute fails the card. The
  renderer hides a USD chart that looks off by 1,000× against the parent question. Playback
  advances timelines with requestAnimationFrame. `web/src/lib/answerText/interactive/state.ts` keeps control values for the mounted answer across Markdown updates; reload
  resets them. `<input>` (text, number, date), `<toggle>` and the other controls make a form; a
  `<button send={text}>` sends the text as the user's next message through `WidgetSendContext`
  (`web/src/lib/answerText/interactive/SendButton.tsx`), and is off while the card streams and in
  a view with no composer. In the mobile frame it uses the bridge's `sendPrompt`. An interrupted or invalid card shows a notice with its source.
- **A user reads a diagram in an answer.** A closed ```` ```mermaid ````
  fence renders as a diagram in an Opal `DiagramPanel` (`lib/answerText/mermaidBlock.tsx`),
  in every view built on `lib/answerText/remarkPlugins.ts:markdownRemarkPlugins`:
  answers, deep research reports, markdown file previews and `MinimalMarkdown`.
  A plugin list never names the same plugin twice, because unified merges
  the second options into the first object; a view that needs other math
  options builds its own list with `markdownRemarkPlugins(...)`. `remarkMermaidFences` is the one
  place that decides a fence is Mermaid (its parsed language, so
  `mermaid:flow.mmd` and `flow.mermaid` count) and whether a closing fence
  ended it (from remark's own node); `AnswerCodeBlock` and find in chat read
  its `data-mermaid` state. An open fence stays code in the same panel and
  switches once when it closes. A diagram renders only near the view (in the
  chat, through the transcript's `observeNearViewport`). The header toggles
  the source, copies it, and opens the large view
  (`lib/answerText/mermaidViewer.tsx`), also by a click on the diagram, with
  pan, zoom (wheel, pinch, buttons, + / - / 0, arrow keys) and Download SVG;
  it opens no smaller than the inline diagram. `lib/answerText/mermaid.ts`
  imports `mermaid` on first use, renders one diagram per task with a time
  limit (a render that runs out of time is not cached), keeps `%%{init}%%`
  from changing security, HTML labels, theme or CSS, drops a diagram that
  needs HTML labels (it shows as code with a notice), sanitizes the SVG
  (DOMPurify, no outside links), keeps only CSS rules scoped to the diagram
  (`scopedDiagramCss`), and keeps the 64 most recently requested renders by
  source and theme; the cache empties when the interface font changes.
  `lib/answerText/mermaidTheme.ts` maps the design tokens and the panel
  surface (`--answer-code-surface` in `lib/answerText/styles.css`) to the
  Mermaid theme. Message copy keeps the source as a code block. In a turn of an Onyx chat
  session, the default system prompt's
  `{{DIAGRAM_GUIDANCE}}` (`backend/onyx/prompts/chat_prompts.py`) tells the
  model that Mermaid blocks render; turns of another surface (`backend/onyx/server/query_and_chat/models.py:OTHER_SURFACE_ORIGINS`)
  omit this guidance. The [[mobile-app]] renders closed top-level Mermaid
  and `dil` fences in a WebView. Nested fences and open Mermaid fences stay in Markdown; an open `dil`
  fence shows `Drawing` while the answer streams. If a
  diagram or a card fails to render, the app shows its source.
- **A user sees a visual in a saved chat.** Models no longer draw these: they write answer cards. A saved `show_widget` call has
  no timeline step: `ProcessorState.steplessGroupKeys` keeps
  its group out of `toolTurnGroups`, and its visual is placed by its turn
  (`ProcessorState.placedOutputs`), between the text before and after it.
  `sections/chat/WidgetCard.tsx` draws it on the page background at the
  column's width, in `<iframe srcdoc sandbox="allow-scripts" csp=…>`. This server
  sends only finished calls. An older server, which the mobile app can use, streams the arguments
  (`tool_call_argument_delta` with `tool_type: "show_widget"`), and such a card mounts at once with an empty live document
  and posts `render` messages: `web/lib/shared/src/widgets/document.ts:partialWidgetMarkup`
  (no scripts, no unclosed last tag), and the full code once
  `show_widget_start` has `complete: true`. The bridge morphs the body with
  morphdom (new elements fade in) and runs the scripts once, in order, on the
  final render. Other cards mount near the view (the transcript's
  `observeNearViewport`) with their code in the document; a stopped or failed
  call keeps its markup without scripts and a quiet notice.
  `web/lib/shared/src/widgets/document.ts` builds the document for both clients.
  The prologue sets the CSP and theme variables, loads `/widget-libs/frame.js`
  and starts the bridge before it writes the visual's code. The runtime
  installs the styles from `lib/widgets/baseStyle.ts` and the bridge from
  `lib/widgets/bridge.ts`. `lib/widgets/guidance.test.ts` checks the helper
  classes against the `artifact` skill's guide, and `lib/widgets/savedVisuals.test.ts` those that saved visuals use. A published artifact's frame adds `PAGE_STYLE` of the
  same file, the page look that the `artifact` skill teaches, and there
  the bridge runs `role="tab"` buttons and sets the page's chart defaults.
  A saved visual gets neither. After each render the bridge lays out diagrams: it centers node
  texts, routes `.edge` paths named by `data-from`/`data-to` (and any edge
  through a box that is not one of its ends) around the boxes with
  orthogonal segments, keeps edge labels clear of boxes, edges and
  arrowheads, and fits the `viewBox` to the content on the final render.
  For compatibility with Claude models the frame also takes common names:
  CSS variable aliases and `data-mode`, SVG classes (`t`, `ts`, `th`, `box`,
  `arr`, `leader`, `c-*` ramps), `.elicit-*` forms that send their answers
  without a script, Chart.js and D3 CDN script tags
  (`web/lib/shared/src/widgets/document.ts:compatibleWidgetCode`), Tabler `ti` icons, a
  global `sendPrompt`, and `openLink` or web link clicks, which the card
  opens only after the user confirms them.
  The bridge adds the `#onyx-arrow` marker outside the body, and
  resolves `var()` and `color-mix()` colours that a canvas takes through a
  probe element, cached per theme.
  The bridge holds a per-frame secret in its closure and removes its own
  element; `lib/widgets/messages.ts:parseWidgetMessage` accepts only messages
  from that frame, origin `"null"`, with the secret, in a known shape. The
  bridge says `alive` each second and `leaving` on `pagehide`/`beforeunload`;
  `leaving`, 5 s without `alive` on a visible page, or two documents without
  `ready` in 5 s each remove the frame with a quiet notice. A runtime error
  shows a generic notice. A theme change posts `theme`; the bridge's
  `onyx.applyChartTheme(Chart)` themes Chart.js with CSS colours, so a
  theme change only clears the colour cache and updates each chart. A chart
  in a `.card` with 1–40 labels gets a chart/table switch (`onyxTable`
  plugin; `options.plugins.onyxTable: false` opts out). The table lies over
  the chart's box and scrolls in it, so the switch changes no height. A
  dataset's `endLabel` is a text that the `onyxEndLabel` plugin draws at
  its last point. A
  visual's `sendPrompt` sends once per trusted pointer or key action in the
  frame (the bridge keeps that state), and the page accepts it only while the
  frame has focus and the page's user activation is active, at most once a
  second, with invisible characters removed and blank runs collapsed,
  through `lib/widgets/sendContext.ts:WidgetSendContext`, which `views/AppPage.tsx` and the extension's
  `app/nrf/NRFPage.tsx` provide from
  `web/src/lib/chat/submitUserText.ts:useWidgetSend`, a stable callback over
  `useSubmitUserText`, the entry the composer also uses (answer a waiting question, send, or queue). It sends with
  `OnSubmitProps.returnTo`, so the composer's draft stays; a refused send
  shows a notice with Retry. Shared chats provide no context, so their visuals
  send nothing. Colours come from `web/lib/shared/src/widgets/answerPalette.ts`, which
  Mermaid's theme also reads. The guide call (`widget_guide_start`) is a
  silent setup call: its group is in `steplessGroupKeys` too, so the
  timeline shows nothing for it. `web/tools/prepare-public-assets.cjs` builds the runtime
  for both clients and two bundles for mobile: diagrams (`/widget-libs/mermaid-frame.js`) and answer cards
  (`/widget-libs/dil-frame.js`). It copies the
  Chart.js, D3 and morphdom UMD builds into the gitignored `/widget-libs/`
  folder of the web app's public files before `dev` and `build`;
  `next.config.js` serves the font files with `Access-Control-Allow-Origin: *`
  so the frame can load them.
- **A user rates, copies or shares an answer.** Copy renders rich text from the answer Markdown
  so code and tables keep their structure without chat controls. Its plain text
  uses tabs between table cells so a spreadsheet keeps the columns. Each answer table
  also has its own copy button, which writes HTML with links and full source
  names (`lib/timeline/chat/message/tableCopyUtils.ts`). Copy buttons and the
  Share modal's Copy Link show no success toast: the button's check is the
  confirmation; a failure still shows a toast. A share link opens a
  read-only copy. The page needs a session, so a visitor with none goes to
  sign-in.
- **A user reads a shared chat**
  (`/app?sharedChatId={id}`: `AppChrome` mounts `views/SharedAppPageLoader.tsx`
  for this query and hides the kept chat page. The loader reads the chat on
  the client with SWR, as links within /app only rewrite the query, and
  renders `views/SharedAppPage.tsx`; `next.config.js` redirects the old
  `/app/shared/{id}`). The tab reads
  `{chat title} (shared) | {app name}` (`useSharedChatDocumentTitle`). The sidebar lists the
  shared chats opened in this page load in a Shared section between Projects
  and Recents (`useOpenedSharedChats` in `lib/chat/sharedChat.ts`, in memory
  only: the server keeps no list of the chats shared with a user). Its rows
  (`sections/sidebar/SharedChatButton.tsx`) show the
  time, a mark while unread and a menu to copy the link, mark and export. Each
  row polls `GET /chat/chat-session/{id}/shared-status` (any reader of a public
  shared chat; running or not, the last update time and the newest message's id): its title shimmers
  while the owner's answer runs, and a chat that is not open becomes unread
  when it gets a message, an answer is regenerated or its answer ends (`observe` in
  `lib/chat/sharedChat.ts`). Opening the chat clears the mark. The rows are not
  drop targets. When the owner makes the chat private, the status read
  answers `SESSION_NOT_FOUND`: the row goes and the open page reads again
  and shows its not-found state. The shared read answers a private, deleted
  or missing chat with the same 404, so a reader cannot tell which. A reader
  also sees the chat's background agents: the header's activity menu lists
  them (no requests, files, Chrome or Stop, which are the owner's), and one
  opens in the page as `SubagentView` (`?subagent=`). The agents list, an
  agent's history and its stream take `is_shared` like `get-chat-session`,
  with the same redaction and the stream's access recheck; the hooks add it
  when the URL's shared chat is the session they read. The app chrome's header
  shows `Shared / {chat title}`, then "Shared on {date} by {owner}" on a wide
  screen, and at its end the owner's share menu for a reader: Copy Link and the
  exports, read from the shared copy. The page portals `TitleCrumbs`
  (`layouts/chromes/TitleCrumbs.tsx`, also the chat title's renderer) into the
  header's `headerTitleSlot` (`layouts/chromes/AppWorkspace.tsx`). The
  composer is `sections/input/ReadOnlyComposer.tsx`: the `/app` model row
  (`MultiModelSelector`, `disabled`, showing the latest answer's model or the
  chat's) and `AppInputBar`, under Start New Session. Its model and tool state
  are its own, so the kept chat page's stay as they were. A `disabled`
  `AppInputBar` shows the bar under a mask, makes its contents `inert`, hides
  the key hints, and does not read or write the shared attachment list or the
  chat's draft, so it leaves the kept chat page's composer as it was. `/app`
  passes `disabled` while the composer is locked (no provider, onboarding, the
  playground's read-only week). The message list is
  `sections/chat/ChatUI.tsx`, the same component as `/app`: the page passes a
  `ChatViewSource` (its messages, tree and chat state from
  `useSharedChatSession`) in place of the chat store, and no owner actions.
  The page wraps itself in `SharedChatContext` (`lib/chat/sharedChat.ts`),
  read by `lib/chat/hooks.ts:useIsSharedChat`. Under it `MessageToolbar` hides
  feedback and regenerate and shows the answer's own model, `HumanMessage`
  hides edit and its version switch, `AgentMessage` hides its version switch,
  `MultiModelResponseView` is read-only (equal-width panels, no pick),
  `ErrorBanner` hides retry, and approval requests and questions read "Waiting
  for the owner". Copy, read aloud, citations, Sources and Files work. The
  scroller keeps its place under `shared:{id}`, apart from the owner's view of
  the chat.
- **A user shares or exports a chat.** The header's share button opens a menu
  with **Share** and the two exports. Each chat's menu in the sidebar and on
  the project page has **Export As…** with the same formats
  (`web/src/lib/chat/hooks.ts:useChatExportMenu`). An export downloads the
  user and assistant turns as Markdown or plain text
  (`web/src/lib/chat/exportChatSession.ts`). The header hides the share menu in
  incognito.
- **A user deletes a chat** from its menu in the sidebar or on the project
  page; the header has no Delete. Deleting the open chat from the sidebar
  opens its project, or a new session when it has none
  (`web/src/sections/sidebar/ChatButton.tsx`).
- **The incognito start button** appears only on the new chat page when
  incognito is available and unlocked.
- **A user in incognito** cannot turn incognito on or off once the session
  exists, and answers show no rating buttons. The `/` picker lists no built-in skill. Leaving the chat, reloading or
  closing the tab ends it. If an explicit exit fails, an error shows and the user stays in
  the chat to retry.
- **When a send fails**, the partial answer stays and an error banner follows
  it. In a multi-model turn, only the failed panel shows the error. In a
  single-model send, a usage limit shows a banner with the reset time and no
  retry ([[rate-and-usage-limits]]).
- **After a failed answer**, the next message continues the conversation
  after it. The model sees the question and the saved partial answer. While
  the failed answer is the latest message, its banner offers **Retry**.
  It sends a new copy of the question as a sibling branch, and the failed turn
  moves to the hidden branch. After a later message, the banner has no
  **Retry**.
- **When the server rejects a send before it saves the question** (an HTTP
  error, a usage limit or a setup error, with no message IDs), nothing of the
  turn stays in the chat. The tree returns to its state before the send, the
  text goes back to the input bar, and the error shows below the chat with no
  **Retry**. A rejected regeneration keeps the earlier answer. A network
  failure without IDs can still have reached the server, so its turn stays in
  the tree. The next message follows the last saved message, so that turn
  becomes a hidden branch until saved history replaces it.
- **A developer who runs the web server in development** reaches the backend
  at `/api` on the web origin, streams included. A production web server
  answers that route with a 404 and a message that nginx must serve `/api`
  ([[#dev-api-proxy-only]]).

---

## Scope

This component owns:

- the `/app` page and its routes;
- the chat controllers: send, session load, feedback and multi-model;
- the per-session client store and the message tree;
- the client services that call the chat endpoints, and the stream reader;
- packet grouping and the timeline and answer renderers;
- the chat sections: input bar, sidebar, document sidebar and model selector;
- the incognito controls in the app chrome;
- first-run onboarding on the chat page, which uses the provider setup forms
  of [[llm-providers]];
- the development `/api` proxy route.

It owns the chat file previews.

Neighbours own the rest. [[streaming-protocol]] owns the packet vocabulary,
the enum mirrors, line framing and heartbeats. [[citations]] owns marker
resolution and the partial-link hiding inside the answer. [[core-chat-loop]]
owns the send, stop, resume and status endpoints, and [[chat-persistence]] the server
tree and replay. [[agents-personas]] owns `/app/customize/agents`. [[plugins]] owns the
plugins page and the tools popover, and [[mcp-and-custom-tools]] the MCP
connection prompt. [[desktop-widget-extensions]] owns the Chrome extension's
new-tab and side-panel pages and framed sign-in.

---

## Architecture

The actions menu (`web/src/lib/tools/components/ToolsPopover.tsx`) is one Opal `Dropdown`.
Internal Search sources and Integrations are views of it: a view takes the place of the
first list, and the Back button in its search field, or Escape, returns.

Component, styling, i18n and data fetching rules for this code are in
`web/AGENTS.md`. This document does not repeat them.

```
AppInputBar -> useChatController.onSubmit           web/src/hooks/useChatController.ts
  implicit multi-model pick (if needed)             PUT set-preferred-response
  optimistic user + assistant nodes in the tree
  updateCurrentMessageFIFO                          app/app/services/currentMessageFIFO.ts
    sendMessage -> handleSSEStream -> withoutHeartbeats   app/app/services/lib.tsx
    FIFO.acknowledged resolves with the stream and its rows from the ID line
  drain loop, one store update per animation frame
    updateSessionMessageTree(frozenSessionId, ...)
  settleChatSession                                 web/src/lib/chat/settleChatSession.ts
    await ack and reader -> reattach a lost running stream, or
    waitForChatResponseEnd -> follow next stream or release input
AgentMessage -> usePacketProcessor -> processPackets   timeline/hooks/packetProcessor.ts
  groups by (turn_index, tab_index); builds citationMap, documentMap, stop state
  tool groups -> timeline steps;  display groups -> answer
  RendererComponent -> findRenderer                 renderMessageComponent.tsx
```

**The store.** `web/src/app/app/stores/useChatSessionStore.ts` holds a `Map`
of session data keyed by session id, plus `currentSessionId`. Each session has
its own message tree, chat state, `AbortController`, `sendAcknowledged` and
`readerFinished` promises, and display state. The server queue and session
status live in SWR (see Pending input below); the store has no copy of either.
The `AbortController` identifies
the request that owns the session; late work from an older request checks it
and stops. A stream keeps writing to the session that started it
(`frozenSessionId`), so a user can switch chats while one streams. Chat states
beyond `input`, `loading` and `streaming` include `cancelling` (Stop sent),
`unconfirmed` (the client could not confirm execution status or load saved history) and
`uploading` (attachments upload). `onSubmit` ignores a send unless the state
is `input`. Pending messages use a separate endpoint. They name the target
response when the client knows its ID; otherwise the server targets the running
response. They allow no new attachments and need an explicit choice for a
multi-model turn.
Each `setCurrentSession` runs `cleanupOldSessions`, which keeps at most ten
sessions in memory. It drops only idle ones: not current, in `input`, and
known not to be incognito (or still empty). Pending messages live on the server. An incognito chat cannot be
rebuilt from the server, so the tab holds its only copy. A dropped chat loads
from the server again when the user opens it, so state kept only in the store
does not survive it. Navigation goes through
`web/lib/opal/src/navigation/hooks.ts:Navigation.go`: it writes the URL with the
history API first, so the tabs follow the click, then asks Next to render a new
route, with `PendingRoute` showing the URL's loader meanwhile. The loader starts
in the click's frame, so the page being left never stays on screen, and that
page keeps the URL that it had until its route is the URL's again. Within `/app`,
`web/src/lib/navigation/hooks.ts:AppPosition` changes only the query, which
`AppPage` renders itself, so writing the URL is the whole switch; in-app links
use its `linkTo*` props. `AppPage` mounts in `AppChrome` (`KeptAppPage`), not
in `/app`'s page, and the Chat sidebar stays mounted too: on another window both
are hidden, and `@opal/navigation`'s `KeptPage` gives the hidden chat the URL it
last showed, so it does not reset and the Chat tab shows it again without a new
render. There is one URL, the one that the click wrote:
`@opal/navigation`'s `usePathname`, `useSearchParams` and `useUrl` all read it
in the click's frame, and so does `useAppPosition`. So the rail, the sidebar,
a selected tab and a title follow a click with no choice to make. The route
that Next has rendered (`useRoutePathname`) is only for code that decides what
is mounted (`layouts/chromes/AppShell.tsx`), and a lint rule bans it elsewhere.
A URL in the admin panel is the `admin` position, so the app's chrome shows no
chat header for it. A sidebar chat row sits in
`CurrentUrl`, so it reads a new URL only while it is the current chat. Hiding
a kept page does not stop what acts outside its own box (a modal, a menu, a
portal, the right panel slot, a document hotkey such as `ChatFind`'s Cmd/Ctrl+F,
an effect that calls `go`, which a hidden page aims at the shown page's URL):
wrap those in `ShownOnly` or read `useKeptPageShown`, as `AppPage`,
`ChatActivity`, the sidebar rows and `useOpenArtifactFromUrl` do. A chat switch renders in the click's frame.
`lib/projects/providers.tsx:LastProject` gives a project's page its last
project while the provider loads the same one again.
In that frame, `useChatSessionController` makes a chat the store has loaded the
current one (`subscribeUrl`). For another chat, a sidebar row requests its page
when the pointer rests on it or presses it (`lib/chat/prefetch.ts`), and the
open takes that request. Only a document request for `/app` preloads chat data
(`lib/chat/preload.ts`). Next hides the RSC header from page code, so the
page checks `Sec-Fetch-Dest`. A preload during navigation can return an empty
chat when the client refreshes history after a tool asks a question.
A rule with `:has()` on a page container and `*` as
its target, or Tailwind's `group-has-*`, makes each DOM or focus change compute
the style of the whole page again; name the target (Opal `Hoverable`'s
`.hoverable-item`). Every message's toolbar is a
`MessageFooter` (`lib/timeline/chat/message/MessageFooter.tsx`), a
`Hoverable.Item` of its message's `Hoverable.Root group="message"`. A send from a new session makes its chat current
before the URL changes, so a switch to a new session in that gap writes no new
URL; `openNewSession` and `linkToNewSession` clear the current chat for that
case. `AppChrome`'s `PendingRoute` loader is
`web/src/layouts/chromes/AppChromeLoader.tsx:AppChromeLoader`, which picks the
URL's loader: the admin loader for an admin page, the loaders of the settings
pages, the automations list and the Customize lists, a blank view (or, with
`chatFrame`, the chat frame) for a view of `/app`, and else the page loader. `/app/loading.tsx` re-exports it, so the same
loader shows while Next commits the route. `AdminChrome`'s loader is
`web/src/layouts/chromes/AdminChromeLoader.tsx:AdminChromeLoader`: a page with
an entry in `ADMIN_ROUTES` shows its header at once over the page loader, with
the description, divider and width from `lib/adminNavLabels.tsx:useAdminRouteFrame`.
Keep that hook in step with the page's own header. A page gives
`SettingsLayouts.Root` its `loading` state, so the header shows at once and the
body arrives behind the page loader; it does not return a loader of its own
from inside the body.

**The message tree.** `app/app/services/messageTree.ts` mirrors the server tree:
nodes keyed by `nodeId`, each with `latestChildNodeId`.
`getLatestMessageChain` walks it to get what the page shows. On load,
`app/app/services/lib.tsx:processRawChatHistory` builds the tree from the
session response and its replay packets ([[chat-persistence]]). Refreshing the
latest page preserves loaded history that connects to that page, unless an
older loaded reply still shows a waiting approval request: the latest page holds
every such reply, so that history is stale and is dropped. Incognito
recovery checks execution status and retains local content. A saved
failure becomes an `error` node with `errorMessage`, `errorCode` and
`isRetryable` from `error_info`; `message` holds only answer text.
Unless it edits, regenerates or makes an implicit multi-model pick, `onSubmit`
puts a new message after the last chain node that has a `messageId`, a saved
failed response included, and sends that ID as `parent_message_id`. The local
parent and the server parent are the same node. When the server answers
without admitting the send (`CurrentMessageFIFO.acknowledged` resolves to
`null`) or the send fails before dispatch, `restoreTreeBeforeSend` removes the
send's nodes and restores the links of their parent. The error goes to the
session's `uncaughtError`, a `SessionError` with the error code and details.
The reader returns a rejected send’s error when it finishes. Completion and
Stop both read that result before releasing the input.
An automatic follow-up response has a hidden `agent_results` question node as
its parent. `ChatUI` keeps that node as an empty row, which takes no room but
stays the scroll anchor while the follow-up streams, also in the shared chat
view, which renders `ChatUI`. The subagent view skips it. The answer before it hides its footer. Checks that
look for the last `user` node skip it, and export omits it. A multi-model turn
is unresolved only while the chain tip's parent is its user message
(`web/src/lib/timeline/chat/message/multiModel.ts:getUnresolvedMultiModelTurn`), so a follow-up past it does not
reopen response selection.

**Packet processing.** `processPackets` is incremental. It processes only
packets past `nextPacketIndex` and keeps its state in a ref. It decides each
group's kind from the group's first tool or display packet, and keeps it: a
tool packet (`isToolPacket`), including image generation, makes a timeline
step. `MESSAGE_START` makes an answer group. Debug and control packets
that arrive first do not decide the kind. `buildGroupsFromKeys` drops a group with no packet in
`CONTENT_PACKET_TYPES_SET`. Citation and stop packets update state instead of
making their own step. Generated images accumulate across tool steps, unique
by file ID, and render once, inline right after the step that made them; a
visual, one per `show_widget` call, has no step and is placed by its turn
(`ProcessorState.placedOutputs`)
(`web/src/lib/timeline/chat/message/messageComponents/AgentMessage.tsx:buildSectionSegments`), as soon as they arrive. An image
ends its step's run, so a later step starts a new run card. Later tool
calls do not hide them. An image call does not mark the answer as final;
later search or image calls can continue the timeline. Published files work the same way: each
`publish_files_end` adds its files, unique by file ID, to
`ProcessorState.publishedFiles`, and
`AgentMessage` shows them after the answer of their section once the section
ends: the response stopped and its answer rendered (`isComplete`), or a later
section began (`buildSectionSegments` owns the placement)
(`sections/chat/PublishedFileCards.tsx`, which downloads from
`/api/chat/file/{file_id}`; a click calls `PublishedFilesPanelContext`'s
`openFile` and the view-all button its `showFiles`, which the chat page
(`CHAT_FILES_PANEL`) and the shared view provide; without one, the card opens
`PreviewModal` and every card shows). An artifact link in an answer
(`{WEB_DOMAIN}/app/artifacts/<artifact_id>[/v<N>]`, which the artifact tools
give the model; `lib/chat/publishedFiles.ts:parseArtifactLink`, any origin)
calls the same `openFile` with the file that `GET
/api/chat/artifacts/{artifact_id}?version=N` gives
(`lib/timeline/chat/message/MemoizedTextComponents.tsx:MemoizedLink`), also a file of
another chat, pinned to the version that the link names. A response that
arrives after the user switched chats, or after a later artifact link click, opens nothing. A modified or middle click, or a page without the panel, keeps
the link's new tab. The route `app/app/artifacts/[...link]`
(`sections/chat/ArtifactLinkPage.tsx`) resolves a link outside a chat by the
metadata route's `access`: the `owner` goes with `artifactId` and
`artifactVersion` to the owning chat, a `chat_reader` (a public share) to
the chat's shared view (`/app?sharedChatId={id}`), and `file_only` (a
version that a chat the user can read holds, such as a reader of another
chat whose replace added it; only a link with `/v<N>`) shows the file alone
with `PublishedFilePreview` and `DownloadButton`, with no chat. A response
that arrives after the user left the link's URL sends the user nowhere.
`lib/chat/hooks.ts:useOpenArtifactFromUrl` (on the chat page and the shared
view) opens the version once the chat has loaded, pinned when the URL names
a version, then drops the parameters. Any other user gets not-found. `parseArtifactLink` and the
backend's `parse_artifact_url` read the same example links
(`backend/tests/unit/onyx/tools/sandbox/artifact_links.json`).
A published artifact's own view at `/artifacts/{artifact_id}`, its share dialog and
comments panel, the list of shared pages, the Open as published artifact action of the
panel, the frame's calls for saved data and data requests, and the approval
card of a publish of data requests are in [[hosted-pages]] ("The web app").
The right panel (`sections/chat/ChatRightPanel.tsx`)
is built from the output-panel parts (`sections/output-panel/` and
`lib/outputPanel/`): the presentational parts,
the tab rules, and `sections/output-panel/PanelResize.tsx:useOutputPanelWorkspace`, which measures
the workspace, resizes the panel, makes the covered page inert after it moves
focus out, and restores a full panel on Escape. A file tab, a document tab and
`PreviewModal` show a file through `sections/file-preview/FilePreview.tsx:FilePreviewBody`,
with one renderer per format in `sections/file-preview/`. Each loads the file
with `lib/filePreview/hooks.ts:useChatFilePreview`, an SWR read that
`FilePreviewScope` scopes to the preview, so the file's bytes go and its
download stops when the preview closes, and that does not revalidate. A
file tab keys the scope by the shown file, so a tab that moves to another
version starts a new preview with fresh controls.
`FilePreviewBody` owns the card for a file that cannot show; a renderer only
reports that it failed. Its loader,
`lib/filePreview/loadChatFilePreview.ts:loadChatFilePreview`, reads
`/api/chat/file/{id}` once with the default cache mode. The response's name
and type pick the format (`lib/filePreview/format.ts:resolveFilePreviewFormat`).
A spreadsheet reads the server's parsed sheets (`?parsed=true`) instead of
the workbook. A Word or PowerPoint file reads its stored PDF (`?preview=pdf`);
on a 409 with error code `PREVIEW_NOT_READY` it asks the server to convert the
file in the owner's sandbox (POST `/{id}/preview`), and the PDF view shows the
result. The download stays the original file. Both responses read at most the
browser's PDF limit. A 422 with error code `PREVIEW_UNAVAILABLE` from either
call (no sandbox, a file over the server's limit, a failed conversion) shows
the download card without a retry; other failures keep the retry. A name in one
of these formats skips the request for the original. `lib/chat/svc.ts:fetchChatFile`
owns the method and URL of each form (`ChatFileVariant`). An image or an unsupported
file reads no body: the image loads from the file URL in an `<img>`. SVG loads as text, because the server
serves it as `application/octet-stream`, and renders from a `data:` URL. HTML
that does not run as a published artifact ([[hosted-pages]])
renders through `srcdoc` with an empty `sandbox`: an opaque origin with no
scripts, so it cannot reach Onyx's page, cookies or API, and the sandbox
refuses a meta refresh. A fixed prologue (`<!DOCTYPE html>` and a CSP meta)
that `sections/file-preview/FilePreview.tsx` puts before the file also sets
`script-src 'none'` and stops every network load: the page shows only its
inline styles and its `data:`/`blob:` images, fonts and media, so it cannot
send the file's contents to another site. Scripted or CDN parts do not show. Decision: this
policy is not loosened. Scripts run only for a published artifact, in the visual's
frame. Other scripted or CDN parts come back only with a real browser surface
for previews; the page's CSP applies too. Other bodies
are read up to the format's limit while they stream, because the server sends
no length. Text over 100,000 characters shows without highlighting, and
markdown over 200,000 shows as source. Nothing makes an object URL. PDF.js loads only for a PDF, from
the build's `/pdfjs/` assets, with `isEvalSupported` off.
Markdown shows raw HTML as text. Published files belong to the chat, not to a branch.
`lib/chat/publishedFiles.ts:chatPublishedFiles` owns the Files list: the
newest load's `published_files` (the newest version of each artifact, by
the artifact's first publish), then the files that packets published after
the loads, such as live publishes and an answer that resumes after an
approval, merged per artifact (`artifactKey`) into its highest version. A
file saved without `artifact_id` is its own one-version artifact. The
session's `loadedPublishedFiles` holds the list, the sequence of the load
that gave it, and the file IDs that the list covers: the files that the
loads' packets replayed, and the files that the chat's packets held when a
load with a list started (`addLoadedPublishedFiles`; every load and settle
applies the `ChatLoad` that it took as its fetch started, and an older page
adds its packets). A covered file that the list leaves out stays out: an
older version, a deleted file, a file saved without an artifact or one whose
object is missing. So a live publish on a message that a reload's page
leaves out does not come back after a delete. Without a list, the packets give all the
files. A version that the chat added to another chat's artifact (its
`chat_id` is that chat) stays out, as the list leaves it out; its reply
card shows it.
A shared chat has no live publishes, so its load's list alone gives its
files, until the panel's reload adds a newer page's list. A file tab (in `ChatRightPanelState.tabs`, keyed by
`rightPanelFileTab`, the artifact) keeps the file that it opened with and
whether it is pinned: both panel openers (`openPublishedFileInChat`, the
shared view's opener) build the action with `openCardFileAction`, which
pins it when an artifact link names the version (`pinVersion`) or the chat's
files hold a newer version (`newestVersion`). A card
saved without `artifact_id` whose file the list holds opens the listed
file, so the card and its tile share one tab. The panel shows a pinned tab's file, else the newest
version of its artifact, so a card always opens its own file, also one that
the list does not hold. A document tab (`ChatDocumentTab`, keyed by
`contentTabId` on the document ID) previews a chat file that the answer
cites or a question holds: the `openDocument` action adds it to `tabs` at
the end, as a file tab is, keeping only the document's ID, name and
`file_id`.
`ChatRightPanel` shows both content tab kinds with one
`sections/chat/PublishedFileViews.tsx:PublishedFilePreview`; a document's file ID comes
from `lib/search/utils.ts:documentFileId`, as in `PreviewModal`: the
document's `file_id` (kept in `search_doc`), else its ID without the
`FILE_CONNECTOR__` prefix for a citation saved without one. A document
tab's URL bar shows its name, with no search and no reload, and it names
the panel; only the Files list and file tabs mark the listed files seen. A background
subagent's files are not in the root stream; they appear at the next
latest-page load, for example when the turn that its results start settles.
Foreground subagent publishes stream nested in the root answer.
`lib/chat/hooks.ts:publishedFilesOf` builds a chat's files once per message
tree and loads, for the open chat and the shared view; `usePublishedFiles`
keeps them the same while their content does, and the panel and its views
are memoized, so a packet that changes no file or tab does not render the
panel.
`views/AppPage.tsx` puts a memoized `CurrentChatRightPanel` element in the
app shell's right slot, as the shared view places `ChatRightPanel`, with a
`SourcesPanel` inside a `SourcesSelectionContext` (the slot renders outside
the page, so the panel content carries its own provider). Both
always mount it, so a card opens its file also when the list holds no files;
closed, the panel takes no room. The panel draws its own toggle once the chat
has a session, and the header leaves room for it at its end
(`layouts/chromes/AppChrome.tsx`, for a chat and a shared chat). That room
is `--panel-toggle-reserve`, a registered property in `app/globals.css`: the
open panel sets it to zero on the page element, in the same frame as the
panel opens. The size button's `end-12` in
`sections/chat/ChatRightPanel.tsx` repeats its 48px initial value; change both
together. In the
DOM, the toggle follows what the user sees: a closed panel puts it in the
workspace's `panelToggleSlot`, before the page, and an open panel puts it
before its tabs. Closing gives focus back to it when the move or the panel
took focus. The
element changes only with its inputs (open, the Sources view, whether
Sources has content), so a packet, a search keystroke, a tab change or a
resize renders the panel and not the app chrome. Names that the model or the
sandbox chose show in their own text direction: the tab strip and the tiles
isolate them with `dir="auto"`, an older version's tab puts the name in a
`<bdi>` apart from its sentence, and the URL bar and a card show a path with
`dir="ltr"` (a card's path is an Opal code span). In the panel, cards and
Files search, a published file's shown name and path come only from
`lib/chat/publishedFiles.ts:publishedFileLabel` and `publishedFilePath`, which
strip bidi controls. The timeline step shows the sandbox path from the start
packet, stripped where it renders.

The panel's state and its transitions are one pure module,
`lib/chat/rightPanel.ts:rightPanelReducer`, which owns the tabs: the mode
(closed, medium or full), the open tabs in strip order (`tabs`: the Files
list, Sources, `RIGHT_PANEL_BROWSER_TAB`, each file tab with its file and
each document tab with its document), width, the Files search (`search`),
the Sources search (`sourcesSearch`) and seen files. All tabs follow the
shared tab rules (`lib/outputPanel/tabs.ts:openPanelTab`, `closePanelTab`);
the history holds only the Files list and content tabs (`isFilesTab`). The
browser's pages show as tabs in the
browser's place while `tabs` holds it (`openBrowser`; `closeTab` of
`RIGHT_PANEL_BROWSER_TAB` closes it), and `RIGHT_PANEL_BROWSER_TAB` is the
active tab while the browser shows. The page list and the selected page come
from the stream, not from this state; `useChatBrowserTabs` gives each page a
display tab ID `browser:<page id>`. `isFilesTab` excludes Sources and the
browser. The browser protocol
(`lib/chat/browser/types.ts`), the stream client and pure input mapping
(`lib/chat/browser/stream.ts`), and the view's state
(`lib/chat/browser/hooks.ts:useBrowserStream`, `useChatBrowserTabs`) match the
api_server's browser route. In dev, `next.config.js` rewrites the
websocket to the backend. A file that the panel shows
counts as seen
(`markSeen`); the first time the panel shows files after the chat loads,
the panel marks the listed files seen once (`initializeSeen`). The store keeps one state per
session and applies the reducer (`updateCurrentRightPanel`); the shared view
applies it with `useReducer`, and keeps its Sources answer in its own state.
`SourcesButton` and `SourcesPanel` read the store, or the
`SourcesSelectionContext` (`sections/chat/SourcesPanel.tsx`) that a page
without a store entry provides. The store keeps each chat's width, mode, tabs
without the browser, active tab, history and the Sources answer's message ID
(from `selectedNodeIdForDocDisplay`) in session storage
(`lib/outputPanel/preferences.ts`) on each change to them, except for an
incognito chat, which ends once left; a chat that is still loading stores
them once its load says it is not incognito (`initializeSession`). A new
session reads them back (`lib/chat/rightPanel.ts:parseStoredRightPanel`),
dropping malformed values; a stored active tab
that is not restored gives way to the last shown Files tab, else the first
tab, else a closed panel. A chat's load keeps the selected answer, matched by
message ID, when the loaded tree holds it, else selects the last message
(`hooks/useChatSessionController.ts`). Every load of a chat applies its approvals version and published
files in one place (`app/app/stores/useChatSessionStore.ts:applyLoadedSession`). The panel shows one tab at a time. A move
(`reorderTab`) names the tab that it drops on. The automatic close
(`hideSources`) closes the panel only when Sources is active. The panel lives
in the app shell's right slot.
`layouts/chromes/AppWorkspace.tsx` gives it the workspace row and the page
column; the open panel measures the row, so a width change renders the panel
and nothing else, and a covering panel makes the page column inert. A closed
panel does not watch the width; it measures again when it opens.
`ChatSidePanel`'s `reserve` keeps the medium width in the row's flow, and the
panel sits over the row's end: at the reserve's width at medium size, at the
row's full width (`100%`) when it covers. A change of size moves only the
panel's edge, never the page or the panel's position. Open, close and a
switch to or from covering the page slide the width at the sidebar's fold
duration. With a reserve, the content sits on the panel's end edge at the
reserve's width, so an open or close slide reveals it instead of laying it out
on each frame. While the panel covers the page, the content has the panel's
width, so a slide to or from covering lays it out as the width changes. A change
of the reserve alone, such as a window resize, applies in one frame. The panel
carries transition timing only while it slides, because
CSS `transition-property` defaults to `all`. The chat panel throws without the
workspace context.
In the panel, `sections/chat/SourcesPanel.tsx` gets no `onClose` and draws
no frame; for NRF it draws its frame and close button. It lists the selected
answer's cited documents in citation order (`getCitations` of its packets),
the other documents it found, and the files attached to its question, as
Opal `LineItemButton` rows. A row shows the source icon (a web result's site
favicon, `refresh-components/WebResultIcon.tsx:documentIcon`, one component
per host, which uses the timeline's `faviconIcon`: a private host gets the
globe and is never looked up), the title, a details line (the connector's name or
the site's host, the age of `updated_at`, and the first three `metadata`
entries), with none of the document's text; an attached file's row shows
its name. The details are a plain string,
not markdown, so an address or URL in them is no link inside the row's
button. On the Sources tab the panel's URL bar is the search; it matches
what a row shows (the title and the details line, from one
`documentDetails` helper) and an attached file's name. Two filter tiles under it filter by connector (a
multi-select over every connector of a document,
`lib/search/utils.ts:getDocumentSourceTypes`; web results count as one,
and only the shown answer's connectors apply) and by a time range on `updated_at`. The search and
filters live in the panel state (`sourcesSearch`, `sourcesConnectors`,
`sourcesUpdated`); they start over when the store selects another answer
(`updateSelectedNodeForDocDisplay` applies `resetSourcesFilters`), from the
Sources button, the message switcher or a new answer, and stay when Sources
closes and opens on the same answer. A source or time filter hides the attached
files. A row opens through
`lib/search/utils.ts:openDocument`: the link in a new tab, else, for a file,
the panel's opener. On the chat page (`presentInPanel` in
`views/AppPage.tsx`) and the shared view, that opener dispatches
`openDocument`, for Sources rows, inline citations, a question's attached
files, chat file links in an answer and a subagent's conversation. The project panel,
the input bar's attachments, the Search page and NRF's Sources panel open
`PreviewModal`.
An answer's Sources button
(`lib/timeline/chat/message/messageComponents/SourcesButton.tsx`) is an Opal `SelectButton` with the first
cited document's icon, else the first found one's; a click opens Sources on
that answer, or closes it when it shows that answer already; `aria-expanded` marks the answer whose sources the
panel shows and keeps that answer's footer shown. The answer footer
(`lib/timeline/chat/message/messageComponents/AgentMessage.tsx`) shows the toolbar, then the answer time, then the Sources button. The toolbar order is copy,
feedback, read aloud, then the read-only model label or the regenerate button.
In a shared chat (`useIsSharedChat`), or without an `llmManager` (a subagent's
view), the toolbar shows no feedback and no regenerate. Regenerate resends the question with the model selected in the
input bar (`llmManager.currentLlm`). Multi-model panels offer no regenerate.
`sections/chat/ChatSidePanel.tsx` is
the sliding panel frame: it returns focus to the opener on close. It records
the opener in a layout effect, before the covering panel's layout effect
moves focus to the panel toggle. The chat
page and the shared view use it only through `ChatRightPanel`; NRF uses it
directly for its Sources panel. Focus moves into the panel only when it opens from
outside (a card, a citation, the panel toggle); a card focuses the file's
preview, also when it opens another version of the shown artifact. A
tab-strip change keeps focus on the strip, and so does a new version that an
unpinned tab follows.

A group closes on its own parent-level `SECTION_END` or `ERROR`
(`lib/timeline/chat/packetHelpers.ts:isGroupEndPacket`,
shared by `isToolComplete` and the packet processor); a new `turn_index` or a
stop packet adds a parent-level `SECTION_END` to each open group. A stop
packet also ends each open nested call, because no packet follows it. A code
mode final delta with any status but `running` ends the open nested calls of
its group the same way: the backend sends no end packet for a call that the
cell's end cut off, so the call renders as stopped. A command whose
`exec_end` has `completion` `canceled` (Ctrl-C through `write_stdin`)
renders as Canceled. Parallel
tools share a `turn_index` and differ by `tab_index`. The child packets of a
subagent or a code mode program
carry the parent's key plus `sub_turn_index`, so they join the parent group,
and their `SECTION_END` or `ERROR` does not close it. A nested `MESSAGE_START`
does not start the answer.
The packet processor splits each group once
(`lib/timeline/chat/hooks/packetProcessor.ts:buildGroupsFromKeys`).
`GroupedPacket.packets` holds only the group's own packets. The step-kind checks
in `lib/timeline/chat/packetHelpers.ts`,
`findRenderer`, the header, and `isToolComplete` read only these, so a research
step with a nested search is a research step, not a search step.
`GroupedPacket.nestedCalls` holds the nested calls, made with
`lib/timeline/chat/packetHelpers.ts:nestedCallSnapshot`.
Each `NestedCall` holds one call's packets placed at parent level, so the tool's
own renderer reads it as a direct call. The snapshot reuses the object of each
unchanged call, so memoized renderers of finished calls do not redraw.
`ResearchAgentRenderer` draws each entry of `nestedCalls` with the renderer of its tool.
It has no row of its own. A nested call's row takes its status from
`lib/timeline/chat/transformers.ts:runStatus`, as a direct step's does. The
task row takes the agent's `runStatus` but never shows running, so it says
only that the agent failed or was stopped. The report row shows running until
the report is complete or the run stops.
After the answer starts, a tool packet of a group whose tool has not started
is a new tool call and sets `finalAnswerComing` back to false. The tool starts
with its first tool packet other than a pre-start packet
([[streaming-protocol]]), so a call whose
arguments streamed before the answer also counts when it starts. A later
packet of a started tool, such as a code mode closing record, joins its group,
and the answer stays shown. The stop packet sets `finalAnswerComing` again
when the latest display group is text, not a user message. Nothing follows the
stop, so the text of a step that ends the response with a tool call, such as
`wait_agent`, is the answer. A cancelled or failed turn shows its latest text
the same way, as its saved answer does. Live,
the closing record follows the answer. On replay, it follows its tab's section
end, before the answer's `message_start`. Both orders give the same groups.
The mobile app copies the group end and step-kind rules in
`mobile/src/chat/timeline/packetHelpers.ts` and
`mobile/src/chat/messageProcessor.ts` ([[mobile-app]]); change both. Its
`GroupedPacket.packets` also holds only the group's own packets. Mobile has
`nestedCalls` for code mode steps.

**Code mode steps.** Code mode runs behind the scenes: the timeline shows the
tool calls a program makes, not the program.
`lib/timeline/chat/transformers.ts:expandCodeModeSteps`
turns each nested call of a run or wait group into its own
step, drawn by that tool's renderer as a direct call would be. The packet
processor adds each nested packet to its call as the packet arrives, and after
each processed batch builds `GroupedPacket.nestedCalls` for each group with
`lib/timeline/chat/packetHelpers.ts:nestedCallSnapshot`.
It reuses the `NestedCall` object of each unchanged call, and
`expandCodeModeSteps` reuses the step it made for that object, so memoized
renderers of finished calls do not redraw. A call is its cell and
`sub_turn_index`, as `CodeModeRenderer` (`backend/onyx/chat/renderer.py`)
states, so the latest report replaces the earlier ones in place. Pacing
compares the last packet of each step, because a new report can have as many
packets as the old one. The program, its output, wait tool (`wait` or `poll`)
calls, yields and closing records have no step. Program failures and timeouts
also have no step. Each nested tool call shows its own outcome.
`expandCodeModeSteps` returns the steps and `codeModeWorking`
in one pass: a program runs from `code_mode_start` until a `code_mode_delta`
reports a status, and a running program whose cell has no running call sets
it. A yield (status `running`) ends the program's turn: the model acts next.
`useTimelineHeader` takes `codeModeWorking`, so the run header reads
"Working" while the program runs between calls.
The header names a step's activity from its own first packet; nested packets
do not decide it. A step with no activity of its own reads "Working". A
command step names its program (`web/src/lib/timeline/chat/commandProgramName.ts`, from T3 Code).
A reasoning step shows the title of its latest section, a line of only bold
text or a heading outside code blocks (`reasoningPreview`), or "Thinking" before the first title. Its own
step card shows this title while it streams and keeps it once done; without a title a done step reads "Thought". A title that opens the
reasoning is not repeated in the step's body (`reasoningBody`). The
collapsed run card shows this header while it works. Once done, its title
says what the run did by kind, in the order the run first did each ("Searched
the web, ran 2 commands", `runStepKind`), with the duration beside the step
count. A run with no step of a known kind reads "Worked for {duration}". The
title is the same after a stop: the answer's own notice says it stopped. Only the response's first run uses the response's start and
duration (`isFirstRun`); a later run times itself. Before
the first step, the response shows the cursor, not a run card. `TransformedStep.groupKey` keeps the packet group of a step,
so pacing still knows restored steps. The expanded timeline renders one list
keyed by step (a parallel group by its first step), not by position, because a
cell's new call can move later steps into another turn group. The rail
primitives, `RunStep` and that list (`TimelineSteps`) live in
`web/src/lib/timeline/`.
`web/src/lib/timeline/chat/transformers.ts:groupStepsByTurn` gives every
step its own group, in turn order. Concurrent calls of one program show as
sequential steps, not parallel tabs: on replay the backend emits each call's
packets one after another, and the saved calls have no start or end order, so
the client cannot tell which calls overlapped. Mobile mirrors these transforms
in its own module, `mobile/src/chat/timeline/transformers.ts`, so change both;
its tests mirror the web cases. Mobile processes all packets again on each
flush, so it does not reuse call or step objects.

**Resume.** `web/src/hooks/useChatSessionController.ts` loads the session.
A new chat stores the first turn before navigation. The session's `historyLoad`
controller identifies the only request that can apply history. A send or a
newer load cancels it. The loading indicator follows that controller.
When the response has `current_stream`, Stop can target that stream at
once. `current_stream` is a `ChatStream`: the stream ID and the
`response_ids` of the rows it writes, in model-index order. The stream ID is
not a message ID; a continuation after approvals gets a new one. A send's
acknowledgement gives the same shape. `lib/chat/settleChatSession.ts:prepareSavedChat`
turns the saved page and the local tree into the tree to show and the stream
to replay; load, `refreshChatSession` and `followChatStream` use it. Each row
keeps its `replay` position with the stream ID it belongs to.
`prepareSavedChat` keeps the local rows only when their `replay` belongs to
the same stream; other rows reset, and the stream replays from cursor 0.
`lib/chat/settleChatSession.ts:followChatSession` calls `resumeStream` with
the stream ID and that cursor. Live and resumed multi-model streams use the
same routing rule. An indexed packet goes to the answer at that position in
`response_ids`. The router drops packets with indices outside the list or
with non-integer indices. An unindexed stop goes to every answer. Other
unindexed packets go to the first answer. Resume publishes packets only at
each `StreamCursor` line, so the cursor
and the packets it covers are stored together
([[streaming-protocol#buffer-gap-ends-resume]]). It holds the backlog until
`replay_complete`, and marks it with `restoredPacketCount` so that
`AgentMessage` shows it without animation. `resumeStream` does not drop
heartbeats, so `followChatSession` drops `chat_heartbeat` itself, and the
`replay_end` marker of a continuation stream. A resumed
error packet turns its answer into an `error` node. The backend decides whether
queued input can run. When
the reader ends, it settles the session. `followChatSession` reads through
`lib/chat/settleChatSession.ts:readStreamBatches`, which owns the cursor
batches, the backlog restore, the model-index routing and the error rows, and
needs no chat store.

**Shared view live answer.** The shared view (`/app?sharedChatId={id}`) loads
its page on the server. When the owner's answer still runs, that page has a
`running` placeholder row ("Response was terminated...") and `current_stream`.
`lib/chat/hooks.ts:useSharedChatSession` shows the stream's rows reset by
`prepareSavedChat`, and `lib/chat/settleChatSession.ts:followSharedChat` reads the
stream with `readStreamBatches` and `resumeStream(..., { shared: true })`
(`resume-stream?is_shared=True`). Each live batch replaces the rows. When the
reader ends, it reads the shared page again with `fetchSettledChatSession`
(`cache: "no-store"`), and the saved page replaces the live rows once it
holds the stream's end. A turn without a stream to read, a 404, or a stream
that ended while the chat still runs polls the page every `CHAT_STATUS_POLL_MS`
until the chat is idle. A next stream, such as a continuation, is followed
the same way. The shared view does not watch for turns that start after its load.

When the user opens a session, it is fetched again when its state is
`input` or `unconfirmed`, or its `AbortController` is aborted. In the last two
cases the load recovers: it
merges the local tree into saved history (`preserveFailedMessages`, or
`app/app/services/messageTree.ts:restoreIncognitoMessages` for incognito,
which maps saved ids onto local nodes), resumes, and settles in `recovery`
mode. An `onSubmit` path that returns without settling must leave the session
in one of these states, or it stays busy.

**Settlement.** `web/src/lib/chat/settleChatSession.ts:settleChatSession` is
the only path back to the `input` state after a send, a Stop or a resume
([[#settle-before-input]]). It waits for the send acknowledgement and the
reader. If the reader ended without a stop or marked its answers
`streamLost`, settlement waits one poll interval and reads `/status`. When
the same stream still runs, it attaches a new reader to it through
`prepareSavedChat` and `followChatSession`: from the rows' `replay` cursor,
or from cursor 0 into reset rows when the send stream had no cursor. The store keeps the received rows until the replay publishes its first
batch, so an unavailable replay loses no output. Only a 404 from
`resume-stream` passes `streamUnavailable`; settlement then does not reattach
to that stream, because it has no buffer. A network error, a 5xx, a 429 or an
end before the first cursor reattaches after the next status read; a 401 or
403 surfaces through the failed status read. Otherwise
`lib/chat/sessionReadiness.ts:waitForChatResponseEnd` polls `/status`
until that response releases ownership, and returns the current stream of
the turn that owns the session next. A queued response can take ownership
without making the session idle; `refreshChatSession` loads the latest page
and `followChatSession` attaches to it. An incognito chat loads no history: it
follows a next stream whose answers it has, such as an approved answer's
continuation, with `followChatStream`, and waits through other turns. `refreshChatSession` runs only when no reader owns the session: when
settlement finds a next stream, or when a status read shows an idle chat a
running turn or a latest response outside its selected branch. Readiness polls write each
status into the SWR status cache, so `lib/chat/hooks.ts:useChatSessionQueue`
sees every status read; a changed `latest_response_id` also reloads the
pending list.
Overlapping calls from one session owner share one in-flight refresh; a newer
owner starts its own. A refresh drops its result if a new send replaced the
session's `AbortController`, or a reader such as a continuation took the
session (`readerFinished`). Refresh and
settlement merge saved pages through one function that keeps local failed
turns and remaps the selected response.
After a resume, a Stop, an error or a failed save it also reloads saved
history. `preserveFailedMessages` keeps a local error unless the saved row's
`response_status` is `complete`, `limit`, `cancelled` or `suspended` (text
or files when the field is absent), so a parked answer shows its saved
waiting requests. It keeps the local `streamLost` mark only while the saved
row is `running`. After a clean send, the streamed tree stays. Settlement
never reloads the whole history of an incognito session, in either record
mode. On a reload or recovery, each answer of the latest turn
(`getLatestTurn`) that lost its stream, and each answer of a named stream
that this browser could not read (it ended first, or its resume failed
before its first batch with content), takes its saved copy if the
server parked it or the saved copy asked for approval (`savedAnswers`; only a
chat that saves content parks an answer or asks).
Each other lost answer gets a stop packet if it has none, and loses its
`streamLost` mark. A failed or timed-out (10 s) readiness request sets `unconfirmed`.
A newly active stream during reload transfers to the same replay reader. Recovery comes
from the input bar's manual check or from loading the session again (see
Resume).

**Pending input.** `lib/chat/hooks.ts:useChatSessionQueue` holds the pending
list and session status in SWR. `useChatSessionController` mounts it once per
chat page and passes it to `AppInputBar`, which only renders it. The status
hook checks the idle tree for a suspended reply and waiting requests
(`readWaitingToolRequests`). The result is memoized, so streamed frames do not
re-render the memoized `AppInputBar`; submit reads its target response from
the store when it runs. Incognito chats and anonymous users get a disabled
queue. One pending-message request runs at a time, and its cache writes use
the key of the chat that made it. Each request revalidates session status when
it ends, so polling starts for input it made startable. Submit appends the
accepted message, or replaces it in place when a list read already has it, then
revalidates, because a turn can take it at once. The list does not poll. A turn reloads it
once, when the status shows a new `latest_response_id` for the same chat: the
server takes a queued input in the transaction that starts its response.
Input that joins a running response arrives as a `user_message` packet;
`app/app/services/lib.tsx` removes that ID from the cached list on either
reader, with no request. Saved replay emits the same packets from each step's
human inputs, so both paths render user bubbles between response sections.
Every status reader loads it through `lib/chat/hooks.ts:useChatSessionStatus`,
which polls every 2 seconds while a reply streams, while the chat shows a
waiting approval, question or suspended reply, or while `has_startable_input` or
`has_active_subagents` is true. Another tab or client can decide that request
and continue the response there; the poll sees `is_processing`, a new
`latest_response_id` or a new `approvals_version` and refreshes the chat.
If a suspended reply finishes between polls, only `latest_response_status`
may change. The queue reloads when the server reports a terminal status
for that same reply.
The header's activity button (`sections/chat/ChatActivity.tsx`) shows once a
chat has a waiting request, a background agent or a published file. It sits
after the share menu. The extension page (`app/nrf/NRFPage.tsx`) has no app
chrome, so it puts the button in the
side panel's header or beside the new tab's settings button; that is the only
subagent Stop there. It has no Files panel, so its menu leaves out the files
(`showFiles={false}`). It is always the icon alone, so the header never shifts,
and toggles the menu. The menu also
opens when the count of live agents goes from zero to more while the chat
shows; an agent that the user named with `@` does not count, since its answer
shows in the chat (`named_by_user`). `loaded` from `useChatSubagents` turns true only after a successful list read from
the server, so a cached list is never the baseline. In the first list, a live
run that started up to 10 seconds before the button mounted counts as new (a new
chat's reply can start agents before that list arrives); older live agents
leave the menu closed, and a menu closed during a run of agents stays closed.
The agent rows copy T3 Code's lineage rows: the section header counts the
running agents ("Agents · 2 running"), and a live row shows an icon with a
blue dot, its name and its run time, counted up from `started_at`
(`useStreamingDuration`, plain `Text` so the ticks do not flash). The icon is
the agent's avatar for a row with `persona_id` (an agent that Onyx called or
that the user named), else the agent glyph. Such a row names that agent, or
`agent_name` while the viewer cannot load it; other rows name the path. Hover or
keyboard focus on the row swaps the time for a red filled square Stop (two
overlaid `Hoverable.Item`s, so the Stop stays in the tab order; a touch screen
shows the Stop): `useChatSubagents().stopAgent` posts
`/api/chat/chat-session/{id}/stop-subagents` with `{ "agent_id": ... }`, then
reloads the status and the list. A finished row shows its outcome and no time.
Finished rows stay folded under one row with their count until the
user opens it.
A row opens the agent in the main view (`lib/chat/subagents.ts:useSubagentNavigation`).

**Subagent view.** As T3 Code's, a subagent opens in the main view in place
of the chat. `useSubagentNavigation().open` pushes the URL with
`?subagent={id}` (`SEARCH_PARAM_NAMES.SUBAGENT_ID`) and keeps the other
parameters; `openParent` removes it. `views/AppPage.tsx` reads the parameter
while a chat is open: it renders `SubagentView` in the ChatUI slot (no
`ChatScrollContainer`, no `ChatFind`) and `SubagentBar` in place of
`MultiModelSelector` and `AppInputBar`. The sidebar and right panel stay the
parent chat's; subagents never open in the output panel. The header title
reads `{agent} / {chat title} / {subagent}`, after the project crumb when the
chat has a project (`web/src/layouts/chromes/ChatTitle.tsx:ChatTitle`), with a
Subagent tag. The agent crumb shows only for an agent other than the
Assistant. The subagent crumb names the agent that Onyx called or that the
user named (`persona?.name ?? agent.agent_name`, with its avatar), else the
last part of the path. The chat title links back to the parent chat. The chat
title gives way first on a narrow screen; the subagent name does not clip.
`sections/chat/SubagentView.tsx:SubagentView` renders the
agent's conversation; the way back to the parent is the back button of the
subagent bar, and in a shared chat, which has no bar, a "Subagent
of · {chat title}" pill above the conversation. The conversation shows read-only, as the shared view does (`HumanMessage`,
`AgentMessage`), in the chat column's width, with its own scroller that keeps
to the end unless the user scrolled up. It reads
`GET .../agents/{agent_id}/history`. `useSubagentTranscript` follows the live
stream that the history names (`.../agents/{agent_id}/stream`, one batch of
packets per frame); its packets replace the running response's saved ones.
A stream that drops before its stop packet resumes from its last cursor. The
history reloads when the stream ends or the agents list names another
`stream_id`, or none. The view lists the agent's messages by ID, not by the
latest-child chain: a reply never links to the next instruction its parent
sends. The history reads approvals under the root chat and adds the stop packet
that a child's saved reply lacks. `SubagentBar` copies T3 Code's read-only
composer bar: the agent's `model`, its state (`Starting`, `Running 12s`,
`Waiting 12s`, `Completed in 1m 53s` from `duration_seconds`, else the label),
an sr-only `role="status"` announcement without the ticking time, "Runs on its
own", Stop while it is live, and **Open parent**. An agent that the list does
not hold shows the empty text and only **Open parent**.
`SubagentPathContext` gives the path of the agent whose conversation renders,
so its spawns resolve to `{path}/{name}`, with each `/` of a Claude-family
description turned into `-` as the server names it; a refused spawn links to
no agent. `SubagentLinksContext` is false on the extension page, which shows
no subagent view: its rows and cards open nothing.
In the timeline, each spawn is T3 Code's subagent card
(`lib/timeline/chat/renderers/agent/SubagentCard.tsx`): an avatar with a
state dot (blue working, green done, red failed or at its limit, grey
stopped), the name over the current activity (`activity_tool`) or task, the
state while not completed, the run time or saved duration, and a chevron.
A single spawn renders as the card alone, with no step header
(`lib/timeline/chat/renderers/agent/AgentToolRenderer.tsx`, `timelineLayout: "content"`); send, interrupt and wait
steps keep their header, which names the agent by the last part of its path, as
its card does. A wait step has no body. When the latest reply ends with a
successful wait, `useAgentWaitProgress` matches its targets to the live agents
on the branch. In the owner's chat, the wait step shows “Waiting for subagents”
and hides response actions until the selected agents finish. While the follow-up
streams, only the usual response cursor shows. Other background work leaves
the finished reply's actions available. Consecutive spawns of one turn form one step
(`lib/timeline/chat/transformers.ts:groupSpawnSteps`) that
`lib/timeline/chat/renderers/agent/AgentGroupRenderer.tsx` draws as T3 Code's
subagent group: the count, a summary such as "2 working · 1 done · 1 failed"
(blue while any works, red when any failed), the group's run time, and a
card per agent. The group's step is failed only when every spawn failed, and
works until every spawn call ended (`lib/timeline/chat/transformers.ts:chatStepStatus`).
The button opens an Opal `Dropdown` menu, aligned to the button's end: a group
for each of Chrome, the waiting requests, the agents and the files. It floats
over the chat, and a press outside, Escape or the button closes it. The header's left side
shows the chat's title on one clipped line; with no center content it takes
all the room before the buttons. A waiting row nudges its card into view; the Files row opens the right
panel. Agents come from
`GET /chat/chat-session/{id}/agents` (`lib/chat/hooks.ts:useChatSubagents`),
which reads `load_session_agent_metadata` for the selected branch and keeps
the `spawn_agent` children (`ChatConfiguration`; the research agents of a saved deep research response
are left out), with no transcript
(`backend/onyx/server/query_and_chat/models.py:ChatSubagent`): `id`, `path`,
`status` (none before its first run), `stopped_by_user`, and the latest run's
`started_at` (its response's `time_sent`); `latest_run_id`, its current or
latest run, which is different on another branch; for a live run, `stream_id`
and `activity_tool`, the tool that it started last, from the run's stream
pointer in the cache ([[streaming-protocol]]); `persona_id`, the agent that Onyx called or that the user named
with `@`, so the rows, the card and the title show its name and avatar;
`agent_name`, that agent's current name, or the subagent's description when
the viewer cannot load the agent; `named_by_user`, true for an agent that the
user named, whose answer shows in the chat; `answer_run_id`, a named agent's
first response, which is its answer, also after a later continuation; and
`current_feedback`, the user's vote on that answer
(`backend/onyx/db/chat_subagents.py:latest_feedback_by_response`). One more query
(`backend/onyx/db/chat_subagents.py:agent_run_summaries`) gives each latest run's `model`
(`model_display_name`, copied from the spawning response when the run is
reserved; a delegated agent's child saves its own model with its reply,
`chat/run_store.py`) and `duration_seconds` (`processing_duration_seconds`,
saved with a finished child's reply). The list loads again when the status changes
`has_active_subagents` or `latest_response_id`, and polls while agents are
active. The status it reads (`useChatSessionStatus`) also polls while a reply
streams, so agents that the reply starts show. An idle chat that sees a running or unknown
response refreshes history and attaches to the stream.
`app/app/stores/useChatSessionStore.ts:useCurrentResponseStopped` is true once
the latest response's last packet is a turn-level stop. `AppInputBar` then
hides Stop and treats the response as finished, since a Stop would reach the
finished stream while the server starts the next queued turn. The keyboard
highlight in `hooks/useQueuedMessageNavigation.ts` is keyed by message ID, so a
message that leaves the queue drops the highlight. `sections/input/inputBarKeys.ts`
ignores keys during IME composition.

**First-run onboarding.** `AppPage` renders
`web/src/lib/onboarding/components/OnboardingFlow.tsx`, and
`web/src/lib/onboarding/hooks.ts:useShowOnboarding` decides whether it shows.
Until `isOnboardingResolved` is true, the welcome screen shows Opal's
`ChatInputLoader` in the composer row and hides the greeting and suggestions,
so they mount once in their final layout. A saved dismissal resolves the decision at
once. Otherwise the hook waits until the provider and chat session requests
stop loading; a failed request also stops loading. While onboarding shows,
the grid's bottom row is half the page less half the resting input bar's
height, so the input is centered as on the plain welcome screen, steps grow upward, and the input's
place does not depend on the previous layout or the load order. That layout
follows `web/src/lib/onboarding/hooks.ts:useOnboardingLayout`, not the visibility: it holds until the
panel's `Presence` exit ends, so a finished flow animates out instead of
snapping. When `web/src/lib/onboarding/constants.ts:DEBUG_FORCE_ONBOARDING` is true, the flow shows on every
load for debugging.
There are two fixed sequences in `web/src/lib/onboarding/constants.ts`:
`ADMIN_STEPS` (intro, name, connect LLM, optional setup, finish) and
`MEMBER_STEPS` (intro, name, finish). On the playground an admin gets the member
steps too, since models come set up (`onboardingSteps`). Unless it was finished or dismissed, a
user without a name always gets onboarding; otherwise, an admin with saved
progress, or with no provider and no chat sessions, does.
Without saved progress, either flow starts at the intro: a step is never skipped
because it is already done (Connect LLM then shows done, with Next on). Only a
saved step resumes mid-way.
The intro is saved as a step too, so a reload there shows it again.
Dismissal and an admin's saved step live in `localStorage`, keyed by user id,
so another browser starts again. Onboarding does not lock the input bar: only a missing
provider (or the playground's read-only week) does, so the bar opens when a provider is connected.

**Action preference.** At send time `onSubmit` filters the selected Action through
`web/src/lib/tools/chat.ts:effectiveChatPreference`, which keeps a built-in
tool of the agent, else a saved integration action whose integration is on. Sending a message
preserves the selected preference for later messages in that chat. Each request
sends the current eligible selection. A preference does not restrict which available tools may run.
[[plugins]] owns Action availability.

**Development workspace.** `backend/onyx/db/seeding/environment.py` checks
that the server uses a local single-tenant development database.
The panel reads and posts to `/api/chat/dev/workspace`. The panel and
`ods seed` use `backend/onyx/db/seeding/workspace.py` to manage examples
for one personal account. Seed repairs missing examples. If the preset
changes, the panel asks before rebuilding the affected categories.
The server checks the panel revision under the user lock. A conflict
refreshes the panel and requires a new confirmation.
Reset rebuilds the selected scope and clear removes tracked examples.
Both preserve edits by default. The seeding modules use
`backend/onyx/db/seeding/snapshots.py` to detect changes before cleanup.
The optional title reset only applies to otherwise unchanged private
gallery chats. The gallery stores chats. The scenario and catalog modules
store projects, private agents, skills, plugins and disabled integrations.
`backend/onyx/server/query_and_chat/dev_examples.py` rebuilds simulated tool
steps when the owner opens a gallery chat. A failed workspace load offers a
retry. An unavailable or unauthorized workspace hides seed controls.

**Local model.** The panel and composer use `web/src/lib/dev/chatPolicy.ts`
to distinguish configured models, local text chats and read-only examples.
The panel warns when a send can use provider credits. Replay reads the last
saved answer without running the agent.

`backend/onyx/db/seeding/mock_turn.py` creates the initial answer in the
workspace transaction. Follow-ups use the regular chat stream, history,
run store and response writer. `backend/onyx/chat/session_model.py` binds
the session to a local text model before provider selection. The model
does not support tools. Local turns bypass query hooks, plugin hooks and
trace export. Memory, recent chats and history searches for the model
exclude local reports. The owner's sidebar search still finds them.

**Visual guides.** The chat tools slot holds a Visual guides switch and a
secondary panel with six switches. Guides start off. The main switch first enables Edge rails
(card, chat bubble, and header), Content rails (content, indent, and action),
Text lines & padding (baseline, cap height, and padding), and Icon boxes.
Radius and Spacing are optional. Selections persist in browser storage.
Alt+Shift+G turns all guides on or off.

**Demo automations.** `backend/onyx/db/seeding/automations.py` builds task
details and run history with the scheduler's recurrence and editor helpers.
The workspace stores status changes and saved reports. It never registers
a schedule. Demo connector sync parses built-in documents in memory.
Seeded plugins use normal installation and skill preferences. Their sample
integrations require explicit sign-in. The browser renders marketplace,
file and catalog examples. Marketplace edits last for the browser session.

**Local integration providers.** On Customize → Integrations, the panel
reads `/api/chat/dev/integrations` and posts to its `launch` and `teardown`
actions. `backend/onyx/server/query_and_chat/dev_integrations.py` owns a
loopback listener per creator in the local API process. The providers serve
read-only MCP, OpenAPI, and GraphQL examples. Private registration uses the
workspace network policy. While providers are registered, the panel hides
the matching visual examples. Teardown restores them. Clearing catalog
previews leaves services running.

**The development `/api` proxy.**
`web/src/app/api/[...path]/route.ts` handles development examples locally
when a resource ID on a supported route matches a reserved ID in
`web/src/lib/dev/fixtureIds.ts`. Download filenames pass through.
`web/src/lib/dev/fixtureRoutes.ts` serves read-only details and uses the
`path` query parameter to select a bundled skill. Writes to example paths
return 409. The proxy forwards other requests under `/api` to
`INTERNAL_URL` with the `/api` prefix removed. It passes the request body as a
stream, forwards each `set-cookie` header, and returns redirects to the
browser. For a streamed response it turns off caching and proxy buffering, so
packets reach the client as they arrive. In development, `DEBUG_AUTH_COOKIE`
adds an auth cookie so a local web server can call a remote backend. More
specific routes under `web/src/app/api/` take precedence over this one.

---

**The rail and the sidebar.** The app shell is a thin rail of windows and a
sidebar beside it. `web/src/sections/sidebar/AppRail.tsx:AppRail` is the rail:
the fold control, then Chats, Automations and Customize, then the admin gear (admins only) and the account menu. On the playground, the workspace creator's getting-started card sits in the Chats panel's footer (`web/src/sections/playground-onboarding/GettingStartedFooter.tsx`), and a progress ring above the admin gear stands in for it wherever the card is out of view (`web/src/sections/playground-onboarding/GettingStartedRailTab.tsx`; [[multi-tenancy]]). `lib/sidebar/utils.ts:sidebarWindow`
maps the path to a window, and the sidebar shows that window's content:
Chat (`/app`, `/nrf`, and an agent's bookmark `/app?agentId=…`), Automations (`/app/automations/**`, and a run's chat `/app?chatId=…&scheduledTask=…`, [[craft-scheduled-tasks]]), Customize (`/app/customize/**`: Agents, Skills, Integrations and Plugins), Settings (`/app/settings/**`) and
Admin (`/admin/**` and `/ee/admin/**`, `AdminSidebarContent`). `AppSidebar` holds each window's
content, the admin pages included, under one `SidebarLayouts.Root` with `AppRail` as its `rail`.
The root layout mounts it one time, in `layouts/chromes/AppShell.tsx`, above the app's chrome and
`AdminChrome`, for a rendered path under `/app`, `/admin` or `/ee/admin`
(`lib/sidebar/utils.ts:hasSidebar`). So the sidebar follows a click at once, before the next
chrome mounts, and a rail button stays the same element between the app and the admin panel. The
shell also holds `ProjectsProvider` and `RequiredIntegrationGate`, which is off in the admin
panel. Open, the rail's top corner is the close button, and the
sidebar's header shows the full logo: the mark and the wordmark together, so a
whitelabel logo and name stay side by side (a `logo_only` style shows no name,
and `name_only` no mark, so its folded corner is always the open button). Under the rail, that logo links to the shown window's home, also in a peek; in Admin it returns to Chats, where the Chats tab goes (`lib/sidebar/hooks.ts:useRailLink`, which the rail tabs use too). `lib/sidebar/hooks.ts:useWindowHomes` is the one table of window homes: the open window's rail tab and the New Session tab use it too, while another window's rail tab returns to that window's last page. Chats' home also clears a new session's query. Fold (⌘⇧S or the button) hides the
sidebar fully and keeps the rail; the corner then shows the square logo mark,
and hovering the rail (or a peek) shows the open button in its place. Folded on desktop and at middle widths, hovering the
rail peeks the shown window's sidebar as a card over the page, on a backdrop that blurs the page (`AppSidebar`
and `AdminSidebar` hold the peek; `SidebarLayouts.Root`
`peek`/`onPeekChange` and `SidebarLayouts.RailPeek` do the timing). Only the
shown window's tab peeks, and it shows no name tooltip under the pointer; another window's tab shows its tooltip, as keyboard focus and an open sidebar do. The admin sidebar
peeks too. At middle widths the fold button closes the peek and, with nothing open, opens it; the fold state set at full width comes back when the window is wide again, and a plain click on a link in the panel ends the peek. Clicking a window's rail tab, or the admin gear, opens the
sidebar; a click while peeking docks the card in place. A window's tab returns
to the page the user last had in that window, and the tab of the window shown
goes to its home (Chats: a new session); folded, that click only opens the
sidebar. `lib/sidebar/hooks.ts:useRecordWindowPlace`, mounted by the rail, records each window's last page
in `sessionStorage` (`lib/sidebar/windowPlaces.ts`), per browser tab. It records
a chat once its load and its run lookup end, and skips incognito and shared chats; `app/app/services/lib.tsx:deleteChatSession` and
`app/app/services/lib.tsx:deleteAllChatSessions` forget deleted chats, and a
successful `lib/users/svc.ts:logout` forgets every place. The macOS app's injected `desktop/src-tauri/src/desktop_chrome.js` targets the single-column
sidebar, so `web/src/app/css/desktop-titlebar.css` restores the railed layout
and a traffic-light row wherever its style tag is present; the row scales by `--onyx-desktop-zoom`, which only newer builds of the script set. On a phone both open as one overlay.

The Chat sidebar starts with Pinned Agents
(`web/src/sections/sidebar/PinnedAgentsSection.tsx`): the user's pins only
(never the Assistant, id 0). An agent in use that is not pinned has no row;
the chat's title or the greeting names it. A row links to `/app?agentId=…`
and starts its new chat again (no `@` choice stays); it does not pin. Only
Pin pins, and each row has an unpin control. One sidebar row is highlighted
(`useSidebarHighlight` in `lib/agents/hooks.ts`): in a new chat, from New
Session or an agent's link, the agent's row when it is pinned, else New
Session; in a shared chat, its row in Shared; in a chat, the chat's row in
Recents. Dragging reorders
the pins through `usePinnedAgents().updatePinnedAgents` in its own
`DndContext`, and a refused write shows a toast. The sidebar's sensors drag
by pointer and by keyboard
(`web/src/sections/sidebar/AppSidebar.tsx:AppSidebar`). The whole row is the
drag activator, not a handle, so Enter or Space on its link or unpin button
acts on that element and starts no drag; a pointer drop swallows the one
click that lands on the link, and a keyboard click (`detail` 0) passes. The
unpin control and the writes stay off until the pins sync
(`usePinnedAgents().canWritePins`), since an earlier write sends a partial
list and drops pins; one queue orders the writes of every caller. With no
pins the section is hidden. A long list shows its first agents
(`COLLAPSED_COUNT`) and the agent in use until "Show more"; a reload
collapses it again.

**Pinned chats.** A chat row's menu (`sections/sidebar/ChatButton.tsx`) has
Pin or Unpin, also for a chat of a project.
`hooks/useChatSessions.ts` reads `pinned_sessions` from the first page of the
chat list ([[chat-persistence]]) as `pinnedChatSessions`, and gives Recents
and the Recents shortcuts `recentChatSessions`, the list without the pinned
chats. Its `setChatSessionPinned` changes both lists at once and puts them
back when the server refuses. `sections/sidebar/PinnedRows.tsx` shows the
pinned chats with the pinned artifacts ([[hosted-pages]]) at the top of
Recents, newest pin first. They cannot be dragged. A pinned row ends in a pin
icon; a chat's run status takes its place. A pinned chat of a project stays in its
project too. A reader of `chatSessions` for Recents shows a pinned chat
twice.

Each section (pinned agents, projects, recents) shows Opal's `SidebarLoader` until its
own data loads, so a fast section does not wait for a slow one;
`usePinnedAgents` stays loading until the user's pins are in its list. The
header is `web/src/sections/sidebar/BrandedSidebarHeader.tsx:BrandedSidebarHeader`,
which the app and admin sidebars share: the logo mark and the wordmark from
[[whitelabelling-and-theme]]. Under a rail it shows the mark and the wordmark
without a fold button. A sidebar renders it rather than setting up its own
branding.

**Run status on chat rows.** Each chat row (`sections/sidebar/ChatButton.tsx`)
shows live status from the session store and unseen Done or Failed status
from a separate store. The row has no tooltip; the status mark carries the
status as its label. A row shows no update time. Right-click, or the context-menu key, opens the options
menu at the pointer. Double-click renames. The menu has Regenerate Title (a
rename with `name: null` and `regenerate: true`, which replaces a saved name) and Mark as Unread or Mark as Read. Working shimmers
the title (`SidebarTab` `loading`). The other statuses put a mark at the row's
end: an amber hand for Needs approval, an amber question bubble for Question
waiting, a red alert circle for Failed, or a blue unseen dot for Done. On hover,
the options button replaces it. Working (`loading`, `streaming` or `cancelling`), Needs
approval or Question waiting (`lib/chat/runStatus.ts:liveRunStatus`, from
`readWaitingToolRequests`, less the requests that this client decided), and
Failed or Done for a run that ended while its chat was not on screen.
`lib/chat/hooks.ts:useTrackChatRuns`, which `AppSidebar` mounts, watches the
store for runs that stop working and records Failed or Done in
`useUnseenRuns`. Tab storage keeps the 50 newest records across reloads.
Opening or deleting the chat clears its record. Signing out clears all records.

## Contracts and traps

1. `packet-list-append-only` **A message's packet list grows by appending,
   or is replaced.**
   `lib/timeline/chat/hooks/usePacketProcessor.ts:usePacketProcessor`
   processes only the packets past `nextPacketIndex`. It starts again when the
   `nodeId` changes, the list gets shorter, or the packet at the last processed
   index is a different object, as after a replay or a reload. So append to the
   same packet objects, and give a rebuilt list new ones.
   `lib/timeline/chat/message/messageComponents/AgentMessage.tsx:AgentMessage` memoizes
   on `packetCount` and the array, because a send mutates its array in place.
   The React Compiler compares by identity too. `usePacketProcessor` changes
   `citations`, `citationMap` and `documentMap` in place, so it stays in the
   compiler `refs` baseline. A compiled `AgentMessage` would show stale citation
   chips. It does not compile today only because of `nextAnswerRef++` in a map.
2. `packet-type-web-sets` **A new packet type needs more than an enum entry.**
   [[streaming-protocol]] lists the hand-mirrored places, including
   `findRenderer`. The web client keeps more hand-written sets that switch on
   `PacketType`, such as `app/app/services/packetUtils.ts:isToolPacket` and
   `lib/timeline/chat/hooks/packetProcessor.ts:CONTENT_PACKET_TYPES_SET`.
   To find all of them, run
   `git grep -l 'PacketType.FILE_READER_START' web/src`. Run it again for a
   type that behaves like the new one. Add the new type where a similar type
   appears. If an entry is missing, the packet renders as
   nothing, or as a generic step, and nothing logs an error
   (`RendererComponent` returns an empty block).
3. `background-keeps-current-session` **Only the active view may move
   `currentSessionId`.** Navigation selects the chat. A load of the latest page publishes
   the tree and approvals version together with `applyLoadedSession`.
   A stream updates its own chat with `updateSessionMessageTree`. Neither
   operation changes the chat the user has open.
4. `stop-does-not-abort-fetch` **Stop does not abort a dispatched fetch.**
   `web/src/lib/chat/stopChatSession.ts:stopChatSession` sets `cancelling`,
   waits for `sendAcknowledged`, posts `stop-chat-session` with that stream ID
   (the assistant message id, or the user message id for a multi-model turn),
   and then settles. The reader stays open to receive the final packets. Only
   a Stop before the send is dispatched aborts, with the reason
   `STOP_BEFORE_DISPATCH`; `onSubmit` then removes the unsent turn and puts
   the draft back. A failed stop request returns the session to `streaming`.
   A rejected acknowledgement leaves it `unconfirmed`, and a `null` one sends
   no stop request and only settles. A `pathname` change also aborts (the
   cleanup effect in `web/src/hooks/useChatController.ts`); a chat switch
   inside `/app` does not. That abort only detaches the reader: the server turn
   continues, `onSubmit` returns without settling, and the next load of the
   session recovers it.
5. `fifo-abort-records-error` **The FIFO records an abort as an error.** In
   `app/app/services/currentMessageFIFO.ts:updateCurrentMessageFIFO`, an
   aborted send sets `stack.error` to `"AbortError"`. The catch block in
   `onSubmit` returns on `controller.signal.aborted` or lost stream ownership
   before it builds error nodes, so an abort renders no error node. Make the
   same check in any new consumer of the FIFO before it turns `stack.error`
   into UI.
6. `server-owns-queue` **Only the backend starts queued turns.**
   `sections/input/AppInputBar.tsx:AppInputBar` submits text through
   `useChatSessionQueue`. It does not wait for rendering or call normal send
   when a response ends. SWR owns the pending-list cache. Accepted between-step
   inputs use the same ordered packets for live display and reload. A failed
   POST returns the text to the composer, ahead of any text typed since, or to
   that chat's draft when the chat is no longer open. Editing waits for DELETE to
   return the withdrawn text and makes that chat's composer read-only
   meanwhile, so typed text cannot collide with it. If the user switched chats
   during the request, the returned text goes to the original chat's draft. A conflict refreshes the list without
   restoring text that was already accepted.
7. `branch-switch-reaches-server` **A branch switch must reach the server.**
   `web/src/hooks/useChatSessionController.ts:onMessageSelection` updates the
   local tree and calls `app/app/services/lib.tsx:patchMessageToBeLatest`. The
   backend accepts a send only when its parent is on the server's active branch
   ([[chat-persistence#send-parent-on-active-branch]]), and a reload shows the
   server's branch. A UI path that changes `latestChildNodeId` without the PUT
   breaks both. After selection succeeds, refresh session status: an idle
   branch has no polling timer to discover another branch's active children.
8. `implicit-pick-revertible` **An implicit model pick must be revertible.** A
   follow-up to an unpicked multi-model turn picks the most visible answer,
   applies it locally and PUTs it. `web/src/hooks/useChatController.ts:onSubmit`
   waits for that PUT before dispatch. If it fails, the send fails: only the
   preference is cleared, so a retry runs the PUT again; a newer explicit
   pick is kept. The send's nodes go away and its text returns to the input
   bar. A Stop while it waits is a before-dispatch abort.
9. `usage-limit-is-packet` **A 429 usage limit is a packet, not a throw.**
   `app/app/services/lib.tsx:sendMessage` turns it into a `StreamingError` with
   `is_retryable: false` and no `model_index`, so in a single-model send the
   banner renders through the normal error path. A multi-model send drops it
   (see Known issues). The response shape is owned by
   [[rate-and-usage-limits]].
10. `incognito-toggle-locks` **The incognito toggle locks once a session id
    exists.** The mode is pinned when the session is created, so an empty
    session that is reused keeps its mode.
    `app/app/services/lib.tsx:createChatSession` throws when an
    incognito create comes back without `incognito: true`, because an old API
    server pod in a rolling deploy does not pin the mode. Leaving an incognito session calls
    `endIncognitoSession`; closing the tab sends a `sendBeacon` on `pagehide`.
    When both fail, the server sweep cleans up ([[chat-persistence]]).
11. `chat-url-drops-ids` **`app/app/services/lib.tsx:buildChatUrl` drops
    `PARAMS_TO_SKIP`.** Chat, agent and project ids are never carried over
    from the old URL. `views/AppPage.tsx:AppPage` removes
    `projectId` when `agentId` is also present, because an agent pick replaces
    project context.
12. `dev-api-proxy-only` **The `/api` route handler serves development only.**
    `handleRequest` in `web/src/app/api/[...path]/route.ts` returns 404 unless
    `NODE_ENV` is `development` or `OVERRIDE_API_PRODUCTION` is `true` (for
    preview environments). In production, nginx strips `/api` and forwards to
    the API server (`deployment/data/nginx/app.conf.template`). A fix to
    streaming, cookies or redirects in this file does not reach production;
    behaviour that works through it in development must also hold behind
    nginx.
13. `settle-before-input` **Only settlement returns a session to `input`.**
    A stream that ends does not mean the turn is saved
    ([[streaming-protocol#stream-end-is-not-idle]]). Do not set `input` when
    the reader ends; call `settleChatSession`. The server admits one turn per
    session until execution and storage drain, so an early send gets a 409
    ([[core-chat-loop#session-admission]]). Each step re-checks that the
    session's `abortController` and `readerFinished` are still the ones it
    started with, so a late settlement cannot overwrite a newer request;
    session load makes the same check after each await. The send
    acknowledgement decides what is safe. It resolves with the stream (its ID
    and response rows) on the ID line, or with `null` when the request ends without one (a 4xx
    other than 408, which `app/app/services/lib.tsx:sendMessage` throws as
    `ChatSendRejectedError`, or the usage-limit packet). It rejects only for a
    5xx, 408 or network failure before the ID line; after that only a
    `recovery` settlement can return to `input`.
14. `scroll-follow-intent` **The user's input sets the scroll mode; layout keeps it.**
    `lib/chatScroll/components/ChatScrollContainer.tsx` attaches one
    `lib/chatScroll/scrollController.ts` per session. The controller owns
    three modes. In `following`, it keeps the view at the end as content
    grows. In `reading`, native anchoring keeps a row in place. Where the
    browser lacks anchoring, one observer reports all row height changes
    per layout. The controller retains only changes above the reader in
    each batch. It checks the rows again when input ends.
    In `gliding`, an explicit send or jump runs
    `@opal/utils:smoothScroll`. Input aborts the glide. A send to a turn
    taller than the view stops at the user message and enters `reading`.
    `lib/chatScroll/scrollInput.ts` tracks wheel, touch, scroll keys, focus and pointer
    input through momentum until `scrollend`, with an idle fallback.
    A press pauses writes. A scrollbar drag can report movement only on
    release. The chat must move before input changes following. A move away from
    the end releases following. Returning to the end resumes it. Allow
    less than one pixel for rounding. The jump button has its own threshold.
    A layout clamp or native anchor adjustment preserves the mode.
    `lib/chatScroll/scrollGeometry.ts` observes content and viewport changes. The
    controller's `reconcile` defers corrections during input. With
    auto-scroll off, growth that leaves the end switches to `reading`.
    A width change still keeps a following view at the end. A typewriter
    drain (`pauseFollowing`) only pauses following until the drain ends.
    **Opening a card reveals it.** When the user opens a run card, or a step
    outside one (a hoisted step),
    `lib/chatScroll/hooks.ts:useRevealOnOpen` starts the action from the
    container's `prepareReveal` at once: while the fold opens, each frame
    scrolls a share (`REVEAL_EASE_SHARE`) of the smaller of the part of the row
    hidden below and the room above it, so the row and the view move together.
    Scroll input stops it, and a newer reveal takes over from an older one. A
    row that needed no move, or that closed before the ease moved the view,
    gives a view that followed back its `following` mode. Under reduced
    motion, the reveal measures the row one frame after the toggle, once the
    open state commits. A run card that mounts open with an open step (a
    handover, `startOpen`) scrolls its list one time to show the latest open
    step. Inside an open run card, its steps' folds sit
    in a `Fold.ScrollArea`: an opening step scrolls the list in the same frame
    as its JavaScript height animation, showing as much of it as fits;
    the chat reveals the card only when the card itself opens, and a step's
    toggle only stops a following view (`releaseFollowing`), so the card's
    new height does not snap it to the end
    (`lib/timeline/components/RunCard.tsx:useStepListScroll`). The footer's height (a
    spacer the height of the composer laid over the view) counts as hidden.
    It does nothing while the view follows a streaming reply (`isStreaming`) with
    auto-scroll on, and jumps instead
    of easing under reduced motion. Otherwise it makes the view a
    reading one, so the click's catch-up does not jump a following idle view to
    the end.
    **Turn anchoring is layout.** `sections/chat/ChatUI.tsx` groups each turn (a
    user message and its replies) in a `data-chat-turn` element. The latest turn
    has `min-height: calc(100cqh - 3rem - var(--app-composer-height))` (the
    scroll element is a size container): at the end of every chat, in every tab and after a reload, the
    latest user message sits 1rem below the top, with space below it, while the
    turn fits in that height. A taller turn ends at the bottom, and its user
    message is above the viewport. Nothing
    measures it. A send glides to the end through
    `lib/chatScroll/hooks.ts:useScrollToNewTurn` (only while the chat is
    `loading`, and not on a switch back to a running chat, so a resumed run
    never moves the view). The scroll-to-bottom button ignores the latest
    turn's unfilled space. Text that grows inside that space changes no scroll
    height, so a ResizeObserver watches the latest turn's rows.
    In a chat, `views/AppPage.tsx` lays the composer row over the scroll area,
    so the scrollbar spans the page. `@opal/hooks:usePublishedHeight`
    publishes the row's height as `--app-composer-height`, which keeps the
    chat's end clear of the composer: a footer spacer (not content, so "at the
    bottom" ignores it), the latest turn's minimum height, and
    `scroll-padding-bottom` for focus and `scrollIntoView`.
    `sections/chat/ChatShell.tsx` owns the page's layouts (chat, welcome,
    project, search, onboarding). A change of layout takes effect at once, and
    the shell glides the composer row and the cell below it from the old
    place to the new one. The model selector's row over the input bar (`composerTop`)
    is the composer's own; the shell sets its distance from the bar per
    layout (1.5rem with no chat yet, 0.25rem in a chat or a project) and
    glides that change too. The greeting (`greeting`) stays 1.5rem over the
    composer in every layout, so it moves at the bar's speed. While the
    composer glides, what the new layout brings in (the chat, a project's
    panel) waits unseen, and fades in when the glide ends. The chat's cell is the whole
    shell in every layout, so a chat that leaves fades where it was.
    A glide is for a change of layout that the user sees. The page's entry
    has none: a hidden shell forgets each part's place.
    The button names why to return (`lib/chat/hooks.ts:useJumpToLatestReason`):
    a waiting approval, a waiting question, or new output from a run that went
    on after the button appeared and has ended. Output that only loads, such
    as an opened chat's history, does not count. Otherwise it is a bare
    chevron.
    Each chat's position (end, or a row and offset) and its row heights live
    in `lib/chatScroll/scrollMemory.ts`; the opening layout effect restores
    them from loaded rows only, so a switch never waits on the network. Rows
    use `lib/chat/rowIds.ts:messageRowId`.

16. `agent-chip-is-composer-state` **The new chat's explicitly chosen agent
    is composer state (`web/src/lib/agents/hooks.ts:useAgentChip`).** The
    server keeps no current agent. Only a new chat page has a chip, set by an
    explicit choice, never by `@`; it ends when its page closes or the user
    selects New Session (`useNewChatChipLifetime`), so each visit to
    `/app?agentId=N` starts with N and plain `/app` starts with Onyx. A new
    chat is created with the chosen agent. Agents named with `@`, also in the
    first message, run as subagents of that message only.

---

## Decisions

- **Packets pass through a FIFO and flush once per animation frame.** The
  network delivers many small chunks. A React update per chunk would stall the
  page, so the drain loop in `onSubmit` batches them.
- **Each session has its own store entry.** A stream keeps running while the
  user reads another chat, and its result is there when they return.
- **The page-level `Dropzone` sets `noClick` and `noPaste`.** The input bar
  handles click and paste uploads. Without `noPaste`, one paste attaches the
  file twice.
- **The model selector row separates ingress from egress.** What comes in
  from the agent sits above it, near the reply: the requests dock and
  read-aloud (`web/src/sections/input/ReadAloudCard.tsx`, rendered by
  `web/src/views/AppPage.tsx` and the extension's `web/src/app/nrf/NRFPage.tsx`).
  One read-aloud plays at a time: a message's read-aloud stops the one before
  it (`VoiceModeProvider`'s `registerManualTTSStopHandler`). What goes out sits below it, near the composer:
  the microphone, the queued messages, the edit banner and the queue error
  (`web/src/sections/input/AppInputBar.tsx`). A new widget above the composer
  takes the side of its direction.

---

## Known issues

- **A multi-model send that hits the usage limit shows no banner.** In a
  multi-model turn `onSubmit` drops a `StreamingError` without
  `details.model_index`, and the 429 packet has none. The panels also get no
  stop packet.
- **A fast send after a branch switch can race.** `patchMessageToBeLatest` is
  not awaited. A send that reaches the server first can fail with "not on the
  latest mainline". This is inferred from the code, not seen in a test.
- **The server names a new chat.** It names it during the first turn and sends
  a `chat_session_name` line, because `sendMessage` sets
  `accepts_chat_session_name`. `handleNewSessionNaming` runs only when the
  stream ends without that line. It and the session controller's on-load naming
  call `PUT /chat/rename-chat-session`, which returns a saved name or waits for
  one in progress (one naming lock per chat, `backend/onyx/chat/session_naming.py`).

---

## Dependencies

- [[core-chat-loop]]: the send, stop, resume and status endpoints.
- [[streaming-protocol]]: the packets this component parses and renders.
- [[chat-persistence]]: session reads, replay packets, branch and pick
  endpoints, feedback, sharing and incognito teardown.
- [[citations]]: marker resolution inside the answer.
- [[agents-personas]]: the session agent and the chip's agent.
- [[projects]]: `ProjectsProvider` and project context.
- [[llm-providers]]: `useLlmManager` and model capabilities.
- [[file-store-and-user-files]]: `beginUpload` and attached files.
- [[hosted-pages]]: the panel runs a hosted HTML file of the chat as a page.
- [[voice]]: `VoiceModeProvider` wraps the layout.
- [[plugins]]: the Action-preference rule and the member plugins sent with a turn.
- [[rate-and-usage-limits]]: the 429 usage-limit response shape.

---

## Recipes

- `packet-type-renderer` **A packet type.** Copy how `FILE_READER_START` is
  handled; list the web sets with the `git grep` in
  [[#packet-type-web-sets]]. Add a renderer to `findRenderer`. Cover it with a
  mocked stream ([[#mock-stream-test]]).
- `message-action` **A message action.** Copy regenerate, which routes through `onSubmit`
  with `messageIdToResend`, if the action sends a turn. Otherwise copy
  `patchMessageToBeLatest`; list the client calls in
  `app/app/services/lib.tsx`. Update the tree in the store, and check that a
  reload shows the same result.
- `query-parameter` **A query parameter.** Copy `PROJECT_ID`; list the set in
  `app/app/services/searchParams.ts:SEARCH_PARAM_NAMES`. Add it to
  `PARAMS_TO_SKIP` if it must not survive navigation
  ([[#chat-url-drops-ids]]).
- `mock-stream-test` **Test a renderer with no LLM.** Copy a spec in `web/tests/e2e/chat/` that
  calls `mockChatEndpoint`. `web/tests/e2e/utils/chatMock.ts` builds a stream
  by hand (`buildMockStream`, `buildMockSearchStream`), and
  `web/tests/e2e/utils/chatStream.ts` parses a captured stream for
  assertions.
- `remote-backend` **Run the web app against another backend.** In development, set
  `INTERNAL_URL` to the backend origin. For a backend that needs a session,
  copy the auth cookie value from that site into `DEBUG_AUTH_COOKIE`. The
  proxy adds it to each request ([[#dev-api-proxy-only]]).

---

## Verification

- Playwright: the specs in `web/tests/e2e/chat/`, with the stream mocks in
  `web/tests/e2e/utils/`.
- Jest: the `*.test.ts` and `*.test.tsx` files beside the code in
  `web/src/app/app/`.
- By hand: select an Action preference, edit, switch back, stop mid-answer, and reload.
  Citations resolve, the branch holds, and the partial answer stays. Queue a
  message with Ctrl/Cmd+Enter during an answer: the server starts it after completion.
  Enter adds text at the next model step by default. Choose Send now on a
  queued message to interrupt. Reload and verify pending and accepted text.
