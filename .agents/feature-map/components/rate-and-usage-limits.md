# Rate and Usage Limits

> Separate mechanisms that throttle or cap usage: token and cost budgets,
> tenant usage limits, the API-call cap, HTTP rate limits, and signup and invite
> limits. Each has its own storage, scope and enforcement point.

**Verified against:** `73e0ae3c31` (2026-10-28)
**Edition:** CE enforces GLOBAL token budgets only. EE adds USER and USER_GROUP
scope and is the only edition that can create a budget. Tenant usage limits are
on by default only on cloud (`USAGE_LIMITS_ENABLED`). HTTP, signup and invite
limits are CE.

---

## User experience

- **A user over a token or cost budget** sees the message fail with a "Usage
  limit reached" banner. The banner names the scope that tripped (your account,
  your group allowance, your user group or your organization) and when the
  budget resets. A single-model refusal also says other models are still
  available. The banner has no retry button, because a retry trips the same budget.
- **An Enterprise admin** sets budgets at Admin > Spending Limits: cost or
  thousands of tokens per day, week or month. A budget applies to all models
  or to a selection of configured models. The Workspace Limits tab shows the
  workspace pool and per-user cards; the Group Limits tab shows each group's
  pool and per-member card. A group manager edits their
  group's pool on the group page. Admins set per-member limits. A CE workspace has no such page. On the playground the page,
  the group page's budgets and `POST /admin/usage/reset` are locked
  (`PlaygroundRestrictedFeature.SPENDING_LIMITS`): Onyx sets the playground's
  limits, and the Usage page notes that Onyx pays for its models.
- **A cloud tenant** that passes its weekly LLM cost, indexed chunks or API calls
  gets a 429 that names the metric and asks it to upgrade or wait. A trial has
  lower limits than a paid tenant. Its own admin cannot raise the limit.
- **A playground admin** sees the data caps, all but storage, before hitting
  them: the catalog,
  the connectors list and the add-connector form carry a "Playground limits"
  notice with what is used of the 5 connectors and the way to sales. At
  the cap the notice turns to a warning and the create button is disabled; the
  server refuses a sixth either way, with a sentence that names the cap. The
  web connector's form shows the recursive crawl disabled, with the
  playground tooltip; single page and sitemap stay, and the server refuses a
  recursive crawl with a sentence that says so. The form's notice adds that a
  sitemap may list up to 200 pages; a larger one is refused when the
  connector is created, with a sentence that gives both numbers. The File
  connector's form says a file may be up to 100 MB; a larger upload, or a
  larger file inside a zip, is refused before anything is saved. The
  Integrations page shows what is used of the 5 MCP servers and the 5 custom
  APIs (OpenAPI or GraphQL); at a cap that add option is greyed out with a
  tooltip, and the server refuses one more either way. A
  playground team may store 2 GB (`USAGE_LIMIT_STORAGE_MB_PLAYGROUND`) of
  uploaded files, over chat, projects and File connectors; an upload that
  would pass it is refused
  with a sentence that names the limit. No page shows the total beforehand.
- **A playground user** may send 100 messages and start 3 deep research runs
  in the trial, over all their chats and whichever way they send them. The 101st is refused: sent directly
  it is not saved; queued behind a running answer, it is saved and the
  refusal is its answer.
  Anyone who hits a limit sees one sentence: what ran out, and when it opens
  again if it does. The web adds the way to sales: Talk to sales for an
  admin, "Contact your admin." for a member. The chat banner adds that it is
  a playground limit and that their own Onyx has none.
  It shows no countdown and no count or amount: the only countdown on the
  playground is the trial's days left. A connector run stopped by the chunk
  cap shows the same sentence on its failed run.
  The AI may make 60 action calls (MCP tools, custom APIs, catalog apps) a
  minute for the team, outside Craft; past that a call is not made, and the
  AI is told to say it is a playground limit and to try again in a minute.
  Nothing shows this limit beforehand.
- **An API key or PAT caller on cloud** has a weekly call allowance on the chat
  and search routes. A trial tenant's allowance is zero by default, so its API
  calls get a 429 that says the API needs a paid plan.
- **Signup and invite limits** are invisible in normal use. They stop scripted
  abuse, such as one IP creating many accounts.
- **A playground team** is one company of up to 5 people, pending invites
  included. An admin may invite only work addresses on their own domain. A
  personal address, another domain, or one person past the cap is refused
  with a toast that offers "Talk to sales". Cancelling an invite frees its
  place.

---

## Scope

This component owns the mechanisms in the table. They share a name, but know
which one you are touching before you change it.

| Mechanism | Limits | Scope | Storage | Entry point |
|---|---|---|---|---|
| Token and cost budgets | LLM tokens or cents in a period, on all models or selected models, set by an admin | GLOBAL, USER, USER_GROUP, USER_GROUP_MEMBER | `user_usage` daily rollup | `check_token_rate_limits`, `check_model_spend_limits` |
| Tenant usage limits | Weekly LLM cost, indexed chunks, API calls, non-streaming calls, set by the Onyx control plane | Tenant, trial or paid | `tenant_usage_counter`, one row per usage type per period | `check_usage_and_raise`, `check_llm_cost_limit_for_provider` |
| API key and PAT call cap | One tenant usage limit, counted per request | Tenant | `tenant_usage_counter` row for `api_calls` | `check_api_key_usage` |
| HTTP rate limits | Requests to the auth and OAuth provider routers, to chat feedback, and to the playground's Talk to sales leads | IP and User-Agent, or user | Redis (`fastapi_limiter`) | `get_auth_rate_limiters`, `get_user_scoped_rate_limiters` (feedback, Talk to sales) |
| Signup and invite limits | Scripted abuse on cloud | IP, admin, tenant | Cache backend, plus `tenant_invite_counter` | `enforce_signup_rate_limit`, `enforce_invite_rate_limit` |
| Sandbox fair-use limits | Starts of chat sandboxes on cloud, by the sandboxes already running ([[craft-sandboxes]]) | Tenant by billing tier; all non-paying tenants when the share is on | Cache backend sets | `sandbox_start_admission` |

