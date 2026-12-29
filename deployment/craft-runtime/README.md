# Craft runtime userspace image

Firecracker uses `onyxdotapp/craft-runtime:<tag>` as the source for its root drive.
Kubernetes pods and Docker use `onyxdotapp/craft-runtime:<tag>-container`, published for amd64 and arm64.
The root drive source is amd64 only, because Onyx builds its Firecracker sandboxes for x86.
Both targets share tools, browser installation and presentation templates.
The container target adds the Go guest daemon and the firewall bootstrap.
The Helm preflight DaemonSet defaults to the published container image. It ignores sandbox pod image overrides because it can run privileged.

## Build and check the userspace image

Run from the repository root:

```bash
docker buildx bake -f deployment/craft-runtime/docker-bake.hcl --load runtime
docker run --rm --platform linux/amd64 --network none --shm-size=256m \
  --security-opt seccomp=unconfined \
  onyxdotapp/craft-runtime:dev /opt/onyx/check-runtime
```

The container check creates DOCX, XLSX, charts, and presentations, then converts Office files to PDF.
It renders both baked SVG icon sets and tests headful Chrome on Xvfb, without network access.
Chromium's namespace sandbox needs the container check's seccomp setting.
This check does not boot Firecracker.

`docker-bake.hcl` defines the base image references, tool versions, and build defaults.
Environment variables override those values.
Use `--set runtime.secret=id=build_ca_bundle,src=/path/to/ca-bundle.crt` for a custom build CA.

### Installed npm packages

The build writes `/opt/onyx/npm.cdx.json` from the global install and browser service.
It records each installed npm package version once, including bundled and transitive dependencies.
The offline smoke test compares this inventory with the installed package manifests.
ODS requires an OSV result for every listed version. The runtime tests, release audit,
local gate and CVE Alerts check the shared inventory once per run.

### Browser runtime

`install-browser.sh` pins Chrome for Testing and verifies the archive hash
for amd64 or arm64. Update the version and both hashes together. The browser
lives at `/opt/chrome/chrome`; Debian supplies its shared libraries and `certutil`.
The build checks the installed version and writes `/opt/chrome/browser.cdx.json`.

ODS scans the explicit inventory with Grype alongside the image's OSV scan.
Both scanners use the same reports, advisory exceptions, and CVE alert workflow.
Critical findings and scanner errors block publication.

Update deadlines use separate state at `s3://onyx-internal-tools/audit/updates.json`.
Routine updates warn immediately, alert after 24 hours, and block after 72 hours.
The deadline starts at the first observed newer release. Later releases do not reset it.
Emergency minimum versions block immediately. CVE Tracking owns release observation
and the policy object. Its optional `minimum` input can raise Chrome's minimum.
A failed upstream lookup leaves recorded deadlines intact. Stale observations alert.
PR audits scan vulnerabilities without update-policy access. Deployment audits also enforce freshness.
Missing policy fails deployment; missing required inventory fails every audit.

Deployment applies the sandbox result before publication.
Other components can continue. CVE collection disables freshness checks and still collects vulnerabilities.
Backport the gate to supported release branches; existing tags retain their original audit code.

The updater uses the shared task-PR workflow for main and four supported release lines.
The shared workflow owns script execution and PR publication.
The browser validator accepts only a version increase and both checksum changes.
Branches run independently. Identical output does not push another commit.
On main, native rendering, screenshot, and vulnerability checks run on both architectures.
Release PRs use their target branch’s checks. Backport the audit tooling and rendering
checks before merging release-branch pin updates.
The updater opens PRs for the normal review and merge process.

### Python dependencies

Python dependencies have a separate hash-checked lock.
Refresh it with:

```bash
uv pip compile deployment/craft-runtime/requirements.in \
  --python-version 3.13 --python-platform linux --generate-hashes \
  --output-file deployment/craft-runtime/requirements.txt
```

The Python environment is `/opt/onyx/python`, on `PATH`.
`NODE_PATH` exposes global JavaScript modules.
Lucide and Tabler SVGs and license files are under `/opt/onyx/assets/icons/`.
Their npm packages do not ship in the final image.
New harness skill scripts must read these asset paths directly.
In the container image, the `sandbox` user, UID 1000, supplies the browser home and Chromium NSS database.
In a VM, the rootfs converter adds the `onyx-browser` user (UID and GID 900, home `/home/onyx-browser`, mode 0700): the browser service and Chrome run as that user, apart from the commands.
Agent commands run as root. The default container command is Bash.

## Container image (no KVM)

The `container` target (`onyxdotapp/craft-runtime:<tag>-container`) runs one sandbox per container
where there is no KVM: a Kubernetes pod, or a Docker container on Compose.
It is the runtime image plus these parts, all owned by root:

