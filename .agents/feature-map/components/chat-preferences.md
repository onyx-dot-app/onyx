# Chat Preferences

> Per-user preferences that reach the prompt (profile, language, memories),
> plus the workspace `Settings` store that the admin Chat
> Preferences page and other admin pages edit.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE. Search Mode and the LLM gateway switch need Business, and
chat retention needs Enterprise. The settings API enforces these tiers.

---

## User experience

- **A user** sets a full name, a preferred name (the name Onyx calls the
  user) and a work role in Settings > Account, and free-text instructions ("I
  prefer short answers") in Settings > Chat Preferences. The next message in any chat,
  including the open one, uses them. Onboarding also sets the full name, the
  preferred name (labeled Nickname) and the role (`lib/users/components.tsx:ProfileFields`).
  The prompt and `{{user.name}}` use `User.addressed_name`: the preferred name,
  else the full name. The prompt also gives a different full name on its own
  line. The work role select offers `web/src/lib/users/workRoles.ts`; any other
  stored text shows as "Other" with its text.
- **A user** uploads a profile photo in Settings > Account, crops it in a
  dialog, and can later replace or remove it from the avatar's menu. Every
  avatar of that user shows it, else the initials. Anonymous visitors cannot set one, and deleting
  the user deletes it. The tab also shows the user's organization role and, on
  multi-tenant deployments, the tenant ID.
- **A user** lets the assistant remember facts. With the memory tool on, the
  assistant edits the user's memory files (`MEMORY.md` plus topic files) during
  a chat when it decides to. The step says only "Updating memory" or
  "Checking memory", with no file name or diff, and a button that opens the
  memory window at the file it touched. A call
  that removes entries (a file delete, or a change that leaves fewer entries
  than it replaces) waits for the user's approval, also inside a code mode
  program ([[#memory-removals-need-approval]]).
  Settings > Chat Preferences shows the files read-only, each with its last
  update time; the memory window lists them in the Opal `FileTree` that the
  skill Contents tab also uses (`MEMORY.md` first, then folders, then files by
  name), and links each line whose sources are known to the chats
  that taught it; memories that the migration carried over have none
  (`memory_line_source`, written by `db/memory.py:MemoryEdit`: a new line
  takes the edit's chat, a rewritten line keeps the sources and the earliest
  added date of the lines it replaced). Lines carry no dates; the daily
  dream reads each line's added date from its sources. There is no change
  history or undo. To change memory, the user asks the assistant; the input
  below the memory window (`sections/settings/MemoryEditInput.tsx`) opens a
  new chat that sends the request.
- **A user** asks about an earlier chat. Every signed-in user's turn has the
  `search_chats` tool
  (`backend/onyx/tools/tool_implementations/memory/search_chats_tool.py`), which
  returns ranked, dated excerpts of the user's other chats. It is the only
  tool that reads past chats: `postgres_query` has no chat tables. Its read
  runs in `postgres_query`'s read guard (`backend/onyx/db/postgres_tool.py:tool_transaction`:
  one snapshot under the statement timeout). The user's own
  "Search Past Chats" switch (`user_preferences.search_past_chats`) turns it
  off; there is no admin control, and the memory switches do not affect it. It
  shows as a memory step.
- **A user** can turn off "reference memories". Saved memories then stay out
  of the prompt, but the memory tool can still write them. To stop new
  memories, the user turns off the memory tool.
- **A user** picks a UI and answer language, or follows the workspace default.
- **A user** chooses, in Settings > Chat Preferences, whether Enter and the send arrow wait
  for the current step or interrupt current work. Ctrl/Cmd+Enter always queues
  a follow-up.
- **A user** sets the theme, language, interface and response fonts, chat
  background, transcript width, auto-scroll and smooth streaming in
  Settings > Appearance. The response font applies only inside chat answers.
  Transcript width is stored per browser, not on the server. Wide widens only
  an open conversation, not the new-session view. Mobile widths hide its control,
  because chat is always full width there.
- **A user** sets accessibility options in Settings > Appearance >
  Accessibility: motion (follow the OS, or always reduce), notifications
  (close by themselves, or stay until closed; **Close all** under the toast
  pile clears them) and dynamic conversations (unload off-screen chat
  messages; off keeps every message reachable by screen readers).
- **An admin**, at Admin > Chat Preferences, sets workspace chat options. These
  include the team name and context that every prompt includes, the default
  language, the default assistant's system prompt and built-in tools, and the
  chat naming and search models. A change applies to every user on their next
  request. The Search Decision Model row, in the Decisions section of Default
  Models, sets the SEARCH_SELECTION model, a chat or decision model, which
  internal search uses to select and expand sections; Chat Default uses the
  chat's own model.
- **An admin who sets a paid option below its tier** gets a 402 and the stored
  value does not change.
- **In an incognito chat**, a memory request fails openly. The model is told
  that nothing was saved, and it tells the user.

---

## Scope

This component owns:
- the `user_preferences` table, its readers and writers, and how its values
  reach the prompt context each turn;
- memory files and the memory tool;
- the workspace `Settings` store: the stored record, its read path with env
  overrides, the partial admin PATCH under the write lock, and the public read.
  A feature that adds a field owns what the field means; this component owns
  how the field is stored, read and written.

It does not own:
- [[context-assembly]]: the order and wording of the prompt sections.
- [[agents-personas]]: the default assistant row and the
  `/admin/default-assistant` API.
- [[editions-and-gating]]: the tier rules for paid `Settings` fields, and the
  `tier` and `ee_features_enabled` values on the settings read.
- [[billing]]: the license status that the EE settings read applies.
- [[llm-providers]]: how the chat naming and search selection models resolve,
  and the personal default model string.
- [[tools-framework]]: why the memory tool skips the tool options.
- [[auth-and-identity]]: the user routes, the IdP profile snapshot, and the
  meaning of `invite_only_enabled` and `anonymous_user_enabled`.
- [[plugins]]: Default Chat selection of MCP and OpenAPI tools.

---

## Architecture

**Storage.** `User` keeps identity, access and profile fields, including
`personal_name` and `personal_role`. Every setting that a user picks for
themselves is a typed column of the `UserPreferences` model, one
`user_preferences` row per user. The free-text preferences are its
`instructions` column; the API still calls them `user_preferences`. Pinned
assistants have their own table, `user__pinned_persona`.

A user has no row until their first save. `db/user_preferences.py`:

- `fetch_user_preferences` returns the saved row, or an unsaved row of the
  column `default` values. Each column's `server_default` gives the same
  value. The shared anonymous account always gets the defaults, with both
  memory switches off.
- `upsert_user_preferences__no_commit` is the one write path. It saves only
  the values given, with `INSERT ... ON CONFLICT (user_id) DO UPDATE`. The
  first save creates the row; columns not given get their defaults. The
  caller commits. It rejects the anonymous account with `INSUFFICIENT_PERMISSIONS`.

The auth layer loads `User` on every request without the preferences. Code
that needs them reads them with one `fetch_user_preferences` call: `GET /me`,
the settings routes, the TTS route, and a chat turn.

**UI preferences.** Boolean columns store small interface choices, such as
`paste_as_tile` and `interrupt_on_send`. Each has its own `PATCH` endpoint in
`server/manage/users.py` and a flat field in the API model
`server/manage/models.py:UserPreferences`.

**Accessibility preferences.** `motion`, `popup_dismissal` and
`dynamic_conversations` are `user_preferences` columns, saved through
`PATCH /user/appearance`. Motion rides the appearance cookie (below) as
`data-motion` on `<html>`. The Opal `motion-reduce:` and `motion-safe:`
variants, `@variant motion-reduce` rules and `prefersReducedMotion()` from
`@opal/utils` read it together with the OS setting. Use them in new animation
code, not a raw `prefers-reduced-motion` query.
`web/src/providers/AppearancePreferencesProvider.tsx` applies the rest once
`/me` loads: `MotionConfig` for motion/react, `toast.setPersistentByDefault`
for stay-on-screen notifications (toasts already on screen with the default
time become persistent too), and `DynamicConversationsContext`. When dynamic
conversations are off, `WindowedRow` keeps every chat row mounted and
`OlderMessagesLoader` loads all older pages without waiting for a scroll.

**From setting to prompt.** `chat/process_message.py:prepare_chat_turn`
([[core-chat-loop]]) reads the preferences once per turn. It passes their chat
defaults to `llm/factory.py:get_llm_for_persona`, and the row to
`db/memory.py:get_memories`, which builds one `UserMemoryContext`. It copies
both memory switches into `ChatTurnSetup`. Nothing is cached on the chat
session, so a change applies on the next message. A memory
that the tool saves during a turn reaches the prompt on the next turn.

Language falls back from `UserPreferences.language` to `Settings.default_language` through
`server/settings/store.py:resolve_user_language`.
`server/manage/users.py:set_preference_cookie` copies the resolved language into
the `NEXT_LOCALE` cookie, so the UI and the answers use the same language.

**Appearance cookie.** `PATCH /user/appearance` saves the fonts and the
accessibility preferences. It and `GET /me` call
`server/manage/users.py:set_appearance_cookie`, which keeps the
`onyx_appearance` cookie (a form-encoded query string) equal to the saved
first-paint values: the fonts and motion. `set_preference_cookie` writes both
preference cookies with the same attributes. `web/src/app/layout.tsx` parses
it with `web/src/lib/appearance/preferences.ts:parseAppearanceCookie` and
renders the `data-interface-font` / `data-response-font` / `data-motion`
attributes on `<html>`, so the first paint has the saved fonts and motion.
`web/src/providers/AppearancePreferencesProvider.tsx` is the one client owner
of the appearance preferences. It applies the saved values to `<html>` after a
save or a newer `/me`, wraps the app in `MotionConfig`, sets the toast
default and provides the dynamic-conversations flag.
`web/src/app/globals.css` maps each attribute to the font variables that the
typography presets read.

`chat/prompt_utils.py:build_chat_prompt` substitutes `{{user.<key>}}`
placeholders into the agent, project and task prompts on each step, and
`prepare_chat_turn` substitutes them before it reserves tokens. Name, role and email never overwrite an
IdP field with the same key. [[context-assembly]] owns the prompt section
where each value lands.

**Memory files.** Each `memory` row is one file of a user, keyed by
`(user_id, path)`. `MEMORY.md` is the index: `db/memory.py:get_memories` puts
its text in `UserMemoryContext.memory_index`, and the other paths in
`memory_files`. `build_user_information_prompt` shows both; the model reads
other files with the tool. Limits are in `db/memory.py` (`MEMORY.md` 4,000
characters, other files 20,000, 50 files). `build_chat_prompt` gives this
section as a system message right after the system prompt, for every model.
Do not make it a user message: Anthropic joins consecutive user messages into
one turn, so the user's first message joined the end of `MEMORY.md`, and
Claude read the request as a memory line and did not answer it. LiteLLM moves
every system message of an Anthropic request into its system block. The head
cache breakpoint ends after the base prompt, so the base prompt caches across
users and a memory change does not invalidate it.

The memory functions differ by model family
(`tools/tool_implementations/memory/`). Claude models get one function per
operation, with the names and arguments they are trained on
(`tools/tool_implementations/memory/memory_tool.py:CLAUDE_MEMORY_TOOLS`): `memory_list`, `memory_read`,
`memory_write`, `memory_str_replace` and `memory_append` are immediate code
mode functions, and `memory_delete` is deferred in the `memory` namespace.
Paths may start with `/`, and results show them with one. MEMORY.md is in
the prompt; the other files are listed there only for a family with a read
function (`chat/prompt_utils.py:build_user_information_prompt`), by the name
the model calls it. The chat context snapshot records that name with the
files (`chat/models.py:MemorySection.reader`), so the cached prefix keeps
the list it showed, and a reader that appears or goes is told in a reminder.
OpenAI models get `bio(new_information)`
(`tools/tool_implementations/memory/bio_tool.py:BioTool`): one call of the chat's model
(`secondary_llm_flows/memory_remember.py`, `LLMFlow.MEMORY_REMEMBER`) plans
the changes in the daily dream's plan shape
(`secondary_llm_flows/models.py:MemoryPlanCommand`). The plan is
made once per call in `Tool.complete_arguments` (`BioTool._with_plan`),
before the approval step, so the card shows the exact entries it removes and
an approved call runs the saved plan. In a program, the calls of the memory
functions run one at a time in program order, each with its plan and
approval in its turn, and a call that waits for approval holds the later
ones (`tools/tool_implementations/code_mode/cells.py:SequentialCalls`). Every change runs through `tools/tool_implementations/memory/memory_tool.py:apply_memory_command`.

```
tool_constructor.py: enable_memory_tool, use_memories (ChatTurnSetup) -> memory functions of the family
MemoryChangeTool._run                        tools/tool_implementations/memory/memory_tool.py
  change in incognito?  -> error result to the model, nothing saved
  change_memory         -> under edit_memory's lock: check_memory_change, apply_memory_command
    stale version, "new" on an existing file, failed match -> MemoryConflict: current text + version
    bad path, over a limit -> MemoryToolError, nothing saved
  result: path + new version; MemoryResult details -> live packet (MemoryToolDelta: command, path)
BioTool._with_plan         -> plan + versions it read + entries it removes
BioTool._run               -> refused when a planned file changed; else applies the plan
```
Each function class owns its step command (`MemoryTool.STEP_COMMAND`,
`MemoryTool.step`), and `chat/renderer.py` reads it from the class of the
call's name. Saved chats with the single `memory` tool, in either of its
shapes, replay through `tools/tool_implementations/memory/memory_tool.py:memory_step`, so their `view`,
`insert` and `rename` steps still render
(`server/query_and_chat/session_loading.py:_saved_memory_delta`).

**Two memory switches.** `use_memories` is a read switch.
`chat/process_message.py:prepare_chat_turn` passes the full context to the
run, so the memory tool can still change memories, and uses
`without_memories()` only for the token reservation.
`chat/execution.py:create_chat_agent` passes `ChatTurnSetup.use_memories` as
`inject_memories_in_prompt`; `chat/prompt_utils.py:build_chat_prompt` and
`tools/tool_implementations/search/search_tool.py:SearchTool._run` strip
memories when it is false. `construct_tools` passes it to the memory
functions as `read_memories`: `memory_list` and `memory_read` are refused,
and `bio`'s planner sees no file and only adds.
`enable_memory_tool` is the write switch.

**Prompt shortcuts are gone.** Skills ([[skills]]) replace them. No code
reads or writes them. The `inputprompt` tables and
`user_preferences.shortcut_enabled` stay for one release; see
[TECH-DEBT](../TECH-DEBT.md#prompt-shortcut-tables-are-kept-for-one-release).

**The workspace `Settings` store.** One `Settings` record per tenant lives in
the key-value store, so a new field needs no migration.
`server/settings/store.py:load_settings` validates the stored record, then
applies env overrides and clamps, and reads `anonymous_user_enabled` from the
cache, not from the record.
`backend/onyx/server/settings/api.py:admin_patch_settings` holds `settings_write_lock`, loads with `raise_on_error=True`, merges only the
fields the request sent, applies the tier checks, stores, and returns a fresh
read. `backend/onyx/server/settings/api.py:fetch_settings` returns the record
plus computed values to every user and to anonymous visitors. Several admin
pages write the record; find them with
`git grep -ln "updateAdminSettings\|/api/admin/settings" web/src`. Many backend
paths read it; find them with `git grep -n load_settings backend`.

---

## Contracts and traps

1. `use-memories-read-only` **`use_memories=False` does not stop memory
   writes.** Only `enable_memory_tool` does. A user who asks Onyx to stop
   remembering must turn off the tool. Keep the two flags separate in the UI
   and in the turn code (`inject_memories_in_prompt`). The admin setting
   `memory_enabled` turns both off for every user;
   `chat/process_message.py` applies it once, where it reads the preferences,
   through `server/settings/store.py:load_memory_enabled`, which fails closed.
   Past-chat search has only the user's `search_past_chats` preference.
2. `memory-tool-ignores-tool-choice` **The memory tool ignores per-message tool
   choices.** A user who turns off every tool for one message still has the
   memory tool while `enable_memory_tool` is on
   (`tools/tool_constructor.py:construct_tools`, [[tools-framework]]).
3. `memory-edit-by-text` **Memory edits match text, and name the version
   they were made against.** `str_replace` needs `old_str` exactly once in
   the file's current text. Each Claude change passes `if_version`: the first
   12 hex characters of `db/memory.py:memory_hash` (`memory_version`) from the
   model's last read or write, or `new` for a file that must not exist.
   `tools/tool_implementations/memory/memory_tool.py:check_memory_change` refuses any other version, and the
   result shows the current version and text (past 9,000 characters, only the
   version and an instruction to read again), so one retry succeeds. Writers
   for one user also take an advisory lock in `edit_memory`, so two racing
   writers with the same version land one change and refuse the other. With
   reading off a change can only add: append to a file, or make one; a
   refusal then shows no text. `bio` and the dream pass no version: `bio`
   checks that each file its plan names is still at the version the planner
   read. The MEMORY.md in the prompt can be older than the file: each turn reads
   the current memory, and while a chat's prompt cache lives the chat
   context snapshot keeps the prompt's MEMORY.md and tells of the new text
   in a reminder (`chat/context_snapshot.py`, [[context-assembly]]). Do not
   put memory into the prompt prefix around it.
4. `no-memory-write-in-incognito` **Never write a memory in incognito.** The
   checks in `tools/tool_implementations/memory/memory_tool.py:MemoryChangeTool._run`
   and `tools/tool_implementations/memory/bio_tool.py:BioTool._with_plan` must run before a change. It reads the
   record mode from a context variable that `chat/execution.py:start_chat_turn`
   sets, so it works only in threads that copy the turn's context. A new memory
   writer needs the same check and the explicit error result, so the model
   does not claim it saved something.
5. `memory-read-only-outside-chat` **Every memory write goes through
   `db/memory.py:edit_memory`.** It holds the user's advisory lock, so
   concurrent writers lose no change. The memory tool and dreams are the only writers;
   `PATCH /user/personalization` takes no memories. A new writer must apply
   changes with `tools/tool_implementations/memory/memory_tool.py:apply_memory_command`, so limits and path
   rules hold.
6. `memory-removals-need-approval` **Removing memory waits for the user.**
   `memory_write`, `memory_str_replace`, `memory_delete` and `bio` carry the
   `onyx:memory.remove` approval scope. Their `approval_details` show a card
   only for a change that leaves fewer entries than it replaces
   (`tools/tool_implementations/memory/memory_tool.py:entry_changes`), with the exact entries; a Claude change
   against another version than the file's asks nothing and fails when it
   runs. Inside a code mode program the card is a nested request of the
   program's call, and the program continues after the decision. The turn's
   approval mode picks `removals` in `tools/tool_constructor.py`: interactive
   asks, an eval run allows, and a run with nobody to ask (bots, anonymous)
   refuses the change. Adds and one-for-one updates never ask. Daily dreams
   remove without asking; the user sees the result in Settings. A client that
   sends chat messages through the API must answer the approval, or the
   removal never runs.
7. `prompt-section-explicit-position` **A new prompt section needs an explicit
   position.** Add it in `chat/prompt_utils.py:build_user_information_prompt` at
   a chosen place, not at the end, and run a prompt eval ([[context-assembly]]).
8. `settings-fields-public` **Every `Settings` field is public.**
   `backend/onyx/server/settings/api.py:fetch_settings` returns the whole
   `UserSettings` to every user and to anonymous visitors. It hides nothing. Put
   an admin-only or secret value in its own store, or strip it in
   `fetch_settings`.
9. `settings-write-under-lock` **Every read-modify-write of `Settings` holds the
   lock and fails closed.** A writer outside the admin PATCH must wrap the load
   and the store in `server/settings/store.py:settings_write_lock` and load with
   `raise_on_error=True`, as `server/settings/store.py:clear_chat_retention`
   does. Without the lock, two writers drop each other's field. Without
   `raise_on_error`, a read error stores defaults over every field, including
   access-control fields such as `invite_only_enabled`.
10. `settings-record-validates-whole` **One invalid field resets the whole
   record on read.** `load_settings` validates the stored record as one
   `Settings` model. If a field's type or constraint changes so that an old
   stored value fails validation, readers without `raise_on_error` get every field
   at its default, and the admin PATCH fails. Keep a changed field able to
   read its old stored values. Some defaults turn a feature on. A reader that
   gates a costly or unsafe path must load with `raise_on_error=True` and fall
   back to off on error, as
   `configs/llm_configs.py:get_image_extraction_and_analysis_enabled` does.
   The default for image extraction is on. A failed read in a test without a
   database would otherwise start image extraction and its storage writes.
11. `settings-field-removal-breaks-clients` **Do not remove a `Settings` field
    that external clients still send or read.** Older Terraform provider
    releases send `image_analysis_max_size_mb` and read
    `opensearch_indexing_enabled`. The model keeps both, unused, so that those
    clients keep working. Remove such a field only after a provider release
    without it.
12. `search-model-one-default` **Search reads only SEARCH_SELECTION.**
    `web/src/views/admin/ChatTaskModelSettings.tsx:SearchSelectionModelSetting`
    sets or clears the SEARCH_SELECTION default, a chat or decision model
    (`ROLE_REQUIREMENTS` in `db/llm.py`); search reads no other role
    ([[internal-search]]).

---

## Decisions

- **Dreaming tidies memory without approval.** Once a day
  `background/celery/tasks/memory_dreaming/tasks.py:check_for_memory_dreaming` queues a
  `dream_user_memory` for each user who chatted in the last 25 hours with the
  memory tool on, while the admin's `memory_enabled` setting is on. Dreaming
  has no switch of its own: without it, memory shrinks only when a chat's
  memory tool removes entries, with the user's approval. Both tasks check
  the setting with `load_memory_enabled`, which fails closed; the dream also
  checks the user's memory tool again. Beat runs
  the checker hourly and a cache key (`_LAST_RUN_KEY`, 23 hours) lets one run
  a day queue dreams: cloud multiplies each beat interval, so a daily entry
  would dream only every few days and miss the chats between. Onyx Lite has
  no Celery, so `background/periodic_poller.py` starts
  `run_memory_dreaming_inline` hourly on its own thread, off the recovery
  loop. It claims the same key, so Lite with the optional Celery
  profile still dreams once a day. One model call reads the day's
  chats next to the memory files
  (`secondary_llm_flows/memory_dreaming.py:dream_user_memory`) over the 25
  hours before the time the day's users were picked, so a dream that waits
  in the queue reads the same chats. The prompt holds MEMORY.md, the newest
  topic files up to 40,000 characters (the rest by path only), and the
  newest chats that fit 60,000 characters and the model's input tokens; a
  model too small for any chat is not called. It returns
  memory tool commands (`append`, and `str_replace` with an empty `new_str`
  to remove) on whole bullet lines. A merge is one `str_replace` whose
  `old_str` lists entries anywhere in the file; it applies all or nothing,
  and the merged entry keeps every entry's sources. Commands apply in one
  locked edit through
  `apply_memory_command`, so every write check applies. Each entry it reads
  ends with `⟨added YYYY-MM-DD⟩` from its line sources; the note is stripped
  from the commands. It drops repeats of an exact bullet line, which
  `str_replace` cannot remove, before and after its commands, within each
  list (a heading or a label line starts a new one). It skips each
  command on a file whose text hash changed after it read the files, and
  adds at most 3 entries to MEMORY.md, counted by entry. A selection that fails releases the
  day's key, so the next hourly check retries. As in
  Devin, it catches facts the chat missed, rewrites entries that time or a
  newer chat made wrong, merges duplicates and removes stale or transient
  entries, so memory does not only grow. It skips the chat's removal approval
  ([[#memory-removals-need-approval]]); the user sees the result in Settings.
  The call runs inside a trace with the user's id in
  `CURRENT_USER_ID_CONTEXTVAR`: without both, `user_usage` records nothing.
  The task skips a user over a rate, spend or provider limit.
  The model is the admin's MEMORY_DREAMING designation, else the chat model.
  The admin row recommends a small model: a frontier model costs 40 to 80
  times more per dream (real dreams: median 2,993 input tokens).
- **No memory history or undo**, as in Devin and the other memory products
  (decided 2026-12-07).
- **The latest-version check compares a hash of the text, not a stored
  revision**, as Claude Managed Agents' `content_sha256` precondition does. A
  file changed and changed back passes, which is safe because the model's
  view is accurate again ([[#memory-edit-by-text]]).
- **Memories are written without a confirmation**, as in Devin. The step
  shows no diff (users need not know how memory is stored); its button opens
  the memory window. The `MEMORY.md` limit keeps the prompt section small; detail
  goes in topic files that load only when read.
- **Users change memory only by chatting**, as in Devin. Settings shows the
  files read-only.
- **The organization profile follows the IdP.** Users cannot edit it. A change
  in the IdP applies at the next login capture.
- **Workspace settings are one key-value record, not a table.** A new option
  needs no migration. The cost is that the whole record is read and written
  together, which is why [[#settings-write-under-lock]] and
  [[#settings-record-validates-whole]] exist.

---

## Known issues

- **`anonymous_user_enabled` can turn itself off.** `load_settings` reads it
  from a cache key with a 30-day TTL, not from the stored record. Only
  `store_settings` refreshes the key. When it expires, the read writes `0` and
  anonymous access is off until the next settings save.
- **The page cannot set the default assistant's task prompt.** The
  default-assistant API takes only the system prompt and tool ids. The trailing
  reminder is a persona field ([[agents-personas]]).
- **Incognito availability is not on this page.** It is a security setting
  (`chat/incognito.py:incognito_allowed_for_user`), which surprises people who
  look for it here. Incognito is also unavailable, whatever the setting, when
  the cache backend is not Redis
  (`chat/incognito_context.py:incognito_context_available`), and anonymous users
  can never start it ([[chat-persistence]]).

---

## Dependencies

- [[context-assembly]]: section order and wording.
- [[agents-personas]]: the default assistant's prompt and tools.
- [[editions-and-gating]]: tier checks on paid `Settings` fields.
- [[auth-and-identity]]: user routes and the IdP profile.
- [[tools-framework]]: memory tool construction.

---

## Recipes

- `new-user-setting` **A user setting that reaches the prompt.** Copy `personal_role`: list its
  path with `git grep -n personal_role backend/onyx`. A profile field is a
  `User` column; a setting the user picks is a `UserPreferences` column, with
  its key in `db/user_preferences.py:UserPreferenceValues`. Expose it in
  `server/manage/users.py`,
  carry it in `UserMemoryContext`, and place it in
  `build_user_information_prompt` ([[#prompt-section-explicit-position]]).
- `new-workspace-option` **A workspace option.** Copy `auto_detect_search_filters`: list its readers
  and writers with `git grep -n auto_detect_search_filters`. Add the field to
  `server/settings/models.py:Settings` with a default, and read it with
  `load_settings()` at the point of use. Add the same field to
  `web/src/lib/settings/types.ts:Settings`, the web copy of the model. Every
  user can read it ([[#settings-fields-public]]). For an admin-only value,
  clear it for non-admins in
  `backend/onyx/server/settings/api.py:fetch_settings`, or keep it out of `Settings` in a store behind an
  admin route, such as `server/security/store.py:get_security_settings`
  ([[auth-and-identity]]).
- `setup-memories` **Set up memories for a test.** Turn on the memory tool for the user, then
  ask the assistant to remember something, or write files with
  `db/memory.py:write_memory_file`. Check the `memory` table for the result.

---

## Verification

- Unit tests: the prompt tests in `backend/tests/unit/onyx/chat/`, the memory
  tool tests in `backend/tests/unit/tools/`, and the settings tests in
  `backend/tests/unit/onyx/server/settings/` and `backend/tests/unit/onyx/server/`.
- External dependency tests: the memory tool tests in
  `backend/tests/external_dependency_unit/tools/`, and
  `backend/tests/external_dependency_unit/chat/test_chat_user_preferences.py`
  for how a chat turn reads the saved preferences.
- Integration tests: `backend/tests/integration/tests/personalization/` and
  `backend/tests/integration/tests/users/test_user_preferences.py` (defaults
  without a row, then every settings route), and
  `backend/tests/integration/tests/users/test_appearance_cookie.py` (the
  appearance cookie).
- Playwright: `web/tests/e2e/settings/font_preferences.spec.ts` (a font
  applies at once and renders from the server after a reload; the response
  font applies to answers in a chat) and
  `web/tests/e2e/settings/accessibility_preferences.spec.ts` (server-rendered
  reduced motion, a stay-on-screen toast, every row of a long chat mounted).
- No integration test covers `auto_detect_search_filters`.
- By hand: set a name and a preference, then ask "what do you know about me".
  Turn off reference memories and confirm that the next answer ignores them.
  Repeat a memory request in an incognito chat and confirm that nothing is
  saved.
