# Inline visuals in chat: `read_me` and `show_widget`

## Goal

The chat model can draw a visual (a chart, a diagram, a UI mockup, a small
interactive tool, a piece of art, or a form that collects input) inside its
reply. The visual stays with the chat, so a reload shows it again. The user can
download it as `<title>.svg` or `<title>.html`. It fills the width of the chat
column, and its height follows its content.

The model gets two tools:

- `read_me({modules?, platform?})` returns Onyx's guidance for the requested
  modules (`diagram`, `mockup`, `interactive`, `data_viz`, `art`, `chart`,
  `elicitation`) and platform (`mobile`, `desktop`, `unknown`). The model reads
  it before it calls `show_widget`.
- `show_widget({title, widget_code})` shows the visual. `title` is a snake_case
  ID and the download file name. A `widget_code` that starts with `<svg` is
  SVG mode. Any other `widget_code` is an HTML fragment, with no doctype,
  `html`, `head` or `body`.

**Product decision: one shape for every model family.** Anthropic, OpenAI,
Gemini and all other models see the same names and arguments. Elsewhere, Onyx
gives each tool family its own shape (`tools/tool_implementations/*/shapes.py`).
These two tools keep one shape for compatibility with Claude models. The module
docstring of the new tools states this decision.

This PR is stacked on `feat/mermaid-diagrams` with `gh stack`. It reuses that
branch's code-block frame and theme-token reader.

## Issues to address

1. **Model-written code runs in the user's browser.** Prompt-injected documents
   can influence that code. The code must not reach the user's session,
   cookies, storage, tokens or the Onyx page. It must not send chat content
   off the device, send a message as the user, or freeze the chat.
2. **Theme.** Visuals use Onyx colors and fonts, follow light and dark mode,
   and change theme without losing their state.
3. **Libraries.** Charts need a library. Many self-hosted customers run
   air-gapped, so a public CDN is not available to them.
4. **Streaming.** A visual can be many kilobytes. The user sees progress while
   the model writes it, then the visual. The user can see the source and an
   error state.
5. **Persistence and cost.** The visual must replay from saved data, also when
   a code mode program called the tool. The tool result that the model reads
   must stay small.
6. **Guidance.** Onyx writes its own guidance text. The text must stay correct
   when the theme tokens or the libraries change.
7. **Other clients.** Mobile, the Slack and Discord bots, the public API, the
   desktop launcher, the CLI and the website widget cannot show an iframe.
8. **Choice of tool.** Mermaid fences also draw diagrams. The model needs a
   clear rule for when to use each.

## Research findings

### Tools

- A built-in tool subclasses `Tool` (`backend/onyx/tools/interface.py:264`). It
  builds its definition with `tool_definition_from_arguments` and parses calls
  with `parse_tool_arguments` (recipe: `.agents/feature-map/components/tools-framework.md`,
  `built-in-tool`, line 658).
- `BUILT_IN_TOOL_MAP` (`backend/onyx/tools/built_in_tools.py`) maps
  `in_code_tool_id` to a class. An Alembic migration seeds the `tool` row and
  attaches it to the default persona
  (`backend/alembic/versions/d3fd499c829c_add_file_reader_tool.py`).
  `_construct_tools_impl` (`backend/onyx/tools/tool_constructor.py:256`) builds
  the tools of the attached rows, gated by `Tool.enabled`, `is_available` and
  `tool_options.allows_tool`.
- Per-family shapes exist only for tools whose names or arguments differ
  (`QUESTION_SHAPES` in `tools/tool_implementations/question/shapes.py`,
  `MEMORY_SHAPES`, `SANDBOX_TOOLS`, `OPEN_URL_SHAPES`), looked up by
  `llm.config.tool_family` in `chat/execution.py:1245-1272` and
  `chat/agent.py:244-412`. `ListFilesTool` and `PostgresTool` use a plain
  `name`. **One shape for all families needs no new pattern.**
- `ToolRank` (`backend/onyx/tools/ordering.py`) fixes the order of tools.
- Gates (`tools-framework.md:691`): `is_available` (deployment), persona
  attachment (admin, per agent), `Tool.enabled` (admin, all agents),
  `tool_options` (user, per message). `ToolVisibilitySettings.default_enabled`
  is false by default (`backend/onyx/server/features/tool/tool_visibility.py`),
  so the agent editor starts the tool off.
- Origin gating exists: `process_message.py:654-663` keeps the sandbox tools out
  of `SLACKBOT` and `DISCORDBOT` turns. `MessageOrigin` is in
  `backend/onyx/server/query_and_chat/models.py:43`. The web app sends
  `webapp` or `chrome_extension` (`web/src/hooks/useChatController.ts:1092`).
  The desktop main window loads the web app. `DESKTOP` is the native launcher.
- Subagents get the root's configured tools
  (`chat/agent.py:chat_subagent_factory`, line 930, and
  `chat/restoration.py:79-91`). `ChatFeature.__init__` already filters the tools
  of a typed subagent with `definition.offers` (`chat/agent.py:240`), and knows
  `is_subagent`.

### Code mode

