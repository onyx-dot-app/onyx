# Craft Sandboxes

> The sandbox runtimes of chat's agent harness: Firecracker microVMs and
> container sandboxes (Kubernetes pods or Docker containers), the guest
> daemon, session saves, and the network lockdown that sends all traffic to
> the egress proxy.

**Verified against:** `eed744e142` (2026-11-30)
**Edition:** CE. EE adds the billing tier of the sandbox fair-use limits
(`backend/ee/onyx/server/features/sandbox/fair_use.py`).

---

## User experience

Chat runs agent commands in the user's sandbox (`HarnessSandbox`): a
Firecracker micro-VM on a KVM node, or a configured container backend
(Kubernetes pod or Docker container). The
user never manages the sandbox. Sessions save to object storage and restore on
the next use.

The agent can reach the public internet through the egress proxy. It cannot
reach cluster or host services other than the Onyx API and the MCP servers
that the proxy allows.

An operator deploys sandboxes on Kubernetes or Docker Compose. The Helm value
`craft.sandboxRuntime` (`auto` default, `firecracker`, `pod`, `off`)
sets `SANDBOX_RUNTIME` (backend default `pod`; `off` acts as `pod`). It serves
the chat sandbox tools. With `auto`, the chart renders the
host agent, sandbox-proxy and their certificates only
when it has a stable, beta, cloud or nightly-latest release tag, or explicit image tags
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
in the sandbox section of the EE Service Status page `/admin/service-status`
(`web/src/views/admin/ServiceStatusPage/SandboxSection.tsx`, Business tier,
hidden on cloud). The old `/admin/sandbox` path redirects there.

---

## Scope

This component owns:
- the `HarnessSandbox` interface and its Firecracker and container backends;
- the sandbox images, the guest daemon and the network lockdown;
- the Helm harness pod template, RBAC and network policies, and the local
  Kubernetes dev tooling;
