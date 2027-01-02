# Agents (Persona)

> Agents (`Persona` in the database and most Python code): the configurable row of instructions, tools, knowledge and model that a user talks to. This component owns the row, who can see and change it, sharing, which agents are on for each user, pins and the default assistant.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE for the row, user shares, the install setting, pins and the
default assistant. EE adds group shares and group settings, group ownership
and per-agent usage stats.

---

## User experience

- **A user with `ADD_AGENTS`** builds an agent: a name, instructions, an
  optional task prompt that repeats every turn, a model, knowledge (document
  sets, single documents, connector folders, or the user's own files), tools,
  starter messages and an icon. CE grants `ADD_AGENTS` to every user. EE grants
  it through groups.
- **Integrations in the editor.** The Tools tab of an agent's page links integrations by id,
  not single MCP or OpenAPI tools. `web/src/sections/agents/AgentIntegrationsSection.tsx`
  offers the integrations of `GET /integrations/agent-catalog` and saves
  `integrations: [{integration_id, action_settings}]`, where
  `action_settings` is `{default, actions: {action id: value},
  argument_overrides: {action id: {...}}}`. The backend stores `default` as
  the link's `default_policy` and each action as a
  `persona__integration_action` row; a save refuses an action id that is not
  an action of that integration. Each integration is a folding card (logo
  and name header, folded for an integration the agent had when the editor
  opened) around the shared `IntegrationActionsTable`. For each action the
  owner presses Allow, Ask or Blocked in the shared `PolicyToggle`, or picks
  Use the agent default (no entry) or Use the integration setting
  (`inherit`) in the row's "…" menu. A "Default for New Actions" row (a
  `PolicyToggle` with Clear for `inherit`) covers the actions with no entry.
  Allow is disabled when the admin value is locked
  (`web/src/lib/agents/integrations.ts:lockReason`), except a value that is
  already stored. The ask hints and the admin link show once per card. Auto is not an agent setting: it is the approval
  mode of a chat ([[mcp-and-custom-tools]] Policy order). Each action shows the value that applies
  (`effectiveSetting`, the backend policy order without the user's grant).
  An agent gives no access: the agent's page lists the integrations the viewer
  cannot use under "Not Available to You". Save
  sends each action id as loaded, so a stored
  `{"default": "blocked", "actions": {"<id>": "inherit"}}` stays as it is, and
  `tool_ids` holds only built-in tools.
- **Let Onyx call this agent** (Settings tab, `allow_delegation`) lets
  Onyx start the agent as a subagent ([[agent-runtime]]). It needs a
  description, which Onyx reads to pick the agent. A save that turns it on
  without one fails; a save that clears the description and does not send
  the setting (Terraform) turns it off
  (`backend/onyx/db/persona.py:upsert_persona`).
- **Tool argument overrides** (Settings tab,
  `web/src/sections/agents/ToolArgumentOverridesSection.tsx`) store
  `action_settings.argument_overrides: {action id: {argument: template}}`.
  A template is text with `{{header.Name}}` placeholders
  (`backend/onyx/tools/argument_overrides.py`); any other placeholder fails
  the save with 422. At chat time `_integration_tools`
  (`backend/onyx/integrations/chat_tools.py`) resolves the templates onto each
  tool's `Tool.argument_overrides`. `Tool.model_tool_definition`
  (`backend/onyx/tools/interface.py`) removes the arguments from the schema
  and names them in the description as preset by the agent, never with their
  values. `Tool.prepare_arguments` replaces the model's values before the
  approval card and again after PreToolUse hooks, so a hook cannot change
  them. A missing header fails the call. Plugin `preset` hooks
  (`skills/plugin_hooks.py`) add templates the same way:
  `tools/plugin_hooks.py:preset_argument_overrides` merges them with the
  agent's into `Tool.argument_overrides`, and two owners of one argument
  become `ResolvedArgumentOverrides.conflicts`, which fails each call.
  `skills/hook_runtime.py:tool_presets` picks the presets of an integration
  action, for chat and the proxy gate: `mcp__integration_<id>__` always
  names that integration; a server name of the preset's own plugin names
  only that plugin's server (`skills/models.py:PluginServers.by_version`); another plugin's
  name works only when the matcher has one (server, action) reading: a
  matcher can split at more than one `__`. Otherwise the preset is
  ambiguous (`ResolvedArgumentOverrides.ambiguous_presets` fails each call,
  and the gate denies the action). `chat_session.tool_argument_headers` keeps the values of the headers
  that the overrides, the overrides of the agents that Onyx can call, and the
  user's preset hooks read (`backend/onyx/chat/argument_headers.py`), so turns the server starts, such
  as a turn after an approval, reuse them. A chat whose incognito mode keeps
  no content saves none. A queued message keeps the header values of its own
  request in `chat_input.argument_headers` (`backend/onyx/db/chat_inputs.py`)
  and runs with only those (`complete=True`), which replace the saved ones. The
  sandbox proxy gate denies an overridden or preset action
  (`backend/onyx/sandbox_proxy/addons/gate.py:resolve_gate_policies`,
  `skills/hook_runtime.py:preset_action_keys`), because
  it cannot replace the arguments of a sandbox request. Tool options and
  scheduled-task links keep the agent's overrides
  (`backend/onyx/integrations/policy.py`).
- **In chat**, picking an agent applies its instructions, scopes search to its
  knowledge, and offers only its tools. An edit applies to the next turn of
  every session that uses the agent. Old messages do not change.
- **Sharing.** The owner shares with users as editor or viewer, or publishes
  the agent to the whole organization. EE group shares need more than
  ownership: to add or remove a group, a user must manage that group
  ([[#group-share-needs-manage-agents]]). A new sharee gets a notification
  once. A sharee can leave the share list. The owner can transfer ownership;
  the previous owner stays on as an editor.
- **Users find agents in Customize → Agents** (`/app/customize/agents`); old
  `/app/agents` URLs redirect. The other Customize pages sit in the signed-in
  `(personal)` route group; a guest's Customize shows only Agents, and so
  does a user whose `userResolution` is still `"loading"`
  (`lib/customize/hooks.ts:useAgentsOnlyCustomize`, read by the Customize
  tabs, the home link and the rail link, which skips a saved signed-in page),
  so a guest never follows a link into the signed-in guard.
  Agents is a fourth Customize catalog tab
  (`web/src/sections/customize/CustomizeAgentsPage.tsx` on `CustomizeCatalog`),
  placed by `lib/customize/placement.ts:placeItem` like the other tabs, from
  `GET /persona/states`: an agent is added and disabled as a plugin is
  ([[#install-setting-not-access]]). Your agents holds the agents that are on
  for the user and the user's own (an own one that is off reads Off and has a
  "+" that adds it); From your organization holds the other agents with an
  owner or an owner group; From Onyx those with neither. "+" adds an agent;
  Disable in "…" turns it off, and a Required agent shows Disable locked. An
  agent's page (`web/src/sections/customize/CustomizeAgentPage.tsx`, a
  `CustomizePanel`, one page for both panels) reads as a skill's page: the
  avatar, the name (renamed in place, `onTitleSave`), "by <owner>", then the
  gear, trash, Share, Enable or Disable, Chat and "…" (Pin; the admin page
  has no Pin, no Enable and no Disable, and a Required agent has a Required
  badge in place of Enable or Disable). Chat shows for everyone who can use
  the agent (`tryInChat.shown` in `CustomizePanel`). An editor clicks the avatar to pick
  a new one (`web/src/sections/agents/AgentAvatarPicker.tsx`), which saves at
  once through `PATCH /persona/{id}/fields` (`uploaded_image_id`, `icon_name`;
  `web/src/lib/agents/svc.ts:patchAgent`), then reloads every agent list.
  The saves run one at a time, and a pick that a newer pick replaced saves
  nothing, so an upload that ends late cannot undo the newer avatar.
- **One edit mode.** Overview, Instructions, Knowledge, Tools and Settings
  each show facts (`web/src/sections/agents/AgentTabViews.tsx`). The Overview
  has no Source fact, as the header names the owner. The tabs show only
  what is set: no row reads None or Off, and a tab with nothing set says so
  in one line (`TabFacts`). The
  header's gear opens edit mode on the shown tab (`?tab=<tab>&edit=1`, also
  on Activity, which stays read-only): one Formik for the whole page
  (`sections/agents/editor/AgentEditor.tsx`), every tab's fields
  (`sections/agents/editor/AgentFields.tsx`) kept mounted, so a tab change
  keeps values, errors, uploads and warnings and asks nothing. The header then
  has only Cancel and Save, and marks each tab with changes
  (`web/src/sections/agents/editor/agentForm.ts:changedTabs`). Save validates every tab and shows the first
  tab with an error (`firstError`), then sends one
  `PATCH /persona/{id}/fields` (`PersonaPatchRequest`; only the model, the
  cutoff, the starters and the avatar take null,
  `backend/onyx/server/features/persona/models.py:_CLEARABLE_PATCH_FIELDS`) with the changed fields of all tabs (`agentPatch`),
  against the values when edit mode opened. The route fills every unsent
  field from the stored agent and runs the whole-agent save in one
  transaction, so a failed part saves nothing; the draft stays open.
  `useUnsavedChangesGuard` asks on Cancel with changes and before a leave,
  also browser Back and Forward (`guardHistoryMoves` in `@opal/navigation`,
  whose listener `web/src/instrumentation-client.ts` adds before hydration,
  so before the router's). Built-in tools and integration links go as changes
  (`add_tool_ids`, `remove_tool_ids`, `set_integrations`,
  `remove_integration_ids`) that the route applies to the stored values
  under the save lock, so a save does not undo another editor's change.
  The name and the avatar save at once from the header, also in edit mode. A
  save keeps stored built-in tools that no switch shows, and the server checks
  only the tools a save adds (`upsert_persona`). A whole-agent
  `PATCH /persona/{id}` from the page would clear fields the viewer cannot read,
  such as a model they cannot use, so the page never sends one.
- **Create.** `/new` of both panels is a short page
  (`web/src/sections/agents/CreateAgentPage.tsx`: name, description,
  instructions, with a local draft; a saved draft with more fields keeps them
  through `web/src/sections/agents/editor/agentForm.ts:createRequest`)
  that opens the agent's page. An id that is not a number shows not found. The
  old `/app/agents/edit/<id>` URL opens edit mode on Overview
  (`next.config.js`).
- **Activity tab.** The agent page shows an Activity tab
  (`web/src/sections/agents/AgentStats.tsx`: daily messages and unique users
  from `GET /analytics/assistant/{id}/stats`) only on the Enterprise tier
  (`useTierAtLeast(Tier.ENTERPRISE)`) and with the agent's `view_stats`
  permission. `?tab=activity` keeps the tab
  (`lib/customize/paths.ts:agentPageTabHref`). The old `/ee/agents/stats/<id>`
  URL redirects to the tab in Customize.
- **Pins.** Each user pins agents in their own order. Pins are separate from
  the on state: a new pin adds the agent, and Disable removes the pin. A new
  account has no pins. Only the user pins an agent: a chat or an `@` send
  does not. Mobile is the one exception, on purpose: picking an agent turns
  it on and pins it (`mobile/src/api/chat/agents.ts:ensurePinned`), because
  mobile has no Pin control. Pins drive the Chat sidebar's Pinned Agents
  ([[chat-frontend]]), the mobile agent sidebar, and `useSessionAgent` when
  the default assistant is off. `@` in the composer lists the agents the user
  can add, on or off ([[chat-frontend]]); an admin's other private agents
  stay in Admin → Agents.
- **Admin → Agents** (`web/src/views/AdminAgentsPage.tsx`,
  `web/src/sections/agents/AdminAgentsTable.tsx`) uses the shared
  `AdminTable` like Admin → Skills and Plugins: search, owner, group and
  access filters, drag reorder, and multi-select with bulk Availability,
  Edit sharing and Delete through `POST /admin/agents/bulk` (each failure is reported, the rest
  apply). The route admits scoped agent managers like the page, checks each
  agent, and needs global `MANAGE_AGENTS` only to set availability; the
  toolbar shows Availability only to such a holder
  (`web/src/sections/agents/useAgentBulkActions.tsx:useAgentBulkActions`). The
  table leaves out the default Assistant, which has its own admin page. Add
  shows for a global or a scoped `ADD_AGENTS` holder, as the server
  lets both create. A
  drag in a filtered or searched view renumbers the whole list
  (`web/src/views/AdminAgentsPage.tsx:buildDisplayPriorityMap`), since agents
  that do not show can have old or null priorities. Rows do not drag while a
  bulk action runs. The selection core is `web/src/hooks/useBulkSelection.ts` and the
  toolbar is `web/src/sections/customize/useBulkActions.tsx`, shared with
  skills and plugins: Availability is its `leadingItems` slot, where skills
  and plugins put Installation. The bulk dialog
  (`web/src/sections/modals/agents/BulkAgentSharingModal.tsx`) uses the
  shared share layout of [[skills]]. `/admin/agents/<id>` renders the Customize agent page in
  admin mode, with its tabs edited in place, and `/admin/agents/new` renders
  the create page in the admin panel; no admin control links to
  `/app/customize`. A global `MANAGE_AGENTS` holder can edit every agent: the
  persona endpoints stamp `edit` and `PATCH /persona/{id}` and
  `PATCH /persona/{id}/fields` skip the user filter for them.
- **No unlisting.** Sharing and availability replaced `is_listed`
  (migration `6f859e35489c` made each unlisted agent private, deleted its
  shares and marked its files for a search permission sync). The persona responses keep `is_listed`, always true and
  deprecated, for the released CLI and Terraform provider. Only the CLI
  reads it, to leave out an agent that an older server unlisted
  (`cli/internal/api/client.go:ListAgents`; only an explicit `false`).
  `PATCH /admin/persona/{id}/listed` stays, deprecated, for Terraform
  provider 0.3.0 and 0.4.0, which write `is_public = true` and then call it
  for `is_listed = false`: `false` makes the agent private and deletes its
  shares, as the migration did (`update_persona_shared`), and `true` changes
  nothing. The web app does not call it. See TECH-DEBT.md.
- **Shared note.** The list responses carry `is_shared` (a user or group
  share, or an owner group) for the owner and editors only, null for others,
  so Customize notes an own agent as shared when it is public or shared.
  The web `MinimalAgent` takes `installation_policy` and `is_shared` from the
  generated `MinimalPersonaSnapshot` type ([[onyx-api]]), not from a typed
  copy (`web/src/lib/agents/types.ts:MinimalAgent`), so a change to
  `backend/onyx/server/features/persona/models.py:MinimalPersonaSnapshot`
  reaches the web types when the OpenAPI types are generated again.
- **Admins** reorder, delete and restore agents, and set the install
  setting in the agent's Share dialog
  (`web/src/lib/agents/components/ShareAgentModal.tsx`): Required, On by
  default or Available for a public agent, and a setting for each shared
  group. Mobile lists Required and On by default agents as Recommended. The
  Enterprise tier shows daily messages and unique users for each agent on its
  Activity tab.
- **The default "Assistant"** is the agent for every chat that names no agent.
  An admin edits only its system prompt and tools, at Admin > Chat
  Preferences. Nobody can delete it.

When it fails:
- Attaching knowledge the editor cannot read, or an MCP server the editor
  cannot use, returns a 400 that names the problem.
- A name that the creator already uses returns a 400 that asks for a rename.
- An editor who is not the owner can save the form, but a change to public
  status is dropped without an error ([[#editor-fields-dropped]]). The
  install setting changes only through its admin route.
- `NOT_AVAILABLE` for an agent returns a 400 that says to make the agent
  private. Disable of a Required agent returns a 400; Add or Disable of an
  agent the user cannot turn on returns a 404.
- Deleting another user's agent returns 403. The default assistant: 400.
- With user knowledge turned off, attaching files fails. With
  `DISABLE_VECTOR_DB` set, attaching document sets, documents or folders fails.

---

## Scope

This component owns the agent row and its join rows, the read and edit access
filters, sharing and ownership, the install setting and each user's Add or Disable
choice, pins, labels, display order, the default-assistant row, and the connector-folder picker that
the agent editor uses.

Neighbours own the rest:
- [[context-assembly]]: how `system_prompt`, `task_prompt`,
  `replace_base_system_prompt` and `datetime_aware` reach the model.
- [[tools-framework]]: how `persona.tools` becomes live tools, and the memory
  tool that skips the agent's tool list.
- [[plugins]]: which tools the default assistant offers, per-user tool
  preferences, and the install-setting helpers that agents reuse. [[mcp-and-custom-tools]] owns MCP and OpenAPI tool rows.
- [[internal-search]]: how the knowledge scope filters retrieval, including the
  `search_start_date` floor.
- [[access-control]]: document ACLs, which still apply to every viewer.
- [[projects]]: how agent and project files and instructions combine.
- [[chat-preferences]]: the workspace setting that turns off the default
  assistant, and the Admin > Chat Preferences page that edits it. The pin
  route sits with the user routes ([[auth-and-identity]]) and calls
  `set_pinned_personas`.
- [[file-store-and-user-files]]: the chunk ACL sync for agent files, and the
  `/chat/file` read check.

---

## Architecture

```
POST/PATCH /persona               server/features/persona/api.py
  -> create_update_persona        db/persona.py   scoped-manager gate, policy gate
       -> upsert_persona          attach guards, field writes
       -> update_persona_access   CE or EE (fetch_versioned_implementation)
            -> mark_persona_user_files_for_sync
chat turn (prepare_chat_turn)     chat/process_message.py: loads the persona
  -> agent prompt plus project instructions, resolved in prepare_chat_turn
  -> capture_persona_tool_configuration   db/tools.py: detached PersonaSearchInfo
  -> create_chat_agent            chat/execution.py
       -> construct_tools         [[tools-framework]]
```

**Two names.** The database, most Python and the `/persona` routes say
Persona. The product, the paginated listings and the reorder route say Agent
(`server/features/persona/constants.py`). Search the backend for "persona",
not "agent".

**Two read filters.** Listings and edit checks use
`backend/onyx/db/persona.py:_add_user_filters`. Global `MANAGE_AGENTS` skips
it, and so does `READ_AGENTS` for reads. Anonymous users see public
agents. The edit mode (`get_editable=True`) admits owners, owner-group members,
EDITOR shares, org-wide EDITOR publishing, and scoped managers inside their
groups. The read mode admits a share at any level, public agents and
owners. `get_persona_by_id` has its own rules and always admits built-in
agents. `get_personas_by_ids` applies no access filter.

**Sharing changes reach the index.** A user file attached to an agent carries
the agent's audience in its index ACL. Each write that changes the audience
(share, publish, transfer, leave, delete, restore, file attach) sets
`UserFile.needs_persona_sync`, with one gap (see Known issues). A background task then rewrites the chunk
metadata ([[file-store-and-user-files]]). The agent routes send the check that
finds these files, so an agent does not wait for the beat to find its own files.

**Which agents are on.** `backend/onyx/db/persona_access.py` applies the
plugin rule to agents with the helpers of `backend/onyx/db/plugin_access.py`.
`Persona.installation_policy` is the organization setting of a public agent;
a private agent's is Not available. Each `persona__user_group` row can carry
its own setting (null: the organization one). Each non-default group of the
user gives its setting, the most open wins, and owners and shares get at
least Available. `user_persona_preference` holds each user's choice.
`db/persona_access.py:get_active_persona_ids_for_user` is the one function that
answers "which agents are on for this user". Call it; do not repeat the rule.
`GET /persona/states`, `PUT /persona/{id}/preference` and
`PATCH /admin/persona/{id}/installation-policy` are its routes.

**Pins.** `db/pinned_personas.py:set_pinned_personas` replaces the whole pin
set and drops, without an error, the default assistant and ids the user cannot
read. It adds each new pin
(`db/persona_access.py:write_persona_preferences__no_commit`).
`db/persona_access.py:set_persona_preference__no_commit` removes the pin on
Disable.

---

## Contracts and traps

1. `update-replaces-whole-agent` **The update route replaces the whole
   agent.** `backend/onyx/db/persona.py:upsert_persona` overwrites the description, model, starter
   messages, icon, `search_start_date` and `replace_base_system_prompt` on
   every update. A caller that sends a partial body clears those fields. Prompt
   fields change only when not null. For labels, tools, files, folders and
   documents, null keeps the list; `[]` clears it.
2. `editor-fields-dropped` **Some fields are dropped, not rejected, for
   editors.** On update, `upsert_persona` ignores `is_public` unless the caller
   can delete the agent (`backend/onyx/db/persona.py:can_delete_persona`: owner, owner group or global
   `MANAGE_AGENTS`). `PersonaUpsertRequest` has no `installation_policy`, so
   the create and update routes never change it; the admin
   `installation-policy` route does. That route checks the token's scope,
   which an upsert field could not. Seeding sets the
   install setting through `ee/onyx/server/seeding.py:PersonaSeed`.
3. `display-priority-reorder-only` **`display_priority` changes only through
   the reorder route.** `upsert_persona` stores it only when the stored value
   is null, and the web form (`web/src/lib/agents/svc.ts`) always sends null.
   Use `PATCH /admin/agents/display-priorities`
   (`backend/onyx/db/persona.py:update_personas_display_priority`).
4. `create-defaults-public` **A new agent is public unless the request says
   otherwise.** The create branch of `upsert_persona` defaults `is_public` to
   true. An API caller that omits the field publishes the agent to the
   organization.
5. `attach-guards-additions-only` **Attach guards check only additions.** For a
   caller without global `MANAGE_AGENTS`, `upsert_persona` checks that each
   added document set and folder is readable by the caller, and that each
   added file is the caller's own. For every signed-in caller, each added
   integration link (also one that an old MCP or custom tool id maps to)
   needs an integration the caller has access to
   (`backend/onyx/db/persona.py:_write_persona_integrations`). Attached items stay when
   the editor loses access. Single documents are filtered for every caller:
   unreadable ids are dropped, and the call fails only when none remain.
6. `sharing-not-document-access` **Sharing an agent does not share its
   documents.** Search still applies the viewer's own ACL ([[access-control]]).
   A viewer of a shared agent can get no results from its document sets.
7. `tool-attached-not-usable` **A tool on the agent is available, not usable.**
   The `db/models.py:Persona__Tool` docstring states this. Disabled and
   unconfigured tools stay attached, and `tools/tool_constructor.py:construct_tools`
   skips them. Never treat the join row as
   proof that a tool runs ([[tools-framework]]). Only built-in tool ids stay
   on `Persona__Tool`; an old custom or MCP id in `tool_ids` adds a
   `persona__integration` link
   (`backend/onyx/db/integration_policy.py:legacy_tool_integration_links`).
   The link gives no access: each user of the agent needs access to the
   integration.
8. `persona-search-info-detached` **`PersonaSearchInfo` must stay a detached
   snapshot.** `db/tools.py:capture_persona_tool_configuration` copies document
   set names, `search_start_date`, document ids and folder ids before the
   search tool runs, so search never lazy-loads ORM data after the session
   closes. Add a new knowledge field there and in
   `context/search/models.py:PersonaSearchInfo` together.
9. `builtins-undeletable` **Built-in agents cannot be deleted or
   transferred.** `backend/onyx/db/persona.py:mark_persona_as_deleted` raises for `builtin_persona`,
   because `get_persona_by_id` admits built-ins for every user and would
   otherwise let anyone delete them. `backend/onyx/db/persona.py:_transfer_persona_ownership` also refuses
   Slack bot agents. Code that assumes agent id 0 exists relies on this.
10. `default-assistant-tool-lock` **Writers of the default assistant's tool
    list lock its row.** `backend/onyx/db/persona.py:lock_default_assistant__no_commit` serializes them,
    and they change `persona__tool` with core SQL, not an ORM collection
    replace, so a parallel delete cannot raise `StaleDataError`. A new writer
    must take the lock before it writes any `tool` row, to keep the lock order.
    [[plugins]] owns which tools the default assistant selects.
11. `edit-clears-provider-cache` **An agent edit must clear the provider
    listing cache.** `server/features/persona/api.py:update_persona` calls
    `server/manage/llm/provider_cache.py:invalidate_provider_listing_cache`, because the cached LLM provider
    listing includes each agent's default model. Any other API writer of
    `default_model_configuration_id` must do the same. Writers outside the API,
    such as seeding and Slack channel agents, stay stale until the entry TTL
    in `server/manage/llm/provider_cache.py` expires.
12. `single-owner` **One owner at most.** The `ck_persona_single_owner` check
    forbids both `user_id` and `owner_group_id`. A transfer sets one and clears
    the other. Both may be null: an ownerless agent that is not built-in is
    vacant, and only a global manager can transfer it. Deactivating or deleting
    a user makes their agents vacant
    (`db/users.py:release_personas_owned_by_user__no_commit`).
13. `group-share-needs-manage-agents` **Changing group shares is a
    `MANAGE_AGENTS` action (EE).**
    `backend/ee/onyx/db/persona.py:_assert_group_share_within_scope` gates it.
    A global `MANAGE_USER_GROUPS` or `MANAGE_AGENTS` holder passes. An owner
    may change share levels but not the set of groups. A scoped manager passes
    only when it manages every group before and after the change, and only
    while the agent is private before and after the change. Any other editor may send the current shares back unchanged.
    `ADD_AGENTS` alone lets a user create an agent, not share it with a group.
    Skills apply a stricter form of this rule with `MANAGE_PLUGINS`
    ([[skills]]).
14. `install-setting-not-access` **The install setting never gives access;
    sharing does.** `db/persona_access.py:load_user_persona_states` admits only
    agents the user can use, so Required on a private agent reaches only its
    owners and shares. Agents stop at Available
    (`db/persona_access.py:check_agent_installation_policy`): a private agent is
    the agent form of Not available. One exception writes a share:
    `db/persona_access.py:set_persona_group_settings__no_commit` shares the
    agent as viewer with a group that gets a setting and has no share. It
    returns True then, and the `installation-policy` route marks the agent's
    files for sync ([[#add-audience-write]]). A user who loses
    access keeps the saved choice, so it applies again when access returns.

---

## Decisions

- **The default assistant comes from migrations.** Alembic migrations create
  the row with id 0, for example
  `alembic/versions/505c488f6662_merge_default_assistants_into_unified.py`.
  `backend/onyx/seeding/` has no persona logic; do not look there.
- **`Persona` has no temperature or chunk-count field.** A persona
  `num_chunks` appears only in old migration literals. Temperature lives on
  `ModelConfiguration`, `User` and `ChatSession`, not on the agent.
- **Soft delete.** Deleting sets `Persona.deleted`. Chat sessions keep a valid
  foreign key, and an admin can restore the agent. A create that uses the name
  of a deleted agent that the creator owns (any owner, for a global manager)
  reuses that row and its id.
- **Pins are rows, not a JSON array.** `User__PinnedPersona` has foreign keys,
  so a deleted agent cannot leave a dangling pin.
- **Agents use the plugin install settings, and pins stay.** Customize treats
  agents, skills and plugins alike, so one rule and one set of labels serve
  all of them. Pins stay as the sidebar order; they are not the on state.
- **`@` always names a subagent, also in a new chat's first message**
  ([[core-chat-loop]] `mentioned-agents`). Each agent that a message names
  answers that message as a subagent, and the session's `persona_id` stays
  the agent that answers. A chat starts with an agent only by an explicit
  choice (a pinned row, Chat on the agent page or card, a starter,
  `/app?agentId=N`), else with Onyx. There is no mid-chat handoff.
- **Delegation is opt-in**, and only Onyx turns outside projects delegate.
  An agent that the user names with `@` runs whatever its delegation
  setting.

---

## Known issues

- **Name lookups can raise on duplicates.** Names are unique only among
  built-in agents. `backend/onyx/db/persona.py:_get_persona_by_name` calls `scalar_one_or_none` with no
  owner filter for global managers. When two users already have agents with
  the same name, an admin who creates that name gets a 500, not the rename
  message. Not reproduced.
- **The duplicate-chat fallback can raise.** `backend/onyx/db/persona.py:get_best_persona_id_for_user`
  calls `one_or_none` on a query that returns every editable agent. When the
  original agent is not readable and the user can edit more than one agent, it
  raises `MultipleResultsFound`. Not reproduced.
- **Publishing through the update route can skip the file ACL sync.**
  `upsert_persona` writes `is_public`, but only `update_persona_access` marks
  files for sync, and it does so only when the request carries `users` or
  `groups`. A `PATCH /persona/{id}` that changes `is_public` and omits both
  leaves agent file chunks with the old audience. The web form always sends
  both lists. Not reproduced.
- **Group sharees cannot open agent files directly.**
  `backend/onyx/db/access.py:user_can_access_persona_attached_file`
  admits public agents, owners and direct user shares, but not group shares or
  owner groups. Search still finds the file chunks through the index ACL.

---

## Dependencies

- [[tools-framework]]: turns `persona.tools` into live tools.
- [[internal-search]]: consumes `PersonaSearchInfo`.
- [[authorization]]: `require_permission` and the scoped-manager gates
  (GATE 1 and GATE 2).
- [[access-control]]: document ACLs for agent document sets and files.
- [[llm-providers]]: resolves `default_model_configuration_id`.
- [[file-store-and-user-files]]: indexes agent files and syncs their ACLs.
- [[notifications]]: the share notification.

---

## Recipes

- `add-agent-field` **Add an agent field.** Copy the path of `search_start_date`, which reaches
  the model, the API and search. List the current fields in
  `PersonaUpsertRequest` (`server/features/persona/models.py`). Add the column
  and migration, the request and snapshot models, both branches of
  `upsert_persona` ([[#update-replaces-whole-agent]]),
  `web/src/lib/agents/types.ts`, and `buildAgentUpsertRequest` in
  `web/src/lib/agents/svc.ts`. If search needs it, follow
  [[#persona-search-info-detached]]. If an editor must not set it, give it an
  admin route like `installation_policy` ([[#editor-fields-dropped]]).
- `add-audience-write` **Add a write that changes an agent's audience.** Copy
  `mark_persona_as_deleted`: change the row, then call
  `mark_persona_user_files_for_sync` (or `_mark_files_need_persona_sync`) for
  the attached files. Find the current writers with
  `git grep -n "_mark_files_need_persona_sync\|mark_persona_user_files_for_sync" backend/`.
  The chunk sync itself is in [[file-store-and-user-files]].
- `investigate-agent-visibility` **Investigate "user X cannot see agent Y".** Check, in order: `deleted`,
  `is_public`, the `persona__user` and `persona__user_group` rows, and the
  user's group membership. Then read `_add_user_filters` for the mode the
  route uses: listings use read mode, the edit form uses edit mode.
- `test-agent-setup` **Set up agents for a test.** Use the integration manager
  `backend/tests/integration/common_utils/managers/persona.py`. For sharing
  and ownership cases, copy the helpers in
  `backend/tests/external_dependency_unit/db/agent_sharing_helpers.py`.

---

## Verification

- `backend/tests/external_dependency_unit/db/` (the `test_agent_sharing_*`
  files) covers sharing, transfer, lifecycle and the attach guards.
- `backend/tests/integration/tests/personas/` covers create, update, labels,
  pagination and the install setting.
- `web/tests/e2e/agents/` covers the editor and Customize Add and Disable;
  `web/tests/e2e/chat/` covers the Pinned Agents sidebar.
- By hand: share an agent as viewer with a second user who lacks access to one
  of its document sets. The agent must appear in their list, and a search must
  not return the hidden documents.
