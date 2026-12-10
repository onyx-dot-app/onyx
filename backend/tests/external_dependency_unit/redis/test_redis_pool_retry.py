"""Pooled Redis clients retry only errors where the command did not run."""

from collections.abc import Iterator
from contextlib import contextmanager
from types import FunctionType
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
import redis
from redis.connection import Connection
from redis.exceptions import BusyLoadingError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from onyx.configs.app_configs import REDIS_HOST, REDIS_PASSWORD, REDIS_PORT
from onyx.redis.redis_pool import RedisPool, _pool_retry_kwargs, _SentinelConnection


@contextmanager
def _fail_first_send(
    error: Exception, send: FunctionType = Connection.send_packed_command
) -> Iterator[list[int]]:
    """Raise *error* on the first call of *send*, then send normally."""
    calls: list[int] = []

    def flaky_send(self: Connection, *args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise error
        return send(self, *args, **kwargs)

    with patch.object(Connection, send.__name__, flaky_send):
        yield calls


def _connected_client(operation_timeout: float | None = None) -> redis.Redis:
    """Return a client whose pooled connection is open, so faults hit commands."""
    client = redis.Redis(
        connection_pool=RedisPool.create_pool(operation_timeout=operation_timeout)
    )
    client.ping()
    return client


@pytest.fixture
def key() -> Iterator[str]:
    key = f"retry-test:{uuid4()}"
    yield key
    redis.Redis(connection_pool=RedisPool.create_pool()).delete(key)


def test_default_pool_retries_busy_loading(key: str) -> None:
    client = _connected_client()
    with _fail_first_send(BusyLoadingError("loading")):
        client.incr(key)
    assert client.get(key) == b"1"


@pytest.mark.parametrize(
    "error", [RedisConnectionError("reset"), RedisTimeoutError("slow")]
)
def test_default_pool_does_not_replay_commands_that_may_have_run(
    error: Exception, key: str
) -> None:
    client = _connected_client()
    with _fail_first_send(error) as calls, pytest.raises(type(error)):
        client.incr(key)
    assert len(calls) == 1


def test_timeout_pool_retries_busy_loading(key: str) -> None:
    client = _connected_client(operation_timeout=1)
    with _fail_first_send(BusyLoadingError("loading")):
        client.incr(key)
    assert client.get(key) == b"1"


def test_health_check_ping_reconnects_after_connection_error(key: str) -> None:
    pool = RedisPool.create_pool()
    client = redis.Redis(connection_pool=pool)
    client.ping()
    conn = pool.get_connection()
    conn.next_health_check = 0
    pool.release(conn)
    with _fail_first_send(
        RedisConnectionError("reset"), Connection._send_ping
    ) as pings:
        client.incr(key)
    assert len(pings) == 2
    assert client.get(key) == b"1"


def test_sentinel_reconnect_retries_connection_error() -> None:
    sentinel_pool = MagicMock(is_master=True, check_connection=False)
    sentinel_pool.get_master_address.side_effect = [
        ("127.0.0.1", 1),
        (REDIS_HOST, REDIS_PORT),
    ]
    conn = _SentinelConnection(
        connection_pool=sentinel_pool,
        password=REDIS_PASSWORD or None,
        **_pool_retry_kwargs(),
    )
    conn.connect()
    assert sentinel_pool.get_master_address.call_count == 2
    conn.disconnect()
