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

## Issues to address

1. **Model-written code runs in the user's browser.** Prompt-injected documents
   can influence that code. The code must not reach the user's session,
   cookies, storage, tokens or the Onyx page. It must not send chat content
   off the device, and it must not freeze the chat.
2. **Theme.** Visuals use Onyx colors and fonts, follow light and dark mode,
   and change theme without losing their state.
3. **Libraries.** Charts need a library. Many self-hosted customers run
   air-gapped, so a public CDN is not available to them.
4. **Streaming.** A visual can be many kilobytes. The user sees progress while
   the model writes it, then the visual. The user can see the source and an
   error state.
5. **Persistence and cost.** The visual must replay from saved data. The tool
   result that the model reads must stay small.
6. **Guidance.** Onyx writes its own guidance text. The text must stay correct
   when the theme tokens or the libraries change.
7. **Other clients.** Mobile, the Slack and Discord bots, the public API, the
   desktop launcher, the CLI and the website widget cannot show an iframe.
8. **Choice of tool.** Mermaid fences (branch `feat/mermaid-diagrams`) also draw
   diagrams. The model needs a clear rule for when to use each.

## Research findings

### Tools

- A built-in tool subclasses `Tool` (`backend/onyx/tools/interface.py:264`). It
  builds its definition with `tool_definition_from_arguments` and parses calls
  with `parse_tool_arguments` (recipe: `.agents/feature-map/components/tools-framework.md`,
  `built-in-tool`, line 658).
- `BUILT_IN_TOOL_MAP` (`backend/onyx/tools/built_in_tools.py`) maps
  `in_code_tool_id` to a class. An Alembic migration seeds the `tool` row and
  attaches it to the default persona (copy
  `backend/alembic/versions/d3fd499c829c_add_file_reader_tool.py`).
  `_construct_tools_impl` (`backend/onyx/tools/tool_constructor.py:256`) builds
  the tools of the attached rows, gated by `Tool.enabled`, `is_available` and
  `tool_options.allows_tool`.
- Per-family shapes exist only for tools whose names or arguments differ
  (`QUESTION_SHAPES` in `tools/tool_implementations/question/shapes.py`,
  `MEMORY_SHAPES`, `SANDBOX_TOOLS`, `OPEN_URL_SHAPES`). They are looked up by
  `llm.config.tool_family` in `chat/execution.py:1245-1272` and
  `chat/agent.py:244-412`. Tools such as `ListFilesTool`
  (`tools/tool_implementations/list_files/list_files_tool.py`) and
  `PostgresTool` use a plain `name`. The feature map says families name
  "some operations" differently (`tools-framework.md:210`). **One shape for
  all families needs no new pattern:** each tool has a plain `name`, with no
  shapes module.
- `ToolRank` (`backend/onyx/tools/ordering.py`) fixes the order of tools in the
  model's tool list. `CodeModeExposure.DIRECT` (`tools/models.py:833`) keeps a
  tool beside the code mode run tool instead of inside programs.
- Gates (`tools-framework.md:691`): `is_available` (deployment), persona
  attachment (admin, per agent), `Tool.enabled` (admin, all agents),
  `tool_options` (user, per message). `TOOL_VISIBILITY_CONFIG`
  (`backend/onyx/server/features/tool/tool_visibility.py`) controls the chat
  toggle and the agent editor.
- Origin gating exists: `process_message.py:654-663` keeps the sandbox tools out
  of `SLACKBOT` and `DISCORDBOT` turns. `MessageOrigin` is in
  `backend/onyx/server/query_and_chat/models.py:43`. The web app sends
  `webapp` or `chrome_extension` (`web/src/hooks/useChatController.ts:1092`).
  The desktop main window loads the web app, so it also sends `webapp`.
  `DESKTOP` is the native launcher.

### Guidance and prompts

- A tool's own guidance goes in its description. Guidance that spans tools goes
  in the `# Tools` section of `build_system_prompt`
  (`backend/onyx/chat/prompt_utils.py:545`). `calculate_reserved_tokens`
  (`prompt_utils.py:326`) must count each built-in tool's longest description
  (`context-assembly.md:499`).
- `DEFAULT_SYSTEM_PROMPT` is in `backend/onyx/prompts/chat_prompts.py:28`. The
  Mermaid branch adds this line at `chat_prompts.py:40`: "A ```mermaid code block
  renders as a diagram. Use one for flowcharts, sequences, timelines, and charts
  such as pie charts." A custom agent prompt replaces this text.
