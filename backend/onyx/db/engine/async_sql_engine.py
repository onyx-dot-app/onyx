import asyncio
import socket
import sys
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import asyncpg
from sqlalchemy import event, pool
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from onyx.configs.app_configs import (
    POSTGRES_API_SERVER_POOL_OVERFLOW,
    POSTGRES_API_SERVER_POOL_SIZE,
    POSTGRES_CONNECT_TIMEOUT_SECONDS,
    POSTGRES_POOL_PRE_PING,
    POSTGRES_POOL_RECYCLE,
    POSTGRES_TCP_KEEPALIVES,
    POSTGRES_TCP_KEEPALIVES_COUNT,
    POSTGRES_TCP_KEEPALIVES_IDLE,
    POSTGRES_TCP_KEEPALIVES_INTERVAL,
    POSTGRES_TCP_USER_TIMEOUT_MS,
    POSTGRES_USE_NULL_POOL,
)
from onyx.db.engine.iam_auth import make_provide_iam_token_async
from onyx.db.engine.pg_ssl import create_pg_ssl_context
from onyx.db.engine.shard_registry import (
    EngineCreationHooks,
    ShardSpec,
    get_default_shard_name,
    get_shard_spec,
    is_sharded,
    pool_budget_for_shard,
    shard_app_name,
)
from onyx.db.engine.shard_routing import get_shard_for_tenant
from onyx.db.engine.sql_engine import (
    ASYNC_DB_API,
    USE_IAM_AUTH,
    SqlEngine,
    build_connection_string,
    require_tenant_schema,
    requires_schema_translation,
)
from shared_configs.contextvars import get_optional_tenant_id

_ASYNC_ENGINES: dict[str, AsyncEngine] = {}
_ASYNC_ENGINES_LOCK = threading.Lock()


def _snapshot_async_engines() -> list[tuple[str, AsyncEngine]]:
    # Under the engines lock: a consistent snapshot without relying on the
    # GIL making dict iteration atomic.
    with _ASYNC_ENGINES_LOCK:
        return list(_ASYNC_ENGINES.items())


async_engine_hooks: EngineCreationHooks[AsyncEngine] = EngineCreationHooks(
    _snapshot_async_engines
)


def _set_keepalive_options(sock: socket.socket) -> None:
    """Set the options that libpq takes from `psycopg2_keepalive_connect_args`."""
    # macOS does not have these options. A Unix socket has no TCP options.
    if sys.platform != "linux" or sock.family == socket.AF_UNIX:
        return
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for option, value in (
        (socket.TCP_KEEPIDLE, POSTGRES_TCP_KEEPALIVES_IDLE),
        (socket.TCP_KEEPINTVL, POSTGRES_TCP_KEEPALIVES_INTERVAL),
        (socket.TCP_KEEPCNT, POSTGRES_TCP_KEEPALIVES_COUNT),
        (socket.TCP_USER_TIMEOUT, POSTGRES_TCP_USER_TIMEOUT_MS),
    ):
        sock.setsockopt(socket.IPPROTO_TCP, option, value)


