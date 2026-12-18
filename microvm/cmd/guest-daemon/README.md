# Guest daemon and egress relay

Two static binaries run inside each Craft micro-VM: the guest daemon (`cmd/guest-daemon`) and the egress
relay (`cmd/egress-relay`). The VM init (`deployment/craft-fc/rootfs/craft-init`) starts and
restarts both, as separate processes. Both live on the read-only root, outside every writable overlay, so
root in the guest cannot replace them.

## Guest daemon

The guest daemon serves the `Sandboxd` gRPC API
(`proto/sandboxd/v1/sandboxd.proto`) on vsock. The api_server reaches it through the node agent: the
agent forwards daemon calls to the VM by sandbox ID (design: `plans/craft-fc-track-daemon.md`).

Code: `cmd/guest-daemon/` (main), `internal/guestd/` (API, Init, auth), `internal/guestd/execs/`
(commands), `internal/guestd/browser/` (the browser), `internal/guestd/sysops/` (clock, entropy, attach, file system grow, cgroup mount),
`internal/guestd/vsock/` (guest vsock listener and dialer).

### Contract with the VM image

| Item | Value |
|---|---|
| Binary | `/craft-fc/bin/guest-daemon` (static, `CGO_ENABLED=0`, read-only root) |
| vsock port | **52** (the node agent's default `--daemon-port` for the gRPC pass-through; `Dial` always refuses it). **3011** relays to the browser service (the node agent's `Dial` allows it). |
| User and env | The daemon runs as root (decision P2), with the env `craft-init` passes from `/craft-fc/etc/guest.env`. Commands run as `--command-user` (default `1000:1000`, the image's `sandbox` user, with its groups from `/etc/group`). Commands get the daemon env, then `HOME`, `USER` and `LOGNAME` of that user (from `/etc/passwd`, else `/home/onyx` and `sandbox`), then the command defaults (`NO_COLOR=1`, `TERM=dumb`, `PAGER=cat`, `GIT_PAGER=cat`, `GH_PAGER=cat`, `LANG` and `LC_ALL` `C.UTF-8`), then the Init env, then their own. A root daemon runs the browser service and Chrome as the `onyx-browser` user (`900:900`), with that user's `HOME`, `USER` and `LOGNAME` and no command env. With `--container`, they run as the daemon user. |
| Supervisor | `craft-init` (PID 1) starts the daemon and restarts it when it exits. The daemon is not PID 1. |
| cgroup v2 | Mounted at `/sys/fs/cgroup` by init. The daemon mounts it if it is missing, and makes `/sys/fs/cgroup/guestd/` (commands) and `/sys/fs/cgroup/guestd-browser/` (the browser). |
| Drives | Init runs `/craft-fc/lib/attach` (scratch on `/mnt/scratch`, overlays, read-only managed drives). It does nothing if init already attached them. |
| Managed mounts | `user-uploads` on `/mnt/user-uploads` (`/dev/vdg`, `/dev/vdh`), `spaces` on `/mnt/spaces` (`/dev/vdi`, `/dev/vdj`). Attach mounts slot A of each (`MANAGED_MOUNTS` in `init.conf`); slot B is never mounted by attach. `MountManaged` changes the drive of one mount. Needs a guest kernel with `MOVE_MOUNT_BENEATH` (6.5+). |
| Sessions | One directory per session: `/home/onyx/workspaces/<session_id>`. The rootfs build makes `/home/onyx` and `/home/onyx/workspaces`, owned by root, so no command that runs as the sandbox user can move a session directory, for example the browser profile. Commands that run as root (`--command-user=`) are trusted: they can open every file. |
| Egress relay | Init sends SIGHUP to the PID in `/run/craft-fc/egress-relay.pid`. |
| Scratch disk | ext4 on `/mnt/scratch`. Init grows it to the device size, and fails if the device is still smaller than `scratch_bytes` after about 1 s. |
| Init state | `/run/craft-fc/guest-daemon-init.json` (mode 0600, tmpfs). A restarted daemon keeps its key, egress CA, env and session list. |
| Egress CA | `SetKey` can carry the deployment egress CA (`egress_ca_pem`). `Init` installs it after attach: `--ca-anchor`, `--ca-bundle` (old egress CA removed, new one added) and `--ca-nssdb` (the browser user's database: `certutil` runs as the database directory's owner, never as root; the daemon refuses a database that root owns; a failure is only logged). |
| Logs | stderr, text. |

Flags (defaults in brackets): `--port` (52), `--attach-cmd` (`/craft-fc/lib/attach`; empty to skip),
`--relay-pidfile` (`/run/craft-fc/egress-relay.pid`; empty to skip), `--cgroup-root`
(`/sys/fs/cgroup/guestd`), `--state-file`, `--grow-fs` (`/mnt/scratch`), `--default-deadline` (30m),
`--max-deadline` (24h), `--output-bytes` (4 MiB per stream), `--output-budget` (256 MiB for all
executions), `--max-running` (64), `--max-tracked` (64 records, running and ended), `--managed-mounts`
(`name=/mount/point:/dev/slotA:/dev/slotB`, comma-separated; the three mounts above; empty turns the
managed calls off), `--ca-anchor`
(`/usr/local/share/ca-certificates/craft-egress-ca.crt`), `--ca-bundle` (`/etc/ssl/certs/ca-certificates.crt`;
empty turns the CA install off), `--ca-nssdb` (`/home/onyx-browser/.pki/nssdb`; empty to skip), `--certutil`
(`/usr/bin/certutil`), `--browser-binary` (`/opt/chrome/chrome`; empty turns the browser calls, the browser service and its
relay off), the file flags (`--sessions-root`, `--onyx-root`, `--skills-root`,
`--read-link-roots`, `--max-file-bytes`, `--max-zip-bytes`, `--capture-dirs`, `--capture-exclude`,
`--capture-max-stored-bytes`, `--capture-max-expanded-bytes`, `--capture-max-entries`,
`--capture-zstd-level`, `--file-owner`; see Files), `--command-user` (`1000:1000`; empty runs commands as
root; a daemon that is not root refuses a command user), `--listen`
(`unix:<path>` instead of vsock, for tests, mode 0600; or `tcp:<host:port>`, see Container mode),
`--tls-cert`, `--tls-key`, `--key-file`, `--container`, `--log-level`. In a VM the API is plaintext with
a bearer key, so it is served only on vsock, through the node agent.

The daemon builds its gRPC server itself (`guestd.Server.NewGRPCServer`), with the key check on every
call except `Health` and `SetKey`. Limits are checked at start: a negative limit, or a default deadline above `--max-deadline`, is an
error.

Build:

```bash
GOOS=linux GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -ldflags "-s -w -X main.version=<v>" -o guest-daemon ./cmd/guest-daemon
GOOS=linux GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -ldflags "-s -w -X main.version=<v>" -o egress-relay ./cmd/egress-relay
```

### Container mode

Without KVM, one container (a pod, or a Docker container) holds one sandbox. The daemon runs in the
`onyxdotapp/craft-runtime:<tag>-container` image (`deployment/craft-runtime/README.md`), with the same
API, client and session archive format as in a VM. So a session saved on a container restores in a VM,
and the reverse.

| Item | Value |
|---|---|
| Start | `sandbox-entrypoint --listen tcp:0.0.0.0:<port> --key-file <f> --tls-cert <f> --tls-key <f>` (the image entrypoint adds `--container`) |
| Listener | `tcp:` only with `--tls-cert`, `--tls-key` (PEM) and `--key-file`, else the daemon does not start. TLS 1.3, server certificate only. The client pins that certificate. `--tls-*` with any other listener is an error |
| Key | `--key-file` sets the key at start (white space around it is dropped). `SetKey` with another key fails with `KEY_ALREADY_SET`, so no caller on the network can set a key first. A `--state-file` that holds another key is an error |
| User | The daemon and commands run as UID 1000 (`--command-user ""`, `--file-owner ""`). A user command can read the key and stop the daemon. The daemon is not a boundary in the sandbox: the container and the network policy of the daemon port are |
| Supervisor | The container runtime (`restartPolicy`). `tini` is PID 1 and reaps the children that commands leave; the daemon waits only for its own. A daemon restart is a container restart: the records go, and calls on old executions get `EXECUTION_NOT_FOUND` |
| Init | Skips the clock and entropy (the container shares the host's), so it needs no `CAP_SYS_TIME`. It still checks `host_time` and `entropy`, so one client serves VMs and containers. `clock_step` is 0 and `entropy_credited` false |
| Egress | `firewall-init` installs the proxy CA and the iptables lockdown first: a Kubernetes init container, or the Docker entrypoint, which then drops to UID 1000 with `setpriv` |
| Files | Sessions in `/home/onyx/workspaces`, skills in `/var/lib/onyx/skills`; the image makes both, owned by UID 1000. Put the key and TLS files in `/run/craft-fc/daemon/` (read-only): file calls with no session refuse `/run/craft-fc` |

`--container` changes these defaults (a flag on the command line still wins): `--attach-cmd`,
`--relay-pidfile`, `--grow-fs`, `--managed-mounts`, `--ca-bundle` (the CA install), `--cgroup-root`,
`--state-file`, `--command-user` and `--file-owner` are empty, `--page-reporting-order` is -1 and
`--reclaim-idle` is 0. Chrome runs with `--no-sandbox`.

Gaps against a VM:

- With no writable cgroup v2 (an unprivileged runc container), the daemon uses process groups: a
  command that calls `setsid` escapes Cancel and deadlines. The container limits and the idle stop
  contain it. Under gVisor a writable cgroupfs can exist: set `--cgroup-root` there.
- The daemon does not install the proxy CA (`--ca-bundle` is empty). `firewall-init` adds it to the
  system bundle, and the image entrypoint adds `SANDBOX_PROXY_CA_BUNDLE_SRC` (default
  `/sandbox-ca/ca.crt`) to Chrome's NSS database when that file is readable.

Check: `deployment/craft-runtime/check-container.sh <image>` (Go tests in `internal/guestd/containertest`, build tag `container`).

### Bring-up sequence (api_server)

1. Node agent `Create` with a new per-VM key in `sandboxd_key` (restore from the template, booted with
   `craft.scratch=defer`). Before Create returns, the agent installs the key with the daemon's `SetKey`
   over vsock. So no other caller can set a key first.
2. Node agent `CloseConnections(sandbox_id, attempt, generation)`. **Do this before Init.** A restore
   keeps the guest's pooled egress connections, which then hang (T5 in `results/prebuild.md`). After a
   cold boot there is nothing to close; the call is harmless.
3. Daemon `Init`, with the key: host time (add half the measured round trip), 32+ bytes of host entropy
   (`os.urandom`), env, session IDs, generation, sandbox ID and `scratch_bytes`. In the guest, Init sets
   the clock, adds the entropy and reseeds the CRNG, runs attach, grows the scratch file system and sends
   SIGHUP to the egress relay (the guest side of the reset in step 2).
4. Every call except `Health` sends the key in the `x-sandboxd-key` metadata.

The template must not call `SetKey` or Init: it would bake a key into the snapshot. The first key stays:
`SetKey` with the same key succeeds again (a Create retry), with another key it fails with
`KEY_ALREADY_SET`. The node agent pass-through refuses `SetKey`. The key must be printable ASCII with no
spaces (for example the hex of 32 random bytes), because calls send it as metadata. Through the node
agent, every call also carries `x-sandbox-id`.

### API

| Call | What it does |
|---|---|
| `Health` | Answers before Init, with no key. Initialized and key-set flags, version, guest time, generation, running count, and `browser_service_protocol`: the protocol of the image's browser service (`ServiceProtocol`; 0 with no browser or no relay, and from a daemon older than the field). `BrowserStart` then reports the protocol that the running service gives. The API server checks it before it restores the browser profile or starts the browser, and restores the profile on that same VM instance, so an older image does not get the saved sign-ins from that API server (one exception: see the service protocol under Browser). |
| `SetKey` | Node agent only (the pass-through refuses it). Installs the per-VM key once, and keeps the egress CA (`egress_ca_pem`) for `Init`; a repeat call with the same key can replace the CA. Before it, every call but `Health` fails with `KEY_NOT_SET`. |
| `Init` | Needs the key. Sets `CLOCK_REALTIME`, adds the entropy with `RNDADDENTROPY` (credited) and `RNDRESEEDCRNG`, runs attach, grows `--grow-fs` mounts (`EXT4_IOC_RESIZE_FS`) after a device size check, installs the `SetKey` egress CA, resets the egress relay, stores env and sessions. Other calls fail with `NOT_INITIALIZED` until it succeeds. |
| `Run` | Starts a command and streams `started`, output chunks (with byte offsets) and the result. |
| `Start` | Starts a command and returns its execution ID at once. |
| `Stream` | Output of an execution from given offsets, then the result. Works after a dropped client. |
| `Interact` | Writes to (or closes) the stdin of a command started with `stdin: true`. |
| `Cancel` | With no signal (or `SIGKILL`): kills the command's cgroup and returns the result (`CANCELED`, or `EXITED` if the command exited first). With `SIGINT` or `SIGTERM`: sends the signal to the process group of the main process and returns at once (`signaled`); the command can handle it. If it dies of that signal, its result is `CANCELED`. Not an error. |
| `Inspect`, `List` | Execution records (state, PID, times, byte counts, result), `List` filtered by labels. |
| `ReadFile`, `WriteFile`, `ListFiles`, `DeleteFile`, `ZipFiles` | Session files, or any VM path with no session ID (see Files). |
| `UploadFile` | A free name in a session directory (`attachments/` by default). Always needs a session ID. |
| `StatFiles` | Up to 1,000 session paths (1 MiB of path bytes) in one call, through `os.Root`: each path's own entry (exists, type, mode, link target) and its target through the links inside the session (type, mode, device and inode), or why there is none (missing, escapes the session, loop, other). `os.Root` follows at most 8 links per path. Reads no content. Always needs a session ID. |
| `CaptureSession`, `RestoreSession` | Session saves as tar + zstd (see Session saves). |
| `InstallSkill` | Puts one skill in `--skills-root` (default `/var/lib/onyx/skills`), as root. See Skills. |
| `BrowserStart`, `BrowserStop` | The browser service of the VM and the one headless Chrome that it launches (see Browser). `BrowserStart(profile_session_id, chat_session_id)` returns when the service accepts connections, with `service_protocol`: the protocol that the running service gives to a `{"op":"protocol"}` hello (3 in this release). A service without that hello gives 0, so a root drive with this daemon and an older service never reports 3. It is 0 when there is no relay, as with `--listen`. `BrowserStop` stops the service, which closes Chrome cleanly, and returns `stopped`. |
| `BrowserStageUpload` | Copies chat files for a browser upload into a folder that only the browser user can open, and returns the paths of the copies (see Browser). |
| `ManagedStatus(mount)` | The slot on the mount point (by the mount's device number) and, per slot, the device, size, ext4 UUID (read with `O_DIRECT`) and whether it is in use (an exclusive open fails with `EBUSY` while a mount holds it, also a detached one with open files). The node agent calls it. |
| `MountManaged(mount, slot, size_bytes, fs_uuid)` | Makes the slot the drive on the mount point, in this order: refuse a slot in use (`MANAGED_SLOT_BUSY`); wait up to 5 s for the device size (Firecracker's config change after `PATCH /drives`); `BLKFLSBUF`; check the ext4 UUID (`MANAGED_DEVICE_MISMATCH`); `fsopen`/`fsmount` (`ro`, `noload`; `nodev`, `nosuid`, `noexec`, private) and `move_mount(MOVE_MOUNT_BENEATH)` beneath the current mount; `umount2(MNT_DETACH)` of the old top mount. Open files on the old drive keep working. The same slot with the same UUID is a no-op (`changed` false). A slot in use that is mounted beneath the top mount with the requested UUID is a swap that stopped before its detach: the call detaches the old top mount and finishes it. The node agent calls it during `SwapManaged`. |

Why the mount goes beneath: a mount covered by another mount cannot be reached by path, and a lazy
unmount of it (also through `/proc/self/fd/<n>`) removes the top mount instead (tested on #17241).
`MOVE_MOUNT_BENEATH` puts the new drive under the old one; the old top mount then detaches by path, and
the new drive shows at once.

Commands:

- Each command runs as `--command-user` (not root) in its own cgroup `/sys/fs/cgroup/guestd/<execution_id>` (started there with
  `clone3(CLONE_INTO_CGROUP)`), in a new session.
- With a `session_id`, the working directory defaults to the session directory (made if missing), and a
  relative `cwd` is below it. Commands are not confined: any absolute `cwd` and any path in the VM work.
- The deadline is 30 min unless the call sets one (at most `--max-deadline`). At the deadline, or on
  Cancel, the daemon writes `cgroup.kill`: every process dies, also ones that called `setsid`.
- When the main process exits, the daemon kills what is left in its cgroup. A background server must run
  as its own execution, with a long deadline.
- Every execution ends with one `ExecResult`: the completion marker. `completion` is `EXITED` (with
  `exit_code`), `SIGNALED`, `CANCELED` or `DEADLINE_EXCEEDED`.
- Records and the last `--output-bytes` of each stream stay in memory after the client goes away: ended
  records for 1 h. A timer removes expired records, also when no new command starts. The daemon keeps at
  most `--max-tracked` (64) records: a new command drops the least recently used ended record (`Get`,
  `Stream`, `Interact`, `Inspect` and `Cancel` count as a use). If all of them run, `Run` and `Start` fail
  with `EXECUTION_CAP_REACHED`.
- All kept output is capped by `--output-budget`. Over it, the daemon drops the output of ended records
  (oldest first) down to 3/4 of the budget, then keeps only the latest bytes of running ones. The
  records and results stay; a `Stream` gets an `OutputGap`.
- A relative `PATH` entry (for example `node_modules/.bin`) is relative to the command's working
  directory.
- A command can make child cgroups in its cgroup. The daemon removes them, deepest first, when the
  command ends. A `Stream` from an offset that is gone gets an `OutputGap` first.
- A daemon restart loses the records. At start-up the daemon kills every command left in its cgroups
  and removes the cgroups. If that fails, the daemon does not start (init starts it again).
- Execution IDs come from `crypto/rand`: userspace PRNG state is the same in every clone of a snapshot.

Browser (`internal/guestd/browser`):

- The daemon owns one browser service per VM: `/usr/local/bin/node /opt/onyx/browser-service/main.ts`
  (Node runs the `.ts` entry). The service launches the one headless Chrome (`--browser-binary`) with
  Playwright `launchPersistentContext` and drives it over a pipe (`--remote-debugging-pipe`). Chrome
  opens no DevTools port, so no local process can attach to it over TCP. Commands end, but the browser
  stays up.
- The service and Chrome run as the `onyx-browser` user (`900:900`, home `/home/onyx-browser`, mode
  0700, from the root drive), not as the command user, so no command that runs as the sandbox user can
  drive Chrome or read the profile. Commands that run as root (`--command-user=`) are trusted: the
  browser user does not keep the profile from them. They run in their own cgroup
  `/sys/fs/cgroup/guestd-browser/chrome-<n>` (one per launch), outside the command cgroups. The
  browser is not an execution: `List` does not show it and `running_executions` does not count it.
- Its env is the command env with no command env of its own, then the `HOME`, `USER` and `LOGNAME` of
  the browser user, then `ONYX_BROWSER_BINARY`, `ONYX_BROWSER_PROFILE`, `ONYX_BROWSER_ARGS` (a JSON
  list of Chrome arguments), `ONYX_BROWSER_SOCKET=/run/onyx-browser/service.sock` and
  `ONYX_SESSIONS_ROOT=<--sessions-root>`. Chrome ignores `HTTP(S)_PROXY`, so the daemon puts
  `--proxy-server` from `HTTPS_PROXY` (else `HTTP_PROXY`) in the arguments.
- Chrome runs with its sandbox: the guest kernel has user namespaces. With `--container` the daemon
  adds `--no-sandbox`, because a container has no user namespaces.
- The profile is `<sessions root>/<profile_session_id>/chrome`. The daemon checks the ID
  (`INVALID_ARGUMENT` for a bad or empty ID). The profile session directory is private to the browser
  user from the time it appears: the daemon makes a missing one with mode 0700 and then gives it to
  that user. A `RestoreSession` of the profile session does the same before it extracts, and gives the
  browser user all that it makes. The profile session is the one with `browser_profile` in the header
  or the one named by the `sandbox_id` of `Init` (the API server names the profile by the sandbox ID), so
  a node agent that drops the flag does not make the profile a command file. A profile session directory that other users could open (an older
  daemon made it) can hold a file that a command keeps open, and an owner change does not close that
  handle. A write through such a handle after the copy would be lost with the old files. So the daemon
  first reads `/proc/*/fd`, `/proc/*/fdinfo` and `/proc/*/maps`: if a process can write a file of the
  tree (a handle open for writing or a shared writable mapping), the launch fails and the tree stays as
  it was. Stop that process and start the browser again. Then the daemon gives that tree to root and
  takes the group and other bits off it (parents first), so no command can make, remove or rename a file
  in it, or open a file of it again. Then it copies its directories and its regular files with one link
  into a new private directory. If a copied file changed meanwhile, it copies again, at most 3 times,
  else the launch fails. Just before the swap it reads `/proc` again and fails the same way. The
  copy and the old tree change names in one step (`renameat2` with `RENAME_EXCHANGE`), and the daemon
  deletes the old files. A daemon that stops at any time leaves the old tree or the copy at the session
  name, and the next launch removes the other (`.craft-adopt-<id>-<16 hex digits>` in the sessions root;
  only the names of the session that launches). Before each launch, the daemon
  (root) gives that session directory and everything in it to the browser user, closes it to other
  users (directories 0700, files without group and other bits) and removes links, other special files
  and files with a second link. It never follows a link. So no command of the sandbox user can open a
  profile file (a root command can). `BrowserStart` checks that a new profile session is missing or a
  directory before it stops the browser of another profile, so a bad profile keeps that browser; it
  changes the owners and modes only after the stop. A call that ends during this preparation launches
  nothing. The profile stays after `BrowserStop` and after a daemon
  restart. A session save of that session keeps the profile only when its capture roots include
  `chrome`. The default roots (`attachments`) do not. Call `BrowserStop` before the save, so Chrome
  writes its cookies.
- `BrowserStart` keeps the service when it runs with the same profile dir and its socket accepts a
  connection. Else it stops the service and starts a new one, which launches a new Chrome. It first
  logs the PID and the end of the stderr of a service that exited. It waits up to 20 s for the socket.
  If the service exits first or does not accept in time, the call fails with `BROWSER_START_FAILED`,
  with the end of its stderr. Two calls at the same time start one service.
- `BrowserStop` sends SIGTERM to the service. The service closes Chrome, which writes its cookies to the
  profile, and exits. After 10 s the daemon kills the cgroup. A kill loses the cookies that Chrome has
  not written yet.
- The daemon makes `/run/onyx-browser` (mode 0700, owned by the browser user) and removes a stale socket
  before the start. Command users other than root cannot open the directory.
- The daemon accepts vsock connections on its API port and on 3011 only from the host (CID 2). A
  guest process that dials a guest port through vsock loopback gets a closed connection, so no
  command reaches the daemon API or the browser service through vsock.
- The daemon listens on vsock 3011 and relays each connection to the socket, with
  the egress relay code (`internal/egressrelay`) and no idle timeout: a viewer can get no bytes for
  minutes. If no service runs, the connection closes. There is no relay with `--listen`.
- The daemon uses the socket only when its listener runs as the browser user (`SO_PEERCRED`).
- `BrowserStart(chat_session_id)` also makes that chat's session directory, as for the file calls, and
  in it `downloads/`, with the browser user's group and mode 0775. The browser user cannot write in the
  chat directory, so it saves downloads only there. The chat directory keeps its mode: if its owner
  closed it to other users, the browser cannot open `downloads/`, and the call fails with
  `INVALID_ARGUMENT`. The chat's commands can put links in `downloads/`, so
  the service opens each download file once and writes it only through that handle. A
  `chat_session_id` equal to the profile session fails with `INVALID_ARGUMENT`.
- The service never writes other files in a chat directory. A snapshot returns its screenshot as data,
  and the API server writes it with `WriteFile`.
- The service never reads a chat file. For an upload, the API server calls
  `BrowserStageUpload(chat_session_id, paths)`. The daemon (root) opens each path in the chat session
  directory as for the file calls (a path or a link that leaves it fails with `INVALID_ARGUMENT`). It
  opens each file as the command user (on a thread with that user's file system ID and groups), so a
  file that the agent's commands cannot read fails with `INVALID_ARGUMENT`. It checks that the files
  are regular and hold at most 50 MiB in all (`LIMIT_EXCEEDED`) before it copies them (a file that
  becomes shorter during the copy fails it) to
  `/run/onyx-browser/uploads/<chat_session_id>/<random>/<n>/<name>` (directories 0700, files 0600,
  owned by the browser user). It refuses a session that is private to the browser user (the profile).
  The service (`ONYX_BROWSER_UPLOADS`) reads only copies in the folder of the chat that asks, gives
  Chrome the bytes and deletes the copies when the page takes them. It keeps the copies of an answer
  that it refuses (the picker closed or control changed), so the viewer can send the same paths again.
  The daemon looks each minute and deletes a copy that waits more than 10 minutes. The service opens
  all files of an answer before it reads one, so a deletion during the reads takes no file from it.
  The copies that wait share the runtime tmpfs: a new stage may hold only what the waiting stages
  leave of 200 MiB (`UploadsMaxBytes`) and of 1024 files and folders (`UploadsMaxEntries`; empty
  files use no bytes), and with no room the call fails with `LIMIT_EXCEEDED`. One call stages at
  most 20 files (`UploadMaxFiles`, `LIMIT_EXCEEDED`).
- The protocol of the image's service (`ServiceProtocol`) is 3. The API server refuses a VM whose
  daemon reports another one (`Health` and `BrowserStart`) with "an older image; it updates after the
  sandbox restarts". A rollout does not replace running VMs, and the idle stop stops only idle VMs
  with session saves on. So when the protocol changes, stop or drain the VMs of the older image
  before browser calls go to the new API server, or users get no browser until their sandbox
  restarts. The API server checks `Health` once per VM instance: a browser-started marker that an
  older API server wrote for a running VM skips the check, and that VM keeps the profile that it
  already has until `BrowserStart` refuses its protocol. Draining the older VMs also removes these.
- All chats in the VM belong to one user and share one profile. The service keeps the tabs of each chat
  apart.
- The wire format (length-prefixed JSON and JPEG frames) is the service's: see
  `deployment/craft-runtime/browser-service/`.
- A VM stop kills the VM, so Chrome gets no clean close and loses the cookies it has not written yet.
  A caller that must keep the profile (for example a profile save) calls `BrowserStop` first.
- A daemon that stops on SIGTERM stops the browser first. Daemon start-up kills every process left in
  `guestd-browser`. The next `BrowserStart` starts the browser again.
- In container mode the daemon is not root: the browser runs as the daemon user, with `--no-sandbox`.

Files (`internal/guestd/files`):

- With no `session_id`, `ReadFile`, `WriteFile`, `ListFiles`, `DeleteFile` and `ZipFiles` take an
  absolute path anywhere in the VM and follow symlinks (`DeleteFile` removes a link, not its target).
  Paths (and link targets) under `/proc`, `/sys`, `/dev` and `/run/craft-fc` (the daemon's key and state)
  fail with `INVALID_ARGUMENT`; `ListFiles` and `ZipFiles` leave them out, and a recursive `DeleteFile` of a
  directory that holds one fails. `UploadFile` and the
  session saves always need a session.
- A path with no `session_id` in `/tmp/onyx` (`--onyx-root`, the files that Onyx writes outside every
  session) is confined like a session path: the daemon opens that directory as an `os.Root`, so a link
  that a command made never takes a call out of it (`INVALID_ARGUMENT`). A write replaces a link in
  the last part instead of following it. A write with `make_parents` makes a missing onyx root. An
  onyx root that is a link, or one under a denied path, fails.
- With a session, every path is relative to `/home/onyx/workspaces/<session_id>/` (`--sessions-root`). Leading `/` are
  dropped, so `/attachments/a.pdf` is `attachments/a.pdf`. The daemon opens that directory as an `os.Root`. A
  path with a `..` part, a NUL byte or bad UTF-8, a path over 4096 bytes, a name over 255 bytes, or a
  symlink that leaves the directory fails with `INVALID_ARGUMENT`. Only `ReadFile`, `ListFiles` and
  `ZipFiles` follow a top-level session link into `--read-link-roots` (default the skills root,
  `/mnt/user-uploads` and `/mnt/spaces`).
- `ReadFile` streams the file info, then 64 KiB chunks. `offset`/`length` read a range. More than
  `--max-file-bytes` (1 GiB) in one call fails with `LIMIT_EXCEEDED`.
- `WriteFile` and `UploadFile`: a header with the exact size (at most `--max-file-bytes`) and an optional
  SHA-256, then data messages (at most 1 MiB each). The daemon writes a temp file in the target
  directory and renames it only when all bytes arrived and match. `WriteFile` without `overwrite` fails
  with `FILE_EXISTS`. `UploadFile` is the direct upload call: it stores the file in `attachments/` (or
  `directory`) under a free name (`a.pdf`, `a_1.pdf`, ...), the same rule as the pod runtime.
- `ListFiles`: directories first, then by name. `recursive` with `max_depth` (64), `exclude_names`,
  `skip_hidden`, `max_entries` (10,000, at most 100,000); `truncated` when cut, also when the
  response would pass 12 MiB. Links are listed, not followed. Names that are not valid UTF-8
  are left out.
- Owner: the files and directories that `WriteFile`, `UploadFile` and `RestoreSession` make, and a
  sessions root, session directory or onyx root that the daemon makes, belong to `--file-owner` (default
  `1000:1000`, the image's `sandbox` user; empty keeps root). Directories that exist keep their owner;
  the parent of the sessions root must exist. The daemon changes the owner through an open handle,
  never a link's target. If the owner change fails, the call fails.
- The sessions root, a session directory and the onyx root must not be links, also when a command
  replaces one while a call opens it (`INVALID_ARGUMENT`).
- `DeleteFile` removes a file or a link (never its target); a directory needs `recursive`.
- `ZipFiles` streams a deflate zip of the regular files under a directory. It checks
  `--max-zip-bytes` (1 GiB) and 100,000 files before it sends the first byte.

Session saves:

- `CaptureSession` archives the capture roots `--capture-dirs` (default `attachments`) of the
  session as PAX tar + zstd (`--capture-zstd-level`, default `fastest`: in a 2 vCPU VM it encodes at
  ~2 GB/s against ~220 MB/s for `default`, and the T2 archive was not larger), and leaves out `--capture-exclude` names at any depth
  (`node_modules`, `.venv`, `venv`, `__pycache__`, `.next`, caches, ...) and every directory with
  `pyvenv.cfg`. Symlinks, special files and names that are not UTF-8 are skipped. The request can set its own roots and exclude
  list. A root is a directory or a regular file. Regular-file roots go in the archive under the
  reserved directory `.onyx-top-level`, and the summary names `.onyx-top-level` as their root. A
  daemon without this rule restores `.onyx-top-level` as a directory, so its restore does not fail.
  A `.onyx-top-level` root takes the regular files directly in the session directory
  `.onyx-top-level` (what such a daemon restored) into the archive in the same way. A name that is
  also a top-level entry of the session is skipped: the top-level entry wins. The last message is the summary with the stream's SHA-256. Limits (A6): 1 GiB stored, 4 GiB of
  files, 500,000 entries (`--capture-max-*`); a request can only lower them.
- `RestoreSession` takes a header (exact size, SHA-256, roots, limits), then the archive. It extracts
  into `.craft-restore-<random>` in the session directory, then checks size and SHA-256 of the whole
  stream, then swaps each root that the archive has into place. Each file in `.onyx-top-level` is a
  root of its own: it replaces the top-level file or directory of that name. After the swap, restore
  removes an empty `.onyx-top-level` directory from the session. It refuses (`ARCHIVE_INVALID`) absolute
  names, `..`, unclean names, names outside the roots, links, devices, FIFOs, sparse members and
  duplicate files, and stops at the limits (`LIMIT_EXCEEDED`), at a zstd window over 64 MiB and at a
  decoded stream larger than the files plus 16 KiB per member and 64 KiB after the tar end. Modes are
  `& 0777`; the owner is `--file-owner` (root when it is empty). For the profile session (see Browser) and a
  browser user, the owner is the browser user and the session directory is private to it (see Browser). Such
  a restore extracts and checks the archive in a private directory of the sessions root
  (`.craft-adopt-<id>-<16 hex digits>`; the next launch or restore of the session removes a leftover)
  and makes the session private only after the checks, so an archive that fails them leaves an older
  open session as it was. An error before the swap does not change the session. If one root
  fails to swap, the daemon tries to move the roots already swapped back. If a rollback rename fails,
  or the daemon stops during the swap, old and new roots can be mixed. The old roots then stay in a
  `.craft-old-*` trash directory, and the next restore or capture puts back each old root that has no
  replacement. The daemon deletes a trash directory only after it recovers all of its roots. A
  capture fails if it cannot put back an old root, so an archive never misses those files.
- File calls and saves open files with `O_NONBLOCK` and directories with `O_DIRECTORY|O_NONBLOCK`,
  and use only regular files, so a FIFO cannot block them. A directory listing reads at most 100,000
  entries of one directory; past that it returns the entries it read and sets `truncated`. Capture
  and zip fail with `LIMIT_EXCEEDED` on a directory over their entry limit.
- A capture and a restore of one session run one at a time.

Errors are gRPC statuses with one `google.rpc.ErrorInfo`: domain `sandboxd.craft.onyx.app`, reason an
`ErrorReason` name (`KEY_NOT_SET`, `NOT_INITIALIZED`, `UNAUTHENTICATED`, `EXECUTION_NOT_FOUND`, ...).

### Memory

The VM has the Firecracker balloon with free page reporting (template layout 4, module README).

- `--page-reporting-order` (default 0): the daemon writes it to
  `/sys/module/page_reporting/parameters/page_reporting_order` at start. A boot parameter has no effect:
  the kernel sets the order when the balloon driver registers. Order 0 reports every free page. `-1`
  leaves the kernel default (9). Without the balloon or the kernel knob, the daemon logs a warning.
- `--reclaim-idle` (default 5m, 0 = off, else at least 1m): after this long with no daemon call open or
  ended (Health does not count; refused calls do not count), the daemon writes 3 to
  `/proc/sys/vm/drop_caches` and 1 to `/proc/sys/vm/compact_memory`, once per idle period. Free page
  reporting then gives the pages to the node. Programs that run with no daemon call (a dev server) do not
  count as activity; a reclaim costs them only page cache misses.

## Egress relay

`/craft-fc/bin/egress-relay`, run by `craft-init` as uid 65534 (code: `cmd/egress-relay`,
`internal/egressrelay`). It replaces `egress-relay.py`, whose interpreter is under the writable `/usr`
overlay.

- Listens on `127.0.0.1:3128` (`HTTP(S)_PROXY` in `guest.env`). Each client gets its own vsock
  connection to the host (CID 2, port 3128), where the node agent relays it to the egress proxy.
- Splices both ways without buffering. When either side ends, it closes both: Firecracker vsock has no
  half-close.
- SIGHUP resets every live connection (RST to the client) and keeps listening. It also resets a client
  whose vsock connection is still opening; that connection is closed when it opens.
- `--max-conns` (256, at least 1): above the cap, a new client is reset at once.
- `--idle-timeout` (0 = none; if set, at least 180 s).
- Keeps accepting after transient `Accept` errors (for example `EMFILE`). It raises its open-file limit to
  the hard limit at start.
- Other flags: `--listen`, `--vsock-cid`, `--vsock-port`, `--upstream unix:<path>` (tests; any other
  value is an error).

## Generated code

Same generators as the host agent (module README). From `microvm/`:

```bash
protoc -I proto -I "$PROTOC_INCLUDE" \
  --go_out=paths=source_relative:proto --go-grpc_out=paths=source_relative:proto \
  proto/sandboxd/v1/sandboxd.proto
```

Python stubs (track D) come from the same file, for example
`python -m grpc_tools.protoc -I microvm/proto -I "$PROTOC_INCLUDE" --python_out=<out> --grpc_python_out=<out> --pyi_out=<out> microvm/proto/sandboxd/v1/sandboxd.proto`.

## Tests

- Unit: `go test -race ./cmd/guest-daemon/ ./internal/guestd/... ./internal/egressrelay/...` (process groups on any Unix;
  a Unix socket stands in for vsock; the TCP listener tests use loopback TLS). The cgroup tests in `internal/guestd/execs` run only as root on
  Linux with cgroup v2.
- KVM: build tag `kvm`. They boot Firecracker directly (no node agent) with the Craft root drive
  (`build-rootfs.sh --daemon-bin`), and call the daemon over `v.sock` (`CONNECT 52`). The egress relay
  subtest copies the relay into the VM with `Interact` and serves a host echo on `v.sock_3128`. Host
  setup: `plans/craft-sandbox-bench/work-guest-daemon/`.

```bash
GOOS=linux GOARCH=amd64 go test -c -tags kvm -o guestd-kvm.test ./internal/guestd/kvmtest
# As root. KVM_FC_BIN, KVM_IMG_DIR (vmlinux, rootfs.ext4, scratch-empty.ext4, managed-empty.ext4),
# KVM_WORK_DIR, KVM_VMS=20, KVM_BOOT_ARGS, KVM_TEMPLATE_ARGS (craft.scratch=defer), KVM_RELAY_BIN.
./guestd-kvm.test -test.v -test.run 'TestDaemonKVM|TestRestoreKVM'
```

## Skills

`InstallSkill` puts one skill at `<skills root>/<name>/` (`--skills-root`, default `/var/lib/onyx/skills`).
The daemon refuses a skills root that is a link or that another user owns. The image makes its parents
root's, so the sandbox user cannot swap it.

- The header has the folder name (one path part, not starting with `.`), an opaque version (at most 256
  bytes, no line breaks), the exact size and SHA-256 of the data, and limits. The data is a plain tar (no
  zstd) whose members are all under `<name>/`.
- If `<name>/.version` already holds the version, the call reads no data and returns `installed=false`.
- Else it extracts into `.craft-restore-<random>` in the skills root with the `RestoreSession` checks,
  writes `.version` last, and swaps the folder into place with the `RestoreSession` swap (two renames). A reader never sees a mix
  of old and new files; between the two renames the folder is missing. A failed install changes nothing.
- The files are root's: directories 0755, files 0644, or 0755 when the tar gave them an execute bit. The
  sandbox user can read and run a skill but not change it.
- Installs run one at a time. Each install first cleans up after an install that did not finish.