- Markdown resources in the backend package exist: the built-in skills in
  `backend/onyx/skills/builtin/` load from
  `BUILTIN_SKILLS_PATH` (`backend/onyx/skills/built_in.py:38`).

### Streaming, persistence and replay

- `MessageRenderer.consume` (`backend/onyx/chat/renderer.py:494`) streams the
  arguments of some calls while the model writes them. Calls named in
  `PROMPT_ARGUMENT_TOOLS` (`renderer.py:152`, today only image generation) send
  `ToolCallArgumentDelta` packets with the appended text of each string
  argument, at most every 0.25 s (`_ArgumentStream`, `renderer.py:272`).
- `ToolRenderer.start` (`renderer.py:864`) builds a tool's start packets from its
  arguments (`_start_objects`, `renderer.py:917`). A tool without a branch gets
  the generic `CustomToolStart` and `CustomToolArgs` packets.
- Tool call arguments are saved in `tool_call.tool_call_arguments`
  (`backend/onyx/db/models.py:4515`). Replay (`chat/presentation.py:672-721`)
  calls `ToolRenderer.start` for every saved call. So a start packet built from
  the arguments replays with no result `details` type.
  `tool_arguments_for_display` (`backend/onyx/chat/response.py:33`) gives the
  partial arguments of an interrupted call, and `ToolCall.arguments_complete`
  (`backend/onyx/llm/models.py:204`) tells them apart.
- A `ToolCallException` becomes `ToolExecutionError` details, and `complete`
  sends a `PacketException` (`renderer.py:1311`).
- The recipe for a new packet type is
  `.agents/feature-map/INDEX.md:135` (streaming-protocol `packet-type` →
  chat-persistence `replay-new-tool` → chat-frontend `packet-type-renderer` and
  `mock-stream-test` → mobile-app `add-tool-renderer` → desktop-widget-extensions
  `widget-packet-type` → streaming-protocol `cli-packet-type`).

### Web transcript

- `findRenderer` (`web/src/lib/timeline/chat/message/messageComponents/renderMessageComponent.tsx`)
  picks a step renderer by packet type. `ImageToolRenderer`
  (`.../renderers/ImageToolRenderer.tsx`) reads the streamed `prompt` from
  `TOOL_CALL_ARGUMENT_DELTA` packets.
- **Closest pattern: generated images.** `packetProcessor.ts:handleImagePacket`
  (`web/src/lib/timeline/chat/hooks/packetProcessor.ts:298`) collects
  `PlacedImage` items with their turn, tab and sub-turn. `buildSectionSegments`
  (`AgentMessage.tsx:1045`) puts an `images` segment right after the step that
  made it, and `AgentMessage.tsx:790` shows it as a `card` item of the response.
  A widget is the same kind of thing: an output that shows inline after its
  step.
- `ask_user_question` shows in `ToolRequestsDock` and blocks the run. Published
  files show as `PublishedFileCards` after the section. Neither fits an inline
  visual as well as the image path.
- `Suggestions.tsx` sends a message through the input bar's `onChat`. The input
  bar handle has `setMessage` and `pasteText`
  (`web/src/sections/input/BaseInputBar.tsx:153-163`). `AppPage.tsx` provides
  `PublishedFilesPanelContext` to the transcript. This is the pattern for giving
  a transcript card access to the page.

### Existing iframe, CSP and sanitizing

- The HTML file preview (`web/src/sections/file-preview/FilePreview.tsx:22-34,
  160-171`) uses `srcDoc` with `sandbox=""` (no scripts) and a fixed prologue: a
  doctype and a `<meta http-equiv="Content-Security-Policy">` before the file's
  content, so no text in the file can come before the policy. The same prologue
  technique applies here, with scripts allowed.
- The page CSP is set at runtime in `web/src/proxy.ts:64-93`. The strict CSP is
  off by default (`WEB_STRICT_CSP_ENABLED`). With it on, the page has
  `script-src 'self' 'unsafe-inline' …`, `connect-src 'self'` and
  `frame-src 'self' …`. A `srcdoc` document inherits the page's CSP in addition
  to its own policy.
- Markdown images in answers load any `src`
  (`markdownUtils.tsx:61-100`), and strict mode allows `img-src https:`. So
  model-written text can already make the browser request a remote URL. The
  widget policy must not be weaker than this, and the residual widget channels
  below are no wider than this existing one.
