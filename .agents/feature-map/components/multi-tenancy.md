# Multi-Tenancy

> How one deployment serves many isolated workspaces. A tenant is a Postgres
> schema on a physical shard, and a context variable that must hold the right
> tenant in every session, thread and task that a request or job creates.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** Self-hosted runs one tenant, `POSTGRES_DEFAULT_SCHEMA`, with
`MULTI_TENANT` off. Schema per tenant, sharding, provisioning, tenant gating
and impersonation run only on cloud (`MULTI_TENANT=true`, EE).

---

## Callers

**Interface.** The tenant of the current request or task, read with
`shared_configs/contextvars.py:get_current_tenant_id`; the tenant-aware DB
sessions in `db/engine/sql_engine.py`; the tenant-prefixed Redis client
(`redis/redis_pool.py:get_redis_client`); the context-copying thread helpers in
`utils/threadpool_concurrency.py`; `TenantAwareTask` for Celery; and the two
Alembic trees.

**Who calls it.**
- Every developer who opens a DB session, a Redis client or a cache, starts a
  thread, executor or Celery task, or adds a table or a migration. On
  self-hosted a lost tenant passes silently, because the default schema is the
  only tenant; on cloud it raises `Tenant ID is not set` or the work does
  nothing.
- [[auth-and-identity]] issues the credentials the tenant is read from.
- [[background-jobs]] fans tasks out per tenant.
- [[document-index]] adds the tenant clause to every index query.
- [[rate-and-usage-limits]] keeps tenant-scoped counters.
- [[billing]] keeps the gated-tenant set that the tenant middleware reads.

**Contracts a caller must keep:** each contract below about where the tenant
comes from, a session, a thread, a task, a cache key, a table or a migration.

---

## Scope

This component owns tenant resolution, tenant-scoped sessions and Redis
clients, shard routing, the catalog tables in `public`, tenant provisioning and
schema builds, the two Alembic trees, cross-tenant support actions, and the
rules for carrying tenant context across threads and tasks.

Neighbours own:
- [[auth-and-identity]]: the credentials the tenant is read from, and the SSO
  workspace token.
- [[access-control]]: the ACL clause next to the tenant clause in the index
  filter.
- [[background-jobs]]: Celery apps and the beat scheduler that fans tasks out
  per tenant.
- [[billing]]: whether a tenant is gated, and the control-plane data behind it.
- [[editions-and-gating]]: CE and EE dispatch.

---

## Architecture

**An HTTP request.**

```
ee/onyx/server/middleware/tenant_tracking.py:tenant_id_middleware   (EE app, MULTI_TENANT only)
  _get_tenant_id_from_request, in this order:
    OAuth-provider token -> tenant in the token
    API key, PAT or SCIM token -> tenant in the token prefix
    Redis session (cookie or mobile bearer) -> tenant in the session value
    anonymous-user cookie -> tenant in its signed JWT (overrides a session)
    nothing -> None (no workspace)
  CURRENT_TENANT_ID_CONTEXTVAR.set(tenant); reset in finally
  gated-tenant check (Redis set) outside the allowed prefixes
tier_gate_middleware   registered first in ee/onyx/main.py:get_application, so it
                       is innermost and runs after the tenant is set
handler -> db/engine/sql_engine.py:get_session
  on Cloud, sync and async workspace sessions reject None and the catalog schema
  require_tenant_schema -> shard_routing.get_engine_for_tenant
  -> connection with schema_translate_map={None: tenant_id}
```

