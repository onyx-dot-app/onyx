"""Per-tenant tier cache (cloud).

Value at TENANT_TIER_KEY is a JSON blob:
    {"customer_tier": "BUSINESS", "trial_end": "2026-06-01T12:00:00+00:00" | null}

Tier resolution does not read it. The write stays for API pods of an older
version that run beside this one during a deploy.
"""

import json
from datetime import datetime

from ee.onyx.server.license.models import CustomerTier
from onyx.cache.factory import get_cache_backend

# Per-tenant cached CustomerTier; TTL bounds upgrade-visible delay if push is missed.
TENANT_TIER_KEY = "customer_tier"
TENANT_TIER_CACHE_TTL_SECONDS = 86400  # 24h fallback; CP push is the primary refresh

TENANT_TIER_MISS_KEY = "customer_tier_miss"


def update_tenant_tier(
    tenant_id: str,
    customer_tier: CustomerTier,
    trial_end: datetime | None = None,
) -> None:
    cache = get_cache_backend(tenant_id=tenant_id)
    payload = json.dumps(
        {
            "customer_tier": customer_tier.value,
            "trial_end": trial_end.isoformat() if trial_end is not None else None,
        }
    )
    cache.set(TENANT_TIER_KEY, payload, ex=TENANT_TIER_CACHE_TTL_SECONDS)
    cache.delete(TENANT_TIER_MISS_KEY)