- DOMPurify is used once on main (`web/src/lib/docx/renderDocx.ts:21`). The
  Mermaid branch sanitizes Mermaid's own SVG with the `svg` profile, a CSS
  scrubber for `<style>`, and inlines it (`web/src/lib/answerText/mermaid.ts:326-376`
  on that branch). Its notes say this is not enough for model-written SVG.
- The Mermaid branch has reusable parts: the `getComputedStyle` token reader
  (`mermaid.ts:224-267`), the re-render on `useTheme().resolvedTheme`
  (`mermaidBlock.tsx:71-109`), the lazy `IntersectionObserver` mount
  (`mermaidBlock.tsx:46, 85-93`), new `controls`, `notice` and `view` props on
  `web/src/lib/timeline/components/bodies/CodeBlockBody.tsx`, `downloadFile`
  (`web/src/lib/download.ts:10`), and the mock-LLM Playwright harness with a
  "source cannot run script" probe (`web/tests/e2e/chat/mermaid_diagram.spec.ts:82`).
- Design tokens come from `web/lib/shared/tokens/*.json` and compile to CSS
  variables with `:root` (light) and `.dark` values. User preferences can change
  `--font-interface` (`web/src/app/globals.css:121-143`).

### Other clients

- **Mobile** (`mobile/src/components/chat/renderers/findRenderer.ts:79-123`)
  has no tool renderers except text and reasoning, and no WebView. Unknown
  packet types are ignored with no error (`mobile/src/chat/messageProcessor.ts:363-412`).
- **Desktop** (Tauri) loads the server's web UI. Its navigation policy allows
  `about:srcdoc` (`desktop/src-tauri/src/main_window.rs:73-80`) and blocks
  `data:` URLs, so the widget must use `srcdoc`. The native launcher ignores
  unknown packets (`desktop/src-tauri/src/ask.rs:184`).
- **Slack** builds blocks from the answer text only
  (`backend/onyx/onyxbot/slack/blocks.py:321-347`). Discord uses the same
  non-streaming path.
- **Public API** (`POST /chat/send-chat-message`, `stream=False`):
  `gather_stream_full` (`process_message.py:1982`) returns `tool_calls` with the
  raw `tool_arguments`. An unknown tool does not break it.
- **ACP, the CLI and the website widget** ignore unknown packet types
  (`acp_stream.py:186`, `cli/internal/parser/parser.go:259`,
  `widget/src/services/stream-parser.ts:295`).

## Decisions

### 1. Security model

**Recommendation: one sandboxed iframe for both modes.**

- `<iframe srcdoc=… sandbox="allow-scripts">`. There is no `allow-same-origin`,
  so the document has an opaque origin. `document.cookie`, `localStorage`,
  `sessionStorage` and IndexedDB throw, and `window.parent.document` is not
  reachable. There is no `allow-forms`, `allow-popups`, `allow-modals` or
  `allow-top-navigation*`, so forms do not submit, `window.open` returns null,
  `alert` does nothing and links cannot move the chat page.
  `referrerpolicy="no-referrer"` and an empty `allow=""` permissions policy
  (no camera, microphone, geolocation, clipboard or fullscreen).
- **Content Security Policy** in a fixed prologue, as in the file preview,
  before any widget content:
  `default-src 'none'; script-src 'unsafe-inline' <origin>/widget-libs/;
  style-src 'unsafe-inline'; img-src data: blob:; font-src data: <origin>/fonts/;
  media-src data: blob:; connect-src 'none'; frame-src 'none';
  worker-src 'none'; form-action 'none'; base-uri 'none'`.
  `<origin>` is the page's absolute origin, because `'self'` matches nothing in
  an opaque-origin document. This blocks `fetch`, XHR, WebSocket, `EventSource`,
  `sendBeacon`, remote images, remote fonts, CSS `url()` to other hosts, child
  frames and a model-written `<base>`. A widget's own
  `<meta http-equiv="Content-Security-Policy">` can only add restrictions.
- **SVG mode uses the same iframe.** The SVG is the body of the same document.
  Reasons: one security boundary to test instead of two. An inline `<style>`
  inside inline SVG styles the whole chat page, and the Mermaid sanitizer
  needs a hand-written CSS scrubber for that. `href`, `<use>`, `<image>` and
  CSS `url()` need their own rules when inlined. In the iframe, the CSP covers
  all of them. Scripts and hover effects in an SVG work, and the theme
  variables reach it in the same way as HTML.
