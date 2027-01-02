# Changelog

The section headings are load-bearing: the mirror's Publish workflow extracts the
block for the tag being released and uses it as the GitHub release body, which is
what the Terraform Registry shows. A release whose version has no section here
fails rather than publishing empty notes.

## 0.4.0 (Unreleased)

BREAKING CHANGES:

* provider: this release supports Onyx v4.8.0 and later. On Onyx v4.7 and earlier, pin the
  provider to `~> 0.3.0`. (`~> 0.3` also allows 0.4.0.) This release reads by id and no longer resends agent attachments, so
  on older Onyx, resources can look deleted and agent attachments can be cleared.
* resource/onyx_custom_tool: `enabled` now controls how the action reaches default Chat
  (`default_chat_enabled`). `true` makes it Required: each member has it and cannot turn
  it off. `false` makes it Available: each member can turn it on. For precise access, use
  `availability` on `onyx_integration`. It no longer disables the action globally, and
  custom agents keep their own settings. `enabled = false` needs Onyx v5.0 or later. On
  v5.0 and later, 0.3.0 failed to apply it. After the upgrade, a configuration that leaves
  `enabled` out (so true) can plan an existing custom tool from Available to Required:
  review the plan, and set `enabled = false` to keep a tool Available.
* resource/onyx_llm_provider: `model_configurations.display_name` is now the name the model
  shows, and an unset one keeps the name Onyx saved. `custom_display_name` is removed; move
  its value to `display_name`.
* resource/onyx_connector: `refresh_freq` below 60 and `prune_freq` below 300 now fail at
  plan time. Onyx already rejected these values on write.
* resource/onyx_agent: `installation_policy` (`REQUIRED`, `DEFAULT` or `AVAILABLE`) replaces
  `is_featured`, which Onyx removed. Replace `is_featured = true` with
  `installation_policy = "DEFAULT"`: Onyx made each featured agent On by default. Terraform
  sets it with a second call that needs organization-wide agent-management permission. Left
  out, it keeps the stored value, and it reads as null on an Onyx version that has no agent
  availability.
* resource/onyx_agent: `is_listed` is deprecated, because Onyx removed agent unlisting. Onyx
  made each unlisted agent private to its owners and removed its `users` and `groups` shares.
  `is_listed = false` now means `is_public = false`: when `is_public` is not set, Terraform
  plans `is_public = false` and writes it in the agent's normal update, so the agent is never
  public. Terraform no longer calls the deprecated listed endpoint. `is_listed = false` with
  `is_public = true`, or with `users` or `groups`, now fails at plan time: writing those shares
  again would give access to people that Onyx removed. `is_listed = true` or unset has no
  effect. Replace `is_listed = false` with `is_public = false`. If you only remove the line,
  `is_public` falls back to `true`, and the plan warns that the agent becomes public.

  Upgrade note: Onyx keeps the listed endpoint, deprecated, for provider 0.3.0 and 0.4.0.
  For `is_listed = false`, those versions write the agent with `is_public = true` when
  `is_public` is not set, and with its `users` and `groups`. Their next call to the listed
  endpoint makes the agent private again and removes those shares. The agent is public
  between the two calls, and each user in `users` gets a new share notification. Onyx now
  always answers `is_listed = true`, so each plan shows changes to `is_listed`, `is_public`
  (when not set), `users` and `groups`, and each apply repeats the two calls. Terraform does
  not fail. Upgrade the provider, or replace `is_listed = false` with `is_public = false`.

FEATURES:

* **New resource:** `onyx_integration` (Onyx v5.1+). It manages an MCP server or an OpenAPI
  app on the integrations API (`/admin/integrations`), with its sign-in, organization
  credentials and availability.
* **New resource:** `onyx_agent_label`.
* **New data source:** `onyx_tools`. Use it to find built-in action ids for
  `onyx_agent.tool_ids`.
* **New data source:** `onyx_user_groups` (Enterprise Edition).

DEPRECATIONS:

* resource/onyx_llm_provider: `model_configurations.is_enabled` replaces `is_visible`, to match
  the Onyx API. It means that the model is enabled on the provider, so model pickers show it.
  `is_visible` is deprecated and sets the same value; move it to `is_enabled`. A model that sets
  both to different values fails at plan time. The provider sends both names, so older Onyx
  versions keep working.
* resource/onyx_mcp_server: use `onyx_integration` with `server_url`. A later release removes it.
  `onyx_integration` cannot limit a server to a list of `users` and `groups`. Keep a server
  with `is_public = false` on `onyx_mcp_server` until Onyx supports that list.
