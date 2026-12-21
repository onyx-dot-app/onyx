# Craft Firecracker VM root drive

The converter builds a read-only Firecracker root drive from
`onyxdotapp/craft-runtime:<tag>`. It adds guest init, the Go daemon and
relay, overlays and the rootfs manifest. See the [runtime image](../../craft-runtime/README.md).

## Files

| File | Installed as | What it does |
|---|---|---|
| `build-rootfs.sh` | – | Builds `rootfs.ext4` and `manifest.json` |
| `Dockerfile.image`, `install-rootfs.sh` | `/craft-fc-rootfs/` in the image | The root drive image for nodes, and its install step (see "Delivery to nodes") |
| `check-image.sh` | – | Builds and checks that image |
| `craft-init` | `/sbin/craft-init` | PID 1: mounts, attach, starts and restarts the services |
| `attach.sh` | `/craft-fc/lib/attach` | Mounts the scratch drive, the overlays and the managed drive |
| `egress-relay.py` | `/craft-fc/bin/egress-relay` (only with `--python-relay`) | Fallback egress relay. The default is the static Go relay from `microvm/cmd/egress-relay` (`--relay-bin`). |
| `init.conf` | `/craft-fc/etc/init.conf` | Settings: daemon command, drive names, overlay directories |

The build also writes `/craft-fc/etc/guest.env` (the service environment),
installs the daemon as `/craft-fc/bin/guest-daemon` (or the `--daemon-cmd`
program path), and installs a static
busybox (Debian `busybox-static`) as `/craft-fc/bin/busybox`.

### Rule: supervised programs live outside the overlays

Every program that init starts or restarts, and `attach`, is in `/craft-fc`.
`/craft-fc` is a top-level directory on the read-only root drive. It is never
in the overlay list, so root in the guest cannot replace or delete what init
restarts. Do not use `/sbin` or `/usr/...`: the image has a merged `/usr`
(`/sbin` is a link to `usr/sbin`), and `/usr` has a writable overlay.

- `craft-init` starts no service if `/craft-fc` is on a writable mount.
- `attach` stops if `/craft-fc` is on a writable mount, or if `OVERLAY_DIRS`
  has `/`, `/craft-fc` or a directory below it.
- `/sbin/craft-init` stays where it is: it is PID 1 and the kernel starts it
  from the read-only root before any overlay exists.
- The helpers are also protected. After `attach`, init runs only bash builtins
  and `/craft-fc/bin/busybox` by absolute path (its `PATH` is `/craft-fc/bin`).
  `attach` runs in the busybox shell (`#!/craft-fc/bin/busybox sh`), which runs
  its commands itself. A program, a shared library or `/etc/ld.so.preload`
  from the overlays never runs as root on the restart path. A saved scratch
  disk can bring back changes to `/usr` and `/etc` at the next boot, so this
  also applies to a cold boot.
- The build stops if the daemon, the Go egress relay (`--relay-bin`) or busybox
  is not a static x86-64 executable, or if the `--daemon-cmd` program is not
  `/craft-fc/bin/<name>`.