- the Firecracker runtime (Go): the guest daemon and the
  in-guest egress relay inside each VM, and the node agent on each KVM node.
  The API server will reach a VM's guest daemon through the node agent: the
  agent forwards each `Sandboxd` call, routed by the `x-sandbox-id` metadata,
  over mTLS and then vsock, without decoding it. The guest daemon runs as
  root, but it runs each command as the sandbox user (uid 1000,
  `--command-user`). `BrowserStart` and `BrowserStop` run the browser
  service, which owns the tabs of each chat, and the one headless Chrome per
  VM that the service launches over a pipe (no DevTools port). The daemon
  owns both outside the command cgroups, so they outlive each command. They
  run as the `onyx-browser` user (uid 900), and the profile session
  directory belongs to that user (mode 0700), so no command of the sandbox
  user can drive Chrome or read the cookies (root commands, with
  `--command-user=`, are trusted). Chrome runs with its sandbox in a VM. The browser
  writes nothing in a chat's directory except `downloads/`, which
  `BrowserStart(chat_session_id)` makes with the browser user's group: a
  snapshot returns its screenshot as data and the API server writes it
  (`SandboxBrowser.call`). The browser never opens a chat file: for an
  upload the API server calls `BrowserStageUpload`, and the daemon (root)
  copies the chat files that the command user can read into a folder of
  that chat that only the browser user can open (at most 50 MiB and 20
  files in all, the same caps in the daemon, the service and the file
  chooser route; the waiting copies share 200 MiB and 1024 files and
  folders). The file chooser route writes the viewer's files to
  `browser-uploads/<8 hex>/` of the chat first, one new folder per file;
  when a write or the stage fails, it deletes those folders with their
  files (a recursive `delete_file`). An agent upload stages its files in the
  same `browser_call` (`upload_paths`), on the VM instance that it dials,
  in the call's time budget, and a stop of the turn ends the staging. The
  service takes a staged file only for the chat of its folder. The profile session is private to the browser user
  from the time it appears, also on a restore (`browser_profile`, or the
  session named by the `Init` sandbox ID when a node agent drops the flag). A profile
  that an older daemon left open to commands is replaced by a private copy at
  the next launch; when a process can still write one of its files, the launch
  fails and the profile stays as it was. Before
  the profile restore and `BrowserStart`, the API server checks the daemon's
  `Health.browser_service_protocol` and restores the profile on that same
  VM instance, so an older image does not get the saved sign-ins from this
  API server. Exception: the check runs once per instance, and a
  browser-started marker that an older API server wrote for a running VM
  skips it, so that VM keeps the profile that it already has until
  `BrowserStart` refuses its protocol. When the protocol changes, stop or
  drain the VMs of the older image during the rollout. The daemon
  relays vsock port 3011 to the service. The daemon accepts vsock
  connections (its API port and 3011) only from the host (CID 2), so no
  process in the guest reaches the service through vsock loopback. The API server reaches the service
  through the node agent's `Dial`, in the service's length-prefixed frames:
  one exchange per agent browser call (`HarnessSandbox.browser_call`; a
  call with `origins` acts only on a tab whose main frame is on one of
  those sites, see code-execution.md. This is a site approval, not a network
  allowlist: `navigate` and `open` in the current tab check the URL or
  history destination before the tab moves; `open` with a new tab checks
  it after the tab exists and before its request, since a takeover can come
  while the tab opens. One rule covers redirects, popups and scripts that
  move other windows (`withSiteGuard` and `checkDocumentRequest`): while
  a chat has agent writes with `origins` (guarded
  writes) running, no page of that chat (tab or popup) requests a
  main-frame document of a site that none of those writes allows. The
  check is a browser-wide CDP `Fetch` on the browser session, since
  Playwright routes do not see redirects. A blocked request fails the
  chat's running guarded writes with `site_not_allowed`, and the page shows
  Chrome's error page. Iframes and subresources are not checked, and pages
  of other chats are not checked. A tab that a viewer controls goes to any
  site, but a takeover frees the tab only after the guarded writes of its
  chat that ran at that time end, and the viewer's input waits behind
  them. Until the agent work that runs at the takeover ends, the `control`
  message to the new owner has `waiting: true`, and the panel says
  "Taking control after Onyx's current action ends…". Only a change of owner resets this: a takeover that another
  viewer's control refuses leaves the owner free. With no guarded write,
  nothing is blocked: the next agent call checks the site of its own page.
  One case needs more: a popup's first
  request can leave after the write that opened it ends, so a page that a
  guarded write opens keeps that write's sites until it commits a document
  with a URL other than about:blank (`openingPopups`), or until an agent
  write uses it. An empty `origins` list allows no site, also in this
  record. A dialog answer (`dialog` with `origins`) is a guarded write too,
  but it does not wait in the tab's queue: the action that opened the
  dialog can still hold it. The answer resumes page script, so each page of
  the chat that a viewer does not hold (also a popup that is not a tab yet)
  keeps the answer's sites until its next document commits or an agent
  write uses it (`answeredPages`). A page that a page with either record
  opens gets that record in `openingPopups`, also after the write or answer
  ends, so nested popups keep it too. When
  the script asks the dialog's page at once to go to another site, the call
  waits for the refusal and fails with `site_not_allowed`.
  The site of a main frame is its URL's origin; a URL with no origin
  (about:blank, data:) uses the origin that Chrome gives the main frame's
  page context (`Runtime.executionContextCreated`), so a blank popup counts
  as its opener's site and a new blank tab as no site, and a dialog in a
  blank popup can be answered (no page script runs while a dialog is
  open). Without that event the service reads `self.origin` in an isolated
  world, within the call's time. A snapshot with `origins` is refused
  when the main frame loads another document while it reads, a wait holds
  only when its condition holds on one document of an approved site, and
  status reads the tab's URL, title and dialog after the site lookup and
  shows no content when the document changed meanwhile. Each tab result
  that hides content (`freshTabJson`) has `redacted: true` and a
  `redactedReason`, so the model does not take the empty title for a page
  that still loads. A
  new main-frame document clears the tab's title, so a tab on an approved
  site never shows the title of the site before it. Subresources, frames and the live view
  between agent calls are not blocked. A takeover (Take control or New tab) writes `<profile>/onyx-signed-in`
  before the user gets control and fails if the write fails; "clear browser
  data" deletes it with the profile. After the service closes Chrome
  cleanly, it writes `onyx-profile-version`: a hash of `Local State`,
  `Preferences` and the cookies. Before Chrome starts, a profile with data
  gets the marker unless the stamp matches, so a profile that an older
  service used (a release before the marker, or a rollback) asks from the
  first call; the stamp is then removed, so a kill leaves none. The daemon
  reads `service_protocol` from the running service (a `protocol` hello;
  a service without it gives 0), so a root drive with a new daemon and an
  older service does not report 3, and `BrowserStart` refuses an older
  protocol. Without session saves no idle stop restarts the sandbox, so the
  refusal tells the user to ask an admin (`DaemonHarnessSandbox._older_image`)), and
  one long stream per live view (`open_browser_stream`), which the chat's
  browser websocket route pumps to the owner's browser. The view re-reads the
  session cookie and the user at each lease renewal and closes on a logout,
  a deactivation or a lost permission. A check that cannot complete closes
  the view with 1012, and the reconnect checks again. The routes refuse the
  browser when the settings cannot be read. The same routes write file chooser
  uploads, serve the files that the browser downloaded into the chat's
  `downloads/` (`GET /chat/sessions/{id}/browser/downloads/{name}`), and
  clear browser data.
  With the experimental host flag `--browser-template`, a browser-first
  placement prefers the blank Chrome companion of the selected template
  when the sandbox has no placement and its browser profile session (keyed
  by the sandbox id) has no save record. A chat session's own save does not
  block it. The guest checks the session again before adoption. On close, the
  browser user copies the profile from `/run` to the session. A restarted
  guest daemon copies an adopted profile it did not save, and keeps
  retrying a failed copy. A failed flush keeps the VM for a later checkpoint,
  but the chat sessions on the VM are still saved.
  Clear browser data stops Chrome with `discard_profile`: the guest deletes
  an adopted profile under `/run` instead of copying it. The discard fails
  while a copy helper from a stopped daemon holds the copy lock. It marks
  the adoption record first, so a restarted daemon finishes an interrupted
  discard instead of saving what is left.
  Session saves in this
  runtime hold each session's top-level files and directories, the chat's
  browser `downloads/` included. They leave out dependencies, caches, the
  file copies in `attachments/` and browser uploads (tar + zstd). The
  browser profile, with its sign-in cookies, is a session save too: the
  session named by the sandbox ID. The node agent moves the archive to and from object storage
  with presigned URLs from the API server.

