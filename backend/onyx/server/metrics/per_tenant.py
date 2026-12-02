"""Per-tenant request counter metric.

Increments a counter on every request, labelled by tenant, so Grafana can
answer "which tenant is generating the most traffic?"

Gated tenants (lapsed subscriptions) share the tenant_id "gated". Tenants
that leave Onyx Cloud then stop adding series while active tenants keep their
own.
"""

import asyncio

from cachetools import TTLCache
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
_GATED_TENANTS_KEY = "gated_tenants"

_gated_tenants_cache: TTLCache[str, frozenset[str]] = TTLCache(
    maxsize=1, ttl=_GATED_TENANTS_TTL_SECONDS
)

_requests_by_tenant = Counter(
    "onyx_api_requests_by_tenant_total",
    "Total API requests by tenant",
    ["tenant_id", "method", "handler", "status"],
)


async def per_tenant_request_callback(info: Info) -> None:
    """Increment per-tenant request counter for every request."""
    tenant_id = CURRENT_TENANT_ID_CONTEXTVAR.get() or "unknown"
    if MULTI_TENANT:
        gated_tenants = _gated_tenants_cache.get(_GATED_TENANTS_KEY)
        if gated_tenants is None:
            get_gated_tenants = fetch_ee_implementation_or_noop(
                "onyx.server.tenants.product_gating", "get_gated_tenants", set()
            )
            try:
                # The cache client is synchronous; keep it off the event loop.
                gated_tenants = frozenset(await asyncio.to_thread(get_gated_tenants))
            except Exception:
                # Until the next read, gated tenants keep their own tenant_id.
                logger.warning("Could not read the gated tenants", exc_info=True)
                gated_tenants = frozenset()
            _gated_tenants_cache[_GATED_TENANTS_KEY] = gated_tenants
        if tenant_id in gated_tenants:
            tenant_id = GATED_TENANT_LABEL

    _requests_by_tenant.labels(
        tenant_id=tenant_id,
        method=info.method,
        handler=info.modified_handler,
        status=info.modified_status,
    ).inc()
