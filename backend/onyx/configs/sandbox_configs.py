import logging
import math
import os
from enum import Enum

from shared_configs.configs import MULTI_TENANT

_logger = logging.getLogger(__name__)


def _env_number[N: (int, float)](
    name: str, raw: str | None, default: N, kind: type[N]
) -> N:
    """An optional numeric setting (`raw`, the value of env `name`); a bad
    value logs and uses the default, so it cannot break imports."""
    raw = (raw or "").strip()
    if not raw:
        return default
    try:
        value = kind(raw)
    except ValueError:
        value = None
    if value is None or not math.isfinite(value) or value < 0:
        _logger.error(
            "Ignoring %s=%r: not a finite number of 0 or more. Using %s.",
            name,
            raw,
            default,
        )
        return default
    return value


class SandboxBackend(str, Enum):
    KUBERNETES = "kubernetes"
    DOCKER = "docker"


SANDBOX_BACKEND = SandboxBackend.KUBERNETES
_env_sandbox_backend = os.environ.get("SANDBOX_BACKEND", "").strip()
if _env_sandbox_backend:
    try:
        SANDBOX_BACKEND = SandboxBackend(_env_sandbox_backend.lower())
    except ValueError:
        raise ValueError(
            f"Invalid SANDBOX_BACKEND={_env_sandbox_backend!r}. Valid values: "
            f"{', '.join(b.value for b in SandboxBackend)}. Unset it to use the "
            f"default, or align it with this release if you recently changed "
            f"image versions."
        )


class SandboxRuntime(str, Enum):
    """How harness sandboxes run. Mirrors Helm `craft.sandboxRuntime`; the
    backend choice per sandbox is `sandbox.harness_factory.harness_backend_for`."""

    # The container backend only (with SANDBOX_CONTAINER_HARNESS=true).
    POD = "pod"
    # Adds relay-signed VM identity in the egress proxy and host-node key
    # registration; pod sandboxes keep working beside it. Chat sandbox tools
    # are always offered, on Firecracker only.
    FIRECRACKER = "firecracker"
    # Firecracker while a live registered node has the template
    # (microvm/availability.py), else the container backend when it is on.
    # With SANDBOX_BACKEND=docker: the container backend only.
    AUTO = "auto"
    # No sandbox parts are deployed: no harness sandboxes.
    OFF = "off"

    @property
    def uses_firecracker(self) -> bool:
        return self in (SandboxRuntime.FIRECRACKER, SandboxRuntime.AUTO)


SANDBOX_RUNTIME = SandboxRuntime.POD
_env_sandbox_runtime = os.environ.get("SANDBOX_RUNTIME", "").strip()
if _env_sandbox_runtime:
    try:
        SANDBOX_RUNTIME = SandboxRuntime(_env_sandbox_runtime.lower())
    except ValueError:
        raise ValueError(
            f"Invalid SANDBOX_RUNTIME={_env_sandbox_runtime!r}. Valid values: "
            f"{', '.join(r.value for r in SandboxRuntime)}."
        )
if (
    SANDBOX_RUNTIME is SandboxRuntime.FIRECRACKER
    and SANDBOX_BACKEND is not SandboxBackend.KUBERNETES
):
    raise ValueError(
        f"SANDBOX_RUNTIME={SANDBOX_RUNTIME.value} requires SANDBOX_BACKEND=kubernetes."
    )
# Firecracker runs only on Kubernetes: `auto` with SANDBOX_BACKEND=docker
# (Compose) never uses it.
SANDBOX_FIRECRACKER_ENABLED = (
    SANDBOX_RUNTIME.uses_firecracker and SANDBOX_BACKEND is SandboxBackend.KUBERNETES
)

SANDBOX_APPROVAL_WAIT_TIMEOUT_SECONDS = int(
    os.environ.get("SANDBOX_APPROVAL_WAIT_TIMEOUT_SECONDS", "180")
)
# Margin a client-side wait must add over the approval window so a decision
# landing at the wire never races the client's own timeout. The skill
# guidance adds it to the approval window.
SANDBOX_APPROVAL_WAIT_MARGIN_SECONDS = 20
# Cleanup leaves runtime resources younger than this alone.
SANDBOX_RESOURCE_GRACE_SECONDS = int(
    os.environ.get("SANDBOX_RESOURCE_GRACE_SECONDS", str(15 * 60))
)

# ==============================================================================
# Kubernetes sandbox (SANDBOX_BACKEND=kubernetes)
# ==============================================================================

SANDBOX_NAMESPACE = os.environ.get("SANDBOX_NAMESPACE", "onyx-sandboxes")

