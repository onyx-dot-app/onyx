import asyncio
import copy
import json
import threading
import time
import uuid
from typing import Any, Optional, cast

import redis
from fastapi import Request
from redis import asyncio as aioredis
from redis.asyncio.retry import Retry as AsyncRetry
from redis.asyncio.sentinel import Sentinel as AsyncSentinel
from redis.backoff import ExponentialBackoff, NoBackoff
from redis.client import Redis
from redis.connection import AbstractConnection
from redis.exceptions import BusyLoadingError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.lock import Lock as RedisLock
from redis.retry import Retry
from redis.sentinel import (
    Sentinel,
    SentinelManagedConnection,
    SentinelManagedSSLConnection,
)

from onyx.auth.constants import (
    API_KEY_HEADER_ALTERNATIVE_NAME,
    API_KEY_HEADER_NAME,
    BEARER_PREFIX,
)
from onyx.configs.app_configs import (
    REDIS_AUTH_KEY_PREFIX,
    REDIS_DB_NUMBER,
    REDIS_HEALTH_CHECK_INTERVAL,
    REDIS_HOST,
    REDIS_PASSWORD,
    REDIS_POOL_MAX_CONNECTIONS,
    REDIS_PORT,
    REDIS_REPLICA_HOST,
    REDIS_SENTINEL_HOSTS,
    REDIS_SENTINEL_MASTER_NAME,
    REDIS_SENTINEL_PASSWORD,
    REDIS_SOCKET_TIMEOUT_KWARGS,
    REDIS_SSL,
    REDIS_SSL_CA_CERTS,
    REDIS_SSL_CERT_REQS,
    REDIS_SSL_CERTFILE,
    REDIS_SSL_CHECK_HOSTNAME,
    REDIS_SSL_KEYFILE,
    USE_REDIS_IAM_AUTH,
)
from onyx.configs.constants import (
    FASTAPI_USERS_AUTH_COOKIE_NAME,
    REDIS_SOCKET_KEEPALIVE_OPTIONS,
)
from onyx.redis.iam_auth import (
    configure_redis_iam_auth,
    create_redis_ssl_context_if_iam,
)
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.utils.logger import setup_logger
from onyx.voice.interface import VoiceSessionPolicy
from shared_configs.configs import DEFAULT_REDIS_PREFIX
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

SCAN_ITER_COUNT_DEFAULT = 4096


def _pool_retry_kwargs(operation_timeout: float | None = None) -> dict[str, Any]:
    """Connection retry settings for a pool.

    redis-py reads retries from the pool's connections and ignores ``retry``
    passed to ``redis.Redis(connection_pool=...)``.

    Commands retry only BusyLoadingError, which Redis returns without running
    the command while it loads its snapshot after a restart or failover. Other
    connection errors and timeouts can arrive after the command ran, so a
    retry could apply a write twice. The pool connection classes also retry
    ConnectionError in health check PINGs and Sentinel reconnects (see
    ``_ReconnectRetryMixin``).

    Timeout pools scale the backoff so that all retry sleeps take less than
    the operation timeout.
    """
    backoff = (
        ExponentialBackoff(cap=2.0, base=0.1)
        if operation_timeout is None
        else ExponentialBackoff(cap=operation_timeout / 4, base=operation_timeout / 20)
    )
    return {
        "retry": Retry(backoff, retries=3, supported_errors=(BusyLoadingError,)),
    }