| Path | Part |
|---|---|
| `/usr/local/bin/guest-daemon` | The guest daemon, built from `microvm/cmd/guest-daemon` |
| `/usr/local/bin/sandbox-entrypoint` | The image entrypoint: makes `/tmp/onyx`, adds the proxy CA (`SANDBOX_PROXY_CA_BUNDLE_SRC`, default `/sandbox-ca/ca.crt`, when readable) to the sandbox user's NSS database for Chrome, then runs `guest-daemon --container` with its arguments under `tini` (PID 1, reaps orphaned command children). It refuses to run as root |
| `/usr/local/bin/firewall-init` | `firewall-init.sh`: installs the proxy CA and the iptables egress lockdown |
| `iptables`, `setpriv` | For `firewall-init` (`util-linux` gives `setpriv`) |
| `tini` | PID 1 |

The image user is the `sandbox` user, UID 1000. The daemon and commands run as that user.
The image makes `/home/onyx/workspaces` (sessions) and `/var/lib/onyx/skills` (`InstallSkill`), owned by the sandbox user.
`/workspace` is root's in this target: a Docker restart runs `firewall-init` as root again, and it changes
the owner of `/workspace/sessions`. So the sandbox user must not be able to replace that entry.
The daemon contract for containers is in `microvm/cmd/guest-daemon/README.md`.

Build and check it from the repository root. The check needs Docker, OpenSSL and Go:

```bash
docker buildx bake -f deployment/craft-runtime/docker-bake.hcl --load container
# On an arm64 host, add: --set container.platform=linux/arm64
bash deployment/craft-runtime/check-container.sh onyxdotapp/craft-runtime:dev-container
```

The check starts the daemon two times and calls it over TLS (`microvm/internal/guestd/containertest`):
as UID 1000 with no capabilities (the pod shape), and through `firewall-init` in entrypoint mode
(the Docker shape). Each case checks Init, a command, a file write, a skill install, the root-owned
programs, and that PID 1 reaps orphaned children. A server next to the sandboxes checks egress: the pod
case reaches it, and the lockdown in the Docker case rejects it. The Sandbox Runtime Tests workflow runs this check on pull requests and pushes to main that change the runtime.
Set `CHECK_CONTAINER_RUNTIME` (for example `runsc`) to run the sandbox containers on another OCI runtime.

`.github/workflows/pr-sandbox-container-backend-tests.yml` runs the harness tests on this image:
`backend/tests/external_dependency_unit/sandbox_container` with real Docker containers and with pods on kind.
It runs on pull requests that change the container backend, and every night.

### gVisor (runsc)

Nightly and manual runs also test the image on gVisor (`runsc`, release 20261116.0).
The `gvisor` job reports the results of each probe in the job summary.

| Check | runsc | Notes |
|---|---|---|
| Daemon as UID 1000, no capabilities (pod shape) | Works | TLS listener, Init, commands, files, skills, and PID 1 reaping |
| `firewall-init` in entrypoint mode (Docker shape) | Fails | `iptables: Failed to initialize nft: Protocol not supported`. The image's `iptables` is `iptables-nft`, and gVisor has no nftables. The daemon does not start. Same with `--net-raw` |
| `iptables-legacy` rules | Partly | gVisor serves `iptables-legacy` only with `runsc --net-raw` and `CAP_NET_RAW`. Then the IPv4 rules apply, but an `ip6tables` rule fails (`ip6tables: Invalid argument`), so `firewall-init` stops |
| Harness tests (`test_docker_harness_sandbox.py`) | Fail | The daemon does not start, because `firewall-init` fails |
| Headless Chrome with `--no-sandbox` | Works | |
| cgroups | No cgroup root | `/sys/fs/cgroup` is a read-only tmpfs. The daemon uses process groups, as on runc |

So on Kubernetes, use gVisor with `sandboxPod.netAdminLockdown=false` (then `firewall-init` installs only the CA)
and a CNI that enforces NetworkPolicy. The job checks the pod shape on Docker, not on a gVisor node pool (for
example GKE Sandbox). On Docker Compose there is no NetworkPolicy, and the in-container lockdown is the only
egress control, so `SANDBOX_DOCKER_RUNTIME=runsc` is not supported.

## Convert the image with the existing rootfs builder

The image is an input to `deployment/craft-fc/rootfs/build-rootfs.sh`.
Do not deploy it as the host-agent image or extract it directly into a VM disk.
Docker export loses image environment variables; the converter preserves them in `guest.env`.

On a Linux x86-64 host, build the existing Go binaries and convert a published runtime image:

```bash
(cd microvm && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 \
  go build -trimpath -o ../out/guest-daemon ./cmd/guest-daemon)
(cd microvm && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 \
  go build -trimpath -o ../out/egress-relay ./cmd/egress-relay)
sudo bash deployment/craft-fc/rootfs/build-rootfs.sh \
  --image onyxdotapp/craft-runtime:v5.2.0 \
  --daemon-bin out/guest-daemon --relay-bin out/egress-relay \
  --out out/rootfs
```