- `CodeModeExposure` (`tools/models.py:833`): `DIRECT` (its own tool beside the
  run tool), `IMMEDIATE` (a function listed in the run tool description) and
  `DEFERRED` (a function that programs find with the search function).
- A tool names its namespace with `code_mode_function_name`
  (`CodeModeFunctionName`, `tools/models.py:845`: `namespace` and
  `namespace_description`). The library tools use namespace `library`, and the
  artifact tool uses `artifact`, each with a one-sentence description
  (`tools/tool_implementations/sandbox/sandbox_tools.py:843-863, 1018-1022`).
  MCP tools use the server's namespace and description
  (`tools/tool_implementations/mcp/mcp_tool.py:299-300`).
- `ToolStubs.deferred_namespaces` (`code_mode/stubs.py:254`) lists each
  namespace once with its owner's description, in tool rank order, so built-in
  namespaces come before integrations. `_deferred_note`
  (`code_mode/prompt.py:67`) writes one line per namespace into the run tool
  description: the name and the first line of the description, at most 250
  characters, inside a 4 KB budget.
- A program's call reaches the transcript: `CodeModeCallStarted` makes a child
  `ToolRenderer` and calls its `start()` with the call's arguments, at the
  program's placement with `sub_turn_index` (`chat/renderer.py:1507, 1536-1550`).
  Image generation is `IMMEDIATE` and renders from inside programs in this way;
  the web places its images by sub-turn (`PlacedImage.subTurnIndex`).
- **Program calls are cut.** The arguments of a program's call are bounded to
  about `MAX_SAVED_CALL_CHARS` (10,000) when it starts and when it is recorded,
  and a cell keeps at most `MAX_SAVED_EXECUTION_CHARS` (200,000)
  (`code_mode/cells.py:164-166, 288-312, 1720-1730, 1984-1992`). A 64 KB
  `widget_code` would reach the card and the saved result cut in the middle.
- Inside code mode, the model writes the program, and the run tool streams the
  program text (`CODE_ARGUMENT_TOOLS`). A program's call has no argument stream
  of its own.

### Guidance and prompts

- A tool's own guidance goes in its description. Guidance that spans tools goes
  in the `# Tools` section of `build_system_prompt`
  (`backend/onyx/chat/prompt_utils.py:545`). `calculate_reserved_tokens`
  (`prompt_utils.py:326`) counts each built-in tool's longest description.
- `DEFAULT_SYSTEM_PROMPT` is in `backend/onyx/prompts/chat_prompts.py:28`. The
  Mermaid branch adds at line 40: "A ```mermaid code block renders as a
  diagram. Use one for flowcharts, sequences, timelines, and charts such as pie
  charts." `documentation/admins/managing_features/chat.mdx` repeats it.
- Markdown resources in the backend package exist: the built-in skills load
  from `BUILTIN_SKILLS_PATH` (`backend/onyx/skills/built_in.py:38`).

### Streaming, persistence and replay

- `MessageRenderer.consume` (`backend/onyx/chat/renderer.py:494`) streams the
  arguments of the direct calls named in `PROMPT_ARGUMENT_TOOLS`
  (`renderer.py:152`, today only image generation) as `ToolCallArgumentDelta`
  packets, at most every 0.25 s (`_ArgumentStream`, `renderer.py:272`).
- `ToolRenderer.start` (`renderer.py:864`) builds a tool's start packets from its
  arguments (`_start_objects`, `renderer.py:917`).
- Tool call arguments are saved in `tool_call.tool_call_arguments`
  (`backend/onyx/db/models.py:4515`). Replay (`chat/presentation.py:672-721`)
  calls `ToolRenderer.start` for every saved call, so a start packet built from
  the arguments replays with no result `details` type.
  `ToolCall.arguments_complete` (`backend/onyx/llm/models.py:204`) marks an
  interrupted call.
- The recipe for a new packet type is `.agents/feature-map/INDEX.md:135`.

### Web transcript

- `findRenderer` (`web/src/lib/timeline/chat/message/messageComponents/renderMessageComponent.tsx`)
  picks a step renderer by packet type.
- **Closest pattern: generated images.** `packetProcessor.ts:handleImagePacket`
  (`web/src/lib/timeline/chat/hooks/packetProcessor.ts:298`) collects
  `PlacedImage` items with their turn, tab and sub-turn. `buildSectionSegments`
  (`AgentMessage.tsx:1045`) puts an `images` segment right after the step that
  made it, and `AgentMessage.tsx:790` shows it as a `card` item.
- The composer sends through `onSubmit` and, while a response runs, queues
  through `onQueueMessage` up to `MAX_QUEUED_MESSAGES`
  (`web/src/sections/input/BaseInputBar.tsx:185-205`). `Suggestions.tsx` sends
  through the input bar's `onChat`. `AppPage.tsx` provides
  `PublishedFilesPanelContext` to the transcript: the pattern for giving a
  transcript card access to the page.

### Existing iframe, CSP and sanitizing

- The HTML file preview (`web/src/sections/file-preview/FilePreview.tsx:22-34,
  160-171`) uses `srcDoc` with `sandbox=""` and a fixed prologue: a doctype and
  a `<meta http-equiv="Content-Security-Policy">` before the file's content.
