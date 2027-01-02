# Installing the chart

## Helm repository (default)

```bash
helm repo add onyx https://onyx-dot-app.github.io/onyx
helm repo update
helm install onyx onyx/onyx -n onyx --create-namespace -f values.yaml
```

A first install needs these credentials in `values.yaml`. The chart has no
defaults for them:

```yaml
auth:
  userauth:
    enabled: true
    values:
      user_auth_secret: "<random value>"   # openssl rand -hex 32
  objectstorage:
    values:
      s3_aws_access_key_id: "<access key>"
      s3_aws_secret_access_key: "<secret key>"
      rootUser: "<access key>"          # same as s3_aws_access_key_id
      rootPassword: "<secret key>"      # same as s3_aws_secret_access_key
  opensearch:
    values:
      # At least 8 characters: uppercase, lowercase, digit and special character.
      opensearch_admin_password: "<password>"
```

You can use `auth.<section>.existingSecret` instead of inline values.

The bundled Redis, OpenSearch and MinIO do not read that value. If your Secret for
one of them does not have the default name, also set its name for the service:

| Section | Default name | Also set | Keys that the service reads |
| --- | --- | --- | --- |
| `auth.redis` | `onyx-redis` | `redis.redisStandalone.redisSecret.secretName` | `redis_password` |
| `auth.objectstorage` | `onyx-objectstorage` | `minio.existingSecret` | `rootUser`, `rootPassword` |
| `auth.opensearch` | `onyx-opensearch` | the Secret name in `opensearch.extraEnvs` | `opensearch_admin_password` |

Chart tarballs are attached to GitHub releases named `helm/onyx-<version>`, and
`index.yaml` on the `gh-pages` branch points at them. This is an implementation
detail: the repository URL above does not change and `helm repo add`,
`helm search repo` and `helm upgrade` all work as before.

## OCI registry (alternative)

The same chart is published to GHCR:

```bash
helm install onyx oci://ghcr.io/onyx-dot-app/charts/onyx \
  --version 0.16.0 -n onyx --create-namespace -f values.yaml
```

