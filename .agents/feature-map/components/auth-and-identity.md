# Auth and Identity

> Who is making a request. It covers every way a person or a machine proves
> identity, how a session lives and ends, the OAuth provider and outgoing action
> OAuth, the user lifecycle, and the SSRF guard for outbound fetches.

**Verified against:** `a4e97fcea1` (2026-10-29)
**Edition:** CE has password, Google, OIDC and SAML login, sessions, API keys,
PATs, the OAuth provider and action OAuth. EE adds SCIM, domain-verified SSO
routing and the cloud superuser. A second enabled SSO provider needs the
Enterprise tier.

---

## User experience

- **A person signing in** uses email and password, or a Google, OIDC or SAML
  button, as the admin configured. On Onyx Cloud one login page serves every
  workspace: the user types an email first, and the page shows the SSO buttons
  of the workspace the user belongs to. A new user goes to the workspace that
  verified their email domain. An unknown email gets the same answer as an
  email with no SSO, so the page cannot be used to find workspaces.
- **The first person to register** in a new deployment or workspace becomes its
  admin. Later signups may need an invite, an allowed email domain or a
  captcha. On Onyx Cloud a new workspace can need a sign-up link from Onyx;
  see "Sign-up codes" in [[multi-tenancy]].
- **A session ends** in a way the user can tell apart. With the default Redis
  session store, log out, an admin password reset and an expired session each
  show a "session ended" message with its reason. A password change signs out
  every other session and keeps the current one. Every password change or
  reset also revokes all of that user's PATs.