# Set to "Always" only in internal environments that deliberately pin a mutable
# tag. Non-dev deployments should use app-aligned immutable tags.
SANDBOX_IMAGE_PULL_POLICY = os.environ.get("SANDBOX_IMAGE_PULL_POLICY", "IfNotPresent")

# Gates the built-in `browser` skill. Defaults on to match the sandbox image's
# build-time ENABLE_BROWSER ARG (also on); a browserless sandbox build must set
# this false too, else the skill is advertised without its runtime.
ENABLE_BROWSER = os.environ.get("ENABLE_BROWSER", "true").lower() == "true"

# Complete Onyx API base URL reachable from the sandbox, including any path
# prefix. Must be set when SANDBOX_BACKEND=kubernetes.
ONYX_SERVER_URL = os.environ.get("ONYX_SERVER_URL", "")

# ==============================================================================
# Sandbox egress proxy
# ==============================================================================

# Required when SANDBOX_BACKEND=kubernetes.
SANDBOX_PROXY_HOST = os.environ.get("SANDBOX_PROXY_HOST", "")
SANDBOX_PROXY_PORT = int(os.environ.get("SANDBOX_PROXY_PORT", "8080"))

SANDBOX_PROXY_LISTEN_HOST = os.environ.get(
    "SANDBOX_PROXY_LISTEN_HOST",
    "0.0.0.0",  # noqa: S104 — pod network listener
)
SANDBOX_PROXY_ALLOW_GLOBAL_CLIENTS = (
    os.environ.get("SANDBOX_PROXY_ALLOW_GLOBAL_CLIENTS", "false").lower() == "true"
)
SANDBOX_PROXY_INTERNAL_CIDRS: str = os.environ.get("SANDBOX_PROXY_INTERNAL_CIDRS", "")

SANDBOX_PROXY_LISTEN_PORT = int(os.environ.get("SANDBOX_PROXY_LISTEN_PORT", "8080"))
# Env-tunable on Helm only; compose's healthcheck.test hardcodes 8081 (can't
# read container env), so a compose change here desyncs the probe.
SANDBOX_PROXY_HEALTHZ_PORT = int(os.environ.get("SANDBOX_PROXY_HEALTHZ_PORT", "8081"))

# Firecracker only: an mTLS listener for the host agent relays. It needs a
# client cert from SANDBOX_PROXY_RELAY_TLS_CLIENT_CA_PATH (with one of the
# comma-separated SANs, if set) and hands each connection to the proxy port.
# 0 = off.
SANDBOX_PROXY_RELAY_TLS_PORT = int(os.environ.get("SANDBOX_PROXY_RELAY_TLS_PORT", "0"))
SANDBOX_PROXY_RELAY_TLS_CERT_PATH = os.environ.get(
    "SANDBOX_PROXY_RELAY_TLS_CERT_PATH", ""
)
SANDBOX_PROXY_RELAY_TLS_KEY_PATH = os.environ.get(
    "SANDBOX_PROXY_RELAY_TLS_KEY_PATH", ""
)
SANDBOX_PROXY_RELAY_TLS_CLIENT_CA_PATH = os.environ.get(
    "SANDBOX_PROXY_RELAY_TLS_CLIENT_CA_PATH", ""
)
SANDBOX_PROXY_RELAY_TLS_ALLOWED_SANS: list[str] = [
    s.strip()
    for s in os.environ.get("SANDBOX_PROXY_RELAY_TLS_ALLOWED_SANS", "").split(",")
    if s.strip()
]

# Optional additive CA bundle used by mitmproxy when it verifies HTTPS origins.
# The Helm chart writes it into the proxy's writable confdir because the proxy
# container intentionally runs non-root with a read-only root filesystem.
# Other deployments can share the SSL_CERT_FILE bundle used by HTTPX OAuth calls.
SANDBOX_PROXY_SSL_VERIFY_UPSTREAM_TRUSTED_CA = (
    os.environ.get("SANDBOX_PROXY_SSL_VERIFY_UPSTREAM_TRUSTED_CA", "").strip()
    or os.environ.get("SSL_CERT_FILE", "").strip()
    or None
)

# The CA Secret lives here; the CA ConfigMap is projected into SANDBOX_NAMESPACE
# so sandboxes can mount it (K8s does not allow cross-namespace ConfigMap
# mounts).
SANDBOX_PROXY_NAMESPACE = os.environ.get("SANDBOX_PROXY_NAMESPACE", "onyx")

SANDBOX_PROXY_CA_SECRET = os.environ.get("SANDBOX_PROXY_CA_SECRET", "sandbox-proxy-ca")
SANDBOX_PROXY_CA_CONFIGMAP = os.environ.get(
    "SANDBOX_PROXY_CA_CONFIGMAP", "sandbox-proxy-ca-bundle"
)