- **Residual channels**, and what limits them:
  - The iframe can navigate itself (`location = …`, a meta refresh). No CSP
    directive blocks this. The parent counts the iframe's `load` events. A
    second load replaces the iframe with the error state ("This visual tried
    to open another page") and the source view. The first request is already
    out. This channel is no wider than the markdown image channel that the
    chat already has.
  - WebRTC is outside `connect-src`. The bridge script deletes
    `RTCPeerConnection`, `webkitRTCPeerConnection` and `RTCDataChannel` before
    widget code runs, and `frame-src 'none'` stops the widget from getting fresh
    globals from a child frame.
  - Phishing inside the frame (a fake sign-in form): forms and network are
    blocked, and the card has an Onyx-drawn frame and header that show it is a
    visual made by the model.
- **Clickjacking:** the iframe stays inside its card. Onyx draws the card
  border, header and actions outside the iframe, so the widget cannot cover
  Onyx controls. `frame-ancestors` (`proxy.ts:70`) still protects Onyx itself.
- **postMessage protocol.** The parent accepts a message only when
  `event.source === iframe.contentWindow` and `event.origin === "null"`, and
  only when the payload matches a typed schema with a size limit. It drops all
  other messages. The parent posts to that one `contentWindow` with target
  `"*"`, which an opaque origin requires. It sends only the theme and nothing
  secret. Messages:
  - widget to parent: `ready`, `size {height}`, `error {message}`,
    `prompt {text}` (decision 3);
  - parent to widget: `theme {mode, variables}`.
  A small bridge script in the prologue sends `ready`, sends the size from a
  `ResizeObserver`, reports `error` and `unhandledrejection` events, and
  applies `theme` messages. It exposes `window.onyx` (`theme`,
  `onThemeChange(callback)`, `sendPrompt(text)`).
- **Resource abuse:**
  - The iframe mounts only when the call's arguments are complete, and only
    when the card is near the viewport (the Mermaid `IntersectionObserver`
    pattern). A widget stays mounted after it mounts, so it keeps its state.
  - Watchdog: with no `ready` within 5 s, the card shows "This visual did not
    load", removes the iframe and shows the source. Chromium can run sandboxed
    frames in another process. Other browsers run them on the page's thread,
    where an endless loop can still freeze the tab. This case is rare, needs
    model-written code that loops, and ends when the user reloads. More
    machinery is not worth it.
  - Height is limited to 80–1600 px. Taller content scrolls inside the frame.
- **Downloads keep the policy.** A downloaded `.html` file has the same
  prologue (CSP and bridge), so opening it locally does not open the network.

### 2. Libraries

**Recommendation: self-hosted copies served by Onyx, and plain SVG, HTML and
JavaScript first.**

- Serve Chart.js (UMD build) and D3 (UMD build) from the web server at fixed
  paths, `/widget-libs/chart.js` and `/widget-libs/d3.js`. They come from pinned
  `web/package.json` dependencies and are copied to `web/public/widget-libs/` at
  build time, so Dependabot updates them. Air-gapped deployments work, because
  the files come from the same server as the app. The CSP allows only that path.
- A saved widget names the path, so a path stays valid. A same-major upgrade
  keeps the path. A new major version gets a new path, and the old path stays.
- A public CDN is not used. Air-gapped customers cannot reach it, a CDN URL can
  carry data in its path, and the CSP would need a third-party host.
- No other libraries are offered. The guidance says that plain SVG covers
  diagrams and art, and that Chart.js covers standard charts. D3 is for custom
  data visuals.
- Fonts: the prologue declares the user's current interface font (from
  `--font-interface`) with absolute URLs under `<origin>/fonts/`. The fallback is
  the system font stack.

### 3. Elicitation and interactivity

**Recommendation: a widget can put a message in the composer. The user reads
it and sends it.**

- `window.onyx.sendPrompt(text)` posts `prompt {text}`. The parent accepts it
  only when all of these are true:
  - the iframe has focus (`document.activeElement` is the iframe). The iframe
    gets focus only from a click or a Tab into it, so this is the user-gesture
    check. A widget cannot prove a gesture from inside the frame.
  - the text is plain text of at most 4,000 characters;
  - at most one message per second per widget;
  - the transcript has a composer. Shared chats and other read-only views have
    none, and `sendPrompt` does nothing there.
- The parent puts the text in the composer (`setMessage` when it is empty,
  otherwise `pasteText` after a blank line) and focuses it. The user sees the
  exact text and presses Send. Nothing is sent automatically. The message then
  goes through the normal turn, tool approvals included.
