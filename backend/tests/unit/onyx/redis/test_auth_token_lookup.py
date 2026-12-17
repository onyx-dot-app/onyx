from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from onyx.redis import redis_pool

TOKEN = "session-token-value"


@pytest.mark.asyncio
async def test_a_token_lookup_miss_does_not_log_the_token() -> None:
    redis = MagicMock()
    redis.get = AsyncMock(return_value=None)
    logger = MagicMock()

    with (
        patch.object(
            redis_pool, "get_async_redis_connection", AsyncMock(return_value=redis)
        ),
        patch.object(redis_pool, "logger", logger),
    ):
        assert await redis_pool.retrieve_auth_token_data(TOKEN) is None

    assert logger.mock_calls
    assert TOKEN not in repr(logger.mock_calls)