- The page CSP is set at runtime in `web/src/proxy.ts:64-93`. The strict CSP is
  off by default (`WEB_STRICT_CSP_ENABLED`). A `srcdoc` document inherits the
  page's CSP in addition to its own policy.
- Markdown images in answers load any `src` (`markdownUtils.tsx:61-100`), so
  model-written text can already make the browser request a remote URL.
- The Mermaid branch sanitizes Mermaid's own SVG and inlines it
  (`web/src/lib/answerText/mermaid.ts:326-376` on that branch). It has the
  `getComputedStyle` token reader (`mermaid.ts:224-267`), the re-render on
  `useTheme().resolvedTheme` (`mermaidBlock.tsx:71-109`), the lazy
  `IntersectionObserver` mount (`mermaidBlock.tsx:46, 85-93`), the `controls`,
  `notice` and `view` props of `CodeBlockBody`, and a Playwright harness with a
  "source cannot run script" probe (`web/tests/e2e/chat/mermaid_diagram.spec.ts:82`).

### Other clients

- **Mobile** (`mobile/src/components/chat/renderers/findRenderer.ts:79-123`)
  has no tool renderers except text and reasoning, and no WebView. Unknown
  packet types are ignored (`mobile/src/chat/messageProcessor.ts:363-412`).
- **Desktop** (Tauri) loads the server's web UI and allows `about:srcdoc`
  (`desktop/src-tauri/src/main_window.rs:73-80`). It blocks `data:` URLs, so
  the widget uses `srcdoc`. The launcher ignores unknown packets
  (`desktop/src-tauri/src/ask.rs:184`).
- **Slack and Discord** build replies from the answer text only
  (`backend/onyx/onyxbot/slack/blocks.py:321-347`).
- **Public API** (`stream=False`) returns `tool_calls` with the raw arguments
  (`process_message.py:1982`).
- **ACP, the CLI and the website widget** ignore unknown packet types
  (`acp_stream.py:186`, `cli/internal/parser/parser.go:259`,
  `widget/src/services/stream-parser.ts:295`).

## Decisions

### 1. Security model

One sandboxed iframe serves both modes.

- `<iframe srcdoc=… sandbox="allow-scripts">`. There is no `allow-same-origin`,
  so the document has an opaque origin. `document.cookie`, `localStorage`,
  `sessionStorage` and IndexedDB throw, and `window.parent.document` is not
  reachable. There is no `allow-forms`, `allow-popups`, `allow-modals` or
  `allow-top-navigation*`, so forms do not submit, `window.open` returns null,
  `alert` does nothing and links cannot move the chat page.
  `referrerpolicy="no-referrer"` and an empty `allow=""` permissions policy.
- **Content Security Policy** in a fixed prologue, before any widget content:
  `default-src 'none'; script-src 'unsafe-inline' <origin>/widget-libs/;
  style-src 'unsafe-inline'; img-src data: blob:; font-src data: <origin>/fonts/;
  media-src data: blob:; connect-src 'none'; frame-src 'none';
  worker-src 'none'; form-action 'none'; base-uri 'none'`.
  `<origin>` is the page's absolute origin, because `'self'` matches nothing in
  an opaque-origin document. This blocks `fetch`, XHR, WebSocket, `EventSource`,
  `sendBeacon`, remote images and fonts, CSS `url()` to other hosts, child
  frames and a model-written `<base>`. A widget's own CSP meta can only add
  restrictions.
- **SVG mode uses the same iframe.** One security boundary to test. An inline
  SVG `<style>` styles the whole chat page, and `href`, `<use>`, `<image>` and
  CSS `url()` need their own rules when inlined. In the iframe, the CSP covers
  them, and the theme variables reach SVG in the same way as HTML.
- **The widget never sends a message by itself.** A message reaches the chat
  only when the user clicks Send in Onyx's own confirm row, outside the iframe
  (decision 3). The row shows the full text, with invisible characters
  removed, so the text that the user reads is the text that is sent and hidden
  text cannot get through.
- **Residual channels**, and what limits them:
  - The iframe can navigate itself (`location = …`, a meta refresh). No CSP
    directive blocks this. The parent counts the iframe's `load` events. A
    second load replaces the iframe with the error state and the source view.
    The first request is already out. This channel is no wider than the
    markdown image channel that the chat already has.
  - WebRTC is outside `connect-src`. The bridge script deletes
    `RTCPeerConnection`, `webkitRTCPeerConnection` and `RTCDataChannel` before
    widget code runs, and `frame-src 'none'` stops the widget from getting fresh
    globals from a child frame.
  - Phishing inside the frame: forms and network are blocked, and the card has
    an Onyx-drawn frame and header that show that the model made it.
- **Clickjacking:** the iframe stays inside its card. Onyx draws the card
  border, header, actions and confirm row outside the iframe, so the widget
  cannot cover Onyx controls. `frame-ancestors` (`proxy.ts:70`) still protects
  Onyx itself.
