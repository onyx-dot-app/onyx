# MCP and Custom Tools

> Onyx as an MCP client to servers that an admin connects, and the OpenAPI
> custom tools that an admin describes with a schema: how they become `Tool`
> rows, how their credentials are stored and resolved, and how one call
> succeeds or fails.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE. An integration holds its own access rule; a plugin gives no access to it.

---

## User experience

- **An admin connects an MCP server.** Onyx probes the URL without
  credentials and reports whether the server is open, asks for OAuth, asks for
  some other credential, or cannot be reached. The admin then picks none, a
  shared or per-user API token, per-user OAuth, or pass-through of the user's
  Onyx login token. A server with no sign-in is asked for its tools before
  Onyx saves anything; if the server cannot be reached, the admin sees the
  error and nothing is saved. A server with a sign-in is saved with no
  actions, and the admin refreshes the actions after the sign-in. When a
  server refuses a tool list or a connection test with a reason (a JSON-RPC
  error, a JSON error body or a WWW-Authenticate `error_description`), the
  error shows that reason as plain text of at most 300 characters
  (`server/features/mcp/client.py:server_message`, added by
  `integrations/service.py:_reaching`); with no reason it says "Could not
  reach" the server. An OAuth sign-in that the server refuses does not
  connect: the callback page shows the reason and tells an admin to fix the
  setup, or a member to ask the admin. A URL that SSRF protection blocks fails with a hint that names the
  SSRF Protection level that allows it, or says that no level does.
  The admin can turn on `sends_chat_file_ids` (API only for now). Then each
  tool call in a chat carries the chat session ID and the chat's files in the
  MCP `_meta` under `onyx`; a call outside a chat has no `onyx` key. The
  server fetches a file from `GET /api/chat/sessions/{id}/files/{file_id}` on
  the public host with the user's PAT or an API key with
  `read:mcp_chat_files` (see [File Store](file-store-and-user-files.md)).
- **The model moves files through an MCP tool without their bytes.** An
  argument that carries file content as base64 shows the model a file
  reference: the ID of a file of the chat, or the path of a file in the chat's
  VM. Onyx reads the file and sends its content. A file in a result (a base64
  field, an image, audio or a blob resource) becomes a tool output file of
  the chat, which the chat keeps with the answer and, in a chat with a VM,
  copies into attachments/tools/; the model gets its file ID, name, type and
  size. The files of one call's arguments can have at most 25 MB together; a
  larger file gives the model an error that says so. Each result file can have
  at most 25 MB, and the result's files share one limit with its media blocks.
  A later call can send a saved file by its ID.
- **An admin adds an OpenAPI action.** In the Add dialog, the admin enters a
  spec URL or uploads an OpenAPI 3 spec. When the spec has no single server
  URL, or comes from a file, the dialog asks for the base URL. Each operation
  in it becomes a tool that the model can call. A spec that gives no tools
  stops at that step with the skipped list.
  The admin can add static headers, link a per-tool OAuth client, or forward
  each user's Onyx login token. An import drops each operation with a missing
  or duplicate `operationId` and lists it as skipped. A save rejects such a
  schema, or a server URL that SSRF protection blocks.
- **A member connects an account.** On a per-user server, each member connects
  their own API key or OAuth account. One member's connection never serves
  another member.
- **A user in chat** sees each call as a tool step. When Onyx cannot
  authenticate a server, its tools are left out of the turn. The composer
  prompts the user to connect. Credentials that expire or are rejected during
  a call produce an error that tells the user to connect from the MCP menu.
  A down MCP server gives "Tool execution failed" with the reason. An OpenAPI
  tool says that it could not reach its server. Only that call fails; the turn
  continues.