Use the Onyx release tag required by your deployment instead of the example tag.
The command makes a root drive with no egress CA. The guest daemon installs the deployment CA at `Init`.
See `../craft-fc/rootfs/README.md` for host requirements, the optional `--ca`, and the drive layout.

| Component | Owner and output |
|---|---|
| Userspace tools and assets | This image, versioned with the Onyx application |
| Guest daemon and Go relay | `microvm/cmd/guest-daemon` and `microvm/cmd/egress-relay` |
| Init, overlays, proxy settings | Existing rootfs converter, producing `rootfs.ext4` and `manifest.json` |
| Deployment egress CA | The host agent sends it with `SetKey`; the guest daemon installs it at `Init` |
| VM creation, identity, mTLS, guest gRPC pass-through | `microvm` host agent, published separately as `craft-fc-host-agent` |
| Kernel, Firecracker, jailer | `craft-fc-artifacts` |

The converter installs supervised services under `/craft-fc`, outside writable overlays.
It configures the daemon on vsock port 52 and the guest proxy on `127.0.0.1:3128`.
Rootfs compatibility comes from its manifest, not a separate runtime protocol file.

The node template work consumes the converter's disk files and manifest, not this OCI image directly.
`.github/workflows/sandbox-rootfs.yml` converts a tag of this image and publishes the files as
`onyxdotapp/craft-fc-artifacts:rootfs-<version>`. The Helm chart copies them to each node
(`craft.hostAgent.rootfs`, see `../craft-fc/rootfs/README.md`).

## Check rootfs conversion

On a Linux host with Docker, Go, and the rootfs build tools installed, run:

```bash
sudo env "PATH=$PATH" bash deployment/craft-runtime/check-rootfs.sh onyxdotapp/craft-runtime:dev
```

The check builds the real guest daemon and relay from `microvm/`.
It creates a loopback registry, then calls the existing rootfs converter with no `--ca`.
It checks the ext4 hash, embedded programs, preserved environment, ports, the CA-free manifest, and the managed-drive layout.
It removes the test registry, rootfs output, and temporary image tag when it exits.
This validates conversion without KVM; it does not test VM boot, mTLS routing, or snapshot restore.

## Verify the image inside Firecracker

The Sandbox Runtime Tests workflow uses an Intel m8i nested-KVM runner with an 80 GB root disk.
Docker Bake builds the runtime and container images in parallel with the pinned
kernel and Firecracker from `Dockerfile.artifacts`. The workflow runs
`check-kvm.sh` with those files on the same runner.
Run this workflow manually to test a specific ref.
The rootfs converter needs space for Docker layers, the exported tree, and the ext4 disk.

For a complete local check on a prepared Linux x86-64 KVM host:

```bash
sudo env "PATH=$PATH" bash deployment/craft-runtime/check-kvm.sh \
  onyxdotapp/craft-runtime:dev /path/to/craft-fc-artifacts/craft-fc
```

The script converts the image, creates scratch/managed disks, and runs daemon,
init, restore, and image-tool checks. It cleans up its own VM files afterward.


Container smoke checks and rootfs conversion do not prove the tools work inside a VM.
Use an x86-64 Linux KVM host for the published image and its 6.18 guest kernel.
Prepare `KVM_IMG_DIR` with `vmlinux`, the converted `rootfs.ext4`, a 1 GiB ext4
`scratch-empty.ext4`, and an empty ext4 `managed-empty.ext4`.
The kernel and Firecracker binary come from `craft-fc-artifacts`.

Keep the image and work directories on the same filesystem; the fixtures hard-link disks.
Use a dedicated work directory, since tests replace their per-VM subdirectories.
Compile the suite from the repository root:

```bash
mkdir -p out
(cd microvm && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 \
  go test -c -tags kvm -o ../out/craft-runtime-kvm.test ./internal/guestd/kvmtest)
sudo env KVM_RUNTIME_IMAGE=1 \
  KVM_FC_BIN=/path/to/firecracker KVM_IMG_DIR=/path/to/kvm-images \
  KVM_WORK_DIR=/var/tmp/craft-runtime-kvm \
  out/craft-runtime-kvm.test -test.v -test.run '^TestRuntimeImageKVM$'
```

`KVM_RUNTIME_IMAGE=1` selects the new image check. Without it, the generic daemon
suite leaves this check disabled so legacy sandbox rootfs fixtures remain usable.
With it enabled, a missing or failing runtime smoke command fails the test.
Interrupted commands retain partial output for diagnosis.
ARM64 Lima runs use a test-only image variant; they do not validate the published x86-64 artifact.