Neighbours:
- [[sandbox-egress-proxy]]: the egress proxy, its CA and action policies.
- [[code-execution]]: the chat sandbox tools that call `HarnessSandbox`.

---

## Architecture

`deployment/craft-runtime/` owns both image targets, the firewall script,
browser installer and presentation templates. The runtime target is
an input to `deployment/craft-fc/rootfs/build-rootfs.sh`. It includes execution tools and
assets, without OpenCode or the Python sidecar. The existing converter
adds init, the static Go daemon and relay, overlays, and the rootfs manifest.
Its `container` target (`craft-runtime:<tag>-container`) adds the guest
daemon, `firewall-init` and iptables for one sandbox per container where there
is no KVM. There the daemon runs as uid 1000 in `--container` mode, on TCP with
TLS and a key from `--key-file` (no node agent, no `SetKey` race); Init skips
the clock and entropy. The container backend uses it.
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
with free page reporting.

Rootfs delivery (Firecracker only): `.github/workflows/sandbox-rootfs.yml` converts a
`craft-runtime` tag with no egress CA and publishes
`onyxdotapp/craft-fc-artifacts:rootfs-<version>`. The build source must be
`craft-runtime:<tag>@<digest>`: the template name comes from that tag, and a
digest alone gives `img-<hash>`, which no `SANDBOX_FC_TEMPLATE` selects. The publish boot check
(`TestRootfsDeliveryKVM`, `KVM_RD_TEMPLATE_TAG`) fails on that. The host agent DaemonSet copies
it into `<dataDir>/rootfs` with an init container (`craft.hostAgent.rootfs`).
The chart takes `<version>` from `craft.hostAgent.rootfs.version` (default: the
pinned `global.version`, else, with `global.version` empty (the default) or latest, the chart `appVersion` from v6.0.0 on; `.github/workflows/helm-chart-releases.yml` stamps the newest stable
Onyx tag there with `.github/scripts/chart-app-version.sh`, or the tag itself for a chart published from a release tag) and sets `SANDBOX_FC_TEMPLATE` to it, so the drive
and the template tag move together (`onyx.craftFcRootfsVersion`). An explicit
`craft.hostAgent.rootfs.image.tag` needs an explicit `configMap.SANDBOX_FC_TEMPLATE`
(without it, `firecracker` fails the render and `auto` renders no Firecracker parts); the operator keeps those two aligned. Without
`existingSecret` values, the chart makes the agent mTLS CA and certificates and
keeps them on upgrade with `lookup` (`deployment/helm/charts/onyx/templates/craft-fc-host-agent.yaml`).
The agent reads the sandbox-proxy CA ConfigMap at each Create and sends it with
`SetKey`; the guest daemon installs it at `Init`. So one drive and one template
key serve every deployment CA.