- **An anonymous visitor** can chat without an account when an admin turns
  this on ([[authorization#anonymous-stays-on-chat]]).
- **An admin** configures SSO providers, password rules and other security
  settings, creates service accounts with API keys, and connects an IdP through
  SCIM. What each person may do is set through groups ([[authorization]]).
- **A developer or script** sends a PAT or an API key as a bearer token. A PAT
  acts as its owner. An API key acts as its service account. A service account
  cannot sign in or reset a password; a forgot-password request for one gets
  the same answer as an unknown address
  (`db/enums.py:AccountType.allows_password_login`).
- **A third-party app, such as an MCP client,** sends the user to an Onyx
  consent page. After the user allows it, the app acts as that user. The user
  can see and disconnect these apps.
- **A user of a custom action** connects their own third-party account through
  OAuth. If an admin changes the action's OAuth settings while the user is
  connecting, the connection fails and the user starts again.

---

## Scope

This component owns identity: login flows and SSO provider rows, sessions and
their revocation, non-human credentials as identities (API keys with service
accounts, PATs, SCIM tokens), the OAuth provider (Onyx as authorization
server), outgoing OAuth for custom actions, the security settings store with
the SSRF protection level, the SSRF guard that every outbound fetch uses, and
user creation, activation and deletion.

Neighbours own:
- [[authorization]]: what an identity may do, PAT scope enforcement and group
  grants.
- [[multi-tenancy]]: the tenant of a request.
- [[access-control]]: which documents the user can retrieve.
- [[rate-and-usage-limits]]: signup, invite and auth-route rate limits.
- [[billing]]: seat counts and the Community downgrade that deletes API keys
  and turns off SCIM tokens.
- [[mcp-and-custom-tools]]: MCP credential resolution.
- [[mcp-server]]: the allowlist of routes that an OAuth-provider token may
  reach.
- [[editions-and-gating]]: tier checks.

---

## Architecture

**Identity resolution.** Every authenticated route depends on
`onyx/auth/users.py:optional_user`, through `current_user`,
`current_chat_accessible_user` or `require_permission`.
`_resolve_optional_user` tries the credentials in this order:

```
OAuth-provider bearer (onyx_oat_ prefix)    -> that grant's user; never falls back to the cookie
session cookie or mobile bearer             -> fastapi-users strategy (AUTH_BACKEND)
JWT bearer (if a JWT public key URL is set) -> _check_for_saml_and_jwt
PAT (USER type only)                        -> its owner; request.state.token_scopes = pat.scopes
API key                                     -> its SERVICE_ACCOUNT user, only if that user is active;
                                               a key with restrict_personas gets token_scopes = [write:chat]
```

**API key users.** An API key's service account has the address
`API_KEY__<name>@<uuid>onyxapikey.ai`. Test an address with
`db/api_key_email.py:is_api_key_email_address`, or in SQL with
`api_key_email_clause`. Both need the prefix and the domain. A check on the
domain alone also matches a person such as `user@notonyxapikey.ai`, and then
seat counts and reports disagree.

**API key chat scope.** `ApiKey.restrict_personas` with `api_key__persona`
holds a key to a list of agents, and `ApiKey.can_read_chat_history` decides
whether it can list and search its chats (`db/api_key.py:ApiKeyChatScope`).
Each key has its own service account, so code that has only the user looks
the scope up with `fetch_api_key_chat_scope`. `prepare_chat_turn` refuses an
agent outside the list or a session in a project, also on a session made
before the restriction; a queued message is checked after the turn takes it
from the queue, so the refusal is its error response. A restricted key's turn
is `ChatTurnSetup.search_only`: the agent's model, its internal search tool
with the organization's plugin hooks, and nothing else
(`chat/execution.py:construct_chat_tools`).
Its request `tool_options` are dropped, so request search filters cannot widen
the agent's knowledge. Restored agents of the turn get no agent, question or
scheduled task tools (`bind_run_store`, `build_chat_agent`). The
pending-messages route runs the same `ApiKeyChatScope` checks as a turn; a new
path that takes chat input must too. A key that keeps its history private
(`keeps_history_private`: restricted, or no chat history) gets no memories or
past-chat tools, `/me` shows it no memories, and the memory job skips its chats
(`users_with_recent_chats`, and again in `run_user_dream`). Only `can_read_chat_history` off makes
`get-user-chat-sessions` and `/chat/search` refuse it.

Each branch sets `request.state.usage_credential`, which usage limits and audit
read. `optional_user` then commits its read transaction, so a streamed chat
response does not hold the auth connection for minutes.

**Sessions.** `AUTH_BACKEND` selects Redis (default), Postgres or JWT
strategies in `onyx/auth/users.py`. A Redis session value records its own
expiry. Logout overwrites it with a tombstone
(`auth/session_tokens.py:build_session_tombstone_value`). The cookie lives a
grace period past the session, so a dead token still arrives and
`classify_session_token_value` can name the reason. With the Redis backend
only, a token whose value is missing or unreadable gets
`SESSION_UNRECOGNIZED`, and the response also expires the cookie, so the
browser stops sending it (`build_session_rejection_error`). When anonymous
access is on, the anonymous fallback expires that cookie the same way
(`clear_unrecognized_session_cookie`). The web client
(`web/src/lib/auth/hooks.ts:useSessionWatcher`) turns the `SESSION_*` 403
into the session-ended message.

**SSO.** `SSOProvider` rows hold the OIDC, Google and SAML settings. Login
routes load the row on each request (`server/oidc_multi.py`,
`server/saml_multi.py`), so a new provider needs no restart. SAML has one
callback for all providers and finds the provider from the response issuer
(`_resolve_saml_provider_by_issuer`). The callback only accepts a POST whose
`InResponseTo` names an AuthnRequest id the authorize route stored in the cache
backend, consumes the id, records the assertion id until it expires, parks the
validated login behind a one-time ticket and redirects to `/auth/saml/complete`,
a same-site GET that must carry the per-request login cookie the authorize
route set, so IdP-initiated sign-in, login CSRF and replays are refused. Cloud
discovery
(`server/sso_discovery.py:discover_sso_providers`) maps the email to a
workspace, by membership first and verified domain second, and returns a
short-lived signed workspace token that pins the next authorize call to that
tenant. Mobile SSO puts its parameters in the signed OAuth state and returns a
one-time PKCE-bound code to the app (`auth/mobile_sso/`, [[mobile-app]]).

The OAuth and OIDC callback routes in the web app use one helper to call the
backend and send the browser on
(`web/src/app/auth/ssoCallbackSS.ts:finishSsoCallback`).

On the playground, a Google sign-in can build a new workspace, and that takes
minutes. So the Google sign-in shows a progress page first:

1. When the sign-in starts, the backend adds a flag to the signed state
   (`onyx/auth/users.py:PROGRESS_PAGE_STATE_KEY`).
2. When Google sends the browser back, the callback route sees the flag. It
   keeps Google's code and state in a cookie for five minutes and sends the
   browser to `/auth/oauth/finishing`.
3. That page shows the progress screen and calls the callback route again. The
   route finishes the sign-in with the kept code and state.

The code and state wait in a cookie, not in the page URL, because analytics
records page URLs. Each sign-in gets its own cookie, so two tabs do not mix. If
the code and state are too long for a cookie, the sign-in skips the progress
page.

The custom login's token refresh
(`backend/ee/onyx/server/enterprise_settings/api.py:refresh_access_token`) sits
in the enterprise settings router, but it is an identity rule: `_caller_owns_subject`
binds the subject in the request body to the caller and to the current tenant
before `oauth_callback` runs.

**Magic link.** `MAGIC_LINK_ENABLED` mounts two public routes
(`onyx/server/auth/magic_link_api.py`) and `GET /auth/type` reports
`magic_link_enabled` when an email sender is configured too and SSO is not the
only way in. With "Disable Password Login & Signup" on, both routes refuse with
`MAGIC_LINK_USE_SSO` (`onyx/auth/magic_link.py:is_sso_only`), since a link would
get around the identity provider. The routes read the setting strictly and
answer 503 when the read fails, because the fallback defaults allow passwords
unless `PASSWORD_AUTH_ENABLED` pins them off. That env var
(`onyx/configs/app_configs.py`) pins the setting on single-tenant: it wins over
the stored override in `server/security/store.py:merge_with_env` and in the
fallback defaults, `env_pinned_active_fields` reports it so the PUT refuses edits
and the admin toggle is locked, and the no-SSO lockout check skips it.
The request route refuses an address on its domain alone: disposable or
disallowed domains, and free-mail on the playground. For every other address the
answer does not show whether it has an account, so nothing leaks before the
inbox is proven. It sends one email per address a minute, whoever asks, and
answers 429 in between. Redemption reads the security settings strictly too, so
a failed read cannot fall back to an allowlist that lets every domain in. The
link carries a random token. The cache keeps the token's hash and what the click
should do: the address, the `start_new_team` choice and the next URL
(`onyx/auth/magic_link.py`). A token works once and expires after 15 minutes
(`MAGIC_LINK_TTL_SECONDS`, a constant). The email never goes to the archive
copies (`EMAIL_ARCHIVE_BCC_ADDRESSES`), because the link is a credential. The
sign-in and sign-up pages ask for the link
(`web/src/app/auth/login/MagicLinkSignIn.tsx`); on multi-tenant it takes the
password form's place. On the playground, `GET /auth/type` reports `is_playground`;
with the link on, the login and sign-up pages are one card (`web/src/sections/auth/playground/`): Google and
the link beside a panel with the trial facts, its limits and the ways to run
Onyx long term. Below the `lg` breakpoint the panel hides and the form shows a
short facts line and the long-term links. The link opens a web page
(`web/src/app/auth/magic-link/MagicLinkRedeem.tsx`) that POSTs the token once,
so a mail scanner that fetches the link cannot use it up; it shows the
playground's join-or-new question itself. While the POST runs, the playground
page says the workspace is being set up, because a sign-up without a ready
tenant builds one inside the request
(`web/src/sections/auth/SignInProgress.tsx`). On the playground a gateway
timeout opens `PLAYGROUND_STILL_BUILDING` on `/auth/error` (`web/src/lib/auth/utils.ts:signInFailureCode`), because the
build goes on on the server. The request sets an HttpOnly cookie in
the asking browser and the record keeps its hash
(`onyx/auth/magic_link.py:opened_where_requested`). Redeeming in that browser
signs in at once; anywhere else the route answers `confirm_email` without using
the token, and needs the address the link went to. A wrong address uses the link
up (`MAGIC_LINK_WRONG_EMAIL`). Without this, a link forwarded to someone would
sign them in to the sender's account. The playground's join-or-new token is
marked `proven`, since only the page that passed the check receives it. Nothing
is created until the token is redeemed
(`onyx/auth/users.py:UserManager.magic_link_login`). Redeeming resolves the
tenant, runs the same gates as a password sign-up (invite-only, allowed domains,
the seat limit), then creates the user, verified, with a random password, or
signs the existing user in, and sets the session cookie. An account whose SSO
session has expired (`oidc_expiry`) is sent to SSO with `MAGIC_LINK_USE_SSO`. A
used or expired token is `MAGIC_LINK_INVALID`. The playground adds its sign-up
rules through EE hooks; see [[multi-tenancy]].

**Password recovery on Cloud.** A signed-out request has no workspace.
`UserManager.on_after_forgot_password` resolves the address owner's workspace
for email branding and audit events. It signs the workspace ID into the reset
token. `UserManager.reset_password` uses that signed ID to bind the user
database before FastAPI Users checks the password fingerprint and updates the
password. The browser may have a session for a different workspace.
`backend/tests/integration/multitenant_tests/test_password_recovery.py`
exercises both cases through a local SMTP inbox.

**First admin and email verification.** Without `REQUIRE_EMAIL_VERIFICATION`,
the first registered user joins the Admin group at registration
(`UserManager.on_after_register`). An email in the default admin list joins
Admin only once it is verified, in every mode: SSO accounts are verified at
creation, password accounts get admin in `UserManager.on_after_verify`. On
single-tenant with verification on (`onyx/auth/users.py:ADMIN_WAITS_FOR_VERIFICATION`),
an unverified registrant gets the Basic group and no access
(`double_check_user`). A verified user, at verification or at creation through
SSO or a magic link, gets admin when no other verified web-login admin exists
(`onyx/db/users.py:grant_admin_to_verified_user__no_commit`,
serialized by the group membership lock). Verification only adds Admin; it
does not change other group memberships. If that grant fails after the
account is verified, login retries it only while no account holds admin
access, active or not (`onyx/auth/users.py:grant_first_admin_if_missing`). Verification checks the allowed
email domains again with a strict settings read.

`POST /auth/verify` (`onyx/server/auth/verify_email_api.py`) needs the account
password next to the emailed token, so an address owner or a mail scanner that
opens the link cannot activate an account that somebody else registered. SSO,
SAML, JWT and magic link logins prove the address without the password. They
verify an existing account through `UserManager.claim_unverified_account`,
which first replaces its password and revokes its sessions when verification
is required.

**OAuth provider.** The routes mount only when `WEB_DOMAIN` is HTTPS, or HTTP on
a loopback host (`oauth_provider/config.py:OAUTH_PROVIDER_SETTINGS`). The
consent routes (`server/oauth_provider/api.py`) bind a pending request to one
user, tenant, login session and CSRF token. Any party can register a client
(dynamic registration or a client ID metadata document URL), so the consent
page marks every app as unverified and shows the redirect host. A new grant
keeps that host (`redirect_host`) for the connected apps list. Grants made
before the column existed keep NULL, and the list shows no host for them.
Grants and tokens live in the tenant schema; registered clients live in the
shared catalog on cloud.
Workspace membership is checked again at consent, on refresh
(`server/oauth_provider/provider.py:_with_authorized_refresh`) and on each
token use.

**Outgoing OAuth for actions.** `oauth/authorization_attempt.py` stores a
user-bound pending attempt, which the callback consumes before it calls the
provider. `oauth/protocol.py:build_authorization_url` builds the URL.
Configured extra parameters cannot override `state`, client identity, redirect
URI, scope or PKCE fields.

**Users that never logged in.** Doc sync and group sync create `User` rows for
unknown emails, so that access is ready at signup ([[permission-sync]]).

---

## Contracts and traps

1. `raw-credentials-hashed` **Raw credentials are shown once and stored only
   as hashes.** PATs (`auth/pat.py`), SCIM tokens
   (`ee/onyx/server/scim/auth.py`) and API keys (`ApiKey.hashed_api_key`) keep
   only a hash. Never log, cache or return a raw value after creation.
2. `logout-writes-tombstone` **Redis logout must write a tombstone.**
   `onyx/auth/users.py:TenantAwareRedisStrategy.destroy_token` and
   `onyx/auth/users.py:TenantAwareRedisStrategy.revoke_user_sessions`
   overwrite the key. Deleting it makes a sign-out look like a lost key.
   Postgres sessions delete the `AccessToken` row, so they cannot name a
   reason. JWT sessions cannot be revoked: logout and
   `UserManager.revoke_sessions` do nothing for them. Test every
   `AUTH_BACKEND` when you change session code.
3. `password-write-revokes-pats` **Password writes revoke PATs in the same
   commit.** `onyx/auth/users.py:UserManager._update` calls
   `db/pat.py:revoke_all_pats_for_user__no_commit`. API keys belong to
   service accounts and stay valid.
4. `outbound-fetch-uses-ssrf-guard` **Every fetch from the Onyx backend to a
   URL that an admin, a user or the LLM sets goes through the SSRF guard.** Use
   `utils/url.py:ssrf_safe_get` or `ssrf_safe_request`, which resolve DNS once
   and connect to the checked IP, so a rebinding DNS server cannot swap the
   target. A `requests` session that a client library builds gets the same
   guard on every request and redirect from `utils/url.py:mount_ssrf_guard`,
   which checks the addresses when it opens each connection. Behind a proxy it
   resolves the host once and sends the request to a checked address, with the
   original Host header and TLS name. It guards only the adapters the session
   has when it is called, so call it after the library mounts its adapters.
   A name that the policy allows but that does not resolve raises
   `requests.ConnectionError`, not `SSRFException`; a refused name is refused
   before any lookup. Behind a proxy that cannot open a tunnel to one checked
   address, it tries the next. An httpx client is
   `utils/url.py:SSRFGuardClient` or `SSRFGuardAsyncClient` (or the
   `SSRFGuardTransport` pair), which connect only to an address checked at
   connect time, on every redirect hop, with the same `localhost` and
   DNS-failure rules (`httpx.ConnectError`). Behind a proxy an http request
   goes to a checked IPv4 address; an https tunnel, or a host with only IPv6
   addresses, keeps the host name after its addresses are checked. An httpx2
   client (the MCP SDK uses httpx2) is `utils/url_httpx2.py:SSRFGuardAsyncClient`,
   a copy of the async guard with the same rules. Connectors with a
   configured server address use `connectors/outbound_http.py:connector_http_session`.
   The name `localhost` follows the loopback flags. Every policy and level
   refuses the floor in `_is_targeted_blocked_ip` and `is_always_blocked_hostname`:
   unspecified, link-local and cloud metadata addresses, the Kubernetes API
   service address (`CLUSTER_API_ADDRESSES`, from `KUBERNETES_SERVICE_HOST`), and
   the metadata and `kubernetes[.default[.svc...]]` names.
   A client that cannot use them checks the URL with
   `validate_outbound_http_url` before each request and after each redirect.
   A Playwright page calls `utils/playwright_fetch.py:install_ssrf_guard`
   before it navigates.
   Take the flags from the admin SSRF protection level:
   `backend/onyx/server/security/models.py:outbound_ssrf_params` for LLM-initiated and
   admin-endpoint paths, `connectors/outbound_http.py:connector_outbound_params`
   for connector URLs (the Web connector reads `connector_ssrf_enforced`).
   A connector checks its configured URL when it is built with
   `connectors/outbound_http.py:validate_connector_url`. A host that does not
   resolve passes it (`utils/url.py:HostnameResolutionError` is not a
   refusal) and fails later, at connect time.
   Custom tools and the server URLs of model, tracing and web search providers
   use `backend/onyx/server/security/models.py:configured_server_ssrf_params` instead: strict on
   multi-tenant, private hosts allowed on self-hosted, link-local always
   blocked. A provider SDK that cannot take a guarded client (litellm, the
   tracing SDKs, the voice clients) gets its URL checked on save and test with
   `validate_provider_base_url`. Most
   callers read the level with the default env fallback; only
   `sandbox_proxy/destination_policy.py` reads it strictly
   ([[#security-settings-strict-read]]). Admin-set identity URLs
   use `auth/sso_url_guard.py:validate_idp_url` and
   `validate_discovered_endpoints`; env-pinned URLs are trusted.
   `auth/jwt.py:verify_jwt_token` also throttles public-key refetches, because a
   caller can force one. List the current callers with
   `git grep -l 'ssrf_safe_\|SSRFGuard\|mount_ssrf_guard\|validate_outbound_http_url\|validate_provider_base_url\|connector_http_session\|validate_connector_url' backend`.
5. `user-auth-secret-signs-many` **`USER_AUTH_SECRET` signs many things.** It
   signs reset and verify tokens, OAuth state, the SSO workspace token,
   anonymous-user JWTs and the DNS proof for SSO domains
   (`ee/onyx/auth/sso_domain_verification.py:verification_record`).
   `onyx/auth/users.py:verify_user_auth_secret` refuses to start with an empty value unless
   `DEV_MODE` or `INTEGRATION_TESTS_MODE` is set. A rotation breaks every
   published domain proof, and
   `ee/onyx/auth/sso_domain_verification.py:revalidate_tenant_domains` drops those
   domains from SSO routing.
6. `scim-authenticates-token` **SCIM authenticates the token, not a user.**
   `ee/onyx/server/scim/auth.py:verify_scim_token` returns the `ScimToken` row
   and rejects an inactive token. Keep SCIM out of the `current_user` chain.
7. `oauth-provider-state` **OAuth-provider codes and consent requests are
   single-use, and each piece of state has one cache.**
   `oauth_provider/attempts.py:consume_authorization_code` and
   `consume_authorization_request` read with `getdel`; a two-step read and
   delete allows a second redemption. The same holds for action OAuth attempts.
   Only pre-sign-in state goes to `get_shared_cache_backend`: the pending
   request, which holds client fields only, and the first-tenant claim. Consent
   bindings and codes hold user data and go to the tenant's cache. A code key is
   a hash of the whole code, so a code with an edited tenant prefix misses.
   Never move a binding or a code to the shared cache. The protocol routes are
   in `TENANT_RESOLUTION_SKIP_PATHS`, so `token` and `revoke` in
   `server/oauth_provider/protocol.py` set `CURRENT_TENANT_ID_CONTEXTVAR` from
   the code or token before they touch storage. New storage access must too.
8. `sso-provider-name-is-link-key` **SSO provider names are link keys, and a
   delete must see every in-flight login.** The provider `name` is the URL path
   segment and the `oauth_name` on linked accounts, so
   `db/sso_provider.py:update_sso_provider` cannot change it. Delete removes the
   links, and on cloud the catalog copies
   (`ee/onyx/db/user_tenant_mapping.py:forget_oauth_identities`), so another
   provider can claim those accounts by email. An OIDC or Google login
   share-locks its provider row before each link write
   (`onyx/auth/users.py:UserManager._hold_sso_provider`). A delete then waits for
   in-flight logins and removes their links too, and a login whose provider is
   gone fails before it writes. A new link write path that skips the lock lets
   links survive a delete. The admin API refuses to disable the last enabled
   provider while password login is off
   (`server/manage/sso/api.py:_reject_disabling_last_sign_in`), refuses a
   disable that leaves no admin who can sign in
   (`server/manage/sso/api.py:_reject_stranding_every_admin`), and refuses to
   delete a provider that is enabled
   (`server/manage/sso/api.py:delete_sso_provider_endpoint`). Creating the
   first provider arms a KV flag. The first admin sign-in through any provider
   then turns password login off, unless an admin set it first
   (`server/security/store.py:apply_default_password_lockdown`). Every
   provider-backed login path calls
   `onyx/auth/users.py:apply_default_password_lockdown_on_sso_login`; a new
   path that skips it never applies the default. Env-credential Google login
   (`OAUTH_ENABLED`, `/auth/oauth`) has no provider and does not call it. A
   failed first create disarms the flag
   (`server/manage/sso/api.py:create_sso_provider_endpoint`). An admin save
   that turns password login off needs an enabled provider, and the admin who
   saves must have a link to one (`server/security/store.py:apply_patch`).
   A provider turn-off must not lock out the admin who makes it
   (`server/manage/sso/api.py:_reject_stranding_yourself`). These rules read
   `user_sign_in_method` (`onyx/db/sign_in_methods.py`), which has one row
   for each way that a user signed in: a PASSWORD that the user knows, each
   SSO provider (a foreign key to `sso_provider`; also SAML, which writes no
   `oauth_account` row; an `oauth_account` row points at its SSO row and
   goes with it), an
   EMAIL_LINK and a JWT. Each sign-in path writes its row. A password counts
   as a way in when password login is on and the user has a PASSWORD row: a
   provider link does not take a password away, and an account that a
   provider, a JWT or SAML created has a random one and no row. An admin
   lists a user's methods and removes a password or a provider, but not the
   last way in (`server/features/sign_in_methods/api.py`). An emailed link
   and a JWT are workspace settings: listed, not removable, and not a way in
   for these rules. The workspace
   email domain list governs sign-up and password sign-in
   (`onyx/auth/users.py:email_passes_workspace_domains`), not a sign-in
   through an SSO provider, which uses the provider's own list. A save cannot
   put a list in force that leaves out an acting admin who signs in with a
   password
   (`backend/onyx/server/security/store.py:_assert_email_domains_keep_acting_admin`). The page first
   shows the users who have only a password
   (`backend/onyx/server/security/api.py:get_password_login_handoff_endpoint`).
9. `sso-claim-windows-default-off` **Relinking and renamed-account claims stay
   closed unless an admin opens them.** A web-login user who already has a
   link, or who was renamed, cannot be claimed by an SSO login. The security
   settings `allow_same_provider_subject_relink` and
   `allow_renamed_account_claim` open these windows, because neither case
   proves the holder (`onyx/auth/users.py:UserManager.oauth_callback`). Both default
   to off in `server/security/store.py`. A disabled user is never linked.
10. `security-settings-strict-read` **Authorization decisions read security
    settings strictly.** `server/security/store.py:get_security_settings` falls
    back to env values when no tenant is set or the read fails, so the auth
    path survives a Postgres outage. A failed read never fills the cache. A
    security decision must pass `allow_fallback=False`, as
    `sandbox_proxy/destination_policy.py` does for the SSRF level. The default
    can silently apply env values for the tenant.
11. `action-oauth-config-fingerprint` **Integration OAuth rejects a callback
    after a configuration change.** The start stores
    `backend/onyx/integrations/oauth.py:_configuration_fingerprint`, and the
    callback compares it, so a change while authorization is pending fails and
    the user must start again. The old OAuth config routes are gone.
12. `seat-lock-on-user-write` **User creation and activation take the seat
    lock.** Call `onyx/auth/users.py:enforce_seat_limit_locked` on the session that
    writes the user, and `_invalidate_license_cache_after_seat_change` after a
    seat change ([[billing#seat-lock-before-write]],
    [[billing#two-seat-counts]]).
13. `logout-clears-craft-storage` **Logout clears chat panel and old Craft
    browser storage by prefix.** `web/src/lib/users/svc.ts:logout` removes
    every `sessionStorage` key that starts with `onyx:craft:`,
    `onyx:draft:craft:` or `onyx:chat:output-panel:v1:` (the chat's right panel
    width, `web/src/lib/chat/rightPanel.ts:CHAT_PANEL_STORAGE_PREFIX`),
    every `localStorage` key that starts with `onyx:draft:chat:` (the chat
    composer's drafts) and the tab's `onyx:unseen-runs:v1` (the sidebar's unseen runs,
    `web/src/lib/chat/runStatus.ts`). The Craft prefixes clear data that older
    versions saved. New per-user browser storage needs a prefix in that list, or
    it survives logout ([[chat-frontend]]).

---

## Known issues

- **User deletion fails while the user owns private skills**
  (`db/users.py:delete_user_from_db__no_commit`). The delete first moves the
  user's private integrations to the Organization library as NOT_AVAILABLE,
  with their shares, then refuses if "My uploads" still holds a plugin, and
  the `CONFLICT` body lists them. The delete dialog transfers all of them to
  one user through `POST /manage/admin/transfer-private-plugins`, then
  deletes. Published plugins stay with no author ([[skills#plugin-tables]]).
  A personal GitHub marketplace of the user is removed with its plugins
  (copies of the repository); `delete_user_from_db__no_commit` returns a
  `UserDeleteCleanup` that `finish_user_delete` runs after the commit
  ([[skills#github-marketplaces]]). The cleanup also deletes each GitHub push
  webhook with the GitHub authorization read before the delete, because the
  delete removes the user's GitHub connection.
- **Anonymous access can turn itself off.** `auth/users.py` reads
  `anonymous_user_enabled` from the same cache key as the settings store, and
  the key expires ([[chat-preferences]] Known issues).

---

## Dependencies

- [[multi-tenancy]]: the tenant decides which schema's `User`, provider and
  grant rows a login reads.
- [[authorization]]: `require_permission` gates the admin routes for SSO,
  security settings, API keys and SCIM.
- [[editions-and-gating]]: tier checks gate extra SSO providers and PAT
  scopes.
- [[billing]]: the seat limit on user creation and activation.

---

## Recipes

- `new-credential-type` **Add a credential type.** Copy the PAT path: a hashed table (`db/pat.py`),
  a branch in `_resolve_optional_user` that sets `usage_credential`, and a
  tenant prefix in `onyx/auth/utils.py:extract_tenant_from_auth_header` for
  cloud ([[multi-tenancy#tenant-from-auth-only]]). If it can carry scopes, set
  `request.state.token_scopes` and follow
  [[authorization#scoped-pat-fails-closed]].
- `new-security-setting` **Add a security setting.** Copy `allow_renamed_account_claim` through
  `backend/onyx/server/security/models.py` and `backend/onyx/server/security/store.py`; list the current
  settings in `SecuritySettings`. Read it with `allow_fallback=False` when it
  decides access ([[#security-settings-strict-read]]). The Security & Hardening
  page also edits workspace `Settings` fields (`invite_only_enabled`,
  `anonymous_user_enabled`, `query_history_type`,
  `maximum_chat_retention_days`) through `saveWorkspaceSettings`. Those are not
  `SecuritySettings`: they have no audit event, and only `query_history_type`
  has an env default (`ONYX_QUERY_HISTORY_TYPE`, read in
  `server/settings/store.py:load_settings` when no value is stored).
- `investigate-unexpected-signout` **Investigate "signed out unexpectedly".** Check `AUTH_BACKEND` first,
  because Postgres and JWT sessions keep no reason. With Redis, read the
  `detail` of the 403 that the browser received:
  `auth/session_tokens.py:classify_session_token_value` names the reason from
  the tombstone. No reason means the key was gone, which is not a logout
  ([[#logout-writes-tombstone]]).

---

## Verification

- Integration suites under `backend/tests/integration/tests/`: `auth/`,
  `api_key/`, `pat/`, `scim/`, `mobile_auth/`, `anonymous_user/`, `users/` and
  `mcp_oauth/`. Sessions, SSO and OAuth callbacks:
  `backend/tests/external_dependency_unit/auth/`. Web: `web/tests/e2e/auth/`.
- By hand, log out in one tab and act in another. The second tab must show the
  "signed out" reason.