class _ReconnectRetryMixin(AbstractConnection):
    """Retry ConnectionError in health check PINGs and Sentinel reconnects.

    redis-py 6 retries a command on every error that ``self.retry`` supports,
    so the pools give ``self.retry`` only BusyLoadingError. PINGs and
    reconnects send no command, so they can also retry ConnectionError. The
    health check PINGs connections idle longer than
    REDIS_HEALTH_CHECK_INTERVAL, so dropped idle connections reconnect.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._reconnect_retry = copy.deepcopy(self.retry)
        self._reconnect_retry.update_supported_errors([RedisConnectionError])

    def check_health(self) -> None:
        if self.health_check_interval and time.monotonic() > self.next_health_check:
            self._reconnect_retry.call_with_retry(self._send_ping, self._ping_failed)


class _Connection(_ReconnectRetryMixin, redis.Connection):
    pass


class _SSLConnection(_ReconnectRetryMixin, redis.SSLConnection):
    pass


class _SentinelConnection(_ReconnectRetryMixin, SentinelManagedConnection):
    def connect(self) -> None:
        self._reconnect_retry.call_with_retry(self._connect_retry, lambda _: None)


class _SentinelSSLConnection(_SentinelConnection, SentinelManagedSSLConnection):
    pass


def _redis_ssl_connect_kwargs() -> dict[str, Any]:
    """Native redis-py ssl_* kwargs for a TLS Redis connection, shared by the
    Sentinel sync + async paths (the direct pool builds these inline)."""
    kwargs: dict[str, Any] = {
        "ssl": True,
        "ssl_cert_reqs": REDIS_SSL_CERT_REQS,
        "ssl_check_hostname": REDIS_SSL_CHECK_HOSTNAME,
    }
    if REDIS_SSL_CA_CERTS:
        kwargs["ssl_ca_certs"] = REDIS_SSL_CA_CERTS
    if REDIS_SSL_CERTFILE:
        kwargs["ssl_certfile"] = REDIS_SSL_CERTFILE
        kwargs["ssl_keyfile"] = REDIS_SSL_KEYFILE
    return kwargs


def _sentinel_connection_kwargs() -> tuple[dict[str, Any], dict[str, Any]]:
    """Build (connection_kwargs, sentinel_kwargs) for a Sentinel.

    connection_kwargs apply to the master/replica data connections;
    sentinel_kwargs apply to the connections to the sentinel nodes themselves.
    TLS (when enabled), socket deadlines, and the relevant auth apply to both.
    """
    connection_kwargs: dict[str, Any] = {
        "password": REDIS_PASSWORD or None,
        "socket_keepalive": True,
        "socket_keepalive_options": REDIS_SOCKET_KEEPALIVE_OPTIONS,
        "health_check_interval": REDIS_HEALTH_CHECK_INTERVAL,
        **REDIS_SOCKET_TIMEOUT_KWARGS,
    }
    # Passing sentinel_kwargs (needed for sentinel auth and TLS) disables redis-py's
    # copy of socket_* options from connection_kwargs, so seed the deadlines here too.
    sentinel_kwargs: dict[str, Any] = dict(REDIS_SOCKET_TIMEOUT_KWARGS)
    if REDIS_SENTINEL_PASSWORD:
        sentinel_kwargs["password"] = REDIS_SENTINEL_PASSWORD
    if REDIS_SSL:
        ssl_kwargs = _redis_ssl_connect_kwargs()
        connection_kwargs.update(ssl_kwargs)
        sentinel_kwargs.update(ssl_kwargs)
    return connection_kwargs, sentinel_kwargs


class RedisPool:
    _instance: Optional["RedisPool"] = None
    _lock: threading.Lock = threading.Lock()
    _pool: redis.ConnectionPool
    _replica_pool: redis.ConnectionPool

    def __new__(cls) -> "RedisPool":
        if not cls._instance:
            with cls._lock:
                if not cls._instance:
                    cls._instance = super(RedisPool, cls).__new__(cls)
                    cls._instance._init_pools()
        return cls._instance

    def _init_pools(self) -> None:
        self._pool = RedisPool.create_pool(ssl=REDIS_SSL)
        self._timeout_pools: dict[float, redis.ConnectionPool] = {}
        self._timeout_pool_lock = threading.Lock()
        self._replica_pool = RedisPool.create_pool(
            host=REDIS_REPLICA_HOST, ssl=REDIS_SSL, replica=True
        )

    def get_client(
        self, tenant_id: str, *, operation_timeout_s: float | None = None
    ) -> TenantRedisClient:
        pool = (
            self._pool
            if operation_timeout_s is None
            else self._get_timeout_pool(operation_timeout_s)
        )
        return TenantRedisClient(tenant_id, redis.Redis(connection_pool=pool))

    def _get_timeout_pool(self, operation_timeout_s: float) -> redis.ConnectionPool:
        """One pool per timeout value, since socket timeouts are set per connection."""
        with self._timeout_pool_lock:
            pool = self._timeout_pools.get(operation_timeout_s)
            if pool is None:
                pool = RedisPool.create_pool(
                    ssl=REDIS_SSL, operation_timeout=operation_timeout_s
                )
                self._timeout_pools[operation_timeout_s] = pool
            return pool

    def get_replica_client(self, tenant_id: str) -> TenantRedisClient:
        return TenantRedisClient(
            tenant_id,
            redis.Redis(connection_pool=self._replica_pool),
        )

    def get_raw_client(self) -> Redis:
        """
        Returns a Redis client with direct access to the primary connection pool,
        without tenant prefixing.
        """
        return redis.Redis(connection_pool=self._pool)

    def get_raw_replica_client(self) -> Redis:
        """
        Returns a Redis client with direct access to the replica connection pool,
        without tenant prefixing.
        """
        return redis.Redis(connection_pool=self._replica_pool)

    @staticmethod
    def create_pool(
        host: str = REDIS_HOST,
        port: int = REDIS_PORT,
        db: int = REDIS_DB_NUMBER,
        password: str = REDIS_PASSWORD,
        max_connections: int = REDIS_POOL_MAX_CONNECTIONS,
        ssl_ca_certs: str | None = REDIS_SSL_CA_CERTS,
        ssl_cert_reqs: str = REDIS_SSL_CERT_REQS,
        ssl_check_hostname: bool = REDIS_SSL_CHECK_HOSTNAME,
        ssl_certfile: str | None = REDIS_SSL_CERTFILE,
        ssl_keyfile: str | None = REDIS_SSL_KEYFILE,
        ssl: bool = False,
        replica: bool = False,
        operation_timeout: float | None = None,
    ) -> redis.ConnectionPool:
        """
        Create a Redis connection pool with appropriate SSL configuration.
        SSL Configuration Priority:
        1. Sentinel (REDIS_SENTINEL_HOSTS set): connect through Sentinel, which
           discovers the current master/replica and follows failover.
        2. IAM Authentication (USE_REDIS_IAM_AUTH=true): Uses system CA certificates
        3. Regular SSL (REDIS_SSL=true): Uses custom SSL configuration
        4. No SSL: Standard connection without encryption
        Note: IAM authentication automatically enables SSL and takes precedence
        over regular SSL configuration to ensure proper security.

        We use BlockingConnectionPool because it will block and wait for a connection
        rather than error if max_connections is reached. This is far more deterministic
        behavior and aligned with how we want to use Redis (Sentinel mode uses
        redis-py's SentinelConnectionPool instead)."""

        socket_timeouts = (
            {
                "socket_timeout": operation_timeout,
                "socket_connect_timeout": operation_timeout,
            }
            if operation_timeout is not None
            else REDIS_SOCKET_TIMEOUT_KWARGS
        )
        connection_settings = {
            **socket_timeouts,
            **_pool_retry_kwargs(operation_timeout),
        }
        # Using ConnectionPool is not well documented.
        # Useful examples: https://github.com/redis/redis-py/issues/780

        # Handle Sentinel (HA) first — it owns master/replica discovery.
        if REDIS_SENTINEL_HOSTS:
            return RedisPool._create_sentinel_pool(
                db=db,
                max_connections=max_connections,
                replica=replica,
                operation_timeout=operation_timeout,
            )

        # Handle IAM authentication
        if USE_REDIS_IAM_AUTH:
            # For IAM authentication, we don't use password
            # and ensure SSL is enabled with proper context
            ssl_context = create_redis_ssl_context_if_iam()
            return redis.BlockingConnectionPool(
                host=host,
                port=port,
                db=db,
                password=None,  # No password with IAM auth
                max_connections=max_connections,
                timeout=operation_timeout,
                health_check_interval=REDIS_HEALTH_CHECK_INTERVAL,
                socket_keepalive=True,
                socket_keepalive_options=REDIS_SOCKET_KEEPALIVE_OPTIONS,
                connection_class=_SSLConnection,
                ssl_context=ssl_context,  # Use IAM auth SSL context
                **connection_settings,
            )

        if ssl:
            return redis.BlockingConnectionPool(
                host=host,
                port=port,
                db=db,
                password=password,
                max_connections=max_connections,
                timeout=operation_timeout,
                health_check_interval=REDIS_HEALTH_CHECK_INTERVAL,
                socket_keepalive=True,
                socket_keepalive_options=REDIS_SOCKET_KEEPALIVE_OPTIONS,
                connection_class=_SSLConnection,
                ssl_ca_certs=ssl_ca_certs,
                ssl_cert_reqs=ssl_cert_reqs,
                ssl_check_hostname=ssl_check_hostname,
                ssl_certfile=ssl_certfile,
                ssl_keyfile=ssl_keyfile,
                **connection_settings,
            )

        return redis.BlockingConnectionPool(
            host=host,
            port=port,
            db=db,
            password=password,
            max_connections=max_connections,
            timeout=operation_timeout,
            health_check_interval=REDIS_HEALTH_CHECK_INTERVAL,
            socket_keepalive=True,
            socket_keepalive_options=REDIS_SOCKET_KEEPALIVE_OPTIONS,
            connection_class=_Connection,
            **connection_settings,
        )

    @staticmethod
    def _create_sentinel_pool(
        db: int,
        max_connections: int,
        replica: bool,
        operation_timeout: float | None = None,
    ) -> redis.ConnectionPool:
        """Return a SentinelConnectionPool for the master (or a replica) of
        REDIS_SENTINEL_MASTER_NAME. Sentinel discovers the node and re-resolves
        it on failover; the pool plugs into ``redis.Redis(connection_pool=...)``
        like the direct pool."""
        connection_kwargs, sentinel_kwargs = _sentinel_connection_kwargs()
        if operation_timeout is not None:
            for kwargs in (connection_kwargs, sentinel_kwargs):
                kwargs["socket_timeout"] = operation_timeout
                kwargs["socket_connect_timeout"] = operation_timeout
        # discover_master already moves on to the next sentinel node on errors.
        sentinel_kwargs["retry"] = Retry(NoBackoff(), 0)
        connection_kwargs.update(_pool_retry_kwargs(operation_timeout))
        connection_kwargs["connection_class"] = (
            _SentinelSSLConnection if REDIS_SSL else _SentinelConnection
        )
        sentinel = Sentinel(
            REDIS_SENTINEL_HOSTS,
            sentinel_kwargs=sentinel_kwargs,
            **connection_kwargs,
        )
        node = sentinel.slave_for if replica else sentinel.master_for
        client = node(
            REDIS_SENTINEL_MASTER_NAME, db=db, max_connections=max_connections
        )
        return client.connection_pool


redis_pool = RedisPool()


# # Usage example
# redis_pool = RedisPool()
# redis_client = redis_pool.get_client()

# # Example of setting and getting a value
# redis_client.set('key', 'value')
# value = redis_client.get('key')
# print(value.decode())  # Output: 'value'


def get_redis_client(
    *,
    #  This argument will be deprecated in the future
    tenant_id: str | None = None,
) -> TenantRedisClient:
    """
    Returns a Redis client with tenant-specific key prefixing.

    This ensures proper data isolation between tenants by automatically
    prefixing all Redis keys with the tenant ID.

    Use this when working with tenant-specific data that should be
    isolated from other tenants.
    """
    if tenant_id is None:
        tenant_id = get_current_tenant_id()

    return redis_pool.get_client(tenant_id)


def get_redis_replica_client(
    *,
    # this argument will be deprecated in the future
    tenant_id: str | None = None,
) -> TenantRedisClient:
    """
    Returns a Redis replica client with tenant-specific key prefixing.

    Similar to get_redis_client(), but connects to a read replica when available.
    This ensures proper data isolation between tenants by automatically
    prefixing all Redis keys with the tenant ID.

    Use this for read-heavy operations on tenant-specific data.
    """
    if tenant_id is None:
        tenant_id = get_current_tenant_id()

    return redis_pool.get_replica_client(tenant_id)


def get_shared_redis_replica_client() -> TenantRedisClient:
    """
    Returns a Redis replica client with a shared namespace prefix.

    Connects to a read replica when available. Uses a common prefix for all
    keys, creating a shared namespace accessible across all tenants.

    Use this for read-heavy operations on data that should be shared
    across the application.
    """
    return redis_pool.get_replica_client(DEFAULT_REDIS_PREFIX)


def get_raw_redis_client() -> Redis:
    """
    Returns a Redis client that doesn't apply tenant prefixing to keys.

    Use this only when you need to access Redis directly without tenant isolation
    or any key prefixing. Typically needed for integrating with external systems
    or libraries that have inflexible key requirements.

    Warning: Be careful with this client as it bypasses tenant isolation.
    """
    return redis_pool.get_raw_client()


def get_raw_redis_replica_client() -> Redis:
    """
    Returns a Redis replica client that doesn't apply tenant prefixing to keys.

    Similar to get_raw_redis_client(), but connects to a read replica when available.
    Use this for read-heavy operations that need direct Redis access without
    tenant isolation or key prefixing.

    Warning: Be careful with this client as it bypasses tenant isolation.
    """
    return redis_pool.get_raw_replica_client()


# Async Redis connections are cached PER EVENT LOOP, not globally. redis-py binds
# a connection's socket and its asyncio Futures to the loop that first used it, so
# a single client reused across loops raises "got Future attached to a different
# loop" (e.g. an auth-token lookup running under a loop other than the one that
# created the client). Keying by the running loop gives each loop its own client;
# entries for closed loops (e.g. short-lived loops from asyncio.run in tests /
# sync workers) are pruned so the map can't grow unbounded. The guard is a plain
# threading.Lock, NOT an asyncio.Lock (which is itself loop-bound); the
# aioredis.Redis(...) constructor opens no sockets, so building it under a sync
# lock is safe.
_async_redis_connections: dict["asyncio.AbstractEventLoop", aioredis.Redis] = {}
_async_redis_init_lock = threading.Lock()


def _build_async_sentinel_connection() -> aioredis.Redis:
    """Async Redis for the current master of REDIS_SENTINEL_MASTER_NAME, via
    Sentinel (HA / failover-aware)."""
    connection_kwargs, sentinel_kwargs = _sentinel_connection_kwargs()
    connection_kwargs["retry"] = AsyncRetry(NoBackoff(), 0)
    sentinel_kwargs["retry"] = AsyncRetry(NoBackoff(), 0)
    sentinel = AsyncSentinel(
        REDIS_SENTINEL_HOSTS,
        sentinel_kwargs=sentinel_kwargs,
        **connection_kwargs,
    )
    return sentinel.master_for(
        REDIS_SENTINEL_MASTER_NAME,
        db=REDIS_DB_NUMBER,
        max_connections=REDIS_POOL_MAX_CONNECTIONS,
    )


def _build_async_redis_connection() -> aioredis.Redis:
    # Sentinel (HA) takes precedence — it owns master discovery.
    if REDIS_SENTINEL_HOSTS:
        return _build_async_sentinel_connection()

    connection_kwargs: dict[str, Any] = {
        "host": REDIS_HOST,
        "port": REDIS_PORT,
        "db": REDIS_DB_NUMBER,
        "password": REDIS_PASSWORD,
        "max_connections": REDIS_POOL_MAX_CONNECTIONS,
        "health_check_interval": REDIS_HEALTH_CHECK_INTERVAL,
        "socket_keepalive": True,
        "socket_keepalive_options": REDIS_SOCKET_KEEPALIVE_OPTIONS,
        # redis-py 6 retries commands 3 times by default, which can apply a
        # write twice.
        "retry": AsyncRetry(NoBackoff(), 0),
        **REDIS_SOCKET_TIMEOUT_KWARGS,
    }

    if USE_REDIS_IAM_AUTH:
        configure_redis_iam_auth(connection_kwargs)
    elif REDIS_SSL:
        # redis-py's async client builds its own SSLContext from these kwargs;
        # unlike the sync SSLConnection it does NOT accept a prebuilt
        # ssl_context, so passing one is silently ignored (TLS still negotiates
        # but the CA / client cert are dropped). Hand it the native ssl_* params.
        connection_kwargs["ssl"] = True
        connection_kwargs["ssl_cert_reqs"] = REDIS_SSL_CERT_REQS
        connection_kwargs["ssl_check_hostname"] = REDIS_SSL_CHECK_HOSTNAME
        if REDIS_SSL_CA_CERTS:
            connection_kwargs["ssl_ca_certs"] = REDIS_SSL_CA_CERTS
        # Client certificate for mutual TLS, if configured.
        if REDIS_SSL_CERTFILE:
            connection_kwargs["ssl_certfile"] = REDIS_SSL_CERTFILE
            connection_kwargs["ssl_keyfile"] = REDIS_SSL_KEYFILE

    # Create a new Redis connection (or connection pool) with SSL configuration
    return aioredis.Redis(**connection_kwargs)


async def get_async_redis_connection() -> aioredis.Redis:
    """
    Provides a shared async Redis connection for the current event loop, using the
    same configs (host, port, SSL, etc.). The connection is created lazily once per
    loop and reused for all future calls on that loop.
    """
    loop = asyncio.get_running_loop()

    # Fast path: a connection already exists for this loop.
    existing = _async_redis_connections.get(loop)
    if existing is not None:
        return existing

    with _async_redis_init_lock:
        # Double-check inside the lock to avoid creating two clients for the loop.
        existing = _async_redis_connections.get(loop)
        if existing is not None:
            return existing

        # Drop entries for closed loops to keep the map bounded. We can't
        # aclose() them (their connections are bound to the now-dead loop), so
        # we drop the reference and let GC reclaim the sockets. Only the
        # long-lived server loop matters in prod; it never closes.
        for dead_loop in [
            cached_loop
            for cached_loop in _async_redis_connections
            if cached_loop.is_closed()
        ]:
            _async_redis_connections.pop(dead_loop, None)

        connection = _build_async_redis_connection()
        _async_redis_connections[loop] = connection
        return connection


async def log_redis_server_diagnostics() -> None:
    """
    Logs Redis memory/persistence config relevant to session-store health. Reads
    INFO (managed Redis often blocks CONFIG) and tolerates refusal.
    """
    try:
        redis_client = await get_async_redis_connection()
        info = await redis_client.info()
    except Exception as e:
        logger.warning("Could not read Redis INFO for server diagnostics: %s", e)
        return

    maxmemory_policy = info.get("maxmemory_policy", "unknown")
    logger.notice(
        "Redis server config: maxmemory=%s maxmemory_policy=%s aof_enabled=%s "
        "rdb_last_bgsave_status=%s",
        info.get("maxmemory_human", info.get("maxmemory", "unknown")),
        maxmemory_policy,
        info.get("aof_enabled", "unknown"),
        info.get("rdb_last_bgsave_status", "unknown"),
    )
    # ``volatile-*`` policies evict only TTL-bearing keys, and session tokens
    # always carry a TTL, so they are exposed under both policy families.
    if str(maxmemory_policy).startswith(("allkeys", "volatile")):
        logger.warning(
            "Redis maxmemory_policy=%s can evict live session keys under memory "
            "pressure; unexplained sign-outs may be evictions.",
            maxmemory_policy,
        )


async def retrieve_auth_token_data(token: str) -> dict | None:
    """Validate auth token against Redis and return token data.

    Args:
        token: The raw authentication token string.

    Returns:
        Token data dict if valid, None if invalid/expired.
    """
    try:
        redis = await get_async_redis_connection()
        redis_key = REDIS_AUTH_KEY_PREFIX + token
        token_data_str = await redis.get(redis_key)

        if not token_data_str:
            logger.debug("Token key %s not found or expired in Redis", redis_key)
            return None

        return json.loads(token_data_str)
    except json.JSONDecodeError:
        logger.error("Error decoding token data from Redis")
        return None
    except Exception as e:
        logger.error("Unexpected error in retrieve_auth_token_data: %s", str(e))
        raise ValueError(f"Unexpected error in retrieve_auth_token_data: {str(e)}")


async def retrieve_auth_token_data_from_redis(request: Request) -> dict | None:
    """Validate auth token from request cookie. Wrapper for backwards compatibility."""
    token = request.cookies.get(FASTAPI_USERS_AUTH_COOKIE_NAME)
    if not token:
        logger.debug("No auth token cookie found")
        return None
    return await retrieve_auth_token_data(token)


async def retrieve_auth_token_data_from_bearer(request: Request) -> dict | None:
    """Validate a session auth token sent via the ``Authorization: Bearer`` header.

    Mobile clients can't hold the HttpOnly ``fastapiusersauth`` cookie, so they
    send the same opaque session token as a Bearer header. The token value is the
    Redis lookup key, identical to the cookie flow. API keys / PATs are resolved
    earlier by their prefix-based extractor, so a non-session bearer token simply
    misses in Redis and returns None here.
    """
    auth_header = request.headers.get(
        API_KEY_HEADER_ALTERNATIVE_NAME
    ) or request.headers.get(API_KEY_HEADER_NAME)
    if not auth_header or not auth_header.startswith(BEARER_PREFIX):
        return None

    token = auth_header[len(BEARER_PREFIX) :].strip()
    if not token:
        return None
    return await retrieve_auth_token_data(token)


# WebSocket token prefix (separate from regular auth tokens)
REDIS_WS_TOKEN_PREFIX = "ws_token:"
# WebSocket tokens expire after 60 seconds
WS_TOKEN_TTL_SECONDS = 60
# Rate limit: max tokens per user per window
WS_TOKEN_RATE_LIMIT_MAX = 10
WS_TOKEN_RATE_LIMIT_WINDOW_SECONDS = 60
REDIS_WS_TOKEN_RATE_LIMIT_PREFIX = "ws_token_rate:"

# A session member outlives the policy cap by this grace so a slow teardown
# cannot free capacity before the provider session is really gone.
VOICE_SESSION_TTL_GRACE_SECONDS = 60
# How long a caller waits for the admission lock.
VOICE_SESSION_ADMISSION_WAIT_SECONDS = 5
# Lease on the admission lock. The critical section is a few Redis commands,
# so this only matters if Redis itself stalls; it must outlive that stall or
# two admissions could run at once.
VOICE_SESSION_ADMISSION_LEASE_SECONDS = 30


class WsTokenRateLimitExceeded(Exception):
    """Raised when a user exceeds the WS token generation rate limit."""


class VoiceSessionLimitExceeded(Exception):
    """Raised when a voice provider has no local session capacity."""


def _voice_session_keys(*, scope: str, tenant_id: str, user_id: str) -> tuple[str, str]:
    # Concurrency is an account-level quota and a tenant can hold several rows
    # for one account, so the budget is per tenant and provider family.
    base_key = f"voice_sessions:{scope}:tenant:{tenant_id}"
    return base_key, f"{base_key}:user:{user_id}"


def voice_session_member_ttl_seconds(policy: VoiceSessionPolicy) -> float:
    return policy.max_session_seconds + VOICE_SESSION_TTL_GRACE_SECONDS


def voice_session_key_ttl_seconds(policy: VoiceSessionPolicy) -> float:
    return voice_session_member_ttl_seconds(policy) + VOICE_SESSION_TTL_GRACE_SECONDS


async def acquire_voice_session(*, policy: VoiceSessionPolicy, user_id: str) -> str:
    """Reserve local capacity for one session under the provider's policy.

    Members are scored by expiry so a session whose release never ran still
    frees its slot. The lock keeps the prune, count and add atomic across
    API replicas.
    """
    redis = await get_async_redis_connection()
    tenant_id = get_current_tenant_id()
    tenant_key, user_key = _voice_session_keys(
        scope=policy.scope, tenant_id=tenant_id, user_id=user_id
    )
    session_member_id = uuid.uuid4().hex
    now_ms = int(time.time() * 1000)
    expires_at_ms = now_ms + int(voice_session_member_ttl_seconds(policy) * 1000)
    key_ttl_seconds = int(voice_session_key_ttl_seconds(policy))

    async with redis.lock(
        f"{tenant_key}:lock",
        timeout=VOICE_SESSION_ADMISSION_LEASE_SECONDS,
        blocking_timeout=VOICE_SESSION_ADMISSION_WAIT_SECONDS,
    ):
        await redis.zremrangebyscore(tenant_key, "-inf", now_ms)
        await redis.zremrangebyscore(user_key, "-inf", now_ms)
        if await redis.zcard(tenant_key) >= policy.tenant_concurrency_limit:
            raise VoiceSessionLimitExceeded(policy.limit_message)
        if await redis.zcard(user_key) >= policy.user_concurrency_limit:
            raise VoiceSessionLimitExceeded(policy.limit_message)
        # MULTI/EXEC so a reservation is written to both keys or to neither;
        # a half-written member would hold quota until its TTL with no id to
        # release it.
        async with redis.pipeline(transaction=True) as pipe:
            pipe.zadd(tenant_key, {session_member_id: expires_at_ms})
            pipe.zadd(user_key, {session_member_id: expires_at_ms})
            pipe.expire(tenant_key, key_ttl_seconds)
            pipe.expire(user_key, key_ttl_seconds)
            await pipe.execute()
    return session_member_id


async def release_voice_session(
    *, policy: VoiceSessionPolicy, user_id: str, session_member_id: str
) -> None:
    """Release local capacity reserved by acquire_voice_session."""
    redis = await get_async_redis_connection()
    tenant_id = get_current_tenant_id()
    tenant_key, user_key = _voice_session_keys(
        scope=policy.scope, tenant_id=tenant_id, user_id=user_id
    )
    await redis.zrem(tenant_key, session_member_id)
    await redis.zrem(user_key, session_member_id)


async def store_ws_token(token: str, user_id: str) -> None:
    """Store a short-lived WebSocket authentication token in Redis.

    Args:
        token: The generated WS token.
        user_id: The user ID to associate with this token.

    Raises:
        WsTokenRateLimitExceeded: If the user has exceeded the rate limit.
    """
    redis = await get_async_redis_connection()

    # Atomically increment and check rate limit to avoid TOCTOU races
    rate_limit_key = REDIS_WS_TOKEN_RATE_LIMIT_PREFIX + user_id
    pipe = redis.pipeline()
    pipe.incr(rate_limit_key)
    pipe.expire(rate_limit_key, WS_TOKEN_RATE_LIMIT_WINDOW_SECONDS)
    results = await pipe.execute()
    new_count = results[0]

    if new_count > WS_TOKEN_RATE_LIMIT_MAX:
        # Over limit — decrement back since we won't use this slot
        await redis.decr(rate_limit_key)
        logger.warning("WS token rate limit exceeded for user %s", user_id)
        raise WsTokenRateLimitExceeded(
            f"Rate limit exceeded. Maximum {WS_TOKEN_RATE_LIMIT_MAX} tokens per minute."
        )

    redis_key = REDIS_WS_TOKEN_PREFIX + token
    token_data = json.dumps(
        {
            "sub": user_id,
            "tenant_id": get_current_tenant_id(),
        }
    )
    await redis.set(redis_key, token_data, ex=WS_TOKEN_TTL_SECONDS)


async def retrieve_ws_token_data(token: str) -> dict | None:
    """Validate a WebSocket token and return the token data.

    This uses GETDEL for atomic get-and-delete to prevent race conditions
    where the same token could be used twice.

    Args:
        token: The WS token to validate.

    Returns:
        Token data dict with 'sub' (user ID) if valid, None if invalid/expired.
    """
    try:
        redis = await get_async_redis_connection()
        redis_key = REDIS_WS_TOKEN_PREFIX + token

        # Atomic get-and-delete to prevent race conditions (Redis 6.2+)
        token_data_str = await redis.getdel(redis_key)

        if not token_data_str:
            return None

        return json.loads(token_data_str)
    except json.JSONDecodeError:
        logger.error("Error decoding WS token data from Redis")
        return None
    except Exception as e:
        logger.error("Unexpected error in retrieve_ws_token_data: %s", str(e))
        return None


def redis_lock_dump(lock: RedisLock, r: TenantRedisClient) -> None:
    # Diagnostic logging for lock errors. `lock.name` is the prefixed name so we
    # read through the raw client to avoid the prefix being applied a second
    # time (idempotent prefixing handles it either way, but the raw client is
    # the more honest call here).
    name = lock.name
    raw = r.raw_client
    ttl = raw.ttl(name)
    locked = lock.locked()
    owned = lock.owned()
    local_token: str | None = lock.local.token

    remote_token_raw = raw.get(name)
    if remote_token_raw:
        remote_token_bytes = cast(bytes, remote_token_raw)
        remote_token = remote_token_bytes.decode("utf-8")
    else:
        remote_token = None

    logger.warning(
        "RedisLock diagnostic: name=%s locked=%s owned=%s local_token=%s remote_token=%s ttl=%s",
        name,
        locked,
        owned,
        local_token,
        remote_token,
        ttl,
    )