KVM node count (Firecracker only): the host agent's scale-down guard keeps a
node with VMs, and `craft.hostAgent.nodeDemand` (default off,
`deployment/helm/charts/onyx/templates/craft-fc-node-demand.yaml`) adds
nodes. It runs pause pods on the KVM nodes, one per node, at priority -1. The
heavy worker's beat task (`scale_sandbox_fc_node_demand`, every 30 s,
cluster-wide) sets their replicas to
`backend/onyx/microvm/node_demand.py:compute_node_demand`: VM slots in use
plus headroom over `max_vms`, on the live nodes that accept new VMs
(`availability.list_node_statuses`), clamped to min and max, never below the
nodes with VMs (a node with no info counts), plus one per pause pod on a
node that takes no new VM (stale, or draining with VMs; the task lists the
pause pods). While a registered node's
reports stopped, the replicas only go up. A cache or Kubernetes API error
skips the pass.

Operator guides: `backend/onyx/server/features/sandbox/README.md` (layout,
IPv6, image notes), `backend/onyx/server/features/sandbox/docker/README.md`
(Docker backend), `deployment/helm/dev/README.md` (local kind cluster), and
`microvm/RUNBOOKS.md` (Firecracker host agent alerts and node procedures).

**Network lockdown.** `deployment/craft-runtime/firewall-init.sh` sets IPv4 and IPv6
OUTPUT policy to DROP and allows only loopback, established connections, TCP
to the proxy, and the ICMPv6 types that IPv6 neighbour discovery needs. The
craft-runtime `container` target installs it as `firewall-init`, and the
Docker runtime runs it as the container entrypoint. Network policies in
`deployment/helm/charts/onyx/templates/` are a second layer where the CNI
enforces them. A change to these settings reaches new containers only;
running ones keep their lockdown.

**Skill size caps.** `backend/onyx/skills/limits.py` sets the 900 MiB runtime
limit. `backend/onyx/skills/skill_files.py` uses the same 25 MiB per-file limit
as `backend/onyx/skills/bundle.py`.

**Firecracker runtime (in progress, `SANDBOX_RUNTIME=firecracker` or `auto` only).**
`backend/onyx/microvm/` is the api_server side of the micro-VM runtime:
- `backend/onyx/microvm/agent_client.py`: a typed mTLS client for the host
  agent, with session saves (capture, upload, discard, restore) and the
  managed drive (put, swap). Chat does not use the managed drive for skills:
  `FirecrackerHarnessSandbox.install_skill` sends one skill's files as a plain
  tar to the daemon's `InstallSkill` (rules in the guest-daemon README,
  "Skills"). The backend keeps no record of what a VM has.
  `HarnessSandbox.run_hook_command` runs a plugin hook's command for
  `skills/hook_runtime.py`: `daemon.run` with the hook's env and timeout, the
  event JSON written to stdin and then closed, stdout and stderr kept apart
  and cut at a byte limit. Like `render_preview` it writes no exec record and
  sets no chat on the egress proxy user. Stubs in `backend/onyx/microvm/generated/`; the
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
- `backend/onyx/server/features/sandbox/harness_base.py:HarnessSandbox`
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
  `server/features/sandbox/harness_base.py:onyx_vm_path`), which the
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
  with no pod runtime). A user's chat sessions share one VM, in separate
  session directories. Harness calls do not read the row's
  `provisioning_attempt_number`: the harness's own attempt record
  (`harness_state.last_attempt`) fences VMs.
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
  `backend/onyx/configs/sandbox_configs.py:CONTAINER_HARNESS_ENABLED`) deletes containers without a
  record after the resource grace time and sends
  `STOP_IDLE_HARNESS_CONTAINER`, which saves every session and deletes the
  container. `.../sandbox/harness_factory.py:get_container_harness_sandbox`
  builds it. On Kubernetes the pods start from
  `deployment/helm/charts/onyx/templates/harness-sandbox-podtemplate.yaml`
  (`harnessSandbox` values; daemon port ingress in
  `deployment/helm/charts/onyx/templates/network-policy-harness-sandbox-daemon.yaml`);
  on Compose the `deployment/docker_compose/docker-compose.sandbox.yml` overlay (`onyx-cli deploy install
  --include-sandbox`) turns it on. When the backend runs under Compose,
  harness containers carry the `com.docker.compose.project` label but not the
  labels that Compose sets on the containers it creates, so
  `docker compose up --remove-orphans` leaves them.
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
  `<tag>-<key hash[:12]>` (the blank Chrome companion is
  `browser.<hash[:12]>`) and the hash differs per node, so
  `backend/onyx/microvm/models.py:NodeInfo.template` takes an exact version or that node's newest
  compatible template of the tag.
