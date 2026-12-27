"""Per-tenant chat sandbox switch for ops, from a PostHog multivariate flag
(`SANDBOX_TENANT_MODE_FLAG`) that targets the tenant: variant "off" or
"container". No variant (or no PostHog, or a failed read) leaves the tenant
on. Each process keeps an answer for `_CACHE_SECONDS`.

- off: no sandbox tools in new turns, and no new VM or container.
- container: no new Firecracker VM; new sandboxes start on the container
  backend, and without one the tools are off.
Every new VM or container passes `check_new_sandbox_start`: the container
start admission and Firecracker placement, also when it replaces a VM that
stopped. Running VMs and containers keep serving until they stop when idle.
"""

import threading
from enum import Enum
from uuid import UUID

from cachetools import TTLCache

from onyx.feature_flags.factory import get_default_feature_flag_provider
from onyx.feature_flags.feature_flags_keys import SANDBOX_TENANT_MODE_FLAG
from onyx.microvm.models import HarnessBackend
from onyx.server.features.sandbox.harness_base import HarnessSandboxError
from onyx.utils.logger import setup_logger

logger = setup_logger()

_CACHE_SECONDS = 60


class TenantSandboxMode(str, Enum):
    ON = "on"
    OFF = "off"
    CONTAINER = "container"


class SandboxTurnedOffError(HarnessSandboxError):
    """Ops turned sandboxes off for the tenant, or off on this backend."""


_cache: TTLCache[str, TenantSandboxMode] = TTLCache(maxsize=10_000, ttl=_CACHE_SECONDS)
_cache_lock = threading.Lock()


def _read_mode(tenant_id: str) -> TenantSandboxMode:
    variant = get_default_feature_flag_provider().feature_variant_for_tenant(
        SANDBOX_TENANT_MODE_FLAG, tenant_id
    )
    if isinstance(variant, str):
        try:
            return TenantSandboxMode(variant)
        except ValueError:
            pass
    return TenantSandboxMode.ON


def tenant_sandbox_mode(tenant_id: str) -> TenantSandboxMode:
    with _cache_lock:
        mode = _cache.get(tenant_id)
    if mode is not None:
        return mode
    mode = _read_mode(tenant_id)
    with _cache_lock:
        _cache[tenant_id] = mode
    return mode


def check_new_sandbox_start(
    tenant_id: str, sandbox_id: UUID, backend: HarnessBackend
) -> None:
    """Raises SandboxTurnedOffError when the tenant's mode refuses a new VM
    or container on `backend`."""
    mode = tenant_sandbox_mode(tenant_id)
    if mode is TenantSandboxMode.ON or (
        mode is TenantSandboxMode.CONTAINER and backend is HarnessBackend.CONTAINER
    ):
        return
    logger.info(
        "sandbox_start_refused tenant=%s sandbox=%s backend=%s mode=%s",
        tenant_id,
        sandbox_id,
        backend.value,
        mode.value,
    )
    if mode is TenantSandboxMode.OFF:
        raise SandboxTurnedOffError("Sandboxes are turned off for this workspace.")
    raise SandboxTurnedOffError("This workspace's sandboxes run only in containers.")
