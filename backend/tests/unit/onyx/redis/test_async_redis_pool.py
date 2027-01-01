"""The async client waits for a connection when all connections are in use."""

import asyncio
import ssl
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

import anyio
import pytest
from redis import asyncio as aioredis
from redis.asyncio.connection import SSLConnection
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


@contextmanager
def _slow_redis(reply: asyncio.Event) -> Iterator[asyncio.Event]:
    """Connections that need no server. A command ends when `reply` is set. Yields
    an event that is set when all connections are in use."""
    all_in_use = asyncio.Event()
    running = 0

    async def no_connect(_pool: object, _connection: object) -> None:
        return None

    async def answer(*_args: object, **_kwargs: object) -> bytes:
        nonlocal running
        running += 1
        if running == _CONNECTIONS:
            all_in_use.set()
        await reply.wait()
        return b"value"

    with (
        patch.object(aioredis.ConnectionPool, "ensure_connection", no_connect),
        patch.object(aioredis.Redis, "_send_command_parse_response", answer),
    ):
        yield all_in_use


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
        with _slow_redis(reply) as all_in_use:
            calls = [asyncio.create_task(_get(client)) for _ in range(20)]
            await all_in_use.wait()
            in_use = client.connection_pool._in_use_connections
            assert len(in_use) == _CONNECTIONS
            assert not any(call.done() for call in calls)
            reply.set()
            assert await asyncio.gather(*calls) == [b"value"] * 20
            assert not in_use

    asyncio.run(run())


def test_the_wait_for_a_connection_has_a_limit(
    build_client: Callable[[], aioredis.Redis],
) -> None:
    async def run() -> None:
        with patch.object(redis_pool, "_ASYNC_POOL_WAIT_SECONDS", 0.05):
            client = build_client()
        reply = asyncio.Event()
        with _slow_redis(reply) as all_in_use:
            holders = [asyncio.create_task(_get(client)) for _ in range(_CONNECTIONS)]
            await all_in_use.wait()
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
        with _slow_redis(reply):
            # An anyio scope, as in Starlette: it cancels at each await again.
            with anyio.move_on_after(0.05):
                async with anyio.create_task_group() as group:
                    for _ in range(20):
                        group.start_soon(_get, client)
            assert not client.connection_pool._in_use_connections
            reply.set()
            assert await asyncio.gather(*[_get(client) for _ in range(20)])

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
