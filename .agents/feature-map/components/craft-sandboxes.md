# Craft Sandboxes

> The sandbox a user's Craft sessions run in, on Kubernetes or Docker:
> provisioning, the sidecar daemon, snapshot and restore, idle sleep, resource
> cleanup, and the network lockdown that sends all traffic to the egress proxy.

**Verified against:** `73e0ae3c31` (2026-10-28)
**Edition:** CE

---

## User experience

Each Craft user has one sandbox, created on first use and shared by all of
that user's sessions. Each session has its own session workspace, a directory
inside the sandbox. The user never manages the sandbox.

After an idle period (`SANDBOX_IDLE_TIMEOUT_SECONDS`, one hour by default) the
sandbox sleeps. App preview requests count as activity
(`server/features/build/preview_activity.py`). On sleep the platform saves
each session's outputs, attachments and the agent's chat history, then
removes the container. The next message wakes a new
container and restores the session, with a short delay. Work that only lives
outside `outputs/` and `attachments/`, such as installed packages or browser
logins, is not kept.

The agent can reach the public internet through the egress proxy to install
packages and read docs. It cannot reach cluster or host services other than
the Onyx API and Craft MCP servers that the proxy allows.

An operator deploys sandboxes on Kubernetes (the default) or Docker Compose.
When the pod template, RBAC or network setup is wrong, provisioning fails and
the user sees Craft fail to start.

A third runtime is in development: Firecracker micro-VMs on KVM nodes. The
Helm value `craft.sandboxRuntime` (`auto` default, `firecracker`, `pod`, `off`)
sets `SANDBOX_RUNTIME` (backend default `pod`; `off` acts as `pod`). It serves
chat sandbox tools, not Craft build sessions. With `auto`, the chart renders the
host agent, sandbox-proxy and their certificates (without `ENABLE_CRAFT`) only
when it has a stable, beta or nightly-latest release tag, or explicit image tags
(`onyx.craftFcEnabled`); the chart makes the node registration value when none
is set and keeps it on upgrade, but not in renders without cluster access
(`onyx.sandboxNodeRegistrationValue`); with a pre-v6 global.version or backend
image tag `auto` acts as `pod` (`onyx.craftPreV6App`). Chats get the tools
while a harness backend can serve (`backend/onyx/microvm/availability.py`):
always with the container backend (harness pods or Docker containers, see
below), and for Firecracker with `auto` only while a live registered node
reports the template. Admins see the runtime, the nodes, the backend of new
sandboxes and why tools are off at `GET /admin/sandbox/status`
(`backend/onyx/server/features/microvm/admin_api.py`, single tenant only) and
on the admin page `/admin/sandbox` (`web/src/views/admin/SandboxStatusPage/`,
hidden on cloud). The Kubernetes and Docker paths do not change.

In this document "session workspace" is the directory of one session under
`/workspace/sessions`. "Workspace" alone, as in "workspace policy", means the
tenant-wide scope and belongs to [[craft-admin]].

---

## Scope

This component owns:
- the sandbox manager interface and its Kubernetes and Docker backends;
- the sandbox image, the in-pod sidecar daemon and the network lockdown;
- the sandbox lifecycle: provisioning, health, sleep and wake, and the Craft
  PAT the sandbox uses;
- session snapshots, the opencode history archive, and the cleanup of runtime
  resources;
- the Helm sandbox pod template, RBAC and network policies, and the local
  Kubernetes dev tooling;
- the Firecracker runtime in development (Go): the guest daemon and the
  in-guest egress relay inside each VM, and the node agent on each KVM node.
  The API server will reach a VM's guest daemon through the node agent: the
  agent forwards each `Sandboxd` call, routed by the `x-sandbox-id` metadata,
  over mTLS and then vsock, without decoding it. The guest daemon runs as
  root, but it runs each command as the sandbox user (uid 1000,
  `--command-user`). `BrowserStart` and `BrowserStop` run one headless
  Chrome per VM, owned by the daemon outside the command cgroups, so it
  outlives each command; clients attach to its DevTools (CDP) port. With
  Chrome it starts the browser service, which owns the tabs of each chat,
  and relays vsock port 3011 to it. The API server reaches the service
  through the node agent's `Dial`, in the service's length-prefixed frames:
  one exchange per agent browser call (`HarnessSandbox.browser_call`), and
  one long stream per live view (`open_browser_stream`), which the chat's
  browser websocket route pumps to the owner's browser. The view re-reads the
  session cookie and the user at each lease renewal and closes on a logout,
  a deactivation or a lost permission. A check that cannot complete closes
  the view with 1012, and the reconnect checks again. The routes refuse the
  browser when the settings cannot be read. The same routes write file chooser
  uploads, serve the files that the browser downloaded into the chat's
  `downloads/` (`GET /chat/sessions/{id}/browser/downloads/{name}`), and
  clear browser data.
  Session saves in this
  runtime hold each session's top-level files and directories, the chat's
  browser `downloads/` included. They leave out dependencies, caches, the
  file copies in `attachments/` and browser uploads (tar + zstd). The
  browser profile, with its sign-in cookies, is a session save too: the
  session named by the sandbox ID. The node agent moves the archive to and from object storage
  with presigned URLs from the API server.

Neighbours:
- [[craft-sessions]]: sessions, turns and `SessionManager`, which call this
  component.
- [[craft-external-apps]]: the egress proxy, its CA and action policies.
- [[craft-webapp-proxy]]: running and previewing the Next.js dev server.
- [[craft-admin]]: organization instructions, which this component renders
  into each session's agent instructions file.

---

## Architecture