- `AppPage.tsx` provides the composer through a context, in the same way as
  `PublishedFilesPanelContext`. The widget card reads it.
- `show_widget` does not wait for input. The model's turn ends as usual. The
  user's next message carries the values.
- **The `elicitation` guidance** says: a widget collects input that multiple
  choice cannot express well (ranges, several fields, a configuration, a
  priority order). It ends with a clear button that calls
  `window.onyx.sendPrompt` with a complete, readable message that states the
  values. `ask_user_question` suits one to four multiple-choice questions.
- Later (not in this plan): widget runtime errors and values going back to the
  model without the composer.

### 4. Theme

**Recommendation: inject the current tokens into the `srcdoc`, then send
changes by message.**

- The web defines one small, stable list of widget variables, each mapped to an
  Onyx token. Examples: `--color-text`, `--color-text-muted`,
  `--color-background`, `--color-surface`, `--color-border`, `--color-accent`,
  `--color-positive`, `--color-negative`, `--color-warning`,
  `--color-series-1` to `--color-series-8`, `--font-sans`, `--font-mono`,
  `--radius`. The guidance teaches these names. Stable names keep saved widgets
  working when Onyx renames its own tokens.
- The values come from `getComputedStyle(document.documentElement)` after the
  theme class is set. This reads admin theme changes and the user's font
  preference. Use the Mermaid branch's token reader, moved to a shared module
  and used by both features.
- The `srcdoc` is built once per mount with the theme at mount time, and it
  includes `color-scheme`. A new `srcdoc` would reload the widget and lose its
  state, so a theme change (`useTheme().resolvedTheme`) posts
  `theme {mode, variables}` instead. The bridge sets the variables on `:root`,
  sets `data-theme`, and calls the `onThemeChange` callbacks. CSS that uses the
  variables changes at once. Script code that copied colors (Chart.js) redraws
  in its callback. The guidance shows this.
- The card background shows through. The bridge sets a transparent `body`
  background.

### 5. Streaming UX

**Recommendation: a placeholder card with progress and live source, then the
visual when the arguments are complete. No live preview.**

- While `widget_code` streams, the card shows its title, a loader with the
  amount written ("Drawing · 12 KB"), and a "Show code" toggle that shows the
  code as it streams (the Mermaid `CodeBlockBody` frame).
- The iframe mounts once, when the call's arguments are complete. A live preview
  of partial HTML would run partial scripts again on each update and would
  flicker. A live SVG preview is possible later.
- The timeline step stays, as for every tool: "Drawing {title}", then
  "Drew {title}", with no body. The card follows its step, as generated images
  do.
- **Error states**, each with the source view kept:
  - argument validation fails (size, title): the step shows the tool error;
  - the widget throws: a notice row above the visual, with the first line of
    the message, and the visual stays;
  - no `ready` in 5 s, or the frame navigated: the visual is replaced by the
    notice;
  - the user stopped the run mid-call: "Stopped", with the partial source. An
    interrupted call never mounts.
- **Card actions:** show or hide the code, copy the code, download.

### 6. Persistence, size limits and token cost

- **Storage:** the saved tool call arguments. No new table, column or file.
  Replay builds the start packet from them.
- **Limits:** `widget_code` at most 64 KB (about 16k tokens, within one model
  output). `title` matches `^[a-z][a-z0-9_]{0,63}$`. An argument that is too
  large or a title that does not match fails with a `ToolCallException` that
  tells the model what to change.
- **Tool result to the model:** one short line, for example
  "Shown to the user as `sales_by_region`." The browser's render result does not
  go back to the model.
- **History:** the widget code stays in the model's history as the arguments of
  its own call, as for every tool. The model needs it to change the visual in a
  later turn ("make the bars blue"). Prompt caching and compaction handle long
  chats.
- **`read_me` cost:** each module is at most about 1,500 tokens. The core part
  (environment, theme variables, sizing, accessibility, libraries) is about
  1,000 tokens and comes with every call.

### 7. Enablement

**Recommendation: on by default, with the admin and user controls that exist
for built-in tools.**

- One `tool` row, display name "Visuals" (`in_code_tool_id="ShowWidgetTool"`),
  seeded by a migration and attached to the default agent (persona 0). Agents
  that admins make can turn it on in the agent editor. Admins can turn it off
  for all agents with `Tool.enabled`, and users can turn it off per message in
  the chat's tool toggles. The one row gives both model tools, so `read_me`
  never comes without `show_widget`.