- Per-tenant sandbox mode for ops (`.../sandbox/tenant_mode.py`): PostHog
  multivariate flag `onyx-chat-sandbox-tenant-mode` read through
  `feature_variant_for_tenant`, cached 60 s per process. Every new VM or
  container passes `check_new_sandbox_start`: the container start
  admission, and `backend/onyx/microvm/placement.py:place_sandbox_vm` before
  any new VM, also one that replaces a stopped VM. It raises
  `SandboxTurnedOffError`. Variant `off`: no new VM or container, and
  `availability.sandbox_tools_available` and `browser_tools_available` say
  no for the tenant. Variant `container`: no new Firecracker VM, and
  `SelectingHarnessSandbox.backend_for` starts new sandboxes on the
  container backend (a Firecracker choice mark from before the switch
  stays until it expires); without a
  container backend the tools are off. Running sandboxes are not stopped,
  and resumed parked runs keep their tools. No variant, no PostHog or a
  failed read: on.
- Fair-use limits (`.../sandbox/fair_use.py`, on by default only with
  `MULTI_TENANT`, `SANDBOX_FAIR_USE_LIMITS_ENABLED`; settings in
  `backend/onyx/configs/sandbox_configs.py`): each backend checks a new
  start with `sandbox_start_admission` (Firecracker `_place` skips it when
  the placement is on a live node; container `_start` checks before it
  discards or creates). The tier comes from EE `get_tenant_sandbox_plan`,
  which derives it from `ee/onyx/server/usage_limits.py:get_tenant_billing_plan`,
  the same plan as the usage limits (a trial, no subscription or a failed
  read is non-paying). CE has no billing: every tenant is paying with no
  seat count. Defaults: a non-paying tenant gets 5 running sandboxes
  (`SANDBOX_NON_PAYING_MAX_PER_TENANT`); a paying tenant 1 per seat
  (`SANDBOX_PAID_MAX_PER_SEAT`), at most 50 (`SANDBOX_PAID_MAX_PER_TENANT`).
  The cluster share of all non-paying tenants
  (`SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT`) is off at 0, the default: no
  check reads capacity then, and capacity refusals come from the host
  agent. When on, the capacity is `max_vms` of the nodes that
  `availability.nodes_accepting_new_sandboxes` returns plus
  `SANDBOX_FAIR_USE_CONTAINER_CAPACITY`; a node with no cap or an unset
  container capacity makes it unknown, which does not enforce the share. It
  takes no cluster lock, so concurrent starts can overshoot it a little; it
  drops another tenant's stopped member only under that tenant's lock.
  A refused start raises `SandboxBusyError`, a `HarnessSandboxError` whose
  message names the plan limit; nothing running is stopped. Under the tenant
  lock, a check drops the tenant's members (tenant set; non-paying set in
  the shared cache) that have no start mark (a failed start whose VM or
  container may still run keeps it until its TTL), no container record that
  the container sweep saw lately or that has recent activity (a record
  outlives a deleted pod), and no placement on a live node, so stop paths
  need no hook. Cache errors propagate; a lock wait that runs out lets the
  start run unchecked. The idle stop of a non-paying sandbox uses the
  shorter of `SANDBOX_NON_PAYING_IDLE_TIMEOUT_SECONDS` (default 600) and the
  backend timeout (`is_idle_for_tenant`, in the Firecracker evictor and the
  container idle stop); it reads the tier from the non-paying set, never
  billing. Metrics: `onyx_sandbox_fair_use_*`.
