"""Per-tenant request counter metric.

Increments a counter on every request, labelled by tenant, so Grafana can
answer "which tenant is generating the most traffic?"

Gated tenants (lapsed subscriptions) share the tenant_id "gated". Tenants
that leave Onyx Cloud then stop adding series while active tenants keep their
own.
"""

import asyncio
import time
from collections.abc import Callable

from prometheus_client import Counter
from prometheus_fastapi_instrumentator.metrics import Info

from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop
from shared_configs.configs import MULTI_TENANT
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

logger = setup_logger()

GATED_TENANT_LABEL = "gated"
# One read of the gated set serves every request in this window, so the
# request path does not call the cache.
_GATED_TENANTS_TTL_SECONDS = 60.0

# The last gated set read, and the time.monotonic() at which to read it again.
# Requests that arrive during a read use the last set, so only one read runs
# at a time and a failed read keeps the last set. Before the first read ends,
# the set is empty.
_gated_tenants: frozenset[str] = frozenset()
_gated_tenants_next_read: float = 0.0

_requests_by_tenant = Counter(
    "onyx_api_requests_by_tenant_total",
    "Total API requests by tenant",
    ["tenant_id", "method", "handler", "status"],
)


async def per_tenant_request_callback(info: Info) -> None:
    """Increment per-tenant request counter for every request."""
    global _gated_tenants, _gated_tenants_next_read
    tenant_id = CURRENT_TENANT_ID_CONTEXTVAR.get() or "unknown"
    if MULTI_TENANT:
        now = time.monotonic()
        if now >= _gated_tenants_next_read:
            # Set before the await: requests that end during the read skip it.
            _gated_tenants_next_read = now + _GATED_TENANTS_TTL_SECONDS
            try:
                get_gated_tenants: Callable[[], set[str]] = (
                    fetch_ee_implementation_or_noop(
                        "onyx.server.tenants.product_gating", "get_gated_tenants", set()
                    )
                )
                # The cache client is synchronous; keep it off the event loop.
                _gated_tenants = frozenset(await asyncio.to_thread(get_gated_tenants))
            except Exception:
                logger.warning(
                    "Could not read the gated tenants; using the last set",
                    exc_info=True,
                )
        if tenant_id in _gated_tenants:
            tenant_id = GATED_TENANT_LABEL

    _requests_by_tenant.labels(
        tenant_id=tenant_id,
        method=info.method,
        handler=info.modified_handler,
        status=info.modified_status,
    ).inc()