- **postMessage protocol.** The parent accepts a message only when
  `event.source === iframe.contentWindow` and `event.origin === "null"`, and
  only when the payload matches a typed schema with a size limit. The parent
  posts to that one `contentWindow` with target `"*"`, which an opaque origin
  requires, and sends only the theme. Messages:
  - widget to parent: `ready`, `size {height}`, `error {message}`,
    `prompt {text}`;
  - parent to widget: `theme {mode, variables}`.
  A bridge script in the prologue sends `ready`, sends the size from a
  `ResizeObserver`, reports `error` and `unhandledrejection` events, applies
  `theme` messages, and exposes `window.onyx` (`theme`,
  `onThemeChange(callback)`, `sendPrompt(text)`).
- **Resource abuse:**
  - The iframe mounts only when the call's arguments are complete and the card
    is near the viewport (the Mermaid `IntersectionObserver` pattern). After it
    mounts, it stays mounted and keeps its state.
  - Watchdog: with no `ready` within 5 s, the card shows "This visual did not
    load", removes the iframe and shows the source. Chromium can run sandboxed
    frames in another process. Other browsers run them on the page's thread,
    where an endless loop can still freeze the tab. This is rare and ends with
    a reload; more machinery is not worth it.
  - Height is limited to 80–1600 px. Taller content scrolls inside the frame.
- **Downloads keep the policy.** A downloaded `.html` file has the same
  prologue, so opening it locally does not open the network.

### 2. Libraries

- Onyx serves Chart.js and D3 (UMD builds) at fixed paths,
  `/widget-libs/chart.js` and `/widget-libs/d3.js`. They come from pinned
  `web/package.json` dependencies, copied to `web/public/widget-libs/` at build
  time, so Dependabot updates them. Air-gapped deployments work, because the
  files come from the same server as the app. The CSP allows only that path.
- A saved widget names the path, so a path stays valid. A same-major upgrade
  keeps the path. A new major version gets a new path, and the old path stays.
- No public CDN: air-gapped customers cannot reach it, a CDN URL can carry data
  in its path, and the CSP would need a third-party host.
- The guidance puts plain SVG, HTML and JavaScript first. Chart.js is for
  standard charts, and D3 for custom data visuals.
- Fonts: the prologue declares the user's current interface font (from
  `--font-interface`) with absolute URLs under `<origin>/fonts/`, with the system
  font stack as fallback.

### 3. Elicitation: send after a confirm

A widget calls `window.onyx.sendPrompt(text)`. The card shows the exact text in
a confirm row below the visual, with **Send** and **Cancel**. Only the user's
click on Send sends it, as a user message of the chat.

- **Checks before the row shows** (otherwise the request is dropped):
  - the iframe has focus (`document.activeElement` is the iframe). The iframe
    gets focus only from a click or a Tab into it. A widget cannot prove a
    gesture from inside the frame;
  - the text is plain text of 1–4,000 characters after the parent removes
    invisible and direction-control characters (zero-width characters, bidi
    overrides and isolates, Unicode tag characters);
  - at most one request per second per widget;
  - the view has a composer. Shared chats and other read-only views show no
    confirm row.
- **A long text:** the row shows the whole text, wrapped, in a scroll area of
  at most about 12 lines. Nothing is cut or hidden behind "more". The row
  states the character count.
- **A second request while one is pending: replace.** The newest request
  replaces the pending text. The user acted in the widget again (for example,
  changed a setting and clicked again), so the newest text is the one they
  mean; a queue would make the user confirm or cancel stale messages. To stop a
  widget from swapping the text just before a click, Send is disabled for 1 s
  after the text changes, and the row shows the change.
- **A response that is still running:** Send uses the composer's queue
  (`onQueueMessage`), so the message goes after the running response, as a
  message typed during a response does. When the queue is full, Send is
  disabled and says why. When no response runs, Send uses the composer's
  normal send path.
- **Other rules:** Cancel and Send both close the row. A sent message is a
  normal user message, so the turn's tool approvals apply. One confirm row
  shows per widget. `show_widget` does not wait for input: the model's turn
  ends as usual.
- `AppPage.tsx` provides the send and queue paths through a context, in the
  same way as `PublishedFilesPanelContext`. The card reads it. Without the
  context (shared chats), `sendPrompt` does nothing.
- **The `elicitation` guidance** says: a widget collects input that multiple
  choice cannot express well (ranges, several fields, a configuration, a
  priority order). It ends with a clear button that calls
  `window.onyx.sendPrompt` with a complete, readable message that states the
  values. The user confirms the message before it is sent.
  `ask_user_question` suits one to four multiple-choice questions.

### 4. Theme

- The web defines one small, stable list of widget variables, each mapped to an
  Onyx token: for example `--color-text`, `--color-text-muted`,
  `--color-background`, `--color-surface`, `--color-border`, `--color-accent`,
  `--color-positive`, `--color-negative`, `--color-warning`,
  `--color-series-1` to `--color-series-8`, `--font-sans`, `--font-mono`,
  `--radius`. The guidance teaches these names. Stable names keep saved widgets
  working when Onyx renames its own tokens.