- `is_available` is always true: the tools need no provider.
- **Origins:** offer the tools only to clients that show the transcript in a
  browser: `WEBAPP`, `CHROME_EXTENSION`, and `UNSET` / `UNKNOWN` (which includes
  scheduled tasks, whose chats open on the web later). Leave them out for
  `SLACKBOT`, `DISCORDBOT`, `WIDGET`, `DESKTOP` (the launcher), `MOBILE` and
  `API`. This follows the sandbox origin gate in `process_message.py:654-663`.
  Update the `MessageOrigin` docstring, which says that origins are for
  telemetry and the sandbox gate.
- **Mermaid or `show_widget`.** The rule goes in the `show_widget` description,
  which the model sees only when the tool is offered, and is repeated in the
  `diagram` module. It also reaches agents with a custom prompt, which lose the
  Mermaid line. Suggested text: "A mermaid code block is the quickest way to
  draw a flowchart, a sequence, a timeline or a state diagram, and the reader
  can copy and edit its source. `show_widget` suits data charts, diagrams with
  a custom layout, mockups, art and interactive visuals." With `show_widget`
  in place, the Mermaid line in `DEFAULT_SYSTEM_PROMPT` drops "and charts such
  as pie charts" (see the open questions).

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
     `name`, `CodeModeExposure.DIRECT` (the guidance and the code must reach
     the model and the stream directly, not a program), `strict=True`
     definitions and new ranks `WIDGET_GUIDE` and `SHOW_WIDGET` after
     `IMAGE_GENERATION` in `ToolRank`. The module docstring states the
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
     scripts), the widget variables and their meaning, light and dark
     behavior and `window.onyx.onThemeChange`, sizing (full column width,
     height follows content, the column width per platform), accessibility
     (a `<title>` and `role="img"` for SVG, labels, contrast from the
     variables, keyboard reachable controls, text instead of color alone), the
     libraries and their exact `<script>` tags, and the size limit;
   - `chart`: Chart.js setup with the series variables, redraw on theme
     change, `responsive: true` with a fixed-height container;
   - `data_viz`: picking a chart form, labeling axes and units, sorting,
     direct labels instead of legends where possible, D3 for custom forms;
   - `diagram`: SVG layout, arrows, text sizing, when Mermaid is the better
     choice;
   - `mockup`, `interactive`, `art`: layout from the variables, state in
     JavaScript memory, animation that respects `prefers-reduced-motion`;
   - `elicitation`: decision 3.
3. **Descriptions.** `read_me`: what each module covers, and that it gives the
   theme variables and libraries that `show_widget` uses. `show_widget`: what it
   shows, the two modes, the Mermaid rule, and "read `read_me` first for the
   modules you use". Add the longer description to
   `calculate_reserved_tokens`.
4. **Registry and construction:** add `ShowWidgetTool` to `BUILT_IN_TOOL_TYPES`
   and `BUILT_IN_TOOL_MAP`. In `_construct_tools_impl`, its branch appends both
   tools with the row's ID when the turn shows widgets. `process_message.py`
   finds the value from the origin, next to `owned_turn`. The value reaches
   `construct_tools` through the turn setup that `chat/execution.py:1194` reads.
5. **Migration:** seed the row and attach it to persona 0 (copy
   `d3fd499c829c_add_file_reader_tool.py`). Keep one migration for this
   change. Add a `TOOL_VISIBILITY_CONFIG` entry only if the defaults are wrong
   (they allow chat and agent-editor selection).
6. **Packets:** add `StreamingType.SHOW_WIDGET_START` and `ShowWidgetStart
   {title, widget_code, complete}` to
   `server/query_and_chat/streaming_models.py` and `PacketObj`. Add the
   `ToolRenderer._start_objects` branch: `complete` is
   `call.arguments_complete`, so an interrupted call replays as stopped. Add
   `show_widget` to the set that streams string arguments
   (`PROMPT_ARGUMENT_TOOLS`). Rename that set to describe what it does
   (arguments streamed as text), because it is no longer only prompts.
   No `details` type: the result has no data that the display needs.
7. **Docs and maps:** `documentation/overview/core_features/` (a page for
   visuals or a section of `chat.mdx`) and the admin chat features page; the
   feature map documents `tools-framework.md` (built-in list, one-shape note),
   `streaming-protocol.md`, `chat-frontend.md` and `mobile-app.md`.

### Web

