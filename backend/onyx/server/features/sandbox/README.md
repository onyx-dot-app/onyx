# Onyx Sandbox System

This directory holds the sandboxes that chat's agent harness runs commands in.
`.agents/feature-map/components/craft-sandboxes.md` describes the parts and how
they connect.

## Local Development

Sandbox development uses a local kind cluster. See [Sandbox local Kubernetes development](../../../../../../deployment/helm/dev/README.md). One-shot setup: `make craft-up`.
For the Docker backend, see [docker/README.md](docker/README.md).

## Layout

- `harness_base.py`, `daemon_harness.py`: the `HarnessSandbox` interface and
  its implementation over the guest daemon.
- `harness_factory.py`, `harness_selection.py`: pick Firecracker or the
  container backend for each sandbox.
- `firecracker/`: Firecracker microVM sandboxes.
- `container/`: container sandboxes, as Kubernetes pods
  (`SANDBOX_BACKEND=kubernetes`) or Docker containers (`SANDBOX_BACKEND=docker`).
- `kubernetes/pods.py`, `docker/containers.py`: pod and container steps that the
  container backend uses.
- `snapshot_manager.py`: deletes the snapshot blobs that Craft stored in the
  file store, when a user is deleted.
- `image/`: files that the `craft-runtime` image in
  `deployment/craft-runtime/` copies (see "Image files").

## IPv6-only clusters

Sandboxes keep IPv4 listeners by default. Use these Helm values for an IPv6-only cluster:

```yaml
sandboxProxy:
  listenHost: "::"
  allowGlobalClients: true
  egressAllowIPv6: true
  # Replace these example ranges with all your internal network ranges.
  internalCIDRs:
    - "10.0.0.0/8"
    - "2001:db8:100::/56"
    - "2001:db8:200::/108"
sandboxPod:
  listenHost: "::"
```

The proxy and daemon listeners serve IPv6 only with these settings. Do not use them for IPv4 sandbox clients.

Enable `allowGlobalClients` only when NetworkPolicy restricts proxy ingress to authorized cluster workloads.
Global IPv6 pod addresses otherwise trigger mitmproxy's global-client restriction. The proxy still requires a known sandbox identity.

Set `internalCIDRs` to all internal VPC, pod, Service, and node ranges, including globally routable IPv6 ranges.
The chart requires this list when IPv6 egress, global clients, or an IPv6 proxy listener is enabled.
The proxy also checks it at startup when global clients or an IPv6 listener is enabled.
The proxy rejects invalid CIDRs at startup.

HTTP requests and CONNECT tunnels use the same destination policy: only public addresses outside these ranges are allowed.
The exact `ONYX_SERVER_URL` host and port form an internal destination exception.
MCP servers also permit their exact scheme, host, and port for users with access.
The tenant’s SSRF Protection setting still applies to every resolved address.
Raw TCP forwarding is disabled; CONNECT does not bypass HTTP path, credential, or action checks.
The proxy must have a network route and network-policy access to these servers.
Standard NAT64 addresses with embedded private IPv4 destinations are also blocked.

Configure these settings through Helm. The chart supplies `SANDBOX_PROXY_LISTEN_HOST`,
`SANDBOX_PROXY_ALLOW_GLOBAL_CLIENTS`, and `SANDBOX_LISTEN_HOST` to the relevant containers.
`SANDBOX_LISTEN_HOST` controls the guest daemon listener.
All listen hosts default to `0.0.0.0`.
Global clients remain blocked by default. `egressAllowIPv6` controls the proxy's NetworkPolicy; it does not change its listener.
`SANDBOX_PROXY_INTERNAL_CIDRS` supplies comma-separated internal ranges.

The firewall resolves the proxy before lockdown. It prefers IPv4 and accepts IPv6 when no IPv4 address exists.
Both OUTPUT chains keep a DROP policy and permit loopback and established connections.
Only the proxy address family permits new TCP connections to its port.
IPv6 also permits neighbor solicitations and advertisements with hop limit 255. This lets pods reach the proxy with an empty neighbor cache.