- The build stops if busybox does not have an applet that init or `attach`
  runs (for example `nsenter` and `setpriv`, which drop the relay's privileges).
- The egress relay is a static Go binary (`--relay-bin`), so it needs no
  interpreter. The Python fallback (`--python-relay`) runs with
  `/usr/local/bin/python3`, which is under the `/usr` overlay. The rule does
  not cover that interpreter, so use the fallback only for tests.

## Build

Run on a Linux x86-64 host as root. The host needs Docker, GNU tar,
e2fsprogs, OpenSSL, `file` and Python 3.9 or later (the AL2023 `python3` is
3.9 and works).

Build the two Go programs first (from the repository root):

```bash
cd microvm
GOOS=linux GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -o ../out/guest-daemon ./cmd/guest-daemon
GOOS=linux GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -o ../out/egress-relay ./cmd/egress-relay
cd ..
sudo deployment/craft-fc/rootfs/build-rootfs.sh --image onyxdotapp/craft-runtime:v5.2.0 \
  --daemon-bin out/guest-daemon --relay-bin out/egress-relay --out out/
```

- `--image`: the source image (`craft-runtime`).
  The build pins it to its digest.
- `--registry`: optional. Pull the image through this prefix, for example the
  ECR pull-through cache `<account>.dkr.ecr.<region>.amazonaws.com/docker-hub`.
  The manifest records the reference that was pulled.
- `--ca`: optional, the public certificate of the egress proxy CA. The build
  stops if the file has a private key, has more than one certificate or is not
  a CA. Without `--ca` (the published drive), the drive has no CA and fits
  every deployment: the guest daemon installs the deployment CA at `Init` (see
  "Egress CA").
- `--daemon-bin`: the guest daemon (required), installed at the `--daemon-cmd`
  program path.
- `--relay-bin`: the egress relay, installed as `/craft-fc/bin/egress-relay`.
  The build stops if it is not a static x86-64 executable.
- `--python-relay`: install `egress-relay.py` as the relay instead of
  `--relay-bin` (fallback, for tests).
- `--daemon-cmd`: the command line that init supervises. The default is
  `/craft-fc/bin/guest-daemon`. Its program must be `/craft-fc/bin/<name>`, and
  the value must not have quotes, `$`, backticks, backslashes or newlines. The
  manifest records that path and its SHA256.

Each build exports its own image ID (no shared tag), so two builds can run on
one Docker host at the same time.

The build needs the network: it runs `apt-get` for `zstd` and `xvfb`. The image
has no apt package lists, so an offline install is not possible. The VM never
needs the network at boot.

### What the conversion changes

- Removes `iptables` and `gosu` (apt purge with their unused dependencies),
  `/workspace/firewall-init.sh` and `/workspace/sidecar-entrypoint.sh`. The VM
  has no network card, so the iptables lockdown has no use.
- Adds `zstd` (session capture) and `xvfb` (headful Chromium). Copies the
  static busybox to `/craft-fc/bin/busybox` and removes the `busybox-static`
  package again.
- Checks that `libreoffice-writer` is installed (it is, from v5.1).
- Adds the `onyx-browser` user (UID and GID 900, home `/home/onyx-browser`,
  mode 0700). The guest daemon runs the browser service and Chrome as this
  user, so no command can read the browser profile.
- Makes `/etc/ssl/sandbox/ca-bundle.crt`, a link to the system bundle (the
  same path as the pod runtime), and the browser user's empty Chromium NSS
  database (`/home/onyx-browser/.pki/nssdb`, owned by `onyx-browser`).
- Only with `--ca`, adds the egress CA:
  `/usr/local/share/ca-certificates/craft-egress-ca.crt`, then
  `update-ca-certificates`, and the NSS database.
- Writes the proxy settings:
  - `/craft-fc/etc/guest.env`: the image's `ENV` (Docker export drops it), plus
    `HTTP(S)_PROXY`, `NO_PROXY=localhost,127.0.0.1,::1`, `NODE_USE_ENV_PROXY=1`,
    and `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, `PIP_CERT`,
    `NODE_EXTRA_CA_CERTS`, `GIT_SSL_CAINFO` (all set to the bundle);
  - `/etc/profile.d/craft-guest-env.sh` for login shells;
  - `/etc/apt/apt.conf.d/80craft-egress-proxy`.
- Makes the root-owned mount points `/mnt/scratch`, `/mnt/user-uploads` and
  `/mnt/spaces`, and `/home/onyx` and `/home/onyx/workspaces` (the session
  directories), owned by root, so no command can move a session directory.
- Makes the root-owned skills folder `/var/lib/onyx/skills` (mode 0755), on
  the writable `/var` overlay. The guest daemon puts each skill there
  (`InstallSkill`). The sandbox user can read and run the skills but not
  change them.
- Writes `/etc/hosts`, `/etc/hostname` and an empty `/etc/resolv.conf`. There is
  no DNS in the VM.
- Makes an ext4 file system with no journal (the drive is always read-only).

The build stops if it finds a private key in `/etc`, `/root`, `/home`,
`/workspace` or the Craft files. There are no secrets in the root drive. The
egress CA certificate is public. The daemon gets per-VM values from the host
in its `Init` call.

Aiohttp clients still need `trust_env=True` in code. An environment variable
cannot set it.

### Egress CA

The published drive has no egress CA (`build_inputs.egress_ca` is `null`, and
`guest.egress.ca_install` is `runtime`). One drive serves every deployment, and
the template key does not change with the CA.

1. The host agent reads the deployment CA at each `Create` (`--egress-ca-configmap`:
   the sandbox-proxy ConfigMap, or `--egress-ca`: a file), with a 30 s cache.
2. It sends the CA with `SetKey` (`egress_ca_pem`). Only the agent can call `SetKey`.
3. `Init`, after `attach` (so the writes go to the overlays), installs it with
   no program from the overlays running as root:
   - `/usr/local/share/ca-certificates/craft-egress-ca.crt` (written by the
     daemon). A later `update-ca-certificates`, for example from apt, keeps it;
   - `/etc/ssl/certs/ca-certificates.crt`: the daemon removes the old egress
     CA and adds the new one;
   - the NSS database: `certutil` runs as the database owner, never as root. A
     failure here is only logged.

Each `Init` writes the CA again. So after a CA change, a saved scratch disk
with an old copy of the bundle in its overlay gets the new CA. A drive built
with `--ca` keeps working: the agent refuses it only if its CA differs from
the deployment CA.

## Delivery to nodes

The build converts the runtime by digest without `--ca` and stages an untagged root drive image.
The source reference keeps the runtime tag with the digest (`craft-runtime:<tag>@sha256:…`).
The host agent names each template `<tag>-<hash>` from that tag, and `SANDBOX_FC_TEMPLATE`
selects templates by the tag. A digest without a tag gives `img-<hash>`, which no deployment selects.
The release audit pulls the image by digest, runs the installer, checks the installed drive
against the manifest and scans the files on that drive.
Manual runs of `.github/workflows/sandbox-rootfs.yml` resolve the source tag to a digest
and run the same build and audit.
Before tagging `onyxdotapp/craft-fc-artifacts:rootfs-<version>`, the publisher pulls
the audited digest and runs the installer.
It checks the installed drive against the manifest and verifies that a second install skips the copy.
The host agent then boots that digest in Firecracker and checks guest permissions and CA trust.
It also checks that `SANDBOX_FC_TEMPLATE` set to the release tag (or the manual source tag) selects the template.
The release workflow supplies the tag. Manual runs on main take `source_image` and `version`.
Pull requests and pushes to main that change the root drive run `check-image.sh`
with a small test drive. The runtime suite checks conversion and boot in Firecracker.
The full host agent KVM suite tests delivery of a real root drive.

The image (`Dockerfile.image`) has only `/craft-fc-rootfs/`: `rootfs.ext4`,
`manifest.json`, the drive's own static busybox and `install` (from
`install-rootfs.sh`). Its entrypoint copies the drive into the directory in its
argument, checks the SHA256 against the manifest, and moves it into place. It
does nothing when the directory already has the same manifest.

The Helm chart runs it as an init container of the host agent
(`craft.hostAgent.rootfs.image.tag`, for example `rootfs-0.1.0`) with the target
`<dataDir>/rootfs`, and passes `--rootfs-dir=<dataDir>/rootfs` to the agent. An
air-gapped install mirrors this image like the others. Each node keeps one copy
of the drive (about 4 GiB) in the data dir, plus the image layer.

To build the image by hand (Linux, Docker, e2fsprogs):

```bash
sudo deployment/craft-fc/rootfs/build-rootfs.sh --image onyxdotapp/craft-runtime:v5.2.0 \
  --daemon-bin out/guest-daemon --relay-bin out/egress-relay --out out/rootfs
deployment/craft-fc/rootfs/check-image.sh --context-from out/rootfs out/context
docker build --platform linux/amd64 -f out/context/Dockerfile.image -t craft-fc-rootfs:dev out/context
deployment/craft-fc/rootfs/check-image.sh --image craft-fc-rootfs:dev
```

### Output

- `rootfs.ext4`: sparse ext4 image, label `craft-root`.
- `manifest.json`, for the per-node template build:

| Field | Content |
|---|---|
| `source_image` | `ref`, `pulled_from`, `pinned` (`repo@sha256:…`), `digest`, `platform` |
| `build_inputs` | onyx commit, SHA256 of each file in this directory, the CA fingerprint, subject and expiry (`null` without `--ca`), packages added, removed and changed, files removed |
| `guest` | init path, `boot_args`, `template_boot_args_extra`, `supervised_dir` (`/craft-fc`), attach (path, SHA256), busybox (path, SHA256), daemon (command, path, SHA256, vsock port 52), egress relay (kind `go` or `python`, path, SHA256, uid, PID file), config paths, egress (guest proxy, host vsock port 3128, CA bundle, `ca_install`: `build` or `runtime`), drive order, overlay directories, scratch layout version |
| `output` | file name, SHA256, size, file system UUID and label |

The output is not reproducible byte for byte: file times and the file system
UUID change with each build. Use the manifest SHA256 to identify a build.

## Drives

Attach the drives in this order. The guest finds them by order:

| `drive_id` | Guest device | `is_read_only` | Content | Mounted on |
|---|---|---|---|---|
| `rootfs` | `/dev/vda` | `true` (root device) | `rootfs.ext4` | `/` |
| `scratch` | `/dev/vdb` | `false` | Per-VM ext4, made by the host (empty or a saved disk) | `/mnt/scratch` |
| `managed` | `/dev/vdc` | `true` | Managed slot A of the template layout. No mount uses it | not by `attach` |
| `upload_a`, `upload_b` | `/dev/vdd`, `/dev/vde` | `true` | Upload slots of the template layout | not by `attach` |
| `managed_b` | `/dev/vdf` | `true` | Managed slot B of the template layout. Optional: older templates do not have it | not by `attach` |
| `user_uploads_a`, `user_uploads_b` | `/dev/vdg`, `/dev/vdh` | `true` | User uploads slots A and B (layout 5) | slot A on `/mnt/user-uploads` |
| `spaces_a`, `spaces_b` | `/dev/vdi`, `/dev/vdj` | `true` | Spaces slots A and B (layout 5) | slot A on `/mnt/spaces` |

New drives always go after the old ones, so the older device names do not
move. `init.conf` sets the managed mounts in `MANAGED_MOUNTS`
(`name:mount point:slot A:slot B`). The manifest lists them in
`guest.managed_mounts` (and the `managed` slots in `guest.managed_slots`). The
guest daemon's `--managed-mounts` has the same list.

Each session has its directory `/home/onyx/workspaces/<session-id>`
(`guest.sessions_root`). The build makes `/home/onyx` and
`/home/onyx/workspaces`, owned by root, mode 0755. The guest daemon makes each
session directory and gives it to the sandbox user.

Kernel boot arguments: `console=ttyS0 reboot=k panic=1 pci=off init=/sbin/craft-init`.
Add `craft.scratch=defer` for a template boot.

The managed drives are read-only in the device. Root in the guest cannot write
them, also not with `mount -o remount,rw` or `blockdev --setrw`. `attach`
stops (and init starts no service) if the guest sees a managed drive as
writable. With no slot A device (an older template), `attach` mounts an empty
read-only tmpfs on the mount point, so the path is never writable.

`attach` mounts slot A of each mount with `ro,noload,nodev,nosuid,noexec` and
private mount propagation. It never mounts slot B. If slot B is there,
`attach` only checks that the guest sees it as read-only.

### Managed update without a new VM

Each mount (user uploads, spaces) updates the same way, with its own
two slots.

The guest daemon and the node agent do the update, not `attach`:

1. The host points the idle slot at the new managed image (Firecracker
   `PATCH /drives`).
2. The daemon mounts that slot with the same options on a staging directory
   under `/run/craft-fc`, and moves a clone of it beneath the current mount
   (`open_tree` with `OPEN_TREE_CLONE`, then `move_mount` with
   `MOVE_MOUNT_BENEATH`, Linux 6.5 or later).
3. The daemon unmounts the top (old) mount of the mount point with
   `MNT_DETACH`, then the staging mount. New opens see the new files at once.
   Open files of the old mount keep working until they close.
   A plain stacked mount does not work here: after the new mount goes on top,
   no path reaches the old mount, so it cannot be unmounted.
4. The old slot is now idle. The next update uses it (step 1).

The daemon makes the new mount private too. Private mounts keep these mount
and unmount events local. A container check (kernel 7.0) passed this order.

Root in the guest can unmount a managed mount point. `/mnt` is on the
read-only root, so the directory below it is not writable. The managed drive
does not change. Nothing on the host reads the managed mounts from the guest.

## Init

`craft-init` is a bash script of about 150 lines of code. A shell script is easy to
audit and needs no build toolchain. All its steps are mount and process
commands. Each service has its own supervisor (a subshell of PID 1, no new
program) that waits for that one PID, so no exit is missed, also not one
during a backoff. PID 1 reaps orphan processes that the kernel moves to it.

At boot, init:

1. Mounts `/proc`, `/sys`, `/dev`, `/dev/pts`, `/dev/shm`, cgroup2 on
   `/sys/fs/cgroup` (all controllers on in `cgroup.subtree_control`), and
   tmpfs on `/run` and `/tmp`. It makes the Onyx directories
   `/tmp/onyx/tool-results` and `/tmp/onyx/artifacts`,
   owned by the sandbox user (uid 1000). The template boot makes them and the
   template snapshot keeps them, so every VM restored from it has them.
   Then it sets kernel sysctls: `io_uring_disabled=2`, `kptr_restrict=2`,
   `dmesg_restrict=1`, `sysrq=0`, `kexec_load_disabled=1` and
   `modules_disabled=1`. Guest root cannot set the last two back before a
   reboot. The guest has no kernel modules and no program in it needs
   io_uring. It also sets `fs.protected_hardlinks=1` and
   `fs.protected_symlinks=1`, so links that the sandbox user makes in `/tmp`
   do not redirect root.
2. Sets the host name to `sandbox` and starts the loopback interface.
3. Stops here, without services, if `/craft-fc` is on a writable mount. Only
   then does it read `init.conf`.
4. Runs `attach`, unless the kernel command line has `craft.scratch=defer`.
   If `attach` fails, init starts no service (the host sees no daemon and
   fails the VM).
5. Starts two services with only the `guest.env` environment:
   - the guest daemon (`DAEMON_CMD`, default `/craft-fc/bin/guest-daemon`,
     vsock port 52), as root. The daemon runs commands as the sandbox user
     (`--command-user`, default `1000:1000`);
   - the egress relay, as uid 65534 with no extra groups, no capabilities and
     `no_new_privs` (`busybox nsenter -F -G -S`, then `busybox setpriv --nnp`).
     Busybox `setpriv` cannot clear the capability bounding set. With a
     non-root uid and `no_new_privs`, no exec can get a capability, so the
     bounding set has no effect.
6. Restarts a service when it stops: at once after a run of 10 s or more,
   otherwise after 1, 2, 4, then 5 s. If guest root kills a supervisor, PID 1
   stops that orphan service and starts a new supervisor within 5 s.

Init never exits, because the kernel panics when PID 1 exits. It ignores
signals. `kill -9 1` in the guest has no effect.

Logs:
- `/run/craft-fc/init.log` and `/dev/kmsg` (init);
- `/run/craft-fc/log/<service>.log`. Every 5 s, init copies a log over 4 MiB to
  `<log>.1` and empties it. The services append to the file, so they keep
  writing. This also applies to `init.log` and `attach.log`;
- `/run/craft-fc/log/attach.log`.

PID files: `/run/craft-fc/guest-daemon.pid` and `/run/craft-fc/egress-relay.pid`.

## Attach and overlays

`attach` does these steps:

1. Flushes the scratch device buffers (`blockdev --flushbufs`).
2. Mounts the scratch drive on `/mnt/scratch`.
3. Mounts an overlay on each of `/etc /home /root /opt /srv /usr /var /workspace`.
   The read-only root is the lower layer. The upper layer is
   `/mnt/scratch/overlay/<name>/upper` (for example `overlay/usr/upper`).
4. Mounts slot A of each managed mount read-only and `noexec`, with private
   propagation, on `/mnt/user-uploads` and `/mnt/spaces`, or
   an empty read-only tmpfs if the template has no such drive. Slot B stays
   unmounted.

There is no overlay over the whole root. A saved scratch disk holds only the
changes under these directories, so it can go on top of a shared template. `/usr`
has an overlay (not only `/usr/local`), because `apt-get install` writes to
`/usr/bin` and `/usr/lib`. `/var` has an overlay because apt also writes
`/var/cache` and `/var/log`. `/tmp` is tmpfs and is not saved.

`/mnt/scratch/.craft-layout` has the layout version (now `1`). `attach` stops if
a saved disk has a different version. A second run does nothing.

## Template and restore order

The template build must not snapshot a guest with the scratch drive
mounted. A scratch disk that changes under a mounted file system corrupts it.
Use this order:

1. Template boot with `craft.scratch=defer`. Attach every drive of the
   template layout. The scratch and managed files can be empty placeholders. Init starts the daemon and the
   relay. It does not mount the scratch or managed drive.
2. Wait for the daemon health check. Pause the VM and create the snapshot.
3. For each VM: put the VM's own `scratch.ext4` and `managed.ext4` at the drive
   paths of the template, then load the snapshot.
4. The node agent closes its relay connections for the VM (`CloseConnections`).
5. The daemon `Init` sets the clock, runs `/craft-fc/lib/attach`, installs the
   egress CA from `SetKey` (see "Egress CA") and sends
   `SIGHUP` to the PID in `/run/craft-fc/egress-relay.pid` (init writes that
   file each time it starts the relay). On `SIGHUP` the relay resets every live
   connection (TCP RST). Pooled clients and open streams then fail at once
   instead of hanging, and connect again.

A cold boot without `craft.scratch=defer` runs `attach` at boot. Use it for
tests and for a VM without a template. When the daemon `Init` then runs
`attach` again, it does nothing.

## Change the daemon

The guest daemon is `/craft-fc/bin/guest-daemon` on vsock port 52. To
use another program, set `--daemon-cmd`, or edit `DAEMON_CMD` in `init.conf`.
If the daemon serves the egress proxy itself, set `EGRESS_RELAY_CMD=` (empty). Keep any new command in `/craft-fc` (see the rule above).

## Test

Sandbox Runtime Tests boot a drive built from source. The full host agent KVM
suite also tests root drive delivery with a fixed runtime. For manual and automated releases,
the publisher runs `TestRootfsDeliveryKVM` on the exact digest before tagging it.

To verify a release before rollout, follow the [KVM test instructions](../../../microvm/README.md)
on a Linux KVM host. Run `TestRootfsDeliveryKVM` with `KVM_RD_IMAGE` set to the
published root drive image by digest and use the kernel for the target deployment.

Before you change `craft-init`, `attach.sh` or the drive layout, boot the result on a
KVM host (see `../README.md`, "Boot test") and check:

- `/proc/mounts` has the overlays and the read-only managed drive;
- `/tmp` is a tmpfs, and `/tmp/onyx` and its directories `tool-results`
  and `artifacts` are owned by uid 1000. A command (uid 1000)
  can make and delete files in them. `TestRootfsDeliveryKVM` (full KVM lane)
  checks this;
- commands run as uid 1000; with `--daemon-cmd "/craft-fc/bin/guest-daemon --command-user="`
  (commands as root), `apt-get install`, `pip install` and `npm install -g` work;
- writes to `/mnt/user-uploads` and `/mnt/spaces` fail, also
  after `mount -o remount,rw`, and a program on them does not run (`noexec`);
- with slot B attached: it is not mounted, and `MountManaged` of slot B
  leaves slot B on the mount point;
- after `kill -9` of the daemon, init starts it again and the guest keeps running;
- a service that stops during the other service's backoff starts again;
- a failed `attach` (for example no scratch drive) starts no service;
- the relay runs as uid 65534 with `NoNewPrivs: 1` and no capabilities;
- `curl https://…` works through `127.0.0.1:3128`.