1. **Types:** `ShowWidgetStart` in `web/src/app/app/services/streamingModels.ts`,
   the tool ID and icon in `web/src/lib/tools/constants.ts`, and each set listed
   by the `packet-type-web-sets` recipe.
2. **Placement:** extend the generated-image path instead of adding a second
   one. In `packetProcessor.ts`, `generatedImages` becomes a list of placed
   outputs (an image, or a widget with its streamed text and completeness),
   keyed by placement. `buildSectionSegments` places each output after its step
   in the same way. The `images` segment becomes an `outputs` segment that
   renders `GeneratedImageGrid` or a widget card for each item.
3. **Step renderer:** `ShowWidgetToolRenderer` in
   `web/src/lib/timeline/chat/renderers/` for the one-line step, added to
   `findRenderer`.
4. **Widget card** in `web/src/sections/chat/` (or next to the image grid):
   the `CodeBlockBody` frame with `controls`, `notice` and `view` from the
   Mermaid branch, the lazy mount, the watchdog, the load counter, the height
   clamp, and the actions.
5. **Widget document** in `web/src/lib/widgets/`: pure functions that build the
   `srcdoc` and the downloaded file from `(code, mode, theme variables,
   origin)`. One builder serves both, with no single-caller helpers: the
   prologue (doctype, CSP, theme style, font faces, bridge script), then the
   body. SVG mode puts the SVG in the body. An SVG download puts the resolved
   variables in a `<style>` as the first child of the root `<svg>`. The mode
   rule (`code.trimStart().startsWith("<svg")`) is in one place.
6. **Bridge and protocol:** the bridge script as a static string module, and
   one typed message parser (with the size limits) that the card uses.
7. **Composer access:** a context from `AppPage.tsx` that gives
   `setMessage`, `pasteText` and focus. Shared chats do not provide it.
8. **Libraries:** pin `chart.js` and `d3` in `web/package.json`, and add a build
   step that copies their UMD files to `web/public/widget-libs/`. Make sure the
   `proxy.ts` matcher serves the path without sign-in, like other static files.
9. **Theme tokens:** the shared token reader (from the Mermaid branch) and the
   widget variable map.
10. **i18n:** new `chat.messages.widget.*` strings in every locale file.

### Mobile and other clients

- **Mobile:** add `ShowWidgetStart` to the packet sets and a small renderer
  that shows the title and "Open this chat on the web to see this visual"
  (`mobile/src/components/chat/renderers/findRenderer.ts`, `mobile/src/chat/tools.ts`).
  No WebView. Mobile turns do not offer the tool, but chats started on the web
  open on mobile.
- **Desktop launcher, CLI, ACP, website widget:** no change. They ignore the
  packet, and none of them offers the tool. The desktop main window is the web
  app.
- **Slack, Discord, API:** no change, because those turns do not offer the
  tool. A chat that a Slack user continues on the web gets the tool on its web
  turns.

## Important notes

- **Order with the Mermaid branch.** This work uses the Mermaid branch's
  `CodeBlockBody` props and token reader. Land it after `feat/mermaid-diagrams`
  merges, or stack on it. Do not copy those parts.
- **Strict page CSP.** A `srcdoc` document inherits the page's CSP. With
  `WEB_STRICT_CSP_ENABLED=true`, inline scripts are allowed (`'unsafe-inline'`),
  and `/widget-libs/` is same-origin. How the inherited `'self'` matches in an
  opaque-origin document must be proven by the e2e test with strict CSP on. If
  it fails, add the widget library path to `proxy.ts` instead of weakening the
  widget policy.
- **Base URL.** A `srcdoc` document resolves relative URLs against the page,
  so `/widget-libs/…` works. The CSP lists the absolute origin, because
  `'self'` is opaque there.
- **Shared chats** (`SharedChatDisplay.tsx`) render widgets with the same
  card, without `sendPrompt`. Another user's browser runs the code there, so
  the sandbox matters there too.
- **Subagents** receive the configured tools, so they can call `show_widget`.
  The nested placement used for images covers code mode calls. Check in QA how
  a subagent's widget shows. See the open questions.
- **Multi-model turns:** each model's response places its own widgets. No
  special case.
- **Hot path:** a long chat with many widgets mounts only those near the
  viewport. The `srcdoc` string is built once per mount. Each card filters
  `message` events by `event.source`, with no work for other frames. Argument
  deltas use the 0.25 s report interval that exists.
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
- Unit: the tool definitions are identical for every `ToolFamily`.
- Unit, renderer: a complete `show_widget` call gives `ShowWidgetStart` with
  `complete=True`. An interrupted call gives `complete=False` with the partial
  code. Streaming the arguments gives `ToolCallArgumentDelta` packets for
  `widget_code`.