A workspace token selects a schema for credential verification. The middleware
limits concurrent schema checks because it has only a token prefix at this
point. The credential lookup in an existing schema authenticates
the caller. A signed anonymous cookie takes precedence over a Redis session.
The Redis strategy checks that the session belongs to the selected workspace
before it loads the user.
Paths in `TENANT_RESOLUTION_SKIP_PATHS`, such as health checks and OAuth
protocol routes, start without a workspace. FastAPI Users can construct a user
manager before login with an unbound session. User lookup and creation bind
a workspace session after resolving the workspace. Catalog operations use
`get_catalog_session`.
The tenant middleware is pure ASGI, so the tenant holds until a streamed body
and its background task end ([[streaming-protocol#pure-asgi-middleware]]).
[[billing]] owns the rules of the gated-tenant check in the same middleware
([[billing#failure-directions-differ]], [[billing#recovery-paths-reachable]]).

**Background work.** `background/celery/apps/app_base.py:TenantAwareTask`
reads the `tenant_id` kwarg, sets the context variable for the task body, and
sets it to `None` after. The `reset_tenant_id` postrun handler then sets it to
`POSTGRES_DEFAULT_SCHEMA`. The beat scheduler
(`background/celery/apps/beat.py:DynamicTenantScheduler`) makes one entry per
tenant for tenant tasks and one entry for cloud-wide tasks.

**Shards.** `db/engine/shard_routing.py:get_shard_for_tenant` checks the
`ONYX_DB_SHARD_OVERRIDES` map, then an in-process cache, then the
`public.tenant_shard` row. No row means the default shard. A Redis version
key tells every process to drop its cache when a tenant moves.

**Provisioning.** `ee/onyx/server/tenants/provisioning.py:get_or_provision_tenant`
takes a tenant from the `available_tenant` pool, or builds one. A periodic
task keeps the pool full
(`ee/onyx/background/celery/tasks/tenant_provisioning/tasks.py:check_available_tenants`).
`ee/onyx/server/tenants/schema_management.py:build_tenant_schema` clones a
stored SQL dump of the shard's template schema at the code's Alembic head
(`ee/onyx/db/tenant_snapshot.py:apply_snapshot`). The dump carries the
template's ciphertext, so key rotation re-stores it
(`ee/onyx/db/tenant_snapshot.py:refresh_template_snapshot`) after every clean
execute pass over the template, whether or not a row changed. It runs the migration chain
instead when no snapshot exists at that head, or when the schema already has
tables from a failed build. On the playground (`IS_PLAYGROUND`),
`ee/onyx/server/tenants/provisioning.py:check_playground_sign_up` refuses with a
`PLAYGROUND_*` code. It first checks the address itself, without the control
plane: a free-mail domain (gmail, proton and the like) gets
`PLAYGROUND_FREE_MAIL`
(`onyx/auth/free_mail_email_validator.py:is_free_mail_email`). The list is a
curated set in the code plus HubSpot's free-mail provider list, downloaded
through `onyx/auth/domain_blocklist.py:RemoteDomainBlocklist` (the same cache
the disposable-domain check in `onyx/auth/disposable_email_validator.py` uses:
hourly refresh in a background thread, conditional requests, SSRF-guarded fetch
with a 5 MB cap). The curated set answers while the first download runs. Then
it asks the control plane (`POST /sign-up-domain`) and refuses when the address
or its domain has used its access, or when a team from the domain has a running
trial and the person did not choose "start a new team" (`start_new_team`, a
value in the signed OAuth state; the playground has no password form). The web
shows one page per code on `/auth/error`
(`web/src/app/auth/error/AuthErrorContent.tsx`). A control plane that does not
answer refuses too (`PLAYGROUND_CHECK_FAILED`): no tenant without the rules.

**Playground daily cap.** After the rules, a new playground tenant takes one of
the day's slots (`ee/onyx/server/tenants/signup_cap.py:playground_signup_slot`):
an atomic increment of a per-UTC-day counter in the shared cache, taken before
the pool step so a tenant still being built counts. Past
`PLAYGROUND_DAILY_SIGNUP_CAP` the sign-up is refused with
`PLAYGROUND_SIGNUP_FULL`, after the slot's `on_refused` callback runs. A sign-up
that fails after taking a slot gives it back. The API server does not start on
the playground without a positive cap (`onyx/main.py:validate_playground_settings`).
A cache that does not answer lets the sign-up in. When the pool is empty the
tenant is built inside the request, and the build is logged when it passes 120 s.

**Email layout.** `onyx/email/layout/` builds the HTML and
plain text of an email from blocks
(`onyx/email/layout/blocks.py`: paragraphs, notes, buttons,
links, a stack of chips and a table of facts). The account emails in
`onyx/email/account.py` (invite, password reset, verification, magic link)
and the sales lead and licence emails use it too. The look is Jinja templates in
`onyx/email/layout/templates/`: one stylesheet in
`base.html.j2` that
`onyx/email/layout/layout.py:render_email` copies into each
element's `style` attribute with css_inline, and a kept block for dark mode and
the web font. Every colour and type size comes from
`onyx/email/layout/_tokens.py`, which the `py/email-tokens`
format in `web/lib/shared/style-dictionary.config.mjs` generates from the
design tokens; it is committed because the backend image has no Node, and the
`email-tokens-check` pre-commit hook and CI job fail when it is stale
(`bun run --cwd web/lib/shared build:tokens` rebuilds it). The footer
(`onyx/email/layout/footer.py`) gives the email's reason, Help
and Privacy links (`EMAIL_HELP_URL`, `EMAIL_PRIVACY_URL`) and the sender line
(`EMAIL_SENDER_IDENTITY`); `send_email` adds `EMAIL_REPLY_TO` when the caller
gives no Reply-To. The SMTP, SES and SendGrid senders are in
`onyx/email/transport.py`; each gets one `OutgoingEmail` with its Cc, archive
Bcc and attached files already chosen, and SMTP fails a send only when the
recipient's own address is refused. `backend/scripts/preview_emails.py` renders every lifecycle
email to HTML files with no database.

**Playground emails.** The texts are entries in
`ee/onyx/email/playground/catalog.py`, built from the generic email
definition (`onyx/email/definition.py`): an email is a subject,
a preheader, a heading, body blocks and the footer's reason sentence, and it
renders itself through the email layout with the branding from
`onyx/email/layout/branding.py:load_branding`. The trial nudges
say they are trial emails; the two emails to refused sign-ups say the address
asked to sign up; the others say a workspace was created with the address. Every email definition goes out through
`onyx/email/sender.py`: `send_required_email`, or `send_optional_email`, which
returns `opted_out` and sends nothing after the person unsubscribed; each refuses
an email whose `optional` flag says the other one. An
email marked `optional` (the four trial nudges and the founder feedback request)
carries an unsubscribe link and
the RFC 8058 one-click headers
(`onyx/email/unsubscribe.py`: a JWT with no expiry
that names the workspace and the person, signed with `USER_AUTH_SECRET` for its
own audience; no link when the secret is empty). The public route
`onyx/server/features/email/api.py` (`/email/unsubscribe?token=...`,
the token in the query string so the API's access log leaves it out; listed in
`PUBLIC_ENDPOINT_SPECS` and in `TENANT_RESOLUTION_SKIP_PATHS`, so the browser's
session and the workspace gates never apply; 60 requests an hour per
address) shows a confirm page on GET, because mail link scanners open every
link, and opts out on POST. The opt-out has its own key,
`KV_LIFECYCLE_EMAILS_OPT_OUT_KEY` (`onyx/email/opt_out.py`), apart from the sent
record that older workers rewrite, and the claim checks it under the person's lock. The engine
then skips optional emails; the trial-ending notices and sign-up emails keep
going. `send_email` sends no archive copy of an email with an unsubscribe
link, because the copy would carry the person's link.
A sign-up that builds its tenant sends "your workspace is ready". A refused sign-up is noted by
`ee/onyx/email/playground/signups.py:note_refused_signup`: the address
goes into the day's refused set and gets one "we got your request" email a day.
After a pool run that leaves tenants, the pool task sends
`CLOUD_PLAYGROUND_TELL_REFUSED_SIGNUPS` to the light worker
(`ee/onyx/background/celery/tasks/playground_emails/tasks.py`), which emails the
addresses refused on the two days before today that workspaces are available,
while today has room, up to 200 a run, and removes each address it told. An
address that has a workspace by now (`user_owns_a_tenant`) is removed without
an email. Sends
on a request never fail the request. `PLAYGROUND_EMAILS_ENABLED=false` stops
every playground email. Email sends time out after 30 seconds.

**Playground trial emails.** A per-tenant beat task on the light worker,
`ee/onyx/background/celery/tasks/playground_emails/tasks.py:playground_send_due_email`,
sends the workspace creator the trial email that is due now, from the
`EmailSequence` `ee/onyx/email/playground/trial.py:TRIAL_EMAILS`. Its
beat interval is 30 minutes, which cloud multiplies by the beat multiplier
(`CLOUD_BEAT_MULTIPLIER_DEFAULT`, 8), so it runs about every 4 hours. The trial from
the control plane is the period. The generic engine
(`onyx/email/lifecycle/engine.py`) picks it: an email's type
says how it is decided (`RangedEmail` by a day range in the period,
`ConditionedEmail` by a condition on the database, `RangedConditionedEmail` by
both), the first due email in the sequence's order wins, and a person gets at
most one email a day across all sequences. The record of what each person was
sent, with each sequence's next check, is in the workspace's key-value store
(`onyx/email/lifecycle/sent_record.py`), so most runs stop at
one read. The next check is kept under a key made from the sequence's name, its
email keys and the trial dates, so a record that finished a sequence gets the
emails added to it later, and a trial extension is looked at again. A failed
send clears the stored next checks. The nudges count days from the trial
start. The three ending emails count from the trial end (`BeforeEnd`,
`AfterEnd`), so a sales extension moves them, and their "Talk to sales" button
opens the sales panel. The beat entry has `skip_gated: False`, so the
trial-ended email reaches a tenant in its read-only week.
`LIFECYCLE_EMAIL_DAY_SECONDS` sets the length of a day, so a test of a
shortened trial gets every email.

**Control plane emails.** The control plane names an email and gives its facts in
`POST /control-plane/emails` (`ee/onyx/server/tenants/control_plane_api.py:email_router`,
`control_plane_email_dep`: a token with its own `email:send` scope, so a token for
the tenant routes cannot send email). The data plane writes, lays out and sends it
(`ee/onyx/email/control_plane/models.py` holds the three requests, told apart by
`key`; `ee/onyx/email/control_plane/catalog.py` the copy;
`ee/onyx/email/control_plane/sending.py:send` the handlers) and stores
nothing: whether an email went is the control plane's record. `founder_feedback`
goes to the person who created a workspace, as an optional email with the
`FOUNDER_CALENDAR_LINK` button, so it stops after an unsubscribe; the request has
no link. `license_expiry` goes to the person who registered a self-hosted license,
who has no workspace: the admins' license email with another footer reason.
`license_delivery` verifies the signed license, shows its facts, attaches it as
`onyx-license.lic` (`format_license_file`), copies the registrant and gets no
archive copy; `license_data` is in the Sentry scrubber's denylist. The reply is
`{"outcome": "sent" | "opted_out"}`; a failure is an HTTP error (404 unknown
workspace or person, 400 a license that does not verify, 503 email or the
calendar link not set, 502 a failed send), and the control plane treats a 5xx as
"ask again later".

**Sign-up codes.** When `CLOUD_SIGNUP_CODES` holds codes, a new tenant needs
one. `ee/onyx/server/tenants/provisioning.py:check_cloud_signup_code` refuses
with `CLOUD_SIGNUP_CODE_REQUIRED`, which has a page on `/auth/error`. It runs in
`get_or_provision_tenant` after the mapping lookup, so a member or an invited
user never needs a code, and a caller that passes no code can only resolve an
existing tenant. A sign-up link carries the code as `?signup_code=`. The proxy
(`web/src/proxy.ts:proxy`) stores it in a cookie
(`backend/onyx/configs/constants.py:SIGNUP_CODE_COOKIE_NAME`), because a sign-up
can leave the page for an IdP or an emailed link. Password sign-up and the OAuth
callback read the cookie (`onyx/auth/users.py:signup_code_from_request`), which
is `SameSite=Lax` so that it comes back with the IdP redirect. The magic link
copies it to its record when the link is requested, since the link can open in
another browser. `GET /auth/type` reports `signup_code_required` for the notice
on the sign-up page (`web/src/lib/auth/utils.ts:showsSignupCodeNotice`); the
check above is the only enforcement.

**Control plane registration.** After the schema and the `user_tenant_mapping`
row exist, `register_tenant_with_control_plane` calls `POST /tenants/create`
(skipped in `DEV_MODE`). A tenant with a mapping and no control plane row runs
with no billing, trial gating or decommission. So on any failure, signup calls
`rollback_tenant_provisioning`. It drops the schema (a pool tenant is dropped,
not put back), the mappings, any `available_tenant` row and the shard
placement, so a retry provisions a new tenant. A control plane 409 (the email
already owns a Cloud tenant) becomes `CONFLICT`; any other failure becomes
`INTERNAL_ERROR`. Each failure logs at ERROR with the stable text in
`CONTROL_PLANE_REGISTRATION_FAILED_LOG`, which alerts match.

**Decommission (Cloud).** The control plane selects idle gated tenants and
calls `POST /tenants/decommission` (`control_plane_decommission_dep`, JWT scope
`tenant:decommission`). `ee/onyx/server/tenants/decommission.py:check_decommission_eligibility`
refuses a tenant with no schema, a tenant not in the `gated_tenants` set (read
from the cache primary, not the replica), or a tenant with a user chat message
or Craft session in the last `TENANT_DECOMMISSION_IDLE_DAYS`. Connectors do not
block deletion. `dry_run` only reports and does not touch the search index.
Otherwise
`ee/onyx/background/celery/tasks/tenant_decommission/tasks.py:decommission_tenant`
runs on the monitoring queue. It checks again, and checks gating again before
each destructive step. First it deletes the tenant's chunks from every index
its `search_settings` rows name (`delete_tenant_index_data`, which calls
`onyx/document_index/opensearch/index_reclaim.py:reclaim_index_data` with a
multitenant `TenantState`, for 60 s per run). While chunks remain, the schema
stays and the task runs again in 30 s, for 1000 runs or 3 days at most. Then it
drops the schema on every shard (with a lock timeout), which removes the
connector and document rows without the per-document deletion path. It deletes
the `user_tenant_mapping` and `tenant_shard` rows, and calls the control plane
`DELETE /tenants/delete`. A failed step runs the task again in 10 minutes, for
3 days at most; a run after the schema drop continues from the catalog rows.
The tenant's cache keys and file store objects stay. A restored tenant must
index its connectors again. Chat retention can delete old messages, so a tenant that once used the
product can look never-used. This is accepted because a gated tenant cannot
make new activity. The manual scripts in `backend/scripts/tenant_cleanup` use
the same functions.

**Playground tenant delete.** Once a playground trial is over, the control plane
calls `POST /tenants/data-delete`
(`ee/onyx/server/tenants/control_plane_api.py:report_and_queue_tenant_delete`)
every hour until the report says `deleted`.
`ee/onyx/server/tenants/tenant_delete.py:count_tenant_data` counts what the
tenant still has: its chunks in every `danswer_chunk*` index
(`onyx/document_index/opensearch/tenant_chunks.py`), its objects under
`{S3_FILE_STORE_PREFIX}/{tenant_id}/`, its cache keys, the shards whose database
still has its schema (`db/engine/tenant_utils.py:get_shards_holding_schema`,
read from each database, not from `tenant_shard`) and its rows in the catalog
tables (`ee/onyx/db/tenant_catalog.py`).

When something is left, the route queues the `delete_tenant_data` task on the
`tenant_delete` queue (light worker,
`ee/onyx/background/celery/tasks/tenant_delete/tasks.py`), unless a queued
marker says one is already queued. The route and the task refuse (`refused`,
with a reason) outside the playground, a tenant that is not gated, and a tenant
with an unfinished index attempt updated within the last hour
(`ee/onyx/server/tenants/tenant_delete.py:check_delete_allowed`). The template
schemas and `tenant_dev` are rejected as ids
(`ee/onyx/server/tenants/tenant_delete.py:is_deletable_tenant_id`).

Before the first store is touched, the task adds the tenant to the deleting
set (`ee/onyx/server/tenants/deleting_tenants.py`), which the cloud beat
fan-out skips; the tenant leaves it once its schema is gone. The task deletes
chunks and objects (each within a time budget), cache keys, and its members of
the shared non-paying sandbox set
(`onyx/server/features/sandbox/fair_use.py:remove_tenant_from_non_paying`).
Reconcile unindexes its node placements. Only when no chunk is left, and after
the guard passes again, it drops the schema on every shard and deletes the
catalog rows under one global lock, so one drop runs at a time. Its locks and
the markers live in the `cloud` cache namespace, because the task empties the
tenant's own.

Cloud removes tenants through the decommission above, a separate path.
ENG-4890 tracks merging the two once the playground is live and Cloud is scaled
down.

**Magic link on the playground.** The playground has no password form, so it
signs people in with Google or with a link sent by email. The link itself is in
[[auth-and-identity]] (`onyx/server/auth/magic_link_api.py`). Two playground
rules ride along through EE hooks in `ee/onyx/server/tenants/provisioning.py`.
`check_playground_address` refuses a free-mail address before any email goes
out, since that is a fact about the domain, not about anyone's account. For
every other eligible address the answer does not show whether it has an account;
the sign-up rules above run when the link is redeemed, through
`get_or_provision_tenant`. `is_team_choice_refusal` names the one refusal with a
question, a running trial from the domain: the redeem route answers
`team_choice` with a fresh token that carries "start a new team", so the
question costs no second email.

**Playground trial.** The control plane owns each playground tenant's trial
dates and sends `trial_start`, `trial_end` and `delete_at` (the end of the
read-only week) in its per-tenant feed
(`GET /tenants/{id}/usage-limit-overrides`), cached by
`ee/onyx/server/tenants/usage_limit_cache.py`; the start is kept in memory,
the end and the delete date are read from the shared entry each time because a
sales extension moves them. `/settings` reports both to every user (None while
the control plane cannot be read) and which "Talk to sales" choices the deployment offers
(`PLAYGROUND_SALES_CAL_LINK`, `PLAYGROUND_SALES_EMAIL`), both from
`onyx/server/features/playground_trial/trial_settings.py`. An admin's "Talk to
sales" lead (`POST /playground/trial/talk-to-sales`, `onyx/server/features/playground_trial/api.py`,
five an hour per admin) is emailed to `PLAYGROUND_SALES_EMAIL` with the message,
the onboarding answers, the days left and the workspace's usage
(`onyx/server/features/playground_trial/lead.py`); replies go to the admin.
On the web, `usePlaygroundTrial` (`web/src/lib/playground-trial/`) turns the end
into days left and a phase (urgent from three days left), and
`web/src/layouts/chromes/ChromeHeaderEnd.tsx` shows it at the end of the page
header (`web/src/sections/playground-trial/`); both chromes render the header on
every page while it has items. For an admin it also holds Talk to sales, which
opens the app-wide panel (`SalesPanelProvider` in `web/src/providers/AppProvider.tsx`,
an end-side Opal `Modal`); `?talk-to-sales=<source>` opens it from a link.
The panel offers a call on the cal.com booking page (`PLAYGROUND_SALES_CAL_LINK`,
loaded by `web/src/lib/calcom/embed.ts`; the strict CSP in `web/src/proxy.ts`
allows `app.cal.com`) and a question by email (`PLAYGROUND_SALES_EMAIL`); a booked
call also sends a lead when sales email is set.
`useSalesHandoff` (`web/src/lib/playground-sales/`) is how any surface hands off to
sales: an admin opens the panel when the deployment offers a call or email, a
member reads "Contact your admin.", and off the playground, or with neither
choice set up for an admin, there is no handoff. The server's playground sentences state the
fact only; the web adds the handoff. A surface with room for a control (the caps
notice, a restricted feature's notice, the chat limit banner, a refusal toast,
the invite modal)
gives an admin the Talk to sales button and a member the sentence; a tooltip
ends with the sentence. `usePlaygroundRefusalToast` shows a refused request
(`policy: "playground"` or `PLAYGROUND_RESTRICTED`) that way. A new surface
calls the hook with its own `SALES_SOURCES` entry, which the lead email shows as
"Opened from".

**Read-only week.** For the seven days between the end of a playground trial
and the deletion of its data, the control plane sends `READ_ONLY`
(`application_status`, `POST /tenants/product-gating`); the data plane keeps
such tenants in the `read_only_tenants` Redis set beside `gated_tenants`
(`ee/onyx/server/tenants/product_gating.py`; a tenant is in at most one).
`tenant_id_middleware` lets a read-only tenant's `GET`, `HEAD` and `OPTIONS`
through and refuses every other method with `TRIAL_READ_ONLY` (403,
`policy: "playground"`), except the paths in `READ_ONLY_ALLOWED_WRITES`
(`ee/onyx/configs/multi_tenant_gating_config.py`: sign-in, health, Talk to
sales, the admin document explorer). GET routes that write, the OAuth
callbacks, are refused too (`READ_ONLY_REFUSED_READS`). The rule is by method,
so a route added later is covered; reads do no lookup. Nothing runs for the
tenant in the background: the cloud beat fan-out skips `get_paused_tenants()`
(gated or read-only) except for the cleanup entries with `skip_gated: False`,
the Discord bot drops the tenant, and the Slack bot answers with a read-only
notice. On the web, `usePlaygroundReadOnly` (`web/src/lib/playground-trial/`)
reads `application_status`; both chromes put the page in
`PlaygroundReadOnlyRegion` (`web/src/sections/playground-trial/`), an Opal
`ReadOnlyRegion` in its `readable` mode: Opal input fields turn off (search
stays on); text, links, buttons, tabs and scrolling work, and the server
refuses any change a button sends. Chats, new sessions, agents' chats and
projects are exempt, and the composer locks itself with the reason. A refused
change shows the refusal toast with the way to sales. At day 21 the control
plane gates the tenant before the delete.

**Playground onboarding.** The workspace creator's answers live in one KV record
per tenant (`onyx/server/features/playground_onboarding/`, key
`playground_onboarding`), not on the user, since the use case is the company's.
`on_after_register` seeds it for the first user of a playground tenant, so a
tenant made before the feature has no record and no onboarding; a failed seed
is logged and does not fail the sign-up. Admin routes under
`/playground/onboarding` read it (GET never writes); only the creator
(`owner_user_id`) sets answers and the step (PATCH) and looks up the company
once (`POST /company-lookup`). The EE hook `fetch_company_info` asks the control
plane's `/company-info` with a 5 s timeout and returns None on any failure, so
the web asks for the industry instead. Writers and GET hold a lock and read
Postgres, so an unlocked cache refill cannot bring back an older record; the
lookup has its own lock, so it runs once without blocking answers. The web asks role,
team size, use case and industry in a full-screen dialog over `/app`
(`web/src/sections/playground-onboarding/PlaygroundOnboardingGate.tsx`), only
for the creator. The source step uploads files in place, with `submitFiles`
as the File add page does, and offers the tools that fit the use case; those
send the creator to the admin add pages with `?return_to=/app`; the catalog passes `return_to` on, and the add page
goes back there once the connector is added (the federated setup too; the Google sign-in keeps it in a `connector_return_to_<route>` cookie, which the callback route passes on). A
connector, indexed or federated, then moves the step to `indexing`, once by
itself and again with "Continue". Without one, "I'll do this later" ends
onboarding with `source_skipped`. The `indexing` step polls the connector
list while connector pairs exist and none has a successful run yet; a federated
source has no pair, so the step shows no indexing line and nothing polls; "Go to chat" sets the step to `done` at any
time, which ends onboarding. It starts the
company lookup when it opens, so the industry step can ask "Is this your
company?"; with no company, or a failed lookup, it shows the industry list. `use_case_for` in
`onyx/server/features/suggested_questions/store.py` reads the record.
Once onboarding is done, the creator's Chats panel shows a getting-started card
(`web/src/sections/playground-onboarding/GettingStartedCard.tsx`, mounted in
`web/src/sections/sidebar/AppSidebar.tsx`). `GET /playground/onboarding/checklist`
(creator only) computes each step from what exists now.
`backend/onyx/server/features/playground_onboarding/checklist.py` assembles it
from `backend/onyx/db/playground_checklist.py` and the connector, federated
source, agent and invite lookups. The steps: a connector or federated source, a sent question, a
published file, a custom agent, a scheduled task, and an invite or a second
active user. Deleted evidence un-ticks its step. Nothing is stored. The file step
shows only while `sandbox_tools_available()` is true. Before the first question,
while an added connector that can run waits for its first index and none has
finished one, the status says `still_indexing`
and the card offers the agent.
Once all steps are done, "Hide" sets `checklist_hidden` on the record, and the card
never shows again, whatever is deleted later.

**Two Alembic trees.** `backend/alembic/` migrates the tenant tables
(`db/models.py:Base`) once per tenant schema. `backend/alembic_tenants/`
migrates only the catalog tables (`PublicBase`) in `public`.

---

## Contracts and traps

1. `tenant-aware-session` **Every DB session comes from a tenant-aware
   helper.** Use `get_session`,
   `db/engine/sql_engine.py:get_session_with_current_tenant`,
   `get_session_with_tenant` or the async versions. A bare
   `Session(bind=engine)` skips the schema map and the shard.
   `db/engine/sql_engine.py:get_catalog_session` is the one helper pinned to `public`, for catalog
   tables only.
2. `tenant-from-auth-only` **The request's tenant comes from authenticated
   context, never from client input.** Some routes take a tenant id in the
   body, such as the control-plane routes behind `control_plane_dep`
   (`ee/onyx/server/tenants/control_plane_api.py`) and the request to join a
   workspace (`ee/onyx/server/tenants/user_invitations_api.py`).
   They name a target and never set the request's own tenant from it.
   `db/engine/sql_engine.py:is_valid_schema_name` and
   `db/engine/tenant_utils.py:TENANT_ID_PATTERN` check every tenant id before
   it becomes a schema name, because a schema name cannot be a SQL parameter.
   `ee/onyx/server/tenants/schema_management.py:drop_schema` checks `validate_tenant_id` for this
   reason.
3. `threads-copy-context` **A new thread does not inherit the tenant.** A raw
   `Thread`, `ThreadPoolExecutor.submit` or `loop.run_in_executor` starts with
   the context variable's default: `None` on cloud, `POSTGRES_DEFAULT_SCHEMA`
   on self-hosted. So the bug shows only on cloud. Use the helpers in
   `utils/threadpool_concurrency.py`, such as
   `run_functions_tuples_in_parallel` and `start_thread_with_context`, which
   copy the context. Or set the variable at the top of the thread and reset it
   in `finally`. `asyncio.create_task` and `asyncio.to_thread` copy the
   context, so they need nothing more. A long-lived daemon thread that serves
   one tenant can set the variable once
   (`background/periodic_poller.py:_poller_loop`). Copy the context once for
   each thread: one `Context` object cannot be entered by two threads at once.
   `agents/runtime.py:Run._start_execution` passes a fresh copy of the
   context captured at start each time a run thread starts.
4. `celery-task-tenant-kwarg` **Every tenant-scoped Celery task needs a
   `tenant_id` kwarg.**
   `background/celery/apps/app_base.py:TenantAwareTask` falls back to `POSTGRES_DEFAULT_SCHEMA` when it is
   missing. On cloud that schema has no tenant data, so the task fails or does
   nothing, with no error that names the cause. Beat adds the kwarg to each
   per-tenant entry; a direct send must pass it. Cloud-wide beat entries
   (`backend/onyx/background/celery/tasks/beat_schedule.py:get_cloud_tasks_to_schedule`)
   carry no tenant on purpose.
5. `read-tenant-with-getter` **Read the tenant with `get_current_tenant_id()`,
   not the raw variable.** `shared_configs/contextvars.py:get_current_tenant_id`
   raises on cloud when the tenant is unset, so a lost context fails loudly.
   Do not treat `None` from `.get()` as a schema.
6. `tenant-in-cache-keys` **A tenant-scoped cache or Redis key needs the
   tenant; a cross-tenant key uses the shared client.**
   `redis/redis_pool.py:get_redis_client` returns a `TenantRedisClient` that
   prefixes every key (`redis/tenant_redis_client.py:_prefix_key`).
   `cache/factory.py:get_shared_cache_backend` is cross-tenant;
   use them only for data or coordination that spans tenants, such as the
   locks in `cache/locks.py`. A module-level
   `lru_cache` or dict that holds tenant data must include the tenant in its
   key ([[rate-and-usage-limits#any-rate-limit-exists-fast-path]] is an
   example).
7. `one-alembic-tree` **A table belongs to one Alembic tree.** A per-tenant
   table inherits `Base` and goes in `alembic/`. A table that exists once
   inherits `PublicBase` and goes in `alembic_tenants/`. The wrong tree means
   the table is never created, or is copied into every tenant schema.
8. `pin-search-path` **Pin `search_path` per transaction in tenant
   migrations.** Cloud reaches Postgres through PgBouncer in transaction
   pooling. After a migration commits mid-run, the next transaction can use
   another server connection. `alembic/env.py` calls
   `db/engine/migration_search_path.py:pin_search_path_per_transaction`, which
   starts each transaction with `SET LOCAL search_path`. A one-time `SET` would
   send later DDL to the wrong schema while `alembic_version` records success.
9. `snapshot-skips-migrations` **A new tenant may not run your migration.**
   Provisioning clones the template snapshot, which holds the template's tables
   and rows, not the migration chain. A migration whose effect is outside its
   own schema, such as Redis keys, files or catalog rows, does not reach
   tenants built from a snapshot. Rows a migration inserts must be the same on
   every schema.
   `ee/onyx/db/tenant_snapshot.py:check_snapshot_parity` compares a snapshot
   with a migrated schema.
10. `shard-routing-fails-closed` **Shard routing fails closed.**
    `get_shard_for_tenant` raises `ShardConfigurationError` when the catalog
    names an unknown shard, and `ShardLookupError` when it cannot read the
    catalog. A fallback to the default shard would send a moved tenant's writes
    to its old database.
11. `index-tenant-clause` **Never drop the tenant clause from the index
    filter.** `document_index/opensearch/search.py` adds a `tenant_id` term
    when `tenant_state.multitenant` is true. Single-tenant indices have no
    `tenant_id` field.
12. `cross-tenant-audit` **Cross-tenant actions use a separate context
    variable and an audit event.**
    `ee/onyx/server/tenants/admin_api.py:impersonate_user` needs
    `current_cloud_superuser`, sets `SESSION_TENANT_OVERRIDE_CONTEXTVAR` only
    while it issues the session, and calls `emit_audit_event` on success and
    failure. A new cross-tenant capability needs both.

---

## Decisions

- **Schema per tenant, not a tenant column.** Every query is scoped by the
  connection's schema map, so a query that forgets a filter cannot read
  another tenant. The cost is one migration run per tenant, which the snapshot
  clone and the parallel runner reduce.
- **Raise on a missing tenant.** On cloud, the context variable defaults to
  `None` and the getter raises, so a lost context is an error, not a read of
  the default schema.

---

## Known issues

- **A valid anonymous-user cookie overrides a session** in
  `_get_tenant_id_from_request`. A signed-in user who still holds an anonymous
  cookie for another workspace resolves to that workspace's schema. It is not
  confirmed whether this is intended.
- **The model server trusts a plain tenant header.**
  `utils/middleware.py:tenant_header_middleware` sets the tenant from
  `X-Onyx-Tenant-ID` with no check. Only `backend/model_server/main.py` uses
  it, and no model-server code reads the tenant. It is safe only while the
  model server stays internal, which the code cannot show. Do not add it to
  the API server, or tenant-scoped data access to the model server, without a
  security review.
- **Cloud-only code has thin local coverage.** Local dev and most CI run with
  `MULTI_TENANT` off. Gating, sharding, per-tenant beat entries and other
  `MULTI_TENANT` branches run only in `backend/tests/integration/multitenant_tests/`
  or on cloud. Use `git grep -n MULTI_TENANT` to find the branches a change
  touches.

---

## Dependencies

- [[auth-and-identity]]: tenant resolution reads the credentials it issues.
- [[background-jobs]]: `TenantAwareTask` and the beat fan-out.
- [[editions-and-gating]]: the tenant middleware and provisioning are EE.

---

## Recipes

- `new-table` **Add a table.** Decide `Base` or `PublicBase`, and use the matching Alembic
  tree ([[#one-alembic-tree]]). Copy `db/models.py:TenantShard` for a catalog
  table; list the catalog tables with `git grep -n "(PublicBase)"`.
- `new-thread` **Add a thread or executor.** Use a helper from
  `utils/threadpool_concurrency.py` ([[#threads-copy-context]]); list the
  call sites with `git grep -n run_functions_tuples_in_parallel`.
- `new-celery-task` **Add a Celery task.** Pass `tenant_id` in kwargs, and decide whether beat
  needs a per-tenant or a cloud-wide entry ([[background-jobs]]).
- `new-cross-tenant-action` **Add a cross-tenant admin action.** Copy `impersonate_user`
  ([[#cross-tenant-audit]]).
- `reproduce-multi-tenant-locally` **Reproduce a multi-tenant bug locally.** No switch turns a running local
  dev stack into multi-tenant mode. Copy the `multitenant-tests` job in
  `.github/workflows/pr-integration-tests.yml`: start only the infrastructure
  containers, then run the code with `MULTI_TENANT=true` and `AUTH_TYPE=cloud`.
  Use `backend/tests/integration/common_utils/managers/tenant.py` to create
  tenants.
- `investigate-tenant-not-set` **Investigate "Tenant ID is not set".** The error carries a stack trace. Find
  the first frame that runs in a new thread, executor or task, and check that
  it copies the context or receives `tenant_id`.

---

## Verification

- Integration: `backend/tests/integration/multitenant_tests/` and
  `backend/tests/integration/tests/migrations/`.
- Unit: `backend/tests/unit/onyx/db/engine/` and
  `backend/tests/unit/ee/onyx/server/middleware/`.
- External dependencies: `backend/tests/external_dependency_unit/redis/` and
  `backend/tests/external_dependency_unit/db/`.
- The isolation check: index a document in tenant A and confirm it never
  appears in tenant B's search, chat citations or `/api/search`.