# Proxy-side bind path for the CA volume. Hardcoded because the compose
# `volumes:` mount target is the source of truth; an env override would silently
# desync.
SANDBOX_PROXY_CA_VOLUME_PATH = "/var/lib/sandbox-proxy/ca"

# Docker named-volume for the proxy CA. Hardcoded for the same reason as above.
SANDBOX_PROXY_CA_VOLUME_NAME = "sandbox_proxy_ca"

# Non-empty sentinel for every proxy-injected credential; the proxy overwrites
# the real value on the wire. Sandboxes never see the raw values.
SANDBOX_PROXY_INJECTED_PLACEHOLDER = "replaced_by_egress_proxy"

# Shared cluster credential the Firecracker host agent presents to register its
# node signing key. Unset = registration is locked.
SANDBOX_NODE_REGISTRATION_SECRET = (
    os.environ.get("SANDBOX_NODE_REGISTRATION_SECRET", "").strip() or None
)
# How long a node's previous signing key keeps verifying after rotation.
SANDBOX_NODE_SIGNING_KEY_ROTATION_OVERLAP_SECONDS = 300


# ==============================================================================
# Docker sandbox (SANDBOX_BACKEND=docker, self-hosted docker-compose)
# ==============================================================================

# Mounted into the api_server container; api_server uses this to drive sandbox
# container lifecycle.
SANDBOX_DOCKER_SOCKET = os.environ.get("SANDBOX_DOCKER_SOCKET", "/var/run/docker.sock")

# Sandbox containers join only this network and never compose's default network,
# isolating them from api_server, postgres, redis, etc.
SANDBOX_DOCKER_NETWORK = os.environ.get("SANDBOX_DOCKER_NETWORK", "onyx_craft_sandbox")

# Defaults match the Kubernetes sandbox pod's *requests* (1 CPU / 2Gi), not its
# limits (2 CPU / 10Gi). Single-VM docker-compose deployments rarely have the
# headroom to over-commit each sandbox to 10Gi.
SANDBOX_DOCKER_MEMORY_LIMIT = os.environ.get("SANDBOX_DOCKER_MEMORY_LIMIT", "2g")
SANDBOX_DOCKER_CPU_LIMIT = float(os.environ.get("SANDBOX_DOCKER_CPU_LIMIT", "1.0"))
# Processes and threads of one harness sandbox container (Chrome and
# LibreOffice start many threads).
SANDBOX_DOCKER_PIDS_LIMIT = _env_number(
    "SANDBOX_DOCKER_PIDS_LIMIT", os.environ.get("SANDBOX_DOCKER_PIDS_LIMIT"), 2048, int
)
# Optional OCI runtime of harness sandbox containers, for example "runsc"
# (gVisor). Empty: Docker's default runtime.
SANDBOX_DOCKER_RUNTIME = os.environ.get("SANDBOX_DOCKER_RUNTIME", "").strip()

# ==============================================================================
# Container harness sandbox (one container per user sandbox, without KVM)
# ==============================================================================

# The harness gets container sandboxes (pods with SANDBOX_BACKEND=kubernetes,
# Docker containers with SANDBOX_BACKEND=docker).
SANDBOX_CONTAINER_HARNESS = (
    os.environ.get("SANDBOX_CONTAINER_HARNESS", "false").lower() == "true"
)
# `firecracker` and `off` never use the container backend.
CONTAINER_HARNESS_ENABLED = SANDBOX_CONTAINER_HARNESS and SANDBOX_RUNTIME in (
    SandboxRuntime.AUTO,
    SandboxRuntime.POD,
)
# The craft-runtime `container` image: the harness userspace plus the guest
# daemon.
SANDBOX_HARNESS_IMAGE = (
    os.environ.get("SANDBOX_HARNESS_IMAGE", "").strip()
    or "onyxdotapp/craft-runtime:latest-container"
)
# The PodTemplate in SANDBOX_NAMESPACE that harness pods start from.
SANDBOX_HARNESS_POD_TEMPLATE = (
    os.environ.get("SANDBOX_HARNESS_POD_TEMPLATE", "").strip() or "harness-sandbox-pod"
)
# The guest daemon's TCP port in the sandbox container.
SANDBOX_HARNESS_DAEMON_PORT = _env_number(
    "SANDBOX_HARNESS_DAEMON_PORT",
    os.environ.get("SANDBOX_HARNESS_DAEMON_PORT"),
    8052,
    int,
)
# A start (pod or container create, readiness, daemon Init) ends by this time.
SANDBOX_HARNESS_START_TIMEOUT_SECONDS = _env_number(
    "SANDBOX_HARNESS_START_TIMEOUT_SECONDS",
    os.environ.get("SANDBOX_HARNESS_START_TIMEOUT_SECONDS"),
    120.0,
    float,
)
# An idle stop saves and deletes a container sandbox after this long without
# activity. The same default as the Firecracker idle stop.
SANDBOX_HARNESS_IDLE_TIMEOUT_SECONDS = _env_number(
    "SANDBOX_HARNESS_IDLE_TIMEOUT_SECONDS",
    os.environ.get("SANDBOX_HARNESS_IDLE_TIMEOUT_SECONDS"),
    900,
    int,
)
# Fair-use limits on harness sandbox starts (`sandbox/fair_use.py`). On by
# default only on multi-tenant cloud. A non-paying tenant is a trial or a
# tenant with no subscription; a paying tenant gets a cap per seat.
SANDBOX_FAIR_USE_LIMITS_ENABLED = (
    os.environ.get(
        "SANDBOX_FAIR_USE_LIMITS_ENABLED", "true" if MULTI_TENANT else "false"
    ).lower()
    == "true"
)
SANDBOX_NON_PAYING_MAX_PER_TENANT = _env_number(
    "SANDBOX_NON_PAYING_MAX_PER_TENANT",
    os.environ.get("SANDBOX_NON_PAYING_MAX_PER_TENANT"),
    5,
    int,
)
# The share of the cluster's sandbox capacity that all non-paying tenants
# together may use. 0 (the default) turns the share off: no capacity read,
# and a full cluster refuses no start because of it.
SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT = _env_number(
    "SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT",
    os.environ.get("SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT"),
    0.0,
    float,
)
if SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT > 100:
    _logger.error(
        "SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT=%s is over 100. Using 100.",
        SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT,
    )
    SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT = 100.0