- **A user in the web chat approves an MCP or OpenAPI call.** Chat reads the
  integration tables. Each action of an integration has a policy:
  Allow, Ask or Blocked, from `integrations/policy.py:resolve_action_policies`
  (see "Policy order" under Chat approvals). In a chat in the Auto approval
  mode, an Ask resolves to the run-time value Auto. When no row sets it, a read-only
  MCP tool and an OpenAPI GET are Allow, and each other action is Ask. A
  Blocked action is not offered to the model. For an Ask tool the web chat
  shows an approval card with the call's arguments in the requests dock
  above the input bar, and the call's step reads "Waiting for your
  approval"; when nothing but such
  requests remains, the response stops: its stream ends with the stop reason
  `awaiting_user`, and the response waits, saved, with no server holding
  it and no time limit. The user picks Approve once, Approve for this chat, or
  Reject. Approve once runs the exact call. Approve for this chat also runs
  later calls of that tool in the chat session with no card. An action that
  always asks (`integrations/policy.py:always_asks`: an app's other-request
  action, and the built-in actions of
  `integrations/models.py:ALWAYS_ASK_BUILTIN_ACTIONS`, a new scheduled task,
  an agent's update that turns a paused task on, and a publish of a hosted
  page's data requests)
  has no Approve for this
  chat, no saved grant skips its card, and `decide_approval` saves such an
  approval as a single one. Reject gives the
  model a "did not run" result, and the call's step reads "Not run:
  rejected". The transcript keeps no record of the approval. Once no request of the response waits, the
  response continues in a new stream, on any server, and the answer continues.
  A policy change applies from the next message.
  Web, mobile, the widget, the CLI and API callers all show requests; a
  non-streaming API call returns them when the response stops. The Slack bot
  shows them as cards with Approve and Deny buttons in DMs and private answers.
  A run of the Discord bot's service key has no approver, so an action that is
  still Ask is not offered. Evals run Ask actions with no question.
  Usage-only incognito
  chats and anonymous users cannot wait, so they also have no approver and an
  Ask action is not offered. Agent runs, foreground or background, ask and park as
  the root does
  ([[#chat-approval-needs-waiting-client]]). The upgrade
  migration (`backend/alembic/versions/7c00f53ab75f_chat_tool_approvals.py`)
  writes Allow for tools that exist then on servers not available in
  Craft, and on every server when the tenant has no `build_session` row (it
  never used Craft); it keeps existing policies. Craft servers of a tenant that
  used Craft keep their policies, and new tools use their default. Older clients (mobile builds, CLI versions and pinned widgets from
  before the feature) cannot answer requests; the docs tell admins to upgrade
  them.

The plugin screens, Default Chat selection and personal preferences are in
[[plugins]].

---

## Scope

This component owns:
- the MCP client: the admin and member API, create and refresh, OAuth, the
  setup probe, the SSRF guard, credential resolution, tool sync, and the `MCPTool`
  that runs a call;
- OpenAPI custom tools: the admin API, schema parsing, and the `RestTool`
  that runs a call;
- MCP server access grants and the per-server and per-user credential rows;
- chat tool approvals: the policy materialized at tool construction, the
  approval requests and their decisions.
- integration credentials on the new tables (`integration_connection`,
  `integration_oauth_client`): resolve, sign-in, refresh, status and lifecycle.

Its neighbours own:
- [[tools-framework]]: the `Tool` interface and per-turn construction.
- [[plugins]]: the plugin UI, Default Chat selection and personal preferences.
- [[auth-and-identity]]: the OAuth attempt store.
- [[sandbox-egress-proxy]]: action policy storage and precedence, and the
  sandbox proxy gate.
- [[chat-frontend]]: the requests dock, its approval and question cards, and
  the step states of a call that waits or did not run.
- [[mcp-server]]: the opposite direction, Onyx as an MCP server. Check who
  connects to whom before you change "MCP" code.

---

## Architecture

```
Admin config                                Turn time (integrations/chat_tools.py)
Persona --persona__integration--> Integration resolve_call_credentials(integration, user)
   (default_policy)                |            once per integration; a problem
   persona__integration_action ----+--integration_action (id, key, available,
   (setting, argument overrides)   |     schemas, defaults)
                                   +--integration_connection / oauth_client
                                   +--kind row: mcp_server | api_app
MCP server kind  -> one MCPTool per offered action (mcp__<server name>__<tool>)
OpenAPI kind     -> one RestTool per offered operation (mcp__<app name>__<operationId>)
```

**MCP setup.** An admin adds an MCP server through
`POST /admin/integrations` (see "Integrations API" below). The add form uses
`POST /mcp/probe` (gated by `create:integrations`) and `POST /admin/mcp/oauth/discover`
(`server/features/mcp/api.py`). The probe and OAuth discovery read at most
5 MB of response bodies, tool discovery reads at most 16 MB, and all of
them ask for no compression on each request and refuse a compressed body
(`server/features/mcp/ssrf.py:ResponseBudget`). Sign-in uses the one flow in
`integrations/oauth.py`. Its discovery (the probe, metadata and client
registration) shares one 5 MB limit (`server/features/mcp/oauth_flow.py:run_oauth_discovery`),
and each token answer is read up to 1 MB (`auth/oauth_token_manager.py:MAX_TOKEN_RESPONSE_BYTES`),
because a member can sign in to a server of their own. Only an action manager connects the organization
account (`integrations/oauth.py:_check_may_connect`); the creator of a private
integration cannot.

**MCP servers of an integration.** An MCP integration has one or more
`mcp_server` rows (`mcp_server.integration_id`, oldest first). All rows share
the sign-in of the integration: one OAuth client and one connection for each
user. The URL of a row tells its catalog product
(`integrations/integration_catalog.py:catalog_product_of`); a row at no product URL is a
custom server. A row's `name` starts the model names of its tools: a catalog
product's name, or for a custom server the title (else the name) that the
server gave in `initialize` when it was added, else the integration's name. A
rename of the integration keeps it. Each row has `enabled`; a row that is off
gives no tools and no scopes.
`integrations/integration_catalog.py:mcp_server_config` (and `load_mcp_server_config`)
gives the `McpServerConfig` of the rows; `McpServerConfig.sign_in_endpoint`
(the oldest row that is on) is the one sign-in server rule. `fetch_mcp_actions`
asks each row that is on for its tools, in parallel; a row that fails gives
none and does not stop the others. `McpServerActions.listed_server_ids` names
the rows that answered, and an authoritative listing deletes only tools of
those rows (`replace_integration_actions__no_commit(listed_mcp_server_ids=...)`):
the actions of a row that is off or did not answer stay. With no OAuth
sign-in, `fetch_mcp_actions` asks with none, as Google's servers allow for
their tool list. Each `integration_action` records its row in `mcp_server_id`, and its
key is the tool name, unique on the row. Policies, agent and task settings,
chat tool options and approvals name an action by its id, so two rows can
have a tool of one name and a rename of a row changes no reference. A row
that goes off or changes its URL marks its actions unavailable; their ids
and references stay. For a proxied request, `McpServerKindHandler.match_request`
looks each called tool up among the available actions of the row that the
request goes to and sets its `action_id`.
`McpServerConfig.route` sends a call to the row of its action; an action of a
row that is off or gone gives no tool. Each tool's SDK OAuth provider carries
the id and URL of its own row, so a 401 of any row asks for a new sign-in.

**Integration catalog.** `integrations/integration_catalog.json`, read by
`integrations/integration_catalog.py`, holds only what no server publishes: the products
and their default URLs, the setup steps of the vendor console (a step can name one value
that the setup page shows in it, `shows`: `redirect_uri`, `scopes` or `enable_command`), which products
can use Onyx's own client (`onyx_client`, false by default), the scopes that
each product's tools need (`scopes`; a product that Onyx's client serves must
declare them, and they are the scopes that Onyx's client is approved for), and
for Onyx's own client the issuer of the vendor's authorization server. Each entry is a suggestion: an organization can
set up an entry many times, and each setup is a separate integration.
The catalog entry of an integration is the entry whose products all its rows
are (`integration_catalog.catalog_entry_of`, which compares
`utils/url.py:mcp_server_match_key`: the scheme, the host, the port, the path
and the query); member and
admin integration rows carry it as the computed `catalog_key`, so the web can
group the integrations from the Onyx catalog. A product can list
`former_urls`, the URLs it had before; the catalog check at load refuses a URL
or former URL that two products share. A server at a product's URL or at one of
its former URLs is that product (`catalog_product_of`): its guidance, Onyx's
client, its default policy and its name. A server that an admin adds by URL at
such a URL is that product. A product has a row only after it is first on:
create with `config.catalog_key` makes a row for each product that is on (at
least one), and `config.products` turns products on or off. A new row takes
the product's catalog URL; a stored row keeps its URL, also a former one, and
no save changes it. A row that goes off stays, off. The admin view lists a
catalog product with no row as off, at the catalog URL. A row at a URL that is
no product of the entry makes the integration custom, and setup refuses the
servers of two entries in one integration. The `sign_in_host` of a catalog
integration is its entry key and the catalog's authorization server, so a
product that comes on or goes off keeps the connections. The actions of a
product that goes off, or whose URL or transport changed, are unavailable
until a listing confirms them; their ids and references stay. Two server URLs
are one server when `integration_catalog.server_identity` gives them one key:
the catalog URL's match key for a catalog product (its URL or a former one),
else the URL's own; plugin needs, hook server names and linked URLs compare
servers with it. A catalog integration with
`needs_oauth_client`, no client ID and no Onyx client is not set up: the admin
sees the reason `missing_client`, members cannot use it, and a sign-in does
not start.
`GET /integrations/catalog` lists the catalog entries for every user
(`service.catalog_views`): the facts of each entry, `can_set_up_personally`
(`service._can_set_up_personally`, `service.catalog_entry_works_personally`): true for a global
`create:integrations` holder, managers included, when the entry needs no OAuth
client of the organization (`needs_oauth_client` false, or Onyx's own client
serves it), and `can_set_up`: true for an
action manager, else `can_set_up_personally`. An action manager sets up an
entry for the organization through `POST /admin/integrations`. Any creator,
a manager too, sets one up as their own private integration through
`POST /integrations`, which refuses an entry that cannot be set up personally
(`service.check_can_set_up_catalog_entry_personally`) and keeps the other
member rules (private, no organization OAuth). The member
view of a catalog integration has no `server_url`: its products are its
servers. A catalog integration signs in with discovery: with the admin's
client, with DCR or CIMD, or, on cloud, with Onyx's own client
(`ONYX_OAUTH_<VENDOR>_CLIENT_ID` and `_CLIENT_SECRET`) when the admin picks it:
provider mode `onyx`, refused where the deployment has no Onyx client for the
entry. Onyx's own client is never stored and never serves a discovery client
with no client ID (`integration_catalog.uses_onyx_client`). `IntegrationTokenStorage`
reads it from the deployment at each use, only while each row is a product of
the entry and each row that is on is a product that Onyx's client serves. With
it, a product is on only when `integration_catalog.product_allowed` (also a
server added by URL), a server that moves off the catalog is refused, and the sign-in fails before the secret
leaves when the authorization server is not the catalog's.
A product's `file_fields` (`integrations/models.py:McpToolFileFields`, by tool name) names
the argument and result fields that carry file content as base64 when the
tool's schema does not mark them, for example Drive's
`create_file.base64Content` and `download_file_content`'s `content`
([[#mcp-file-fields]]).

**Scopes.** `connections.mcp_sign_in_scopes` owns the scopes of a DISCOVERY
sign-in, with either client: for each row that is on, the `scopes` that its
catalog product declares, else the SDK's selection
(`get_client_metadata_scopes`: the WWW-Authenticate challenge, else the
protected resource metadata, else the authorization server's
`scopes_supported`) from `server/features/mcp/oauth_discovery.py`. When each
row declares its scopes, or with Onyx's client, the sign-in asks for exactly
that set (`allowed_scopes`), so the sign-in server's own selection adds
nothing. Discovery is best effort, so with an undeclared row the sign-in
server's own selection can add scopes. Onyx's client serves only products with
`onyx_client`, so it asks only for their declared scopes. Nothing stores the set. The
discovery runs with no open database transaction. A 403 `insufficient_scope`
during a call raises `MCPInsufficientScope` (no SDK step-up), and for an OAuth2
sign-in a tool error that says a scope is missing counts the same. A tool list
that gets it fails with "needs more access".
`call_credentials.scope_step_up` reads the sign-in scopes again, on this error path
only: when the next sign-in would ask for a scope that the connection was not
granted, the connection goes to Needs reconnect (the token-fingerprint guard
of `mark_credential_rejected`); otherwise the call fails with an error that the
OAuth client or the admin does not allow the permission, and nothing loops.
The granted scopes of a token answer, and of a saved connection, go through
`integrations/connection_models.py:parse_scopes`, which splits on spaces and
commas: Slack sends a comma list.

**OAuth client registration.** With `KNOWN_PROVIDER` mode, the admin supplies
the client ID and endpoints. With `AUTO_DISCOVERY`, the client registers in
one of three ways: supplied credentials, a Client ID Metadata Document (CIMD),
or Dynamic Client Registration (DCR).
`server/features/mcp/oauth.py:make_oauth_provider_with_storage` offers CIMD
first when `MCPServer.oauth_cimd_enabled` is on and `WEB_DOMAIN` gives a valid
HTTPS metadata URL. The client ID is then the URL of
`server/features/mcp/client_metadata.py:get_mcp_oauth_client_metadata`, which
the provider must fetch. A deployment that the provider cannot reach must turn
CIMD off for that server, and the SDK then uses DCR. The setup probe checks this
first: `server/features/mcp/oauth_discovery.py:_client_metadata_accepted` sends a
status-only authorization request with the CIMD client ID and reports
`supports_client_metadata`. A network error, a timeout or HTTP 429 gives `null`
(unknown). The setup page sets the CIMD switch from that result, unless the admin
already changed the switch.
`server/features/mcp/oauth_flow.py:validate_client_metadata_authorization`
repeats the check at connect time and fails with `client_metadata_rejected`. The
setup page then turns CIMD off and retries with DCR. The redirect URI and the
metadata URL both come from the backend `WEB_DOMAIN`. If `WEB_DOMAIN` does not
match the origin that users open, the provider rejects the callback.
Dynamic registration and the CIMD document send `application_type: "web"`
(`server/features/mcp/oauth.py:mcp_oauth_client_metadata`). OIDC servers that
check native redirects refuse an https callback from a `native` client.

**Issuer binding.** A registration belongs to one authorization server
issuer. The SDK stamps new registrations and drops a stored client bound to
another issuer. An unstamped client (an old DCR registration, or an entered
client in `DISCOVERY` mode) gets the issuer of the metadata stored by the last
sign-in (`server/features/mcp/oauth.py:IntegrationTokenStorage._client_information_of`).
CIMD clients get no stamp. In `IntegrationTokenStorage.set_client_info`, a new
client for the same issuer is a concurrent registration
(`MCPClientRegistrationConflict`, the start retries once), and so is a client
that changed after this flow loaded it. A new issuer replaces the registration,
drops the stored metadata and sets every connection to Needs reconnect, but
only on a sign-in start (`replace_client_on_issuer_change`). An entered client
is never replaced (`MCPEnteredClientIssuerChanged`, `oauth_error:
issuer_changed`); the provider stops before the SDK registers
(`OnyxOAuthClientProvider._check_entered_client_kept`). The client fingerprint
leaves out `issuer`.

**Token client authentication.** A DCR or CIMD client whose registration
names a `token_endpoint_auth_method` uses it. An admin-entered client uses the
**Client Authentication** setting
(`integration_oauth_client.token_endpoint_auth_method`). The select shows for
manual OAuth clients and client credentials, in the Advanced section
(`web/src/sections/integrations/IntegrationAdvancedSection.tsx`), apart from
Sign-in, with two options: Request body
(`client_secret_post`, the default; a stored NULL shows as it) and HTTP Basic.
A save from the select sends the explicit value. When the add form's probe
finds the server metadata, `server/features/mcp/oauth_discovery.py:_discover_oauth_capabilities`
returns `token_endpoint_auth_method`, and `web/src/sections/integrations/signIn.ts:mcpSignIn`
fills in the select from it. `integrations/service.py:_write_oauth_client`
stores the setting only for a `MANUAL` client with a client ID, and NULL for
every other client (Onyx's own client, catalog and discovery clients).
`oauth/protocol.py:token_endpoint_auth_method_for` owns the automatic rule:
HTTP Basic when the server metadata lists `client_secret_basic` and not
`client_secret_post`, else `client_secret_post`. Discovery and
`authenticate_token_request` both use it. `authenticate_token_request` owns the
encoding for a client whose registration names no method: the setting, else
the automatic rule. A client without a secret sends none. The MCP SDK path
puts an explicit setting in the client info
(`IntegrationTokenStorage._stored_client_information`), and the SDK encodes it
as a registered method. For a client whose registration names no method (NULL,
or a DCR registration without a method),
`server/features/mcp/oauth.py:OnyxOAuthContext.prepare_token_auth` calls
`authenticate_token_request` with the server metadata at each code exchange
and refresh. The manual code exchange
(`auth/oauth_token_manager.py:exchange_oauth_code_for_token`), the token URL
refresh and the client credentials grant (`integrations/connections.py`) have
no server metadata, so NULL sends the body.

**Callback issuer check (RFC 9207).** For a `DISCOVERY` sign-in, the callback
runs the SDK `validate_authorization_response_iss` against the metadata stored
in the attempt (`integrations/oauth.py:_check_response_issuer`), before the
code exchange. An error response can omit `iss` (RFC 6749 section 4.1.2.1),
so a provider error is checked only when it carries `iss`; an error from a
different server is rejected and its text is not shown. A rejected response still
uses up the attempt. `_complete_mcp` then rejects the sign-in before the
exchange when the stored client is not the client of the attempt (fingerprint
compare), so a code never goes to an old server with a replacement client.
The user gets plain words for a provider error from `_provider_refused`: `access_denied` reads "The sign-in to {name} was cancelled or denied.", another error reads "{name} denied the sign-in." with the setting to check (a manager) or "Ask your admin…". The provider's `error_description` follows as "Error from {name}: …", one line of plain text cut by `plain_line`. Every failed code exchange raises `TokenExchangeFailed`. `_sign_in_failed` turns a refused exchange (`TokenExchangeRefused`) into "Sign-in failed. Check the client ID and client secret…", a blocked or unreachable token URL into "Onyx could not reach the sign-in server of {name}. Check the token URL.", and an answer that is not a token (`TokenResponseUnreadable`) into "The sign-in server of {name} sent an answer Onyx cannot read." A manager and the owner of a private integration (`_can_fix_sign_in`) get these; another member gets "…Ask your admin…".

The metadata of the authorization server must name the issuer that the
protected resource metadata lists. `OnyxOAuthClientProvider._select_authorization_server`
lets a root issuer match with or without its trailing slash: Google lists
`https://accounts.google.com/`, and its metadata names
`https://accounts.google.com`. Each other issuer must match exactly.

**Integration connections.** `backend/onyx/integrations/connections.py` makes,
stores, refreshes and applies the credentials of every integration (MCP server
or API app). Queries are in `db/integration_connection.py`.
- `resolve_connection(integration, acting_user)` reads `auth_mode`: `none` needs
  no credential, `shared` reads the organization row (`user_id IS NULL`, else
  Not set up), `individual` reads the acting user's row (else Not connected).
  It never falls back from one mode to the other, with one exception: a custom
  API that a migration made from a URL-pattern app, in `individual` mode, uses
  the organization values until the user saves their own (see Old secret
  formats). One query reads the user's row and
  the organization row together. `onyx_login` stores no row: it
  sends the user's Onyx login token and refreshes it with no web request
  (`auth/oauth_refresher.py:refresh_oauth_account_sync`).
- `client_credentials` (MCP servers, `shared` mode only) stores the token URL,
  client ID, secret and scopes in `integration_oauth_client` and gets the
  organization token itself (`integrations/connections.py:_client_credentials_grant`). Create
  and a sign-in settings save get a token in the caller's session, so a refused
  client fails the save. With no organization row, `resolve_connection` gets the
  first token under the refresh lock. The refresh gets a new token instead of
  setting `needs_reconnect` when there is no refresh token. `invalid_client`,
  `unauthorized_client`, `invalid_scope` and `invalid_grant` set
  `needs_reconnect`. An MCP 401 deletes the row, so the next call gets a new
  token. `PUT .../organization-connection` with no fields gets a new token.
  `DELETE .../organization-connection` is refused while the integration is
  Required for the company or a group.
- `render_headers(header_template, secret)` fills `{placeholder}` from the token
  values and `secret.fields`; `{{` and `}}` are literal braces. The template is
  `secret.headers` (headers the connection itself sends) with `header_template`
  on top. A placeholder with no value raises, so a call never goes out with a
  header missing.
- `ensure_fresh_connection` refreshes a token near its expiry. It holds one cache lock per
  connection (`integrations/connection_models.py:connection_refresh_lock_name`), which the
  MCP SDK storage also uses. `refresh_after_rejected_token` does one refresh
  under the same lock when a source refuses a token before its expiry (the
  personal index); there a refused token with no refresh token also sets
  `needs_reconnect`. `invalid_grant`, or a 400 or 401 without an OAuth
  error, sets `needs_reconnect` with a reason and keeps the row. Other errors,
  including `invalid_client`, keep the token. The refresh works in sessions
  that it opens and then re-reads the row of the caller, so it never commits or
  rolls back the session of the caller. The `onyx_login` refresh does the same.
  A refresh (`renew_connection`) holds no session during the token request
  (with `CACHE_BACKEND=postgres` the lock still holds one connection, and no
  grant goes into the cache), and
  saves only when the row still has the tokens that it sent. The save must not
  fail for a full pool, because the service can have ended the old refresh
  token (`db/engine/sql_engine.py:prepare_unpooled_session`). It tries again for
  about 10 s when the database takes no connection. Before the save, the grant
  goes into the cache (`integrations/unsaved_grant.py`), encrypted with a key from
  the old access token and the old refresh token, so it opens only while the row
  has both. When no try saves it, or the process ends, the next
  renewal saves it from there and does not ask the service. The lease of the lock must
  be longer than the token request and these tries. A chat call
  (`resolve_fresh_call_credentials`) also holds none of its own. The other
  callers, the `onyx_login` refresh and the first `client_credentials` token
  still hold a session during the request.
- `integration_status` gives Connected, Not connected, Needs reconnect or Not set
  up. It maps `resolve_connection(..., refresh=False)`, so it never calls the
  service. An OAuth integration with no client ID, and an individual API key
  integration with no credential field, are Not set up
  (`sign_in_configured`). The admin views (`integrations/service.py:_organization_statuses`)
  give admin text for Not set up and for a sign-in change.
- `mark_sign_in_settings_changed` sets every connection to Needs reconnect.
  Compare `sign_in_settings_for` before and after an edit: a change of only the
  client secret or a label keeps the connections. A new credential field key
  (a new placeholder in the header template) also resets them. Deactivation
  (`db/user_preferences.py:deactivate_user`, the SCIM DAL) deletes the user's
  rows. A user delete removes them by FK cascade.

The one sign-in flow is `integrations/oauth.py`, served by
`POST /integrations/{integration_id}/oauth/start` and
`POST /integrations/oauth/callback`. The attempt store namespace is
`integration`. Each kind keeps the redirect URI admins registered before:
`/mcp/oauth/callback` and `/oauth-config/callback` (manual clients). MCP servers use the SDK with
`server/features/mcp/oauth.py:IntegrationTokenStorage`, which keeps the grant in
`integration_connection` and the DCR or CIMD client and discovered metadata in
`integration_oauth_client.registration`.

**Old secret formats.** The integration tables migration copies each old secret as its
encrypted bytes and names the old shape in `legacy_format` on
`integration_connection` and `integration_oauth_client` (`db/enums.py:IntegrationLegacyFormat`:
`mcp_config`, `external_app_org`, `external_app_user`, `oauth_user_token`,
`tool_headers`; the two `external_app_*` formats are the field values of custom
APIs that a migration made from URL-pattern apps). `integrations/connection_models.py:read_connection`,
`read_oauth_client` and `legacy_organization_defaults` are the only readers.
The first two give the same `ConnectionSecret`, expiry, scopes and status for
both formats (`reauth_required` reads as Needs reconnect). `resolve_connection`
also applies what an old organization row gave each user: the header template
of an MCP admin config, or the field values of such a custom API that the
user's values override (`legacy_organization_defaults`). A user of that custom
API with no row calls with the organization values when they fill the template;
an MCP server with no sign-in
whose template needs values that the user did not save is Not connected. Every secret write
(`upsert_connection__no_commit`, `update_connection_secret__no_commit`,
`set_oauth_client_credentials__no_commit`) saves the new format and clears the
tag; a status-only change keeps it. There is no import job. The migration
decrypts one thing: the admin config of a per-user API key MCP server, to copy
its header template (or `Authorization: Bearer {api_key}` when it has none)
into `integration.header_template` and `credential_fields`.

Chat and the sandbox proxy read only the integration tables. The
MCP, OAuth config, user OAuth token and tool status routes of the old tables do
not exist. The old sign-in, policy and preference tables stay for a
rollback but have no model (`backend/alembic/env.py` notes it). The models that
remain for old tables are `OAuthConfig` and `MCPConnectionConfig` (the targets
of `Tool.oauth_config_id` and `MCPServer.admin_connection_config_id`),
`GatedApp` (the rollback key on approval rows) and `MCPServer__UserGroup` (a
group delete and the community downgrade remove its rows). The old sign-in
columns of `MCPServer` are mapped
with `deferred_raiseload`, so a read raises.
`backend/tests/unit/onyx/db/test_old_sign_in_tables_are_not_read.py` checks
that, and fails when `onyx/` or `ee/` names an old sign-in table.

**Access.** `backend/onyx/db/integration_access.py` holds the rule, and its
module docstring states it. `_user_integration_pairs` is the one query that
applies it; `load_user_integration_states` and `user_can_use_integration` read
it.
- Every integration is for the organization. A user has access when an
  admin gave it to the user (an `integration__user` grant), when the user
  created it (`integration.owner_user_id`), also when the company setting
  is Off, or when the install setting for the user is above NOT_AVAILABLE.
  Being the creator gives no right to manage it; `owner_user_id` also names
  the integrations that a scoped manager manages.
- The company install setting is `integration.installation_policy`. A
  non-default group can give its own setting (`integration__user_group`);
  the most open setting of the user's groups wins. A grant gives at least
  AVAILABLE.
- The user's on/off choice is a `user_integration_preference` row. REQUIRED is
  always on, and AVAILABLE is on only when the user turned it on. An
  integration has no DEFAULT setting: the integration routes refuse it
  (`server/features/integrations/models.py:IntegrationAvailability`, off,
  available or required, for the company and for each group).
- `integrations/access.py:set_member_on__no_commit` is the one path of the
  user's choice. Connect turns an integration on for the user: the user's own
  connection (`save_connection_fields__no_commit`, and
  `complete_integration_oauth` in the transaction of the grant) or
  `PUT /integrations/{id}/enabled` (an individual sign-in that is not
  connected gives 400). Disconnect (`DELETE /integrations/{id}/connection`)
  turns it off and deletes the user's connection of an individual sign-in.
  `PATCH /tool/{id}/preferences` uses the same path. A sign-in overwrites a
  saved Off. A member cannot disconnect a Required integration on any of
  these routes: Disconnect, `PUT .../enabled` false and
  `PATCH /tool/{id}/preferences` false give 400 "Your admin made <name>
  Required. You cannot disconnect it.", which the web shows in the toast; a
  member can still sign in again when the sign-in expired or was revoked. A
  sign-in of a user with no access raises before the credentials are saved.
  The web decides what Connect does in
  `web/src/lib/integrations/connect.ts:connectStep`: an `onyx_login`
  integration whose status is not connected has no Connect, and the Required
  gate does not block on it. Its access reason is `onyx_login_unavailable`,
  and the web shows its own copy (sign in again with SSO), not the status
  text. A turn-on whose returned access is not connected
  takes the failed path.
- Off is the company setting NOT_AVAILABLE: only the granted users and the
  groups whose own setting is not off keep the integration. No other switch
  turns an integration off. Members share nothing.
- A plugin gives no access to an integration, and no code names an
  integration by a plugin id. The API, the agent links
  (`persona__integration`), the task links (`scheduled_task__integration`),
  the chat tool options and `disabled_integration_ids` name an integration by
  its id.
- An agent or task link gives no access. Each user of the agent needs access
  to the integration (`db/integration_access.py`).
- Each integration row of the API carries `access`
  (`server/features/integrations/models.py:IntegrationAccess`): the install
  setting for the user, the user's choice, `user_enabled`, `can_manage`,
  `required`, `state`, `reason` and `message`.
  `state` is `not_available` (only an admin can fix it), `not_connected` (the
  user can connect it) or `connected` (`integrations/service.py:member_state`).
  `reason` is an `IntegrationStateReason` code and `message` the service's own
  words. A client does not derive it. Each admin row has `state`, the
  company setting (`IntegrationAvailability`: off, available or required),
  and `setup_reason` with `message`: what the setup needs, None when it is
  done (`integrations/service.py:_admin_state`). `_setup_problem` is the one check
  of a setup that only an admin can fix, for both. A write that gives an
  integration to more people (`refuse_wider_access_while_needs_setup`, also
  the create-as-Required refusal in `server/features/integrations/admin_api.py`)
  is refused while `admin_setup_reason`, the reason of `_admin_state`, is set.
  The web maps each state and
  reason code to one sentence in
  `web/src/sections/integrations/integrationLabels.ts:useIntegrationStateCopy`
  ([[plugins]]).
- The need views that users see (plugin pages, the install modal, upload and
  marketplace previews) come from
  `integrations/plugin_needs.py:member_need_views`: one view for each
  integration that serves needs, named after it, and one for each catalog
  entry that no integration serves yet (`PluginNeedView.catalog_key`). When
  several integrations from one catalog entry serve a need, the need joins
  the one closest to usable. An integration with the product on wins over one
  with the product off. Only when the product-on match is not added or not
  available does a product-off integration that is closer to usable win: the
  member access state ranks first, then visibility. So a usable
  integration with the product off wins over a visible integration with the
  product on that the user cannot use
  (`backend/tests/unit/onyx/integrations/test_plugin_need_views.py:test_a_usable_integration_with_the_product_off_wins_over_one_without_access`).
  Each view
  carries the viewer's member state, its `reason` and `can_set_up` (an
  action manager, or for a catalog entry a global `create:integrations` holder
  when every needed product works personally, `service.catalog_product_works_personally`:
  with Onyx's own client, only the products it serves): a need
  that no integration or catalog entry serves is Not available (`not_set_up`, or `not_supported` for
  a server Onyx cannot run), and a need on a product that is off in its
  integration joins that integration's view with `product_off`
  (`MemberIntegration.off_server_urls`, for matching only). Such a need is
  unmet (`plugin_needs._need_met` drives `available_count` and
  `unavailable_need_names`); "used by" counts off products
  (`with_plugin_users` calls `need_server_keys(..., off_products=True)`), but
  hook matching does not. Hooks and
  `requested_servers` keep one view for each need (`need_views`), because
  they map each server name of a plugin.
- Migration `730bce2814a0` fills the access tables, `persona__integration`,
  `scheduled_task__integration` and `disabled_integration_ids` from the
  released tables. For a private MCP server selected in default Chat, it keeps
  the server on for its existing owner and recipients. Explicit off choices stay off.
  No plugin holds an integration: the migration and create
  make no plugin, and no table links a plugin to an integration.
- The released mobile app names an integration by `plugin_ids` of the tool
  list. Four aliases keep it working, each with the integration id as text:
  `ToolSnapshot.plugin_ids`, `GET /plugins/agents/{id}`,
  `disabled_plugin_ids` of the agent preferences, and a `plugin` entry of the
  tool options (`tools/models.py:ToolOptions._read_plugin_entries`).

**Chat on integrations.** `db/tools.py:capture_persona_tool_configuration`
copies the agent's built-in tools and its `persona__integration` links
(integration id and `ActionSettings`: the link's `default_policy` and its
`persona__integration_action` rows by action id,
`db/integration_policy.py:list_persona_link_settings`). Only available
actions become tools. `integrations/chat_tools.py:build_integration_chat_tools`
then picks the integrations
(`integrations/policy.py:agent_link_settings_by_integration`):
- A non-default agent: each integration of its links that the user has access
  to. The user's on/off choice, `can_run` and the skill limits do not apply.
- The default agent (id 0): each integration that is on for the user, with the
  settings of its persona 0 link when one exists (the bot freeze).
- An anonymous user (a Slack channel): only integrations whose company install
  setting is above NOT_AVAILABLE, and only those with no sign-in or shared
  sign-in.
- An integration that is Required for the user stays when the tool options
  leave its id out.
- Only integrations with `enabled = true`. An agent has one link for each integration.

For each integration, `integrations/call_credentials.py:resolve_call_credentials`
calls `resolve_connection` and renders the `header_template`. An OAuth2 or Onyx
login token goes in `Authorization: Bearer` unless the template fills
Authorization from a placeholder; a literal Authorization value (the static
header of a migrated OpenAPI tool) loses to the token. A problem means
no action of the integration is offered. Construction only reads
(`refresh=False`), so no sign-in server can hold up a turn, and the tool list
stays the same when a token that Onyx can renew expires. The call renews its
own token. Some services end a refresh token that nobody uses for some days, so
a turn also starts `integrations/keep_alive.py:renew_idle_in_background`: a
thread renews each connection of the turn whose access token expired more than a
day ago, at most once a day, with a limit of threads for the process. So a sign-in that the service revoked keeps its actions until a call
finds it: that call fails with the reconnect text, and the next turn does not
offer them (an Onyx login: while `login_refresh_refused` holds the refusal). When
the token endpoint gives no answer that decides (`ConnectionProblem.retry_later`),
the call says to try again later and offers no connect card. One exception: a `client_credentials` integration with no token row asks for its
first token at construction. The migration copies stored MCP actions.
For an API integration with no stored actions, chat derives them from its
OpenAPI spec or app settings in the current session.
`MCPTool._run` sends the credential that construction resolved. An OAuth2 or Onyx
login token that expires within `REFRESH_SKEW` resolves again
(`integrations/call_credentials.py:resolve_fresh_call_credentials`), and so does
each call with an OAuth provider, because the provider sends the stored token.
A credential resolved again whose `sign_in_host` differs from construction's is
a problem: the call still holds the old endpoint. The REST and GraphQL tools use
the same check. Before each call, for every sign-in method, an MCP tool reads
its own server by id (`integrations/call_credentials.py:mcp_server_problem`); the call is a
problem when that server is gone, off, or at another URL. Another server of
the integration that is on at the same URL does not count. `mcp_oauth_provider` also checks `sign_in_host` after each
stored-token read (`IntegrationTokenStorage.check_destination`), because the SDK
reads the token again later in the call.
For OAuth2 on a non-SSE transport, construction reads the server settings
(`mcp_oauth_server`), and each call passes `make_integration_oauth_provider` with
`IntegrationTokenStorage`, so the MCP SDK can refresh during the call. A 401, or an
OAuth2 grant that the SDK cannot renew without the browser
(`MCPReauthenticationRequired`) after the server answered 401 to the stored
access token (`rejected_token_fingerprint`), sets an API key or OAuth2 connection
to Needs reconnect (`mark_credential_rejected`). The mark compares that token,
which the SDK can have renewed during the call, with the stored one. A failed refresh or a 403
`insufficient_scope` shows the reconnect card but keeps the connection. Refresh actions
answers "refused the credential", not "Could not reach", and marks the shared
credential Needs reconnect only when every server that is on refused it; a
timeout or other failure of one server keeps it.
`RestTool` and `GraphQLTool` do the same refresh and mark
through `fresh_call_credentials` and `note_rejected_credential`
(`tools/tool_implementations/http_request.py`).
Request MCP headers do not stand in for a missing connection. The kind handler (`build_chat_tools`) builds the tools:
`MCPTool` for an MCP server (with `OnyxChatMeta` from `ChatToolContext.session_files` when the server has
`sends_chat_file_ids` and the turn has a chat session; `call_mcp_tool(meta=...)` sends it; with the chat
session and the catalog's file fields of the tool, from the catalog product that the server URL matches, `integrations/integration_catalog.py:catalog_product_of`), one `RestTool` per operation for an OpenAPI spec,
one `GraphQLTool` (`tools/tool_implementations/api_app/graphql_tool.py`, an
`ApiTool` that writes a one-root-field document with variables and an
optional `selection`) per root field of a GraphQL app. No chat tool sends the other-request (`unspecified`)
action. The
`unspecified` action always asks (`integrations/policy.py:always_asks`): no
setting, chat grant or run mode makes it Allow, it is Blocked with no person to
answer, and its card offers no approval for the whole chat. `ApiTool` (REST and GraphQL) sends through `tools/tool_implementations/http_request.py:send_tool_request`,
which refuses redirects and caps the response. An MCP server or a REST or GraphQL app whose
credential does not resolve gives no tool, in an interactive chat and in a
scheduled run's chat alike. The agent finds it with its connector directory
functions and offers it on a connect card that does not pause the turn (see
**Connector directory** below). Saved chats keep the `mcp__<app name>__connect`
calls and connect requests (`ToolQuestion.connect`) of earlier versions; they
render and read as other calls and questions.
An integration call that fails to authenticate ends with the ids of
the agent's connector functions
(`tools/tool_implementations/connectors/connect_card.py:with_connector_auth_note`, `ToolContext.connector_auth_note`,
which the agent sets only when it has those functions): for OpenAI models
`connector_id` (`integration:<id>`), `link_id` (`connection:<connection id>`,
or `connection:none` with no stored connection) and the missing scopes that
`call_credentials.scope_step_up` returns; for Claude models the `server_id`
(`integration:<id>`) and that `SuggestConnectors` with it shows the connect
card. A program reads them in the error, or in the text blocks of the
server's CallToolResult. The chat also shows the sign-in card
(`web/src/lib/timeline/chat/message/messageComponents/CustomToolAuthCard.tsx`),
which connects in place where the user can and links to the integration's
page where only that page can fix the sign-in.
The sign-in turns the integration on for the user, as each sign-in does
(`integrations/access.py:set_member_on__no_commit`). The Connect answer of a
connection offer's card (`POST /chat/question-requests/{id}/answers`) also
saves "on" for an integration that the default agent offers but that has no
saved choice or a saved "off" (`integrations/policy.py:card_chat_integrations`,
`integrations/access.py:turn_on_after_connect__no_commit`).

**Connector directory.** A signed-in user's interactive turn, a scheduled run's included
(`ChatTurnSetup.connector_tools`) gets the connector directory functions of
the model's family (`tools/tool_implementations/connectors/connector_tools.py:CONNECTOR_SHAPES`):
OpenAI models `search_plugins`, `suggest_plugins` and `request_connector_auth`
(DEFERRED, in the `plugins` namespace, called by their plain names, CallToolResult
results), Claude models `SearchMcpRegistry` and `SuggestConnectors` (IMMEDIATE,
JSON results). Building them reads nothing; each call reads the directory
(`integrations/directory.py:directory_entries`): the integrations of the
member list that the user may see, for an organization-wide action manager
also those not available to them. The directory has no catalog entry that
nobody set up: the agent never asks an admin to set one up, and an offer of
such an id is refused as unknown. Each entry has the member state
(`DirectoryState`), whether
it is connected and the chat loads it (`enabled_in_chat`), whether the chat loads it once
it works for the user (`available_in_chat`: the agent's links or a task's
links, the user's on/off choice and the chat's saved tool options,
`integrations/chat_tools.py:chat_apps`; also an app that the user turned off
for the default agent, since Connect turns it on again) and whether the agent may
offer it unprompted (the user can connect it and the chat then loads it;
the chat does not load it now; the user did not turn
it off; no card of the chat
offered it unprompted, `ConnectTarget.proactive` on the chat's cards,
`db/chat_connections.py:list_offers`). `rank_entries` ranks with the code
mode BM25 scorer (`tools/tool_implementations/code_mode/tool_search.py:Bm25`): more matched terms first.
An offer of a connectable app that the chat does not load is refused, since
its Connect would be refused. `db/chat_connections.py` owns each chat's
connection state per app on the connect cards' rows: offered (needed or
proactive), connected (answered Connect), declined (answered Not now) or
superseded (`CANCELLED`). An offer opens a connect request for each app
that needs an action
(`tools/tool_implementations/connectors/connector_tools.py:_open_offer`,
`offer_apps__no_commit`): an app that is connected and loaded in the chat
gets none. Under the chat's lock (`db/chat.py:lock_agent`) a new request
supersedes the chat's open request of the same app, which ends as
`CANCELLED` and shows no step, so the chat has at most one open card per
app; the new card stays needed (not proactive) when the superseded card was
needed. Each is a
`question_request` row of the response of the run that made the call
(`ToolInvocation.run_id`, which a program's call takes from its program's
call, so a subagent's card belongs to the subagent's response) with one question, `CONNECT_QUESTION_ID`, the
options Connect and Not now, and a `ConnectTarget` (integration or catalog
key, whether only an admin can help, the scopes of a Reconnect). The call does
not wait for them. Its progress reports them and the superseded ones
(`OpenedConnectRequests`), so the stream shows their `ToolQuestionRequest`
packets, and a `cancelled` `ToolQuestionResolved` for each superseded card,
at the call (a program's call at its index) while the turn goes on. Its result is a `CustomToolCallSummary`
with the `connection_offer` response type
(`tools/models.py:CONNECTION_OFFER_RESPONSE_TYPE`) whose `ConnectionOffer`
names the requests, by which replay places a program call's requests
(`chat/presentation.py:_program_calls_by_request`). The rows stay open after
the turn: a run's end and a typed message do not resolve them, and no parked
run waits for them (`db/question_request.py:HOLDS_RESPONSE`). The chat's
requests dock shows a card for each open row, with Connect or Reconnect, Ask
your admin, or Manage (for a user who manages it,
`IntegrationAccess.can_manage`), and Not now. Not now answers the row; the transcript then shows
"Didn't connect <App>" at the offer's call. `suggest_plugins` takes one to three ids;
with `intent="proactive"`, one id that may be offered unprompted, once in a
turn. `request_connector_auth` shows the card of an app that the user can
see, with the missing scopes; it changes no connection, since only a
server's refusal of a call sets Needs reconnect (`scope_step_up`,
`mark_credential_rejected`). MCP and API app tools carry
their app as code mode namespace, and the Claude namespace list names the
`server_id`. An agent with `search_plugins` (OpenAI family) also gets the
`plugin-management` built-in skill (`BuiltInSkillDefinition.requires_tool`,
`skills/built_in.py:skills_for_tools`).
Once the card sees the sign-in, it answers Connect
(`server/query_and_chat/chat_backend.py:answer_questions`,
`chat/connections.py:answer_connect_card__no_commit`). The answer is
refused for an app that does not work for the user (`check_chat_can_use`) and
for an integration that no card of the chat can connect
(`integrations/chat_tools.py:chat_apps`, the one decision of
whether a chat can use an app, which offers, answers and tool loading use).
It turns the integration on and resumes a scheduled run that failed for it
(`resume_needs_integration_run__no_commit`). Each agent of the chat (each
root of a multi-model turn, subagents, restored agents) reads the chat's
Connect answers since the previous response started at each step
(`ChatConnections.recent`, one indexed query) and compares them with the
messages that it holds: for each answer that it did not tell its model of,
it adds the integration's tools as deferred code mode functions when it
lacks them and its type allows them (`ChatConnections.tools`,
`ChatFeature.add_deferred_tools`), and adds the step input
"<App> is connected." (`InputSource.CONNECTION`, ID `connection:<request
ID>`, `ChatFeature._connection_notices`) when it has at least one of the
integration's tools, also for one that it already loads (a reconnect).
The card decides the notice: for an answer to the card of an agent that
Onyx called, the chat's agent hears "<App> is connected. The agent <Agent>
asked for it. …" (`CONNECTED_FOR_AGENT_NOTICE`, same ID), so that it calls
that agent again, also when it can use the app itself. A card of no other
agent gives the plain notice, and so does an agent's card in the cases
below. For an
agent that the user named with `@` in the chat, also one with
`allow_delegation` off, the notice gives the path of the agent's own chat
(`CONNECTED_FOR_NAMED_AGENT_NOTICE`, `db/chat_connections.py:card_agent_path`),
and tells the chat's agent to call `send_message` to it now and not to use
the app for that task itself; Connect on such a card is accepted for the
same agents (`chat/connections.py:card_agent`). The chat's agent opens no
card of its own for an app that another agent's open card asks for, while
the user can use that agent and its links still load the app
(`tools/tool_implementations/connectors/connector_tools.py:_asked_by_other_agents`), and a named agent's result
says that it waits for its card (`MENTION_CONNECT_PENDING_NOTE`).
An agent's card decides the notice only while `ChatConnections.called_agents`
names that agent. Once the user cannot use the agent, or the agent's links no
longer load the integration, the answer gives the plain notice, if the chat's
agent has the integration's tools. Not now, or a card that a new offer
supersedes, tells nothing.
Without code mode the chat's next turn loads the tools and tells. Only
cards that this owner opened count; a released build's connect requests,
which paused their response, lack `ConnectTarget.proactive`. When the
selected response ended without telling its model of an answer that came
after it started, after a Stop of it, and before another turn's response
started, and no response of its turn told it, the chat's next turn starts
by itself as a hidden follow-up (`db/chat_connections.py:follow_up_due`,
[[chat-persistence]]), so selecting another branch or preferred response
starts nothing; an answer before a Stop waits for the user's next turn,
which tells of it.
The step that tells the model shows "Connected <App>" before it
(`IntegrationConnected`, from the step's inputs in
`chat/presentation.py:user_message_packets`), live and on replay: after the
step that ran when the user connected, or before a hidden follow-up turn's
first step. The answer's status read follows that follow-up turn live, as it
follows other server turns.

**MCP forms (elicitation).** The client declares form elicitation only on
2026-07-28 connections (`server/features/mcp/client.py:_FormElicitationSession`,
which `_FormElicitationClient` gives each SDK `Client`).
A server that needs the user's input answers a tool call with an
`InputRequiredResult`. `MCPTool` turns its one form into questions
(`tools/tool_implementations/mcp/elicitation.py`, which checks the schema) and
asks through `ToolInvocation.input_requests`; the run's `ToolApprovals`
(`ChatRunStore.request_input`) opens a `question_request` row with
`elicitation` on any run that can wait for an approval (root, subagents,
background agents), and a run with no approver gets a tool error. A
background agent's form shows on the root's call that started the agent,
named by the agent, as its approvals do ([[#chat-approval-records-replay]]). The call
returns the open request in a `NestedInputWait`; the answer continues it
(`MCPTool.resume_with_input`), which checks the values and sends the same call
again with accept or decline. Onyx does not run the server's `pattern`
checks on the values; the server checks them. A form with
`patternProperties`, `$ref` or `$dynamicRef`, or with a part that names its own
`$schema`, fails the call. A Stop or a
typed message sends nothing and gives an error result. Before an answer
continues the call, the tool rechecks the action policy
(`action_now_blocked`); a Blocked action sends nothing and gets
`disabled_result`. The saved form keeps the integration and the server's
tool name of the call (`SavedElicitation.integration_id`, `tool_key`); an
answer that reaches another tool under the call's name sends nothing and
gets `UNAVAILABLE_CALL_MESSAGE`. The saved form also keeps a sha256 of the
arguments that the server got (`SavedElicitation.arguments_digest`); an
answer whose arguments changed while the form waited sends nothing and gets
a tool error. A required multi-select
field that allows zero items shows as optional, and an empty choice sends
`[]`. A required text field with no `format` and no `minLength` also shows
as optional, and an empty answer sends `""`. A text field without a format
takes its value as typed; an integer value is read as an exact decimal, so a
value such as `1.0000000000000001` is refused. In a program, the cell keeps the request
(`InputKind.FORM`) and continues the nested call (`Tool.resume`) only while
the call's tool is unchanged (`_take_answers`). The call keeps its question
IDs (`CodeModeCall.question_request_ids`), so the form shows on the
program's call, live and on replay, as its approval requests do
(`chat/presentation.py:_request_placement`). Field values
travel as `ToolQuestionAnswer.value` and skip the query hook.
The web card (`web/src/lib/timeline/chat/message/messageComponents/ToolConnectCard.tsx`,
shown in the requests dock) connects in place and answers "Connect" once the integration, seen not
connected first, shows as connected, or "Not now". A sign-in that already
works when the card shows gets a Connect button that answers at once, and a
card whose answer was refused shows the reason and the Connect button again.
For a sign-in that only an admin makes, it says "Ask
your admin". For an integration that left the user's list, it links to the
integration's page. The answers route accepts "Connect" only when the
sign-in resolves and an MCP server has actions
(`integrations/service.py:check_chat_can_use`). A server that has none loads
them there, so a load that failed at the sign-in gets another try. The
mobile app shows the request as a plain question. Each integration tool is
`mcp__<server or app name>__<tool or operation>` (`tools/tool_name.py:model_tool_name`;
`model_tool_names` adds a short hash only to a name that two tools of the turn
share), no code reads a kind from a
name, and each tool has `id = None`. A server or app name too long to leave 24 characters for the tool becomes its start and a short hash of it, whatever the tool, so `model_tool_name(name, "")` starts each tool name of that server or app; then a tool name that does not fit is cut.
A failed `MCPTool` call returns `failed_tool_result` like the API tools, so
its `CustomToolErrorInfo` marks a 401 or 403 as an auth error (with the reconnect
card), a transport error or timeout as unreachable, and any other HTTP error
with its status. Only an error without a status is checked for auth words.

**Integrations API.** One API serves every integration. Routes:
`server/features/integrations/admin_api.py` (`/admin/integrations`: list,
create, read, PATCH, DELETE, actions GET/PUT, `actions/refresh`,
`organization-connection` PUT/DELETE) and `server/features/integrations/api.py`
(`/integrations`: list, detail, `connection` PUT/DELETE, `agent-catalog`; and
`/action-policies/integration/{id}` GET/PUT for the user's own Allow, Ask
or Blocked; `SavedPolicy` refuses `auto` here and on the admin actions PUT).
The `/integrations` routes refuse a request body over 20 MB
before FastAPI parses it (`server/utils.py:bounded_body_route`). The
OAuth start and callback stay in
`backend/onyx/server/features/integrations/connections_api.py`. The logic is in
`integrations/service.py`; the queries are in `db/integration.py` and
`db/integration_policy.py`. A
delete goes through `delete_integration_for_user__no_commit`, which first
records the integration on each scheduled task that links it
([[craft-scheduled-tasks]]); a new delete path must call it, not
`db/integration.py:delete_integration__no_commit`. A user
can make an action stricter (Ask, Blocked) but not open an admin Blocked, and
can save Allow only over an admin Ask. A value equal to the admin value
is saved as no row, so it follows the admin, except Ask: it is kept,
because it is the user's only way to make an agent's Allow ask again.
- The access routes take the integration id (logic in
  `integrations/access.py`):
  `PUT /integrations/{id}/enabled` writes the user's on/off choice
  (an individual sign-in turns on only when it is connected; Required
  cannot go off; no access gives 404),
  `PUT /admin/integrations/{id}/availability` sets who gets the integration
  in one write: `state` off, available or required is the company setting,
  `group_settings` changes groups with the same values (a group left out
  keeps its setting), and `added_user_ids` and `removed_user_ids` give it to
  users and take it from users (each other grant stays), so two saves from one
  page keep both changes. `state` left out keeps the company setting; the web sends it only when the admin changed Everyone, and only this admin's own user adds and removes. The old
  `/admin/mcp/server` routes still send full `users` and `groups` lists;
  `server/features/mcp/api.py:_apply_access` turns them into that change
  against the stored grants under the integration lock. While the setup is not done, it refuses
  only a change that gives more access than now. An organization-wide action manager changes each part; a scoped
  manager (`integrations/access.py:availability_scope`, sent as
  `access_scope` on the admin detail) keeps the company setting and changes
  only the groups that it manages and the grants of their members. It
  manages (`integrations/service.py:managed_integration_ids`) only an
  integration that it added, that is Off, and whose every grant and group
  setting is within that scope. A write to another integration gives 403
  when the manager can use it, else 404
  (`integrations/service.py:get_manageable_integration`). The user picker
  reads `GET /users?manageable_for=manage:actions`
  (`server/manage/users.py:list_all_users_basic_info`): every user for an
  organization-wide manager, also when the user directory is for admins
  only; the manager and the members of its groups for a scoped one
  (`db/users.py:get_all_users` with `grantable_by`); none for others, or
  for a token whose scopes do not include the permission. And
  `GET /integrations/agents/{id}` gives the integration ids that a chat of
  the agent uses for the user.
- Create (`create_integration__no_commit`) writes, in one transaction, the
  API kind row (the OpenAPI `tool` row or the GraphQL `api_app` row), then the
  `integration` row with `tool_id` or `api_app_id` (none for an MCP integration),
  then the `mcp_server` rows of an MCP integration, the OAuth client and the
  actions. It writes no plugin row. An OpenAPI integration also gets
  an `api_app` row (`integration.api_app_id`) with the spec text as the admin
  gave it (YAML stays YAML) and its server URL. The `api_app` document is the
  source: for one release each create and spec change also writes the parsed
  object to the `tool` row, with path-level parameters copied into each
  operation and server variable defaults filled into the server URL (`tools/tool_implementations/api_app/openapi_parsing.py:inline_path_parameters`), the
  shape the previous release reads; a delete removes both
  (`db/integration.py:write_openapi_document__no_commit`). The OpenAPI config
  takes a document, or a base URL and endpoint lines
  (`METHOD /path?query1&query2 Name`) that
  `backend/onyx/integrations/openapi_endpoints.py:apply_endpoint_lines` applies to the
  stored document: an unchanged line keeps its operation, a rename changes
  only the `summary`, a removed line removes its operation, and a new line
  adds a minimal one whose `operationId` comes from the method and path. A
  line error names its line in `extra.line_errors`. The admin config view
  gives the document, the base URL and the lines
  (`backend/onyx/integrations/openapi_endpoints.py:endpoint_lines`). `POST /integrations/openapi`
  (and its admin twin `POST /admin/integrations/openapi-import`) reads the base URL and lines of a pasted spec or of a spec URL, fetched with
  `utils/url.py:ssrf_safe_get`. It drops each operation that no tool can call
  (`backend/onyx/integrations/openapi_endpoints.py:drop_uncallable_operations`) and names it in
  `skipped`. A line writes a query name with a space or `&?=#%` as `%XX`,
  and a save decodes it. Then it runs the create checks except the server URL ones, so a
  spec that imports also creates. A document that is not a spec is
  `INVALID_INPUT`; a spec that fails is `VALIDATION_ERROR`, which stops the
  add form at step 1. `backend/onyx/tools/tool_implementations/api_app/openapi_parsing.py:openapi_to_method_specs` merges
  path-level `parameters` into each operation and resolves local parameter
  `$ref`s. The readers of the spec
  (chat tools, the action sync, the admin config, the proxy match targets,
  `sign_in_host` and the `/tool` snapshots) read `api_app.openapi_document`
  through `tools/tool_implementations/api_app/openapi_parsing.py:parse_openapi_document`, which takes JSON or
  YAML. Only the writes, the shape (`integrations/service.py:_shapes`) and the `/tool`
  route ids still use the `tool` row. Migration `c2caf6a8285c` copied the existing rows. A GraphQL app
  (`GraphQLConfigInput`: endpoint URL and SDL) is an `api_app` row with
  `api_type = 'graphql'` and no `tool` row; `_shapes` reads an integration
  with `api_app_id` and no `tool_id` as GRAPHQL. Its actions
  (`integrations/kinds/api.py:graphql_action_specs`, source `graphql`) are
  `query.<field>` (Allow) and `mutation.<field>` (Ask).
  `POST /integrations/graphql` (and its admin twin
  `POST /admin/integrations/graphql-introspect`;
  `integrations/service.py:introspect_graphql_endpoint`) sends an
  introspection query through `send_tool_request` and returns the SDL. With
  `header_template` and `fields` it signs the query with the headers filled
  from the fields; else it sends no credential. A 401 or 403 to a signed
  query is `CREDENTIAL_INVALID` ("The endpoint refused the key."). A 401 or
  403 with no credential from an endpoint that looks like GraphQL is
  `INVALID_INPUT` with `needs_key`, and the add form then starts at one API
  key for everyone. Each other non-2xx answer is `INVALID_INPUT`; a 5xx names
  the status. An unreachable endpoint is `BAD_GATEWAY`. A 2xx answer with no `data` object,
  or with a `data` object that holds no schema, is `INVALID_INPUT`: with a
  GraphQL `errors` list, "The API answered with an
  error: <message>." and `graphql_error`; else "This URL is not a GraphQL
  endpoint." An import also tries `SPEC_DISCOVERY_PATHS`.
  The creator is recorded as the owner. An organization-wide action manager
  sets the company setting (AVAILABLE when left out); a scoped manager's
  integration starts Off, given to the manager and on for it. A public MCP server (`auth_mode` none) is asked for its
  tools before the first insert (`_discover_new_server`); a failure gives a
  502 and saves nothing. An MCP server with a sign-in starts with no actions.
- The admin list, the member list, the agent catalog and `GET /tool` read
  each kind of row (OAuth clients, connections, action counts or actions,
  admin policy rows) in one query for all integrations
  (`backend/onyx/integrations/connections.py:integration_statuses`,
  `backend/onyx/integrations/service.py:_shapes`). `GET /tool` reads the
  organization connection with the tool row. A test keeps the query count
  constant
  (`backend/tests/external_dependency_unit/integrations/test_list_query_counts.py`).
  These lists skip an integration with no known shape and log a warning
  (`_shapes(..., skip_unknown=True)`), so a row that a later release wrote
  does not break them after a rollback. An `api_app` row with no `tool` row
  is a GraphQL app here. A direct read of an unknown row still gives 404
  (`backend/tests/external_dependency_unit/integrations/test_unknown_shape_in_lists.py`).
- Delete (`db/integration.py:delete_integration__no_commit`) deletes the
  integration, then its kind row and its `api_app` row. A deleted kind row deletes its integration by cascade.
- Who manages: `backend/onyx/integrations/service.py:manages_integration`. Organization-wide
  manage:actions manages each integration. A scoped holder manages one only
  while it is the owner (`integration.owner_user_id`) and the integration is
  private (`installation_policy` NOT_AVAILABLE), so a publish ends the right
  of a scoped owner. Being the creator gives access (the owner rule in
  `db/integration_access.py`) but no right to manage. A creator with
  `create:integrations` changes only their own private integration, and only
  through the member routes, never `/admin`. `PATCH`/`DELETE
  /integrations/{id}` pass `own_private=True` to
  `get_manageable_integration` (the rule is
  `backend/onyx/integrations/service.py:owns_private_integration`). `POST
  /integrations` (`server/features/integrations/api.py:create_own_integration`)
  needs no ownership check: it forces the new integration Off and calls
  `admin_api.create_and_commit` with `personal=True`, which turns it on for
  its creator. The member routes refuse organization sign-in (one key, one
  OAuth account, machine to machine), which only a manager sets up. An
  integration saved with organization sign-in before this rule keeps it,
  but PATCH refuses a new method or a new OAuth client for it. Only
  organization-wide manage:actions adds for the organization or sets
  `onyx_login`. Manage-plugins scope gives no right on an integration.
- PATCH compares `sign_in_settings_for` before and after and calls
  `mark_sign_in_settings_changed`; `client_secret: null` keeps the secret.
  The admin view (`integrations/service.py:_oauth_client_view`) sends the
  client ID and the secret only for a manual client or an entered one
  (`integrations/connection_models.py:is_entered_client`), never for a
  registered client, and the secret masked with
  `backend/onyx/utils/encryption.py:mask_string`, never in full;
  the Sign-in section shows it as the `InputPasswordTypeIn` `existingValue`
  and sends null while the field still holds it. A
  change away from `api_key` drops the header template unless the request sets
  one, and clears the credential fields.
- MCP actions:
  `backend/onyx/integrations/kinds/mcp_server.py:fetch_mcp_actions` asks the server with
  the acting user's credential; the refresh writes the result as
  `integration_action` rows. The create of a public server, a refresh, and an
  update that changes the server URL or the transport write MCP actions
  (`backend/onyx/integrations/service.py:_reload_mcp_actions`). A create,
  refresh or reload also fills an empty integration description with the
  first line of the server's instructions (from `initialize` or
  `server/discover`); a description that
  an admin wrote stays. The chat refresh does not: a member's credential can
  return instructions about that member's account. If the changed server does not answer
  with the acting user's credential, its actions stay unavailable until a
  refresh: the update marks the MCP actions of each changed server
  unavailable (`backend/onyx/db/integration.py:mark_actions_unavailable__no_commit`),
  and a listing makes each action that it names available again with the same
  id. Chat offers no unavailable action; its row, policies and agent and task
  settings stay. Which listing deletes an action is in
  [[#sync-upserts-by-key]]. A sign-in to a server that has no available action
  also loads the actions
  (`backend/onyx/integrations/service.py:load_unloaded_mcp_actions`): a
  member's key, the organization key, and the add of a catalog app
  or of a member's own integration, which gets no connection test after Add.
  The OAuth callback always lists the tools with the new sign-in
  (`backend/onyx/integrations/oauth.py:_check_mcp_sign_in`) and does not
  renew that token on a 401. When every
  server refuses it (`server/features/mcp/client.py:is_server_refusal`: a 4xx
  other than 408, 409, 425 and 429, or a JSON-RPC error of the server other
  than an internal or server error, -32603 and -32000 to -32099), the
  callback deletes the connection and the sign-in fails with the server's
  reason; no answer, a timeout, a 5xx or a 429 keeps the sign-in.
  These listings only add
  and update. No code reads MCP
  `tool` rows.
- Agents: `PersonaUpsertRequest.integrations` replaces the
  `persona__integration` links (null keeps them). An editor adds only an
  integration that the editor has access to. An old custom or MCP id in
  `tool_ids` adds its integration
  (`db/integration_policy.py:legacy_tool_integration_links`; MCP links get
  `default: blocked` and each listed tool's action id `inherit`). Each link
  names its actions by id, and a save refuses an id that is not an action of
  that integration
  (`db/integration_policy.py:write_persona_integration_links__no_commit`).
  Built-in ids stay on
  `persona__tool`. With `integrations` null, `tool_ids` replaces the links of
  the integrations that have a custom tool or an old MCP tool row; an MCP
  link whose selection did not change keeps its settings. Agent detail
  returns `integrations`, and its `tools` lists the OpenAPI `tool` row of
  each linked integration and the old MCP `tool` rows that the links do not
  block
  (`db/integration_policy.py:list_persona_openapi_tools`,
  `list_persona_mcp_tools`), so the old tool ids round-trip.
- The eight public `/tool` and `/admin/tool` routes
  (`server/features/tool/api.py`) are aliases on `api` integrations with an
  OpenAPI schema and return the `tool` row id. The `definition` they return
  comes from the `api_app` row. Plain headers become a shared
  API key connection; `passthrough_auth` is `onyx_login`; `oauth_config_id` is
  refused; `default_chat_enabled` is true when `integration.installation_policy`
  is REQUIRED. A write of true sets REQUIRED; false sets a Required
  integration to AVAILABLE. `PATCH /tool/{id}/preferences` writes the user's on/off
  choice on the integration. A
  save of an OAuth integration keeps its sign-in when the headers and
  `passthrough_auth` are the values the read returned, and refuses others.
- The four admin MCP server routes of the public API, which the deprecated
  Terraform `onyx_mcp_server` resource calls (they are `deprecated` in OpenAPI;
  the `onyx_integration` resource uses `/admin/integrations`) (`POST /admin/mcp/servers/create`,
  `GET /admin/mcp/servers/{id}`, `PATCH` and `DELETE /admin/mcp/server/{id}`,
  in `server/features/mcp/api.py`), are aliases on `mcp` integrations and take
  and return the `mcp_server` row id. `API_TOKEN` maps to `api_key`: `ADMIN` is
  `shared` with the token on the organization connection, `PER_USER` is
  `individual` with the admin values on the admin's own connection. An omitted
  template keeps the stored one. OAuth types are refused. `is_public` true is
  a company install setting above NOT_AVAILABLE; a change to true deletes the
  shares and sets AVAILABLE. `is_public` false sets NOT_AVAILABLE with `users`
  and `groups` as the shares. `available_in_craft` is the
  old kind row column; only the deprecated alias reads or writes it at runtime.

**Outbound safety.** `server/features/mcp/ssrf.py:mcp_ssrf_httpx_client_factory`
checks every request the MCP SDK makes, redirects included, at the admin SSRF
Protection level. The MCP SDK (mcp 2.x) sends through httpx2, so the factory
returns `utils/url_httpx2.py:SSRFGuardAsyncClient`, the httpx2 copy of the
`utils/url.py` guard.

**Protocol version.** `server/features/mcp/client.py:_create_mcp_client_function_runner`
opens an SDK `Client` with `mode="auto"`. It sends `server/discover`
(2026-07-28) and falls back to the `initialize` handshake (2025-11-25 and
older) when the server does not answer it. A server that does not answer
can hold the probe for the SDK's 10-second discover timeout, so the runner
keeps each server that negotiated `initialize` in the process-local
`_LEGACY_SERVERS` set (by transport and URL) and opens later connections with
`mode="legacy"`. When that handshake fails with a protocol error (not 401,
403, 429 or a timeout), it forgets the server and connects once more with
`mode="auto"`. A 2026-07-28 server's public `server/discover` answer is kept
in `_DISCOVERED_SERVERS` for its `ttlMs`, and later connections adopt it
(`Client(mode=<version>, prior_discover=...)`) with no probe; a private
answer is not kept. Client functions get the
negotiated `ClientSession` and must not call `initialize()`. Read the server
name and instructions from `session.server_info` and `session.instructions`;
a 2026-07-28 server can leave out its name. Discovery reads every
page of the tool list (`_list_all_tools`). A 2026-07-28
tool can mirror an argument in an `Mcp-Param-*` header; the session learns
that from a listing, so `_call_mcp_tool` lists the tools and retries once
when the server answers `HEADER_MISMATCH`. The Craft sandbox proxy
(`sandbox_proxy/mcp_jsonrpc.py`) lets `server/discover` and
`subscriptions/listen` through as plumbing. `MCP_SERVER_ALLOW_PRIVATE_NETWORK` and
`MCP_SERVER_ALLOW_LOOPBACK` only seed that level's default. OpenAPI tools use
`tools/tool_implementations/http_request.py:tool_request_ssrf_params`:
self-hosted allows private targets at every level and loopback only at
`DISABLED`, cloud blocks all internal targets, and `ssrf_safe_request` does not
follow redirects. A member's private integration
(`db/integration_access.py:is_member_private`: Off, owner without global or
scoped manage:actions, given to nobody outside the owner's scope) gets the admin SSRF
level instead, for its calls and for its server URL on create and update
(`integrations/service.py:_check_member_private_url`). `send_tool_request` also ends the body read at the read
timeout through `utils/url.py:read_bounded_body`, which open_url shares, so a
server that sends a few bytes at a time gives a timeout failure.

**Action policies.** `PUT /admin/integrations/{id}/actions` takes
`actions: {action_id: policy}` and writes the admin rows through
`backend/onyx/db/integration.py:set_policy_rows__no_commit`, one row for each
action id (`integration_action_policy.action_id`, cascade on delete; NULL is
the default row, "Default for New Actions"), under
`MANAGE_ACTIONS` with `allow_scope=True`, so a scoped manager of the
integration can write them. `backend/onyx/integrations/policy.py` resolves
them. Policy precedence is in [[sandbox-egress-proxy]]. The sandbox proxy and the chat
gate below read the same policies.

**Argument headers.** An argument override can read a request header. A chat
keeps the values of the headers that these overrides read
(`backend/onyx/chat/argument_headers.py:_agent_header_names`): the overrides
of the chat's agent, of every agent that a message of the chat named with `@`
(`backend/onyx/db/chat.py:get_named_agent_ids`), of the agents that the
turn's question names, of the agents that Onyx can call (only in a chat of a
user that is not in a project), and of the task's links in the chat of a
scheduled run. The preset hooks of the user's plugins add their headers
(`backend/onyx/chat/argument_headers.py:_preset_header_names`).

**Chat approvals.**

```
integrations/chat_tools.py:build_integration_chat_tools   once per model response
  (integrations/policy.py:resolve_action_policies for each integration and link)
  Blocked -> tool not offered    Ask -> tool.approval = ToolApprovalScope(integration_id,
                                   integration_action_id)
  Auto (an Ask in a chat in the Auto approval mode) -> the same scope with
    auto=True and the action's read_only hint; with no AUTO_APPROVAL model,
    Auto acts as Ask; a call that a PreToolUse hook asks about (ask_reason)
    never goes to the model
built-in tool: tool.approval = ToolApprovalScope(builtin_action="onyx:<operation>"), set
  where the tool is built; no policy covers it. The sandbox browser's site
  scope is auto in an Auto chat; when the model answers, current_auto_policy
  reads the chat's saved mode again, so a switch to Manual makes the call ask
  Tool.bind -> AgentTool.approval_tool (Tool.approval_tool, read per call)
PreToolUse plugin hooks first (tools/plugin_hooks.py, set on the tool by
  chat/execution.py:_attach_plugin_hooks): AgentTool.prepare_arguments applies
  argument overrides (agent and preset hooks), runs the command hooks, and
  applies the overrides again, all before decide_call; a deny or an ask that the tool cannot ask returns
  a ToolResult; otherwise their input goes to the card and the call, and
  Run.record_executed_arguments saves it, so an approved call runs with what
  the user saw and does not run the hooks again (tool_call.executed_arguments;
  the model's history keeps the model's arguments)
agents/tool_execution.py:ToolBatch.decide_call   (direct calls, and program calls
  through ToolInvocation.nested_calls, a NestedCallGate)
  -> coordinator ToolApprovals = chat/run_store.py:ChatRunStore.request_approval
     -> tools/interface.py:Tool.call_approval_details(run ID, call ID, arguments):
        a hook's ask, kept by run ID and call ID (runs of a turn share tools
        and provider call IDs repeat), adds its reason to the card
     -> tools/interface.py:Tool.approval_details(arguments, run ID, call ID),
        the IDs that the call runs with (the browser keys its site check
        by them), before any
        database work of the run (a tool that reads for its card, such as a
        delete of files or a publish of a page's data requests, opens a short
        session of its own and never raises): None -> run; else the card's
        headline and payload
        (default: the tool's display name and the call's arguments); a
        details builtin_action replaces the scope's built-in key for this
        call, so its session grant covers only that key (the browser site
        approvals)
     -> scope.auto and no hook ask_reason: chat/auto_approval.py:decide_auto_approval, inline on the
        run's thread with no database session (LLMFlow.AUTO_APPROVAL; a
        decision model's DecisionClient answers one predicate, safe at a
        probability >= 0.9, with no reason; no model, an error, a timeout or a
        refusal -> requires_input)
        safe -> chat/tool_approvals.py:record_auto_approval   APPROVED row,
          decided_via AUTO_MODEL, decision_reason (current_auto_policy, as
          an admin can change the action, or the user the chat's mode for a
          built-in action, while the model decides: Blocked now -> disabled
          result; Ask now -> as requires_input)
          -> ToolProgress(ToolAutoApproval) -> decide_call publishes
          it on the call's card (tool_approval_request + tool_approval_resolved
          "approved", auto_approved, reason) and the call runs
        requires_input -> the Ask path below
     -> chat/tool_approvals.py:open_tool_approval(can_wait: interactive run)
        session grant (action_now_blocked is false) -> run, also in a run
        with no approver
        else no approver -> agents/tool_execution.py:cannot_ask_result
        else ApprovalRequest row (headline, payload)
          -> PendingToolInput(display_name, display_arguments)
     the runtime marks the request PendingToolInput.approval
  a direct call waits in the run; a program call parks its cell's program
  renderer sends tool_approval_request on the call's (or the run call's) card
the run suspends when only such waits remain and its work is idle (see
  ToolInvocation.run_work)
ChatRunStore.poll_control   one park pass over every owned run, once a second;
  first it gives each owned run the decisions saved for its waiting requests
  (_saved_answers -> Run.submit), so a decision applies while the run is live
  ChatRunStore.may_park: suspended, idle, every wait is an approval request,
    a question (a `RESULT` request that no `ToolApprovals` opened), or a
    waited-for run that is
    parked or ended
  -> ChatRunStore.handoff   persist_checkpoint_files (dumps under unique IDs)
     -> db/chat_checkpoint.py:publish_checkpoint__no_commit   SUSPENDED, with
        child_run_ids and dump_file_ids; dumps of a replaced checkpoint go
     a failed save deletes its dumps; RunNotTransferable and transient storage
     errors (FileStore.is_transient_error) keep the run, and a later poll
     tries again; a deleted chat parks nothing
  root -> on_root_parked -> chat/execution.py:ChatTurnExecution._root_parked
     -> stop(awaiting_user); the stream keeps naming the response
every turn and agent host, at its end: hands its admission to the resume of a
  parked root that can continue (chat/execution.py:root_response_resumes),
  else releases
POST /chat/approvals/{id}/decision (public)   db/approval_request.py:record_approval_decision__no_commit
POST /chat/question-requests/{id}/answers (public)
  db/question_request.py:resolve_question_requests__no_commit (card: the row;
  a typed message: every open question of the nearest turn root or
  background agent of the named row and of its foreground agents; the named
  row must be among them, else 409 and nothing is saved; `answered_question_request_ids` in the response
  names them, and the clients show only those as answered; 409 while an
  approval of those responses waits; the query hook processes typed text
  and card notes first; a repeat of the saved
  answer is 200;
  an MCP form's values must pass its schema, except its `pattern` checks,
  which the server runs, with the formats date, date-time with an offset,
  email and uri, else 400; `decline` declines
  an MCP form: outcome DECLINED)
  -> chat/process_message.py:dispatch_pending_chat_messages(mcp_headers,
     decided_response_id)   the decided response's resume starts first, inline
  -> response continuation {stream_id, response_ids} when a resume turn
     writes the decision's response after the dispatch
dispatch: ChatInbox.resumable_runs (db/chat_checkpoint.py:resumable_parked_runs)
  root response, any branch -> resume turn (new stream ID) -> ChatRunStore.resume
  agent run -> the store of its branch (_dispatch_messages) -> ChatRunStore.resume
  ChatRunStore.resume: claim, answers from the rows
     (chat/run_store.py:_saved_answers, also for a Stop: tool_answer,
     chat/tool_questions.py:question_answer)
     -> Agent.resume(answers) -> input_ended (answer) -> tool_approval_resolved
        or tool_question_resolved
     (a SESSION_GRANT decision is a standing answer -> "approved_for_chat")
  resume turn and agent host: the parked run's own model, tools and filters
     (db/chat_checkpoint.py:parked_response_settings)
  a resume turn that fails before its run exists -> fail_suspended_response,
     except a transient error (RETRYABLE_START_ERRORS): dispatch retries it
     after RESUME_RETRY_DELAYS_S
  an agent host that cannot start -> fail_suspended_response for the agents
     it would resume, except a transient error, a conflict or a rate limit,
     which keep them parked for a later dispatch
user Stop: chat/execution.py:ChatTurnExecution._poll_control
  -> ChatRunStore.reject_waiting_inputs   REJECTED by USER where decision IS
     NULL, for the root and its foreground descendants, and the root's
     questions CANCELLED where outcome IS NULL; each run is
     cancelled with its answers (Run.cancel(answers=...))
a program call that stops waiting while its run goes on
  -> ToolApprovals.withdraw_input = ChatRunStore.withdraw_input
     -> an approval EXPIRED if it still waits; a question or form CANCELLED
        if it has no outcome
  -> input_ended (the answer the run recorded, or none -> "cancelled")
a run that ends: input_ended for each wait, with its recorded answer; a direct
  call whose answer denies it or supplies its result keeps that result
  ChatRunStore.release closes what is left by response (EXPIRED; a root's
  questions CANCELLED)
session load: db/chat_response.py:read_response_replay_data (ended and
  suspended responses; agents' requests at the call that started the agent)
  -> chat/presentation.py:replay_response   request + resolved on the call's
     card (an AUTO_MODEL row -> "approved", auto_approved, decision_reason); a
     root's questions the same way
```

A decision row is the only channel between the API pod that takes the
decision and the pod that owns the run. The `approval_request` row holds the
session, the waiting response (`chat_message_id`), the `integration_id`, the
action (`integration_action_id` or `builtin_action`), the decision, and for the saved record the step's call that shows the card
(`tool_call_id`), the tool name, and the card's headline (`display_name`) and
payload (`arguments`) from `Tool.approval_details`. The payload is the tool's
`ToolApprovalDetails.payload` (`PendingToolInput.display_arguments`), or the
call's arguments when the tool gives none (`chat/renderer.py`). The live card reads the
same two values from `PendingToolInput`, so a live card and a replayed card are
the same, and a built-in tool's card needs no client change. The sandbox proxy keeps its own `action_approval` table
([[sandbox-egress-proxy]]). The table, the decision route and the card are
general, so future sandbox-proxy network approvals can reuse them. An
"approve_session" decision is a session grant: it also approves the action's
other pending rows of that integration and action in the chat session, and
`chat/tool_approvals.py:open_tool_approval` lets later calls run with no row
unless the policy is now Blocked. A row names its action by
`integration_action_id` (`ON DELETE SET NULL`), and a built-in action by
`builtin_action` (an `onyx:` key). A new row leaves the old `gated_app_id`
column NULL. Deleting an integration or its action leaves the row with
neither; an approval of that row saves a rejection by the policy
(`db/approval_request.py:approval_scope`). No policy blocks a built-in
action, and its session grant matches rows with the same `builtin_action`
(`db/integration_policy.py:get_session_granted_builtin_actions`,
`db/approval_request.py:grant_session_to_pending_requests__no_commit`); an
integration grant matches rows with the same action id
(`db/integration_policy.py:list_session_granted_actions`). The code that builds a built-in tool must
resolve the run's `ApprovalMode`, as
`integrations/policy.py:decide_action_policy` does for integrations: under
`RUN_WITHOUT_ASKING` it sets no scope
(`chat/execution.py:construct_chat_tools` clears the scope of the sandbox
tools and of the page tools).

**Policy order** (`integrations/policy.py`):
saved values are Allow < Ask < Blocked (`SavedPolicy`; migration
`19193600e40c` turned each saved Auto into Ask). `EffectivePolicy.AUTO` is
only a run value, between Allow and Ask (`EffectivePolicy.stricter`).
(1) the admin value: the admin row of the action, else the admin default row
(`action_id` NULL), else `integration_action.default_policy`, else Allow for a
read-only action and Ask otherwise. (2) The admin value is
locked when it is Blocked or `users_can_save_always_allow` is false. (3) The
link setting of the agent or task: Blocked blocks; Ask asks unless the admin
blocks; Allow replaces the admin value unless locked; Inherit keeps the
admin value. (4) The user's Blocked blocks and the user's Ask makes Allow
stricter; the user's Allow replaces Ask unless locked. (5) A chat grant turns
Ask into Allow. (6) `ApprovalMode.NO_APPROVER` turns Ask into Blocked;
`RUN_WITHOUT_ASKING` turns Ask into Allow, so evals never ask the model.
(7) A chat has an approval mode (`ToolOptions.approval_mode`: `default`,
shown as Manual, or `auto`). In the Auto mode (`ToolOptions.chat_auto`), an
Ask that is left becomes Auto, unless the Ask is the locked admin or link
value (the user's own Ask over an admin or link Allow still becomes Auto). A
task link takes the mode too (`integrations/policy.py:with_chat_auto`): an
automation run's chat is always Auto. A Discord bot run, and a Slack bot run
in a public channel or with `SLACKBOT_V2_ENABLED` off, is `NO_APPROVER`, so
step 6 blocks first. An `always_asks`
action skips the user's Allow and steps 5 to 7, so it never reaches the Auto
Approve Model. No link that holds the integration
blocks each action. `integrations/policy.py:decide_action_policy` applies the
order to loaded values; `resolve_action_policies` loads the rows for the actions
that its caller passes. The approval re-check
(`chat/tool_approvals.py:action_now_blocked`, also in the decision route) and
the command approval re-check
(`server/query_and_chat/command_approvals.py:_command_choice`) both use
`integrations/policy.py:current_chat_action_policies` and `recheck_approval`
(Blocked, or an action that asks or is Auto now but did not ask before;
the chat's current approval mode decides Auto),
with no chat grant. For a tool approval, the agent is the one that wrote the
waiting response (`db/chat.py:get_responding_agent_id` with its
`response_id`; a subagent's conversation has the agent of its root
response, or the agent that Onyx called or that the user named), so the
approval of an agent that the user named with `@` checks that agent
([[core-chat-loop#mentioned-agents]]). That
agent's integrations alone apply: no merge with the other agents that Onyx
called in the chat. Each caller names the agent
(`integrations/policy.py:CallAgent`): the agent of a saved response, or a
known agent, such as the run's agent in a run with no store
(`StorelessAutoApprovals`). A response that the user does not have names no
agent, and each action is Blocked. The command re-check uses the agent that
started the command (`approval_cache.command_agent`). A command with no
agent key is Blocked. A failed first read of the key, before the decision
is saved (`server/query_and_chat/command_approvals.py:CommandAgentUnreadable`),
returns a retryable `SERVICE_UNAVAILABLE` and saves nothing. A failed read in
the grant scan, after the decision is saved, keeps that decision and leaves
the requests that the grant covers waiting. It reads the agent links that construction reads
(`integrations/policy.py:agent_link_settings_by_integration`), so an
integration that the user has no access to, or that the user turned off on the
default agent, is Blocked.

---

## Contracts and traps

1. `credential-resolution-single-point` **`resolve_connection` is the only
   place that picks a credential.** Chat construction and MCP execution reach
   it through `integrations/call_credentials.py:resolve_call_credentials`, and
   so does the sandbox proxy. A mode never falls back to the other one.
2. `oauth-always-per-user` **An OAuth grant belongs to one connection.** An
   `individual` integration keeps a grant per user. A `shared` integration has
   one organization connection, and only a manager of the integration makes it
   (`integrations/oauth.py:_check_may_connect`). The OAuth client registration
   is shared configuration.
3. `token-forwarding-full-manager` **Forwarding a login token is a full-manager
   decision.** `passthrough_auth` and `PT_OAUTH` send each chatting user's Onyx
   token to the admin's URL.
   `backend/onyx/integrations/service.py:create_integration__no_commit` and
   `update_integration__no_commit` let only a global `MANAGE_ACTIONS` holder
   set the `onyx_login` method, also through the `/admin/tool/custom` aliases.
   Keep it opt-in.
4. `guarded-client-factory` **Every outbound MCP request must use the guarded
   client factory**, `server/features/mcp/ssrf.py:mcp_ssrf_httpx_client_factory`.
   The SDK builds URLs from server responses. A new call that makes its own
   `httpx2.AsyncClient` reopens SSRF. The SDK reports an HTTP error answer as
   an `MCPError` without its status;
   `server/features/mcp/client.py:_transport_error` turns it back into
   `httpx2.HTTPStatusError` (or `TimeoutError` for `-32001`), so the 401 and
   403 checks (`has_unauthorized_response`) keep working.
5. `mcp-schema-from-db` **MCP tool schemas come from the database.**
   `tools/tool_constructor.py:_construct_tools_impl` builds each `MCPTool` from
   the stored `integration_action` rows. A change on the remote server
   reaches the model after a refresh
   (`POST /admin/integrations/{id}/actions/refresh`, which calls
   `backend/onyx/integrations/kinds/mcp_server.py:fetch_mcp_actions`), a
   create of a public server, or an update of the server URL or the transport.
   An update to a server that does not answer leaves its actions unavailable
   until a refresh. Chat also
   refreshes by itself: `integrations/chat_tools.py:build_integration_chat_tools`
   calls `integrations/service.py:refresh_mcp_actions_in_background` for each
   MCP integration that gave the turn tools, or that has no available action. A cache key
   (`mcp_actions_refresh:<id>`, `MCP_ACTIONS_REFRESH_INTERVAL_S`, one hour)
   allows one refresh for each integration in that time, in a thread, with
   no acting user: no member's saved values or `{user_email}` reach the
   server, and a server whose headers need them fails to resolve and is not
   refreshed. The server rejects a call of a tool that
   the caller's credential does not list. Discovery
   (`server/features/mcp/client.py:_list_all_tools`) reads every page of the
   tool list, at most `MAX_TOOL_LIST_PAGES`. Only an absent `nextCursor` ends
   it: a cursor is opaque, and `""` is one. All responses of one discovery
   (`discover_mcp_tools`, for create, refresh and the key check) share a
   16 MB limit (`MAX_TOOL_LIST_BYTES`). A failed
   page, a repeated cursor, too many pages or too many bytes raises, so no
   sync runs on a partial list.
   A 2026-07-28 server can send a `ttlMs`
   cache hint on its tool list; a public hint longer than the hour holds the
   key that long, up to a day (`_refresh_mcp_actions`). A private hint, or a
   shorter one, changes nothing. The key holds a token of the refresh that
   set it, and only that refresh extends it (`renew_if_value`). An update
   that changes the server URL or the transport deletes the key, so a
   refresh of the old server cannot hold back the new one. That refresh is
   additive ([[#sync-upserts-by-key]]): it adds actions and updates the
   descriptions and schemas of existing ones. It deletes no action, and it
   keeps each existing action's read-only mark and default policy unless the
   listing is more cautious: a server must not raise a tool's default to
   Allow without an admin refresh. An
   individual-auth integration gets no chat refresh at all
   (`integrations/service.py:_refresh_mcp_actions` returns first): one
   member's credential can list tools, descriptions and argument choices
   about that member's account, and every member sees the catalog. There,
   only an admin refresh changes the tools, and it only adds and updates
   them. A refusal in that refresh does not mark the
   credential rejected (`fetch_mcp_actions(reject_credentials=False)`): it
   lacks the MCP headers that a chat request can add. A connection Test
   (`load_mcp_actions_for_test__no_commit`) does mark it: when every server
   refuses the credential, the connection is Needs reconnect. New tools from the automatic refresh run under the
   admin default row ("Default for New Actions") or their own default, with no
   admin review. Onyx does not handle `notifications/tools/list_changed`: each
   call opens its own short session, so the server has no session to send it
   on. OpenAPI tools need no refresh. The refresh saves
   the declared `outputSchema` and `annotations.readOnlyHint`, which sets the
   default policy of the action. The admin refresh uses the organization
   connection of a shared server and the acting admin's own connection of an
   individual server. There, no usable connection, or a 401 or 403 from the
   server, gives a 400, and other failures give a 502; the chat refresh only
   logs them.
6. `sync-upserts-by-key` **A listing upserts actions by key, and only an
   authoritative listing deletes.**
   `db/integration.py:replace_integration_actions__no_commit` upserts each
   action by `(integration_id, key)` with ON CONFLICT and sets
   `available`, so a row keeps its id while the tool exists. Every reference
   uses that id: the policy rows, the agent and task settings, the approval
   requests, the chat tool options and parked calls. The key is only a label.
   One rule decides deletes. An authoritative listing sees each action of its
   sources, and deletes the rows of those sources that it leaves out; the
   cascade deletes their policies and agent and task settings, and an
   approval request keeps no action (`ON DELETE SET NULL`). For MCP, only a
   listing that an admin started with the organization connection or no
   sign-in is authoritative (`integrations/service.py:_save_mcp_actions`:
   `by_admin` and an `auth_mode` that is not individual). The API kinds
   are authoritative over their sources, because the stored settings give
   the whole list (`integrations/kinds/api.py:sync_integration_actions__no_commit`).
   Each other listing (the chat refresh, a member's sign-in, an admin refresh
   with an individual sign-in) only adds and updates, and cannot make an
   existing action less cautious: one member's credential can see fewer
   tools than the server has. A tool that the server renames is a new action
   with a new id; the settings of the old key do not apply to it.
7. `mcp-tool-user-id-none` **`Tool.user_id` is not the owner.** The owner is
   `integration.owner_user_id`. Check rights with
   `integrations/service.py:manages_integration`, never with
   `tool.user_id == user.id`. `integrations/service.py:admin_detail` returns
   `header_template` only to a manager, and masks each value with no
   placeholder, because the migration put static header secrets there.
   `keep_masked_values` keeps the stored value when a client sends a masked
   value back. Only a manager reads `ToolSnapshot.custom_headers` values,
   with the partial mask that the Terraform provider compares
   (`server/features/tool/api.py:_openapi_snapshots`). Agent responses
   (`server/features/persona/`) give every reader no header values.
8. `access-grants-default-chat-only` **Integration access gates chat, not
   server grants or plugins.** Chat offers an integration's actions to each
   user who can use the agent and has access to the integration, when the
   agent links it (`integrations/chat_tools.py`). The user's on/off choice
   applies only on the default agent. The agent link, a plugin, and old
   server grants give no access in chat. In the chat of a scheduled run, the
   task's current links replace the agent's, also after the run ends
   (`integrations/policy.py:chat_integrations`,
   [[craft-scheduled-tasks#task-choices-default-ask]]).
9. `destination-change-deletes-credentials` **A changed URL or sign-in
   setting resets connections.** `integrations/connections.py:sign_in_settings_for`
   includes `sign_in_host`: the catalog key and its authorization server, the URLs of the MCP servers of a custom integration (on or off), or the OpenAPI server URL
   (without a trailing slash, which older releases kept), the
   GraphQL endpoint URL. An admin PATCH that changes it
   sets every connection to Needs reconnect. A new destination must never
   receive credentials that were given for the old one. Only a global action
   manager can change the destination or headers of an Onyx login
   integration.
10. `setup-fingerprint` **A new sign-in setting must join the sign-in
    fingerprint.** An OAuth return can arrive minutes after the start.
    `integrations/oauth.py:_configuration_fingerprint` rejects it only when the
    settings changed. A setting left out is overwritten without a conflict.
11. `expected-failure-tool-response` **An expected failure returns an error
    `ToolResult`.** `tools/tool_implementations/mcp/mcp_tool.py:MCPTool._run`
    preserves `CallToolResult.isError` as a failed result without marking
    credentials for reauthentication. A code mode program gets that
    CallToolResult and does not raise (see [[code-execution]]). One typed
    view (`tools/tool_implementations/mcp/results.py:result_view`) is what the
    model reads, what `tool_result` saves and what the chat renders after a
    reload: `{"tool_result": text}`, or `{"structured_content": value}` with
    `"text"` only when the text says more than the value. The result packet
    carries `integration_kind`, and the web unwraps a payload only when it is
    `"mcp"`. A text block that
    is the value's JSON, or the text of a `{"result": value}` wrapper, is
    left out. When the output schema has `x-fastmcp-wrap-result`, the model
    reads the wrapped value, not FastMCP's `{"result": value}` object. Image, audio and blob blocks become chat files
    (`file_store/utils.py:save_chat_output_file`, stamped with the chat
    session, so only the chat's readers open them); `"media"` gives the model
    the name, type and ID of each file, and `CustomToolCallSummary.files`
    lists them. Each request gives the images of a direct call to a model
    with vision, or a marker to one without, in the tool result on routes that take images
    there and after the step's tool results on others
    (`chat/tool_images.py`, see [[context-assembly]]); the image note
    (`IMAGE_NOTE`) is saved, so it does not depend on the model. A text resource blob (`server/query_and_chat/chat_utils.py:
    is_text_mime_type`) also gives its text, up to
    `MAX_MCP_INLINE_TEXT_CHARS` for all text files of one result, below the
    sandbox spill size and the incognito history limit; a spill keeps
    `files`. Other files give no content, and `load_chat_file_by_id` loads a
    `CHAT_IMAGE_GEN` file that is not text as `ChatFileType.BINARY`
    (`tool_output_chat_file_type`), so no reader decodes audio as text. A
    code mode program gets each saved file's ID in its block's `fileId`
    (`program_call_result`), and the model sees the image only when the
    program shows it with `image(fileId)` (see [[code-execution]]). A tool file is the chat's at once, by its stamp
    (`db/access.py:is_chat_output_file_of_session`), and so is a file that
    the chat published, by its artifact: the session file endpoint,
    `read_file` and MCP file references accept it in the same turn and after
    an approval resume. `tools/tool_constructor.py` adds `read_file` to every turn whose
    agent has an MCP tool or whose branch has a tool file descriptor
    (`chat/files.py:collect_available_file_ids`), also with a vector DB and
    when the agent does not list it. The terminal save
    (`db/chat_response.py:save_chat_turn`, from `ToolCallInfo.tool_files`)
    adds each file to the answer's `files` with `tool_output: true`; a
    subagent's save adds its files to the run's root response too
    (`root_response_id`), since `spawn_agent` children save after the root
    response in their own session. Both adds take the message's row lock
    (`_add_message_files__no_commit`). Later turns then find the files like
    attachments, with the session file source `tool`; `convert_chat_history`
    reads attachments only from user messages, so a tool file is never
    inlined twice. A content-free turn has no tool calls, so it adds none.
    The Slack thread copy (`add_chats_to_session_from_slack_thread`) drops
    tool file descriptors, so one chat's delete never deletes a file that
    another chat lists. With sandbox tools, each step's tool files are copied
    into attachments/tools/ (`tools/tool_implementations/sandbox/file_copies.py:TurnToolFiles`, offered
    from `chat/agent.py:_after_step`), and later turns place them there with
    the chat files (`chat/files.py:place_chat_files`); see [[code-execution]].
    The tool already ran, so a media problem never fails the call: a file
    store error, invalid base64, a file above `MCP_FILE_MAX_BYTES`, a total
    above `MAX_MCP_RESULT_FILE_BYTES`, or more than `MAX_MCP_RESULT_FILES` files
    omits the file with a note. Result and block `_meta` stays out of the
    model's context and out of a code mode program's CallToolResult. Onyx does
    not check a result against the saved `output_schema`: a server can change
    a schema before the next refresh, and a stale copy would fail good calls.
    A hard chat delete deletes the media files through the saved
    tool calls that list them (`db/chat.py:_tool_result_file_ids`). In a
    chat, the content of a file field becomes a file reference before this
    view ([[#mcp-file-fields]]).
    Transport exceptions report an auth error for a 401,
    `MCPReauthenticationRequired`, or auth words in the message.
    `tools/tool_implementations/api_app/rest_tool.py:ApiTool._run` returns a
    failed result for a blocked destination, a timeout, a connection error
    or a redirect (`tools/tool_implementations/http_request.py:send_tool_request`,
    which the app tools also use), and flags only 401 and 403. Both put a
    `CustomToolCallSummary` in `details`, which the chat renderer draws:
    `ApiTool` fills its `error`, and `MCPTool` puts an `{"error": ...}`
    object in `tool_result`. In a chat with a sandbox, a large output goes to
    the VM, and the summary keeps only its preview in `spilled`
    ([[code-execution]]). Other `ApiTool` exceptions reach `Tool.run`,
    which gives the model "Tool failed with error: <exception text>" and the
    user no error detail ([[tools-framework#run-errors-become-results]]).
12. `reauth-mark-if-current` **A rejected credential is marked only if it is
    the one the call used.**
    `MCPTool._run` marks an API key or OAuth2 connection Needs reconnect for a
    401 through `integrations/call_credentials.py:mark_credential_rejected`. It locks
    the connection row that the call read (`connection_id`) and marks it only
    when the row still holds the key the call sent
    (`CallCredentials.secret_fingerprint`). A key saved during the call stays
    connected. For OAuth2, `server/features/mcp/oauth.py:OnyxOAuthClientProvider`
    records the access token that got the 401, which can be a token that the
    call renewed, and the mark compares that token instead. A failed refresh or
    a 403 does not mark the connection.
13. `cancel-in-flight-request` **Chat cancellation stops an active MCP request.**
    `tools/tool_implementations/mcp/mcp_tool.py:MCPTool._run` passes its
    invocation signal to `server/features/mcp/client.py:call_mcp_tool`.
    The synchronous client cancels and drains the request coroutine before
    raising `AgentCancelled`. This bypasses ordinary tool error recovery and
    records `cancelled`, not `error`, in MCP call metrics.
    `utils/threadpool_concurrency.py:run_until_cancelled` owns coroutine cancellation
    and cleanup. The MCP client supplies signal callbacks and `AgentCancelled`.
    A result that already completed wins a concurrent cancellation. Discovery
    calls that have no signal keep the existing synchronous behavior. Stopping
    the local request cannot undo work already performed by the remote server.
14. `chat-approval-needs-waiting-client` **Every client handles approvals;
    any run of a signed-in owner's chat can wait.**
    `chat/run_store.py:ChatRunStore.request_approval` opens the request for
    the root run and for agent runs alike. An anonymous user and a
    `USAGE_ONLY` incognito turn (no run store) cannot wait:
    `chat/process_message.py:prepare_chat_turn` sets `NO_APPROVER`, so no Ask
    action is built, also in the Auto approval mode (step 6 blocks Ask
    before step 7 can make it Auto). A `USAGE_ONLY` turn still attaches
    `chat/tool_approvals.py:StorelessAutoApprovals`, but no Auto call
    reaches it now. The runtime's "this run cannot ask" error stays as a
    safety net. Nothing about approvals goes
    into the system prompt or tool descriptions. The root agent's question
    tool ([[tools-framework]]) asks the user where an approval can wait: a
    signed-in user's single-model turn that keeps content, asks for approval
    and is not a bot turn without a Slack thread, so no Discord turn and no
    Slack slash command (`chat/process_message.py:prepare_chat_turn`,
    `ChatTurnSetup.question_tool`). A question parks and resumes through the
    same flow, and its rows are `question_request`
    (`chat/tool_questions.py`). Turns the server starts (queued messages,
    agent-result follow-ups) can wait too. The non-streaming API reads the
    whole stream: `chat/process_message.py:gather_stream_full` returns the
    requests that the stream asked and did not resolve when its last stop is
    `awaiting_user`, in `ChatFullResponse.pending_tool_approvals`, and the
    questions in `pending_tool_questions`. The
    run's `ApprovalMode` (`ChatTurnSetup.approval_mode`,
    `construct_tools(approval_mode=...)`) decides what Ask does: the Slack
    bot passes `INTERACTIVE` with `SLACKBOT_V2_ENABLED` on, else
    `NO_APPROVER` (the runtime makes it `NO_APPROVER` for the
    anonymous user, so Ask is Blocked and not built there), evals pass
    `RUN_WITHOUT_ASKING` (Ask runs), and
    `server/query_and_chat/chat_backend.py:handle_send_chat_message` passes
    `NO_APPROVER` for the Discord bot's service API key. Authentication marks that key
    (`db/api_key.py:ApiKeyAuthResult.is_discord_bot`: no owner and the bot's
    name, which no key can be renamed to) on `request.state`, so the send
    route opens no extra session. The client-supplied
    `SendMessageRequest.origin` never changes it.
15. `chat-approval-durable-wait` **A waiting response is saved, not held.**
    A run parks when it is suspended and idle and all of its waits are on
    people (`chat/run_store.py:ChatRunStore.may_park`): its approval requests
    in `Run.pending_inputs`, its questions there (a `RESULT` request that no
    `ToolApprovals` opened; the root question tool makes one, and so does a
    root call that waits for the user to connect an integration), its
    unfinished foreground children and, for a
    subagent, its unfinished delegated runs, each of them parked. A wait on a
    run that still runs keeps the waiter resident. One park pass in
    `ChatRunStore.poll_control`, at the inbox poll interval, hands off every
    owned run that may park, the root included. The root reports its park
    through the store's `on_root_parked` callback
    (`chat/execution.py:ChatTurnExecution._root_parked`), and its stream ends
    with `OverallStop(awaiting_user)` (`chat/presentation.py:overall_stop`);
    an agent run's release dispatches. A parked root stays in its stream's
    `response_ids`, so `model_index` still indexes them. A park that raises
    `RunNotTransferable` (the run changed), a transient cache, database or
    file store error keeps the run, and a later poll tries again; the
    configured file store classifies its own errors
    (`file_store/file_store.py:FileStore.is_transient_error`, for S3, Azure
    and GCS; a denied access or a missing bucket does not retry). Another
    error cancels the run. A deleted chat parks nothing
    (`publish_checkpoint__no_commit` locks the root chat row), and a soft
    delete ends the parked responses that it reads after its commit. `ChatRunStore.handoff` saves the
    checkpoint with the foreground child runs it waits for and the dumps of its
    parked programs (`db/chat_checkpoint.py:publish_checkpoint__no_commit`,
    columns `child_run_ids` and `dump_file_ids`), sets `SUSPENDED` and releases
    the lease. A save that fails deletes the dumps that it saved. An agent
    run's checkpoint binds to its agent's saved runs before it
    (`ChatRunStore._child_context`), which `ChatRunStore.resume` rebuilds on
    any pod. `ChatRunStore.release` keeps the rows of a handed-off run.
    Requests have no deadline. `server/query_and_chat/chat_backend.py:decide_approval` saves
    the decision (`db/approval_request.py:record_approval_decision__no_commit`,
    conditional on `decision IS NULL`) and calls
    `chat/process_message.py:dispatch_pending_chat_messages` with the body's
    `mcp_headers`, which are not saved. The headers reach every turn or agent
    host that this dispatch starts, and the dispatch that those start when
    they end; a resume that a status read starts has none. The route returns
    `continuation` (`ApprovalDecisionResponse`: the stream ID and its
    response IDs) only when, after the dispatch, a resume turn writes the
    request's response (`ProcessingStream.resumed`). That can be the stream
    that already ran: a resume turn whose answer asks again, decided during
    its resident wait, or with one of two requests decided. A decision while
    the first turn of the response, or a multi-model sibling, still runs gets
    null, and the resume follows when that turn ends. Dispatch reads `db/chat_inputs.py:read_chat_inbox`, whose
    `resumable_runs` come from one query,
    `db/chat_checkpoint.py:resumable_parked_runs`, over every branch of the
    chat: a response is parked only while it is `SUSPENDED` with a
    checkpoint row, and it continues once none of its rows, approval or
    question, waits, none
    of the child runs that its checkpoint names is unfinished and, for a
    subagent, none of its delegated runs is unfinished. A leaf resumes first
    and its parent after it ends. A resumable root response, on any branch,
    continues before any queued turn. For the decision route, the decided
    response goes first and its turn starts synchronously, so the new stream
    ID (`db/chat.py:reserve_stream_id`) is published before the route returns;
    other callers start it on a thread. The decision route skips the
    processing check and lets the admission claim decide. Admission runs one
    turn at a time, so the parked responses of a multi-model turn continue one
    after another, each turn's end dispatching the next. Every turn and agent
    host hands its admission over at its end when a parked root can continue
    (`ChatTurnAdmission.release(hand_off=...)`, with the check
    `chat/execution.py:root_response_resumes` under the admission lock; a
    chat with no checkpoint row answers it with one EXISTS read). Examples
    are the turn that parked the root, a resume that ends while a sibling's
    decision waits, and an agent host that held the chat during a root
    decision. So after any release the chat shows processing until the
    resume publishes its stream. A resume turn runs on the model, tools and
    search filters that the response ran with: its checkpoint saves the model
    configuration and the request's tool options
    (`ResponseCheckpoint.model_configuration_id`, `.tool_options`; the
    integration tables migration removes `tool_selection` from older
    checkpoints, so they resume with the tools of their agent), and
    `prepare_chat_turn` uses them
    instead of the chat's current model and saved options. It checks
    document-set access again. An agent host uses those of the first parked
    agent that it resumes. A restored run whose saved preferred tool matches
    no tool of the turn runs without the preference
    (`chat/agent.py:_offered_preference`).
    Resumable agent runs resume in the store of their branch, selected or not
    (`ChatRunStore._dispatch_messages`), with no stream; dispatch starts an
    agent host (`chat/execution.py:host_agent_work`) for the selected branch,
    or for a parked run's branch, when no running child keeps a store
    scanning. Each resumed run is rebuilt at its depth
    (`chat/restoration.py:restore_chat_agent`); a resumed root has the agent
    tools when its saved step declared them. A session grant decides the
    action's sibling rows, so one decision can resume the response. `_dispatch_after_release` and the status
    route's background dispatch catch a decision saved before the handoff
    finished. The continuation is a `ChatTurnExecution` whose setup has
    `resumed_response_id`: it replays the saved response
    (`chat/presentation.py:ResponsePresenter.replay`, which keeps the waiting
    calls' renderers open), then `ChatRunStore.resume` claims the checkpoint
    once (`db/chat_checkpoint.py:claim_checkpoint__no_commit`; a second claim
    gets None) and answers each waiting request from its row
    (`chat/tool_approvals.py:tool_answer`; a deleted row is "no longer
    available"). A saved call whose tool is gone or whose parameters changed
    gets `agents/tool_execution.py:UNAVAILABLE_CALL_MESSAGE`. Any failure of a
    resume turn before its run exists, such as a gone model or saved state,
    ends the response through `chat/run_store.py:fail_suspended_response`:
    failed, its rows ended, its checkpoint and its parked programs' dumps
    deleted, so no retry repeats it. `chat/run_store.py:resume_failure` picks
    the failure that the response is saved with and that the stream shows:
    saved data that the running code cannot read gets `RESUME_UPDATED_MESSAGE`,
    which says that Onyx was updated; other failures get
    `RESUME_FAILED_MESSAGE`. Saved data is read in three places, which turn a
    pydantic validation error into `chat/checkpoint.py:CheckpointVersionError`:
    `db/chat_checkpoint.py:claim_checkpoint__no_commit`,
    `chat/checkpoint.py:deserialize_checkpoint` and
    `chat/restoration.py:restore_chat_agent` (feature state). A transient error
    (`RETRYABLE_START_ERRORS`) keeps the response suspended; the turn does not
    hand off, and its release asks dispatch for `retry_resume`, which
    dispatches again after the next of
    `chat/process_message.py:RESUME_RETRY_DELAYS_S` (on the shared
    `call_later` timer). A dispatch that cannot prepare the turn ends the
    response the same way, except for a transient storage error, which
    retries the same way, and a conflict or a rate limit, which a later
    dispatch retries: the turn that holds the chat hands it over when it
    ends. After the last retry, a status read's dispatch tries again. An
    agent host that cannot start saves its child work as failed runs. A rate
    limit keeps the decided agents parked with their decisions, and a later
    dispatch, such as a release's or a status read's, resumes them. Any other
    error except a transient one or a conflict ends them with
    `fail_suspended_response`, so the status stops reporting active agents. A user Stop of a live
    turn (the chat's stream Stop key, read by
    `chat/execution.py:ChatTurnExecution._poll_control`) first calls
    `ChatRunStore.reject_waiting_inputs`, which saves `REJECTED` by `USER`
    for the root run and its foreground descendants, the runs that the Stop
    cancels, under the same `decision IS NULL` condition, and `CANCELLED` for
    the root's open questions, so an answer that races the Stop keeps
    whichever saved first. Each of those runs is then
    cancelled with the saved answers (`Run.cancel(answers=...)`), so it
    applies them only once it sees the Stop; the run's
    requests end with those answers, a question call keeps its result for
    the next turn's history, and a cancelled turn still sends
    `tool_approval_resolved` and `tool_question_resolved`
    (`ChatTurnExecution._publish`). Background agents keep running and keep
    their requests. A suspended response runs nothing, so a Stop finds no
    turn: the stop route only pauses the queue, and the requests still wait.
    Stop on an agent in the activity menu
    (`server/query_and_chat/chat_backend.py:stop_chat_subagents`) sets each
    active agent's Stop key, saves the user's rejection of their rows, then
    cancels the live ones and ends the parked ones
    (`chat/run_store.py:stop_response`). A store that finds a parked run
    resumable after those rejections reads its Stop key and ends it instead
    of resuming it (`ChatRunStore.resume`). Soft
    deleting a chat ends its parked responses the same way
    (`server/query_and_chat/chat_backend.py:_end_parked_responses`); a hard
    delete removes them with the chat. The checkpoint row owns its dumps,
    which are saved under unique IDs: ending a checkpoint
    (`db/chat_response.py:finish_checkpoint__no_commit`, also through
    `db/chat_checkpoint.py:interrupt_response__no_commit`) or replacing it
    returns its dumps, and the caller deletes them after commit
    (`file_store/staging.py:delete_files_best_effort`). Ownerless repair
    (`chat/run_store.py:interrupt_ownerless_responses`) keeps a parked
    response, which has no owner by design, and ends a `RUNNING` response or a
    `SUSPENDED` one without a checkpoint, with its rows; the inbox lists such
    a selected response for repair. Only a parked selected response blocks sends
    (`server/query_and_chat/chat_backend.py:_reject_while_user_input_waits`); a waiting agent does
    not. A send that the route let through before the response parked fails
    in `prepare_chat_turn` once it holds admission, since its parent is the
    parked response. The checkpoint owns only its programs' dumps: a parked
    program's staged files are its documents' connector files, saved by
    reference, not copied. An approval of a tool whose current
    policy (`chat/tool_approvals.py:action_now_blocked`, also used by the
    session grant) is Blocked saves `REJECTED` with `decided_via` `POLICY` and
    returns 200; the model reads that the tool is disabled, and the card's
    outcome is `disabled`. A decision that repeats the saved one returns 200
    with the row's `decided_via`, also after the response ends or the policy
    changes. The chat and command decisions share this rule
    (`server/features/action_policies/models.py:ApprovalChoice.saved_answer`,
    `ApprovalChoice.outcome` maps a choice to its decision and `decided_via`).
    An `approve_session` on a row the user approved once upgrades it
    to a session grant; every request that a grant decides ends with the
    outcome `approved_for_chat` (`HumanToolAnswer.standing`).
16. `chat-approval-records-replay` **A saved response shows the records its
    stream showed.** `db/chat_response.py:read_response_replay_data` loads the
    `approval_request` and `question_request` rows of an ended or suspended
    response and the child runs it shows, and the rows of the background agents that its
    spawn tool (`spawn_agent` or `agent`) and `send_message` calls started, directly or through
    their agents, at any status; those show in that call's card, with the
    agent's name (`agent_name` on `ToolApprovalRequest` and
    `ToolQuestionRequest`, set on `SavedToolApproval` and `SavedToolQuestion`
    from `ChatApprovals.agent_names`). Every request shows the
    arguments saved on its row, and the kind of its integration
    and the key of its action (`SavedToolApproval.integration_kind` and
    `action_key`, read by `load_chat_approvals`; none for a built-in action
    or a deleted action) decide Approve for this chat by
    `always_asks`, so a replayed card equals
    the live one. An
    agent's request never shows in a live stream: the client sees
    `approvals_version` change in the session status
    (`db/approval_request.py:approvals_version`, also on the session load) and
    reloads.
    `chat/presentation.py:replay_response` sends a
    `tool_approval_request` for each, after the start of the card of the row's
    `tool_call_id`, in the order the requests opened, and a
    `tool_approval_resolved` for each decided row. The outcome comes from the
    same mapping as the stream: `chat/tool_approvals.py:ended_answer` then
    `chat/renderer.py:approval_outcome`; an `EXPIRED` row was withdrawn, so it
    replays as `cancelled`. A suspended response's waiting calls stay open and
    it ends with `awaiting_user`, as its stream did, so a reload shows
    decidable cards. A running response replays no records; its stream,
    through resume-stream, shows them. A program's request has the program
    call's ID; while the program is parked, the parked cell in the checkpoint
    records the call that waits, and the reload starts that call and shows the
    request on it, as the live stream did. A stream that continues a suspended response replays its
    records, the resolutions of its waiting requests and its background
    agents' requests included, then `replay_end`; the run's live events send
    a waiting request's resolution again, and the later requests of a call,
    an ended call's too, show in its replayed card (`ResponsePresenter.replay`). A
    root's `question_request` rows replay the same way:
    `tool_question_request`, then `tool_question_resolved` for an ended row,
    with the card's answers or the typed `message`, at the asking call
    (`chat/renderer.py:question_resolved`).
17. `program-call-waits-in-cell` **A program's Ask call parks its
    program.** MCP tools stay program functions in code mode. A gated call
    opens its request through `ToolInvocation.nested_calls`
    (`agents/tools.py:NestedCallGate`), and its card shows at once on the
    observing run or wait call's card, also for a cell that runs in
    the background. The program parks once it waits only for such calls
    ([[code-execution]]), the observation ends with `NestedInputWait`, and the
    run hands off as for a direct call: the parked cell is saved in
    `ChatFeatureState.code_cells`, and its dump goes to the file store with the
    checkpoint (`chat/restoration.py:persist_checkpoint_files`), under a
    unique ID that the checkpoint owns. The continuation loads the dump on any
    server and runs the approved call. A
    program too large to park fails the waiting call with
    `tools/tool_implementations/code_mode/cells.py:PARK_REFUSED_MESSAGE` and
    continues; the request ends `cancelled`. The events carry `nested_call`.
18. `policy-fixed-per-turn` **The policy is read once per turn.**
    `integrations/chat_tools.py:build_integration_chat_tools` resolves every
    action's policy when it builds the response's tools. A change applies from
    the next response; within it, only a session grant rechecks for Blocked
    (`chat/tool_approvals.py:open_tool_approval`), and the decision route
    rejects an approval of a now-blocked action.
19. `waiting-approval-blocks-send` **A chat that waits for the user starts
    no user turn.** `server/query_and_chat/chat_backend.py:_reject_while_user_input_waits`
    rejects `send-chat-message` and the pending-message submit and interrupt
    routes with `APPROVAL_PENDING` (409) while the chat's selected response is
    `SUSPENDED`. A live turn with an open card, a background agent's request
    and a parked response on another branch do not block. The send route
    checks before the
    stream starts, so the client gets a status, not a stream packet. Stop and
    withdraw stay open. A new route that starts a user turn in an existing
    chat must make the same check. A message typed while a question waits
    goes to the question answers route instead.

`Tool.enabled` gates MCP tools everywhere and OpenAPI tools only in Default
Chat: see [[plugins#openapi-enabled-default-chat-only]].

---
21. `api-actions-written-by-a-periodic-check` **A GET view never writes
    actions.** Migration `730bce2814a0` writes no `integration_action` rows
    for an API integration, because only app code can parse a spec or read a
    catalog. The beat entry `check-for-unwritten-api-actions` (every five
    minutes, `background/celery/tasks/integration_actions/tasks.py`) calls
    `integrations/kinds/api.py:write_unwritten_api_actions`, which finds each
    API integration with no available action
    (`db/integration.py:list_unwritten_api_integration_ids`) and writes its
    actions from the stored settings with the same sync as an edit (no
    network call; ON CONFLICT keeps one row for each key), one session for
    each integration. The missing rows are the state, so a repeat run does
    nothing. `integrations/actions.py:resolve_action_names` calls it for the
    integrations whose action names a request sends, and an admin Refresh
    writes them too. Every reader reads the stored rows
    (`db/integration.py:list_integration_actions`), available or not;
    `count_integration_actions` counts the available ones, and chat offers
    only those. Until the check runs, such an integration shows no actions.
22. `playground-integration-caps` **On the playground, adds are capped.**
   `create_integration__no_commit` refuses the MCP server or custom API
   (OpenAPI or GraphQL) past the tenant's playground cap through
   `check_integration_cap`, last, after every remote call and a flush. It
   locks and counts in the caller's transaction, the new row included, so the
   caller must commit in that transaction. An integration whose servers are catalog products
   (`integrations/integration_catalog.py:catalog_entry_of` of its server URLs) does not count (`db/usage.py:count_mcp_servers`), also when it is the new
   row.
   ([[rate-and-usage-limits]]).

23. `mcp-file-fields` **The model never reads or writes file content.**
    `tools/tool_implementations/mcp/file_references.py` finds the file
    fields of a tool in a chat: a string node with `format: byte` or
    `contentEncoding: base64` in its input or output schema (through local
    `$ref`s, `anyOf`, `oneOf`, `allOf` and `items`;
    `backend/onyx/utils/json_pointer.py:resolve_ref`; the walk stops after
    `_MAX_SCHEMA_NODES` nodes), and the catalog's `file_fields`.
    `MCPTool` shows each input field as `FILE_REFERENCE_SCHEMA` and each
    output field as `FILE_RESULT_SCHEMA` (a `tools/tool_implementations/mcp/models.py:SavedFile`), and
    drops the `$defs` that only those fields used. A rewrite that needs more
    than `_MAX_SCHEMA_NODES` nodes keeps the server's schema and gives the
    tool no file fields. Outside a chat (no chat
    session) the tool keeps the server's schema and base64 passes through.
    A call reads each reference (`read_file_reference`): first a file of the
    chat (a tool output file stamped with the chat or a file that the chat
    published, `db/access.py:is_chat_output_file_of_session`, or a file of
    `chat/files.py:chat_session_stored_file_ids`), else a path in the VM
    (`ToolContext.sandbox_read_file`). A missing,
    foreign or oversized file, or a deleted chat, is an error result, and the
    server gets no call. A file with no recorded size gets the stored
    object's size before Onyx reads it. A result's file fields, in its JSON
    text and its structured content, are saved by
    `tools/tool_implementations/mcp/results.py:result_view` (`MCPTool` gives
    it the paths), with the image, audio and blob blocks; the same
    text is decoded and saved once, and a file that Onyx cannot save becomes
    an `error` entry, as the server already ran the action. Each saved file
    joins the call's `CustomToolCallSummary.files`, so the chat keeps it like
    any tool output file and
    `TurnToolFiles` copies it into attachments/tools/ after the step. A code mode
    program gets each reference in place of the content, in the
    CallToolResult that its stub types.
    `MCP_FILE_MAX_BYTES` (25 MB) limits the files of each call's arguments
    together, and each file of its result. The result's file fields and its
    media blocks share one total and one file count, as `result_view` saves
    both through `_save_file`. A new byte field in a vendor's tool that its
    schema does not mark needs a catalog entry, or the model sees the base64.

## Decisions

- **One row per MCP tool, one row per OpenAPI schema.** MCP tools come from a
  live server, so each is stored with its schema and is enabled, attached and
  given action policies on its own. An OpenAPI schema is the admin's own
  document: its operations attach as a group, and an edit takes effect on the
  next turn with no sync.
- **Discover before save.** The create of an MCP server with no sign-in asks
  the server for its tools before the first insert, so a server that cannot be
  reached saves nothing (502). A server with a sign-in saves first, because the
  sign-in needs the integration; its actions come from a refresh after the
  sign-in. The public alias `POST /admin/mcp/servers/create` uses the same
  create, with one exception: `upsert_mcp_server_alias` passes
  `save_unreachable_server=True`, so a server that cannot be reached is
  saved with no actions. A failed discovery through the alias, for example
  from Terraform, can leave a record.

---

## Known issues

- The Discord bot, and the Slack bot in a public channel, get no Ask action.
  An admin sets an action to Allow, or the agent sets it to Allow, to let them
  run it.
- An MCP server or OpenAPI tool made through the admin MCP or tool routes has
  no integration, so chat offers none of its actions.
- No listing of an MCP server with an individual sign-in is authoritative
  ([[#sync-upserts-by-key]]), so a tool that such a server removed stays an
  available action. Chat offers it, and its call fails at the server.
- A tool that needs a scope that no server publishes fails with a "not
  allowed" error: discovery owns the scopes, and Onyx stores none for each
  server.
- The sandbox proxy matches each MCP server row on its own URL; an action key
  of a product's tool gets the product prefix of the matched row.
- The temporary shape of API apps is in the tech debt register:
  [the dual write to `tool`](../TECH-DEBT.md#dual-write-of-openapi-apps-to-tool).

- Schema placeholders are a plain string replace.
  `build_rest_tools` replaces
  `CHAT_SESSION_ID`, `MESSAGE_ID`, `USER_ID` and `USER_EMAIL` anywhere in the
  JSON, descriptions included. Headers are not templated. An anonymous user's
  email is substituted as `anonymous` (`tools/tool_constructor.py`).
- OpenAPI response files have no chat-session stamp. `ApiTool` saves a file
  response as `FileOrigin.CHAT_UPLOAD` with no session. Only the
  `ChatMessage.files` branch of the chat-file access check can serve it
  ([[access-control]]).
- `server/features/tool/api.py:delete_custom_tool` maps any unexpected
  exception to a 400, on the assumption that an agent still uses the tool.
  `Persona__Tool.tool_id` cascades on delete, so that case cannot occur. The
  handler hides real errors.
- `MCPTransport.STDIO` stays in the enum only so a stored row loads: the
  column is a non-native enum. A create or update with STDIO fails
  (`integrations/service.py:_validate_mcp_transport`), and the client refuses
  a stored STDIO row before it connects
  (`server/features/mcp/client.py:_create_mcp_client_function_runner`).
- A per-tool OAuth token replaces a static `Authorization` header with no
  warning (`tools/tool_implementations/api_app/rest_tool.py:ApiTool.headers`).
  Save rejects that pair only for `passthrough_auth`
  (`server/features/tool/api.py:_auth_settings`).
- On CE, `_apply_mcp_server_access` raises `EE_REQUIRED` for a non-public
  server. The Community downgrade ([[billing]]) makes only group-restricted
  servers public, so a server restricted to named users fails every access
  edit until an admin makes it public.
- A running response's approval cards come only from its stream, live or
  through resume-stream ([[#chat-approval-records-replay]]). A request that
  opens after the stream buffer stops (`chat/stream_buffer.py`: over
  `CHAT_STREAM_BUFFER_MAX_BYTES` compressed, or a cache write fails) is not
  buffered, so resume-stream ends at the gap or returns 404. A client that
  reconnects then shows the request only after the response parks and a
  reload replays it.
- During the first rollout of parked background agents, a status poll that
  an older server answers can end a parked agent as failed: older servers
  list a SUSPENDED agent as running and repair it as ownerless. Its requests
  stay undecided and its card cannot resume. Accepted for that rollout.

---

## Dependencies

- [[tools-framework]]: the `Tool` interface, per-turn construction and the
  error handling of `Tool.run`.
- [[auth-and-identity]]: `user.live_oauth_token`, the OpenAPI per-tool OAuth
  rows, and the attempt store.
- [[authorization]]: `require_permission`, and `assert_within_scope` (GATE 2) for
  scoped managers who set grants.
- [[editions-and-gating]]: the EE `make_mcp_server_private`, and the
  encryption used for setup attempts.
- [[agents-personas]]: `Persona__Tool` attaches these tools to agents.
- [[sandbox-egress-proxy]]: action policies (`IntegrationActionPolicy`, by
  integration, MCP server, action and user scope) and their resolution, which the chat gate calls.
- [[agent-runtime]]: `AgentTool.approval_tool`, `ToolApprovals`,
  `NestedCallGate`, `Agent.resume(answers=...)`, which continues a parked
  run with its saved decisions, and `Run.submit`, which gives a live run a
  Stop's rejection.

---

## Recipes

- `mcp-auth-type` **A sign-in method.** Copy how `api_key` is handled; list the
  current set in `db/enums.py:IntegrationAuthMethod`. Add validation in
  `integrations/service.py:_validate_sign_in` and `_allowed_methods`, and
  resolve the method in `integrations/connections.py:resolve_connection`.
  Add a test that a user without a credential gets the auth error, not a
  shared credential.
- `mcp-transport` **A transport.** Copy `STREAMABLE_HTTP`; list the set in
  `db/enums.py:MCPTransport`, and branch in
  `server/features/mcp/client.py:_create_mcp_client_function_runner`. Decide
  how OAuth refreshes: `auth` goes only to Streamable HTTP, because httpx2 auth
  reads the whole response body, which never ends on SSE. `MCPTool._run`
  refreshes before an SSE call instead. Add the transport to the probe in
  `server/features/mcp/setup_probe.py`.
- `mcp-server-setting` **A server-level setting.** Copy `oauth_cimd_enabled`. Store it through
  `_upsert_mcp_server`, add it to `_mcp_setup_configuration_fingerprint`
  ([[#setup-fingerprint]]).
- `local-mcp-server` **Run a local MCP server to test against.** Start one of the FastMCP scripts
  in `backend/tests/integration/mock_services/mcp_test_server/` (list them with
  `ls`). Copy
  `backend/tests/integration/mock_services/mcp_test_server/run_mcp_server_no_auth.py`
  for a new one: it takes a port argument and serves `/mcp`. A loopback URL,
  `localhost` included, passes the SSRF guard only when the admin SSRF
  Protection level is `DISABLED` (or `MCP_SERVER_ALLOW_LOOPBACK` seeds it).
  For a catalog integration,
  `backend/tests/integration/mock_services/mcp_test_server/run_mock_mcp_vendor.py` serves an OAuth server with a
  pre-registered client and two products; load a catalog whose product URLs
  are its servers (`TEST_INTEGRATION_CATALOG_PATH`, or patch
  `integration_catalog.CATALOG` as the catalog tests do).
- `investigate-missing-mcp-tools` **Investigate "my MCP tools are missing in chat".** In order: the server
  must be on (`mcp_server.enabled`) and belong to the integration
  (`mcp_server.integration_id`), and each action must name the server in
  `integration_action.mcp_server_id`;
  the agent must link it (`persona__integration`) and
  the user must have access to the integration, or on the default assistant
  the integration must be on for the user
  (`db/integration_access.py:load_user_integration_states`);
  `integration_status` must be connected for the user (a debug log "Skipping
  integration" names the problem); the policy must not be Blocked by the admin
  or the agent; a bot run also drops Ask actions; the action must be
  available (`integration_action.available`; a server change makes it
  unavailable until a listing confirms it); and a tool that the remote
  server added or renamed exists only after a sync ([[#mcp-schema-from-db]]).
- `investigate-stuck-approval` **Investigate "I approved, but the call did not
  run".** Query `approval_request` for the response (`chat_message_id`). A
  NULL `decision` means no decision was saved, and the response waits for it.
  `EXPIRED` means the call stopped waiting first: its program or run ended, or
  ownerless repair ended the response. When every row is decided and the
  response (`chat_message.response_status`) is still `SUSPENDED`, nothing
  resumed it: a session status read dispatches it again; search the API server
  log for "Could not start queued chat work" or "Could not dispatch queued
  chat input". An `ERROR` response with "could not continue after the
  approval" could not rebuild its run ([[#chat-approval-durable-wait]]).

---

## Verification

- Backend: `backend/tests/unit/onyx/server/features/mcp/`,
  `backend/tests/external_dependency_unit/server/features/mcp/`,
  `backend/tests/external_dependency_unit/integrations/test_integration_catalog.py`
  (catalog integrations against the mock vendor, file references included), the MCP and
  custom tests in `backend/tests/unit/onyx/tools/`, and
  `backend/tests/integration/tests/mcp/`, which runs the mock servers in
  `backend/tests/integration/mock_services/mcp_test_server/`.
- Playwright: `web/tests/e2e/mcp/` covers OAuth, per-user keys, group access
  and the default assistant.
- By hand, connect a per-user server as two users. The second user must get
  the connect error until they connect their own account.
