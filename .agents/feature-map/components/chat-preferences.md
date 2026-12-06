# Chat Preferences

> Per-user preferences that reach the prompt (profile, language, memories) and
> prompt shortcuts, plus the workspace `Settings` store that the admin Chat
> Preferences page and other admin pages edit.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE. Search Mode and the LLM gateway switch need Business, and
chat retention needs Enterprise. The settings API enforces these tiers.

---

## User experience

- **A user** sets a full name, a preferred name (the name Onyx calls the
  user) and a work role in Settings > Account, and free-text instructions ("I
  prefer short answers") in Settings > Chat Preferences. The next message in any chat,
  including the open one, uses them. Onboarding also sets the preferred name.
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
  a chat when it decides to, and the answer shows a diff of the change. A call
  that removes entries (a file delete, or an edit that leaves fewer entries)
  waits for the user's approval ([[#memory-removals-need-approval]]).
  Settings > Chat Preferences shows the files read-only, and a History of
  every change with an Undo. To change memory, the
  user asks the assistant; "Edit Memory" opens a new chat with a prefilled
  message.
- **A user** asks about an earlier chat. Every signed-in user's turn has the
  `search_chats` tool
  (`backend/onyx/tools/tool_implementations/memory/search_chats_tool.py`), which
  returns ranked, dated excerpts of the user's other chats. The user's own
  "Search Past Chats" switch (`user_preferences.search_past_chats`) turns it
  off; there is no admin control, and the memory switches do not affect it. It
  shows as a memory step.
- **A user** can turn off "reference memories". Saved memories then stay out
  of the prompt, but the memory tool can still write them. To stop new
  memories, the user turns off the memory tool.
- **A user** saves prompt shortcuts in Settings > Chat Preferences and inserts them into
  the message box. They can hide a shared shortcut for themselves.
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
  request. The Search Decision Model row lists decision models first, then
  language models. A decision model makes internal search rank and expand
  with it; a language model keeps LLM selection with that model; Chat Default
  uses the chat's own model. A model that is both is listed in each section,
  and each copy picks its own path.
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
- input prompts (shortcuts);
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
- [[llm-providers]]: how the chat naming, search selection and decision models
  resolve,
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
characters, other files 20,000, 50 files).

```
tool_constructor.py: enable_memory_tool (ChatTurnSetup) -> MemoryTool in every turn
MemoryTool._run                              tools/tool_implementations/memory/memory_tool.py
  write in incognito?   -> error result to the model, nothing saved
  run_memory_command    -> view | create | str_replace | append | delete
    bad path, missing match, over a limit -> MemoryToolError, nothing saved
  MemoryResult details  -> live packet (MemoryToolDelta: command, path, removed, added)
```
Replay rebuilds the step from the saved call arguments
(`server/query_and_chat/session_loading.py:_saved_memory_delta`), so it needs
no stored diff.

**Two memory switches.** `use_memories` is a read switch.
`chat/process_message.py:prepare_chat_turn` passes the full context to the
run, so the memory tool can still change memories, and uses
`without_memories()` only for the token reservation.
`chat/execution.py:create_chat_agent` passes `ChatTurnSetup.use_memories` as
`inject_memories_in_prompt`; `chat/prompt_utils.py:build_chat_prompt` and
`tools/tool_implementations/search/search_tool.py:SearchTool._run` strip
memories when it is false, and the memory tool refuses `view`.
`enable_memory_tool` is the write switch.

**Input prompts.** A user creates only private prompts (`POST /input_prompt`
sets `is_public=False`). No route creates a public prompt. The admin route can
only delete one. `POST /input_prompt/{id}/hide` adds an `InputPrompt__User` row
with `disabled=True`, and `fetch_input_prompts_by_user` excludes it for that
user. A shortcut is message text. It never enters the prompt by itself.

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
   and in the turn code (`inject_memories_in_prompt`).
2. `memory-tool-ignores-tool-choice` **The memory tool ignores per-message tool
   choices.** A user who turns off every tool for one message still has the
   memory tool while `enable_memory_tool` is on
   (`tools/tool_constructor.py:construct_tools`, [[tools-framework]]).
3. `memory-edit-by-text` **Memory edits match text, and need the latest
   version.** `str_replace` needs `old_str` exactly once in the file's current
   text. The memory tool refuses a write to a file whose `memory.revision`
   changed after its model saw it (MEMORY.md in the prompt, a view, or its own
   write) and returns the latest text, so one retry succeeds. With reading off
   it allows only appends. Each agent keeps what its model saw in
   `chat/agent.py:ChatFeature.memory_seen`, passed in `ToolContext`; the tool
   object is shared by child and restored agents, so it must hold none.
4. `no-memory-write-in-incognito` **Never write a memory in incognito.** The
   check in `tools/tool_implementations/memory/memory_tool.py:MemoryTool._run`
   must run before `run_memory_command` writes. It reads the
   record mode from a context variable that `chat/execution.py:start_chat_turn`
   sets, so it works only in threads that copy the turn's context. A new memory
   writer needs the same check and the explicit error result, so the model
   does not claim it saved something.
