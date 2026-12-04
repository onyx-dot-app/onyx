"""Per-tenant chat sandbox switch for ops, from a PostHog multivariate flag
(`SANDBOX_TENANT_MODE_FLAG`) that targets the tenant: variant "off" or
"container". No variant (or no PostHog, or a failed read) leaves the tenant
on. Each process keeps an answer for `_CACHE_SECONDS`.

- off: no sandbox tools in new turns, and no new sandbox starts
  (`fair_use.sandbox_start_admission`). Running sandboxes are not stopped;
  they stop when idle.
- container: new sandboxes start on the container backend; without one the
  tools are off. A sandbox that runs on Firecracker keeps running there.
"""

import threading
from enum import Enum

from cachetools import TTLCache

from onyx.feature_flags.factory import get_default_feature_flag_provider
from onyx.feature_flags.feature_flags_keys import SANDBOX_TENANT_MODE_FLAG

_CACHE_SECONDS = 60


class TenantSandboxMode(str, Enum):
    ON = "on"
    OFF = "off"
    CONTAINER = "container"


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