The separate userspace image in `deployment/craft-runtime/` is only for the
new integrated harness. Existing Craft keeps its current sandbox image and
skills. The new image is an input to `deployment/craft-fc/rootfs/build-rootfs.sh`. It includes execution tools and
assets, without OpenCode or the current Python sidecar. The existing converter
adds init, the static Go daemon and relay, overlays, and the rootfs manifest.
Its `container` target (`craft-runtime:<tag>-container`) adds the guest
daemon, `firewall-init` and iptables for one sandbox per container where there
is no KVM. There the daemon runs as uid 1000 in `--container` mode, on TCP with
TLS and a key from `--key-file` (no node agent, no `SetKey` race); Init skips
the clock and entropy. No backend uses it yet.
In a Firecracker VM, managed content mounts on read-only, noexec drives at
`/mnt/user-uploads` and `/mnt/spaces` (each swappable with the same A/B slot
mechanism); scripts run through interpreters. Skills go to the guest daemon's
root-owned folder `/var/lib/onyx/skills`, shared by every session, which
`InstallSkill` fills when chat's `load_skill` runs ([[skills]]). It is on the
writable `/var` overlay, outside the sandbox user's home, so the sandbox user
can read it but not change it; a VM restart empties it. Each session has
`/home/onyx/workspaces/<session-id>`, the default working directory of its
commands; commands can still reach any path in the VM. The template boot
makes `/tmp/onyx/{tool-results,artifacts}` on the `/tmp` tmpfs,
owned by the sandbox user, and the template snapshot keeps them. Chat writes
large tool results to `tool-results` ([[code-execution]]). A VM has
8 GiB of guest memory by default; the host agent charges a starting VM half
of it in memory admission (`--starting-mem-divisor`) and owns admission;
placement only ranks nodes by free memory. Every VM has a Firecracker balloon
with free page reporting. Publishing the
userspace image does not change the current pod/Docker image settings.

Rootfs delivery (Firecracker only): `.github/workflows/craft-fc-rootfs.yml` converts a
`craft-runtime` tag with no egress CA and publishes
`onyxdotapp/craft-fc-artifacts:rootfs-<version>`. The host agent DaemonSet copies
it into `<dataDir>/rootfs` with an init container (`craft.hostAgent.rootfs`).
The chart takes `<version>` from `craft.hostAgent.rootfs.version` (default: the
pinned `global.version`, else, with `global.version` latest, the chart `appVersion` from v6.0.0 on; `.github/workflows/helm-chart-releases.yml` stamps the newest stable
Onyx tag there with `.github/scripts/chart-app-version.sh`) and sets `SANDBOX_FC_TEMPLATE` to it, so the drive
and the template tag move together (`onyx.craftFcRootfsVersion`). An explicit
`craft.hostAgent.rootfs.image.tag` needs an explicit `configMap.SANDBOX_FC_TEMPLATE`
(without it, `firecracker` fails the render and `auto` renders no Firecracker parts); the operator keeps those two aligned. Without
`existingSecret` values, the chart makes the agent mTLS CA and certificates and
keeps them on upgrade with `lookup` (`deployment/helm/charts/onyx/templates/craft-fc-host-agent.yaml`).
The agent reads the sandbox-proxy CA ConfigMap at each Create and sends it with
`SetKey`; the guest daemon installs it at `Init`. So one drive and one template
key serve every deployment CA.

Operator guides: `backend/onyx/server/features/build/sandbox/README.md` (image
and tag coupling, IPv6), `backend/onyx/server/features/build/sandbox/docker/README.md`
(Docker backend), `deployment/helm/dev/README.md` (local kind cluster), and
`microvm/RUNBOOKS.md` (Firecracker host agent alerts and node procedures).

```
SessionManager / sweep
  -> session/sandbox_lifecycle.py:ensure_sandbox_ready
       reserve   (short txn, user row locked) a new provisioning_attempt_number
                 when it must provision; Craft PAT
       reconcile (no txn) health check; provision() reuses a healthy pod or
                 creates one from the PodTemplate; restore opencode history
                 before the main container is ready; push managed content
       finalize  (short txn) RUNNING or FAILED, only if the attempt still owns
                 the row
  -> SandboxManager.setup_session_workspace (per session)

Pod "sandbox-<id>" (namespace onyx-sandboxes)
  init: sandbox-init       firewall-init.sh: install proxy CA, iptables lockdown
  init (restartable): sidecar  sandbox_daemon/server.py, signed HTTP API:
                           push, list, outputs manifest, snapshot, history
  container: sandbox       opencode serve, per-session Next.js dev servers
  volumes (emptyDir): workspace /workspace/sessions, opencode-data, managed
```