* resource/onyx_custom_tool: use `onyx_integration` with `openapi_document`. A later release
  removes it. `onyx_integration` cannot send the calling user's Onyx credentials, and
  `auth_mode = "individual"` is not the same as `passthrough_auth`. Keep a tool with
  `passthrough_auth = true` on `onyx_custom_tool`.
* The integration ids are not the old resource ids. To move a resource:
  1. Add an `onyx_integration` block and run `terraform import` with the integration id from
     **Admin Panel → Integrations**.
  2. Change references to the old resource, such as `onyx_agent.tool_ids`, to the action ids
     from the `onyx_tools` data source. The `onyx_integration` id is not an action id.
  3. Remove the old resource from state with `terraform state rm`.
  4. Remove the old resource block from the configuration. If you keep the block, the next
     plan creates the old resource again.
* Onyx Craft was removed, so these attributes have no effect: `craft_provider_id` and
  `craft_model_name` on `onyx_llm_provider_default`, `craft_default_enabled` and
  `craft_instructions` on `onyx_settings` and its data source, and `available_in_craft` on
  `onyx_mcp_server`. The provider no longer sends or reads them. The resources keep the
  configured value in state, so existing configurations plan with no change. The data source
  returns null. A later release removes them.

ENHANCEMENTS:

* resource/onyx_cc_pair: `groups`, `auto_sync_options` and `processing_mode` are read back,
  so import fills them and drift shows in the plan. A change to one still replaces the pair.
* resource/onyx_cc_pair: new `access_type = "sync_restricted"` (Onyx v5.0+). Like every
  `access_type` change, switching to it replaces the pair.
* resource/onyx_cc_pair: new `data_access_group_ids` (Onyx v5.0+, Enterprise Edition), updated
  in place. On other servers, apply fails instead of leaving the readers unrestricted.
* resource/onyx_connector: new `check_freq` (Onyx v5.0+). `onyx_connectors` exposes it.
* resource/onyx_embedding_provider: new `provider_type` values `bifrost` (Onyx v5.0+) and
  `openai_compatible` (Onyx v5.1+). A configured key is sent with `api_key_changed`.
* resource/onyx_llm_provider: new `model_configurations` attributes `reasoning_effort_max`,
  `reasoning_effort_default` and `temperature_default`.
* resource/onyx_llm_provider_default: new `search_selection_provider_id` and
  `search_selection_model_name` (Onyx v5.0+).
* resource/onyx_settings: new `reasoning_override_enabled` and `hide_provider_grouping`. New
  on Onyx v5.0+: `default_language`, `llm_gateway_enabled`,
  `embedding_rate_limit_requests` and `embedding_rate_limit_period_seconds`. The
  `onyx_settings` data source exposes them.
* resource/onyx_settings: `image_analysis_max_size_mb` is deprecated. Onyx no longer has the
  setting, and the provider no longer sends it.

BUG FIXES:

* resource/onyx_llm_provider_default: apply and destroy no longer call
  `/admin/llm/default-craft`, which Onyx removed.
* resource/onyx_connector: an unset `prune_freq` is no longer sent as null, which turns
  pruning off on Onyx v5.1 and later.
* resource/onyx_user_group: roster changes no longer resend connector links, which could
  revert a link added at the same time. Destroy retries while the group syncs. A scoped group
  manager can now run a plan.
* resource/onyx_agent: updates no longer read and resend attached folders and documents.
  Create sends empty lists, so an agent that reuses a deleted agent's name does not inherit
  its old attachments.
* resource/onyx_llm_provider: the delete error says that `force_delete` does not override the
  decision model.

## 0.3.0 (September 8, 2026)

BREAKING CHANGES:

* resource/onyx_persona: renamed to `onyx_agent`. Onyx calls this object an agent
  everywhere users see it, and the REST API is moving the same way, so the provider
  now matches. Rename the resource in your configuration and move the state entry:

  ```
  terraform state mv onyx_persona.example onyx_agent.example
  ```

* resource/onyx_agent: `builtin_persona` renamed to `builtin_agent`.
* resource/onyx_user_group: `persona_ids` renamed to `agent_ids`.
* resource/onyx_llm_provider: `personas` renamed to `agents`.

NOTES:

* The wire format is unchanged. Onyx still serves create, read, update, delete and
  listed under `/persona`, and still spells two JSON fields `personas` and
  `builtin_persona`. Only the Terraform-facing names moved, so this release works
  against the same Onyx versions as 0.2.0.