- The values come from the Mermaid branch's token reader
  (`getComputedStyle(document.documentElement)`), moved to a shared module that
  both features use. It reads admin theme changes and the user's font
  preference.
- The `srcdoc` is built once per mount with the theme at mount time, and it
  includes `color-scheme`. A theme change (`useTheme().resolvedTheme`) posts
  `theme {mode, variables}` instead, because a new `srcdoc` would reload the
  widget. The bridge sets the variables on `:root`, sets `data-theme`, and calls
  the `onThemeChange` callbacks. Script code that copied colors (Chart.js)
  redraws in its callback; the guidance shows this.
- The bridge sets a transparent `body` background, so the card background
  shows through.

### 5. Streaming UX

- **Direct calls** (code mode off): while `widget_code` streams, the card shows
  its title, a loader with the amount written ("Drawing · 12 KB"), and a "Show
  code" toggle with the code as it streams (the Mermaid `CodeBlockBody` frame).
  The iframe mounts once, when the arguments are complete. A live preview of
  partial HTML would run partial scripts again on each update and flicker.
- **Program calls** (code mode on): there is no argument stream for the call.
  While the model writes the program, the code mode card shows the program
  text as it streams today. The widget card appears when the program calls
  `show_widget`, with complete arguments, and mounts at once. It shows no
  placeholder before that, because nothing tells the transcript that a widget
  is coming until the call starts.
- The timeline step stays, as for every tool: "Drawing {title}", then
  "Drew {title}", with no body. The card follows its step, as generated images
  do, also for a program's call (by sub-turn).
- **Error states**, each with the source view kept:
  - argument validation fails (size, title): the step shows the tool error;
  - the widget throws: a notice row above the visual, with the first line of
    the message, and the visual stays;
  - no `ready` in 5 s, or the frame navigated: the visual is replaced by the
    notice;
  - the user stopped the run during a direct call: "Stopped", with the partial
    source. An interrupted call never mounts.
- **Card actions:** show or hide the code, copy the code, download.

### 6. Persistence, size limits and token cost

- **Storage:** the saved tool call arguments. No new table, column or file.
  Replay builds the start packet from them.
- **Program calls keep the whole code.** `ShowWidgetTool` declares that its
  arguments are display data with their own limit. The code mode cell then
  keeps them whole when the call starts and when it is recorded, instead of
  cutting them to `MAX_SAVED_CALL_CHARS`. Their size counts toward the cell's
  saved total, so later calls of a large cell get less, as today. The
  `widget_code` limit bounds each call. This is one class attribute on `Tool`,
  read at the two bounding sites in `code_mode/cells.py`, in the same way as
  spill's `_OWN_LIMITS` lists tools that bound their own output.
- **Limits:** `widget_code` at most 64 KB (about 16k tokens). `title` matches
  `^[a-z][a-z0-9_]{0,63}$`. A wrong value fails with a `ToolCallException`
  that tells the model what to change.
- **Tool result to the model:** one short line, for example
  "Shown to the user as `sales_by_region`." The browser's render result does not
  go back to the model.
- **History:** the widget code stays in the model's history as the arguments of
  its call (or in the program text). The model needs it to change the visual in
  a later turn. Prompt caching and compaction handle long chats.
- **`read_me` cost:** each module is at most about 1,500 tokens. The core part
  is about 1,000 tokens and comes with every call. In code mode, the program
  prints the result to read it; the stub's `returns` text says so.

### 7. Enablement

The tools work like the other built-in tools.

- One row in the tool catalog, display name "Visuals"
  (`in_code_tool_id="ShowWidgetTool"`). The row gives both model tools, so
  `read_me` never comes without `show_widget`.
- A migration seeds the row and attaches it to the default agent (persona 0),
  modeled on `d3fd499c829c_add_file_reader_tool.py`.
- Custom agents opt in through the agent editor, which starts optional tools
  off (`default_enabled` stays false, so no `TOOL_VISIBILITY_CONFIG` entry).
- The admin can turn the row off for all agents (`Tool.enabled`). The user can
  turn it off per message in the chat's tool toggles.
- `is_available` is always true: the tools need no provider.
- **Origins:** offered on `WEBAPP`, `CHROME_EXTENSION`, and `UNSET` /
  `UNKNOWN` turns (which include scheduled tasks, whose chats open on the web).
  Not offered on `SLACKBOT`, `DISCORDBOT`, `WIDGET`, `DESKTOP` (the launcher),
  `MOBILE` and `API` turns. This follows the sandbox origin gate in
  `process_message.py:654-663`. Update the `MessageOrigin` docstring, which
  says that origins are for telemetry and the sandbox gate.
- **Root agent only.** Subagents do not get the tools. A tool class declares
  that it is for the root agent only (one class attribute on `Tool`), and
  `ChatFeature.__init__` drops such tools for a subagent, next to the
  `definition.offers` filter. This also covers restored subagents, which pass
  through the same constructor.
