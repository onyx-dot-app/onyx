# Tech debt register

Temporary shapes and planned removals in the code. Each entry says what it is,
why it exists, where it lives, what ends it, the owner and the date it was
added. A change that leaves a temporary shape or a planned removal adds an
entry here. The PR that pays it off deletes the entry. Component documents
link here from **Known issues** and do not restate the entry.

---

## Dual write of OpenAPI apps to `tool`

- **What:** Each create and spec change of an OpenAPI app writes the
  `api_app` row and also the parsed document to the `tool` row. The
  integration keeps both `tool_id` and `api_app_id`.
- **Why:** The previous release reads the spec from `tool`. The readers move to
  `api_app` one release after this table, so every app has its `api_app` row
  before they do.
  Writing `tool` for one more release keeps a version rollback working: the
  old release still finds every app that was created or changed.
- **Where:** `backend/onyx/db/integration.py:write_openapi_document__no_commit`;
  `ck_integration_single_kind_row` on `backend/onyx/db/models.py:Integration`
  takes `coalesce(tool_id, api_app_id)`;
  `backend/onyx/integrations/service.py:_shapes` reads an integration with
  `api_app_id` and no `tool_id` as GraphQL.
- **Ends when:** The release after the readers move to `api_app` ships. Then
  stop the writes to `tool`, drop `integration.tool_id` for API apps and the
  OpenAPI columns of `tool`, change the check constraint to name
  `api_app_id`, and make `_shapes` read `api_app.api_type`.
- **Owner:** rohoswagger. **Added:** 2026-11-24.

## App type null in task views

- **What:** `ApprovalIntegration.app_type` and `TaskIntegrationView.app_type`
  are always null.
- **Why:** Released mobile builds reject a view without the key.
- **Where:** `backend/onyx/scheduled_tasks/models.py:ApprovalIntegration`,
  `backend/onyx/server/features/scheduled_tasks/models.py:TaskIntegrationView`.
- **Ends when:** The mobile builds that read `app_type` are out of support.
  Then drop the field.
- **Owner:** wenxi. **Added:** 2026-12-10.

## Playground trial-start periods fall back while the trial start is unknown

- **What:** Playground limits that count from the trial start (LLM cost per 7
  days, chunks for the whole trial) need the tenant's trial start. The data
  plane reads it from the control plane, but the control plane does not serve
  `GET /tenants/{id}/usage-limit-overrides` yet. Each read fails, an empty value
  is cached for 60 seconds, and those limits fall back. LLM cost uses the
  calendar week, so it resets every Monday. Chunks count in one period that
  never ends, so the whole-trial allowance never resets. A warning is logged at
  most once an hour per tenant in each process.
- **Why:** The control plane work is separate (ENG-4468 for `trial_start`,
  ENG-4755 for the overrides).
- **Where:** `backend/ee/onyx/server/tenants/usage_limit_cache.py`, read through
  `backend/onyx/server/usage_limits.py:tenant_trial_start_fn`.
- **Ends when:** The control plane serves that endpoint with `trial_start`. No
  data plane change is needed then.
- **Owner:** Subash-Mohan. **Added:** 2026-11-27.

## The old `tenant_usage` table is kept for one release

- **What:** `tenant_usage` and its model `TenantUsage` stay, but the current
  code does not read or write them. `tenant_usage_counter` replaced them.
- **Why:** Migration `db8e1bfe4729` copies the usage into the new table. During
  the rolling deploy, old pods still read and write `tenant_usage`. If it is
  gone, they fail every request that checks a usage limit, such as chat on
  Onyx's keys, API key calls and indexing batches. Rolling back is not
  supported.
- **Where:** `backend/onyx/db/models.py:TenantUsage`.
- **Ends when:** The release after the one that adds `tenant_usage_counter`
  drops the table and the model.
- **Owner:** Subash-Mohan. **Added:** 2026-11-27.

## Prompt shortcut tables are kept for one release

- **What:** The `inputprompt` and `inputprompt__user` tables, their models
  and the column `user_preferences.shortcut_enabled` stay. No code queries the
  tables. The column has no ORM mapping, so a `UserPreferences` load does not
  read it; the DDL baseline (see **Where**) lists it as known drift. Skills replaced
  prompt shortcuts.
- **Why:** During the rolling deploy, old API pods still map
  `shortcut_enabled`, so every `UserPreferences` load (`/me` and each chat
  turn) reads it, and they serve the `/input_prompt` routes. If the column or
  the tables are gone, those requests fail until the new pods are ready.
- **Where:** `backend/onyx/db/models.py:InputPrompt`, `InputPrompt__User` and
  `User.input_prompts`; the `shortcut_enabled` entry in
  `backend/tests/integration/tests/migrations/alembic_ddl_baseline.txt`.
- **Ends when:** The next release drops the tables, the column, the models and
  the baseline entry in a plain SQL migration. No pod of this release reads
  them, so that rollout is safe. The migration also removes the `inputprompt`
  update from the `migrate_no_auth_data_to_user` trigger function
  (`f7ca3e2f45d9`), or the first sign-up after no-auth mode fails. Its release
  notes say that saved prompt shortcuts are deleted.
- **Owner:** rohoswagger. **Added:** 2026-12-09.

## Two copies of the async SSRF guard (httpx and httpx2)

- **What:** `backend/onyx/utils/url_httpx2.py` copies the async SSRF guard of
  `backend/onyx/utils/url.py` (`SSRFGuardAsyncClient`, its transport, network
  backend and proxy rewrite) for httpx2. A fix to one copy must go to the other.
- **Why:** The MCP SDK (mcp 2.x) accepts only httpx2 clients. The rest of Onyx
  uses httpx, and the two libraries share no base classes.
- **Where:** `backend/onyx/utils/url_httpx2.py`, used by
  `backend/onyx/server/features/mcp/ssrf.py:mcp_ssrf_httpx_client_factory`.
- **Ends when:** Onyx moves its own httpx use to httpx2. Then delete the httpx
  copy in `backend/onyx/utils/url.py` and keep one guard.
- **Owner:** rohoswagger. **Added:** 2026-12-03.


## Legacy Slack bot answer path behind `ONYX_BOT_AGENT_THREADS`

- **What:** With `ONYX_BOT_AGENT_THREADS` off (the default), the Slack bot
  answers through a copy of the old answer path: one `run_chat_turn` per
  tagged question, an emoji reaction, Helpful/Not helpful buttons and the
  feedback reminder DM.
- **Why:** The new agent bot (thread sessions, untagged replies, approvals,
  files, Stop) needs QA before it replaces the old one.
- **Where:** `backend/onyx/onyxbot/slack/handlers/handle_legacy_answer.py`;
  the flag checks in `backend/onyx/onyxbot/slack/listener.py`,
  `backend/onyx/onyxbot/slack/handlers/handle_message.py`,
  `backend/onyx/onyxbot/slack/handlers/handle_buttons.py` and
  `backend/ee/onyx/onyxbot/slack/handlers/handle_standard_answers.py`; the
  feedback blocks in `backend/onyx/onyxbot/slack/blocks.py`; `ONYX_BOT_REACT_EMOJI`,
  `ONYX_BOT_FEEDBACK_VISIBILITY` and `ONYX_BOT_FEEDBACK_REMINDER`;
  `backend/tests/unit/onyx/onyxbot/test_handle_legacy_answer.py`.
- **Ends when:** The new bot is on by default and verified. Then delete the
  legacy module, the feedback buttons and reminder, those env vars and the flag.
- **Owner:** rohoswagger. **Added:** 2026-12-21.
