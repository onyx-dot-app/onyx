# Craft External Apps and Egress Proxy

> The egress proxy that every outbound request from a sandbox goes through, and
> the external apps it gates. A request to a connected app or MCP server gets an
> action policy check, an approval wait for Ask actions, and the real
> credential; other public traffic goes out with no policy check.

**Verified against:** `73e0ae3c31` (2026-10-28)
**Edition:** CE

---

## User experience

A user connects apps such as Slack, Gmail, Linear, GitHub, a custom API
or an MCP server, through OAuth or a credential form. The agent can then act as
that user on the service: read a channel, create an issue, send a draft. The
agent can also reach the public internet to install packages or read docs.

When an action is set to Ask, the agent's call waits. An approval card appears
in the chat. The user can approve once, approve that action for the rest of
the command, or reject. With no decision within the wait window (180 seconds
by default), the request expires and the agent gets an error. When an action
is Blocked, the call fails at once with a `policy_denied` error that the agent
can read. When the app is not connected, the call fails with a message that
asks the user to connect it. A proxy restart or deploy expires every open
approval card, and the agent gets an error.

A command that a chat runs in its VM gets the same wait while the chat's
`exec_command` call waits on it: the card shows on that call, with approve
once, approve for this command, or reject. A background process gets an
error instead ([[#chat-command-approvals]]).

The user can set personal Allow, Auto, Ask or Blocked choices per action when
the admin allows it. Scheduled tasks run in chat, not in Craft
([[craft-scheduled-tasks]]).

The agent never sees the real token. It holds a placeholder,
and the proxy writes the real value into the outbound request.

In this document "workspace" means the tenant-wide scope (workspace policy,
workspace DENY), never a session directory.

---

## Scope

This component owns:
- the `sandbox-proxy` process: TLS termination with its own CA, sandbox
  identity (source IP, or a relay-signed token for Firecracker VMs),
  destination checks, request recognition, the policy
  verdict, approval waits and credential injection;
- external-app models, provider catalogs, URL matching and OAuth token
  refresh;
- action policy resolution and storage, and the personal policy routes,
  for external apps and MCP servers;
- the user app routes and OAuth connect;
- approval rows and the approval decision routes.

Neighbours:
- [[plugins]]: the admin pages that write app configuration and workspace
  policies.
- [[craft-sandboxes]]: the in-sandbox lockdown that forces all traffic to this
  proxy, the CA trust install, and the rule that general
  internet egress is intentional.
- [[mcp-and-custom-tools]]: MCP server records, access lists and credential
  storage. This component matches and injects for enabled servers.
  Chat applies the same MCP tool policies through its own gate and approval
  rows ([[mcp-and-custom-tools]]). Chat applies the same integration action
  policies to MCP and OpenAPI actions ([[plugins]]).
- [[craft-scheduled-tasks]]: task enablement and task choices, which this
  component reads.

---

## Architecture

```
sandbox process  --HTTP(S)_PROXY-->  sandbox-proxy (GateAddon, addons/gate.py)
 1 http_connect     caches the session tag on CONNECT: Proxy-Authorization
                    basic auth (pod), or X-Onyx-Session-Hint (Firecracker)
 2 destinations     resolve_destination: public, or the exact ONYX_SERVER_URL
                    host:port, or a Craft MCP origin the user can reach with
                    tenant SSRF settings that allow it; server_connect pins
                    the validated IPs (no second DNS lookup); a
                    /microvm/ path on the API host -> 403 (host-agent routes);
                    the WEB_DOMAIN and WEBHOOK_PUBLIC_URL hosts, as target
                    or Host header, -> 403 on any port
 3 identity         signed `Proxy-Authorization: Bearer` on the connection's
                    first request -> SignedIdentityVerifier, bound to the
                    client connection; else IdentityResolver.resolve_sandbox
                    (source IP) -> sandbox, user, tenant; failure -> 403
 4 body cap         raw_content None or > PARSER_MAX_BODY_BYTES -> 403
 5 recognition      IntegrationRequestEvaluator: cached match targets pick
                    candidates by host or URL pattern, then match_request of
                    each candidate the user runs; API before MCP
                    None -> no gate; host-claiming resolvers may still inject
 6 session          verified `<chat>.<command>.<secret>` tag required for
                    any matched request; a matched Upgrade -> 403
 7 policy           the agent policies of the chat; strictest action governs
                    DENY -> 403   ASK -> command grant, or approval wait
                    while a call waits on the command, else 403
 8 recheck          after an approval: same actions, live policy, same run
 9 injection        CredentialInjectionDispatcher: OnyxPat, Integration
                    resolvers, first claim wins
10 forward          session-tag headers stripped first
```

**Recognition.** `sandbox_proxy/request_evaluator.py:IntegrationRequestEvaluator`
loads the integrations the sandbox owner can use (`_usable_ids`). For a request
with no chat tag these are the integrations that are on for the user
([[mcp-and-custom-tools]] has the access rule).
`sandbox_proxy/usable_integrations.py:UsableIntegrations`
caches the integration ids of each user for 30 seconds, and the evaluator and
the resolver share it. A request whose session tag is a chat of the owner
reads, on each request and with no cache, the integrations of that chat
(`integrations/policy.py:chat_session_integrations`): the agent links, or,
in the chat of a scheduled run, the task's current links, also after the run
ends, narrowed by the chat's saved tool options (`apply_tool_options`),
Required ones kept. These can include a linked integration that the user
turned off. A chat on a custom agent that the user can no longer access
(`onyx/db/persona.py:user_can_access_persona`) reads no integrations, and the
default agent's integrations do not take their place. `UsableIntegrations` also caches, for 30 seconds per tenant, one
`IntegrationMatchTarget` (`backend/onyx/sandbox_proxy/resolvers/mcp_matching.py`) for each
enabled integration: the MCP server URL, the OpenAPI base URL or the app URL
patterns. `load_match_targets` reads them with one query for each kind table.
`may_match` keeps the targets on the request host or URL, so a request to an
unrelated host runs no query. The evaluator calls `match_request` of each kind
(`integrations/kinds/`) only for these candidates that the user runs, and
reads the enabled integrations of the candidates for each request. A target
whose stored settings do not parse has a `load_error`, which blocks each
request of a user who runs it. An API integration wins
over an MCP server on a shared host, and the lowest id wins between API
integrations. For an external app, `external_apps/matching/engine.py:url_matches_patterns`
full-matches the URL against the app's patterns and `recognize_actions` maps
the request to catalog actions. A request that matches no catalog action gets
the other-request action (`unspecified`). A GraphQL request that also invokes a root
field no matched action covers gets `unspecified` next to the matched actions,
so an unknown mutation cannot ride on a known read's Allow. A custom GraphQL
app matches the same way under its endpoint URL
(`integrations/kinds/api.py:ApiKindHandler._match_graphql`): each root field
in the body maps to `query.<field>` or `mutation.<field>`, and a body with no
root field, or with one that is no action, adds `unspecified`. An MCP server attributes by host and path
prefix (`backend/onyx/sandbox_proxy/resolvers/mcp_matching.py:match_request`) and returns
the prefix length in `RequestMatch`; the evaluator picks the longest prefix
across servers, and a tie matches nothing. The kind then parses the JSON-RPC
body (`backend/onyx/sandbox_proxy/mcp_jsonrpc.py:classify_mcp_request`). Protocol messages
need a session and task access but no approval. `tools/call` gives one action
per tool. Its default is the default of the `integration_action` row. Grants,
policies and approvals key off `GatedTarget.integration_id`, never a display
name.

**Policy precedence.** The one policy function
(`integrations/policy.py:resolve_action_policies`) makes each `always_asks`
action (`unspecified`) Ask unless it is Blocked. The task catalog passes empty
link settings, which inherit each action; no link (`None`) would block each
action. The gate maps Allow, Auto, Ask and Blocked to the `ActionPolicy` values
that approval rows store (`sandbox_proxy/addons/gate.py:resolve_gate_policies`);
Auto is stored as Ask, and `MatchedAction.auto` marks it. A
request from a chat VM takes the policies of the agent of that chat
(`integrations/policy.py:resolve_chat_action_policies`, by the
`MatchedAction.action_id` that the kind's matcher sets from the stored,
available action of each matched key; a request with no stored action takes
the defaults, and an action that always asks still asks), and the evaluator
matches it against that agent's integrations, linked ones that the user
turned off included. The chat's saved tool options narrow both as they narrow
the chat tools (`integrations/policy.py:apply_tool_options`). The evaluator
does not match an integration that the chat turned off, unless it is
Required: the proxy injects no credential and applies no policy, so a
request to a public API still goes out without the app's credentials. An
action that the chat turned off on an integration that still matches is
Blocked. A chat Ask from a foreground command that a client streams waits
for an approval card (see the command approvals below); a command grant of
the command also covers an Ask after its call stops waiting; any other chat
Ask gets `approval_needs_tool`. Its detail names
the chat tools to call instead, and the connect tool for a user with no
sign-in, or says that the app has no tool for the request, as for a URL-pattern app (`sandbox_proxy/addons/gate.py:_chat_tool_hint`, a best effort that names each action's tool with `tools/tool_name.py:model_tool_name`; `GatedTarget.api_shape` gives the shape, None for an MCP server). `AllMatchedActions` sorts actions
strictest first, and `governing_action` decides the verdict.

**Approvals.** For an Ask verdict, `GateAddon._apply_session_grant` first looks
for a command grant (`_command_grant`). Otherwise `_persist_approval_row` commits, off the event loop, a
pending `ActionApproval`, announces it in Redis
(`sandbox_proxy/approval_cache.py:announce_approval`), and `_await_decision`
blocks on a wake key for `SANDBOX_APPROVAL_WAIT_TIMEOUT_SECONDS`. The chat
command decision route (`backend/onyx/server/query_and_chat/command_approvals.py`)
writes through `backend/onyx/db/action_approval.py:try_record_decision` and pushes
the wake key. On timeout the gate claims `EXPIRED`, or reads the decision that
won the race (`_claim_expired_or_read_winner`). After approval, `_recheck_approval`
evaluates the request again and checks live policy and run context before it
forwards. On SIGTERM, `sandbox_proxy/server.py:_install_signal_handlers` marks
the proxy not ready and runs `GateAddon.drain_inflight`, which claims
`EXPIRED` (or reads the winner) for each parked approval and wakes it.

**Credentials.** The sandbox holds only the placeholder
`configs/sandbox_configs.py:SANDBOX_PROXY_INJECTED_PLACEHOLDER`. The
resolvers claim a request by host or by the gate's attribution, never by the
placeholder value. `sandbox_proxy/server.py:build_resolvers` registers the
resolvers. `backend/onyx/sandbox_proxy/resolvers/onyx_pat.py:OnyxPatResolver` claims the Onyx API host
and injects `Sandbox.encrypted_pat`. No code writes that column now: only rows
that Craft stored carry a token, and migration `d50e6cd658ac` deleted the
Craft PATs behind them. `backend/onyx/sandbox_proxy/resolvers/integration.py:IntegrationResolver`
injects the credential of the matched integration through
`integrations/call_credentials.py:resolve_call_credentials`: `resolve_connection`
(which refreshes a token that expires soon) and `render_headers`; an OAuth
integration sends its access token as a bearer token. It sets
`CURRENT_TENANT_ID_CONTEXTVAR` to the sandbox tenant around this, because a
refresh reads the tenant from the context. It checks again that
the integration is enabled and that the request still matches the endpoint in
its kind row, because the gate matched against cached targets. Otherwise, or on
a connection problem, it refuses with `CredentialUnavailableError`. An internal MCP host is reachable only
when the user has access to the integration of the server
(`IntegrationResolver.allows_destination`).

**OAuth connect.** `backend/onyx/integrations/oauth.py` binds each
attempt to the user, app and a fingerprint of the resolved OAuth
configuration: client, redirect and endpoints. The callback consumes the
attempt once, rejects it when the configuration changed after the start,
and stores the credential. Providers with
per-account hosts (Zendesk) resolve OAuth endpoints from organization
credentials through `OAuthExternalAppProvider.resolve_oauth_flow`.

---

## Contracts and traps

1. `addon-error-fails-closed` **No addon error may let a request through.**
   mitmproxy forwards the original request when an addon raises.
   `sandbox_proxy/addons/gate.py:GateAddon.request` wraps the approval path and returns `internal_error`.
   If an approval row exists, `_terminalize_after_unhandled_error` ends it.
   Recognition and policy errors in `_resolve_and_match` also return 403. Keep
   every new branch inside these guards.
2. `deny-before-injection` **DENY returns before injection and forwarding.**
   No approval row is written. The upstream TLS connection can already be
   open, because mitmproxy connects before `request()` runs. Do not treat "a
   connection opened" as "the request was sent".
3. `source-ip-is-identity` **The source IP or the relay-signed token is the
   identity boundary; the session tag is not.** The signed path exists only with
   `SANDBOX_RUNTIME=firecracker` or `auto`; with the default `pod` the proxy ignores
   `Bearer` headers. The IP path (`backend/onyx/sandbox_proxy/sandbox_identity/kubernetes.py`,
   `backend/onyx/sandbox_proxy/sandbox_identity/docker.py`) resolves only pods and containers labelled
   `onyx.app/sandbox-kind=harness`; a new sandbox kind needs that label to get
   egress. Firecracker VMs share the host relay's IP, so the relay
   stamps an EdDSA token per connection (`backend/onyx/sandbox_proxy/sandbox_identity/signed.py`).
   The proxy holds node public keys only and checks the cache placement record
   (`microvm/registry.py`; no schema change).
   A bad token is a 403, never an IP fallback; a signed plain-HTTP connection
   allows one request. The relays reach the proxy over mTLS on a separate port
   (`sandbox_proxy/relay_tls.py`, Helm `craft.hostAgent.relayTls`); it pipes
   to the plain listener on loopback, so relay flows log a loopback source IP
   and the token check stays the identity check.
   Each chat sandbox command (VM or container) sends `<chat session>.<command ID>.<secret>` as the proxy URL
   user (`server/features/sandbox/daemon_harness.py:command_proxy_user`,
   parsed by `sandbox_proxy/addons/gate.py:parse_session_tag`; a tag with no
   command or no secret fails closed; the relay forwards only the user). The
   API server registers each command's chat and secret
   (`sandbox_proxy/approval_cache.py:register_command`, 4-hour TTL), and the
   gate accepts a tag only with a match, so knowing another chat's ID is not
   enough. `IdentityResolver.resolve_chat_session` then accepts
   only a chat of the IP-resolved user that is not deleted. Keep the user
   check. Such a request takes the
   agent policies of that chat (`integrations/policy.py:resolve_chat_action_policies`, by action id)
   with no chat grant and no run mode. Allow goes out, and Blocked is denied.
   Auto is Ask with `MatchedAction.auto` set. When each action that asks is
   Auto (`sandbox_proxy/addons/gate.py:_auto_only`), `GateAddon._approve_without_card`
   first uses a command grant that covers the request, if one exists. Else
   `GateAddon._auto_approve` asks the Auto
   Approve Model (`chat/auto_approval.py`, in a worker thread with no database
   session; a body that the card cannot show is never sent and asks). Safe ->
   an `action_approval` row APPROVED with decided_via AUTO_MODEL and
   `decision_reason`, then the usual recheck. The recheck passes an action
   that became Allow, and refuses an AUTO_MODEL row when an action still asks
   but is no longer Auto. The command card does not show it, as
   for a command grant. Not safe -> the Ask path below (with no call that waits on
   the command, its row expires at once and the request gets
   `approval_needs_tool`). Ask is held only while a call of the chat waits on the command
   ([[#chat-command-approvals]]); otherwise, as for a background process, it is
   refused with `approval_needs_tool`, which names the chat tool
   (`sandbox_proxy/addons/gate.py:_chat_tool_hint`: `mcp__<app name>__<action key>` for a REST or GraphQL app,
   `mcp__<app name>__<action>` for a preset, `request` for its other request), or says that the app has no tool for
   the request, as for a request that matches only `unspecified`. A process of the VM that can read the
   environment of another command (the same Unix user) can send that command's tag. The initial IP listing fails loudly when
   two sandboxes share an IP
   (`backend/onyx/sandbox_proxy/sandbox_identity/kubernetes.py:K8sInformerLookup._initial_list`,
   `backend/onyx/sandbox_proxy/sandbox_identity/docker.py:DockerEventsLookup._initial_sync`).
   A frozen cache rejects every sandbox created after it froze. The Kubernetes
   watch has a read deadline, and `K8sInformerLookup.is_synced` turns false
   when the last relist is stale, so `/healthz` fails and the liveness probe
   restarts the proxy.
4. `url-patterns-credential-boundary` **An app's URL patterns are its
   credential boundary.** A wide pattern lets a prompt-injected agent spend the
   tenant's token on another account of the same vendor.
   `external_apps/url_glob.py:UrlGlob` forbids host wildcards for custom apps.
   Built-ins use regexes, and a malformed regex is skipped with a warning, not
   rejected. When patterns overlap, the lowest app id wins. Each app row holds
   its own copy of the patterns ([[#url-patterns-on-app-row]]).
5. `mcp-fails-closed` **API integrations match before MCP, and MCP fails closed
   twice.** On a host that is both, the API attribution governs. An unparsable
   body on a matched MCP host becomes a DENY action. Independently,
   `IntegrationResolver` claims each host of an enabled MCP integration: with
   no gate verdict it refuses a non-protocol request, and it blocks a request
   outside every server URL that the user can use. The resolver injects for the
   integration the gate evaluated, never a re-match. The gate refuses an
   `Upgrade` on any matched request: later frames would skip the policy check.
6. `body-cap-all-requests` **The body cap applies to every request, matched or
   not.** The check runs before recognition.
   `sandbox_proxy/addons/gate.py:PARSER_MAX_BODY_BYTES` is 32 MiB,
   the Anthropic Messages API limit; a larger body gets a 403, not the
   upstream's 413. A streamed body (`raw_content is None`) counts as oversize,
   so a future stream opt-in cannot skip the cap. Turning on request streaming
   anywhere in the chain blocks requests with `body_too_large`.
7. `unspecified-never-auto` **`unspecified` is never Allow and never
   command-granted on an external app.** Personal or task choices cannot make
   an off-catalog request run unattended.
   `sandbox_proxy/approval_cache.py:command_grant_actions` grants nothing for
   it by the `always_asks` check. The rule covers
   only API apps: an MCP tool named `unspecified` follows the normal
   approval rules.
   The admin Actions tab (`web/src/sections/integrations/IntegrationActionsTab.tsx`)
   reads `always_asks` on each action and does not offer Allow for it.
8. `approval-single-writer` **Approval decisions have one writer.** Only
   `backend/onyx/db/action_approval.py:try_record_decision` writes the decision of a
   pending row. It arbitrates between the user, a command grant and proxy
   expiry. The one other path, `GateAddon._apply_session_grant`, inserts a row
   that is already approved when an existing command grant covers the request.
   A new kind of held request must register in `GateAddon._parked` and
   `_inflight_tasks`, or a shutdown leaves its row pending until the orphan
   window.
9. `pinned-upstream-addresses` **Pinned addresses only.**
   `GateAddon.server_connect` calls `backend/onyx/sandbox_proxy/destination_policy.py:resolve_destination`
   and pins the TCP connection to those addresses through
   `UpstreamEventLoop`. The hostname stays for SNI and certificate checks.
   Keep the real TLS tests when you upgrade mitmproxy.
10. `ca-key-stays-in-proxy` **The CA key stays in the proxy.** Kubernetes
    stores it in a Secret in the proxy namespace and projects only the
    certificate to sandboxes
    (`backend/onyx/sandbox_proxy/certificate_authority/kubernetes.py:K8sSecretCAStore`). Never mount the
    key or the Secret into the sandbox namespace. A CA rotation breaks TLS in
    every running sandbox, because sandboxes install the CA only at boot.
11. `url-patterns-on-app-row` **URL patterns live on the app row, not the
    provider.** `backend/onyx/db/integration.py:create_external_app_row__no_commit`
    stores the patterns of the create request; a preset gets the patterns of
    its provider.
    `sandbox_proxy/usable_integrations.py:load_match_targets` reads the
    patterns from the row. A pattern change in provider code reaches new apps only. Existing
    apps get no credential and no policy gate on the new host until a data
    migration updates their rows. A plain append works only for literal
    patterns. A provider that overrides `resolve_upstream_url_patterns`
    (Zendesk fills `{subdomain}` from organization credentials) needs per-row
    resolution. `backend/onyx/integrations/service.py:update_integration__no_commit`
    resolves the patterns again on each save of the preset settings.
12. `chat-command-approvals` **A chat command's Ask waits only on a call that
    shows its card.** The `exec_command` or `write_stdin` call that waits on a
    command marks it in the foreground
    (`backend/onyx/sandbox_proxy/approval_cache.py:mark_command_foreground`, renewed each
    second, 60 s TTL) through
    `tools/tool_implementations/sandbox/command_approvals.py:CommandApprovals`,
    which the harness calls before the start or the write
    (`server/features/sandbox/harness_base.py:CommandHold`). The gate holds the request only while the
    mark names the tagged chat, writes an `action_approval` row with
    `chat_session_id` and `command_id` (method, origin, path and body as its payload,
    the body decoded by `external_apps/presentation/decode.py:decode_payload`;
    `body_bytes` in place of a body that is not JSON, is over 64 KB, or holds
    a value JSONB refuses),
    announces it under the command ID, and sends no notification. It checks
    the mark again after the write and expires its own row when the call
    ended, so no row waits that no card shows. The call's watcher shows the row
    as a `ToolApprovalRequest` progress card and its end as the resolution;
    `HarnessSandbox._collect` does not yield while a row of the command waits.
    The user decides through `POST /chat/approvals/{id}/decision`
    (`server/query_and_chat/command_approvals.py:decide_command_approval`):
    approve once (also `approve_session`, from clients with no command
    scope), `approve_command` (`decided_via` COMMAND_GRANT, one cache key
    per command, chat and `integration:action` that the gate checks before it
    holds, which also approves the command's other waiting rows that the
    command's grants together cover), or reject. An approval of a request that
    the current policies block, or whose integration is gone,
    saves a rejection by the policy (`decided_via` POLICY) and grants nothing;
    the held request then gets 403 `policy_denied`, not `user_rejected`.
    The scan does the same check for each covered row (one policy read for
    all of them), so a covered row with a now-blocked action is a rejection
    by the policy, not an approval. A covered row with an action that asks
    now but did not ask when it arrived keeps waiting: the gate's recheck
    refuses a command grant that misses a current Ask action. For the same
    reason, `approve_command` on such a row approves it once (`decided_via`
    USER) and saves no grant.
    The decision records its row and commits, then saves the grant (best
    effort: a cache error only makes later requests ask again), wakes the
    proxy, and scans the waiting rows: a grant exists only for a committed
    approval, a request that misses the grant committed its row before that
    check, and two decisions never lock each other's rows. A repeated
    decision runs the wake and the scan again. A failed grant drop is logged,
    and the command's result still returns. A grant covers the command until it exits, also after the
    call stops waiting on it (the gate reads it when the foreground mark is gone, so it sees a grant
    saved before the call stopped waiting),
    and never covers an action that always asks. The harness drops the
    command's grants when a call sees the command end
    (`server/features/sandbox/daemon_harness.py:_end_exec_session`,
    `backend/onyx/sandbox_proxy/approval_cache.py:drop_command_grants`), so a process that the command left
    running gets none; the 4 h TTL (the VM command deadline) covers an end
    that no call reads. The drop first sets an `ended` mark with the grant TTL,
    and a grant save checks it after its write and removes the grant, so a
    save that races the drop (a Stop during the decision) leaves no grant. The
    recheck before forwarding checks a COMMAND_GRANT row against the current
    policy: the request's Ask actions must be Ask actions of its own row, so
    the decided request needs no saved grant. Only a call whose `ToolContext.
    shows_command_approvals` is set holds: a root agent of a streamed turn
    (`chat/agent.py:build_chat_agent`) that the desktop launcher did not
    send; a background agent, a launcher turn or a `run_chat_turn` caller
    gets `approval_needs_tool`. When the last call of
    this process that waits on the command ends, `CommandApprovals.end`
    refuses the command's waiting rows: REJECTED by the user on a Stop,
    EXPIRED otherwise. Each card ends with its row's outcome; a stopped call
    reports no progress, so `chat/renderer.py:ToolRenderer.complete` closes
    its open cards as `cancelled`. These rows are not in
    `approval_request`, so the chat run state, replay and Stop routes never
    read them.

---

## Decisions

- **MITM instead of an SDK hook.** The proxy sees every request regardless of
  the tool or language the agent uses, and secrets never enter the sandbox.
  The cost: the proxy sees all sandbox HTTPS in plaintext. The log fields in
  `sandbox_proxy/logging_utils.py` hold tenant, sandbox, host, method, app,
  action and policy. Keep bodies and header values out of the logs.
- **Lazy token refresh at injection.** A scheduled refresh job is not needed,
  and a revoked grant shows as "disconnected" on the next request instead of
  forwarding a dead token.

---

## Known issues

- The proxy does not scrub responses. An upstream API that echoes request
  headers in its response body returns the injected credential to the agent.
- The MCP tool default comes from the server's unverified `readOnlyHint`, or
  is Allow for each tool of a catalog product with `confirms_actions` (the
  Google products, whose servers ask the user to confirm sensitive actions)
  (`integrations/models.py:default_action_policy`,
  `integrations/integration_catalog.py:confirms_actions`). The proxy and chat tool
  construction read it from the `integration_action` row; a row with none
  gets the rule of its server, the same in the Actions view and the proxy
  (`integrations/policy.py:stored_default_policy`).
- The evaluator loads the kind rows of each integration the user can use on
  each request. A change to the access or the on/off choice of a user reaches the proxy after up
  to 30 seconds.
- An external app or MCP server that the old admin routes create has no
  integration row until the integration routes replace them, so the proxy does
  not match it.
- The tech debt register holds
  [URL-pattern apps](../TECH-DEBT.md#url-pattern-apps).

---

## Dependencies

- [[craft-sandboxes]]: the lockdown and CA trust that make this proxy the only
  way out.
- [[mcp-and-custom-tools]]: MCP server data, access lists and credentials
  (`resolve_mcp_credentials`).
- [[craft-scheduled-tasks]]: task enablement and task choices.
- [[skills]]: the built-in skill files of each app, which a chat loads.

---

## Recipes

- `built-in-app` **A built-in app.** Copy the `linear` provider; list the providers with
  `git ls-files backend/onyx/external_apps/providers/`. Add an
  `ExternalAppType` value, the provider class, and an entry in
  `external_apps/providers/registry.py:_PROVIDER_CLASSES`. Give it a catalog
  with `default_policy` per action and host-pinned regex patterns. Use OAuth
  through `OAuthExternalAppProvider`. Subclass `OnyxManagedExtApp` only when
  Onyx can own the OAuth client. Add a built-in skill in
  `skills/built_in.py:EXTERNAL_APP_BUILT_IN_SKILL_IDS`.
- `new-host-for-built-in-app` **A new host for an existing built-in app.** Copy the migration
  `backend/alembic/versions/3350a25df58e_add_sheets_and_slides_hosts_to_google_.py`.
  Add the pattern to the provider. Add catalog `EndpointSpec` entries for the
  new host (`external_apps/providers/actions.py`); without them every call is
  `unspecified` and goes to Ask ([[#unspecified-never-auto]]). Add any new
  OAuth scope. Write a data migration that appends the pattern to existing app
  rows ([[#url-patterns-on-app-row]]). Update the app's built-in skill files
  in `backend/onyx/skills/builtin/`; the agent learns the host and helpers
  only from them, and [[skills]] owns how a chat loads them. Escape
  every dot in the host: an unescaped dot matches any character, and
  `backend/onyx/integrations/craft.py:craft_service_urls` leaves that pattern
  out of the app's service URLs, with no error.
- `credential-resolver` **A credential resolver.** Copy `OnyxPatResolver`; list the resolvers with
  `git ls-files backend/onyx/sandbox_proxy/resolvers/`. Register it in
  `build_resolvers`. Claim requests by a disjoint host set. Raise
  `CredentialUnavailableError` when a credential is required but missing;
  return empty headers only when the request may go out without one.
- `approval-end-state` **A new end state for an approval.** Write it through `try_record_decision`
  and wake the waiter ([[#approval-single-writer]]).
- `approval-point` **A new approval point.** Write the `integration_id` of its target on the
  approval row, so the session grant in `submit_decision` can cover it.
- `investigate-app-call-failed` **Investigate "the agent's call to an app failed".** Read the
  response the agent got first: a proxy 403 carries the error code from
  `backend/onyx/sandbox_proxy/errors.py`. A Blocked action returns
  `policy_denied` and writes no log line (`sandbox_proxy/addons/gate.py:GateAddon._resolve_and_match`).
  Then find the request in the `sandbox-proxy` log. An `egress_block` line
  carries the `reason`, and an `egress_allow` line carries the credential
  outcome. No response from the proxy and no log line means the request did not
  reach the proxy; check the lockdown in [[craft-sandboxes]].
- `setup-policy-test` **Set up a policy test.** Set one action to Blocked and one to Ask. The
  first returns 403 `policy_denied` with no proxy log line. The second shows an
  approval card, and after approval the proxy logs the decision as `APPROVED`.

---

## Verification

- Proxy: `backend/tests/unit/sandbox_proxy/` and
  `backend/tests/external_dependency_unit/sandbox_proxy/` (includes the
  approval claim race).
- Matching and policies: `backend/tests/unit/external_apps/` and
  `backend/tests/external_dependency_unit/integrations/`.
- Approval routes: `backend/tests/external_dependency_unit/craft/`.
- Chat command approvals: `backend/tests/unit/sandbox_proxy/test_gate.py`,
  `backend/tests/unit/sandbox_proxy/test_command_grants.py` and
  `backend/tests/external_dependency_unit/sandbox_proxy/test_chat_command_approvals.py`.
  Only a Firecracker VM proves the proxy URL user through the host relay.