## Skills and user state

Managed content arrives on read-only drives: `/mnt/user-uploads` and `/mnt/spaces`.
Managed drives use `noexec`; invoke scripts through interpreters, such as `node icon.js` or `python script.py`.
The guest daemon puts each skill in `/var/lib/onyx/skills` (`InstallSkill`), owned by root and read-only to the sandbox user.
The rootfs converter makes the mount points, the skills folder and `/home/onyx/workspaces`, the parent of the session directories.
This image does not install skill bundles.

The rootfs converter owns scratch overlays for `/etc`, `/home`, `/root`, `/opt`, `/srv`, `/usr`, `/var`, and `/workspace`.
The template boot makes `/tmp/onyx/tool-results` and `/tmp/onyx/artifacts` on the `/tmp` tmpfs, owned by the sandbox user; the template snapshot keeps them.
It makes the `onyx-browser` user's empty NSS database. The guest daemon adds the proxy CA to it at `Init`.
Browser management and file/session APIs are separate guest-daemon features; this image does not implement them.
The browser service (`/opt/onyx/browser-service`) launches Chrome with Playwright over a pipe, so Chrome opens no DevTools port. In a VM, Chrome runs with its sandbox. In a container, the daemon adds `--no-sandbox`, because a container has no user namespaces.

## Harness-owned operations

Company search and image generation belong to the integrated harness.
The image does not include `onyx-cli`, provider SDKs for those operations, or their credentials.
The harness can reuse Onyx's server-side image-generation tool and file store.
It must transfer reference images from the VM before generation when needed.
It must copy generated images into the session workspace when scripts need local files.
These harness tools and file transfers are integration work, not implemented by this image.

The image creates no `user_library` or fixed `attachments/` directory.
The harness places files needed by commands into the session workspace through the guest file interface.
Published artifacts remain in the file store and do not require a running VM.
The image has no runtime capability manifest; the OCI version label and rootfs manifest identify the build.

## Release versioning

The runtime uses the Onyx application release tag.
Release builds stage application and sandbox images in parallel by digest without tags.
The root drive build starts when the runtime digest is available.
Each audit job uses the same `ods-audit` binary built from the release commit.
The runtime audit scans both images and checks the shared Chrome and npm inventories once on the container.
It applies update deadlines to Chrome.
For Firecracker releases, separate audits check the host agent, guest kernel, Firecracker
and the installed root drive. The `audit-gate` job checks that each selected audit passed.
A failed or skipped required audit blocks release tags for all components.

The runtime publisher runs `check-container.sh` on the audited container digest to verify
the guest daemon's permissions and egress restrictions before it tags either image.
If a publisher fails after the gate passes, rerun failed jobs to reuse the audited digests.
A full rerun can produce new digests that conflict with immutable host agent or root drive tags.

Edge candidates and test runs attempt a Security tab upload only when they reach
the sandbox audit. An application-only tag or a failed runtime build leaves
the previous sandbox report in place. Check the run and commit before using that report.

The upload covers the container, Chrome and npm packages. The runtime audit log includes both image scans.
If the image build fails before the audit, the release workflow still requests a CVE scan.
Manual test runs and cancelled workflows skip this request.
CVE Alerts rebuilds the sandbox images from the selected branch and links to the release run.
Use the individual audit logs for findings on the exact release digests.

Sandbox Runtime Tests runs the VM tests separately. Before tagging the pushed images,
the host agent publisher checks the agent command and disk tools, and the root drive
publisher verifies installation and the installed checksum, then boots the same digest in Firecracker.

Both variants carry the same `app.onyx.sandbox-build` label with the workflow run ID and attempt.
Edge, beta and latest promotions check the pair by digest.
For releases that predate this label, use the workflow from the matching release branch.

Automatic standalone releases and manual promotions use the same GitHub Actions concurrency group.
To recover only the web, backend and model server tags, select `applications_only` in Tag Latest Version or Tag Beta Version.
This leaves both runtime tags unchanged. Run the default promotion once the checked pair is available.

Edge and manual promotions resolve all requested images by digest before they change any tags.
Docker Hub updates one tag at a time. The publisher saves the previous digests and restores the tags it tried to change if a write fails.
Edge requires all ten destination tags to exist before it starts.
If the Git push reports a failure, the publisher reads the remote `edge` tag.
It keeps the new images if the tag moved to the selected commit and restores the old images if the tag stayed at its previous value.
If the tag points elsewhere or GitHub cannot return it, the job fails and leaves the promoted images in place. Check the remote tag before retrying.
After an interrupted first publication, rerun the publisher for that version to complete the pair.
For Firecracker recovery, select a previously published root drive or rebuild from a pinned runtime tag.
The retired OpenCode image lacks the runtime checks that the VM build requires.