- Run time metering (`.../sandbox/usage_metering.py`): each Firecracker node
  report (`backend/onyx/server/features/microvm/api.py:_verify_and_reconcile`)
  and each container sweep adds wall-clock time to the tenant's
  `UsageType.SANDBOX_SECONDS` counter. The report counts its STARTING and
  RUNNING VMs up to when it arrived, before reconciliation. The sweep counts
  RUNNING containers with a record, from when the container process started
  (a pod that waits for scheduling or its image is not counted). A
  per-instance mark in the shared cache (24 h TTL, renewed each pass), set by
  compare-and-set, lets one pass claim each interval since the last pass, so
  replicas never count it twice. With no mark (the first pass, or an expired
  or lost mark), a pass counts from the instance start, at most 15 min. Time
  after the last pass of a stopped instance is not counted. A failed counter
  write is logged and its claimed seconds are lost; the next pass does not
  retry them. No limit reads the counter yet. Metric:
  `onyx_sandbox_run_seconds_total` (by backend).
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
  commit): a user's chat delete, hard or soft
  (`backend/onyx/server/query_and_chat/chat_backend.py:delete_chat_session_by_id`;
  `delete_all_chat_sessions` purges in a background thread) does the same for
  the chat session: no one can restore a soft-deleted chat. A chat purge
  also deletes the chat's tool results directory, by the purge rule at
  `backend/onyx/server/features/sandbox/harness_base.py:TOOL_RESULTS_ROOT`
  ([[code-execution]]). The API routes
  purge, not `db/chat.py`: a VM purge needs the host agent client
  certificates, which the light worker that runs chat retention lacks. A
  session the harness has no record of (save, instance mark or exec record)
  costs only cache reads and, while the VM runs, that one delete. A user delete (`delete_user_from_db`
  in a background thread, `UserManager.delete`) and the last-admin tenant
  delete stop the VM and delete every save and record of the
  sandbox. A user delete also removes the blobs that Craft stored under the
  sandbox's file store prefix
  (`server/features/sandbox/snapshot_manager.py:sandbox_blob_prefix`). At the end of each chat retention chain
  (`backend/ee/onyx/background/celery/tasks/ttl_management/tasks.py`),
  `purge_expired_harness_sessions_task` runs on the `sandbox` queue (the
  heavy worker has the host agent client certificates). It purges up to
  100 saved sessions whose chat session is gone.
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

1. `image-ships-with-api-server` **The API server and the harness image ship
   together; running sandboxes keep their image.** The craft-runtime tag
   follows the application tag (`SANDBOX_HARNESS_IMAGE`,
   `SANDBOX_FC_TEMPLATE`). The API server calls the guest daemon with no
   version negotiation, and a running VM or container keeps its image until
   it is replaced. Change both sides of a `microvm/proto` contract in one
   release, and make new requests safe against an old daemon. Stored session
   saves cross deploys too: a restore reads an archive that older code wrote.
2. `internet-egress-intentional` **General internet egress is intentional.**
   The lockdown forces traffic to the proxy, and the proxy forwards public
   hosts with no policy check. Only requests to a connected app or MCP server
   are policy-gated ([[sandbox-egress-proxy]]). Do not treat "the sandbox
   reached `example.com`" as a bypass. Do not add an allowlist without a
   product decision: package installs depend on it.
3. `pod-fields-in-helm` **Put pod fields in Helm, not Python.** Harness pods
   start from the `SANDBOX_HARNESS_POD_TEMPLATE` PodTemplate;
   `backend/onyx/server/features/sandbox/container/pod_runtime.py:overlay_harness_pod`
   adds only per-pod values and the daemon contract. A field set in Python outside the overlay drifts
   from the chart.
   `server/features/sandbox/kubernetes/pods.py:require_container` raises
   a version-skew error when the template lacks an expected container.
4. `pods-watch-rbac` **`pods:watch` is required.**
   `server/features/sandbox/kubernetes/pods.py:SandboxPodOps._wait_for_pod_ready` uses
   `kubernetes.watch.Watch()`. Python never names the verb, so a search for
   RBAC needs misses it. Without it, a start fails whenever the pod is not
   ready at the first read, with no polling fallback. Only a real cluster test
   shows this.

---

## Decisions

