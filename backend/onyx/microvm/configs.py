"""Settings for the Firecracker sandbox runtime (`SANDBOX_RUNTIME=firecracker|auto`).

Every value is read at import, on every runtime. A malformed number logs an
error and uses the default, so it cannot break imports on other runtimes.
"""

import os

from onyx.configs.sandbox_configs import (
    CONTAINER_HARNESS_ENABLED,
    SANDBOX_FIRECRACKER_ENABLED,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _fc_env_float(name: str, default: float, minimum: float | None = None) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.error("Ignoring %s=%r: not a number. Using %s.", name, raw, default)
        return default
    return value if minimum is None else max(minimum, value)


def _fc_env_int(name: str, default: int, minimum: int | None = None) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.error("Ignoring %s=%r: not an integer. Using %d.", name, raw, default)
        return default
    return value if minimum is None else max(minimum, value)


FIRECRACKER_ENABLED = SANDBOX_FIRECRACKER_ENABLED

SANDBOX_FC_AGENT_CLIENT_CERT_PATH = os.environ.get(
    "SANDBOX_FC_AGENT_CLIENT_CERT_PATH", ""
).strip()
SANDBOX_FC_AGENT_CLIENT_KEY_PATH = os.environ.get(
    "SANDBOX_FC_AGENT_CLIENT_KEY_PATH", ""
).strip()
SANDBOX_FC_AGENT_CA_PATH = os.environ.get("SANDBOX_FC_AGENT_CA_PATH", "").strip()
SANDBOX_FC_AGENT_TLS_SERVER_NAME = os.environ.get(
    "SANDBOX_FC_AGENT_TLS_SERVER_NAME", ""
).strip()

SANDBOX_FC_AGENT_RPC_TIMEOUT_SECONDS = _fc_env_float(
    "SANDBOX_FC_AGENT_RPC_TIMEOUT_SECONDS", 10.0, minimum=1.0
)
SANDBOX_FC_AGENT_CREATE_TIMEOUT_SECONDS = _fc_env_float(
    "SANDBOX_FC_AGENT_CREATE_TIMEOUT_SECONDS", 45.0, minimum=1.0
)

SANDBOX_FC_CREATE_GUEST_RETRIES = _fc_env_int(
    "SANDBOX_FC_CREATE_GUEST_RETRIES", 2, minimum=0
)

SANDBOX_FC_PLACEMENT_CANDIDATES = _fc_env_int(
    "SANDBOX_FC_PLACEMENT_CANDIDATES", 3, minimum=1
)
SANDBOX_FC_ORPHAN_GRACE_SECONDS = _fc_env_int(
    "SANDBOX_FC_ORPHAN_GRACE_SECONDS", 40, minimum=0
)
SANDBOX_FC_NODE_REPORT_TIMEOUT_SECONDS = _fc_env_int(
    "SANDBOX_FC_NODE_REPORT_TIMEOUT_SECONDS", 180, minimum=0
)
SANDBOX_FC_ORPHAN_STOPS_PER_REPORT = _fc_env_int(
    "SANDBOX_FC_ORPHAN_STOPS_PER_REPORT", 8, minimum=1
)
SANDBOX_FC_IDLE_TIMEOUT_SECONDS = _fc_env_int(
    "SANDBOX_FC_IDLE_TIMEOUT_SECONDS", 900, minimum=1
)
SANDBOX_FC_TURN_END_SAVE_INTERVAL_SECONDS = _fc_env_int(
    "SANDBOX_FC_TURN_END_SAVE_INTERVAL_SECONDS", 300, minimum=0
)

SANDBOX_FC_TEMPLATE = os.environ.get("SANDBOX_FC_TEMPLATE", "").strip()
HARNESS_SANDBOX_ENABLED = FIRECRACKER_ENABLED and bool(SANDBOX_FC_TEMPLATE)
HARNESS_SANDBOX_CONFIGURED = HARNESS_SANDBOX_ENABLED or CONTAINER_HARNESS_ENABLED

SANDBOX_FC_NODE_DEMAND_ENABLED = (
    FIRECRACKER_ENABLED
    and os.environ.get("SANDBOX_FC_NODE_DEMAND_ENABLED", "").strip().lower() == "true"
)
SANDBOX_FC_NODE_DEMAND_NAMESPACE = (
    os.environ.get("SANDBOX_FC_NODE_DEMAND_NAMESPACE", "").strip()
    or "onyx-sandbox-runtime"
)
SANDBOX_FC_NODE_DEMAND_DEPLOYMENT = os.environ.get(
    "SANDBOX_FC_NODE_DEMAND_DEPLOYMENT", ""
).strip()
SANDBOX_FC_NODE_DEMAND_HEADROOM_VMS = _fc_env_int(
    "SANDBOX_FC_NODE_DEMAND_HEADROOM_VMS", 30, minimum=0
)
SANDBOX_FC_NODE_DEMAND_MIN_NODES = _fc_env_int(
    "SANDBOX_FC_NODE_DEMAND_MIN_NODES", 1, minimum=0
)
SANDBOX_FC_NODE_DEMAND_MAX_NODES = _fc_env_int(
    "SANDBOX_FC_NODE_DEMAND_MAX_NODES", 1000, minimum=0
)
SANDBOX_FC_NODE_DEMAND_VMS_PER_NODE = _fc_env_int(
    "SANDBOX_FC_NODE_DEMAND_VMS_PER_NODE", 0, minimum=0
)
