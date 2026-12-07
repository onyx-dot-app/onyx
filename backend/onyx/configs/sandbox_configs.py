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

    POD = "pod"
    FIRECRACKER = "firecracker"
    AUTO = "auto"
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
SANDBOX_RESOURCE_GRACE_SECONDS = int(
    os.environ.get("SANDBOX_RESOURCE_GRACE_SECONDS", str(15 * 60))
)


SANDBOX_NAMESPACE = os.environ.get("SANDBOX_NAMESPACE", "onyx-sandboxes")


# Gates the built-in `browser` skill. Defaults on to match the sandbox image's
# build-time ENABLE_BROWSER ARG (also on); a browserless sandbox build must set
# this false too, else the skill is advertised without its runtime.
ENABLE_BROWSER = os.environ.get("ENABLE_BROWSER", "true").lower() == "true"

# Complete Onyx API base URL reachable from the sandbox, including any path
# prefix. Must be set when SANDBOX_BACKEND=kubernetes.
ONYX_SERVER_URL = os.environ.get("ONYX_SERVER_URL", "")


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
SANDBOX_PROXY_HEALTHZ_PORT = int(os.environ.get("SANDBOX_PROXY_HEALTHZ_PORT", "8081"))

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

SANDBOX_PROXY_SSL_VERIFY_UPSTREAM_TRUSTED_CA = (
    os.environ.get("SANDBOX_PROXY_SSL_VERIFY_UPSTREAM_TRUSTED_CA", "").strip()
    or os.environ.get("SSL_CERT_FILE", "").strip()
    or None
)

SANDBOX_PROXY_NAMESPACE = os.environ.get("SANDBOX_PROXY_NAMESPACE", "onyx")

SANDBOX_PROXY_CA_SECRET = os.environ.get("SANDBOX_PROXY_CA_SECRET", "sandbox-proxy-ca")
SANDBOX_PROXY_CA_CONFIGMAP = os.environ.get(
    "SANDBOX_PROXY_CA_CONFIGMAP", "sandbox-proxy-ca-bundle"
)

SANDBOX_PROXY_CA_VOLUME_PATH = "/var/lib/sandbox-proxy/ca"

SANDBOX_PROXY_CA_VOLUME_NAME = "sandbox_proxy_ca"

SANDBOX_PROXY_INJECTED_PLACEHOLDER = "replaced_by_egress_proxy"

SANDBOX_NODE_REGISTRATION_SECRET = (
    os.environ.get("SANDBOX_NODE_REGISTRATION_SECRET", "").strip() or None
)
SANDBOX_NODE_SIGNING_KEY_ROTATION_OVERLAP_SECONDS = 300


SANDBOX_DOCKER_SOCKET = os.environ.get("SANDBOX_DOCKER_SOCKET", "/var/run/docker.sock")

SANDBOX_DOCKER_NETWORK = os.environ.get("SANDBOX_DOCKER_NETWORK", "onyx_craft_sandbox")

SANDBOX_DOCKER_MEMORY_LIMIT = os.environ.get("SANDBOX_DOCKER_MEMORY_LIMIT", "2g")
SANDBOX_DOCKER_CPU_LIMIT = float(os.environ.get("SANDBOX_DOCKER_CPU_LIMIT", "1.0"))
SANDBOX_DOCKER_PIDS_LIMIT = _env_number(
    "SANDBOX_DOCKER_PIDS_LIMIT", os.environ.get("SANDBOX_DOCKER_PIDS_LIMIT"), 2048, int
)
SANDBOX_DOCKER_RUNTIME = os.environ.get("SANDBOX_DOCKER_RUNTIME", "").strip()


SANDBOX_CONTAINER_HARNESS = (
    os.environ.get("SANDBOX_CONTAINER_HARNESS", "false").lower() == "true"
)
CONTAINER_HARNESS_ENABLED = SANDBOX_CONTAINER_HARNESS and SANDBOX_RUNTIME in (
    SandboxRuntime.AUTO,
    SandboxRuntime.POD,
)
SANDBOX_HARNESS_IMAGE = (
    os.environ.get("SANDBOX_HARNESS_IMAGE", "").strip()
    or "onyxdotapp/craft-runtime:latest-container"
)
SANDBOX_HARNESS_POD_TEMPLATE = (
    os.environ.get("SANDBOX_HARNESS_POD_TEMPLATE", "").strip() or "harness-sandbox-pod"
)
SANDBOX_HARNESS_DAEMON_PORT = _env_number(
    "SANDBOX_HARNESS_DAEMON_PORT",
    os.environ.get("SANDBOX_HARNESS_DAEMON_PORT"),
    8052,
    int,
)
SANDBOX_HARNESS_START_TIMEOUT_SECONDS = _env_number(
    "SANDBOX_HARNESS_START_TIMEOUT_SECONDS",
    os.environ.get("SANDBOX_HARNESS_START_TIMEOUT_SECONDS"),
    120.0,
    float,
)
SANDBOX_HARNESS_IDLE_TIMEOUT_SECONDS = _env_number(
    "SANDBOX_HARNESS_IDLE_TIMEOUT_SECONDS",
    os.environ.get("SANDBOX_HARNESS_IDLE_TIMEOUT_SECONDS"),
    900,
    int,
)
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
SANDBOX_FAIR_USE_CONTAINER_CAPACITY = _env_number(
    "SANDBOX_FAIR_USE_CONTAINER_CAPACITY",
    os.environ.get("SANDBOX_FAIR_USE_CONTAINER_CAPACITY"),
    0,
    int,
)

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


SANDBOX_CLEANUP_DEADLINE_SECONDS = 6000

SCHEDULED_RUN_QUEUE_RESIDENCY_SECONDS = int(
    os.environ.get("SCHEDULED_RUN_QUEUE_RESIDENCY_SECONDS") or 3 * 60 * 60
)

POLL_INTERVAL_SECONDS = 0.5