`helm repo add` does not accept `oci://` URLs, so an OCI install needs an
explicit `--version`. There is no `helm repo update` or `helm search repo` for
OCI and no helm command that lists the available versions. Read them from the
`helm/onyx-<version>` [releases](https://github.com/onyx-dot-app/onyx/releases)
or from the Helm repository index:

```bash
helm search repo onyx/onyx --versions   # needs `helm repo add` from above
```

To inspect one version before installing it:

```bash
helm show chart oci://ghcr.io/onyx-dot-app/charts/onyx --version 0.16.0
```

Both channels ship identical bytes from the same build. Use the Helm repository
unless you specifically need OCI.

# Upgrades

Before you upgrade, read [MIGRATION.md](./MIGRATION.md).

## Upgrades from 0.4.x

The 0.5.0 release dropped the bundled Vespa subchart. Onyx no longer uses Vespa.

Other 0.5.0 changes:

* **Redis** — the chart now bundles the `redis-operator` subchart alongside the
  `redis` subchart. The operator installs the CRD that the Redis CR binds to,
  so `helm install` works on a clean cluster without a separate CRD step.
* **PostgreSQL** — a CloudNativePG `Cluster` CR is now rendered from
  `templates/postgres-cluster.yaml`, so `helm install` provisions postgres
  out of the box. The Cluster is named `<release>-pg` (service:
  `<release>-pg-rw`). Set `postgresql.enabled: false` and override
  `configMap.POSTGRES_HOST` if you use an external database (RDS, etc.).
* **REDIS_HOST** — the configmap no longer appends `-master` to the redis
  service name. If you previously overrode `REDIS_HOST` or had clients that
  hard-coded the `-master` suffix, update them to point at the
  redis-operator standalone service.
* **CNPG CRDs** — copied into the `onyx-cnpg-crds` subchart
  (`charts/onyx-cnpg-crds/crds/cnpg-crds.yaml`) so Helm pre-installs them
  before templates. The subchart's own CRD template is disabled
  (`postgresql.crds.create: false`). Run `scripts/check-cnpg-crds.sh` after
  bumping the CNPG subchart version to verify the copy is in sync.
* **Pre-delete hook** — a cleanup Job (`templates/pre-delete-cleanup.yaml`)
  deletes this release's CNPG Cluster and Redis CRs, by name, before
  `helm uninstall` tears down the operators. This makes sure finalizers are
  processed and namespace cleanup completes promptly. Set
  `postgresql.cluster.retainOnUninstall: true` to keep the CNPG Cluster and
  its PVCs instead. The operator is still removed, so the kept Cluster has no
  controller: reinstall with the same release name to adopt it, or delete it
  and clear its finalizers (see the comment in `values.yaml`).

# Dependency updates (when subchart versions are bumped)
* If updating subcharts, you need to run this before committing!
* cd charts/onyx
* helm dependency update .

# Prerequisites

## Redis operator (automatic with bundled Redis)

When `redis.enabled: true` (the chart default), the chart bundles and automatically
installs the `redis-operator` subchart alongside the `redis` subchart. The operator
provides the CRD that the Redis CR binds to, so `helm install` works on a clean
cluster without manual preparation.

**No separate pre-install step is needed** — the chart handles the redis-operator
CRD and controller automatically as part of `helm install onyx onyx/onyx`.

If you don't want the bundled Redis (recommended for production environments using
managed Redis like AWS ElastiCache), see [Using an external Redis](#using-an-external-redis)
below and set `redis.enabled: false` to skip the operator entirely.

## Chat sandboxes on Kubernetes

Chat sandbox tools run each user sandbox as a Firecracker microVM on KVM nodes,
or as a harness sandbox pod (`harnessSandbox`). `craft.sandboxRuntime` selects
the runtime; see [Firecracker runtime](#firecracker-runtime).

Onyx Craft is removed. The chart fails to render when `configMap.ENABLE_CRAFT`
is `"true"`. Remove the value from your values file. Nothing replaces it.

### Sandbox runtime and network enforcement

The default sandbox uses the cluster's default runtime and installs iptables
rules before any workload starts. You can select a cluster-provided RuntimeClass:

```yaml
harnessSandbox:
  runtimeClassName: your-runtime
sandboxPod:
  netAdminLockdown: true
```

The cluster administrator must configure the runtime and compatible nodes.
Runtime selection does not replace network restrictions. Test the chosen runtime
with chat sandboxes. The current sandbox image uses nft-based iptables. With gVisor
release-20261005.0 in its default configuration, firewall bootstrap fails with
`Protocol not supported`. That tested configuration needs external network
enforcement with lockdown disabled. Other firewall backends or runtime settings
need separate validation.
These settings apply to newly created sandbox pods after a Helm upgrade.

For clusters that prohibit `NET_ADMIN`, set `sandboxPod.netAdminLockdown: false`
only when the cluster enforces equivalent network restrictions from pod creation.
This removes `NET_ADMIN` from `sandbox-init` and skips firewall commands and
verification. CA installation still runs as root. This setting alone does not
make the pod compatible with policies that prohibit root init containers.
Use a sandbox image built with this option; older images still run iptables.

In this mode, the chart's policies allow only the proxy endpoint. A separate DNS
policy excludes pods created with lockdown disabled, including after Helm upgrades.
This also applies to `craft.dnsExtraCIDRs`. The backend supplies the proxy address
through pod `hostAliases`. Proxy environment variables, CA
trust, destination checks, and approval handling remain active.

The operator must use a CNI that enforces NetworkPolicy before workload startup.
Other policies must not grant broader access. Verify IPv4 and IPv6 restrictions,
including internal services, node addresses, and cloud metadata. Standard
NetworkPolicy has node-traffic exceptions; additional cluster controls may be
needed. A rendered policy cannot prove enforcement. Test direct connections with
proxy variables removed, and confirm approved requests still work through the
proxy. Do not disable lockdown solely because a sandboxed runtime is selected.

The proxy also needs cluster access to the Kubernetes API, DNS, and Onyx services.
Some CNIs exclude cluster destinations from IP-range rules; see
[Cilium CIDR policies](https://docs.cilium.io/en/latest/security/policy/layer3/#cidr-based).
Configure explicit proxy access for these destinations when required by the CNI.
Keep those rules scoped to the proxy pods.

Docker deployments retain mandatory iptables enforcement. The bootstrap rejects
disabling lockdown in Docker entrypoint mode.

### Check your nodes for Firecracker

Onyx runs chat sandboxes as Firecracker microVMs on KVM sandbox nodes. The preflight
check (`craft.firecrackerPreflight.enabled`, on by default) shows which nodes
can run them.

The chart adds a DaemonSet, `<release>-craft-fc-preflight`, in the
release namespace. It puts one pod on each node that matches
`sandboxPod.nodeSelector` and `sandboxPod.tolerations`. It does not use
`sandboxPod.runtimeClassName`, because gVisor and Kata hide `/dev/kvm`.

Each pod runs the checks once at start, then stays idle. Read the results:

```bash
kubectl logs -n <release-namespace> --prefix --tail=-1 \
  -l app.kubernetes.io/component=craft-fc-preflight,app.kubernetes.io/instance=<release>
```

The first line names the node. Each check line starts with `PASS`, `WARN` or
`FAIL`. The last line of each pod is `RESULT: PASS (<N> warnings)` or
`RESULT: FAIL (<N> failed, <M> warnings)`. A failed check does not make the
pod unready, so `helm upgrade --wait` does not stop.

| Check | Pass condition | Fix if it fails |
|---|---|---|
| `kvm` | `/dev/kvm` exists and opens read-write | Use a metal instance, or enable nested virtualization on the node pool |
| `cpu-vendor` | `GenuineIntel` | Use an Intel instance type |
| `cpu-vmx` | The `vmx` CPU flag is present | Enable nested virtualization |
| `cgroup` | cgroup v2 | Use a node image with the unified cgroup hierarchy |
| `kernel` | 5.10, 6.1 or 6.18 (WARN only) | Use AL2023 with kernel 6.18 |
| `max-map-count` | `vm.max_map_count` >= 1048576 | Set the sysctl on the node pool |
| `filesystem` | `scratchHostPath` is writable and has reflink (WARN without reflink) | Free space or fix permissions. Without reflink (for example ext4), the host agent makes a sparse XFS loop store, which needs the loop driver and XFS in the node kernel. An XFS disk with reflink is faster |
| `free-disk` | At least `minFreeDiskGi` free (WARN only) | Use a larger root disk |

The filesystem and disk checks run in `scratchHostPath`
(default: `craft.hostAgent.dataDir`, `/var/lib/craft-fc`). The chart creates
this directory on the node.

The pod is privileged by default. A non-privileged container cannot open
`/dev/kvm`, because the container device cgroup blocks it. If the cluster runs
a KVM device plugin, set its resource name to run the pod without privilege:

```yaml
craft:
  firecrackerPreflight:
    kvmDeviceResource: devices.kubevirt.io/kvm
```

#### Upgrade preflight on nodes that use a private registry

Starting with chart 0.15.7, preflight defaults to
`onyxdotapp/craft-runtime:<Onyx version>-container` and `global.pullPolicy`.
Preflight can run as privileged root. It uses its own image settings and
ignores sandbox pod overrides.

Before upgrading, mirror the runtime container for your Onyx version. If
you used `configMap.SANDBOX_CONTAINER_IMAGE` for preflight, set
`craft.firecrackerPreflight.image` to the full trusted mirror reference.
Move `configMap.SANDBOX_IMAGE_PULL_POLICY` to
`craft.firecrackerPreflight.pullPolicy`. This example uses Onyx v6.0.0.

```yaml
craft:
  firecrackerPreflight:
    image: registry.example.com/onyxdotapp/craft-runtime:v6.0.0-container
    pullPolicy: Always
```

Update the tag on each upgrade. If the mirror requires credentials, create a
pull Secret in the release namespace and reference it in `imagePullSecrets`.
A custom image must provide a POSIX shell, awk, grep and GNU coreutils
(`cp --reflink`, `stat -f`, `mktemp`).

After upgrading, check the preflight DaemonSet's image and pull policy.
Verify that each eligible KVM node has a running pod and that the logs
above show `RESULT: PASS` for each node. If a pod reports `ImagePullBackOff`,
check the mirror tag and pull Secret. To remove the DaemonSet after the
check, set `craft.firecrackerPreflight.enabled: false` and upgrade.

### Firecracker runtime

`craft.sandboxRuntime` selects how chat sandboxes run: `auto` (default),
`firecracker`, `pod` or `off`. It mirrors the Terraform `craft_sandbox_runtime`
of the sandbox node pool. With `auto`, a sandbox uses Firecracker while a KVM
node serves the template, and a harness sandbox pod otherwise.

With `firecracker`, the chart:

- sets `SANDBOX_RUNTIME=firecracker` for the backend and sandbox-proxy;
- deploys the host agent (`onyxdotapp/craft-fc-host-agent`), a privileged
  DaemonSet with `hostPID` and `/dev/kvm`, on the sandbox nodes that have the
  label `onyx.app/kvm=true`. The agent and the preflight tolerate the taint
  `onyx.app/kvm=true:NoSchedule` that Terraform puts on these nodes. Harness
  sandbox pods do not, so they need a sandbox node pool without that taint.
  The chart refuses `harnessSandbox.tolerations` (or the
  `sandboxPod.tolerations` they fall back to) that tolerate it;
- puts the agent in its own namespace (`craft.hostAgent.namespace`) with Pod
  Security `privileged`;
- adds a headless Service for the agent port (7443);
- lets only the agent clients (api_server, heavy and scheduled-tasks workers)
  reach the agent port, and lets the agent pods reach the sandbox-proxy relay
  mTLS port (see "Relay mTLS certificates");
- gives the agent `POD_IP`, so the agent registers `<pod IP>:7443` with its
  node key (`craft.hostAgent.advertiseAddress` overrides it);
- lets the agent move session saves over plain HTTP (`--transfer-allow-http`)
  only when the file store is the bundled in-cluster object store
  (`objectStore` or `minio` enabled, `FILE_STORE_BACKEND` `s3`). That traffic
  stays inside the cluster. With an external store, the agent accepts only
  HTTPS presigned URLs;
- sets the bundled store's `S3_ENDPOINT_URL` to its FQDN
  (`<service>.<namespace>.svc.<global.clusterDomain>`), because the agent
  resolves the presigned URL host from its own namespace.

#### Versions

The agent image and the root drive follow the Onyx release tag:
`global.version`, without a `-dev` suffix. Set `global.version` to a release
tag from v6.0.0 on, for example `v6.0.0`. The chart refuses `latest`, `edge` and `beta`,
because no root drive is published for a floating tag.

| Value | Default |
|---|---|
| `craft.hostAgent.image.tag` | the release tag |
| `craft.hostAgent.rootfs.version` | the release tag |
| `craft.hostAgent.rootfs.image.tag` | `rootfs-<rootfs.version>` |
| `configMap.SANDBOX_FC_TEMPLATE` | `<rootfs.version>` |

`rootfs.version` is the tag of the `craft-runtime` image that the root drive
was built from. Harness sessions use the node template of that tag
(`SANDBOX_FC_TEMPLATE`). Change `rootfs.version` to move the drive and the
template together. If you set `rootfs.image.tag`, also set
`configMap.SANDBOX_FC_TEMPLATE` to the source image tag of that drive.

#### mTLS certificates

The agents and their clients use mutual TLS. By default the chart makes one
CA, an agent certificate and a client certificate (valid 10 years):

- `<release>-craft-fc-host-agent-tls` in the agent namespace: the agent
  certificate (`tls.crt`, `tls.key`) and the CA (`ca.crt`).
- `<release>-craft-fc-host-agent-client-tls` in the release namespace: the
  client certificate and the CA.

The agent certificate has the DNS names
`<release>-craft-fc-host-agent.<agent namespace>.svc` (and `.svc.cluster.local`),
and the clients verify the first one
(`SANDBOX_FC_AGENT_TLS_SERVER_NAME`). If you set
`craft.hostAgent.client.tlsServerName`, the chart adds it to the certificate.

On `helm upgrade`, the chart reads the two Secrets (Helm `lookup`) and keeps
the certificates. It makes a new set when a Secret is gone, the two CAs differ,
the DNS names change, or the set is in its last 30 days. To rotate, delete both
Secrets and run `helm upgrade`. The agent loads new files without a restart.
The api_server and the heavy and scheduled-tasks workers load the client
certificate once, so a new set also restarts them (pod annotation
`onyx.app/craft-fc-cert-revision`). `helm template` and Argo CD render without
cluster access, so `lookup` finds nothing and each render makes a new set. Use
your own Secrets there.

To use your own PKI (for example cert-manager), set both Secrets:

- `craft.hostAgent.tls.existingSecret`, in the agent namespace: the agent
  certificate (`tls.crt`, `tls.key`) and the CA of the client certificates
  (`ca.crt`). Until the Secret exists, the agent pods stay in
  `ContainerCreating`.
- `craft.hostAgent.client.existingSecret`, in the release namespace: the
  client certificate (`tls.crt`, `tls.key`) and the CA of the agent
  certificates (`ca.crt`).

The chart mounts the client Secret in the api_server, heavy and scheduled-tasks
pods and sets `SANDBOX_FC_AGENT_CLIENT_CERT_PATH`,
`SANDBOX_FC_AGENT_CLIENT_KEY_PATH` and `SANDBOX_FC_AGENT_CA_PATH`. The clients
dial agent pod IPs. If your agent certificates do not carry the pod IPs, set
`craft.hostAgent.client.tlsServerName` to a DNS name in the agent certificate.
With chart-made certificates, the agents accept only the chart's client
certificate (one CA signs both sides). With your own PKI, set
`craft.hostAgent.clientAllowedSans` to the SANs of your client certificates, so
that an agent certificate from the same CA cannot call the other agents.

```yaml
global:
  version: "v6.0.0"
craft:
  sandboxRuntime: firecracker
auth:
  sandboxNodeRegistration:
    enabled: true
    values:
      sandbox_node_registration_secret: "<random value>"
```

The value must be at least 32 characters (for example `openssl rand -hex 32`).
The chart copies `sandbox_node_registration_secret` into the agent namespace.
If you change `auth.sandboxNodeRegistration.secretKeys`, the copy uses the same
key. If `auth.sandboxNodeRegistration` uses `existingSecret`, create the same
Secret (with the same key) in the agent namespace too and set
`craft.hostAgent.registrationExistingSecret`.

For a private agent image, create the pull Secret in the agent namespace and
set `craft.hostAgent.imagePullSecrets`. The release `imagePullSecrets` are not
used there, because Secrets are namespaced.
To manage the agent namespace yourself, set `craft.hostAgent.createNamespace:
false` and give the namespace the label
`pod-security.kubernetes.io/enforce: privileged`.
The agent data dir (`craft.hostAgent.dataDir`, default `/var/lib/craft-fc`)
needs reflink. On XFS with reflink (for example the AL2023 root on EKS, or an
XFS data disk, `mkfs.xfs -m reflink=1`) the agent uses it directly; this is
the fastest. On other file systems (the ext4 roots of GKE COS and AKS Ubuntu)
the agent makes a sparse XFS image `<dataDir>/.craft-fc-store.img` and mounts
it at the data dir on a loop device. The node kernel needs the loop driver and
XFS. A new image takes the free disk space less 1/5 of the disk (20 GiB to
4 TiB); set `craft.hostAgent.loopStore.sizeGiB` to choose the size. An existing
image keeps its size. To refuse a data dir without reflink, add
`--loop-store=off` to `craft.hostAgent.extraArgs`. The preflight checks the
data dir by default.

To scrape the agent metrics, set `craft.hostAgent.metrics.enabled: true`
(port `craft.hostAgent.metrics.port`, default 9464). With
`monitoring.serviceMonitors.enabled: true`, the chart also makes a
ServiceMonitor in the agent namespace. Auth follows the API server `/metrics`:
with `auth.metricsAuth.enabled`, the agent requires the same bearer token and
the ServiceMonitor sends it. The chart copies `auth.metricsAuth.values` into
the agent namespace, because Secrets are namespaced. If `auth.metricsAuth`
uses `existingSecret`, create a Secret with the same key in the agent
namespace and set `craft.hostAgent.metrics.authExistingSecret`. With
`configMap.DISABLE_METRICS_AUTH: "true"` the agent has no auth. With neither,
every scrape gets 401. The NetworkPolicy lets only Prometheus Operator pods
(`app.kubernetes.io/name: prometheus`) in the release namespace reach the
port. If Prometheus runs in another namespace, set
`craft.hostAgent.metrics.networkPolicyFrom`. The agent writes each VM's serial console and Firecracker log to its
stdout as JSON lines (`kind=guest_log`), and an audit line for every API call
to stderr (`kind=audit`), so the cluster log pipeline collects both.

With the agent metrics on, `monitoring.grafana.dashboards.enabled: true` also
deploys the "Onyx Craft Firecracker Host Agent" dashboard, and
`monitoring.prometheusRules.enabled: true` deploys its alert rules (a
PrometheusRule in the release namespace; set `monitoring.prometheusRules.labels`
to match your Prometheus `ruleSelector`). The thresholds in
`craft.hostAgent.alerts` are proposed defaults. `CraftFcHostAgentPodsMissing`
needs kube-state-metrics. The dashboard and the rules need the agent series:
set `monitoring.serviceMonitors.enabled: true` (with
`monitoring.serviceMonitors.labels` that match your Prometheus
`serviceMonitorSelector`), unless another scrape configuration collects the
agent metrics. For another scrape configuration, set `craft.hostAgent.metrics.job`
to its `job` label. Each alert links to
`craft.hostAgent.alerts.runbookUrl#<alert name in lower case>`; the default is
the Firecracker operations page on docs.onyx.app (source:
`microvm/RUNBOOKS.md`). Set `runbookUrl` to your own copy if your on-call
team cannot reach docs.onyx.app.

#### Relay mTLS certificates

The agent egress relays reach sandbox-proxy over mutual TLS on a separate
port (`craft.hostAgent.relayTls.port`, default 8443). The proxy hands each
verified connection to its plain port and still checks the signed token. Pod
sandboxes keep the plain port (8080), and only the agent pods may reach 8443
(NetworkPolicy). 8080 stays open to the agent pods, so that agents that have
not rolled keep egress during an upgrade. If the handshake fails, the relay closes the VM connection;
it never falls back to plain TCP. By default the chart makes a second CA
(apart from the agent set), a proxy certificate and a relay certificate:

- `<release>-sandbox-proxy-relay-tls` in the release namespace: the proxy
  certificate and the relay CA. Its DNS names are
  `craft.hostAgent.relayTls.serverName` (default: the sandbox-proxy host),
  `<release>-sandbox-proxy.<namespace>.svc` and `.svc.cluster.local`.
- `<release>-craft-fc-host-agent-relay-tls` in the agent namespace: the relay
  certificate (`<release>-craft-fc-relay.<agent namespace>.svc`) and the CA.

The proxy accepts only that relay name
(`craft.hostAgent.relayTls.clientAllowedSans` overrides it). Renewal and
`lookup` work as for the agent set. A new set restarts sandbox-proxy (pod
annotation `onyx.app/craft-fc-relay-cert-revision`). The agents and the proxy
also reload the files on the next connection after they change, so rotated
`existingSecret` files need no restart. With your own PKI, set both
`craft.hostAgent.relayTls.existingSecret` (agent namespace: relay certificate,
CA of the proxy certificate) and `craft.hostAgent.relayTls.proxyExistingSecret`
(release namespace: proxy certificate, CA of the relay certificates).
`craft.hostAgent.relayTls.enabled: false` sends the signed tokens to the
plain port, as before.

## Using an external Redis

To point Onyx at an externally-managed Redis (e.g. AWS ElastiCache) and skip
the bundled Redis + operator entirely:

```yaml
redis:
  enabled: false

configMap:
  # Override the chart-computed REDIS_HOST. Use the cluster/primary endpoint
  # from your managed Redis. Avoid underscores — they are invalid in K8s DNS
  # labels and look identical to a hung service.
  REDIS_HOST: "<elasticache-primary-endpoint>"
  REDIS_PORT: "6379"

# Enables verified TLS and mounts the Redis server CA into all Redis clients,
# including the sandbox proxy.
redisTls:
  enabled: true
  caConfigMapName: "elasticache-ca"
  caKey: ca.crt

auth:
  redis:
    enabled: true
    # Pre-create a Secret in the release namespace holding the Redis password
    # under the key `redis_password`.
    existingSecret: "elasticache-auth-secret"
    secretKeys:
      REDIS_PASSWORD: redis_password
```

## Sourcing secrets from an external secret manager (ESO)

The chart can render an `ExternalSecret` CR that has [External Secrets
Operator](https://external-secrets.io/) materialize a single Kubernetes Secret
from an upstream provider (AWS Secrets Manager, GCP Secret Manager, Vault,
etc.). All `auth.*` sections then read their per-section keys from that
materialized Secret, and any loose env-var secrets are projected into pods
via `envFrom`.

**Prerequisite:** the chart does *not* install ESO. Install it separately and
create a `SecretStore` or `ClusterSecretStore` (e.g. `aws-secrets-manager`)
before enabling `externalSecret`. See https://external-secrets.io/ for setup.

The upstream secret should be a JSON object whose top-level keys map 1:1 to
the keys the chart expects in the materialized Secret (the union of every
`auth.<section>.secretKeys` value plus any loose env-var names you project via
`extraEnvFromSecret`).

```yaml
externalSecret:
  enabled: true
  # Identifier of the upstream secret (e.g. AWS Secrets Manager secret name).
  refPath: "onyx/<customer>/app-secrets"
  # Name of the materialized k8s Secret. Point auth.*.existingSecret here.
  secretName: onyx-app-secrets
  secretStoreRef:
    name: aws-secrets-manager
    kind: ClusterSecretStore
  refreshInterval: 1h

# Inject every key from onyx-app-secrets as an env var on backend pods.
# Use for secrets that today live as plaintext in `configMap:` blocks.
extraEnvFromSecret: onyx-app-secrets

auth:
  postgresql:
    existingSecret: onyx-app-secrets
    secretKeys:
      POSTGRES_USER: postgres_user
      POSTGRES_PASSWORD: postgres_password
  redis:
    existingSecret: onyx-app-secrets
    secretKeys:
      REDIS_PASSWORD: redis_password
  # ...repeat for any other auth section that should read from the shared Secret.
```

When `externalSecret.enabled: false` (the default) the chart renders exactly
as before — no `ExternalSecret` CR is created and `envFrom` is unchanged.

### First-install reconciliation window

The Helm release renders both the `ExternalSecret` CR and the Deployments that
reference the materialized Secret in the same apply. ESO reconciles the CR
asynchronously, typically within a few seconds. During that brief window,
backend pods will be in `CreateContainerConfigError` because their
`envFrom: secretRef` references a Secret that does not yet exist. The kubelet
retries pod creation automatically; once ESO materializes the Secret, pods
transition to `Running` without manual intervention.

We intentionally leave the `secretRef` non-optional. Marking it optional would
allow pods to boot with empty env vars and fail later in a way that is harder
to diagnose; the brief `CreateContainerConfigError` is the clearer failure
mode if anything is misconfigured (wrong SM path, missing IRSA permissions,
missing keys in the upstream blob).

If you need pods to be `Ready` before traffic is routed, rely on the existing
readiness probes — they will not pass until the env vars are present.

### Web server and model server pods

The web server and the model servers do not get the credentials that only the
backend uses: Postgres, Redis, object storage, OpenSearch, SMTP, `auth.oauth`
and `auth.userauth`. Other entries that you add under `auth` still become env
vars on these pods.

`indexing-model-deployment` and `inference-model-deployment` also do **not**
consume `extraEnvFromSecret`. The web server does, so the Secret that you name
there reaches it.

If a custom image needs one of these values, set it in the `extraEnv` of the
component (`webserver`, `inferenceCapability` or `indexCapability`) with a
`secretKeyRef`.

# Values that come from docker-compose (do not copy them)

The Onyx docker-compose stack uses service-name hostnames like `api_server`,
`inference_model_server`, and `cache`. Those names contain underscores, which
are **invalid in Kubernetes DNS labels** — DNS lookups for them will fail and
the symptom is often a blank login page or `TypeError: fetch failed` in web
pod logs.

The chart computes correct K8s service hostnames for you. If you are
adapting an `.env` file from docker-compose, **remove** these keys from your
Helm `configMap:` and let the chart fill them in:

| Key | Don't set to (docker-compose) | Chart-computed default |
| --- | --- | --- |
| `REDIS_HOST` | `cache` | `redis.redisStandalone.name | default <release>` |
| `INTERNAL_URL` | `http://api_server:8080` | `http://<release>-api-service:8080` |
| `API_SERVER_HOST` | `api_server` | computed |
| `MODEL_SERVER_HOST` | `inference_model_server` | `<release>-inference-model-service` |
| `INDEXING_MODEL_SERVER_HOST` | `indexing_model_server` | `<release>-indexing-model-service` |

Other docker-compose-style values you should set deliberately:

* `DOMAIN` should be your public hostname (e.g. `onyx.example.com`), not
  `localhost`. It affects cookies and CORS.
* `WEB_DOMAIN` should be the full origin (e.g. `https://onyx.example.com`).
  Watch for typos like `hhttps://...`; they silently break email links and
  OAuth redirects.

# Local testing

> This section covers chart-maintainer testing; for the local-kind sandbox developer workflow, see [dev/README.md](dev/README.md).

## One time setup
* brew install kind
* Ensure you have no config at ~/.kube/config
* kind create cluster
* mv ~/.kube/config ~/.kube/kind-config

## Automated install and test with ct
* export KUBECONFIG=~/.kube/kind-config
* kubectl config use-context kind-kind
* from source root run the following. This does a very basic test against the web server
  * ct install --all --helm-extra-set-args="--set=nginx.enabled=false" --debug --config ct.yaml

## Output template to file and inspect
* cd charts/onyx
* helm template test-output . -f ci/ct-values.yaml > test-output.yaml

## Test the entire cluster manually
* cd charts/onyx
* helm install onyx . -n onyx --create-namespace -f ci/ct-values.yaml --set auth.userauth.enabled=true
  * `ci/ct-values.yaml` has test credentials and runs the `edge` images. Do not use it in production.
* kubectl -n onyx port-forward service/onyx-nginx 8080:80
  * this will forward the local port 8080 to the installed chart for you to run tests, etc.
* When you are finished
  * helm uninstall onyx -n onyx
  * The object store PVC stays after the uninstall. Delete it if you do not need the files.

## Run as non-root user
By default, some onyx containers run as root. If you'd like to explicitly run the onyx containers as a non-root user, update the values.yaml file for the following components:
  * `celery_shared`, `api`, `webserver`, `indexCapability`, `inferenceCapability`
    ```yaml
    securityContext:
      runAsNonRoot: true
      runAsUser: 1001
    ```

## Resourcing
In the helm charts, we have resource suggestions for all Onyx-owned components. 
These are simply initial suggestions, and may need to be tuned for your specific use case.

Please talk to us in Slack if you have any questions!

## Autoscaling options
The chart renders Kubernetes HorizontalPodAutoscalers by default. To keep this behavior, leave
`autoscaling.engine` as `hpa` and adjust the per-component `autoscaling.*` values as needed.

If you would like to use KEDA ScaledObjects instead:

1. Install and manage the KEDA operator in your cluster yourself (for example via the official KEDA Helm chart). KEDA is no longer packaged as a dependency of the Onyx chart.
2. Set `autoscaling.engine: keda` in your `values.yaml` and enable autoscaling for the components you want to scale.

When `autoscaling.engine` is set to `keda`, the chart will render the existing ScaledObject templates; otherwise HPAs will be rendered.