- **Browser security updates do not wait for Debian.**
  `deployment/craft-runtime/install-browser.sh` pins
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
  The release workflow scans both final images by digest. The `audit-gate` job requires
  every selected audit to pass before any release tag is applied. The container
  audit checks the shared Chrome and npm inventories and supplies the sandbox SARIF report.
  `deployment/craft-runtime/npm-inventory.sh` records installed global and browser service dependencies.
  OSV must return every installed npm version in the inventory.
  CVE Alerts and local ODS scan the runtime, container and converted guest filesystem.
  `.github/workflows/cve-tracking.yml` observes releases independently of pin PRs.
  `.github/workflows/update-browsers.yml` uses the shared task-PR workflow
  to update main and the four newest release lines every four hours. Older
  branches use one of two earlier sandbox image directories
  for the installer. Keep those paths while those lines receive updates.

- **One sandbox per user, not per session.** A user's chat sessions share one
  VM or container, in separate session directories.

---

## Known issues

- Docker mode mounts the host Docker socket in the API server and background
  worker. Only enable it on hosts you control (see the sandbox `README.md`).

---

## Dependencies

- [[sandbox-egress-proxy]]: the proxy all sandbox traffic goes through; its CA
  is installed by `deployment/craft-runtime/firewall-init.sh`.
- [[file-store-and-user-files]]: snapshot archives under
  `FileOrigin.SANDBOX_SNAPSHOT`.
- [[background-jobs]]: the harness session purge task on the `sandbox` queue.
- [[multi-tenancy]]: tenant labels on resources and tenant keys in paths and
  locks.
- [[skills]]: the skill files that `load_skill` installs into a chat VM.
- [[auth-and-identity]]: migration `d50e6cd658ac` deleted the Craft PATs.

---

## Recipes

- `pod-setting` **A harness pod setting.** Change
  `deployment/helm/charts/onyx/templates/harness-sandbox-podtemplate.yaml`.
  Add to `overlay_harness_pod` only a value that differs per pod
  ([[#pod-fields-in-helm]]). A new Kubernetes API call needs its verb in the
  chart's sandbox RBAC ([[#pods-watch-rbac]]).
- `investigate-craft-fails-to-start` **Investigate a container sandbox that fails to start.** Read the
  start error in the log of the process that ran the sandbox tool call
  (`ContainerHarnessSandbox`). On Kubernetes, run
  `kubectl get pods,events -n onyx-sandboxes` and read the `harness-*` pod
  logs. A start error with a 403 `ApiException` from the pod watch means
  `pods:watch` is missing ([[#pods-watch-rbac]]). On Compose, run
  `docker logs harness-<sandbox-id>-<attempt>`.

---

## Verification

- `.github/workflows/pr-sandbox-tests.yml` selects Compose, root drive, host agent,
  container backend and KVM smoke tests on each ready PR. The `sandbox-required`
  check waits for the selected suites. The merge queue selects and runs the fast suites again
  against the queued changes.
  Full KVM reports separately on the ready stack tip.
- Host agent: `.github/workflows/pr-sandbox-host-agent-kvm-tests.yml` runs smoke tests
  on microVM changes and the full suite for changes to the KVM harness and its integrations.
  Nightly and version-tag runs use the full suite. Manual runs can select either suite.
- Integrated harness image: `.github/workflows/pr-sandbox-runtime-tests.yml` runs on relevant
  pull requests, pushes to main and manual requests. `deployment/craft-runtime/check-kvm.sh` converts
  the image and runs the daemon, init, restore, and tool smoke tests on x86
  KVM with the pinned guest kernel. Container smoke and rootfs conversion
  alone do not establish VM tool coverage.
- Container image: `deployment/craft-runtime/check-container.sh` runs the
  daemon in the `container` target (as uid 1000, and through `firewall-init`)
  and calls it over TLS (`microvm/internal/guestd/containertest`).
  `CHECK_CONTAINER_RUNTIME` runs it on another OCI runtime, such as `runsc`.
- Container harness backend: `.github/workflows/pr-sandbox-container-backend-tests.yml`
  builds that image and runs `backend/tests/external_dependency_unit/sandbox_container`
  against Docker and kind. Nightly and manual runs also probe gVisor. See
  `deployment/craft-runtime/README.md`.
- Unit: `backend/tests/unit/onyx/server/features/sandbox/`, including firewall and Compose tests.
- Helm callbacks and pod specs: `backend/tests/external_dependency_unit/craft_helm/`.
- No test catches [[#pods-watch-rbac]] against a real cluster.
