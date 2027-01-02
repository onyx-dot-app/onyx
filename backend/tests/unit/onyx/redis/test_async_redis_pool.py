"""The async client waits for a connection when all connections are in use."""

import asyncio
import ssl
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import AsyncMock, patch

import anyio
import pytest
from redis import asyncio as aioredis
from redis.asyncio.connection import AbstractConnection, SSLConnection
from redis.asyncio.sentinel import SentinelManagedConnection
from redis.exceptions import ConnectionError as RedisConnectionError

import onyx.redis.redis_pool as redis_pool

_CONNECTIONS = 2


@contextmanager
def _settings(**overrides: Any) -> Iterator[None]:
    values: dict[str, Any] = {
        "REDIS_SENTINEL_HOSTS": [],
        "USE_REDIS_IAM_AUTH": False,
        "REDIS_SSL": False,
        "REDIS_POOL_MAX_CONNECTIONS": _CONNECTIONS,
        **overrides,
    }
    with patch.multiple(redis_pool, **values):
        yield


class _Commands:
    """The commands that hold a connection."""

    def __init__(self) -> None:
        self.running = 0
        self.peak = 0
        self.all_in_use = asyncio.Event()


@contextmanager
def _slow_redis(reply: asyncio.Event) -> Iterator[_Commands]:
    """Connections that need no server. A command ends when `reply` is set."""
    commands = _Commands()

    async def no_connect(_pool: object, _connection: object) -> None:
        return None

    async def answer(*_args: object, **_kwargs: object) -> bytes:
        commands.running += 1
        commands.peak = max(commands.peak, commands.running)
        if commands.running == _CONNECTIONS:
            commands.all_in_use.set()
        try:
            await reply.wait()
        finally:
            commands.running -= 1
        return b"value"

    with (
        patch.object(aioredis.ConnectionPool, "ensure_connection", no_connect),
        patch.object(AbstractConnection, "send_command", AsyncMock()),
        patch.object(aioredis.Redis, "parse_response", answer),
    ):
        yield commands


async def _get(client: aioredis.Redis) -> bytes:
    return await client.get("key")


@pytest.fixture(params=["direct", "sentinel"])
def build_client(request: pytest.FixtureRequest) -> Callable[[], aioredis.Redis]:
    hosts = [("s1", 26379)] if request.param == "sentinel" else []

    def build() -> aioredis.Redis:
        with _settings(REDIS_SENTINEL_HOSTS=hosts):
            return redis_pool._build_async_redis_connection()

    return build


def test_a_burst_above_the_limit_waits_and_succeeds(
    build_client: Callable[[], aioredis.Redis],
) -> None:
    async def run() -> None:
        client = build_client()
        reply = asyncio.Event()
        with _slow_redis(reply) as commands:
            calls = [asyncio.create_task(_get(client)) for _ in range(20)]
            await commands.all_in_use.wait()
            assert not any(call.done() for call in calls)
            reply.set()
            assert await asyncio.gather(*calls) == [b"value"] * 20
            assert commands.peak == _CONNECTIONS

    asyncio.run(run())


def test_the_wait_for_a_connection_has_a_limit(
    build_client: Callable[[], aioredis.Redis],
) -> None:
    async def run() -> None:
        with patch.object(redis_pool, "_ASYNC_POOL_WAIT_SECONDS", 0.05):
            client = build_client()
        reply = asyncio.Event()
        with _slow_redis(reply) as commands:
            holders = [asyncio.create_task(_get(client)) for _ in range(_CONNECTIONS)]
            await commands.all_in_use.wait()
            with pytest.raises(RedisConnectionError, match="No connection available"):
                await _get(client)
            reply.set()
            await asyncio.gather(*holders)

    asyncio.run(run())


def test_cancelled_requests_give_their_connections_back(
    build_client: Callable[[], aioredis.Redis],
) -> None:
    async def run() -> None:
        client = build_client()
        reply = asyncio.Event()
        with _slow_redis(reply) as commands:
            # An anyio scope, as in Starlette: it cancels at each await again.
            async with anyio.create_task_group() as group:
                for _ in range(20):
                    group.start_soon(_get, client)
                await commands.all_in_use.wait()
                group.cancel_scope.cancel()
            # Commands that hold all connections again show that none is lost.
            commands.all_in_use.clear()
            calls = [asyncio.create_task(_get(client)) for _ in range(20)]
            await asyncio.wait_for(commands.all_in_use.wait(), timeout=2)
            reply.set()
            assert await asyncio.gather(*calls) == [b"value"] * 20

    asyncio.run(run())


def test_the_pool_keeps_the_connection_settings() -> None:
    with _settings(
        REDIS_HOST="redis.example.com",
        REDIS_PASSWORD="secret",
        REDIS_SSL=True,
        REDIS_SSL_CERT_REQS="required",
        REDIS_SSL_CA_CERTS="/ca.crt",
        REDIS_SSL_CHECK_HOSTNAME=True,
        REDIS_SSL_CERTFILE="/c.crt",
        REDIS_SSL_KEYFILE="/c.key",
    ):
        pool = redis_pool._build_async_redis_connection().connection_pool
    assert pool.max_connections == _CONNECTIONS
    connection = pool.make_connection()
    assert isinstance(connection, SSLConnection)
    assert connection.host == "redis.example.com"
    assert connection.password == "secret"
    assert (
        connection.socket_timeout
        == redis_pool.REDIS_SOCKET_TIMEOUT_KWARGS["socket_timeout"]
    )
    context = connection.ssl_context
    assert context.cert_reqs == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert (context.ca_certs, context.certfile, context.keyfile) == (
        "/ca.crt",
        "/c.crt",
        "/c.key",
    )


def test_iam_pool_verifies_tls_and_sends_no_password() -> None:
    with _settings(USE_REDIS_IAM_AUTH=True, REDIS_PASSWORD="secret"):
        pool = redis_pool._build_async_redis_connection().connection_pool
    connection = pool.make_connection()
    assert isinstance(connection, SSLConnection)
    assert connection.password is None
    assert connection.ssl_context.cert_reqs == ssl.CERT_REQUIRED
    assert connection.ssl_context.check_hostname is True


def test_the_sentinel_pool_still_makes_sentinel_connections() -> None:
    with _settings(REDIS_SENTINEL_HOSTS=[("s1", 26379)]):
        pool = redis_pool._build_async_redis_connection().connection_pool
    assert pool.max_connections == _CONNECTIONS
    assert isinstance(pool.make_connection(), SentinelManagedConnection)
