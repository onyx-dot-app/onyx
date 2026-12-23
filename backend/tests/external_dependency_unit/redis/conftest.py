from collections.abc import Iterator
from uuid import uuid4

import pytest

from onyx.redis.redis_pool import get_redis_client
from onyx.redis.redis_rate_window import RedisRateWindows


@pytest.fixture
def tenant_id() -> Iterator[str]:
    """A new tenant, so runs that share a Redis cannot collide."""
    tenant = f"tenant_test_{uuid4().hex[:12]}"
    yield tenant
    client = get_redis_client(tenant_id=tenant)
    for key in client.scan_iter("*"):
        client.delete(key)


@pytest.fixture
def windows(tenant_id: str) -> RedisRateWindows:
    return RedisRateWindows(get_redis_client(tenant_id=tenant_id))