### IPv6-only Docker sandboxes

IPv4 remains the default. Use Docker Engine 28 or later for an IPv6-only sandbox bridge.
Before the first sandbox install, create the external bridge:

```sh
docker network create --ipv4=false --ipv6 --subnet fd42:6f6e:7978::/64 onyx_craft_sandbox
```

Set these values in the Compose `.env` file:

```dotenv
ONYX_SERVER_URL=http://api_server:8080
SANDBOX_PROXY_LISTEN_HOST=::
SANDBOX_PROXY_INTERNAL_CIDRS=fd42:6f6e:7978::/64
```

Add all your internal VPC, host, and Docker ranges to `SANDBOX_PROXY_INTERNAL_CIDRS`.
The example covers only the new sandbox bridge. The proxy requires a CIDR list for IPv6 listeners.
Use the normal sandbox Compose overlay. It reuses the external bridge.
Docker networks are immutable; migrate an existing deployment only after draining its sandboxes.

The API and databases keep their existing Compose network. Set `ONYX_SERVER_URL` to `http://api_server:8080`, or your public reverse proxy API base.
The proxy reaches that endpoint through the same exact host and port exception. Sandboxes remain attached only to their dedicated bridge.

ULA clients work with the default global-client restriction. For globally routable sandbox addresses,
set `SANDBOX_PROXY_ALLOW_GLOBAL_CLIENTS=true` only when host firewall rules restrict proxy ingress.
Known sandbox identity, destination validation, and both firewall chains remain required.
IPv6 internet access also requires working routing on the Docker host.

## Image files

`image/` holds the files that the `craft-runtime` image
(`deployment/craft-runtime/Dockerfile`) copies:

- `install-browser.sh`: installs the pinned Chrome for Testing.
- `firewall-init.sh`: the egress lockdown of container sandboxes.
- `templates/pptx/`: presentation templates, copied to `/workspace/templates/pptx/`.

### Browser runtime

`image/install-browser.sh` pins Chrome for Testing and verifies the archive hash
for amd64 or arm64. Update the version and both hashes together. The browser
lives at `/opt/chrome/chrome`; Debian supplies its shared libraries.
The build checks the installed version and writes `/opt/chrome/browser.cdx.json`.

ODS scans the explicit inventory with Grype alongside the image's OSV scan.
Both scanners use the same reports, advisory exceptions, and CVE alert workflow.
Critical findings and scanner errors block publication of the `craft-runtime` image.

Update deadlines use separate state at `s3://onyx-internal-tools/audit/updates.json`.
Routine updates warn immediately, alert after 24 hours, and block after 72 hours.
The deadline starts at the first observed newer release. Later releases do not reset it.
Emergency minimum versions block immediately. CVE Tracking owns release observation
and the policy object. Its optional `minimum` input can raise Chrome's minimum.
A failed upstream lookup leaves recorded deadlines intact. Stale observations alert.
PR audits scan vulnerabilities without update-policy access. Deployment audits also enforce freshness.
Missing policy fails deployment; missing required inventory fails every audit.

The deployment audit gate scans the `os` stage of the `craft-runtime` image
(`docker buildx bake -f deployment/craft-runtime/docker-bake.hcl --load os`).
A failure there does not block the other images. It dispatches CVE Alerts.
CVE collection disables freshness checks and still collects vulnerabilities.

The updater uses the shared task-PR workflow for main and four supported release lines.
The shared workflow owns script execution and PR publication.
The browser validator accepts only a version increase and both checksum changes.
Branches run independently. Identical output does not push another commit.
On main, native rendering, screenshot, and vulnerability checks run on both architectures.
Release PRs use their target branch’s checks. Backport the audit tooling and rendering
checks before merging release-branch pin updates.
The updater opens PRs for the normal review and merge process.

Run the policy and publication tests from the repository root:

```bash
(cd tools/ods && go test ./internal/audit ./internal/auditcmd)
uv run python -m unittest discover -s .github/scripts -p test_base_image_ref.py -v
uv run python -m unittest discover -s .github/scripts -p test_browser_update_pr.py -v
```