**One interface, two backends.** `backend/onyx/server/features/build/sandbox/base.py:SandboxManager` defines the
lifecycle, and callers own every transaction ([[#managers-never-touch-db]]). On
Kubernetes the API server talks to the sidecar over signed HTTP
(`backend/onyx/server/features/build/sandbox/kubernetes/sidecar_client.py:SidecarClient`) and uses `kubectl exec`
for the rest. Docker has no sidecar; it runs the same work with `docker exec`
in the single container.

**The pod spec comes from Helm.** `KubernetesSandboxManager._create_sandbox_pod`
reads the `sandbox-pod` PodTemplate and `_overlay_dynamic_fields` adds only
per-pod values: a `hostAliases` entry for the proxy (DNS is blocked inside the
pod), the per-pod opencode Secret references, the dev-origin allowlist, and
the sidecar's push public key. Images, resources, volumes, probes and security
context live in `deployment/helm/charts/onyx/templates/sandbox-podtemplate.yaml`.
A PodTemplate is used because pods are created per user at run time.

**Network lockdown.** `backend/onyx/server/features/build/sandbox/image/firewall-init.sh` sets IPv4 and IPv6
OUTPUT policy to DROP and allows only loopback, established connections, TCP
to the proxy, and the ICMPv6 types that IPv6 neighbour discovery needs. The
`deployment/helm/charts/onyx/templates/network-policy-sandbox-egress.yaml` policy is a second layer where the CNI
enforces it. With `sandboxPod.netAdminLockdown: false`, the init container
skips iptables, and the cluster must enforce proxy-only egress before the
workload starts. Docker always applies the lockdown. A change to these
settings reaches new pods only; running pods keep their lockdown.

**Snapshots.** A session snapshot holds `outputs/` and `attachments/` only.
The agent instructions file, the opencode config, skills and the venv are
rebuilt on restore. The opencode chat history in `opencode-data` is a separate
sandbox-wide archive at one fixed FileStore path, overwritten on each capture.
Capture points:
- sleep (`backend/onyx/server/features/build/session/sandbox_lifecycle.py:sleep_sandbox`): history, then every session;
- the periodic sweep: sessions whose last snapshot is older than
  `SANDBOX_IDLE_TIMEOUT_SECONDS / SNAPSHOT_INTERVAL_DIVISOR`
  (`background/celery/tasks/build/tasks.py`), for users with a
  stale active session, then history only if a session snapshot succeeded;
- recovery of an unhealthy pod (`snapshot_opencode_history_before_recovery`);
- cleanup of a failed runtime (`backend/onyx/server/features/build/session/resource_cleanup.py:_checkpoint_failed_runtime`).

History restore runs before the main container starts, so `opencode serve`
cannot open an empty database first. The sidecar is a restartable init
container whose startup probe hits `/ready`, and `backend/onyx/server/features/build/sandbox/image/sandbox_daemon/server.py`
fails `/ready` until the history is marked restored
(`KubernetesSandboxManager.provision` restores it, then calls
`_mark_opencode_history_restored`). Keep this gate for any sandbox-wide state
that boot must restore.

`create_session_snapshot_keep_latest` commits the new snapshot row before it
deletes old ones. On Kubernetes, restore extracts to a staging directory and
then replaces `outputs/` and `attachments/`
(`backend/onyx/server/features/build/sandbox/image/sandbox_daemon/snapshot.py:restore_snapshot`). The Docker backend extracts
in place with `tar`. Managed-content pushes, not snapshots, use
`backend/onyx/server/features/build/sandbox/image/sandbox_daemon/extract.py:safe_extract_then_atomic_swap`.

**Push transport.** A push carries at most 900 MiB of files:
`MAX_BUNDLE_BYTES` in
`backend/onyx/server/features/build/sandbox/image/sandbox_daemon/extract.py`.
The sender (`_build_targz`) and the run-time skill limit
(`backend/onyx/skills/limits.py:SKILL_RUNTIME_MAX_BYTES`) import it, so the
caps cannot drift. The sender spools the archive to disk and streams it with a
`Content-Length`
(`backend/onyx/server/features/build/sandbox/kubernetes/sidecar_client.py:SidecarClient.push_archive`).
The sidecar refuses a `Content-Length` past `MAX_ARCHIVE_BYTES` (the bundle
cap plus tar and gzip overhead) with a 413 before it reads the body, spools
the rest to disk and cuts a longer stream at that cap.
A failure keeps the live tree. Each mount holds at most two trees: a push
removes that mount's versions other than the live one before it extracts.

**Sweep.** Two tasks on the `sandbox` Celery queue share one per-tenant sweep
(`backend/onyx/background/celery/tasks/build/tasks.py:_sweep_tenant_sandboxes`). The sweep fails stale
`PROVISIONING` attempts
(`backend/onyx/server/features/build/session/resource_cleanup.py:fail_stale_provisioning_sandboxes`), snapshots
active sandboxes and puts idle ones to sleep. Sleep also clears every Next.js
port of the user, so a restored session can get a different port
([[craft-webapp-proxy]]).

- `cleanup_idle_sandboxes_task` runs the sweep for each tenant from the
  per-tenant fanout. It reaches rows whose runtime may be gone and lists no
  runtime resources.
- `reconcile_sandbox_runtimes_task` is cluster-wide. It runs every 15 minutes,
  and is scheduled and runs only when `ENABLE_CRAFT=true`. It lists the tenants that
  own a live runtime resource
  (`backend/onyx/server/features/build/sandbox/base.py:SandboxManager.list_resource_tenant_ids`) and runs the
  sweep for each, including tenants the fanout skips, such as product-gated
  ones. For these tenants the sweep also deletes runtime resources
  (`backend/onyx/server/features/build/sandbox/models.py:SandboxResourceKind`) whose owner row is absent, failed,
  sleeping or terminated, after a grace period
  (`backend/onyx/server/features/build/session/resource_cleanup.py:reconcile_sandbox_resources`). In
  multi-tenant deployments it deletes the resources of tenants that no longer
  exist, after the same grace period; single-tenant deployments retain
  resources labelled with another tenant.
- Craft resource listing omits harness sandboxes, which carry
  `onyx.app/sandbox-kind=harness`
  (`backend/onyx/server/features/build/sandbox/labels.py:is_harness_resource`). They keep the
  component labels, so the egress proxy still identifies them. If a listed
  resource has the harness label when `delete_resource` reads it again, the call
  raises "Resource ownership changed" and the sweep records a retry.
  `terminate` deletes by the Craft name (`sandbox-<id8>`), so it does not reach
  harness resources, which use other names.

**Managed content.** Provisioning and a live push build the skills and user
library payload with the same code
(`backend/onyx/server/features/build/session/sandbox_lifecycle.py:build_managed_content_payload`). The read transaction
must close before the push. `push_managed_content` runs before the sandbox is
reported `RUNNING`, because opencode scans the skills directory once per
instance: a turn that starts during the push misses managed skills for good. It
logs a failure and never raises. `skills_hash` and `skill_omissions` (the
plugins the run-time skill limit left out, [[skills]]) are written only after a
successful push, so the next session create or reload retries.
User library blobs use `FileOrigin.USER_FILE` but have no `UserFile` rows, so
the chat user-file lifecycle does not apply to them.

**Document previews.** `SandboxManager.generate_document_preview` converts a
PDF or PowerPoint file in the session workspace to page images inside the
sandbox. LibreOffice and poppler ship in the image only when it is built with
`ENABLE_SKILLS=true`, the default
(`server/features/build/sandbox/image/Dockerfile`). [[craft-sessions]]
calls it for deck slides and for first-page output thumbnails. The page images
are cached under `outputs/.pptx-preview` and `outputs/.document-thumbnails`,
keyed by a hash of the source path, and reused while the source revision
matches.

**LLM credentials.** The opencode gateway config holds a placeholder API key
(`backend/onyx/server/features/build/session/llm_config.py:build_onyx_gateway_config`). The egress proxy
overwrites the auth headers for the API host with the Craft PAT.

**The Craft PAT.** `db/sandbox.py:ensure_sandbox_pat`
mints one `PatType.CRAFT` token per user, with only the `CRAFT_SANDBOX` scope
and a 30-day expiry, and stores it encrypted on `Sandbox.encrypted_pat`. It
reuses the stored token only when it is the user's single active Craft PAT
with the current scopes. Otherwise it revokes the user's other Craft PATs and
mints a new one. The reserve step calls it on each provision. For a healthy
sandbox it re-mints only when `has_active_craft_pat` is false, for example
after a password change revoked it ([[auth-and-identity]]). The proxy reads
the stored token on each request, so a new token takes effect at once.

**Firecracker runtime (in progress, `SANDBOX_RUNTIME=firecracker` or `auto` only).**
`backend/onyx/microvm/` is the api_server side of the micro-VM runtime:
- `backend/onyx/microvm/agent_client.py`: a typed mTLS client for the host
  agent, with session saves (capture, upload, discard, restore) and the
  managed drive (put, swap). Chat does not use the managed drive for skills:
  `FirecrackerHarnessSandbox.install_skill` sends one skill's files as a plain
  tar to the daemon's `InstallSkill` (rules in the guest-daemon README,
  "Skills"). The backend keeps no record of what a VM has. Stubs in `backend/onyx/microvm/generated/`; the
  `microvm-python-stubs` pre-commit hook fails when they differ from
  `microvm/proto` (`regenerate.sh --check`).
- `backend/onyx/microvm/daemon_client.py`: the guest daemon client, through
  the agent pass-through: Health, Init, exec (run, start, stream by offsets,
  interact, cancel with an optional SIGINT/SIGTERM, inspect, list; at most 64
  tracked executions per VM) and files (read, write, upload, list, delete,
  zip; session-relative. All but upload also take an absolute VM path with
  no session, anywhere except the denied VM paths; the daemon confines only
  such paths in its `--onyx-root` (default `/tmp/onyx`), like session
  paths). Write and
  upload take bytes or a seekable binary file, streamed whole from its start
  in 1 MiB messages; the daemon checks the size. Every call but Health sends
  `x-sandboxd-key`.
- `backend/onyx/microvm/placement.py`: one VM per sandbox, best of K nodes on
  free memory (a node at its `max_vms` cap is skipped),
  `SANDBOX_CAPACITY_UNAVAILABLE` with the reason. New `VmRequest`s default to
  32 GiB of scratch; placement keeps larger template disks. Sparse growth
  preserves the small shared template. Existing VMs keep their size until recreated.
  When every node refuses,
  placement deletes the attempt's daemon key, unless it skipped the pinned
  node (no template there) without a Create. Wake is an
  idempotent ensure: it reads the durable placement record and asks that
  node's agent whether the VM runs. Before Create it takes the sandbox's
  reservation (attempt, node) atomically; a Create with no known outcome
  keeps the reservation on its node. Each attempt gets a random daemon key,
  stored encrypted in the tenant cache before Create. A rejected or lost key,
  an exited VM, or a dead node creates the next attempt; the caller must
  store the returned attempt. A node is dead when its registration expired
  or ended (an agent that stops on a drained node calls
  `POST /microvm/node/deregister`), or its last state report is older than
  `SANDBOX_FC_NODE_REPORT_TIMEOUT_SECONDS` (180 s).
- `backend/onyx/microvm/registry.py`: placement records, reservations and
  daemon keys have no TTL. Record writes are fenced on (attempt, generation)
  with `CacheBackend.replace_if_value` / `delete_if_value`. Redis must use a
  `volatile-*` or `noeviction` policy (the chart's bundled Redis uses
  `allkeys-lru`), or use the Postgres cache backend.
- `backend/onyx/microvm/lifecycle.py`: wake, Init, activity, the idle evictor
  (decides, and stops only after a saved checkpoint).
- `backend/onyx/microvm/reconcile.py`: the per-node reconcile pass, driven by
  pushed node reports. Each agent pushes its VMs and recently ended VMs to
  `POST /microvm/node/state`, signed with its registered key
  (`backend/onyx/microvm/node_report.py`), and the api_server reconciles that
  node under a per-node lease: it clears records of ended VMs, and adopts a
  VM that a reservation names once its daemon holds the attempt's key. It
  stops a VM of an older attempt on that report, and an unknown VM only
  after `SANDBOX_FC_ORPHAN_GRACE_SECONDS` (no checkpoint). A record that no
  reported VM names is cleared after a fresh `List` under the sandbox lock.
  See `microvm/README.md`, "Sandbox state model".

Agents become reachable when their signing-key registration carries
`agent_address`.

Harness sandboxes (the agent harness runs outside the sandbox):
- `backend/onyx/server/features/build/sandbox/harness_base.py:HarnessSandbox`
  is the narrow interface the new harness calls: `ensure_running`, the
  `exec_command` / `write_stdin` contract (yield time, head and tail output
  caps, "\x03" sends SIGINT; the exec limits live in
  `.../sandbox/exec_output.py`, whose `ExecOutputBuffer` keeps one call's
  output, 1 MiB head and tail, and counts the characters between them; live
  deltas carry the head. The caller cuts what the model gets and what streams
  ([[code-execution]])). A cancel of the current signal ends the wait and
  kills the command however the wait ends (also when the consumer drops the
  stream); a call cancelled before its command starts or its input is
  written does neither. `read_file` / `write_file` (exact bytes, a mode;
  a write also takes a seekable file, for example a file store
  `read_file(use_tempfile=True)`, and streams it whole from its start, or
  the bytes in parts; an optional transfer timeout), `delete_listed_files`
  (lists the entries below a directory with size and modification time, up
  to `max_entries`, `truncated` past it, and deletes the files that a
  caller's function picks, on one VM lookup),
  `stat_files` (the guest daemon's typed `StatFiles` RPC over `os.Root`:
  each path's own entry and link target, and its target through the links
  inside the session with a device and inode identity, or why there is none:
  missing, escapes, loop; at most 8 links per path; up to 1,000 paths and
  1 MiB of path bytes per call; an older root drive fails with a message
  that it updates after a restart) and `delete_file` for apply_patch,
  `session_files` (a `SessionFiles` bound to the running VM instance: a
  write and a delete that share the session path checks of `write_file` and
  `delete_file`, a listing of one directory, and one busy mark; a purged
  session is refused, and a write that finds its session purged deletes the
  session directory again; each turn's background copies of chat files and
  search result files use them: see
  the docstring of `tools/tool_implementations/sandbox/file_copies.py`
  ([[code-execution]])), and busy signals (turn,
  background-copy, parked-approval and live view marks; an open live view
  renews its `browser_view:<chat>` mark).
  `read_file`, `write_file`,
  `delete_file` and `delete_listed_files` also take an absolute path under
  `ONYX_VM_FILES_ROOT` (`/tmp/onyx`,
  `server/features/build/sandbox/harness_base.py:onyx_vm_path`), which the
  daemon confines to its onyx root with no session: the call wakes the VM but
  restores no session, and session saves never include the path. They refuse
  every other path outside the session directory. A publish (`library_create_library_file`) reads
  through `read_file`. `render_preview` converts a `.pptx` or `.docx` to a
  PDF with the root drive's LibreOffice and, when the caller asks for the
  first page, draws a JPEG of it (also of a `.pdf`) with poppler. The
  source is a path that `read_file` accepts (a session path or one under
  `ONYX_VM_FILES_ROOT`, through `_file_target`), or file bytes, which it
  writes into its scratch directory and which need no chat session (a
  `HarnessSandboxKey`, not a `HarnessSandboxRef`). It runs typed argv execs
  (`daemon.run`, no shell) in a scratch directory under
  `ONYX_VM_FILES_ROOT/renders` that it deletes, within the caller's budget,
  which starts once the VM runs (a publish gives all renders of a call one
  30 s budget from its first read; a chat file preview gets 30 s). It
  returns None only when the converter rejects the file (a step fails, or
  LibreOffice makes no PDF); an output that is too large, or a first page
  that poppler cannot draw from a converted PDF, is None in the result. It
  raises `RenderBudgetSpentError` when the budget runs out, and the
  sandbox's own errors when the sandbox cannot be reached, after which a
  retry can succeed. A cancel, or a broken stream, kills the running step
  before the delete. LibreOffice runs
  without the AF_UNIX shim of
  `backend/onyx/skills/builtin/pptx/scripts/office/soffice.py`: the guest
  allows AF_UNIX sockets, and `deployment/craft-runtime/check-kvm.sh` runs
  the runtime smoke test's `soffice` conversion in a real VM.
  Each chat session works in `SESSION_WORKSPACE_ROOT/<session_id>`
  (`/home/onyx/workspaces`); file calls take paths by
  `session_relative_path`. For a missing file, `read_file` raises
  `SandboxFileNotFoundError`, `stat_files` reports it and `delete_file`
  returns False. A yield window counts from the
  Start or the write, so a slow wake does not use it up; `wall_time_seconds`
  covers the whole call.
- The chat sandbox tools ([[code-execution]],
  `backend/onyx/tools/tool_implementations/sandbox/sandbox_tools.py`) call it with the
  user's `Sandbox` row and the chat session ID. The first call of a
  response's sandbox tools gets or creates the row
  (`backend/onyx/db/sandbox.py:get_or_create_sandbox`,
  safe against a race on the unique `user_id`; a new row is `TERMINATED`,
  with no pod runtime). Chat and the new Craft harness share one VM per
  user, in separate session directories. The row's
  `provisioning_attempt_number` counts Craft's pods; harness calls do not
  read it: the harness's own attempt record (`harness_state.last_attempt`)
  fences VMs.
- `.../sandbox/daemon_harness.py:DaemonHarnessSandbox` holds the logic that
  every guest daemon (sandboxd) backend shares: exec records, stdin, Stop,
  file calls, `stat_files`, skills, renders, session setup, turn-end saves
  and the purges (`purge_session` / `purge_sandbox`, on the
  `HarnessSandbox` interface; `.../firecracker/purge.py` calls them through
  `get_harness_sandbox`). A backend gives the hooks: the running instance
  (daemon client and `(attempt, generation)`), the instance if it runs, a
  `SessionTransfer` for saves and restores
  (`.../firecracker/session_saves.py`), the session-setup fence, the stop
  for a purge, `_forget_sandbox` (clears the backend's own records of a
  purged sandbox), and `touch`.
- `.../sandbox/firecracker/harness_sandbox.py:FirecrackerHarnessSandbox`
  implements the hooks on the microvm code: wake on the first call (capacity
  retry for 10 s), Init only when `Health.initialized` is false or the
  Health generation is not the VM's generation (under a cache lock per VM
  instance, so concurrent wakes run one Init). Exec
  sessions are durable records in the tenant cache
  (`.../firecracker/harness_state.py`, no TTL, compare-and-set, the 64 most
  recently used per sandbox); a record of another VM instance raises
  `ExecSessionEndedError`. Commands send `Command.session_id`, so the daemon
  makes the session directory and uses it as the default cwd. A full daemon
  execution table (`EXECUTION_CAP_REACHED`) raises `ExecCapReachedError`.
  Each command has a client label; when Start gets no answer, the harness
  finds the command by that label and adopts it.
- `.../sandbox/container/harness_sandbox.py:ContainerHarnessSandbox`
  implements the hooks for one container per sandbox, without KVM:
  `.../container/pod_runtime.py:PodRuntime` (a pod from the PodTemplate
  `SANDBOX_HARNESS_POD_TEMPLATE` plus an overlay, a daemon Secret owned by
  the pod) or `.../container/docker_runtime.py:DockerRuntime` (Compose,
  `firewall-init` entrypoint, `pids_limit`, optional `SANDBOX_DOCKER_RUNTIME`).
  The image is the craft-runtime `container` target; the guest daemon
  listens on TCP with TLS, and the client pins a self-signed certificate
  made per container (`.../container/tls.py`). The container record
  (`.../container/state.py`) holds the name, address, `(attempt,
  generation)` and the certificate; the daemon key uses the per-sandbox key
  record of `onyx/microvm/registry.py`. A daemon restart is a new
  generation (Init again; old exec records end); session files follow the
  attempt (`RunningInstance.files_identity`), so they outlive the restart.
  An unusable container is replaced by the next attempt. Saves stream CaptureSession into the file store and back
  (`.../container/transfer.py:FileStoreSessionTransfer`). The Celery sweep
  (`SWEEP_HARNESS_CONTAINERS`, beat only with
  `backend/onyx/server/features/build/configs.py:CONTAINER_HARNESS_ENABLED`) deletes containers without a
  record after the resource grace time and sends
  `STOP_IDLE_HARNESS_CONTAINER`, which saves every session and deletes the
  container. `.../sandbox/harness_factory.py:get_container_harness_sandbox`
  builds it. On Kubernetes the pods start from
  `deployment/helm/charts/onyx/templates/harness-sandbox-podtemplate.yaml`
  (`harnessSandbox` values; daemon port ingress in
  `deployment/helm/charts/onyx/templates/network-policy-harness-sandbox-daemon.yaml`);
  on Compose the `deployment/docker_compose/docker-compose.sandbox.yml` overlay (`onyx-cli deploy install
  --include-sandbox`) turns it on.
- `.../sandbox/harness_factory.py:get_harness_sandbox` picks the backend.
  `CONTAINER_HARNESS_ENABLED` is `SANDBOX_CONTAINER_HARNESS=true` with
  `SANDBOX_RUNTIME` `auto` or `pod`. Firecracker
  (`backend/onyx/microvm/configs.py:HARNESS_SANDBOX_ENABLED`) needs
  `firecracker` or `auto` on Kubernetes (`SANDBOX_FIRECRACKER_ENABLED`:
  `auto` with `SANDBOX_BACKEND=docker` never uses it) and `SANDBOX_FC_TEMPLATE`.
  With both on, `.../sandbox/harness_selection.py:SelectingHarnessSandbox`
  sends each call to its sandbox's backend: a container record or (while a
  live node serves) a placement keeps the sandbox where it runs; else a new
  start goes to Firecracker when `availability.firecracker_available`, else
  to a container, with a short choice mark so API pods agree. A Firecracker
  capacity error does not fall back. Purges run on both. `SANDBOX_FC_TEMPLATE`
  is the source image tag of the root drive. Each node names its templates
  `<tag>-<key hash[:12]>` and the hash differs per node, so
  `backend/onyx/microvm/models.py:NodeInfo.template` takes an exact version or that node's newest
  compatible template of the tag. Opencode sessions keep
  `get_sandbox_manager` (pod or Docker).
- Session saves (`.../firecracker/session_saves.py`): the idle evictor
  (node reports, `get_eviction_policy`, 15 min) saves each session on the
  VM first, in the background, through `AgentSessionTransfer` (the
  `SessionTransfer` of Firecracker): CaptureSession of the session's top-level
  directories and files (without dependencies, caches and the chat file
  and search result file copies in `attachments/`; files go under
  `.onyx-top-level` in the archive, which older daemons restore as a
  directory; a later save sends that directory as a root, and the daemon
  takes its files back as top-level files), presigned upload, file
  store finalize, commit of the new save in the cache, then deletion of the
  old archive. A busy sandbox (running command, turn, background file
  copy, parked approval) or a
  failed save keeps the VM. A session's first use on a new VM instance
  restores its last save, once across pods (cache lock + session-instance
  record). The record is written under the placement lock only while the
  placement is still that instance. Session setup takes no command slot.
  The stop renews its sandbox lock before each session's save and keeps the
  VM if it lost the lock. A session with no directory keeps its last save.
  The browser profile (the user's sign-ins) is the session named by the
  sandbox ID (`chrome/` in it): the browser calls restore it like a chat
  session before Chrome starts (and set up the chat's own session, where its
  downloads go), chat retention keeps it (`get_retained_session_ids`), a stop closes Chrome (`BrowserStop`) before
  it saves the sessions so the cookies are written, its save leaves out
  Chrome's caches and locks (`BROWSER_PROFILE_EXCLUDED_NAMES`), a turn end
  never saves it, and a sandbox purge and "clear browser data" delete it.
  A clear whose VM is on a node that is not registered drops the
  placement record, so that VM never serves the old profile again.
  A configuration error in the eviction
  policy turns idle eviction off; it never fails the node report.
  On a draining node (NodeInfo drain state, read by each report) every VM
  counts as idle, so it is saved and stopped once not busy. Each call
  records "wanted" for the sandbox; a stop's save gives way to a call
  within the placement lock wait (capture and upload are cancelled). The
  end of a turn saves that session in the background
  (`SANDBOX_FC_TURN_END_SAVE_INTERVAL_SECONDS`, default 300, 0 = off). One
  save per session runs at a time (non-blocking session lock; a stop that
  finds it held keeps the VM).
- Purge (`.../firecracker/purge.py`, delete hooks, all after the DB
  commit): a Craft session delete
  (`backend/onyx/server/features/build/session/api.py:delete_session`)
  deletes that session's save, its directory on the running VM and its
  exec records. A user's chat delete, hard or soft
  (`backend/onyx/server/query_and_chat/chat_backend.py:delete_chat_session_by_id`;
  `delete_all_chat_sessions` purges in a background thread) does the same for
  the chat session: no one can restore a soft-deleted chat. A chat purge
  also deletes the chat's tool results directory, by the purge rule at
  `backend/onyx/server/features/build/sandbox/harness_base.py:TOOL_RESULTS_ROOT`
  ([[code-execution]]). The API routes
  purge, not `db/chat.py`: a VM purge needs the host agent client
  certificates, which the light worker that runs chat retention lacks. A
  session the harness has no record of (save, instance mark or exec record)
  costs only cache reads and, while the VM runs, that one delete. A user delete (`delete_user_from_db`
  in a background thread, `UserManager.delete`) and the last-admin tenant
  delete stop the VM and delete every save and record of the
  sandbox. At the end of each chat retention chain
  (`backend/ee/onyx/background/celery/tasks/ttl_management/tasks.py`),
  `purge_expired_harness_sessions_task` runs on the `sandbox` queue (the
  heavy worker has the host agent client certificates). It purges up to
  100 saved sessions whose chat session is gone or whose build session had
  no activity in the window.
  A purge mark makes a save in progress drop its archive instead of
  committing. Saves are indexed per sandbox in the tenant cache. A session
  purge also takes the chat's next copy generation, so the chat's
  background file copies stop (`.../sandbox/file_copy_state.py`; the
  Generations rule in `tools/tool_implementations/sandbox/file_copies.py`).
  A chat's
  published files are chat files, not sandbox state: a hard chat delete
  deletes them, and a soft delete keeps them ([[chat-persistence]]).

---

## Contracts and traps

1. `image-ships-with-api-server` **The API server and the sandbox image ship
   together; running pods keep their image.** The image tag follows the
   application tag. The sidecar daemon ships in the image and the API server
   calls it, with no version negotiation. A healthy pod is reused, so an old
   image stays in use until sleep or recovery replaces the pod. Change both
   sides of a sidecar or `backend/onyx/server/features/build/sandbox/image/sandbox_daemon/models.py` contract in one release,
   and make new requests safe against an old daemon. Stored archives cross
   deploys too: a sleeping session wakes from a session archive or history
   archive that older code wrote. A change to the archive layout or
   `backend/onyx/server/features/build/sandbox/image/sandbox_daemon/snapshot.py:_SNAPSHOT_ROOTS` must keep `restore_snapshot`
   and the history restore able to read the old form, or sleeping sessions
   lose outputs or agent history.
2. `internet-egress-intentional` **General internet egress is intentional.**
   The lockdown forces traffic to the proxy, and the proxy forwards public
   hosts with no policy check. Only requests to a connected app or MCP server
   are policy-gated ([[craft-external-apps]]). Do not treat "the sandbox
   reached `example.com`" as a bypass. Do not add an allowlist without a
   product decision: package installs depend on it.
3. `pod-fields-in-helm` **Put pod fields in Helm, not Python.** A field set in
   Python outside
   `server/features/build/sandbox/kubernetes/kubernetes_sandbox_manager.py:KubernetesSandboxManager._overlay_dynamic_fields` drifts from the chart.
   `_require_container` raises a version-skew error when the template lacks an
   expected container.
4. `pods-watch-rbac` **`pods:watch` is required.**
   `server/features/build/sandbox/kubernetes/pods.py:SandboxPodOps._wait_for_pod_ready` uses
   `kubernetes.watch.Watch()`. Python never names the verb, so a search for
   RBAC needs misses it. Without it, provisioning fails whenever the pod is not
   ready at the first read, with no polling fallback. Only a real cluster test
   shows this.
5. `provisioning-writes-fenced` **Provisioning writes are fenced.** Status
   updates in `db/sandbox.py` require the row to still
   hold the attempt's `provisioning_attempt_number`. A superseded attempt's
   late write does nothing. Keep this condition on every new status write.
6. `sleep-fail-closed` **Sleep is fail-closed.** If any snapshot or session
   workspace listing fails,
   `server/features/build/session/sandbox_lifecycle.py:sleep_sandbox` aborts and the sandbox stays
   `RUNNING` for the next sweep. It raises, and the sweep and the reconciler
   finish their other work and then fail, so a sandbox that cannot be slept or
   a resource that cannot be removed is reported, not only logged. An unhealthy
   endpoint does not prove files are lost. The session creation lock is held around the final check and
   termination, so a new session cannot start in a pod that is being removed.
7. `exec-completion-sentinel` **Use the completion sentinel for exec
   scripts.** The Kubernetes exec client returns buffered output without
   raising on a non-zero exit or a timeout. Session workspace setup is done
   only when the output holds the sentinel from `backend/onyx/server/features/build/sandbox/session_workspace.py`.
8. `sessions-root-defined-twice` **`SESSIONS_ROOT` is defined twice.**
   `backend/onyx/server/features/build/sandbox/session_workspace.py` and `backend/onyx/server/features/build/sandbox/image/sandbox_daemon/snapshot.py`
   each hold it, because the daemon cannot import the API server package.
   Change both.
9. `sidecar-requests-signed` **Sidecar requests are signed and fresh.**
   `backend/onyx/server/features/build/sandbox/image/sandbox_daemon/server.py:_verify_signature` checks an Ed25519 signature
   over timestamp, path and body hash, with a 60-second window. The worker that
   runs the `sandbox` queue needs the push private key and the sidecar-port
   ingress rule in `deployment/helm/charts/onyx/templates/network-policy-sandbox-push.yaml`. The `scheduled_tasks`
   worker drives sandboxes too, so the same policy also gives it the opencode
   and dev-server ports. Update the policy if either worker or queue moves.
10. `history-persistence-flag` **Check `supports_opencode_history_persistence`
    first.** The base class
    `server/features/build/sandbox/base.py:SandboxManager.create_opencode_history_snapshot` raises
    `NotImplementedError`. A new backend must set the flag, implement it, and
    restore the history during provisioning.
11. `cleanup-proof-not-cache` **Do not mix cleanup proof with cache state.**
    Before it deletes the resources of a `FAILED` sandbox, cleanup takes a
    fresh checkpoint unless `Sandbox.cleanup_checkpoint` still matches the
    attempt, storage identity and heartbeat
    (`backend/onyx/server/features/build/session/resource_cleanup.py:_prepare_failed_resource_cleanup`). It deletes with
    the observed resource identity. The Redis retry key only delays a retry; a
    cache entry never authorizes a deletion. A heartbeat clears the proof
    (`db/sandbox.py:update_sandbox_heartbeat`, which
    flushes; a function of the same name in
    `db/build_session.py` commits), so any path that writes
    into a session workspace must commit a heartbeat before the write, as
    `SessionManager.upload_file` and `delete_file` do. Without it, a sweep can
    delete a volume or pod that holds files no checkpoint captured.
12. `preview-cache-dot-prefix` **Preview caches depend on the dot prefix.** The
    caches live under `outputs/`, so only the leading dot keeps them out of the
    output list (`backend/onyx/server/features/build/sandbox/image/sandbox_daemon/models.py:is_hidden_workspace_name`).
    Snapshots exclude `outputs/.document-thumbnails` in two places that must
    agree: `backend/onyx/server/features/build/sandbox/image/sandbox_daemon/snapshot.py:_is_excluded_snapshot_dir` and the
    `tar --exclude` in `DockerSandboxManager`. A new cache under `outputs/`
    needs a dot name and, if it must not survive sleep, an entry in both
    places.
13. `managers-never-touch-db` **Sandbox managers never touch the database.**
    Implementations of `backend/onyx/server/features/build/sandbox/base.py:SandboxManager` take no session. The
    caller (`SessionManager`, Celery tasks) owns every transaction. Managers
    make one database read: `load_settings()` for the organization instructions
    when they build the agent instructions file ([[craft-admin]]). Callers
    avoid a transaction across pod or container I/O, with one exception:
    `SessionManager.upload_file` holds the session row lock through the file
    write, to enforce the attachment quota ([[craft-sessions]]).

---

## Decisions

- **Browser security updates do not wait for Debian.**
  `backend/onyx/server/features/build/sandbox/image/install-browser.sh` pins
  Chrome for Testing and verifies the selected archive with its architecture's
  checksum. `ods audit image --sbom /opt/chrome/browser.cdx.json` scans the
  explicit browser inventory with Grype alongside the OSV image scan. Findings
  use ODS reports, the shared CVE allowlist, and the existing CVE alert lifecycle.
  Update deadlines use separate S3 state at `s3://onyx-internal-tools/audit/updates.json`. Routine updates
  have 72 hours from first observation; maintenance monitoring warns after 24 hours.
  Emergency minimum versions block immediately. A new release or failed PR does
  not reset existing deadlines. PR audits scan vulnerabilities without update-policy access.
  Deployment audits enforce freshness and fail if policy is missing. Missing inventory fails every audit.
  Stale observations warn while recorded deadlines remain enforced.
  Deployment records sandbox audit status separately and requires success before
  sandbox publication, including reuse of an existing context image.
  `.github/workflows/cve-tracking.yml` observes releases independently of pin PRs.
  `.github/workflows/update-sandbox-browser.yml` uses the shared task-PR workflow
  to update main and the four newest release lines every four hours.


- **One sandbox per user, not per session.** Sessions share a warm pod, the
  managed skills and the user library.
- **A signed sidecar for file and snapshot work.** The main container never
  holds object-store credentials; the API server stores archives through the
  FileStore. Do not add storage CLIs to the image.

---

## Known issues

- Opencode history has no per-turn capture. A pod that dies between capture
  points loses the chat history recorded since the last one. The history
  archive has no older version to fall back to.
- The backends snapshot different content. The Kubernetes daemon excludes
  `node_modules` and `.next` and fails above 100 MiB
  (`backend/onyx/server/features/build/sandbox/image/sandbox_daemon/snapshot.py:MAX_SNAPSHOT_ARCHIVE_BYTES`). The Docker
  manager's `tar` excludes only the thumbnail cache and has no size limit.
  Neither backend excludes `outputs/.pptx-preview`, so slide images count
  toward the Kubernetes limit. Because sleep is fail-closed, a Kubernetes
  session above the limit can keep its sandbox awake. These consequences are
  reasoned from the code, not tested.
- In Craft (pod and Docker), agent browser state lives outside the session
  workspace and is lost on sleep. The Firecracker chat browser saves its
  profile, login cookies included, in the file store as a session save.
- Docker mode mounts the host Docker socket in the API server and background
  worker. Only enable it on hosts you control (see the sandbox `README.md`).

---

## Dependencies

- [[craft-external-apps]]: the proxy all sandbox traffic goes through; its CA
  is installed by `backend/onyx/server/features/build/sandbox/image/firewall-init.sh`.
- [[craft-admin]]: organization instructions in the agent instructions file.
- [[file-store-and-user-files]]: snapshot archives under
  `FileOrigin.SANDBOX_SNAPSHOT`.
- [[background-jobs]]: the Beat entry and the `sandbox` queue.
- [[multi-tenancy]]: tenant labels on resources and tenant keys in paths and
  locks.
- [[skills]]: managed skill content pushed into the `managed` volume.
- [[auth-and-identity]]: the PAT type and its revocation on password change.

---

## Recipes

- `sidecar-endpoint` **A sidecar endpoint.** Copy the snapshot-create route in
  `backend/onyx/server/features/build/sandbox/image/sandbox_daemon/server.py` and its `SidecarClient` call; list the routes
  with `git grep -n '@app\.' backend/onyx/server/features/build/sandbox/image/sandbox_daemon/server.py`.
  Keep the signature check, and add the models to `backend/onyx/server/features/build/sandbox/image/sandbox_daemon/models.py`.
  Handle an old daemon that lacks the route ([[#image-ships-with-api-server]]).
  Give the Docker backend the same behaviour with `docker exec`.
- `sandbox-wide-artifact` **A sandbox-wide artifact that must survive sleep.** Copy the opencode
  history: a create and restore route, a capture point at each place listed
  under Snapshots, and the `/ready` gate if boot must restore it. The
  per-session snapshot only carries `outputs/` and `attachments/`.
- `pod-setting` **A pod setting.** Change
  `deployment/helm/charts/onyx/templates/sandbox-podtemplate.yaml`. Add to
  `_overlay_dynamic_fields` only a value that differs per pod
  ([[#pod-fields-in-helm]]). A new Kubernetes API call needs its verb in
  `deployment/helm/charts/onyx/templates/sandbox-rbac.yaml` ([[#pods-watch-rbac]]).
- `sandbox-backend` **A sandbox backend.** Copy `DockerSandboxManager`; list the backends with
  `git grep -n 'class .*SandboxManager' backend/onyx/server/features/build/sandbox/`.
  Register it in `backend/onyx/server/features/build/sandbox/factory.py:get_sandbox_manager` and set
  `supports_opencode_history_persistence` ([[#history-persistence-flag]]).
- `investigate-craft-fails-to-start` **Investigate "Craft fails to start".** Read the user's `Sandbox` row:
  `PROVISIONING` that does not end points to the pod wait, `FAILED` to a
  provision error in the API server log. On Kubernetes, run
  `kubectl get pods,events -n onyx-sandboxes` and read the `sandbox-init` and
  `sidecar` container logs. A provision error with a 403 `ApiException`
  from the pod watch means `pods:watch` is missing ([[#pods-watch-rbac]]).
- `setup-sleep-wake-test` **Set up a sleep and wake test.** Lower `SANDBOX_IDLE_TIMEOUT_SECONDS`, wait
  for a sweep, and confirm the pod is gone and the `Sandbox` row is
  `SLEEPING`. Send a message to the same session and confirm its outputs come
  back. For a local kind cluster, use the `onyx-craft-dev` skill and
  `deployment/helm/dev/README.md`.

---

## Verification

- Integrated harness image: `deployment/craft-runtime/check-kvm.sh` converts
  the image and runs the daemon, init, restore, and tool smoke tests on x86
  KVM with the pinned guest kernel. Container smoke and rootfs conversion
  alone do not establish VM tool coverage.
- Container image: `deployment/craft-runtime/check-container.sh` runs the
  daemon in the `container` target (as uid 1000, and through `firewall-init`)
  and calls it over TLS (`microvm/internal/guestd/containertest`).
  `CHECK_CONTAINER_RUNTIME` runs it on another OCI runtime, such as `runsc`.
- Container harness backend: `.github/workflows/pr-craft-container-backend-tests.yml`
  builds that image and runs `backend/tests/external_dependency_unit/sandbox_container`
  against Docker and kind. Its `gvisor` job does not block; the results are in
  `deployment/craft-runtime/README.md`.
- Unit: `backend/tests/unit/onyx/server/features/craft/sandbox/`.
- Lifecycle, sweep and snapshots with real Postgres and Redis:
  `backend/tests/external_dependency_unit/craft/`.
- Real cluster: `backend/tests/integration/tests/craft/k8s/` (kind setup in
  `deployment/helm/dev/README.md`). Only these tests catch
  [[#pods-watch-rbac]].
- Network posture: `backend/tests/integration/tests/craft/docker_e2e/`.