class KeepaliveConnection(asyncpg.Connection):
    """asyncpg has no argument for socket options, but it gives the transport to
    its `connection_class`."""

    __slots__ = ()

    def __init__(
        self,
        protocol: Any,
        transport: asyncio.BaseTransport,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__(protocol, transport, *args, **kwargs)
        _set_keepalive_options(transport.get_extra_info("socket"))


def _build_async_engine(spec: ShardSpec) -> AsyncEngine:
    app_name = shard_app_name(SqlEngine.get_app_name(), "async", spec.name)

    connection_string = build_connection_string(
        db_api=ASYNC_DB_API,
        user=spec.user,
        password=spec.password,
        host=spec.host,
        port=spec.port,
        db=spec.db,
        use_iam_auth=USE_IAM_AUTH,
    )

    connect_args: dict[str, Any] = {}
    if app_name:
        connect_args["server_settings"] = {"application_name": app_name}

    connect_args["ssl"] = create_pg_ssl_context()

    # Disable asyncpg's named prepared-statement cache. Cache-vs-server
    # desync produces intermittent `MissingGreenlet` /
    # `prepared statement does not exist` errors under poolers and on
    # cold async connects.
    connect_args["statement_cache_size"] = 0

    if POSTGRES_TCP_KEEPALIVES:
        connect_args["timeout"] = POSTGRES_CONNECT_TIMEOUT_SECONDS
        connect_args["connection_class"] = KeepaliveConnection

    engine_kwargs = {
        "connect_args": connect_args,
        "pool_pre_ping": POSTGRES_POOL_PRE_PING,
        "pool_recycle": POSTGRES_POOL_RECYCLE,
    }

    if POSTGRES_USE_NULL_POOL:
        engine_kwargs["poolclass"] = pool.NullPool
    else:
        (
            engine_kwargs["pool_size"],
            engine_kwargs["max_overflow"],
        ) = pool_budget_for_shard(
            spec.name, POSTGRES_API_SERVER_POOL_SIZE, POSTGRES_API_SERVER_POOL_OVERFLOW
        )

    engine = create_async_engine(connection_string, **engine_kwargs)

    if USE_IAM_AUTH:
        # Bound to this shard's coordinates: an RDS IAM token is only valid for the
        # host/port/user it was minted for, so the global POSTGRES_* values would be
        # rejected for a shard on a different instance.
        event.listen(
            engine.sync_engine,
            "do_connect",
            make_provide_iam_token_async(spec.host, spec.port, spec.user),
        )

    return engine


def get_async_engine_for_shard(shard_name: str) -> AsyncEngine:
    engine = _ASYNC_ENGINES.get(shard_name)
    if engine is not None:
        return engine

    with _ASYNC_ENGINES_LOCK:
        # Re-check: another coroutine may have built it while we waited. The lock has
        # to span build-and-store as a unit — see ShardRegistry.get_engine.
        engine = _ASYNC_ENGINES.get(shard_name)
        if engine is not None:
            return engine

        engine = _build_async_engine(get_shard_spec(shard_name))
        _ASYNC_ENGINES[shard_name] = engine
    async_engine_hooks.notify(shard_name, engine)
    return engine


async def get_async_engine_for_tenant(tenant_id: str) -> AsyncEngine:
    """Async engine for the database holding this tenant's schema.

    Shard resolution does synchronous Redis and catalog I/O on a cache miss, so it is
    offloaded rather than run on the event loop — otherwise one miss stalls every
    other request on the worker, and an invalidation stalls all of them at once.
    Single-shard deployments resolve without any I/O and skip the hop.
    """
    if not is_sharded():
        return get_async_engine_for_shard(get_default_shard_name())
    shard_name = await asyncio.to_thread(get_shard_for_tenant, tenant_id)
    return get_async_engine_for_shard(shard_name)


def get_sqlalchemy_async_engine() -> AsyncEngine:
    """Async engine for the default shard.

    Kept for callers that are not tenant-scoped. Anything that touches per-tenant
    data must go through `get_async_engine_for_tenant`, or it will read and write
    the default database regardless of where the tenant actually lives.
    """
    return get_async_engine_for_shard(get_default_shard_name())


def abandon_async_engines() -> None:
    """Drop the cached async engines without closing their connections.

    For when the loop that owns them is gone — a forked child, or a test whose event
    loop has been closed. Awaiting `dispose()` there fails, because asyncpg schedules
    the close on the originating loop. Prefer `reset_sqlalchemy_async_engine` whenever
    that loop is still running.
    """
    global _ASYNC_ENGINES
    with _ASYNC_ENGINES_LOCK:
        _ASYNC_ENGINES = {}


async def reset_sqlalchemy_async_engine() -> None:
    """Dispose every per-shard async engine and drop the references so a
    subsequent ``get_sqlalchemy_async_engine()`` rebuilds them from scratch.

    Must be awaited so asyncpg's pool can close its connections (rather than
    leaking them when the worker exits — uvicorn ``--reload`` exercises this
    path on every file change).
    """
    global _ASYNC_ENGINES
    with _ASYNC_ENGINES_LOCK:
        engines = list(_ASYNC_ENGINES.values())
        _ASYNC_ENGINES = {}
    for engine in engines:
        await engine.dispose()


@asynccontextmanager
async def get_async_session_context_manager(
    tenant_id: str | None = None,
) -> AsyncGenerator[AsyncSession, None]:
    tenant_id = require_tenant_schema(
        get_optional_tenant_id() if tenant_id is None else tenant_id
    )
    engine = await get_async_engine_for_tenant(tenant_id)

    # An engine-bound session releases its connection between transactions,
    # including while the caller streams a response.
    if requires_schema_translation(tenant_id):
        engine = engine.execution_options(schema_translate_map={None: tenant_id})
    async with AsyncSession(bind=engine, expire_on_commit=False) as async_session:
        yield async_session