5. `memory-read-only-outside-chat` **Every memory write goes through
   `db/memory.py:edit_memory`.** It holds the user's lock and records one
   `file_revision`. The memory tool, dreams and undo are the only writers;
   `PATCH /user/personalization` takes no memories. A new writer must apply
   changes with `tools/tool_implementations/memory/memory_tool.py:apply_memory_command`, so limits and path
   rules hold.
6. `memory-removals-need-approval` **Removing memory waits for the user.**
   `MemoryTool.approval_details` gates a call that `removes_entries` (a delete,
   or a `str_replace` whose new text has fewer non-empty lines). The turn's
   approval mode picks `removals` in `tools/tool_constructor.py`: interactive
   asks, an eval run allows, and a run with nobody to ask (bots, anonymous)
   refuses the call. Adds and one-for-one updates never ask. Nightly dreams
   remove without asking; the user undoes the change from the history instead. A client that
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
12. `search-model-one-default` **The Search Decision Model row keeps at most
    one of DECISION and SEARCH_SELECTION set, but only on the client.**
    `web/src/views/admin/ChatTaskModelSettings.tsx:SearchDecisionModelSetting`
    sets one default and then clears the other, in two API calls. A model
    that is both a chat and a decision model has a row in each section, so
    the row picked decides the default. The
    Decision Models page and the API set DECISION without clearing
    SEARCH_SELECTION, so both can be set. Search then takes the decision path,
    and SEARCH_SELECTION serves only its LLM fallback
    ([[internal-search#decision-falls-back-to-llm]]). The row shows the DECISION
    value when both are set.

---

## Decisions

- **Dreaming tidies memory without approval, and the user can undo it.** Each night
  `background/celery/tasks/memory_dreaming/tasks.py:check_for_memory_dreaming` queues a
  `dream_user_memory` for each user who chatted in the last 25 hours with the
  memory tool on, while the admin's `memory_dreaming_enabled` setting is on.
  Both tasks check the setting, and stop when it cannot be read, since its
  default is on; the dream also checks the user's memory tool again. Beat runs
  the checker hourly and a cache key (`_LAST_RUN_KEY`, 23 hours) lets one run
  a day queue dreams: cloud multiplies each beat interval, so a daily entry
  would dream only every few days and miss the chats between. Onyx Lite has
  no Celery, so `background/periodic_poller.py` starts
  `run_memory_dreaming_inline` once a day on its own thread, off the
  recovery loop. One model call reads the day's
  chats next to the memory files
  (`secondary_llm_flows/memory_dreaming.py:dream_user_memory`) and returns
  `add`, `update`, `merge` and `remove` operations on whole bullet lines,
  applied in one locked edit through `apply_memory_command`, so every write
  check applies and the dream is one revision. It first drops repeats of an
  exact bullet line, which `str_replace` cannot remove. It skips each operation on a
  file whose revision changed after it read the files. As in
  Devin, it catches facts the chat missed, rewrites entries that time or a
  newer chat made wrong, merges duplicates and removes stale or transient
  entries, so memory does not only grow. It skips the chat's removal approval
  ([[#memory-removals-need-approval]]); the user undoes it from the history
  instead (next decision).
  The call runs inside a trace with the user's id in
  `CURRENT_USER_ID_CONTEXTVAR`: without both, `user_usage` records nothing.
  The task skips a user over a rate, spend or provider limit.
  The model is the admin's MEMORY_DREAMING designation, else the chat model.
  The admin row recommends a small model: a frontier model costs 40 to 80
  times more per dream (real dreams: median 2,993 input tokens).
- **Memory history is a shared Postgres layer, not git.** `db/file_revision.py`
  keeps each change's file text before and after (the latest
  `MAX_KEPT_REVISIONS`), the per-owner write lock, and line-based undo
  (`revert_lines`, which keeps later changes and refuses when a later change
  replaced the lines it would revert). Memory is its first user; the
  Projects library can use it. `memory.revision` comes from one sequence, so a
  re-created file never repeats a revision ([[#memory-edit-by-text]]).
- **Memories are written without a confirmation**, as in Devin. The answer
  shows the diff. The `MEMORY.md` limit keeps the prompt section small; detail
  goes in topic files that load only when read.
- **Users change memory only by chatting**, as in Devin. Settings shows the
  files read-only.
- **No public prompt creation.** Publishing to everyone needs its own
  authorization decision. `insert_input_prompt(is_public=True)` exists, but no
  route calls it that way.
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
- No integration test covers input prompt behaviour or
  `auto_detect_search_filters`.
- By hand: set a name and a preference, then ask "what do you know about me".
  Turn off reference memories and confirm that the next answer ignores them.
  Repeat a memory request in an incognito chat and confirm that nothing is
  saved.