# Non-paying sandboxes stop after this long idle; a longer backend idle
# timeout applies to paying tenants only.
SANDBOX_NON_PAYING_IDLE_TIMEOUT_SECONDS = _env_number(
    "SANDBOX_NON_PAYING_IDLE_TIMEOUT_SECONDS",
    os.environ.get("SANDBOX_NON_PAYING_IDLE_TIMEOUT_SECONDS"),
    600,
    int,
)
SANDBOX_PAID_MAX_PER_SEAT = _env_number(
    "SANDBOX_PAID_MAX_PER_SEAT",
    os.environ.get("SANDBOX_PAID_MAX_PER_SEAT"),
    1.0,
    float,
)
SANDBOX_PAID_MAX_PER_TENANT = _env_number(
    "SANDBOX_PAID_MAX_PER_TENANT",
    os.environ.get("SANDBOX_PAID_MAX_PER_TENANT"),
    50,
    int,
)
# The container backend's sandbox capacity, for the non-paying share (used
# only while the share is on). Firecracker capacity comes from the nodes' VM
# caps. 0: unknown.
SANDBOX_FAIR_USE_CONTAINER_CAPACITY = _env_number(
    "SANDBOX_FAIR_USE_CONTAINER_CAPACITY",
    os.environ.get("SANDBOX_FAIR_USE_CONTAINER_CAPACITY"),
    0,
    int,
)

# Harness pod sizes. The defaults match the Craft sandbox PodTemplate.
SANDBOX_POD_CPU_REQUEST = os.environ.get("SANDBOX_POD_CPU_REQUEST", "1000m")
SANDBOX_POD_CPU_LIMIT = os.environ.get("SANDBOX_POD_CPU_LIMIT", "2000m")
SANDBOX_POD_MEMORY_REQUEST = os.environ.get("SANDBOX_POD_MEMORY_REQUEST", "2Gi")
SANDBOX_POD_MEMORY_LIMIT = os.environ.get("SANDBOX_POD_MEMORY_LIMIT", "10Gi")
SANDBOX_POD_EPHEMERAL_STORAGE_REQUEST = os.environ.get(
    "SANDBOX_POD_EPHEMERAL_STORAGE_REQUEST", "5Gi"
)
SANDBOX_POD_EPHEMERAL_STORAGE_LIMIT = os.environ.get(
    "SANDBOX_POD_EPHEMERAL_STORAGE_LIMIT", "20Gi"
)


# Application-enforced budget of one harness container sweep. Celery thread
# pools ignore time limits.
SANDBOX_CLEANUP_DEADLINE_SECONDS = 6000

# How long a queued scheduled-task run may wait. Celery expires the message
# and the stuck-QUEUED sweepers use the same value. A burst of fires at one
# time drains through the worker pool instead of failing.
SCHEDULED_RUN_QUEUE_RESIDENCY_SECONDS = int(
    os.environ.get("SCHEDULED_RUN_QUEUE_RESIDENCY_SECONDS") or 3 * 60 * 60
)

# Shared interval for loops that poll a fast local resource (pod IP, container
# running, resource deletion).
POLL_INTERVAL_SECONDS = 0.5