Its neighbours own:
- [[observability]]: the tracing pipeline that writes `user_usage`.
- [[billing]]: the license seat limit and the trial-status cache.
- [[slack-bot]]: the bot's per-process QPM gate (`SlackRateLimiter`).
- [[llm-gateway]]: the gateway endpoints, which do not call the API-call cap.

---

## Architecture

**The checks are plain functions, not middleware.** Each entry point that spends
a limited resource calls the check itself, as a FastAPI `Depends` or inline. Use
`git grep -w check_token_rate_limits` to list the current call sites. Inline
calls exist where no route dependency can apply: the Slack bot
(`backend/onyx/onyxbot/slack/handlers/handle_regular_answer.py`), chat session
naming, the AI Gateway, the EE search flow when it runs LLM steps, and the
indexing pipeline (`check_global_token_rate_limits`, GLOBAL scope, no user).

**Token and cost budgets.** Each `token_rate_limit` row sets a token budget, a
cost budget or both, for one period: a UTC calendar day, a week from Monday, or
a calendar month (`TokenRateLimitPeriod`). An all-models row has
`all_models = true`. A model budget has `all_models = false` and lists its
configuration IDs in `token_rate_limit__model_configuration`; the models share
the budget. Each ID identifies a model on one provider. Each path that deletes
models (provider edit, provider removal, model sync) first calls
`release_models_from_limits__no_commit`: it deletes a limit left with no
models, clears the usage reset of a limit that lost some (its baselines counted
the removed models), and merges limits on one card left with the same key into
one with the smallest budgets. It first takes the card lock a save takes
(`lock_limit_card`) on each card with a limit on those models, so no save adds
a limit while it merges. Then it locks the model rows, so a save on another
card that links one of those models either commits before it (and is seen) or
waits and fails on the deleted model.
Each check reads every enabled row. A `BLOCK` row stops usage. An
`ALERT_ONLY` row never blocks: when reached, it notifies active admins, and a
group limit's managers, once per recipient, limit, period and usage reset
(`backend/onyx/server/query_and_chat/token_limit.py:notify_reached_alerts`).
Every recipient gets one payload: the limit, its models, the user for a
per-user limit (so each user who reaches it alerts once), the period and its
start, the limit's usage reset when it has one (so a reset in the period can alert again), and a link (the group page for a group limit, else Spending Limits), so
the notification's unique index dedupes concurrent sends, also when a manager
becomes an admin. A process-local cache skips the whole check for
5 minutes, so a recipient added during the period gets the alert soon after. A
percentage alert (`threshold_percent`) takes its budgets from the card's
`BLOCK` row for the same models and period, and has none without one. Its
reset is that row's reset, so the reset route refuses it. Its budget is in whole micro-cents, rounded up, so a share
of a tiny budget stays above zero. A check with no `BLOCK` limit (`alert_only`) logs a
failed baseline or usage read and skips its alerts; a check with one raises.
The card reports a percentage alert's usage from its `BLOCK` row's reset. In the per-user allowance
(`resolve_member_allowance`), blocks and alerts each take the most specific
row per slot, so an alert never replaces a block, and a percentage alert
applies only while its `BLOCK` row is the one in effect. A threshold is part of
an alert's slot: a 50% and an 80% alert on one block both apply. Alerts fire from the
request-path check, so a reached alert notifies on the next request. The
Usage tab budget counts only `BLOCK` rows. The four scopes
combine like this
(`backend/ee/onyx/server/query_and_chat/token_limit.py`):

- **GLOBAL**, the workspace pool: every budget must have room.
- **USER_GROUP**, a group pool of all members' usage: the user passes if any
  of their groups with an applicable pool has room. Group pools never block
  across groups.
- **USER_GROUP_MEMBER** and **USER**, the per-user allowance: for each
  (model selection, period, unit) the largest group value among the user's
  groups wins, and the workspace default (USER) fills each bucket no group sets
  (`resolve_member_allowance`). Only the user's own usage counts.

There are two entry points. `check_token_rate_limits` checks the all-models
rows before a request runs. `check_model_spend_limits` checks each budget
that includes the chosen model. It sums usage across that budget's selection.
It runs where the user's chosen model is known: chat turns
(`backend/onyx/chat/process_message.py:_select_models`), chat naming when it
runs the chat's own model, the AI Gateway and the public search API. A chat override must name a configured model
(`backend/onyx/llm/factory.py:_resolve_provider_and_model`), so every chat call
carries the id that model rows match. Usage of a model also counts toward the all-models rows.
Helper calls on the default or utility models count toward model usage but are
blocked only by all-models rows. Each check returns at once when a cached,
per-tenant flag says the tenant has no enforced row of its kind. Otherwise it
dispatches to the CE or EE `_check_spend_limits` through
`fetch_versioned_implementation`. EE runs the three checks in parallel. Each
check reads usage in one query, per day and model
(`backend/onyx/db/user_usage.py:get_model_usage_buckets_since`), and each
budget sums only its own models from those rows. Do not add a query per
model selection or unit. Each
raises at the latest reset among the budgets it exceeds, so a caller who waits
until then does not trip a budget that clears later.