- Integration (mock LLM, real database): a chat turn that calls `read_me` and
  then `show_widget`. Reloading the session replays `ShowWidgetStart` with the
  same code. The tool result is the short line.
- Integration: construction offers both tools on a `webapp` turn and on the
  default agent. It offers neither on `slackbot`, `mobile` or `api` turns, nor
  when `tool_options` excludes the row, nor when `Tool.enabled` is false.
- Each regression test must fail without its fix: revert, see it fail,
  restore.

### Web (Jest)

- The document builder: the CSP meta comes before any widget content, even
  when the code has its own `<head>`, `<meta>`, `<base>` or doctype. SVG mode
  and HTML mode. Theme variables. The downloaded SVG has the resolved
  variables, and the downloaded HTML has the policy.
- The message parser: refuses another `source`, an unknown type, a wrong shape
  and a payload that is too large. Height is limited.
- `sendPrompt`: refused without focus, over 4,000 characters, faster than once a
  second, and without a composer. Accepted: fills an empty composer, appends to
  a draft.
- The card: placeholder and progress while streaming, mount on completion,
  watchdog error, navigation error, runtime error notice, stopped state,
  show-code toggle, download file names, a theme change posts a message and
  does not change `srcdoc`.
- Placement: a widget follows its step, in the same way as images, for direct
  and code mode calls.
- A Jest test reads the backend guidance files and checks that each widget
  variable that they name is in the web variable map, and the reverse. The
  same test checks the library paths.

### Playwright (mock LLM)

Copy the harness of `web/tests/e2e/chat/mermaid_diagram.spec.ts`. Run against
a scratch stack or CI, never against the user's stack.

- An SVG widget and an HTML Chart.js widget render, fit the column, and the
  height follows content. Reload shows them again. Download gives
  `<title>.svg` and `<title>.html`.
- A light/dark switch re-themes a widget without a reload: a counter in the
  widget keeps its value.
- Security probes inside a widget, with route interception that records every
  request to a test host (for example `exfil.test`) and asserts none:
  `fetch`, XHR, `sendBeacon`, WebSocket, `<img>`, CSS `url()`, `@font-face`,
  `<link rel=prefetch>`, a form post, `window.open` and `top.location`.
  `document.cookie`, `localStorage` and `window.parent.document` throw.
  `RTCPeerConnection` is undefined. A self-navigation shows the error state.
  A forged `prompt` message from the page or from another frame changes
  nothing.
- `sendPrompt` after a click fills the composer, and sends nothing.
- Run the security probes once with `WEB_STRICT_CSP_ENABLED=true`, with
  Chart.js loading.

### Eval and manual QA

- Eval across Claude, OpenAI and Gemini models on a fixed set of prompts
  ("chart this table", "draw our architecture", "a mortgage calculator", "a
  flowchart of this process", "let me pick the settings"). Record: tool choice
  (Mermaid, `show_widget`, a table, `ask_user_question`), a `read_me` call
  before the first `show_widget`, the modules requested, code within the
  limit, no runtime error, and the variables used instead of literal colors.
- Manual QA: desktop app main window; Chrome extension side panel; a shared
  chat link; mobile shows the "open on the web" row; Safari and Firefox
  rendering and the theme switch; a long chat with 20 widgets scrolls
  smoothly; an air-gapped-style stack with no internet access loads Chart.js
  and D3.

## Open questions for the user

1. **Libraries:** Chart.js and D3 (recommended), or Chart.js only?
2. **Elicitation:** fill the composer for the user to send (recommended), or
   send directly after a confirmation in the card?
3. **Origins:** leave the tools out for `MOBILE` and `API` turns
   (recommended), or offer them to the API too, whose callers get the source in
   `tool_arguments`?
4. **Default for new agents:** on by default in the agent editor, or only on
   the default agent?
5. **Mermaid line:** drop "and charts such as pie charts" from the Mermaid line
   in `DEFAULT_SYSTEM_PROMPT` when this lands?
6. **Subagents:** let subagents show widgets in their cards, or keep the
   tools to the root agent?
7. **Limit:** is 64 KB for `widget_code` right?
8. **Sequencing:** stack on `feat/mermaid-diagrams`, or wait for it to merge?
