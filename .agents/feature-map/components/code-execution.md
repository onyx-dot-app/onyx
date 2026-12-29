# Code Execution

> Onyx has no Python tool: in a chat with a harness sandbox, the model runs
> Python with the sandbox shell tool. Code mode's run tool (`execute_code`) runs
> a Python program that calls the other chat tools in local Monty sandbox
> workers, and the sandbox tools run commands, edit files and publish files
> in the user's Firecracker VM.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE

---

## User experience

- **An end user** asks for a calculation, a chart or a file conversion. The
  assistant writes Python, the user sees the code, then the output as it
  streams. Files that the code writes, such as a chart or a CSV, appear as
  downloads. Files that the user attached to the chat are available to the code.
- **With code mode on (the default)** (`CODE_MODE_ENABLED=true`), the chat model gets a
  run tool and a wait tool instead of the tools it can nest, when it has
  any. Every model gets the run tool `execute_code`; each tool family gets its
  own wait tool and argument shape
  (`backend/onyx/tools/tool_implementations/code_mode/shapes.py`): `wait` for
  OpenAI and all other models, `poll` for Claude models. A
  preferred Action that became a function is named as one in the reminder. One program can run
  several searches and MCP calls in parallel and print only what the answer
  needs. Each program runs in a cell. When the cell still runs after
  `yield_time_ms` (`timeout` for Claude models; default 30 s) or calls
  `yield_control()`, the call returns the output so far and the cell keeps
  running. The model gets the rest with the wait tool, or stops the cell with
  `wait(terminate=true)` (`poll(terminate=true)`).
- **The user sees the tool calls, not the code.** Each tool call that a
  program makes shows as its own timeline step, the same as a direct call:
  searches, MCP and custom tools, URL reads, images. The program, its output,
  cells and wait calls stay hidden. A call that is still running when
  its cell yields shows as running until it ends or the response stops it.
  While a program works between calls, the timeline header reads "Working".
  Images that a program generates show above the answer. A program shows an
  image to the model with `await image(ref)`: a chat file ID, such as an MCP
  tool's `fileId` or a generated image's `file_id`, or a VM path. The images
  of the tools that a program calls go to the model only through image().
  Each program starts
  fresh; a program keeps JSON values for later programs of the chat, also in
  later messages, with `store()` and `load()`.