**Spending limit admin API.** `/admin/spending-limits`
(`backend/ee/onyx/server/spending_limits/api.py`) is shaped like the admin
page's cards: the workspace pool, the workspace per-user default, and each
group's pool and per-member allowance. Each limit is its own resource:
`POST /{card}/limits` adds one, `PATCH /limits/{limit_id}` changes one, and
`DELETE /limits/{limit_id}` removes one. `PATCH /{card}` with `{enabled}`
turns every limit on a card on or off and keeps the limits; a new limit takes
the card's state. Responses include the selected model IDs and their labels.
Duplicate budgets match on the exact model selection, period, action and
threshold. Each write locks the card first: the `user_group` row (`NOT_FOUND`
when the group does not exist), or an advisory lock for a workspace card. A
cost budget on chosen models needs a price for each model, from an admin
cost override or the catalog
(`backend/onyx/llm/cost.py:has_effective_price`); otherwise the write fails
with `INVALID_INPUT`, because usage could never reach it. The GET responses
list `unpriced_model_configuration_ids` so the page can explain this before
the admin saves. A
card with any enabled row reads as enabled and lists only its enabled rows. A scoped `MANAGE_USER_GROUPS` holder can read their group's cards
and edit its pool. Everything else needs full admin, including a group's
per-member card: a group allowance beats the workspace default upward, so a
manager could otherwise lift their own limit. `GET /users/{user_id}/effective` returns each budget a
user is held to and the group it comes from; for a shared principal it returns
only the GLOBAL pools ([[#shared-principals-global-only]]). Every write calls
`invalidate_any_rate_limit_exists_cache`. A limit raised inside a chat turn
reaches the client as a `StreamingError` whose `details` carry the 429's
`extra` (`backend/onyx/chat/errors.py:chat_error`).

**Usage reset.** A reset sets `token_rate_limit.usage_reset_at` to now and
snapshots what the current daily usage bucket holds. It does not delete usage
rows, so history and exports stay. Every limit stores one
`token_rate_limit_usage_baseline` row per user with usage in that bucket, every
user, not only those it covers now, plus one row with no user for usage with no
user (system usage, and a deleted user's usage; deleting a user sets their rows'
user to NULL). A per-user limit subtracts the user's own row. Only the
workspace pool counts the rows with no user, as its usage query does. A pool subtracts the sum over the users it covers now
(`backend/onyx/db/token_limit.py:fetch_pool_usage_baselines`), so the baseline
always matches the pool's usage query when members join or leave. Deleting a
user's usage (`POST /admin/usage/reset`) deletes their baselines for resets in
that window. A limit then counts the buckets after the reset day in full, and
the reset day's bucket minus the baseline, clamped at 0. Earlier buckets drop out. One helper does this math
(`backend/onyx/db/user_usage.py:sum_limit_usage`), and `BudgetWindow` carries
the reset and baseline into enforcement, pool usage on the cards and the Usage
tab budget. A per-user check without the user's baselines counts the whole
reset day, so a missed lookup blocks too early, never too late. A reset in an
earlier period changes nothing. Every limit resets through
`POST /limits/{limit_id}/reset-usage`, with the same permission as an edit of
that limit. The reset takes the card lock. A changed amount keeps a current
reset and its baselines; a new period or model selection is a new budget, so
it drops them
(`backend/ee/onyx/db/token_limit.py:update_token_rate_limit`).

**Tenant usage limits.** These are synchronous counters on `tenant_usage_counter`,
one row per usage type per period (`backend/onyx/db/usage.py`). An add is one
upsert statement, so concurrent adds are not lost. The old `tenant_usage` table
is no longer read or written ([TECH-DEBT](../TECH-DEBT.md)).

- **Policies.** Each plan has one `LimitPolicy` in
  `backend/onyx/server/usage_limits.py`: `CLOUD_TRIAL` and `CLOUD_PAID` on cloud,
  and `PLAYGROUND` when `IS_PLAYGROUND` is set. The playground skips the billing
  lookup. The types are in `backend/onyx/server/models.py`.
- **Allowances.** A policy has one `Allowance` per limit: the amount, the window,
  whose usage counts, where the usage is read from, and the override field that
  can replace the amount. If a policy has no allowance for a usage type, that
  usage type is not limited on that plan.
- **Periods (windows).** Each `tenant_usage_counter` row holds a tenant's usage
  of one usage type for one period: a start, an end (none for a period that
  never ends) and what it follows (`WindowAnchor`). A new period gets a new row
  that starts at zero; that is how a limit resets. Changing an allowance's
  window therefore starts its count again. Each allowance's window says which period it uses:
  - `CALENDAR`: the calendar week, Monday 00:00 UTC to the next Monday, the same
    for every tenant. Used by cloud. A tenant that signs up on Wednesday is in the
    week that started on Monday.
  - `TENANT_START` with a length: periods start at this tenant's trial start. With
    7 days and a trial that started Wednesday 14:07, the periods run Wednesday
    14:07 to the next Wednesday 14:07, and so on. Used by the playground for LLM
    cost.
  - `TENANT_START` with no length: one period for the whole trial. Used by the
    playground for chunks.

  `TENANT_START` periods need the tenant's trial start. On the playground it
  comes from the control plane through the per-tenant cache below. When it is
  missing, a limit with a length uses calendar periods of that length (the
  calendar week for 7 days), and a whole-trial limit counts in one period that
  never ends, so it cannot reset weekly. A warning is
  logged at most once an hour per tenant in each process. Until the control plane serves the
  trial start, that is every tenant ([TECH-DEBT](../TECH-DEBT.md)).

  The check (before an action) and `record_usage` (after it) both call
  `period_for` to find the current period, so they always read and write the
  same row.
- **Adding usage.** Every place that adds usage calls `record_usage`. It uses the
  cloud trial policy's windows and does no billing lookup, so both cloud plans
  must use the same windows. This is checked when the module loads.
- **Per-user counts.** A `DERIVED` allowance counts rows that already exist
  instead of a counter, and a `USER` scope counts one user; the check then needs
  `user_id`. `limited_user_id` says whose: the signed-in user, and nobody for a
  service account (an API key, the Discord bot) or the shared anonymous row the
  Slack bot uses for a Slack user with no Onyx account. Those fall under the
  tenant's limits only.
  Messages: `USAGE_LIMIT_MESSAGES_PER_USER_PLAYGROUND` per user for the trial,
  counted by `backend/onyx/db/usage.py:count_user_messages` (the USER rows of
  the user's own chats; agent chats left out) and checked in
  `prepare_chat_turn` before the question is saved. A queued question is saved
  first, then checked with nothing pending; so is a regeneration, which saves
  no question but answers one.
  Deep research: `USAGE_LIMIT_DEEP_RESEARCH_RUNS_PER_USER_PLAYGROUND` runs per
  user for the trial. A run is an answer reserved for a deep research turn
  (`chat_message.is_deep_research`, set in `reserve_chat_response_ids`), with the
  clarifying questions left out (`is_clarification`); a regeneration reserves
  its own answer, so it is a run. Counted by
  `backend/onyx/db/usage.py:count_deep_research_runs` and checked beside the
  other deep research validation in `prepare_chat_turn`: a direct question or
  a regeneration with the run pending, a queued question with nothing pending
  since its answer is reserved already.
  Images: `USAGE_LIMIT_IMAGE_GENERATIONS_PER_USER_PLAYGROUND` per user for the
  trial, counted from the image files the chat image tool saved in the user's
  chat sessions (`backend/onyx/db/usage.py:count_generated_images`). The tool
  saves them during the call, only once the images are made, so a later check
  sees them. The limit is soft on purpose: parallel image calls and two turns
  at once reserve nothing, so a user can end a few images over it. A deleted
  chat keeps counting: the playground ignores the delete route's `hard_delete`
  parameter (`chat_backend._hard_delete_for_request`), so a chat is only marked
  deleted and its images stay. A usage
  type no plan in force limits returns before any lookup
  (`is_usage_type_limited`), so cloud does no work for it.
- **Tenant inventory counts.** A `DERIVED` allowance with the default `TENANT`
  scope counts what the tenant has set up. Connectors:
  `USAGE_LIMIT_CONNECTORS_PLAYGROUND` (5), counted by
  `backend/onyx/db/usage.py:count_connectors` (connector pairs, without the
  built-in ingestion pair, Craft's per-user file pairs and pairs being deleted)
  and checked twice: with one pending in every route that creates a pair or
  the connector before it (`backend/onyx/server/usage_limits.py:check_connector_cap`,
  called from `backend/onyx/server/documents/connector.py` and
  `backend/onyx/server/documents/cc_pair.py:associate_credential_to_connector`), before any
  row is written, so a sixth is refused with nothing to clean up; and again
  inside `backend/onyx/db/connector_credential_pair.py:add_credential_to_connector`,
  which takes the cap and calls `reserve_connector_slot__no_commit`: it
  serialises on `pg_advisory_xact_lock` for the tenant, counts, and raises
  `UsageLimitExceededError` for the pair that would be one too many. Resuming a
  pair that is being deleted takes a slot the same way
  (`backend/onyx/server/documents/cc_pair.py:update_cc_pair_status`), since a
  deleting pair no longer counts. The routes turn that into the same 429 through
  `usage_limits.refuse_usage` and discard the rows they made. Which pairs
  count is one rule, `counts_as_connector`, used by the count and the routes;
  on the playground an admin cannot create a kind it leaves out (the
  ingestion API's source, a processing mode other than REGULAR), since the
  exclusions are for the pairs Onyx creates itself, such as Craft's.
  `GET /manage/admin/playground-caps`
  (`backend/onyx/server/playground_caps.py`) returns every cap with what is
  used (`playground_cap`, overrides included), each kind only to an
  organization-wide manager of it: connector caps to connector managers,
  integration caps to action managers (the counts are tenant-wide, so a
  scoped manager gets neither). Empty off the playground. The web reads it
  once through `usePlaygroundCaps`, shared by the connector pages and the
  Integrations page; `PlaygroundCapsNotice` picks the page's lines (`kind`).
- **Recursive crawl off.** On the playground the web connector's recursive
  mode is not available; single page and sitemap are. The feature is
  `PlaygroundRestrictedFeature.RECURSIVE_CRAWL` in
  `backend/onyx/server/playground.py`, which `/settings` lists like the other
  restrictions. The web option carries
  `featureKey: RECURSIVE_CRAWL`; `useConnectorConfiguration`
  (`web/src/lib/connectors/connectors.tsx`, `disableRestrictedOptions`) turns
  it into a disabled option with the playground tooltip, and the form only
  forwards `disabled` and `tooltip`.
  The server refuses it in `backend/onyx/connectors/web/config.py`
  (`is_recursive_crawl_refused`): the config validator, which also validates
  the default so a config without the key is refused, and
  `WebConnector.__init__`, so a stored recursive config does not run. Not a
  usage type: no count, no override.
- **Sitemap page limit.** On the playground a web connector's sitemap may
  list up to `PLAYGROUND_SITEMAP_PAGES_PER_CONNECTOR` (200) distinct pages,
  the constant `backend/onyx/connectors/web/config.py:SITEMAP_PAGE_LIMIT`
  (None off the playground). `WebConnector.__init__` reads the sitemap and
  raises `ConnectorValidationError` past it. The create routes build the
  connector to validate the pairing, so a larger sitemap is refused before
  the pair exists; a sitemap that grows past it later fails each index and
  pruning run, so nothing is deleted. The caps endpoint returns it as
  `sitemap_pages` on the playground, also when sales lifts the connector cap,
  and `PlaygroundCapsNotice` shows it on the web connector's form (`source`
  prop). Not a usage type: no count, no override.
- **Integration caps.** On the playground a tenant may add
  `USAGE_LIMIT_MCP_SERVERS_PLAYGROUND` (5) MCP servers and
  `USAGE_LIMIT_CUSTOM_APIS_PLAYGROUND` (5) custom APIs: `UsageType.MCP_SERVERS`
  and `CUSTOM_APIS`, `DERIVED` tenant allowances counted by
  `backend/onyx/db/usage.py:count_mcp_servers` (integrations of kind MCP whose
  current server URLs are no catalog entry; an integration at catalog product URLs
  does not count, also when an admin entered the URLs by hand) and
  `count_custom_apis` (kind API with an OpenAPI tool or a GraphQL app). Every add goes
  through `backend/onyx/integrations/service.py:create_integration__no_commit`,
  which calls `backend/onyx/server/usage_limits.py:check_integration_cap` for
  the shapes in `_CAPPED_SHAPES` last, after every remote call (MCP discovery,
  a client-credentials token) and after the new rows are flushed, so the count
  includes the new integration. Strict, like the connector cap: the check
  takes `pg_advisory_xact_lock` for the tenant (`lock_tenant_integrations`) in
  the request's transaction, and the route commits right after it. The
  refusal is the usual 429. The caps endpoint returns both with what is used
  to organization-wide action managers; the Integrations page shows them in
  `PlaygroundCapsNotice` and greys out the add option at a cap
  (`web/src/sections/integrations/AddIntegrationMenu.tsx`); a link that opens
  the add form of a capped kind shows the cap in place of the form
  (`web/src/sections/integrations/AddIntegrationForm.tsx`).
- **Action calls a minute.** On the playground a tenant may make
  `PLAYGROUND_ACTION_CALLS_PER_MINUTE` (60; a value that is not an integer is
  logged and the default applies) outbound action calls a minute:
  `backend/onyx/tools/action_call_limit.py:count_action_call`, called by
  `Tool.run` (`backend/onyx/tools/interface.py`) before `_run` for tools with
  `counts_as_action_call` (`MCPTool`, `ApiTool` and so its REST and GraphQL
  tools). Chat's runners all go through `Tool.run`
  (chat, agents, deep research, code mode); Craft's sandbox does not (see
  Known issues). The count is a cache `incr` per tenant
  per clock minute (`action_calls:<minute>`), atomic on Redis and Postgres,
  so the limit is exact; a cache outage (`CACHE_TRANSIENT_ERRORS`, within a
  1 s operation timeout) lets the call through. Past it the
  call raises `ToolCallException`, which the tool runner turns into an error
  result that tells the AI to explain the limit. Not a usage type: no
  database row, no tenant override.
- **Team size and domain.** On the playground a tenant may have
  `USAGE_LIMIT_USERS_PLAYGROUND` (5) people: `UsageType.USERS`, a `DERIVED`
  tenant allowance counted by `backend/onyx/server/usage_limits.py:_team_people`
  (live users, `backend/onyx/db/auth.py:get_live_user_emails`, pending
  invites, and on multi-tenant every address mapped to the tenant,
  `backend/ee/onyx/db/user_tenant_mapping.py:get_tenant_mapping_emails`, which
  covers an accepted invite before its user signs in; each address once). An
  invite counts only addresses not counted yet. `check_team_invites` runs on the admin invite
  (`backend/onyx/server/manage/users.py:bulk_invite_users`, before the trial
  invite counter), on a join-request approval
  (`backend/ee/onyx/server/tenants/user_invitations_api.py:approve_user`) and
  on accepting an invite (`accept_invite`, counted in the target tenant, and
  only after `has_tenant_mapping` confirms the caller's invitation or
  membership; any other caller gets `NOT_FOUND` and cannot learn whether a team is full),
  so a retired membership accepted again needs a free place. The invite reads
  which addresses are new under the lock, and cancelling an invite takes the
  same lock. It
  refuses the whole batch with `PLAYGROUND_RESTRICTED` for an address on a
  free-mail domain or on a domain other than the inviter's, and with the usual
  429 past the cap. The control plane can override the cap per tenant.
  `team_admission` holds one cache lock per tenant from the count to the saved
  invites or membership, so two admins at the same moment count one after the
  other; a lock that stays busy refuses with `CONFLICT`, and without a
  reachable cache the admission runs unlocked.
  The invite modal (`web/src/views/admin/UsersPage/InviteUsersModal.tsx`)
  adds a "Talk to sales" action to the toast of these refusals.
- **Connector file size.** On the playground one file uploaded to a File
  connector may have up to `PLAYGROUND_CONNECTOR_FILE_MAX_MB` (100) MB.
  `backend/onyx/server/documents/connector.py:upload_files`, which the create,
  update and staged-edit routes share, reads each stored file's size on the
  playground only (`_upload_sizes`): each upload by its size, each file in a
  zip by its declared size, read as the extraction reads them, including the
  zip's metadata file (`ONYX_METADATA_FILENAME`), which is saved though its
  name starts with a dot. `_refuse_files_over` holds connector origins only
  (`_CONNECTOR_UPLOAD_ORIGINS`; chat files keep their own limit) to
  `CONNECTOR_FILE_MAX_BYTES`. A refusal is `PAYLOAD_TOO_LARGE` with a
  sentence that names the file, before anything is saved. Extraction also
  caps each entry's real size: an entry whose real size is over the limit,
  though its declared size was not, is refused there with `INVALID_INPUT`
  ("Zip member is too large to extract"). A failed upload deletes the files
  it saved before it failed (`_delete_saved_uploads`). A Google Sites archive uses the same
  origin with `unzip=false`, so the archive as a whole is held to the limit.
  The caps endpoint returns the limit as `connector_file_mb`; the File
  connector's add form, its edit form and its file manager while editing
  show it. Not a usage type: no count, no override.
- **Stored upload bytes.** On the playground a tenant may store
  `USAGE_LIMIT_STORAGE_MB_PLAYGROUND` (2048) MB of uploaded files:
  `UsageType.STORAGE_BYTES`, a `DERIVED` tenant allowance in bytes, counted by
  `backend/onyx/db/usage.py:count_stored_upload_bytes`: the stored size of
  `USER_FILE` records (chat and project files) and of
  connector records that carry the sha256 that `upload_files` writes on every
  File connector upload. Files that connectors save while indexing, generated
  files and caches do not count. `backend/onyx/server/usage_limits.py:check_storage_limit`
  checks usage plus the upload's size before anything is saved, without a
  lock. Caller: `backend/onyx/server/documents/connector.py:upload_files`
  (chat and project files and every File connector upload). The refusal is
  the usual 429; nothing shows the total before it.
- **Refusals.** Every usage-limit refusal is one `OnyxError` `RATE_LIMITED` from
  `check_usage_and_raise`. Its body carries `detail`, the sentence written
  once in `_refusal_detail` for all surfaces (chat, Craft, the failed connector
  run, a Slack thread, API clients), and the fields `limit_type`, `scope` and
  `policy`; when the period ends, `reset_at`, `retry_after_seconds` and a
  `Retry-After` header too, the same keys as the token budget 429
  (`backend/onyx/server/query_and_chat/token_limit.py`). A refusal raised
  mid-turn keeps them (`backend/onyx/chat/errors.py:chat_error`). The web reads
  them as `RateLimitDetails` (`web/src/app/app/types.ts`). On the playground a
  refusal also sends the analytics event `usage_limit_refused`, and the first
  refusal of a tenant, or of a user for a per-user limit, in a period sends
  `usage_limit_entered` as well, remembered in a cache key that lives until the
  period ends (`_first_refusal_in_period`). A cache outage drops only that
  second event.
- **Playground cache.** `backend/ee/onyx/server/tenants/usage_limit_cache.py`
  keeps each playground tenant's trial start and overrides. The control plane
  owns them; the data plane only caches them, like the billing cache: a miss
  reads one tenant from the control plane, and a failed read caches an empty
  value for 60 seconds so the control plane is not asked on every request. The
  trial start never changes, so each process also keeps it in memory. A sales
  raise is pushed to `POST /tenants/usage-limit-overrides` and applies at once.
  A playground override replaces the plan's amount.
- **Ingestion API.** On the playground, documents pushed to the ingestion API
  are checked against and counted toward the chunk limit, like connector
  indexing. On cloud they are not counted.
- **Overrides.** On cloud, each check finds the plan from the trial status and
  reads the tenant's override from the control plane
  (`backend/ee/onyx/server/tenant_usage_limits.py`, refreshed every 24 h). If
  there is no override, the policy's amount applies. An override replaces the
  amount. It is not added to it.

Checks run before the increment, so the
rejected request is not counted. Docprocessing increments
`UsageType.CHUNKS_INDEXED` after each batch, and a failed increment does not fail
indexing. Sandbox run time is recorded as `UsageType.SANDBOX_SECONDS` in every
deployment (`backend/onyx/server/features/sandbox/usage_metering.py`); no plan
limits it yet. LLM enrichment at indexing (contextual RAG and image summarization)
checks the global budget per batch
(`backend/onyx/indexing/indexing_pipeline.py:_partition_documents_blocked_by_llm_spend_limit`).
A document that needs a blocked enrichment becomes a per-document failure.

**Credential attribution.**
`backend/onyx/auth/users.py:_resolve_optional_user` records which credential
authenticated the request (session, JWT, PAT, API key or the OAuth
provider; stored usage rows of retired Craft PATs keep `CRAFT_PAT`) in `request.state.usage_credential`. `optional_user` copies it into
`CURRENT_USAGE_CREDENTIAL_CONTEXTVAR` for the usage recorder.

**Signup and invite limits.** These run only on cloud, and invite limits only for
trial tenants (`backend/onyx/server/manage/users.py`). The lifetime trial invite
cap is a Postgres row lock
(`backend/onyx/db/tenant_invite_counter.py:reserve_trial_invites`), and a
rejected reservation rolls back. The invite per-minute and per-day buckets are
cache keys. One cache lock for each tenant covers the check and the increment.
The limiter checks every bucket before it increments any, so a rejected request
uses no budget. The signup limiter increments first, so a
rejected signup attempt still counts.

---

## Contracts and traps

1. `every-entry-point-checks` **Every entry point that spends LLM budget must
   call the check itself.** A new route, task or in-process caller that drives an
   LLM call is unmetered until it calls
   `backend/onyx/server/query_and_chat/token_limit.py:check_token_rate_limits`.
   If an API key or PAT can reach it, it must also call
   `backend/onyx/server/api_key_usage.py:check_api_key_usage`. If it can use an
   Onyx-managed provider key, it must call
   `backend/onyx/server/usage_limits.py:check_llm_cost_limit_for_provider`.
   `backend/onyx/llm/factory.py:get_llm_for_persona` does not run the cost check,
   so its callers must. `get_default_utility_llm` runs it itself.
2. `budget-before-api-call-count` **Run the all-models budget check before
   `check_api_key_usage`.** `check_api_key_usage` increments the API-call counter
   when it runs. The order in `backend/onyx/server/features/search/api.py:search`
   keeps a request that the all-models limits reject from using an API call.
   The checks that need the model (`check_model_spend_limits` and
   `check_llm_cost_limit_for_provider`) run after the handler resolves the
   model, so a request that only they reject still uses an API call.
3. `rate-limited-shape` **The 429 shape is a client contract.**
   `backend/onyx/server/query_and_chat/token_limit.py:raise_rate_limited` sends `OnyxErrorCode.RATE_LIMITED` with `scope`,
   `reset_at` and `retry_after_seconds` in the body (passed as `OnyxError`
   `extra`) and a `Retry-After` header. A model budget adds `model`, the requested
   model's display name. A shared model budget also sets `shared_model_budget`.
   The chat client (`web/src/app/app/services/lib.tsx`) matches `error_code` and turns it
   into a usage banner with no retry. If you change the code or drop `reset_at`,
   it shows an opaque error. The HTTP limiters do not use this shape:
   `fastapi_limiter` sends a plain 429 with no `error_code`.
4. `any-rate-limit-exists-fast-path` **Keep the `any_rate_limit_exists` and
   `any_model_spend_limit_exists` fast paths, and keep them keyed by tenant.**
   (`backend/onyx/server/query_and_chat/token_limit.py:any_rate_limit_exists`)
   Most deployments have no budget. Without
   the cache, every chat message costs a query. Without the tenant key, one
   tenant's "no budgets" answer turns off enforcement for another tenant in the
   same worker. After a write, call `invalidate_any_rate_limit_exists_cache`.
   Other processes can lag by up to 60 s.
5. `token-budget-in-thousands` **`token_budget` is stored in thousands of
   tokens.** `backend/onyx/server/query_and_chat/token_limit.py:TOKEN_BUDGET_UNIT`
   scales it on read. The admin UI enters the same
   unit. A change to one side changes what every existing budget enforces.
6. `untraced-call-not-counted` **An LLM call outside a root trace is not
   counted.** It writes no `user_usage` row, so budgets miss it
   ([[observability#root-trace-required]]).
7. `budgets-lag-usage` **Budgets lag real usage by a few seconds.**
   `backend/onyx/tracing/processors/user_usage_processor.py` writes `user_usage`
   from tracing spans in batches, every 2 s or every 200 spans. Quick messages
   can pass a budget before earlier usage lands. A limit test must wait for the
   flush.
8. `shared-principals-global-only` **Shared principals get GLOBAL budgets only.**
   Anonymous users, service accounts and API-key users skip the group and
   per-user checks
   (`backend/ee/onyx/server/query_and_chat/token_limit.py:is_shared_spend_principal`). A service account carries traffic
   for many callers, such as every Slack user with no Onyx account, so a per-user
   budget would throttle them as one. A PAT resolves to its owner and gets all
   three scopes.
9. `one-usage-query-per-check` **Each check reads usage once, for every
   budget.** `usage_scope` takes the earliest period start and the union of the
   models over all budgets of the check, both units, and one
   `get_model_usage_buckets_since` query returns tokens and cents per day and
   model. Each budget sums its own models and unit, rounded to the 6 decimals
   usage is stored to
   (`backend/onyx/server/query_and_chat/token_limit.py:BudgetWindow.used`).
   Every budget resets at the end of its calendar period
   (`backend/onyx/db/user_usage.py:get_period_window_reset`).
10. `cost-cap-managed-keys-only` **The cloud cost cap applies only to
    providers on Onyx's credentials.**
    `backend/onyx/server/usage_limits.py:check_llm_cost_limit_for_provider`
    returns early when `is_onyx_managed_provider` is false. A tenant with its
    own key or credentials is exempt. Managed means one of Onyx's default API
    keys, or, on the playground only, Onyx's Vertex service account in
    `custom_config["vertex_credentials"]`. Every caller passes the provider type
    and `custom_config` with the key, or Vertex is never recognised.
11. `control-plane-failure-directions` **The two control-plane reads fail in
    opposite directions.** When the trial status cannot be read,
    `backend/ee/onyx/server/usage_limits.py:get_tenant_billing_plan` treats the
    tenant as a trial, which has the lower limits. `is_tenant_on_trial` and the
    sandbox fair-use tier both derive from that plan. The status is cached per tenant
    (`backend/ee/onyx/server/billing/billing_cache.py`), and
    [[billing#invalidate-billing-cache]] says which call clears it. When the
    override fetch fails and no earlier fetch succeeded,
    `backend/ee/onyx/server/tenant_usage_limits.py:get_tenant_usage_limit_overrides`
    returns no limit for every tenant, and it retries after 30 minutes. `DEV_MODE`
    also lifts every tenant limit.
12. `api-call-cap-skips-cookies` **`check_api_key_usage` does nothing for cookie
    sessions.** (`backend/onyx/server/api_key_usage.py:check_api_key_usage`) It counts only requests that carry an API key or PAT. Web UI
    traffic never touches `api_calls`.

---

## Decisions

- **The AI Gateway does not count toward the API-call cap.** A coding
  agent makes hundreds of gateway calls in one session. Whether those count
  toward the cloud cap is an open product decision. The gateway still checks
  token budgets, and the gateway also checks the managed-key cost cap.
- **The refusal sentence is written on the server, and names no date.** Five
  surfaces show the same text, so one function writes it; the web adds only the
  playground line and the way to sales, which depends on who reads it. The sentence says when the limit opens
  again in words ("when the next trial week starts"), so nobody reads a UTC
  date. `reset_at` and `Retry-After` are still sent for API clients, and the
  cloud token-budget banner keeps its countdown; a playground refusal shows
  none. Cloud's existing sentences are unchanged.
- **Refusal events are sent on the playground only.** Cloud's limits are not
  being tuned; the playground's are (ENG-4756), and the `usage_limit_entered`
  event is what decides whether a credit system is ever needed (plan decision
  L8).
- **Per-user limits skip service accounts and the anonymous user.** The
  Discord bot acts as one service account, and the Slack bot files a Slack
  user with no Onyx account under the one anonymous row, so counting those per
  user would stop a whole channel after one allowance. Their messages fall
  under the tenant's spend limit only, as the plan intends for sessions with no
  Onyx user. Anonymous access itself is off on the playground.
- **Vertex is metered on the playground only.** Onyx's Vertex credentials sit
  in `custom_config`, not `api_key`, so the key comparison never saw them, and
  tenant provisioning used to skip Vertex on the playground to keep its spend
  off an uncounted path. The playground now recognises those credentials and
  provisions Vertex; cloud's Vertex default provider stays uncounted, as it
  has been, so paying tenants see no change.
- **The data caps show their numbers; the chat limits do not.** Plan decision
  L4 keeps counts out of the chat so a visible count never contradicts the
  invisible spend ceiling. ENG-4480 makes the data caps the one kind an admin
  sees before hitting them, on the pages where things are added, so their
  notices and refusal sentences carry the number. The storage limit is the
  exception: it is spread over chat, projects and connectors, no one
  page owns it, so only its refusal sentence names it.
- **The playground's per-user limits are soft; the tenant inventory caps are
  strict.** A per-user check reads a count and reserves nothing, and the chat
  lock is per chat, not per user, so two of a user's turns that start together
  in different chats both pass with one message left and the user ends one
  over (101). A connector, by contrast, is created rarely and the sixth must
  never exist, so its cap is also enforced inside the pair's insert
  transaction, under a per-tenant advisory lock. The planned cap of two
  turns in flight per user bounds the answered messages there; refused queued
  questions add saved rows past it, but no answers. Images go a few over:
  image calls
  in one model step keep running in parallel. That is accepted: a trial user
  should see the tool make several images at once, the extra messages and
  images cost cents, and serialising a user's turns or reserving allowance
  first is not wanted.
- **The playground turns the recursive crawl off instead of capping pages.**
  A page cap needs the index crawl and the pruning crawl to stop at the same
  pages, and no crawl order guarantees that: the site changes between runs,
  scrolling finds links the pruning crawl does not, a failed fetch loses a
  page's links. A pruning list that misses indexed pages deletes them. The
  restriction removes the unbounded mode; a sitemap lists its pages, a single
  page is one, and the sitemap page limit bounds a sitemap. The limit refuses
  a larger sitemap instead of indexing its first pages: a refusal says what
  happened, and cutting the list would index a part the admin did not pick.
- **The storage limit is soft; the connector cap is strict.** A per-tenant
  lock would be held while the files are written to storage, up to seconds
  for a large batch, and every upload from the tenant would wait on it. The
  storage check takes no lock, so uploads at the same moment can each pass
  and end over the limit by up to the sum of their sizes, which costs
  little. The connector cap's lock covers one short database transaction.
- **Only EE can create a budget.** The admin router lives in the EE server code
  and mounts only in the EE app. CE enforcement can read a GLOBAL budget, but CE
  has no supported way to create one. The Community downgrade deletes every
  budget ([[billing]]).
- **Group pools never block across groups, and the largest group allowance
  wins.** A user in several groups should not be stopped by one team's pool while
  another team pays for them, and a group exists to lift its members' limits.
  The costs, documented for admins: joining a group can add a limit for a
  (model selection, period, unit) the user had none for. A group must set that
  bucket to lift the workspace default. If the user is in several groups,
  the group with the highest limit sets the user's budget.
- **Budgets read a rollup, not a live counter.** Budgets reuse the usage data
  that tracing already records. The cost of this choice is the short lag in
  [[#budgets-lag-usage]].

---

## Known issues

- **Craft's action calls are not counted.** Craft's sandbox reaches MCP
  servers and apps through its egress proxy, not `Tool.run`, so the
  playground's action call limit does not see them.
- **Some uploads never free storage.** Deleting a File connector deletes the
  files in its list, which frees them. A file removed from the list before
  (`files/update` drops it from the list and keeps it stored) and a Google
  Sites archive stay stored after their connector is deleted, so they keep
  counting against the playground's storage limit. The other way round, an
  image uploaded to a File connector stops counting once it is indexed:
  indexing saves it again under its id without the upload's sha256.
- **Web-search quota has no meter.** The MCP server's `search_web` and
  `open_urls` tools spend web-search provider quota that no check counts
  ([[mcp-server]]).
- **The signup and invite limiters fail open.** The invite limiter lets a
  request through on a cache error or a busy lock, and the signup limiter
  returns on any error. The Postgres lifetime invite cap still holds during a
  cache outage. The cache buckets stop the invite, remove and invite again cycle, which would send
  unlimited invite emails.
- **Auth rate limiting is off by default.** It needs both
  `RATE_LIMIT_MAX_REQUESTS` and `RATE_LIMIT_WINDOW_SECONDS`. A new self-hosted
  deployment has no IP throttle on login.

---

## Dependencies

- [[observability]]: the tracing pipeline writes `user_usage`, which budgets read.
- [[editions-and-gating]]: `fetch_versioned_implementation` selects the CE or EE
  check.
- [[multi-tenancy]]: every counter and the fast-path cache are tenant-scoped.
- [[llm-providers]]: `is_onyx_managed_provider` decides whether the cost cap
  applies.
- [[billing]]: the cached trial status that sets trial or paid limits.

---

## Recipes

- `add-llm-entry-point` **Add an LLM entry point.** Copy `backend/onyx/server/features/search/api.py:search`:
  `Depends(check_token_rate_limits)` before `Depends(check_api_key_usage)`
  ([[#budget-before-api-call-count]]), and `check_llm_cost_limit_for_provider`
  once the provider is known. Outside a route, call the checks inline, as the
  Slack bot does. List the current entry points with
  `git grep -n "check_token_rate_limits\|check_llm_cost_limit_for_provider" backend`.
- `add-budget-scope` **Add a budget scope.** Change the EE checks
  (`backend/ee/onyx/server/query_and_chat/token_limit.py:_check_spend_limits`),
  the card routes in `backend/ee/onyx/server/spending_limits/api.py` and the
  admin page (`web/src/views/admin/SpendingLimitsPage/`). A scope that names a group
  also goes in the `ck_token_rate_limit_group` check on `token_rate_limit`.
- `add-tenant-usage-type` **Add a tenant usage type.** Copy `UsageType.NON_STREAMING_API_CALLS`: add it to
  `backend/onyx/db/enums.py:UsageType` (the counter table needs no new column), the env
  defaults in `shared_configs/configs.py`, the override model
  `TenantUsageLimitOverrides`, and one `Allowance` line on each policy in
  `backend/onyx/server/usage_limits.py` that limits it. A type a cloud policy
  limits also goes in `_CLOUD_TYPES` in
  `backend/tests/unit/onyx/server/test_usage_limits.py`: the policy test fails
  until both cloud policies list exactly those types. A per-user type is a
  `DERIVED` allowance with `scope=LimitScope.USER`, its count under
  `backend/onyx/db/`, and its check passes `user_id`.
- `trip-budget-by-hand` **Trip a budget by hand.** Do this only on a
  disposable test workspace, and delete the limit afterwards. On an EE build,
  `POST /admin/spending-limits/workspace/pool/limits` with one DAILY limit of
  `cost_budget_cents: 0.001`; one chat message spends more. The POST adds a row
  and fails with `DUPLICATE_RESOURCE` if the card already has a DAILY
  all-models `BLOCK` limit with no threshold, so delete that row first. The
  card must be on: if it holds only disabled rows, the new row is disabled too,
  so turn the card on (`PATCH /admin/spending-limits/workspace/pool`). Send a
  message, wait 2 s for the usage flush, and send another. The second gets the
  429 and the banner. A token budget is at least 1,000 tokens, more than one short message.
- `investigate-limit-not-applied` **Investigate "my limit did not apply".** Check, in order: the entry point
  calls the check ([[#every-entry-point-checks]]); the call ran inside a root
  trace ([[#untraced-call-not-counted]]); the principal is not shared
  ([[#shared-principals-global-only]]); for a new budget, 60 s have passed
  ([[#any-rate-limit-exists-fast-path]]); on cloud, the override fetch succeeded
  ([[#control-plane-failure-directions]]).

---

## Verification

- Unit tests: `backend/tests/unit/onyx/server/test_usage_limits.py`,
  `backend/tests/unit/onyx/server/query_and_chat/`,
  `backend/tests/unit/ee/onyx/server/test_spending_limit_models.py`,
  `backend/tests/unit/onyx/server/manage/` and `backend/tests/unit/onyx/auth/`.
- Entry-point order: `backend/tests/external_dependency_unit/server/`.
- Resolution against real rows:
  `backend/tests/external_dependency_unit/ee/onyx/server/query_and_chat/test_spend_limit_resolution.py`.
- Admin API, a per-member model limit blocking chat, and group-manager gates:
  `backend/tests/integration/tests/spending_limits/` and
  `backend/tests/integration/tests/permissions/test_group_manager_agents.py`.
- End-to-end usage recording: `backend/tests/integration/tests/streaming_endpoints/`.
