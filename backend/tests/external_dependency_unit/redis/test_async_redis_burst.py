"""A burst of commands above the pool's limit, against a real Redis."""

import asyncio
from unittest.mock import patch

import onyx.redis.redis_pool as redis_pool


def test_a_burst_above_the_limit_does_not_fail() -> None:
    async def run() -> None:
        with patch.object(redis_pool, "REDIS_POOL_MAX_CONNECTIONS", 4):
            client = redis_pool._build_async_redis_connection()
        try:

            async def ping() -> bool:
                return await client.ping()

            # A fresh pool first, then one with open connections.
            for _ in range(2):
                assert all(await asyncio.gather(*[ping() for _ in range(100)]))
        finally:
            await client.aclose()

    asyncio.run(run())