- **Python runs only in the sandbox.** The Code Interpreter service, its
  admin page and the `run_python` tool are gone (migration `78c400af5cba`
  deletes the `PythonTool` row). In a chat with a harness sandbox, the model
  writes Python and runs it with the shell tool; the runtime image has
  pandas, NumPy, Matplotlib, openpyxl, python-docx, python-pptx, pdfplumber
  and Pillow (`deployment/craft-runtime/requirements.in`). A chat without a
  sandbox cannot run code. Older chats still show their saved Python steps
  ([[#run-python-result-json]]).
- **With harness sandboxes** (the container backend,
  `SANDBOX_CONTAINER_HARNESS=true` with `auto` or `pod`; or Firecracker,
  `SANDBOX_RUNTIME=firecracker` and `SANDBOX_FC_TEMPLATE`, with `auto` only
  while a live registered node reports a compatible template of that tag),
  every chat agent gives the model a shell tool
  (`bash` for Claude models, `exec_command` for all other models),
  `write_stdin` and file tools: `edit` and `write` for Claude models (in
  the shapes of Claude Code's Edit and Write), `apply_patch` for all other
  models. This applies except in anonymous,
  incognito and multi-model turns and in Slack and Discord bot turns (bots
  get service-account sandboxes later). Admins cannot turn them off
  per agent, and users cannot pick or force them. Commands run in the user's
  private VM, in the chat's session directory, whose files stay for later
  turns. The user sees each command and its output as it streams, and the
  files that each patch, edit or write changed, on the same patch card: one
  diff per file, with `+N -M` line counts in the step header. While
  the model writes a `write` or `edit` call, the card names the file; an
  `apply_patch` card names the files and counts them. With
  `library_create_library_file` the model gives files from the VM to the user
  as download cards; with `content` it gives text that it wrote in the same
  call, which the publish writes to the path in the VM first; owners and viewers of a shared chat can download them.
  While `LIBRARY_ENABLED` is on, a publish and a new `library_write` document
  go to the top of My files; while it is off, a publish stays a chat file and
  the tools reach only the files of this chat.
  A VM file that an answer only links stays scratch: the link reads it from
  the owner's VM (`GET /chat/sessions/{id}/vm-file`) and nothing stores it. A
  chat file from a publish with the Library off, or from before the Library,
  moves in by the indexing beat once the Library is on
  (`db/library_backfill.py`), or at once by a publish of its path or by a
  save: the
  user's Save to Library, or `library_manage_library`'s `save_to_library`
  operation (the `artifact` tool's `save_to_library` action), which the model
  calls only when the user asks
  ([[library#only-a-save-places]]). With `library_list` and
  `library_prepare_materialize` the model finds, sorts and filters the user's
  Library files and this chat's files and copies them into the current
  chat's working directory (generic tool cards), and with
  `library_replace_library_file` it adds a version to one of them;
  `library_manage_library` renames them, restores an older version, adds a
  copy of any of their versions as a new version, or deletes them after the
  user approves. With `library_read` and `library_find` it reads numbered
  lines or pages of any version of them and finds lines in them, on the
  server, without the VM, and with `library_search` it finds them by
  content, name and title, with snippets. `library_list`, `library_read`
  and `library_write` are tools of their own in every owned turn while
  `LIBRARY_ENABLED` is on, with or without a VM (`tools/tool_implementations/sandbox/sandbox_tools.py:DOCUMENT_TOOLS`): a model that saw only
  `library_write` by name called it to "read" an attached file and
  overwrote it. `library_create_library_file` (publish) is a tool of its
  own in code mode too: with publish only in programs, a model that had
  made a deck polled `library_list` and wrote placeholder documents. In
  code mode the others are the
  deferred group `library`; `library_edit` is listed in the run tool's
  description in every turn, and the group's line names the
  Library in the user's words (`prompts/sandbox_tools.py:LIBRARY_NAMESPACE_DESCRIPTION`).
  The program search also matches a group's line (`tools/tool_implementations/code_mode/stubs.py:_searchable`).
  Claude models get the same operations as one
  `artifact` tool instead (actions publish, list, read, rename, restore,
  save_to_library and delete; list with a query searches; read shows text, finds text with
  `query`, or copies with `out_dir`), in its own deferred group `artifact`,
  for compatibility with how they work with artifacts. Every result links
  each version as
  `{WEB_DOMAIN}/app/artifacts/<artifact_id>/v<N>`, which opens the file in
  the output panel.
  While the admin setting `browser_enabled` is on and Firecracker can serve
  (`microvm/availability.py:browser_tools_available`; container sandboxes
  have no browser yet and refuse browser calls), the model also gets the
  browser tools (`browser_open`, `browser_navigate`, `browser_snapshot`,
  `browser_act`, `browser_wait_for`, `browser_evaluate`, `browser_status`,
  `browser_dialog`), which drive the chat's own tabs in the VM's one Chrome;
  the user can watch the tabs live and take control of one. In code mode
  they are DEFERRED functions of the `browser` group, because the Chrome
  switch and the extension's connection can change during a chat.

---

## Scope

This component owns code mode's sandbox driver, tool
stubs, program store, model-facing text, `CodeModeTool` and its result
details, and the sandbox tools (`exec_command`, `write_stdin`,
`apply_patch`, `edit`, `write`, `library_create_library_file`, `library_list`,
`library_prepare_materialize`, `library_replace_library_file`, `library_manage_library`,
`library_read`, `library_find`, `library_search`, `artifact`, and the browser tools) and the
artifact operations that they share. The live view routes and the browser service in the VM
belong to [[craft-sandboxes]]. Code mode's packets and replay belong to [[streaming-protocol]], and
the shared reader of result documents belongs to [[citations]].

It does not own:
- Access to generated and published files. They use the chat-session stamp
  and the `chat_artifact` versions that [[file-store-and-user-files]] defines.
- The sandbox runtimes ([[craft-sandboxes]]). They are a separate system. The sandbox tools call their
  `HarnessSandbox` client, which [[craft-sandboxes]] owns.

---

## Architecture

```
run / wait tools (code mode; a cell per program, a store per chat)
  chat/execution.py:create_chat_agent   ChatFeature(code_mode=CODE_MODE_ENABLED); the agent
                                        takes its shapes from llm.config.tool_family. The
                                        flag is saved in ChatFeatureState.code_mode, and
                                        restoration uses the saved value, not the env flag
  llm/interfaces.py:LLMConfig.tool_family
                                        ToolFamily.CLAUDE when model_capabilities.
                                        is_claude_model(model_identity_names) holds, else
                                        OPENAI: the one family decision; the family picks
                                        each tool's shape (an X_SHAPES lookup)
  code_mode/shapes.py:CODE_MODE_SHAPES  one CodeModeShape per family: run/wait tool names
                                        and argument models (tools/models.py:ToolArguments
                                        [RunRequest] / [WaitRequest] subclasses), and the
                                        argument names that the prompt and host functions
                                        use: run_yield_argument and the search function's
                                        search_name and search_limit_argument, from which
                                        the shape builds the search stub (search) and
                                        code_mode/shapes.py:SearchHost builds its host
                                        function; and the describe function,
                                        if any.
                                        with_code_mode builds CodeCells(shape); the run and
                                        wait tools and the cells read the shape there. Every
                                        shape's run tool is execute_code. OPENAI: run
                                        (code, yield_time_ms, max_output_tokens) / wait
                                        (cell_id, yield_time_ms, max_tokens, terminate),
                                        tool_search(query, limit) -> {"tools": [...]} and
                                        ALL_TOOLS, as Codex; token budgets convert to
                                        characters through tool_implementations/utils.py:
                                        output_chars_from_tokens. CLAUDE: run
                                        (code, timeout) / poll (cell_id, timeout,
                                        terminate), search_tools(query, max) and
                                        describe_tool(name); DEFAULT_MAX_OUTPUT_CHARS. Each
                                        argument model's request() gives the RunRequest /
                                        WaitRequest that CodeCells serves, so the engine is
                                        the same for every shape. Extra arguments are
                                        ignored (non-strict definitions)
  RUN_TOOL_NAMES / WAIT_TOOL_NAMES /    every shape's names; the renderer, spill limits
  CODE_MODE_TOOL_NAMES                  and other name-keyed checks read these sets.
                                        Calls under other names, such as exec or repl,
                                        replay as generic tool cards
  code_mode_tool.py:with_code_mode      ChatFeature only: by Tool.code_mode_exposure, DIRECT
                                        tools stay direct; IMMEDIATE and DEFERRED ->
                                        CodeModeTool(inner, cells=CodeCells(shape), ...)
                                        and WaitCodeTool(cells, programs), which read the
                                        shape from the cells; each DIRECT tool's
                                        Tool.call_style names program functions as
                                        tools.<name>, and the run tool takes the
                                        sequence_group that it shares with DIRECT tools; the definitions stay
                                        fixed for every step, the final step included. The
                                        shape names the tools in every model-facing text
                                        (descriptions, notes, rejections, restored results)
  chat/restoration.py:restore_chat_agent
                                        the active LLM's family, as restored children and
                                        sandbox tools use (a parked run resumes only on its
                                        own model). A call that started, then waited for
                                        nested input or child runs or lost its owner, and whose
                                        tool is gone gets agents/tool_execution.py:
                                        STOPPED_CALL_MESSAGE (it may have had effects). A
                                        direct call of another shape's tool or program
                                        function, copied from history, gets a hint that
                                        names this shape's (chat/agent.py: ChatFeature's
                                        unknown_tool_hint)
  CodeModeTool.operation_names          how the preference reminder names a preferred tool
                                        that became a function (prompt.py:
                                        program_function_operation)
  chat/prompt_utils.py:callable_tools   offered tools, then each tool's inner_tools; the
                                        prompt reads both and adds CODE_MODE_GUIDANCE (with
                                        the shape's run name) when code mode applies; in
                                        both modes
                                        SearchTool._run, not the prompt, caps queries at 3
  stubs.py:build_tool_stubs             function names from Tool.code_mode_function_name
                                        (its qualified_name, such as an MCP tool's model
                                        name, else `<namespace>__<name>`), as
                                        methods of `class tools` (programs call
                                        `await tools.<name>(...)`);
                                        `listed_text` (no DEFERRED ones, in the description);
                                        `program_text(code)` types one program: the listed
                                        functions, the DEFERRED ones whose names the code
                                        uses, and the imported modules; the shape's search
                                        function (tool_search.py, BM25), also without
                                        DEFERRED ones, and its describe function, if any,
                                        scoring the name, namespace and description plus
                                        PARAMETER_WEIGHT times a separate score of the
                                        argument schema's property names and descriptions
                                        (tool_search.py:ToolIndex.search)
  CodeModeTool._run -> CodeCells.start  MAX_OPEN_CELLS per response, MAX_RUNNING_CELLS per
                                        process (else BUSY_MESSAGE); cell id = 1 + the highest
                                        id in the branch; store snapshot = store.py:store_snapshot
    CodeCell                            a driver thread runs the program inside a
                                        code_mode_cell span (status, duration, call count,
                                        tool names); the call returns at its yield time
                                        (yield_time_ms, or timeout for Claude), at
                                        yield_control(), or at the end
      execute_program                   sandbox.py: checkout a new Monty worker (the wait
                                        observes Stop), feed the imports of IMPORTABLE_MODULES
                                        and of the `tools` module (_tools_module),
                                        type-check tool and store/load calls against the
                                        program's stubs, feed_start
        FunctionSnapshot                `tools.<name>` call -> CodeCell._call on a thread
                                        (a bare tool name is a NameError), at most
                                        MAX_CONCURRENT_TOOL_CALLS per cell and
                                        an equal share of MAX_TOOL_CALL_THREADS per process
                                        at once (the rest queue); store()/load()/yield_control() answered at
                                        once; image() (CodeCell._image) runs on a call thread
                                        as a tool call does, not counted as one;
                                        a sleep is a deadline in the run, no thread
        FutureSnapshot                  no call or sleep finished: keep the worker and wait on
                                        an event (a call ends, a thread frees up, the cell's
                                        cancellation, a waiting program claims this worker);
                                        on the last, dump the snapshot (within
                                        MAX_SUSPENDED_BYTES), return the worker, and
                                        load_snapshot on a new worker once its calls end,
                                        or RESUME_BATCH_SECONDS (0.1 s) after the first ends
        _watched                        while a worker computes, SIGKILLs it on the cell's
                                        cancellation, or by timer at the lifetime; the crash
                                        maps to cancelled / timed_out
        program end                     calls never awaited are not waited for: started ones
                                        in SandboxResult.unawaited_calls, cancelled by the
                                        cell; queued ones in unstarted_calls, never run
      CodeCell._run_call                inner_tool.run(ToolInvocation(CodeModeCall.id,
                                        trace_metadata: call id, cell id, index, function
                                        name), the observer's ToolContext, a CitationAllocator
                                        block when code_mode_result.cites), inside
                                        cancellation_scope(cell signal)
        stubs.py:program_value          converts the result by Tool.code_mode_result
      progress                          CodeModeCallStarted/Progress/Finished, CodeModeStdout,
                                        sent to the observer or buffered until the next one
  WaitCodeTool._run -> CodeCells.wait   the cell's one observer: output and calls since the
                                        previous observation, the final result, or
                                        terminate=true stops the cell; for a closed cell,
                                        a sentence that names where its saved results
                                        hold its end (tools/tool_implementations/code_mode/prompt.py:closed_cell_text)
  each observation                      taken under the cell lock, formatted after it:
                                        prompt.py:format_content (model text, cut once
                                        in the middle to the call's character budget:
                                        max_output_tokens / max_tokens times
                                        APPROX_CHARS_PER_TOKEN for OpenAI, 40,000
                                        by default and for Claude, at most
                                        160,000) and
                                        CodeModeExecutionResult (each part cut to the
                                        same budget): a CellWindow
                                        (stdout, calls, commit at the program's end,
                                        tool_call_count) with cell_id, observation and status
                                        (running while the cell runs)
  chat/agent.py:ChatFeature._finished_cells (RunHooks.on_finish) -> CodeCells.finish
                                        stop every open cell; a ToolResultAmendment with the
                                        result of each observation Stop interrupted, and one
                                        with a CellClosing for each cell whose last saved
                                        observation is running
  chat/agent.py:ChatFeature._prepare_step (a run's first step) -> CodeCells.reopen
                                        empty cells for the next run of the same agent (a
                                        message or results to an idle child) after finish
  chat/agent.py:ChatFeature._suspended_cells (RunHooks.on_suspend) -> CodeCells.suspend
                                        the same when the run suspends (see
                                        ToolInvocation.run_work), with reason="suspended";
                                        later calls can start cells. A cell whose program
                                        waits for input stays parked
  ChatFeature.capture_state / restore_state  CodeCells.saved / restore: a parked cell is a
                                        SavedCodeCell in ChatFeatureState.code_cells; its
                                        dump goes to the file store at handoff, under a
                                        unique ID (chat/restoration.py:persist_checkpoint_files)
  CodeModeTool / WaitCodeTool.resume_with_input -> CodeCells.resume
                                        build the saved cell with the current tools and
                                        continue the observation that waited, with the
                                        answers, in any process (sandbox.execute_program
                                        with `parked`)
  CodeModeTool / WaitCodeTool.continue_open_input -> CodeCells.continue_open
                                        a program that parked in the background, with
                                        no observation, continues there once each of its
                                        requests has an answer (CodeCell.continue_background)
  chat/renderer.py:CodeModeRenderer one child ToolRenderer per call, sub_turn_index = n;
                                        a closing record follows the card section end
```

```
exec_command (bash for Claude models; SHELL_SHAPES) / write_stdin / apply_patch + library_create_library_file + library_prepare_materialize + library_find + library_replace_library_file + library_manage_library + library_search | edit + write + artifact; + library_list, library_read, library_edit and library_write (DOCUMENT_TOOLS; no tool row; Tool.id is None)
  prepare_chat_turn                     ChatTurnSetup.sandbox_tools: sandbox_tools_available()
                                        (sandbox_tools_configured() for a resumed run),
                                        only for the chat's owner (not in a chat without
                                        one, which any user can open), and not for
                                        anonymous users (one VM per user), in
                                        incognito or when the request selects more than
                                        one model, and not for
                                        Slack or Discord bot turns (MessageOrigin
                                        SLACKBOT / DISCORDBOT; the chat route sets
                                        DISCORDBOT from the bot's service API key)
  chat/execution.py:construct_chat_tools builds the tools with one SandboxTurn for every
                                        agent, as it adds the skill tools; a durable resume
                                        prepares the turn again and builds them the same way.
                                        SANDBOX_TOOLS[family] (a SandboxToolset) gives the
                                        family's ShellShape, which the turn carries
                                        (SandboxTurn.shell; it names the shell tool, takes
                                        its arguments, and names it in the other tools'
                                        descriptions and results), and owns the set, by
                                        rank (tools/ordering.py)
                                        (LLMConfig.tool_family; the family picks each
                                        tool's shape): for ToolFamily.CLAUDE, EditTool,
                                        WriteTool and ArtifactTool, the tools Claude models
                                        work with; else ApplyPatchTool,
                                        LibraryCreateLibraryFileTool,
                                        LibraryPrepareMaterializeTool,
                                        LibraryFindTool, LibraryReplaceLibraryFileTool and
                                        LibraryManageLibraryTool. No turn
                                        gets both sets; a model switch leaves calls of the other
                                        set in the history, which still render. Both
                                        families also get LibraryListTool, LibraryReadTool,
                                        LibraryEditTool and LibraryWriteTool
                                        (DOCUMENT_TOOLS; SandboxToolset.turn_tools
                                        gives tools + DOCUMENT_TOOLS, without
                                        LIBRARY_ONLY_TOOLS when LIBRARY_ENABLED is
                                        off, [[library#library-enabled-gates-all]]).
                                        With the Library on, every turn with sandbox
                                        tools co-edits: sandbox tools and
                                        ChatTurnSetup.library_coedit both need owned_turn
                                        (prepare_chat_turn). library_coedit also needs
                                        ChatTurnSetup.library_access: BASIC_ACCESS from
                                        the user and the request's token, as the Library
                                        API needs (a user with no Library keeps the tools
                                        for chat files); without it construct_chat_tools
                                        offers no Library tool. A turn
                                        with no sandbox and library_coedit gets only
                                        DOCUMENT_TOOLS (list, read, edit, write) on
                                        a SandboxTurn with vm=False (list, read and write
                                        are DIRECT; edit is IMMEDIATE); it is
                                        not the sandbox turn (construct_chat_tools returns
                                        None; agent.sandbox_turn, run_store and
                                        build_system_prompt count only vm turns), and its
                                        prompt has LIBRARY_DOCUMENTS_ONLY_GUIDANCE. Each
                                        tool has one DESCRIPTION
                                        (SandboxTool.describe_in; prompts/sandbox_tools.py
                                        *_DESCRIPTION: copy, change the copy,
                                        replace; read the copy again after a merge or a
                                        conflict; copy again after "could not be
                                        updated"); _LibraryTool.conflict_message and
                                        ArtifactTool.conflict_message have one text each
                                        (texts pinned by
                                        tests/unit/onyx/tools/sandbox/test_library_tool_texts.py).
                                        The reserved-token prompt (calculate_reserved_tokens,
                                        with the first model's tool_family and
                                        library_coedit) names the same set and shell. LibraryManageLibraryTool and ArtifactTool
                                        carry ARTIFACTS_DELETE_APPROVAL (a card's scope
                                        overrides, ARTIFACTS_WRITE_APPROVAL for a forced
                                        or unruled write; no integration,
                                        `onyx:artifacts.delete`, one key for both families, so
                                        a chat grant survives a model switch); a turn whose
                                        ApprovalMode is RUN_WITHOUT_ASKING (evals) builds
                                        them with no scope, the browser tools included;
                                        the browser tools (rank BROWSER, after the family's
                                        sandbox tools) come from build_browser_tools with a
                                        BrowserBackend for ChatTurnSetup.browser_target:
                                        CHROME for the extension's side panel with its
                                        own Chrome connected (bind_chat with its window;
                                        else no browser), or a chat whose saved switch
                                        (chat_session.use_chrome) is on, even with no
                                        Chrome connected (the tools then say to connect
                                        it); a chat with no saved switch takes the
                                        request's browser, then a grant
                                        (relay.load_grant), then the user's default
                                        browser, and saves it (needs no sandbox); an
                                        automation run's chat never uses Chrome
                                        (scheduled_run_chat; PUT /browser/chrome
                                        refuses it); a
                                        parked response resumes on the browser that its
                                        checkpoint names (parked_response_browser), so
                                        an approved call fails rather than move; the
                                        side panel never gets SANDBOX;
                                        else SANDBOX with the sandbox tools when
                                        browser_tools_available
                                        (browser_enabled and chrome_browser_enabled, read
                                        once in prepare_chat_turn, off when the settings
                                        cannot be read); the token estimate counts
                                        their descriptions too
                                        (calculate_reserved_tokens browser_target)
  browser_tools.py (SEQUENTIAL, one     each call is one BrowserBackend.call:
  group)                                SandboxBrowser is one HarnessSandbox.browser_call (one
                                        Dial to the VM's browser service, named by the chat);
                                        Observed actions report actionCompleted and
                                        observationStatus. An inline text wait that
                                        expires (condition_timeout) can include
                                        the current snapshot without replaying the action.
                                        browser_extension/relay.py:ChromeBrowser pushes the
                                        call onto the installation's cache list and waits on
                                        its result list (bounded polls; a lost extension or a
                                        deadline is an "outcome unknown" error). Each call
                                        on a site without approval waits first: the Chrome
                                        tools carry CHROME_SITE_APPROVAL and
                                        ChromeBrowser.site_approval gives the per-site
                                        action `onyx:chrome.site:<origin>` (once: the
                                        grant's once_origins for the response; chat: a
                                        session grant). The sandbox asks the same way
                                        (SANDBOX_SITE_APPROVAL, `onyx:browser.site:<origin>`,
                                        separate grants) only after a live view takeover:
                                        SandboxBrowser.site_approval makes one `site` call
                                        (the service's takeover flag and the target's
                                        origin, by WHATWG URL rules: the URL, the back or
                                        forward destination, none for a blank new tab,
                                        else the tab; after a takeover also the page that
                                        the call acts on or goes to (URL and title),
                                        and the role, name and link URL of a ref or
                                        selector target and of a drag's drop target (no
                                        values or child text), which the card payload and
                                        the Auto Approve Model get; the service keeps the
                                        elements in memory under a `binding` ID, the
                                        approved act call sends it, and another, renamed
                                        or unfound element is refused with stale_ref.
                                        ariaSnapshot of one element drops Playwright's
                                        refs, so page.ts:findTarget takes a page snapshot
                                        after it) and one grant read;
                                        the scope is `auto` in an Auto chat
                                        (ChatTurnSetup.chat_auto),
                                        and keeps the sites that the call may use in the
                                        cache for that tool call only (once: that call
                                        only), keyed by chat, run ID, call ID and call
                                        digest (`browser_call_key`): provider call IDs
                                        repeat across runs. The call
                                        sends them as `origins`; the service refuses
                                        (site_not_allowed) a main frame on another site
                                        before it acts, before and after navigate and an
                                        open in the current tab (a new tab: after the load),
                                        blocks the main frame's document requests to
                                        another site during agent writes (a redirect
                                        stops before its request; withSiteGuard),
                                        and shows only the origin of such a tab, marked
                                        `redacted: true` with a `redactedReason`. After a
                                        takeover, it also refuses a call with no `origins`
                                        unless the call sends `anySite`, which only a turn
                                        that does not ask sends: a check from before the
                                        takeover cannot run the call, also when the call
                                        waited in the tab's queue during the takeover. Chrome offers
                                        no browser_evaluate and refuses upload and
                                        screenshot_path. A refusal (for example human_control:
                                        a human uses the tab) is a tool error with the
                                        browser's message. browser_open's description has the browser
                                        usage (the user can watch and take control; on a
                                        refusal, open a tab with new_tab or ask the user),
                                        and its name must stay: the web panel opens itself
                                        on its start packet. Reads (status, snapshot,
                                        wait_for) RUNS_AGAIN; the others get an
                                        interrupted result. Paths (upload, screenshot) are
                                        session-relative
  prompt_utils.py:build_system_prompt   the `# Environment` section ends the prompt with
                                        the VM's facts (prompts/sandbox_tools.py:
                                        ENVIRONMENT_SECTION): the working directory
                                        (SandboxTurn.workdir), the shell, what a save
                                        keeps, what an idle stop loses, the Python
                                        libraries and missing CJK fonts of both sandbox
                                        images, the chat files'
                                        layout in attachments/ and that long results go
                                        to a file. It is the only text that names one
                                        chat. `# Tools` has the file tools' line
                                        (FILE_EDIT_GUIDANCE) and, with the shell, the
                                        separator rule and the rule to report a failed
                                        file write (SHELL_FILE_WRITE_GUIDANCE). Each tool's own usage, such as the shell's
                                        stateless `bash -c` calls, is in its description
                                        (SandboxTool.describe_in), which names no chat and
                                        holds nothing of its files, so tool definitions
                                        are the same in every chat. The
                                        token estimate counts each family's sandbox tool
                                        descriptions (and the browser tools') at their longest. In code mode
                                        every artifact function but the listed ones
                                        is deferred, so only the deferred namespace
                                        message names its group (`library`, or
                                        `artifact` for Claude models), with the line
                                        that _LibraryTool.code_mode_namespace_description
                                        gives for both groups (LIBRARY_NAMESPACE_DESCRIPTION:
                                        what the group does, no tool names). The
                                        exposure is a class attribute, the same in
                                        every turn: library_edit is IMMEDIATE,
                                        library_create_library_file is DIRECT,
                                        library_write is DIRECT (it renders its
                                        arguments as the model writes them), and
                                        library_list and library_read are DIRECT
                                        beside it;
                                        immediate text
                                        (skills included) names the operation, such as
                                        publishing a file, never a function
  SandboxTurn.start_call                first call: the user's Sandbox row
                                        (build/db/sandbox.py:get_or_create_sandbox); before
                                        each call: HarnessSandbox.begin_turn (an error is
                                        logged, the call still runs)
  LoadSkillTool                         the load_skill tool (sandbox_tools.py; code mode
                                        DEFERRED; only for users with chat skills):
                                        skills/chat.py:load_chat_skill_files resolves the
                                        skill at the version the user runs now and builds its
                                        files (skills/skill_files.py:build_chat_skill_files) under
                                        the folder of the run-time naming, which it returns;
                                        HarnessSandbox.install_skill then sends them as one tar
                                        to the daemon's InstallSkill and waits (guest-daemon
                                        README "Skills").
  ExecCommandTool / WriteStdinTool      HarnessSandbox.exec_command / write_stdin (the
                                        browser is not a command: the browser_* tools call
                                        the VM's browser service, see browser_tools.py; each
                                        command gets a command ID in its proxy URL user; the
                                        call's sandbox/command_approvals.py:CommandApprovals
                                        shows the egress proxy's held Ask requests of the
                                        command as approval cards and keeps the call open
                                        while one waits, [[sandbox-egress-proxy#source-ip-is-identity]]); each
                                        ExecOutputDelta -> ToolProgress, which the tool
                                        stops at the call's character budget (the request
                                        of the shape's arguments: max_output_tokens x 4, or
                                        the default for bash; bash's timeout is the wait,
                                        run_in_background the shortest wait, and its
                                        description is ignored); the result is the exec
                                        header text (wall time, exit code or ending,
                                        session ID while it runs, character count) and the
                                        output that the harness kept (head, tail and the
                                        count between them), cut in the middle to
                                        the budget (40,000 characters by default, at most
                                        160,000) by tool_implementations/utils.py:cut_middle
                                        with one marker (truncation_marker) that
                                        counts every omitted character; SandboxExecResult
                                        saves that cut, and its truncated flag says the
                                        cut, the byte cap or the daemon left output out.
                                        When the cut leaves output out, full_value holds
                                        all the kept output (cut_middle with no cut),
                                        truncated only for the byte cap or the daemon. A cancel of the current signal (a
                                        Stop, or the end of the calling cell) ends the wait,
                                        kills the command (SIGKILL) and raises AgentCancelled;
                                        the stopped call has no result and renders as stopped
  ApplyPatchTool (SEQUENTIAL)           sandbox/patch.py parses; paths become session-relative
                                        (harness_base.session_relative_path); one
                                        stat_files call gets the facts of every path and its
                                        directory. A path is an existing file's device
                                        and inode, or its directory's and its name
                                        (patch.ensure_unique_targets). Add, Update and Move
                                        onto a link fail ("<path> is a symbolic link to
                                        <target>; edit that path instead"); a link out of
                                        the session or with an absolute target, a link loop,
                                        or the directory itself fails; every file is read and
                                        every result computed (at most
                                        APPLY_PATCH_MAX_STAGED_BYTES of updated files held in
                                        memory; each search is linear, and the searches of one
                                        patch read at most MAX_SEEK_LINES source lines and
                                        stop at a Stop); a Stop before the
                                        first write changes nothing; then write_file (keeps
                                        an existing file's mode) and delete_file (a link
                                        goes, not its target). No lock spans runs: a patch
                                        whose context changed fails verification, and two
                                        runs that patch one file at once can lose an edit
  EditTool / WriteTool (SEQUENTIAL)     sandbox_tools._change_file: one stat_files call; the
                                        same checks, read (_read_text) and mode-keeping write
                                        (_write_file) as apply_patch, and the same size caps
                                        (patch.FILE_TOOL_MAX_INPUT_BYTES / _MAX_FILE_BYTES;
                                        an edit whose result passes the file cap fails before
                                        it is built). edit: patch.edit_text, exact text with
                                        no fuzzy passes; only line breaks may differ. Unchanged
                                        text keeps its line breaks; new text gets the file's
                                        first one, as an apply_patch update does. An empty
                                        old_string creates a file, or fills an empty one;
                                        on a file with content it fails ("Cannot create new
                                        file - file already exists."). Errors and results use
                                        Claude Code's texts. write creates or overwrites
                                        (parents created); no read-first rule, as reads are
                                        not tracked. Both save ApplyPatchResult.
                                        The file tools and the publishing tools share one
                                        sequence_group: their calls of one step run one at
                                        a time, so a publish sees the step's earlier edits
  LibraryCreateLibraryFileTool (SEQUENTIAL)  library_create_library_file, DIRECT in code mode (DELIVERS_FILES)
                                        library.create_library_file; `file` with an
                                        optional `title`, or `files` (exactly one), and
                                        the card's `description`; saves a new file as a chat
                                        file (ArtifactAtPath, root_id NULL), then
                                        _keep_in_library moves it to My files when the user
                                        can use the Library; returns
                                        ArtifactPublished to the model, with each file's
                                        size_bytes and, for a text file, line_count
                                        (models.py:text_line_count), and its call is
                                        not run again after a lost server.
                                        artifact_operations.publish (the artifact tool's
                                        publish runs it too): at most
                                        PUBLISH_FILES_MAX_FILES (25) files a call;
                                        for each file in order: an .xlsx file first gets
                                        the values of formulas that have none
                                        (sandbox/workbook_values.fill_formula_values:
                                        HarnessSandbox.run_hook_command sends
                                        vm_fill_formula_values.py to the VM's python3,
                                        which recalculates all formulas with soffice
                                        and replaces the file; replace does the same
                                        to the copy before submit_copy; a failure only
                                        logs), then HarnessSandbox.read_file
                                        (a working-directory path, or an absolute path
                                        under ONYX_VM_FILES_ROOT; other paths are refused
                                        with a hint to copy the file into the working
                                        directory; a regular file of at most
                                        PUBLISH_FILES_MAX_BYTES, 100 MiB); for a .pdf,
                                        .pptx or .docx of at most 20 MiB,
                                        HarnessSandbox.render_preview with the first
                                        page (typed argv execs, no shell: soffice to a
                                        PDF for Office files, then pdftoppm to a 640 px
                                        JPEG, in a scratch directory under
                                        ONYX_VM_FILES_ROOT; the JPEG and an Office
                                        file's PDF come back, each None when it fails
                                        or is too large; all renders of the call share
                                        one 30 s budget (library_coedit.RenderBudget, new
                                        versions included) from the call's first read,
                                        which wakes the VM, and files after it get
                                        none; a file that the converter rejects, whose
                                        render runs out of budget or raises, publishes
                                        without them, and only a rejected file gets a
                                        note that it is likely damaged
                                        (library_coedit.UNREADABLE_FILE_NOTE), also as a
                                        new version; a Stop stops the publish); then
                                        db/chat.save_chat_artifact: a CHAT_ARTIFACT file
                                        record and the next version of the chat_artifact
                                        of its VM path in the SandboxTurn's chat session
                                        (the root chat's: subagents share the turn), with
                                        the title, in one commit.
                                        A failure, or a Stop during or after the copies,
                                        deletes the new files that the call saved. A call
                                        that names one path twice is refused first.
                                        A file whose chat path
                                        (db/library_placement.chat_file_at_path) has a
                                        file goes through the submit function from its
                                        sandbox copy (artifact_operations._publish_existing:
                                        the lookup in the user's Library, a forced save
                                        only with the approval of the call,
                                        then library_coedit.submit_copy, as a replace
                                        with no named version; with no checkout at the
                                        path the refusal says to copy first). Such a
                                        version stays when a later file fails, and the
                                        error lists it with its notes
                                        (_raise_partial_publish; a Stop ends the call
                                        with the interrupted result, so those versions
                                        go only to the log). A new file is a plain save that
                                        refuses a file made at the same time
                                        (expected_version 0, OnConflict.ASK: "make the
                                        same call again"); after the call it is recorded
                                        as a copy of version 1 at its path
                                        (library_coedit.record_publish,
                                        db/library_checkouts.record_checkout_if_unchanged:
                                        only when the checkout generation that the
                                        publish read before the bytes is still there and
                                        the row is not pending, so a copy that landed
                                        after that read, or one whose write is in
                                        flight, keeps its own checkout; a skipped record
                                        adds a note).
                                        Saves PublishedFiles (file ID, artifact ID, version,
                                        name, title, absolute path, size, MIME type,
                                        thumbnail file ID); each
                                        publish is a new file and version.
                                        save_chat_turn adds the files to the response's
                                        ChatMessage.files ([[chat-persistence]])
  LibraryListTool / LibraryPrepareMaterializeTool  sandbox_tools._LibraryTool: each
                                        library tool's arguments are the operation's
                                        typed input (models.py:LibraryRequest), which
                                        artifact_operations.run_operation runs (list_artifacts,
                                        materialize, ...) for both families: code mode
                                        DEFERRED in the group `library`
                                        (tools.library__list / __prepare_materialize, found
                                        with the shape's search), JSON_OBJECT results
                                        (ArtifactList, MaterializedItems), no saved
                                        details (the generic card shows the JSON),
                                        PARALLEL, and run again after a lost server
                                        (interrupted_result None). Errors
                                        (errors.py:artifact_errors, which every
                                        artifact operation uses, publish included): a
                                        tool error as it is, a HarnessSandboxError's
                                        message, "timed out" for a TimeoutError, else
                                        a fixed "failed; try again"; details only in
                                        the log. Scope: files the user published in
                                        a root chat that are in the user's My
                                        files, also after a soft
                                        or hard delete of the chat, which then
                                        shows no chat id or title, and the chat files
                                        of the calling chat (in_chat); a chat file of
                                        another chat is out of reach
                                        (db/chat.py:_tool_reachable_file; never a
                                        file of another user). Each entry has
                                        in_library. library_search and the artifact
                                        tool's list with query cover Library files
                                        only (in_chat None). The lookup by ID
                                        (artifact_operations.py:_published_file) also
                                        reaches each Library file that the user owns,
                                        for every tool and verb; a file of another user
                                        and a file that does not exist give one error
                                        text ("No file <id> that you can <verb>"). Such
                                        a file shows no chat and its name as its path
                                        (ListedArtifact.own is False, not in the
                                        result). A `file_id` that is a library file ID
                                        names that file's newest version. library_list
                                        and library_search also give each Library file
                                        of the user (db/chat.py:_user_published_files),
                                        and each of their entries has location "My
                                        files" (artifact_operations.py:_with_places); a
                                        chat title matches a search only for the user's
                                        own files.
                                        Each new version goes
                                        through the submit function
                                        (tools/tool_implementations/sandbox/library_coedit.py,
                                        see library_replace_library_file and
                                        library_manage_library). The source of a
                                        restore_version and the read after a rename
                                        reach the user's Library files too. A delete and
                                        the source of an update keep the own-files rule.
                                        Every
                                        Library tool call of a user who is not active
                                        fails with one text (NO_REACH;
                                        artifact_operations.py:_require_active_user, which
                                        run_operation and approval_cards call). A chat filter takes
                                        only a listed chat (db/chat.py:_listable_chat). library_list (not
                                        strict: `filters` is a nested model) reads only
                                        the database (SandboxTurn.user_id, no
                                        start_call): db/chat.py:get_user_published_files,
                                        the newest available version of each artifact,
                                        by `sort` (modified_at = ChatArtifact.updated_at,
                                        the default, which an upsert never moves back;
                                        created_at; name and size of the newest
                                        version) and sort_order (default desc), the
                                        artifact ID breaking ties. Only modified_at
                                        reads the index (user_id, updated_at DESC) and
                                        stops at the limit; the other sorts read and
                                        sort all the user's matching artifacts.
                                        filters: created/modified after (inclusive) and
                                        before (exclusive), naive times in UTC;
                                        include/exclude_file_types and category by the
                                        newest name's text after its last dot
                                        (models.py:ARTIFACT_TYPE_EXTENSIONS, which also
                                        gives each entry's artifact_type). The list
                                        has no query: library_search finds files by
                                        text. limit clamped to 1-50 (default 25).
                                        db/chat.py:_user_published_files is the one
                                        scope, newest-version and filter builder of
                                        the list, the search candidates and the
                                        search's lookup by ID. Each row comes with its ArtifactCursor
                                        (sort, sort_order, sort key, artifact ID; a
                                        union by sort, so a name stays a string), whose
                                        base64url JSON is next_cursor; a cursor of
                                        another sort or order is a tool error. Entries
                                        (ArtifactList.files) carry library_file_id
                                        (the artifact ID), file_id, version_number, file_name, title,
                                        artifact_type, mime_type, file_size_bytes,
                                        created_at, modified_at, chat_id, chat_title,
                                        path (the published display path) and url
                                        (models.py:artifact_url); names and
                                        paths are cut, and a page drops its last
                                        entries to stay within ARTIFACT_RESULT_MAX_CHARS,
                                        below the spill limit of one result. The spill
                                        exempts library_list, so the step's budget
                                        does not spill a page either.
                                        library_prepare_materialize (not strict: nested
                                        items): at most 20 items, each a file_id (that
                                        version) or a library_file_id (the newest
                                        available version), with file_name and
                                        relative_directory; destination.directory
                                        (default attachments/artifacts) and
                                        conflict_policy (dedupe, the default:
                                        "<stem> (N)<ext>", with the stem cut so
                                        that the name fits the 255-byte limit
                                        (harness_base.safe_file_name), by one listing of the
                                        directory and the names the call wrote;
                                        overwrite; error). artifact_operations._copy_directory:
                                        relative or absolute, normalized by
                                        harness_base.session_relative_path (inside the
                                        working directory; relative_directory joins
                                        destination.directory first, so `..` is
                                        allowed while the normalized path stays in
                                        the working directory), then outside attachments/
                                        or in attachments/artifacts/; no link check,
                                        as the daemon writes inside the session's
                                        os.Root. get_user_published_file (the
                                        newest_available_version lateral: a
                                        CHAT_ARTIFACT record whose object is not
                                        missing, in a listable chat) and the
                                        directories of every item come before
                                        start_call, so a call whose items are all
                                        refused never wakes the VM. Items then run in
                                        order, each with its result (written or
                                        error); the call fails only when every item
                                        fails. In attachments/artifacts without a
                                        file_name the copy is named chat_file_name
                                        (<8hex>-<name>), which only that file has, and
                                        a file there is written over. Every copy
                                        writes (no copy cache: a file in place can hold
                                        edits, so it is no base). Only a copy that may
                                        not replace a file (no_replace: not in
                                        attachments/artifacts by chat_file_name, and the
                                        policy is not overwrite) lists the directory. An
                                        overwrite first marks the checkout at the path
                                        pending for the version, with a new generation,
                                        in its own transaction
                                        (library_coedit.mark_copy,
                                        db/library_checkouts.mark_copy_in_flight), and after
                                        each write that succeeded the item records its
                                        checkout (library_coedit.record_copy: the
                                        SHA-256 of the stored version, then
                                        db/library_checkouts.record_marked_copy for the
                                        root chat and the path, one path per call, with
                                        the generation of the mark: when a second copy
                                        marked the path during the write, the row has a
                                        new generation, nobody knows which bytes the copy
                                        holds, and the record marks the path pending
                                        again and fails the item with COPY_OVERLAPPED). A
                                        copy that must not replace a file reads the
                                        checkout's generation before the write
                                        (library_coedit.copy_state) and records only over
                                        that generation; it marks a path that is already
                                        pending. So a
                                        failed write or record, or a Stop between them,
                                        leaves the mark: the next replace from the path
                                        is refused (COPY_NOT_CONFIRMED, or NO_BASE for
                                        another file), and a publish does not record
                                        over it. A failed
                                        record fails the item ("copy the file again"). The checkout's generation stays in
                                        the database; the result gives the version.
                                        Other copies take harness_base.safe_file_name
                                        of file_name or the artifact's effective
                                        name, which rename sets (the rule
                                        chat_file_name uses, without the prefix); the
                                        listing (file_copies.MAX_LISTED, hidden
                                        entries included) decides a conflict, and a
                                        cut listing counts as one. Under error and
                                        dedupe the write has no overwrite (FILE_EXISTS
                                        is file_copies.EXISTS): a name taken after the
                                        listing fails an error item, and dedupe tries
                                        the next free name, at most
                                        _MATERIALIZE_NAME_TRIES writes. Each write is a
                                        file_copies.FileWrites of one file, as the chat
                                        file copies write: the file store read and
                                        SessionFiles.write in the pod's FileCopyPool
                                        write slots (at most VM_COPY_WRITES per VM),
                                        COPY_TRIES tries, and a listing or write past
                                        its timeout or a gone VM
                                        (file_copies.no_response) fails the remaining
                                        items. Its
                                        on_end completes a Future; the wait has no
                                        timeout: a Stop raises AgentCancelled (later
                                        items do not run, and a started write lands on
                                        its own), and pod shutdown fails the item. The
                                        copy cleanup never deletes attachments/artifacts,
                                        and session saves skip attachments/ but keep
                                        copies elsewhere, except in the folders that
                                        they skip, such as node_modules, virtual
                                        environments and caches
                                        (firecracker/session_saves.py)
  LibraryReadTool / LibraryFindTool    library_read and library_find: _LibraryTool (PARALLEL,
                                        run again after a lost server), DEFERRED
                                        library.read / library.find, JSON_OBJECT results
                                        (ArtifactsRead, ArtifactsFound), generic card; thin
                                        translators over artifact_operations.read / find,
                                        which the artifact tool's read without out_dir runs
                                        too. They read only the database and the file store
                                        (SandboxTurn.user_id, never start_call). At most 5
                                        items, each the shared file reference
                                        (models.py:ArtifactFileReference: file_id, or
                                        library_file_id with an optional version_number).
                                        _published_texts looks every item up first
                                        (_published_file, whose ListedArtifact has the
                                        artifact's latest_version_number; a missing version
                                        names the newest), then loads each text through
                                        file_store/utils.py:get_or_extract_artifact_text (the
                                        artifact_text_<file_id> cache that
                                        [[file-store-and-user-files]] owns; later calls
                                        reuse the cached text). A refused reference, a file over 50 MiB or a
                                        file without text fails the whole call with every
                                        reason. artifact_text.artifact_lines splits the text
                                        into lines (CR, CRLF, LF) and page starts. read: mode
                                        lines (start_line, max_lines 400 by default, at most
                                        2,000) or pages (start_page..end_page; a file without
                                        pages is a tool error); read_lines numbers lines as
                                        cat -n, with "--- page N ---" before the first line and
                                        each page start, and cuts a line over 1,000 characters.
                                        find: per line like grep, literal (regex.escape) or
                                        regex, case-insensitive unless case_sensitive, in a
                                        line and page range (a reversed range, here or in a
                                        read, is a validation error), with up to 5 context lines on each
                                        side, max_matches (20, at most 100) and match_offset;
                                        find_lines runs `regex` with concurrent=True and the
                                        remaining part of FIND_TIMEOUT_SECONDS (1 s) for each
                                        line, and a timeout returns the matches so far with
                                        timed_out and reached_line (library_find pages the unshown
                                        matches with next_match_offset first, then continues from
                                        start_line=reached_line, match_offset 0); a shown line is at most 400
                                        characters around its match. Both reserve every item's
                                        frame first, its file cut as a list page cuts it
                                        (models.py:shown_artifact), then split one item's lines
                                        at a time and share ARTIFACT_RESULT_MAX_CHARS
                                        (40,000) in item order: a cut read gives
                                        next_start_line (a pages read gives it only
                                        inside its pages and refuses a start_line
                                        outside them), a cut find
                                        next_match_offset.
                                        library_read, library_find, library_search and artifact
                                        are in spill._OWN_LIMITS
  LibraryReplaceLibraryFileTool (SEQUENTIAL)  library_replace_library_file, DEFERRED
                                        library.replace_library_file; _LibraryTool and
                                        _FileTool, with the default interrupted result
                                        (not idempotent): run_operation calls
                                        artifact_operations.replace for
                                        every target, the user's own included. It looks
                                        the artifact up first (_writable_file:
                                        _published_file by library_file_id in the
                                        user's Library) and refuses a file whose
                                        extension, in any case, is not the artifact's
                                        (check_same_type, for every new version), so a
                                        refused one never wakes the VM. The version keeps
                                        the artifact's name. Then
                                        library_coedit.copy_path_of (a path
                                        outside the working directory and
                                        ONYX_VM_FILES_ROOT, also for a
                                        publish to an existing file: "copy the file into
                                        the working directory first") and submit_copy read the
                                        checkout at the normalized path
                                        (library_checkouts.checkout_path) from the
                                        database first, then the copy's bytes, and calls
                                        collab/submit.submit with that generation. The
                                        checkout is the base; the call's
                                        expected_current_version counts for a path with
                                        no checkout of this file, and one older than the
                                        checkout's base is passed on so the submit
                                        refuses it (COPY_CHANGED: "the newest copy at
                                        the path is version N"); with neither, the
                                        refusal NO_BASE says to copy first. A result with
                                        new bytes (merged, conflict, unchanged) is
                                        written back with the CopyUpdate hash check, read
                                        back and confirmed under the checkout's row lock
                                        (submit.write_back_under_lock; a confirm that
                                        failed is sent once more); a failed step tells the agent to
                                        copy again (the next replace is
                                        COPY_NOT_CONFIRMED). saved and merged return the
                                        publish card (PublishedFiles: renderer
                                        publish_card_files maps `file` and `title`; the
                                        version joins this chat's message files and
                                        access) with no chat path for a file that
                                        the user reaches in the Library, and ArtifactPublished
                                        with a `note` for merged and unchanged; conflict,
                                        stale, busy and refusals are tool errors with
                                        fixed texts that name no user. The submit sends
                                        the indexing task once per saved version, so the
                                        tool sends none. The card shows the title that
                                        the saved version got. A version of a file that
                                        the user owns (_owns) whose bytes are the
                                        copy's (pdf, pptx, docx) gets its thumbnail and
                                        preview PDF after the save: one render of the
                                        bytes in the publish budget, linked by
                                        db/chat.attach_chat_artifact_renders only to the
                                        version that holds the saved file. A file of
                                        another owner gets no render from the VM, which
                                        the agent controls; its preview comes from the
                                        server's on-demand route.
  LibraryManageLibraryTool (SEQUENTIAL)      library_manage_library, DEFERRED library.manage_library, the
                                        generic card; _LibraryTool and _FileTool, with the
                                        default interrupted result. `operations` (1-20) is a
                                        list of a union on `operation` (delete, rename,
                                        restore_version, update).
                                        artifact_operations.manage runs them in order, each
                                        in its own transaction, from the database and the
                                        file store only (never the VM), one ManageResult
                                        each ({operation, ok, error?, library_file_id,
                                        file_id, version_number, file_name, url,
                                        version_reason, note?}); the call fails
                                        only when none succeeds. It checks the Stop before
                                        each operation, as materialize does: a Stop ends
                                        the call, and the next operation does not start.
                                        Every target and source resolves with
                                        artifact_operations._published_file, the one lookup
                                        of a file reference (get_user_published_file: a
                                        listable chat of the user, from any chat; a missing
                                        version is a tool error that names the newest).
                                        delete and rename take target {kind: "file",
                                        library_file_id | file_id of any version,
                                        version_number?}. delete: any version names the
                                        whole file. delete and rename run in one session:
                                        the lookup, then owns_chat_file (a chat file of
                                        this chat: rename_chat_artifact, or
                                        delete_chat_artifact) or require_owned_item
                                        (NOT_FOUND for a file of another user), then the
                                        change. save_to_library takes target and an
                                        optional folder_id and runs
                                        db/library_files.save_chat_file_to_library; a
                                        file in the Library already gives ok with a note.
                                        A delete commits, then
                                        db/library_delete.purge_items deletes the file
                                        for good with every version, its blobs and its
                                        search document; nothing can restore it, and a
                                        later publish at its path makes a new file.
                                        Every new name passes
                                        _checked_name: a name that safe_file_name keeps (the
                                        VM name rule), with the artifact's current
                                        extension, any case, by the list's last-dot rule
                                        (models.py:artifact_extension), after a non-empty
                                        name. rename:
                                        db/library_folders.rename_item (folder lock, then
                                        file; a name another item of the folder has is a
                                        CONFLICT; a deleted file is NOT_FOUND; OnyxError
                                        details become tool errors in
                                        errors.py:artifact_errors); the result is
                                        the artifact's newest version, whichever version the
                                        target names. restore_version (library_file_id,
                                        version_number) and update (library_file_id,
                                        file_uri.file_id: a version of any of the user's
                                        artifacts, by file ID or url
                                        (ArtifactFileReference), never an upload;
                                        its name, size and type are not used): the copy must
                                        have the artifact's type (check_same_type, as for
                                        library_replace_library_file). manage needs the root
                                        chat (chat_session_id). A
                                        conflict is a tool error that each tool words (the
                                        conflict_message that it passes to manage; one message per family,
                                        _LibraryTool.conflict_message or
                                        ArtifactTool.conflict_message, as for replace). The name
                                        stays; the title is the
                                        restored version's, or for update the newest
                                        version's. Each restore_version
                                        and update saves through the submit function with
                                        no copy, the user's own files included
                                        (artifact_operations._copy_version_for_user,
                                        library_coedit.copy_version_through_submit): the
                                        stored size is checked before the read, its base
                                        is the newest version that the lookup saw,
                                        expected_current_version must be that version,
                                        also at the save
                                        (SubmitRequest.expected_newest_version); without
                                        it a save that lands during the call is merged or
                                        refused (never overwritten), and a
                                        restore stores restored_from_version
                                        (SubmitRequest.restored_from_version). A merge or
                                        a result with no new version adds a `note` to the
                                        ManageResult. A file that the user owns gets
                                        copies of the source version's stored renders
                                        (db/chat.copy_chat_artifact_renders). version_reason (also on a replace) is
                                        cut to VERSION_REASON_MAX_CHARS and stored on
                                        chat_artifact_version. Approval: approval_details
                                        (both families call
                                        artifact_operations.delete_approval_details) parses
                                        the arguments with parse_tool_arguments and returns
                                        None, with no database work, for a call without a
                                        delete or with arguments that the call refuses;
                                        otherwise it resolves the delete targets as the
                                        delete does (_writable_file: a file of the user's
                                        chats or a Library file that the user owns, uploads
                                        included): headline "Delete <path>" or "Delete N
                                        published files", payload {"Delete": ["<path> (N
                                        versions) from chat “<title>”", with ", in My files
                                        / <folder>" for a file in a folder, or "from" that
                                        folder path for a file with no chat], "Also in this
                                        call": a line per other operation that names the
                                        file it changes (the lookup's "<path> from chat
                                        “<title>”", else the target ID)}, where <path> is the display path's
                                        folder with the file's name, N from the lookup's
                                        latest_version_number. A delete target that finds
                                        nothing yet still asks: a version newer than the
                                        newest shows "<path> (version N not published
                                        yet; the delete deletes the file and every
                                        version)", and any other target shows as
                                        given ("<id> (not found yet)"), as another chat can
                                        still publish it. An earlier restore or update of
                                        the call can also make the newer version. One
                                        request covers the whole call, other operations
                                        included. artifact_operations.approval_cards
                                        gives the delete card and the write card and
                                        checks the user once (_require_active_user); a
                                        user who is not active gets no card.
                                        OPERATION_APPROVAL has the rule (WriteApproval:
                                        NONE, ALWAYS or FORCED) of each argument model
                                        and manage operation; a unit test fails for a
                                        model with no rule. Only a delete and a forced
                                        replace ask. An operation with no rule asks with
                                        "Change Library files" under
                                        LIBRARY_UNRULED_WRITE_ACTION
                                        (`onyx:artifacts.write_unruled`, in
                                        ALWAYS_ASK_BUILTIN_ACTIONS: no chat grant
                                        approves it). Every other write of the user's
                                        own file asks nothing. A write lookup
                                        (_writable_file, right after the reach) reaches
                                        only the user's own files, so no card and no
                                        approval can change a file of another user.
                                        A file ID or url with a control character is
                                        not a valid reference (FileReferenceText).
  LibrarySearchTool (`library_search`)  _LibraryTool over
                                        artifact_operations.search_artifacts, DEFERRED
                                        library.search (tools.library__search),
                                        reading only the database and the search index
                                        (never start_call). Arguments: search_query (1-3
                                        {q, search_title_only}), the list's filters
                                        (LibraryListFilters), scope.file_refs (the
                                        shared ArtifactFileReference; a version that is
                                        not its latest_version_number is a tool error
                                        pointing at a find in that version), chat_id, result_format (snippets
                                        or metadata_only), sort (relevance or a list
                                        sort) and sort_order, top_k (1-25, default 10),
                                        cursor. db/chat.py:get_user_artifact_search_candidates
                                        gives the newest 10,000 artifacts in scope (more:
                                        complete false), each with whether every word of
                                        each query, without stopwords (strip_stopwords)
                                        and punctuation, is in its name, title or chat
                                        title (icontains, autoescape). Each content query
                                        runs context/search/retrieval/search_runner.py:
                                        search_chunks in parallel (100 chunks, no
                                        federated sources) with source_type
                                        CHAT_ARTIFACT and attached_document_ids = the
                                        candidates, and the user's ACL
                                        (access.get_acl_for_user, which holds the
                                        library:<root> tag) as a second check on the SQL
                                        scope. Relevance runs hybrid search; the other
                                        sorts run keyword only (hybrid_alpha 0, no
                                        EmbeddingModel), because vector search always
                                        returns the nearest chunks. A file keeps at most
                                        3 chunks of a query. Another retrieval, over the
                                        files that no retrieval found, runs only when the
                                        cap dropped chunks of a full retrieval, up to 3
                                        retrievals, so a matching file can stay out of
                                        the content ranking.
                                        Each query gives two rankings: its content
                                        matches by their best chunk, and its name matches
                                        by latest change, a publish or rename (files
                                        not indexed yet). A
                                        title-only query, and every query with
                                        DISABLE_VECTOR_DB (content_search "unavailable"),
                                        gives the name ranking only. search_utils.py:
                                        weighted_reciprocal_rank_fusion_with_scores fuses
                                        the rankings (RRF_K_VALUE) into a window of 100
                                        files, which get_user_published_files_by_id maps
                                        back with the same scope (content_indexed =
                                        index_status INDEXED). Other sorts reorder only
                                        the window.
                                        Snippets (search_snippet, at most 3 of 300
                                        characters) are a chunk's match highlight, or its
                                        text from just before the first query word when
                                        highlights are off (OPENSEARCH_MATCH_HIGHLIGHTS_DISABLED,
                                        the default). The cursor is base64url JSON of
                                        {offset} into the window, and a page keeps to
                                        ARTIFACT_RESULT_MAX_CHARS
  LibraryEditTool (`library_edit`)      in every turn with Library tools (text_tools of both
                                        families); a document tool (DOCUMENT_TOOL): IMMEDIATE
                                        in code mode (code_mode_exposure), a function whose
                                        stub execute_code lists; _LibraryTool,
                                        not a file tool (it never starts the VM), not run
                                        again after a lost server; no approval. Arguments
                                        (models.LibraryEditArguments): `file` (a
                                        library_file_id, an artifact url or a Library page
                                        url), `version_number` (the version that the model
                                        read; a url that names one gives it; optional),
                                        `edits`
                                        (1-20 {old_text, new_text}, all or none; with no
                                        old_text an AppendEdit adds new_text at the end) and
                                        `purpose` (the version_reason and the change row's
                                        purpose). run_operation -> artifact_operations.edit_file:
                                        _named_version gives the base: the named
                                        version; with none, the version that this chat
                                        read or wrote last (library_chat_files.seen_version);
                                        with neither, the newest version, as each edit
                                        quotes the text that it changes (library_write
                                        refuses that case: "read the file first"). The
                                        lookup is in the user's Library (_writable_file,
                                        verb "change"; OPERATION_APPROVAL NONE). Then
                                        library_coedit.edit_through_submit: only a format
                                        that merges (Markdown, text; else
                                        EDIT_TEXT_ONLY), FileFormat.apply_edits on the
                                        bytes of the named version, submit with no
                                        vm_path and that version as the base. saved and
                                        merged give the publish card (no chat path for a
                                        file reached in the Library; no thumbnail) and
                                        ArtifactPublished with a note for merged;
                                        conflict, stale, busy and edit rejections are tool
                                        errors that name no user.
  LibraryWriteTool (`library_write`)    in every turn with Library tools (text_tools of both
                                        families); a document tool, DIRECT in code mode, so
                                        its `content` can stream to the chat; not run again
                                        after a lost server; no approval.
                                        Arguments (models.LibraryWriteArguments): `name` (a
                                        new text file: is_text_type) with `content` and
                                        `title`, or `file` + `version_number` + `content` +
                                        `purpose` (the whole text of a new version).
                                        run_operation -> artifact_operations.write_file. A new file
                                        saves with no VM at ArtifactAtPath(<workspace>/<name>)
                                        with expected_version 0 (a name that the chat has is
                                        an error naming its library_file_id; the card is the
                                        publish card of that path) and records no checkout,
                                        so a VM file at the path is refused, not taken as a
                                        copy. A new version: the lookup in the user's
                                        Library, then library_coedit.save_text_through_submit, the
                                        submit step that edit_through_submit also uses.
  ArtifactTool (`artifact`, SEQUENTIAL)  one tool with an action per artifact operation,
                                        for Claude models, in the shape of their trained
                                        Artifact tool where Onyx has the operation (its
                                        other arguments are ignored; publish accepts a
                                        description that it does not show, and up to
                                        PUBLISH_FILES_MAX_FILES (25) file_paths; read keeps
                                        its lower limits). One flat ArtifactArguments
                                        model; each action takes only its own arguments
                                        (shapes.py:ARTIFACT_ACTION_ARGUMENTS, whose publish
                                        paths, ARTIFACT_PUBLISH_PATHS, the renderer reads
                                        too), and delete and rename need url (rename also
                                        name): a model validator, so the approval hook and
                                        the call refuse the same calls. Its pure
                                        ArtifactArguments.request() gives the library
                                        tools' arguments of its operation, which
                                        run_operation runs, and approval_details reads
                                        the same request: publish (default;
                                        file_path with title, or file_paths, new files all or none)
                                        -> publish, and with url and file_path -> a
                                        replace through the submit (artifact_operations.replace;
                                        the url's /v<N> is expected_current_version; a
                                        url without /v<N> saves on the base of the
                                        checkout at file_path, else the copy-first
                                        refusal; a copy of another file (`path`) must
                                        name the version; label is the version_reason).
                                        force gives
                                        ForcedReplaceArguments (a subclass that no tool
                                        takes as its arguments): a
                                        forced submit (SubmitRequest.force: no merge, the
                                        newest version is overwritten). A replace
                                        reaches only the user's own files. A forced
                                        replace always asks, under
                                        LIBRARY_FORCED_WRITE_ACTION
                                        (`onyx:artifacts.forced_write`, in
                                        ALWAYS_ASK_BUILTIN_ACTIONS), and its card adds
                                        "Forced save". The run requires an approved
                                        request of this call under that action whose card
                                        has that line (_require_forced_approval, with
                                        the call's approval_id), so a card without that
                                        line approves no forced save.
                                        `url` also takes a url of a Library page
                                        (models.parse_library_url). Both give
                                        PublishedFiles details, so the same publish card,
                                        message files and access; list (scope "mine", type
                                        = category, limit, after = cursor; newest first)
                                        -> list_artifacts, or with a query (q, type =
                                        category, limit = top_k, after = cursor) ->
                                        search_artifacts; read (url, or path and
                                        paths, each a url or a file ID; a url's /v<N> as the
                                        item's version_number) -> read (offset = start_line,
                                        limit = max_lines), with query -> find (literal;
                                        offset = match_offset, limit = max_matches; offset
                                        refused for more than one file), with
                                        out_dir -> materialize (query, offset and limit
                                        refused); delete (url of the newest version, or
                                        without /v<N>) ->
                                        manage's delete, behind the same approval; rename
                                        (url, name) -> manage's rename; restore (url ending
                                        in /v<N>, label) -> restore_version, with no version
                                        check; publish with url and path (a file ID or url) ->
                                        update, with the url's version rule and the generic
                                        card (renderer publish_card_files gives None). Empty
                                        and too-long lists are
                                        refused before the VM wakes. It inherits _LibraryTool and
                                        _FileTool: execution settings are per tool, so the
                                        whole tool takes turns in sandbox_file_changes and
                                        keeps the interrupted result, as publish needs.
                                        Code mode: DEFERRED function artifact.artifact
                                        (tools.artifact__artifact) in its own group, a
                                        JSON_OBJECT result typed Any with a returns note
                                        per action. Results add url:
                                        models.py:artifact_url
                                        ({WEB_DOMAIN}/app/artifacts/<id>/v<N>), which
                                        parse_artifact_url reads back from the path of any
                                        link (also without /v<N>; the query and fragment
                                        are dropped; the web's parseArtifactLink takes the
                                        same paths); the library tools' results
                                        (ListedArtifact, MaterializedItem,
                                        ArtifactPublished) carry it too
  RunHooks.prepare_tool_result         sandbox/spill.py:spill_large_result, in a chat whose
                                        configured tools hold a SandboxTool. A result
                                        with ToolResult.full_value always spills: the tool
                                        sets it only when its cut leaves something out.
                                        Any other result spills when it is over
                                        RESULT_MAX_CHARS or past the step's
                                        STEP_MAX_CHARS, and its preview leaves out more
                                        than SPILL_MIN_DROPPED_CHARS (PREVIEW_HEAD_CHARS +
                                        PREVIEW_TAIL_CHARS). Exempt
                                        from those two limits (_OWN_LIMITS): the cells,
                                        the shell tools, write_stdin, read_file, the skill read tools,
                                        library_list, library_manage_library, library_read,
                                        library_find, library_search, artifact and
                                        CITEABLE_TOOLS_NAMES. A cell's closing record
                                        sets the recorded result and its own output uncut
                                        as the full value. Where:
                                        the full value or the content, at most
                                        SPILL_MAX_BYTES (a lone surrogate becomes "?"), to
                                        /tmp/onyx/tool-results/<chat session>/<message>_<call>.txt
                                        (_amended for a release hook's amendment) with
                                        HarnessSandbox.write_file, which wakes the VM. No
                                        write starts after a Stop. The run's _result_lock
                                        covers prepare_tool_result, so the parallel calls
                                        of one step spill one after another.
                                        Lifetime: a file lasts while the VM runs, until
                                        the chat's purge (the purge rule at
                                        harness_base.py:TOOL_RESULTS_ROOT), or until
                                        eviction deletes it. Eviction runs after each
                                        write, outside its wait, on one VM lookup
                                        (delete_listed_files, LIST_MAX_ENTRIES): it
                                        deletes the oldest files of any chat, files with
                                        no modification time last, while all of them hold
                                        more than TOOL_RESULTS_MAX_BYTES, or half of it
                                        when the listing is truncated.
                                        The model and the saved row get the tool's content
                                        with a <persisted-output> note (path, size, how to
                                        read it, and that a missing file means a restart
                                        or eviction), or a preview in that note. open_url's
                                        pages go one JSON object to a line, and the note
                                        lists each page's citation number. The card
                                        shows the head and tail with
                                        renderer.SPILLED_OUTPUT_NOTE
                                        (CustomToolCallSummary.spilled,
                                        CodeModeExecutionResult.spilled,
                                        SandboxExecResult.spilled), live and on
                                        replay. A failed write or a write past
                                        SPILL_WRITE_TIMEOUT_SECONDS gives the bounded view
                                        with SPILL_FAILED_NOTE; a Stop ends the wait with
                                        AgentCancelled. Calls inside a program skip the
                                        hook; the program gets the full value
                                        (stubs.py:program_value)
  ChatFeature._prepare_sandbox_result     Wraps the spill. After it, the root agent's
                                        successful sandbox and code mode results end
                                        with the turn's TurnFileCopies.status.line() when
                                        it changed; failed results, amendments,
                                        subagents and calls inside a program never get
                                        it
  TurnFileCopies (sandbox/file_copies)  SandboxTurn.file_copies: the turn's background copy
                                        of chat files into the chat's attachments/, and
                                        the [files] status line (in memory, per turn).
                                        The turn's first sandbox call starts it with the
                                        chat files that turn setup chose
                                        (process_message: ChatTurnSetup.vm_chat_files,
                                        from chat/files.py:place_chat_files): the
                                        chat's uploads on every branch (the user
                                        messages' file descriptors,
                                        db/chat.py:get_chat_session_user_files) in
                                        attachments/, the project's and the
                                        agent's files in attachments/project/ and
                                        attachments/agent/, and the files that
                                        tools returned in earlier turns (file
                                        descriptors with tool_output, from
                                        db/chat.py:get_chat_session_file_descriptors)
                                        in attachments/tools/, never cleaned up.
                                        A name is the first 8 hex
                                        digits of the file store ID and the file's
                                        name (harness_base.chat_file_name: control
                                        and shell characters and `:` become `_`, as the
                                        model uses the paths in commands; the name has
                                        no trailing whitespace or dots and fits 200
                                        characters and 255 bytes), so a path never holds
                                        another file;
                                        the file messages of the branch name their
                                        paths in "In the VM:" lines
                                        (chat_utils.convert_chat_history). Each
                                        copy lists the four directories, writes
                                        the files that are not there at their
                                        size, and deletes the project and agent
                                        files that left, never anything in
                                        attachments/search/ or
                                        attachments/artifacts/ (the artifact
                                        downloads). SandboxTurn takes the chat's
                                        next copy generation when it is created,
                                        for both roots, so a later turn always
                                        supersedes an earlier turn's late copies
                                        (a background subagent's search), never
                                        the reverse.
                                        Agent-host turns copy too, so an agent
                                        resumed on a restored VM has its files. The module docstring
                                        has the rules; its FileCopyPool holds the pod's
                                        threads, shared by the chats of each VM, and
                                        main.py stops it at API shutdown. The
                                        `# Environment` section gives the layout
                                        (CHAT_FILES_LAYOUT), in agent-host turns
                                        too; edits to
                                        attachments/ get ATTACHMENTS_NOT_SAVED_NOTE
                                        (sandbox_tools.py), and session saves skip it
  TurnToolFiles (sandbox/file_copies)   SandboxTurn.tool_files: the turn's copies of
                                        the files that tools returned (MCP
                                        CustomToolCallSummary.files, also inside a
                                        program) into attachments/tools/, shared
                                        by the root and its subagents.
                                        chat/agent.py:_after_step offers each
                                        step's files; the offer only queues. In
                                        the pod's copy slots, the intake lists
                                        attachments/tools/ and writes the files
                                        that are not in place, under the turn's
                                        copy generation. No access check: the
                                        files are stamped with the chat. No
                                        result names the path; the layout text
                                        (CHAT_FILES_LAYOUT) does. A turn without
                                        sandbox tools has no SandboxTurn, so it
                                        copies nothing
  TurnSearchFiles (sandbox/file_copies) SandboxTurn.search_files: the turn's copies
                                        of search result files into the chat's
                                        attachments/search/, shared by the root and
                                        its subagents. ChatFeature passes its offer
                                        as ToolContext.sandbox_search_files, so
                                        direct, program and subagent searches use
                                        it. SearchTool._build_search_result offers
                                        the shown results' connector files whose
                                        object is not confirmed missing, at most
                                        SEARCH_FILE_MAX_BYTES (after
                                        check_cancelled, so a stopped search
                                        offers nothing); the turn
                                        budget (MAX_TURN_SEARCH_FILES,
                                        MAX_TURN_SEARCH_BYTES) decides which get a
                                        path, named in the result with
                                        prompts/sandbox_tools.py:SEARCH_FILE_GUIDANCE.
                                        The search thread only counts and queues.
                                        In the pod's copy slots, the intake checks
                                        access once (get_accessible_documents_by_ids:
                                        a readable document must still have the
                                        file), lists attachments/search/, counts a
                                        regular file of the size, modified
                                        SEARCH_COPY_CLOCK_SKEW or more after the
                                        file record's updated_at, as a hit
                                        (logged),
                                        picks the writes that fit in
                                        MAX_CHAT_SEARCH_BYTES next to this turn's
                                        offers and running writes, deletes the
                                        oldest other search files only to make
                                        room for them (file_copies._evictions; a
                                        failed delete stops the intake with no
                                        write), and writes them with the chat file
                                        copy's retries, busy mark and slots. A file
                                        that is not written gives its budget back.
                                        An offered file that is refused, over a
                                        limit, dropped or failed keeps its path;
                                        SEARCH_FILE_GUIDANCE tells the model to
                                        search again in a later turn.
                                        No [files] line names them; a chat purge
                                        deletes them with the working directory
  Agent.on_drained (root chat agent)    SandboxTurn.end: create_chat_agent passes it to a
                                        new root chat agent and bind_run_store to a
                                        restored root, not to subagents. end_turn after each
                                        finish or suspension of the root run, once its work
                                        (tool threads, program calls, foreground children)
                                        drains. A background child that outlives the root
                                        lets its renewed mark expire (TURN_LEASE_SECONDS). A
                                        suspension with a waiting or working foreground
                                        child, and a handoff in that state, end no turn; the
                                        run's later end or the lease does
```

---

## Contracts and traps

5. `run-python-result-json` **Saved Python results still render.** The
   removed Python tool saved `tools/models.py:LlmPythonExecutionResult` as
   JSON in `content` and as typed `details` in `ToolCall.result` and in
   checkpoints. Checkpoints store `details` under a tag in
   `chat/checkpoint.py:CHECKPOINT_PAYLOAD_TYPES` that comes from the `type`
   literal (`result.python_execution.v1`). Keep the type in
   `db/models.py:SavedToolResultDetails` and the code mode call details, or
   older chats and checkpoints fail to load. `chat/renderer.py:ToolRenderer`
   draws a saved `run_python` call (`tools/constants.py:PYTHON_TOOL_NAME`) as
   `PythonToolStart` and `PythonToolDelta`. Legacy replay
   (`server/query_and_chat/session_loading.py:create_python_tool_packets`) draws a
   call without a tool row the same way when its saved response has `stdout` and `stderr`.
   `PythonToolDelta.exit_code` carries the saved exit code, and the web step
   reads as failed and shows it when it is not zero. Legacy replay forwards
   the saved `exit_code` when the saved response has one, else `None`.
   `db/chat_response.py:_extract_referenced_file_descriptors` takes the file
   ID from the last segment of `file_link`.
13. `code-mode-sandbox-is-language-level` **The code mode sandbox is Monty,
    not a container.** `pydantic-monty` runs programs in its own worker
    processes (`tools/tool_implementations/code_mode/sandbox.py:sandbox_pool`,
    `MAX_SANDBOX_PROCESSES` per server process), which run as the API server's
    user. Programs have no access to the environment, files, network or
    processes, so the tool functions are the only way out. Each value that the
    host copies or saves from a program goes through
    `tools/tool_implementations/code_mode/store.py:json_value`. It copies the
    value as JSON within a byte and depth limit. A value over a limit raises
    inside the program for `store()` and tool arguments. For the value of the
    last expression the program has ended, so the error becomes the program's
    error. Sandbox values can share references (`x = [x, x]`), so an
    unbounded host walk would use host memory outside the sandbox limits.
    `tools/tool_implementations/code_mode/models.py:SandboxLimits` bounds each
    cell: lifetime (`lifetime_seconds`, 900 s of wall
    clock, tool calls included), compute time, memory, tool calls
    (`max_tool_calls`, 100 per cell) and output. Compute time excludes time
    spent in tools, so the lifetime is the outer bound. The lifetime and the
    reported duration start at the first worker checkout, so queueing does not
    count. At most `MAX_CONCURRENT_TOOL_CALLS` (16) nested calls of a cell run
    at once; later calls queue without a thread, and queued calls never start
    after the program ends. A server process runs at most
    `MAX_TOOL_CALL_THREADS` (192) nested calls at once
    (`tools/tool_implementations/code_mode/sandbox.py`). While several programs
    want threads, each takes at most an equal share
    (`_ToolCallThreads`). A queued call waits for a free thread instead of
    failing, and a call that ignores cancellation keeps its thread until it
    returns. The `onyx_code_mode_tool_call_threads_held_after_end` gauge counts
    these threads, and a call that returns `LATE_CALL_WARNING_SECONDS` after
    its program ended logs a warning. An MCP call stops when its cell stops
    (`server/features/mcp/client.py:call_mcp_tool` with the invocation's
    cancellation), and each MCP request times out after
    `MCP_TOOL_CALL_TIMEOUT_SECONDS`. A response has at most `MAX_OPEN_CELLS` (4)
    open cells (`tools/tool_implementations/code_mode/cells.py`). An idle cell
    costs its driver thread, and also a worker while its program waits on a
    tool and its dump does not fit in `MAX_SUSPENDED_BYTES`. A server process runs at most
    `MAX_RUNNING_CELLS` (64) cells whose program has not ended
    (`tools/tool_implementations/code_mode/cells.py:_RunningCells`); a new cell over this limit, or
    while a continuing program waits for a slot, gets `BUSY_MESSAGE` and does not start. A new program that finds no free worker for
    `CHECKOUT_TIMEOUT_SECONDS` gets `BUSY_MESSAGE`; a resumed program waits for
    a worker up to its lifetime. A program that waits (an `await` on
    unfinished tool calls or sleeps, or a synchronous `time.sleep`) keeps its
    worker while no other program waits for one. Each program that waits for
    a worker claims one such holder (`tools/tool_implementations/code_mode/sandbox.py:_WorkerDemand`). It waits at
    once when the process has checked out all `MAX_SANDBOX_PROCESSES` workers,
    and claims again each time its checkout times out. Before a claimed holder
    returns its worker, the claim becomes a credit of that waiter, so no other
    checkout can use it up; the waiter's next checkout timeout uses the credit
    up. A waiter that stops waiting passes its claim to a waiter that has
    none, or withdraws it from a holder that has not given up yet. The claimed holder's
    `tools/tool_implementations/code_mode/sandbox.py:execute_program`
    dumps the waiting program and returns the worker. A dumped program resumes
    on a new worker once all of its pending calls end, or `RESUME_BATCH_SECONDS`
    (0.1 s) after the first of them ends, with every result so far; a program
    that kept its worker resumes on each call. Dumps held by the process are bounded by
    `MAX_SUSPENDED_BYTES` (256 MB); a program whose dump does not fit keeps its
    worker, and skips later dumps while the free budget is below its last dump
    size. A dump needs about the heap plus twice the dump size inside the
    worker, so before a dump `tools/tool_implementations/code_mode/sandbox.py:_suspend`
    reads how much the worker's resident memory grew since checkout; above
    `MAX_DUMP_MEMORY_SHARE` (a quarter) of `SandboxLimits.max_memory_bytes`
    the program keeps its worker too
    (`onyx_code_mode_suspensions_total{outcome="over_memory"}`). A dump that
    still runs out of memory ends the program with `DUMP_MEMORY_MESSAGE` and
    counts a lost worker (`reason="out_of_memory"`). A program that runs out
    of its memory limit fails with its `MemoryError` and `PROGRAM_MEMORY_HINT`,
    which tells it to keep less or to save large results to files. The compute
    limit carries across these segments. While a worker computes, the cell's
    cancellation kills it at once, and a timer kills it at the end of its
    lifetime when that falls within the segment; the pool replaces it. Waits
    wake on events (a call ends, a thread frees up, cancellation), not by
    polling; only the pool checkout retries in 0.25 s steps.
    So `MAX_SANDBOX_PROCESSES` (8 per server process) bounds CPU, not users:
    8 workers serve dozens of concurrent users (a benchmark with 64 concurrent
    users added about 0.05 s at p50). Each program may use 128 MB
    (`SandboxLimits.max_memory_bytes`), and suspended program dumps may hold
    `MAX_SUSPENDED_BYTES` (256 MB) more, so worst-case sandbox memory stays
    near 1.3 GB, within the default 3 Gi API server pod. All tenants share the
    pool; counters with a `tenant_id` label (programs, cell and worker
    seconds, busy rejections; `server/metrics/code_mode.py`) attribute its use,
    and no limit applies per tenant. Users and tenants do not trust each other,
    so a worker serves one session (`MAX_CHECKOUTS_PER_WORKER` = 1) and the
    pool then replaces it; a resumed program also gets a new worker. The pool
    runs the `monty` binary in the server environment's scripts directory
    (`sysconfig`), never one that `MONTY_BIN` or `PATH` names, and does not
    start without it. Every program starts with `IMPORTABLE_MODULES` imported:
    a feed without a type check runs the imports before the program, and the
    type checker reads the same names from the program's stubs, so tracebacks
    keep the program's line numbers.
14. `code-mode-nested-calls-are-real-calls` **Nested calls go through
    `Tool.run`.** Persona gates, per-user auth, tracing spans and incognito
    checks apply as for direct calls. Each tool declares how code mode offers
    it (`Tool.code_mode_exposure`, abstract): `DIRECT` (its own tool),
    `IMMEDIATE` (a function whose stub the description lists: the built-in
    tools) or `DEFERRED` (a callable function that the description omits; the
    model finds it with `tool_search(query)` (`search_tools` for Claude models): MCP and OpenAPI tools, and the
    sandbox library tools in the group `library`). A tool
    that waits for a child run (`Tool.result_from_children`) must be `DIRECT`.
    `tools/tool_implementations/code_mode/code_mode_tool.py:with_code_mode`
    raises otherwise. The code mode tools are `DIRECT` too. MCP functions are
    named by the tool's model name (`mcp__<server>__<tool>`, made unique in
    the turn by `tools/tool_name.py:model_tool_names`;
    `CodeModeFunctionName.qualified_name`), converted to a Python identifier;
    the namespace `mcp__<integration>` groups an integration's functions.
    The run tool's description never names a deferred function or namespace,
    so it stays the same when they change; it says how to find deferred
    functions, and programs always have the search function. The deferred
    namespaces reach the model through the chat context snapshot
    ([[context-assembly]], `chat/context_snapshot.py`): a system message
    after the skills catalog lists them, and a user-turn `<system-reminder>`
    tells of each change (`ToolStubs.deferred_namespaces`, rendered by
    `tools/tool_implementations/code_mode/prompt.py:deferred_namespaces_text`
    and `deferred_namespaces_change_text`). Each namespace has the first line
    of its description (`CodeModeFunctionName.namespace_description`, set by
    the group's owner: a fixed line for a built-in group such as `library`,
    the integration's description for an MCP server), cut to 250 characters,
    and its function names. The OpenAI shape (`codex_discovery`) names
    namespaces: `Deferred tool namespaces:`, then `Added deferred tool
    namespaces:` and `Removed deferred tool namespaces:`, with one closing
    line for deferred functions in no namespace (OpenAPI actions) and a note
    when new ones appear. The Claude shape lists up to
    `MAX_LISTED_FUNCTIONS` functions under each namespace and counts the
    rest (`The following deferred tools are now available ...`, `... no
    longer available:`), and names an MCP or API app's connector id beside its
    namespace (`(server_id: integration:<id>)`, `DeferredNamespace.server_id`),
    which `SuggestConnectors` takes. Namespaces follow the tool order
    (`tools/ordering.py:tool_order`): by the rank of their tools, then by
    namespace name, so built-in namespaces come before those of
    integrations (rank `INTEGRATION`). Each message fits 4 KiB: names (and
    function names for Claude) take the budget first, then descriptions in
    that order, so an MCP server's description is cut before a built-in
    one. When the names do not fit, the message lists only namespace names
    that fit and counts the rest in a last line. Removed namespaces take at
    most half of a change message's budget. While a run goes on,
    `ChatFeature.add_deferred_tools(tools)` (through
    `CodeModeTool.add_deferred_tools`) makes more tools DEFERRED functions,
    such as those of an integration that the user connects: programs that
    start later can call and search them, and the next step's prompt tells
    of the change. The tools join only that agent: each agent adds the
    tools it should have, and a refused addition (not DEFERRED, or a changed
    function name) changes nothing. `CodeModeTool.functions` holds the tools,
    stubs and sequential call order together, so a program never pairs the
    stubs of one set with the order of another.
    Programs call every function through the `tools` namespace,
    `await tools.f(...)`: a module that every program imports
    (`tools/tool_implementations/code_mode/sandbox.py:TOOLS_NAMESPACE`), which
    the program's stubs declare as `class tools`, so the type checker checks
    each call. Bare names stay free for the program's own functions, and a
    model does not read the functions as tools that it can call directly.
    `store`, `load`, `yield_control`, `image`, the `ToolMatch` type and the shape's
    search and describe functions (`tool_search` in the OpenAI shape;
    `search_tools` and `describe_tool` in the Claude shape) stay globals; a
    function can take one of their names, and only the result types that the
    stubs declare avoid them (`tools/tool_implementations/code_mode/shapes.py:PROGRAM_SEARCH_NAMES`, every shape's).
    The OpenAI shape copies Codex (`CodeModeShape.codex_discovery`):
    `tool_search` returns `{"tools": [{name, description}]}`, each description
    ending with the function's stub, and programs also get the global
    `ALL_TOOLS`, every function's name and description
    (`ToolStubs.global_values`, which the sandbox gives at the name lookup).
    The Claude shape returns a list of `{name, description, stub}`. Models often
    write `import tools` or `from tools import f`; both run, because the
    `tools` module's stubs are the program's, with each function as a module
    attribute (`tools/tool_implementations/code_mode/sandbox.py:_tools_module`).
    The type checker asks for a module's stubs after the program starts, so
    the start answers those requests before it decides whether the type check
    stops the program; an unresolved import stops it and lists the modules
    that a program can import. A refused file, process or network function
    raises a `PermissionError` that names the publish `content` and the
    command tool. The system prompt's tool sections name each
    tool as the model calls it (`CodeModeTool.called_name`). A
    direct call of a function name, or of its tool's name, also after
    `tools.` or `tools_`, as a tool of its own returns how to call it from a
    program
    (`CodeModeTool.inner_call_hint`, through the chat agent's
    `unknown_tool_hint`).
    `CodeModeResultSpec.usage` adds a code-mode-only
    docstring note; `internal_search` uses it to ask for all queries of one
    need in one call, since each call runs its own retrieval pipeline. Image
    generation is nested: a program gets `list[ImageResult]` (`file_id`,
    `revised_prompt`), and the user sees the images without the program
    printing them; the observation lists each image's `file_id` and revised
    prompt (`tools/tool_implementations/code_mode/prompt.py:images_note`), so
    a later message can edit it, and `image(file_id)` shows it to the model. Action preferences are advisory:
    `build_chat_prompt` asks each offered tool for `Tool.operation_names`, and
    `CodeModeTool` answers with its functions, so the reminder names a nested
    tool as a function of the run tool (`execute_code`).
    Nested calls get the run's `before_tool_call` hook and approval gate as
    direct calls do (`ToolInvocation.nested_calls`, a `NestedCallGate`;
    `tools/tool_implementations/code_mode/cells.py:CodeCell._call`): a
    `ToolResult` decision becomes the call's result, so a denial raises in the
    program as a tool error does. The cell keeps one gate (`CodeCell._gate`):
    each of its requests belongs to the call that started it, or that rebuilt
    it in this process, also while a wait tool call observes it, so the run offers
    their answers together; `before_tool_call` sees that call's step, or for
    a cell rebuilt from a saved run, the step in which it continued. A request decision shows the request at once,
    also for a cell that runs in the background, and the call waits without a
    thread (the handler returns
    `tools/tool_implementations/code_mode/sandbox.py:AWAITS_INPUT`). Once the program
    waits only for such calls and no other call or sleep of it runs
    (`tools/tool_implementations/code_mode/sandbox.py:_Run.parkable`), it parks: the sandbox dumps it, returns its
    worker, and the cell gives back its running-cell slot (`CodeCell._park`).
    An observation that sees the park ends with `NestedInputWait`, which the
    run saves; its stdout and calls so far stay in the cell's window. A dump
    that the memory share forbids (`MAX_DUMP_MEMORY_SHARE`, about 34 MB of
    heap with the default limits) is refused, and so is a dump that does not fit
    in `MAX_SUSPENDED_BYTES`, which counts a parked dump until nothing holds the
    cell's saved program, and a program that holds a
    result it has not received: each waiting call ends its request and fails with
    `tools/tool_implementations/code_mode/cells.py:PARK_REFUSED_MESSAGE`, and the program continues. A dump that
    still runs out of memory loses the worker, so the program stops with
    `tools/tool_implementations/code_mode/sandbox.py:PARK_MEMORY_MESSAGE`. When the run
    suspends, a cell whose program is parked for input is saved with the Monty
    version that dumped it, with or without an observation; other cells close.
    The cell keeps the request of each waiting call (`SavedCodeCell.requests`).
    After the answers, the cell continues as the `CodeCells.resume` (an
    observation waited) or `CodeCells.continue_open` (no observation) row of
    the Architecture flow says: it takes a running-cell slot, waiting for one,
    and loads the dump on a new worker.
    A dump from another program version (the Monty version plus the host
    interface version, `tools/tool_implementations/code_mode/cells.py:PROGRAM_VERSION`) stops the program with
    `tools/tool_implementations/code_mode/cells.py:PROGRAM_VERSION_MESSAGE`. An approved call runs then, unless its
    tool is gone, its function name now names another tool or another
    integration action (`CodeModeCall.integration_action_id`), or its parameters
    changed (`UNAVAILABLE_CALL_MESSAGE`); a
    rejected call raises the rejection in the program. The program's lifetime
    counts the time it ran before it parked, not the wait. A run that ends
    while a cell is parked closes it; a restored run that ends before a saved
    cell resumes gives that cell's observation the same cancelled record. The
    cells never delete a dump: the checkpoint row that saved it owns it and
    deletes it when it ends or is replaced
    ([[chat-persistence#checkpoints-for-approvals]]). A hook that
    raises fails the run, as for a direct call: `NestedCallGate.decide` raises
    `agents/tools.py:BeforeToolCallFailed`, a `BaseException` that the program
    cannot catch; the cell stops its program, and the observation that reports
    the end raises it out of the tool. When no observation reports it, closing
    the cells raises `agents/models.py:ReleaseFailed` from the run's finish or
    suspend hook, and the run fails. Nested calls run in the program's
    cancellation scope: the program's end, timeout or Stop cancels their model
    work and the HTTP work of tools that observe cancellation. Calls to a sequential tool, or sequence group, run one at
    a time in the order the programs made them
    (`tools/tool_implementations/code_mode/cells.py:SequentialCalls`, queued by the sandbox's
    `on_call_queued`), as direct calls do: each prepares its arguments, asks
    for approval and runs in its turn. A call that waits for input keeps the
    turn: the later calls of its program wait for input too, so the program
    can park, and a call of another program fails at once
    (`OtherProgramWaitsForInput`). A call that still runs when its program
    ends keeps the turn until it returns.
    The wait for a turn is cancellable. Each `CodeModeCall` has a `state` (`ok`,
    `error`, `unfinished`, or `running` for a call that had not ended when an
    observation returned); `is_error` derives from it and is False for
    `running`. A program that does not complete
    lists each call by state, and warns only about the calls whose state is
    not `ok`: they started and can have had effects
    (`tools/tool_implementations/code_mode/prompt.py:calls_note`). A call that never started gets no
    warning, so the model makes it again. A program that stops at
    `tools.<name>` that does not exist gets "Did you mean: tools.<function>?"
    after its error: the function of the tool of that name, else the closest
    function name, deferred ones included, with how to read a deferred stub
    (`tools/tool_implementations/code_mode/stubs.py:ToolStubs.missing_function_hint`, from
    `tools/tool_implementations/code_mode/cells.py:CodeCell._execute`). A stub names its Onyx tool only
    when the tool name is not a Python name: a Python name reads as a
    function of `tools`, and models call it. Each tool owns what a program receives:
    `Tool.code_mode_result` (`tools/models.py:CodeModeResultSpec`) gives the
    stub return type, the conversion (`CodeModeResultKind`: a JSON object, text,
    JSON when it parses, or an MCP CallToolResult)
    and whether the call takes a citation block. As in Codex, a program gets
    an MCP tool's whole CallToolResult as the server sent it: `content`,
    `structuredContent` and `isError`. A server-reported failure (`isError`)
    returns that result and does not raise; auth and transport failures still
    raise. `structuredContent` can be any JSON value; a null stays and an
    absent one stays out (`server/features/mcp/models.py:MCPCallResult`).
    The MCP SDK checks a result against the schema of the negotiated version,
    which before 2026-07-28 allows only an object. The client's read stream
    (`server/features/mcp/client.py:_StructuredContentStash`) moves any other
    value aside for that check, and `MCPCallResult` puts it back.
    The model reads the typed result view in direct tool calls
    (`tools/tool_implementations/mcp/results.py:result_view`, see
    [[mcp-and-custom-tools]]).
    `CustomToolCallSummary.call_result` carries the CallToolResult live, and is
    not saved or streamed; `tool_result` and `files` keep what the chat shows.
    It leaves out the bytes of image, audio and blob content
    (`tools/tool_implementations/mcp/results.py:program_call_result`). In
    their place, each such block has the saved file's ID in `fileId`, or in
    `note` why Onyx did not save the file. `result_view` makes both, so
    they agree. A program parked before a change to these values stops on
    resume (`tools/tool_implementations/code_mode/cells.py:PROGRAM_VERSION`, Monty version plus
    `_HOST_INTERFACE_VERSION`); bump that number with such a change.
    The stub types an MCP function as `CallToolResult`,
    or as its own copy whose `structuredContent` takes the type of the
    tool's output schema
    (`tools/tool_implementations/code_mode/stubs.py:_mcp_result_type`). `CodeModeResultSpec.output_schema` carries the tool's
    stored `outputSchema` (`Tool.mcp_output_schema`, saved when the server's
    tools sync). The stub declares it as a TypedDict when its top level is an
    object whose property names are Python names that NFKC does not change;
    otherwise the stub annotates the result from the schema
    (`tools/tool_implementations/code_mode/stubs.py:_schema_result_type`). When the content is a model's
    JSON, the spec names the model (`CodeModeResultSpec.model`) and
    `tools/tool_implementations/code_mode/stubs.py:model_declarations` renders its TypedDicts from the model's fields,
    so the stub follows the model (`LlmPythonExecutionResult`, `ImageResult`). The search tools share
    `tools/tool_implementations/utils.py:SEARCH_RESULTS_CODE_MODE_RESULT`: the
    stub declares the `SearchResult` and `SearchResults` TypedDicts from their
    source, and the result formatter builds those types; `tools/tool_implementations/code_mode/stubs.py` imports no other tool
    implementation. An error result raises
    `RuntimeError` with the error text, except an MCP tool's own `isError`
    result, which the program gets as its CallToolResult. Each `CodeModeCall` keeps its tool call id
    (`<run call id>:<index>`, the same in traces, saved history and the
    UI), the tool row id (for reconnect cards) and a bounded copy of the text
    (`MAX_SAVED_CALL_CHARS`, `MAX_SAVED_EXECUTION_CHARS`). `chat/tool_results.py`
    owns two fields with phases: `metadata` (search planning) is set while the
    turn runs and cleared on save, and `displayed_document_ids` is set on save
    and used on restore to rebuild `details.displayed_docs`.
    `chat/tool_results.py:tool_result_parts` expands a result into its nested
    calls, so `ChatFeature` folds their search context and reads their
    artifacts as for direct calls.
    `image(ref)` (`tools/tool_implementations/code_mode/cells.py:CodeCell._image`)
    is a blocking host function: the sandbox runs it on a call thread as it
    runs a tool call, and a program parks only after it returns. It calls
    the `ImageResolver` that `CodeCells` gets: `ChatFeature` binds
    `tools/tool_implementations/mcp/file_references.py:image_file` to the chat
    ID and `MAX_MCP_IMAGE_BYTES`, and code mode gets no chat ID. `image_file`
    checks a chat file ID with `chat_file_record`, the check of MCP file
    arguments, so a program names only files of its chat. A ref with a `/` is
    a VM path: it is read through `ToolContext.sandbox_read_file` and saved as
    a chat output file. Both kinds are decoded with PIL, as
    `chat/tool_images.py` decodes them. A missing file, a file that is not an
    image and one over
    `MAX_MCP_IMAGE_BYTES` raise ValueError in the program, and a stopped call
    raises as a cancelled tool call does. The cell keeps each shown image
    (`ProgramImage`, also in `SavedCodeCell.images`), once per file: a
    repeated chat file ID reuses its image, and a VM path is read again each
    time, as the program can draw it again. A program shows at most
    `MAX_SHOWN_IMAGES`. Each observation and closing record lists the images
    of its window (`CellWindow.images`); `chat/tool_images.py:tool_images`
    gives them to the model with the cap, markers and placement of tool
    images. The chat's delete deletes a file that image() saved from the VM
    (`db/chat.py:_tool_result_file_ids`).
15. `code-mode-citation-blocks` **Only citing calls take citation numbers.**
    `CitationAllocator` gives each in-flight search, web search or open URL
    call its own block of `CITATIONS_PER_TOOL_CALL` numbers, and compacts once
    no call is in flight. `chat/tool_results.py:tool_result_sources` derives a
    code mode result's documents and citations from its calls' search details,
    in every window; [[citations]] reads them through that accessor.
16. `code-mode-store` **Only `store()` values outlive a program, and the
    conversation holds them.** Each run call (`execute_code`) runs in a fresh
    interpreter, so variables, functions and imports do not carry over. A
    program keeps JSON values with `store(key, value)` and reads them with
    `load(key)` (None when missing); both are plain functions, declared in
    `tools/tool_implementations/code_mode/store.py:STORE_STUBS` and reserved as
    tool function names. Storing None deletes the key. Writes are buffered in
    `tools/tool_implementations/code_mode/store.py:ProgramStore`. They commit
    when the program ends by itself: it completes, or stops at an uncaught
    exception (`SandboxResult.commits_store`). A program that is stopped, times
    out or fails the type check commits nothing. A commit holds only the keys
    whose value differs from the store at commit time, so a write that undoes
    another cell's later change still commits. The commit
    (`tools/tool_implementations/code_mode/models.py:StoreCommit`) gets the next
    ordinal of the branch at that moment, so commits follow completion order,
    not the order of the calls. It also names the commit it was made against
    (`StoreCommit.follows`), and the fold applies a commit only after that one.
    A commit stays in memory until a saved result reports it, and a later
    commit can be saved first, for example by the save when a child response
    starts. After a server stop the restored store is still a prefix of the
    commit order: it drops the later commit too, and a dropped commit does not
    count toward `MAX_COMMITTED_BYTES`. The fold lists dropped commits in
    `StoreSnapshot.dropped`, and the first program that starts after the drop
    names their keys in its first observation
    (`CodeModeExecutionResult.lost_store_writes`); a cell rejected with
    `BUSY_MESSAGE` leaves the note to the next one. The report keeps one
    ordinal, the highest dropped one, and covers every dropped commit up to
    it; the fold then leaves out those commits, so the note shows once. No cell
    waits for another cell's
    commit. A cell whose closing record was saved before its program ended
    (the response ended or the run paused after `STOP_GRACE_SECONDS`) commits
    nothing, since no saved record would hold the commit. It is saved on the window that reports the
    completion (`CellWindow.commit`): the observation's, or its `CellClosing`
    when the cell completed after its last observation. The store has no table
    or cache: `tools/tool_implementations/code_mode/store.py:store_snapshot`
    folds the commits in `ToolInvocation.recorded_results`, plus this
    response's commits not yet recorded, in ordinal order, key by key. So it
    follows chat branches and checkpoint restore and survives restarts and
    compaction. Do not read
    `ToolInvocation.messages` for this: compaction hides old results from it.
    `agents/tool_execution.py:ToolBatch._recorded_before` adds this step's
    message and its completed results. A cell takes its store snapshot when it
    starts. Prior turns reach the messages
    through `chat/chat_utils.py:capture_chat_history` (`read_response_steps`
    keeps `details`). Limits (`MAX_STORED_VALUE_BYTES` 256 KB per value,
    `MAX_STORE_BYTES` 1 MB in total, `MAX_COMMITTED_BYTES` 16 MB of commits per
    chat, as JSON) raise in the program when `store()` would exceed them, so
    saved writes stay bounded; the saved-call bounds do not cut them. The
    chat-limit check counts stored values only, not deleted keys, in
    `store()`, in the commit and in the saved total
    (`tools/tool_implementations/code_mode/models.py:StoreCommit.size_bytes`).
    A commit that would exceed `MAX_STORE_BYTES` or `MAX_COMMITTED_BYTES` with the commits
    that other cells made meanwhile is discarded instead
    (`tools/tool_implementations/code_mode/cells.py:_StoreCommits.commit`), and
    the observation or closing record that reports the end lists the discarded
    keys. Inside one
    program, a released wait keeps all program state: sandbox-defined classes
    and instances survive a resume on another worker. Host `ClassInstance`
    values would not, and code mode passes none.
18. `code-mode-interrupted-run` **A stopped or interrupted program keeps its
    calls and never runs twice.** On Stop, the observation that is attached to
    the cell returns no result (`AgentCancelled`) and stays attached. At the
    run's end, `CodeCells.finish` saves it: its window as the call's result
    (status `cancelled`, each call with its state), through the run's finish
    hook. A cancelled cell commits no store writes. A restored run that finds
    a call started by a lost owner saves the tool's `Tool.interrupted_result`
    instead of running it again; the result ends the call through
    `agents/runtime.py:Run.finish_tool`, as a completed call does.
    The call's status is `error`. `CodeModeTool` sets it to
    `tools/tool_implementations/code_mode/code_mode_tool.py:INTERRUPTED_PROGRAM_RESULT`
    (an error without details). `WaitCodeTool` sets it to
    an error without details that names the shape's wait tool
    (`tools/tool_implementations/code_mode/code_mode_tool.py:RESTORED_WAIT_MESSAGE`): the cell's last saved observation stays
    `running`. At the end of every run, `RunHooks.on_finish`
    (`chat/agent.py:_finished_cells`) calls `CodeCells.finish`. It stops each
    open cell (`terminated`, or `cancelled` when Stop stopped it first), waits
    up to `STOP_GRACE_SECONDS` from the first stop request, and returns a
    `ToolResultAmendment` for each observation that Stop interrupted and for
    each cell whose last saved observation is `running`. The amendment adds a `CellClosing` (`reason="response_ended"`)
    with the calls, output, result and store commit after that observation;
    its text is formatted like an observation (`format_content`). When the
    run suspends (see `ToolInvocation.run_work`), `RunHooks.on_suspend`
    (`chat/agent.py:_suspended_cells`) calls `CodeCells.suspend`, which does
    the same with `reason="suspended"` before the run captures its state. A
    cell that ended keeps its end in that closing record; a later wait tool
    call on the cell says so (`tools/tool_implementations/code_mode/prompt.py:closed_cell_text`). A cell whose program
    waits for input, with or without an observation, is saved instead
    (`CodeCells.saved`); its requests stay open. For a
    restored run, `tools/tool_implementations/code_mode/cells.py:_interrupted_amendments` closes such observations
    with `reason="interrupted"` and status `cancelled`, since what the cell did
    after them is not known; a cell that stays saved gets none. A cell that a
    restored run rebuilds takes its last running observation from the
    recorded results, so it gets its closing record as a live cell does, also
    when it ends in the background with no wait tool call. The run applies the amendments before it saves
    and publishes `ToolResultAmendedEvent` for each, before `AgentEndEvent`.
    Their calls, also the unfinished ones, may have had effects. The final
    `code_mode_delta` has `status="cancelled"` live and on replay. A tool whose
    rerun can repeat effects must set `interrupted_result`.
19. `sandbox-program-value` **A sandbox call gives a program other data
    than the model.** `exec_command` and `write_stdin` use
    `CodeModeResultKind.DETAILS`:
    `tools/tool_implementations/code_mode/stubs.py:program_value` returns the result
    details as the spec's model declares them (`ExecCommandOutput`, a base of
    the saved `SandboxExecResult`, so `type` and `truncated` stay out), while
    the model reads the exec header text. A tool whose program value is not its
    content uses this kind; do not special-case a tool name. All sandbox
    tools set `interrupted_result`, and a patch that fails verification writes
    nothing; a sandbox error during the writes can leave some files changed,
    and the error names them and the file that failed. `edit` and `write`
    change one file, after all checks pass.

---

## Decisions

- **Code mode uses Monty in process, not a container.** A
  nested tool call must call back into Onyx (search, MCP credentials,
  citations). A container has no callback channel, and a
  container per call costs 100 ms or more. Monty starts a program in under a
  millisecond on a warm worker, or about 15 to 30 ms when programs that start
  together wait for a new worker process, and suspends at each tool call.
  Codex uses a V8 isolate for the same reason; Python matches the rest of
  Onyx and the model's tool stubs.
- **A code mode program can outlive its step, as a Codex cell does.** A
  program that waits on slow tools or sleeps would otherwise hold the model
  step until it ends. The run tool returns at its yield time (`yield_time_ms`,
  or `timeout` for Claude models) and the cell keeps running; the model
  works on and gets the rest with `wait` or `poll`. A cell
  never outlives its response: `CodeCells.finish` stops it, and a closing
  record saves what it did after its last observation, so the saved history
  and the next turn see its side effects. Its driver and tool call threads join
  the run's work (`ToolInvocation.run_work`); the tool phase waits for the
  driver, and the run drains only after a call that outlived the program
  returns.
- **Code mode keeps values with `store()`, not interpreter state.** The
  model chooses what persists, so the saved data stays small and JSON. Workers
  stay stateless, so any worker in any process can run the next program. The
  store lives in saved tool results, so it follows edits and regenerations
  and needs no memory in the API server. Codex code mode makes the same
  choice; its store lives in process memory, this one in the conversation.

---

## Known issues

- **Code mode limits.** Monty's `asyncio.gather` takes no keyword arguments,
  so the tool description teaches a `try`/`except` wrapper instead of
  `return_exceptions=True`. Monty cannot suspend for an external tool call while
  unpacking a generator into arguments. Use a list comprehension or
  call `list()` first. Parallel `internal_search` calls in one program
  each run query expansion. Onyx merges direct calls first. A checkout waits up
  to `CHECKOUT_TIMEOUT_SECONDS` (15 s) in steps of `CHECKOUT_POLL_SECONDS`
  (0.25 s), so it notices Stop; a new program that cannot get a worker fails
  with `BUSY_MESSAGE`, and a resumed one waits up to its lifetime. Each
  checkout gets a new worker process. The pool refills `min_processes` (1) in
  the background, so one checkout at a time takes under 1 ms, but checkouts
  that arrive together beyond that one wait for a spawn, about 15 to 30 ms.
  Dumps are skipped by the worker's memory growth since checkout. Before the
  first dump that growth includes about 20 MB of type checker memory, so with
  the default limit a program with more than about 12 MB of heap keeps its
  worker while it waits. Resident memory counts only the pages a program has
  written, so the check cannot see an allocation that the program never
  writes: `bytes(36_000_000)` grows the worker by about 2 MB, and its dump
  runs out of memory, which loses the worker and fails the program with
  `DUMP_MEMORY_MESSAGE`. Monty reports no heap size, so no check here closes
  this gap.
- **The code mode store can lose old writes.** A turn that does not persist
  content (incognito) saves no tool results, so its writes last only for that
  response. Responses saved without response items replay without `details`
  and contribute nothing.
---

## Dependencies

- [[tools-framework]]: the `Tool` interface and tool construction.
- [[file-store-and-user-files]]: generated files and their session stamp.
- [[streaming-protocol]]: code mode and sandbox packets, and the Python
  packets that saved chats replay.

---

## Recipes

- `investigate-python-not-run` **Investigate "the model never runs Python".** Python runs only
  through the sandbox shell tool. Check that the turn has the sandbox tools: a harness sandbox
  runtime is on, and the turn is not anonymous, incognito, multi-model, a bot
  turn or a restricted API key's turn (`chat/execution.py:construct_chat_tools`). The agent and per-message gates are in
  [[tools-framework#investigate-tool-not-called]].

---

## Verification

- Saved Python results: `backend/tests/unit/onyx/chat/test_semantic_renderer.py`.
- Code mode: `backend/tests/unit/onyx/tools/code_mode/`,
  `backend/tests/unit/onyx/chat/test_code_mode_chat.py`,
  `backend/tests/unit/onyx/chat/test_tool_results.py` (the shared result
  readers), the MCP `isError` cases in
  `backend/tests/unit/onyx/tools/test_mcp_tool_result.py`, and
  `backend/tests/external_dependency_unit/tools/test_code_mode.py` (a mock LLM
  calls internal search from a program), and
  `backend/tests/integration/tests/llm_workflows/test_code_mode.py` (a program
  through the real server: nested search, replay, `store()` across messages).
  CI runs the chat integration directories again with `CODE_MODE_ENABLED=true`
  (`code_mode_dirs` in `.github/workflows/pr-integration-tests.yml`) and the
  `@code-mode` Playwright specs in the `code-mode` project. Mock LLM scripts
  pick the call shape with `tool_call_reply` and `requires_code_mode`
  (`backend/tests/integration/common_utils/managers/mock_llm.py`) or
  `mockLlmToolCallReply` (`web/tests/e2e/utils/mockLlm.ts`); external
  dependency unit tests take the `code_mode` fixture
  (`backend/tests/external_dependency_unit/conftest.py`) to run in both modes. Web:
  the code mode cases in
  `web/src/lib/timeline/chat/message/messageComponents/AgentMessage.test.tsx`,
  `web/src/lib/timeline/chat/transformers.test.ts`,
  `web/src/lib/timeline/chat/hooks/useTimelineHeader.test.tsx`
  and the code mode block of
  `web/src/lib/timeline/chat/hooks/packetProcessor.test.ts`
  (cells and closing records, live and replay order).
  Playwright: `web/tests/e2e/chat/code_mode.spec.ts` (a call that outlives a yield reads
  as one direct call, with a wait tool call or at response end) and
  `web/tests/e2e/chat/tool_history.spec.ts` (a custom tool call, direct or from
  a program, after a reload). Mobile:
  `mobile/src/chat/timeline/__tests__/grouping.test.ts` and
  `mobile/src/chat/timeline/__tests__/transformers.test.ts`.
- By hand, set `CODE_MODE_ENABLED=true`, attach an MCP server and internal
  search to an agent, and ask a question that needs both; reload the chat,
  expand the timeline, and check that each call shows once as its own step.
- By hand, in a chat with a sandbox, ask for a chart. The model must run
  Python with the shell tool and publish the image, and the image must still
  show after a reload.