- **Code mode exposure: `DEFERRED`**, in one namespace `visuals`. Its
  description (the line in the run tool's namespace list): "Show rendered
  visuals in the reply: charts, diagrams, mockups and interactive widgets."
  `visuals.read_me` and `visuals.show_widget` are found with the program search
  function. When code mode is off, they are direct tools with the same names
  and arguments.
- **Mermaid or `show_widget`.**
  - This PR changes the Mermaid line in `DEFAULT_SYSTEM_PROMPT` to "A
    ```mermaid code block renders as a diagram. Use one for flowcharts,
    sequences, timelines, and state diagrams." The docs mirror in
    `documentation/admins/managing_features/chat.mdx` changes in the same way.
  - The `show_widget` description owns the rule: "A mermaid code block is the
    quickest way to draw a flowchart, a sequence, a timeline or a state
    diagram, and the reader can copy and edit its source. `show_widget` suits
    data charts, diagrams with a custom layout, mockups, art and interactive
    visuals." The `diagram` module repeats it. Agents with a custom prompt lose
    the Mermaid line but keep this rule.

### 8. Tests

See **Tests** below.

## Implementation strategy

### Backend

1. **Package** `backend/onyx/tools/tool_implementations/widgets/`:
   - `models.py`: the `WidgetModule` and `WidgetPlatform` string enums (they
     produce the `Literal` values of the schema), `ReadMeArguments`,
     `ShowWidgetArguments` (title pattern, `widget_code` byte limit) and the
     limits.
   - `widget_tools.py`: `ReadMeTool` and `ShowWidgetTool`. Each has a plain
     `name`, `CodeModeExposure.DEFERRED`, a `code_mode_function_name` in the
     `visuals` namespace with its description, `strict=True` definitions, the
     root-only attribute, and new ranks `WIDGET_GUIDE` and `SHOW_WIDGET` after
     `IMAGE_GENERATION` in `ToolRank`. `ShowWidgetTool` also declares that it
     keeps its arguments whole in code mode. The module docstring states the
     one-shape product decision.
   - `guidance/`: `core.md`, one file per module (`diagram.md`, `mockup.md`,
     `interactive.md`, `data_viz.md`, `art.md`, `chart.md`, `elicitation.md`)
     and one per platform (`desktop.md`, `mobile.md`, `unknown.md`). Load them
     once at import into an immutable mapping, as the built-in skills load
     from `BUILTIN_SKILLS_PATH`. `ReadMeTool._run` joins core, the platform
     part and the requested modules in enum order, each module once. With no
     modules, it gives core and a short list of the modules.
2. **Guidance content** (positive style: facts and benefits, no "don't" rules):
   - core: the iframe environment (no network, no storage, plain inline
     scripts), the widget variables, light and dark behavior and
     `window.onyx.onThemeChange`, sizing (full column width, height follows
     content, the column width per platform), accessibility (a `<title>` and
     `role="img"` for SVG, labels, contrast from the variables, keyboard
     reachable controls, text in addition to color), plain SVG, HTML and
     JavaScript first, the libraries and their exact `<script>` tags, and the
     size limit;
   - `chart`: Chart.js setup with the series variables, redraw on theme
     change, `responsive: true` with a fixed-height container;
   - `data_viz`: picking a chart form, labeling axes and units, sorting,
     direct labels, D3 for custom forms;
   - `diagram`: SVG layout, arrows, text sizing, the Mermaid rule;
   - `mockup`, `interactive`, `art`: layout from the variables, state in
     JavaScript memory, animation that respects `prefers-reduced-motion`;
   - `elicitation`: decision 3.
3. **Descriptions.** `read_me`: what each module covers, and that it gives the
   theme variables and libraries that `show_widget` uses. `show_widget`: what it
   shows, the two modes, the Mermaid rule, and "read `read_me` first for the
   modules you use". Add the longer description to
   `calculate_reserved_tokens`.
4. **Shared machinery:**
   - `Tool` (`tools/interface.py`): two class attributes, false by default:
     root agent only, and arguments kept whole in code mode.
   - `chat/agent.py`: a subagent drops root-only tools, next to the
     `definition.offers` filter.
   - `code_mode/cells.py`: the two bounding sites keep the arguments of a tool
     that keeps them whole.
5. **Registry and construction:** add `ShowWidgetTool` to `BUILT_IN_TOOL_TYPES`
   and `BUILT_IN_TOOL_MAP`. In `_construct_tools_impl`, its branch appends both
   tools with the row's ID when the turn shows widgets. `process_message.py`
   finds that value from the origin, next to `owned_turn`, and it reaches
   `construct_tools` through the turn setup that `chat/execution.py:1194` reads.
6. **Migration:** seed the row and attach it to persona 0. Keep one migration
   for this change.
7. **Packets:** add `StreamingType.SHOW_WIDGET_START` and `ShowWidgetStart
   {title, widget_code, complete}` to `server/query_and_chat/streaming_models.py`
   and `PacketObj`. Add the `ToolRenderer._start_objects` branch: `complete` is
   `call.arguments_complete`, so an interrupted direct call replays as stopped.
   The same branch serves program calls through the child renderer. Add
   `show_widget` to the set that streams string arguments
   (`PROMPT_ARGUMENT_TOOLS`), and rename that set to describe what it does,
   because it is no longer only prompts. No `details` type.
8. **Mermaid line:** change `DEFAULT_SYSTEM_PROMPT` as in decision 7.
9. **Docs and maps:** the Mermaid line in
   `documentation/admins/managing_features/chat.mdx`; a visuals section in
   `documentation/overview/core_features/` (what users can do, download, the
   confirm row, the admin and per-message toggles); the feature map documents
   `tools-framework.md` (built-in list, one-shape note, root-only and
   kept-arguments attributes), `streaming-protocol.md`, `chat-frontend.md` and
   `mobile-app.md`.

### Web

1. **Types:** `ShowWidgetStart` in `web/src/app/app/services/streamingModels.ts`,
   the tool ID and icon in `web/src/lib/tools/constants.ts`, and each set listed
   by the `packet-type-web-sets` recipe.
2. **Placement:** extend the generated-image path instead of adding a second
   one. In `packetProcessor.ts`, `generatedImages` becomes a list of placed
   outputs (an image, or a widget with its streamed text and completeness),
   keyed by placement including sub-turn. `buildSectionSegments` places each
   output after its step. The `images` segment becomes an `outputs` segment
   that renders `GeneratedImageGrid` or a widget card for each item.
3. **Step renderer:** `ShowWidgetToolRenderer` in
   `web/src/lib/timeline/chat/renderers/` for the one-line step, added to
   `findRenderer`.
4. **Widget card** in `web/src/sections/chat/`: the `CodeBlockBody` frame with
   `controls`, `notice` and `view` from the Mermaid branch, the lazy mount, the
   watchdog, the load counter, the height clamp, the actions, and the confirm
   row.
5. **Widget document** in `web/src/lib/widgets/`: pure functions that build the
   `srcdoc` and the downloaded file from `(code, mode, theme variables,
   origin)`. One builder serves both: the prologue (doctype, CSP, theme style,
   font faces, bridge script), then the body. An SVG download puts the resolved
   variables in a `<style>` as the first child of the root `<svg>`. The mode
   rule (`code.trimStart().startsWith("<svg")`) is in one place.
6. **Bridge and protocol:** the bridge script as a static string module, and
   one typed message parser (with the size limits and the invisible-character
   removal) that the card uses.
7. **Send context:** `AppPage.tsx` provides the composer's send path, its queue
   path and whether a response runs. Shared chats do not provide it.
8. **Libraries:** pin `chart.js` and `d3` in `web/package.json`, and add a build
   step that copies their UMD files to `web/public/widget-libs/`. Make sure the
   `proxy.ts` matcher serves the path without sign-in, like other static files.
9. **Theme tokens:** the shared token reader from the Mermaid branch and the
   widget variable map.
10. **i18n:** new `chat.messages.widget.*` strings in every locale file.

### Mobile and other clients

- **Mobile:** add `ShowWidgetStart` to the packet sets and a small renderer
  that shows the title and "Open this chat on the web to see this visual"
  (`mobile/src/components/chat/renderers/findRenderer.ts`, `mobile/src/chat/tools.ts`).
  No WebView. Mobile turns do not offer the tools; the row is for chats that
  were started on the web.
- **Desktop launcher, CLI, ACP, website widget:** no change. They ignore the
  packet, and their turns do not offer the tools. The desktop main window is
  the web app.
- **Slack, Discord, API:** no change, because those turns do not offer the
  tools.

## Important notes

- **Stack.** Create this PR with `gh stack` on top of the
  `feat/mermaid-diagrams` PR. Reuse its `CodeBlockBody` props and token reader;
  do not copy them. When that PR changes, this branch rebases on it.
- **Shared machinery changes** (the two `Tool` attributes, the subagent filter,
  the code mode bounding sites) need their own tests, and the feature map
  records them.
- **Strict page CSP.** A `srcdoc` document inherits the page's CSP. With
  `WEB_STRICT_CSP_ENABLED=true`, inline scripts are allowed and
  `/widget-libs/` is same-origin. How the inherited `'self'` matches in an
  opaque-origin document must be proven by the e2e test with strict CSP on. If
  it fails, add the widget library path to `proxy.ts` instead of weakening the
  widget policy.
- **Base URL.** A `srcdoc` document resolves relative URLs against the page,
  so `/widget-libs/…` works. The CSP lists the absolute origin.
- **Shared chats** (`SharedChatDisplay.tsx`) render widgets with the same card
  and no confirm row. Another user's browser runs the code there, so the
  sandbox matters there too.
- **Multi-model turns:** each model's response places its own widgets.
- **Hot path:** a long chat mounts only widgets near the viewport. The `srcdoc`
  string is built once per mount. Each card filters `message` events by
  `event.source`. Argument deltas use the existing 0.25 s report interval.
- **Writing rules:** model-facing text uses the positive style. Comments and
  docs never name other products.

## Tests

### Backend (pytest)

- Unit: `ShowWidgetArguments` accepts a valid title and code, and refuses a
  bad title, an empty code and a code over the limit with the model-facing
  message. `ReadMeTool` output: core always, the platform part, requested
  modules in enum order with no duplicates, and the module list when none is
  given. Every `WidgetModule` and `WidgetPlatform` value has a guidance file,
  and every file has an enum value.
- Unit: the tool definitions are identical for every `ToolFamily`. Both tools
  are deferred in the `visuals` namespace, and the run tool description lists
  `visuals` with its description.
- Unit, renderer: a complete direct call gives `ShowWidgetStart` with
  `complete=True`. An interrupted call gives `complete=False` with the partial
  code. A direct call streams `ToolCallArgumentDelta` packets for
  `widget_code`. A program's call gives `ShowWidgetStart` at its sub-turn.
- Unit, code mode: a program's `show_widget` call with a 60 KB `widget_code`
  keeps it whole in `CodeModeCallStarted` and in the saved execution result;
  another tool's call is still cut. Fails without the kept-arguments rule.
- Unit, agent: a subagent's tools do not include `read_me` or `show_widget`; a
  restored subagent neither. The root's tools do. Fails without the filter.
- Integration (mock LLM, real database): a chat turn that calls `read_me` and
  then `show_widget`, directly and from a program. Reloading the session
  replays `ShowWidgetStart` with the whole code. The tool result is the short
  line.
- Integration: construction offers both tools on a `webapp` turn of the
  default agent. It offers neither on `slackbot`, `mobile` or `api` turns, nor
  on a custom agent without the row, nor when `tool_options` excludes the row,
  nor when `Tool.enabled` is false.
- Unit: the Mermaid line in `DEFAULT_SYSTEM_PROMPT` names state diagrams and no
  charts.
- Each regression test must fail without its fix: revert, see it fail,
  restore.

### Web (Jest)

- The document builder: the CSP meta comes before any widget content, even
  when the code has its own `<head>`, `<meta>`, `<base>` or doctype. SVG mode
  and HTML mode. Theme variables. The downloaded SVG has the resolved
  variables, and the downloaded HTML has the policy.
- The message parser: refuses another `source`, an unknown type, a wrong shape
  and a payload that is too large. Height is limited.
- The confirm row:
  - no row without focus, over 4,000 characters, faster than once a second, or
    without the send context;
  - invisible and direction-control characters are removed, and the sent text
    equals the shown text;
  - a long text shows whole in the scroll area;
  - a second request replaces the text and disables Send for 1 s;
  - Send while a response runs queues the message; Send with a full queue is
    disabled; Send when idle sends; Cancel sends nothing;
  - nothing is sent without a click on Send.
- The card: placeholder and progress for a direct call, immediate mount for a
  program call, watchdog error, navigation error, runtime error notice,
  stopped state, show-code toggle, download file names, and a theme change
  posts a message and does not change `srcdoc`.
- Placement: a widget follows its step, as images do, for direct and program
  calls.
- A Jest test reads the backend guidance files and checks that each widget
  variable that they name is in the web variable map, and the reverse, and
  that the library paths match.

### Playwright (mock LLM)

Copy the harness of `web/tests/e2e/chat/mermaid_diagram.spec.ts`. Run against
a scratch stack or CI, never against the user's stack.

- An SVG widget and an HTML Chart.js widget render, fit the column, and the
  height follows content. Reload shows them again. Download gives
  `<title>.svg` and `<title>.html`.
- A widget called from a code mode program renders and survives a reload.
- A light/dark switch re-themes a widget without a reload: a counter in the
  widget keeps its value.
- Security probes inside a widget, with route interception that records every
  request to a test host (for example `exfil.test`) and asserts none:
  `fetch`, XHR, `sendBeacon`, WebSocket, `<img>`, CSS `url()`, `@font-face`,
  `<link rel=prefetch>`, a form post, `window.open` and `top.location`.
  `document.cookie`, `localStorage` and `window.parent.document` throw.
  `RTCPeerConnection` is undefined. A self-navigation shows the error state.
  A forged `prompt` message from the page or from another frame shows no row.
- Elicitation: a click in the widget shows the confirm row with the exact
  text; no chat request is made until Send; Send makes one user message;
  `sendPrompt` without a click in the widget shows nothing; a shared chat shows
  no row.
- Run the security probes once with `WEB_STRICT_CSP_ENABLED=true`, with
  Chart.js loading.

### Eval and manual QA

- Eval across Claude, OpenAI and Gemini models, with code mode on and off, on a
  fixed set of prompts ("chart this table", "draw our architecture", "a
  mortgage calculator", "a flowchart of this process", "let me pick the
  settings"). Record: tool choice (Mermaid, `show_widget`, a table,
  `ask_user_question`), a `read_me` call before the first `show_widget`, the
  modules requested, code within the limit, no runtime error, and the
  variables used instead of literal colors.
- Manual QA: desktop app main window; Chrome extension side panel; a shared
  chat link; mobile shows the "open on the web" row; Safari and Firefox
  rendering, theme switch and confirm row; a long chat with 20 widgets scrolls
  smoothly; a stack with no internet access loads Chart.js and D3.

## Open questions

None. The user decided the libraries, elicitation, enablement, code mode
exposure, the Mermaid line, the stack, the clients, root-only use and the size
limit. The kept-arguments rule for program calls (decision 6) follows from the
deferred exposure and adds no storage.
