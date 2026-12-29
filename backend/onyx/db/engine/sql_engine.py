import os
import re
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import event, pool
from sqlalchemy.engine import Connection, Engine, create_engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from onyx.configs.app_configs import (
    DB_READONLY_PASSWORD,
    DB_READONLY_USER,
    LOG_POSTGRES_CONN_COUNTS,
    LOG_POSTGRES_LATENCY,
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_POOL_PRE_PING,
    POSTGRES_POOL_RECYCLE,
    POSTGRES_PORT,
    POSTGRES_TCP_KEEPALIVES,
    POSTGRES_TCP_KEEPALIVES_COUNT,
    POSTGRES_TCP_KEEPALIVES_IDLE,
    POSTGRES_TCP_KEEPALIVES_INTERVAL,
    POSTGRES_USE_NULL_POOL,
    POSTGRES_USER,
)
from onyx.configs.constants import POSTGRES_UNKNOWN_APP_NAME
from onyx.db.engine.iam_auth import provide_iam_token
from onyx.db.engine.pg_ssl import pg_ssl_psycopg2_connect_args
from onyx.db.engine.shard_registry import (
    ShardRegistry,
    get_catalog_engine,
    get_engine_for_shard,
)
from onyx.db.engine.shard_routing import get_engine_for_tenant
from onyx.db.engine.tenant_utils import is_workspace_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.utils import BasicAuthenticationError
from onyx.utils.logger import setup_logger
from shared_configs.configs import (
    MULTI_TENANT,
    POSTGRES_DEFAULT_SCHEMA,
    POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
)
from shared_configs.contextvars import (
    CURRENT_TENANT_ID_CONTEXTVAR,
    get_optional_tenant_id,
)

logger = setup_logger()


SCHEMA_NAME_REGEX = re.compile(r"^[a-zA-Z0-9_-]+$")


def is_valid_schema_name(name: str) -> bool:
    return SCHEMA_NAME_REGEX.match(name) is not None


SYNC_DB_API = "psycopg2"
ASYNC_DB_API = "asyncpg"

# why isn't this in configs?
USE_IAM_AUTH = os.getenv("USE_IAM_AUTH", "False").lower() == "true"


def psycopg2_keepalive_connect_args() -> dict[str, int]:
    """libpq client-side TCP keepalive parameters for the sync engine.

    Returns an empty dict when keepalives are disabled. See the docstring
    on `POSTGRES_TCP_KEEPALIVES` in `app_configs.py` for the motivation.
    """
    if not POSTGRES_TCP_KEEPALIVES:
        return {}
    return {
        "keepalives": 1,
        "keepalives_idle": POSTGRES_TCP_KEEPALIVES_IDLE,
        "keepalives_interval": POSTGRES_TCP_KEEPALIVES_INTERVAL,
        "keepalives_count": POSTGRES_TCP_KEEPALIVES_COUNT,
    }


def _merge_psycopg2_connect_args(
    extra_engine_kwargs: dict[str, Any],
) -> dict[str, Any] | None:
    """Build the final psycopg2 ``connect_args`` for engine init.

    Pops any caller-supplied ``connect_args`` from ``extra_engine_kwargs``
    so the subsequent ``.update()`` of engine kwargs doesn't overwrite the
    merged value. Caller-supplied entries win on key conflicts.
    """
    caller_connect_args = extra_engine_kwargs.pop("connect_args", None) or {}
    merged: dict[str, Any] = {
        **psycopg2_keepalive_connect_args(),
        **pg_ssl_psycopg2_connect_args(),
        **caller_connect_args,
    }
    return merged or None


def build_connection_string(
    *,
    db_api: str = ASYNC_DB_API,
    user: str = POSTGRES_USER,
    password: str = POSTGRES_PASSWORD,
    host: str = POSTGRES_HOST,
    port: str = POSTGRES_PORT,
    db: str = POSTGRES_DB,
    app_name: str | None = None,
    use_iam_auth: bool = USE_IAM_AUTH,
    region: str = "us-west-2",  # noqa: ARG001
) -> str:
    if use_iam_auth:
        base_conn_str = f"postgresql+{db_api}://{user}@{host}:{port}/{db}"
    else:
        base_conn_str = f"postgresql+{db_api}://{user}:{password}@{host}:{port}/{db}"

    # For asyncpg, do not include application_name in the connection string
    if app_name and db_api != "asyncpg":
        if "?" in base_conn_str:
            return f"{base_conn_str}&application_name={app_name}"
        else:
            return f"{base_conn_str}?application_name={app_name}"
    return base_conn_str


if LOG_POSTGRES_LATENCY:

    @event.listens_for(Engine, "before_cursor_execute")
    def before_cursor_execute(
        conn,
        cursor,  # noqa: ARG001
        statement,  # noqa: ARG001
        parameters,  # noqa: ARG001
        context,  # noqa: ARG001
        executemany,  # noqa: ARG001
    ):
        conn.info["query_start_time"] = time.time()

    @event.listens_for(Engine, "after_cursor_execute")
    def after_cursor_execute(
        conn,
        cursor,  # noqa: ARG001
        statement,
        parameters,  # noqa: ARG001
        context,  # noqa: ARG001
        executemany,  # noqa: ARG001
    ):
        total_time = time.time() - conn.info["query_start_time"]
        if total_time > 0.1:
            logger.debug(
                "Query Complete: %s\n\nTotal Time: %s seconds",
                statement,
                format(total_time, ".4f"),
            )


if LOG_POSTGRES_CONN_COUNTS:
    checkout_count = 0
    checkin_count = 0

    @event.listens_for(Engine, "checkout")
    def log_checkout(
        dbapi_connection,  # noqa: ARG001
        connection_record,  # noqa: ARG001
        connection_proxy,
    ):
        global checkout_count
        checkout_count += 1

        active_connections = connection_proxy._pool.checkedout()
        idle_connections = connection_proxy._pool.checkedin()
        pool_size = connection_proxy._pool.size()
        logger.debug(
            "Connection Checkout\n"
            "Active Connections: %s;\n"
            "Idle: %s;\n"
            "Pool Size: %s;\n"
            "Total connection checkouts: %s",
            active_connections,
            idle_connections,
            pool_size,
            checkout_count,
        )

    @event.listens_for(Engine, "checkin")
    def log_checkin(dbapi_connection, connection_record):  # noqa: ARG001
        global checkin_count
        checkin_count += 1
        logger.debug("Total connection checkins: %s", checkin_count)


class EngineProfile(BaseModel):
    """How the default engine was built, so shard engines can mirror it.

    Recorded at ``init_engine`` time because pool sizing, keepalives and SSL settings
    are assembled from several sources and a shard engine that diverged from the
    default would be a subtle production hazard.
    """

    model_config = ConfigDict(strict=True, frozen=True)

    use_iam: bool
    engine_kwargs: dict[str, Any]


class SqlEngine:
    _engine: Engine | None = None
    _readonly_engine: Engine | None = None
    _lock: threading.Lock = threading.Lock()
    _readonly_lock: threading.Lock = threading.Lock()
    _app_name: str = POSTGRES_UNKNOWN_APP_NAME
    _engine_profile: EngineProfile | None = None

    @classmethod
    def init_engine(
        cls,
        pool_size: int,
        max_overflow: int,
        app_name: str | None = None,  # noqa: ARG003
        db_api: str = SYNC_DB_API,
        use_iam: bool = USE_IAM_AUTH,
        connection_string: str | None = None,
        **extra_engine_kwargs: Any,
    ) -> None:
        """NOTE: enforce that pool_size and pool_max_overflow are passed in. These are
        important args, and if incorrectly specified, we have run into hitting the pool
        limit / using too many connections and overwhelming the database.

        Specifying connection_string directly will cause some of the other parameters
        to be ignored.
        """
        with cls._lock:
            if cls._engine:
                return

            if not connection_string:
                connection_string = build_connection_string(
                    db_api=db_api,
                    app_name=cls._app_name + "_sync",
                    use_iam_auth=use_iam,
                )

            final_engine_kwargs: dict[str, Any] = {}

            # Seed psycopg2 client-side TCP keepalives so the kernel keeps
            # the TCP path to PgBouncer warm and detects dead sockets
            # before the next query — without this, a long inter-query gap
            # (e.g. minutes of embedding + vector-db writes between
            # docprocessing batches) lets the pooler reap the server-side
            # connection and the next SELECT fails mid-flight.
            # Only relevant for the sync psycopg2 engine; asyncpg doesn't
            # accept libpq-style keepalive params.
            if db_api == SYNC_DB_API:
                merged_connect_args = _merge_psycopg2_connect_args(extra_engine_kwargs)
                if merged_connect_args is not None:
                    final_engine_kwargs["connect_args"] = merged_connect_args

            if POSTGRES_USE_NULL_POOL:
                # if null pool is specified, then we need to make sure that
                # we remove any passed in kwargs related to pool size that would
                # cause the initialization to fail
                final_engine_kwargs.update(extra_engine_kwargs)

                final_engine_kwargs["poolclass"] = pool.NullPool
                if "pool_size" in final_engine_kwargs:
                    del final_engine_kwargs["pool_size"]
                if "max_overflow" in final_engine_kwargs:
                    del final_engine_kwargs["max_overflow"]
            else:
                # The default shard keeps the configured budget in full. Extra shards
                # get their own against their own database — see pool_budget_for_shard.
                final_engine_kwargs["pool_size"] = pool_size
                final_engine_kwargs["max_overflow"] = max_overflow
                final_engine_kwargs["pool_pre_ping"] = POSTGRES_POOL_PRE_PING
                final_engine_kwargs["pool_recycle"] = POSTGRES_POOL_RECYCLE

                final_engine_kwargs.update(extra_engine_kwargs)

            logger.info("Creating engine with kwargs: %s", final_engine_kwargs)
            engine = create_engine(connection_string, **final_engine_kwargs)

            if use_iam:
                event.listen(engine, "do_connect", provide_iam_token)

            cls._engine = engine
            cls._engine_profile = EngineProfile(
                use_iam=use_iam, engine_kwargs=dict(final_engine_kwargs)
            )

    @classmethod
    def init_readonly_engine(
        cls,
        pool_size: int,
        max_overflow: int,
        **extra_engine_kwargs: Any,
    ) -> None:
        """NOTE: enforce that pool_size and pool_max_overflow are passed in. These are
        important args, and if incorrectly specified, we have run into hitting the pool
        limit / using too many connections and overwhelming the database."""
        with cls._readonly_lock:
            if cls._readonly_engine:
                return

            if not DB_READONLY_USER or not DB_READONLY_PASSWORD:
                raise ValueError(
                    "Custom database user credentials not configured in environment variables"
                )

            connection_string = build_connection_string(
                user=DB_READONLY_USER,
                password=DB_READONLY_PASSWORD,
                use_iam_auth=False,  # Custom users typically don't use IAM auth
                db_api=SYNC_DB_API,  # Explicitly use sync DB API
            )

            final_engine_kwargs: dict[str, Any] = {}

            merged_connect_args = _merge_psycopg2_connect_args(extra_engine_kwargs)
            if merged_connect_args is not None:
                final_engine_kwargs["connect_args"] = merged_connect_args

            if POSTGRES_USE_NULL_POOL:
                # if null pool is specified, then we need to make sure that
                # we remove any passed in kwargs related to pool size that would
                # cause the initialization to fail
                final_engine_kwargs.update(extra_engine_kwargs)

                final_engine_kwargs["poolclass"] = pool.NullPool
                if "pool_size" in final_engine_kwargs:
                    del final_engine_kwargs["pool_size"]
                if "max_overflow" in final_engine_kwargs:
                    del final_engine_kwargs["max_overflow"]
            else:
                final_engine_kwargs["pool_size"] = pool_size
                final_engine_kwargs["max_overflow"] = max_overflow
                final_engine_kwargs["pool_pre_ping"] = POSTGRES_POOL_PRE_PING
                final_engine_kwargs["pool_recycle"] = POSTGRES_POOL_RECYCLE

                final_engine_kwargs.update(extra_engine_kwargs)

            logger.info("Creating engine with kwargs: %s", final_engine_kwargs)
            engine = create_engine(connection_string, **final_engine_kwargs)

            if USE_IAM_AUTH:
                event.listen(engine, "do_connect", provide_iam_token)

            cls._readonly_engine = engine

    @classmethod
    def get_engine(cls) -> Engine:
        if not cls._engine:
            raise RuntimeError("Engine not initialized. Must call init_engine first.")
        return cls._engine

    @classmethod
    def get_readonly_engine(cls) -> Engine:
        if not cls._readonly_engine:
            raise RuntimeError(
                "Readonly engine not initialized. Must call init_readonly_engine first."
            )
        return cls._readonly_engine

    @classmethod
    def get_engine_profile(cls) -> EngineProfile:
        """Pool/auth configuration the default engine was built with.

        Used by the shard registry so additional shard engines are configured
        identically to the default one.
        """
        if not cls._engine_profile:
            raise RuntimeError("Engine not initialized. Must call init_engine first.")
        return cls._engine_profile

    @classmethod
    def set_app_name(cls, app_name: str) -> None:
        cls._app_name = app_name

    @classmethod
    def get_app_name(cls) -> str:
        if not cls._app_name:
            return ""
        return cls._app_name

    @classmethod
    def reset_engine(cls) -> None:
        ShardRegistry.reset()
        with cls._lock:
            if cls._engine:
                cls._engine.dispose()
                cls._engine = None
            cls._engine_profile = None

    @classmethod
    def reset_readonly_engine(cls) -> None:
        with cls._readonly_lock:
            if cls._readonly_engine:
                cls._readonly_engine.dispose()
                cls._readonly_engine = None

    @classmethod
    @contextmanager
    def scoped_engine(cls, **init_kwargs: Any) -> Generator[None, None, None]:
        """Context manager that initializes the engine and guarantees cleanup."""
        cls.init_engine(**init_kwargs)
        try:
            yield
        finally:
            cls.reset_engine()


def get_sqlalchemy_engine() -> Engine:
    return SqlEngine.get_engine()


def get_readonly_sqlalchemy_engine() -> Engine:
    return SqlEngine.get_readonly_engine()


def require_tenant_schema(tenant_id: str | None) -> str:
    """Workspace sessions cannot use the shared catalog in multi-tenant mode."""
    if tenant_id is None or (MULTI_TENANT and not is_workspace_id(tenant_id)):
        raise BasicAuthenticationError(detail="User must authenticate")
    if not is_valid_schema_name(tenant_id):
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, "Invalid tenant ID")
    return tenant_id


@contextmanager
def get_session_with_current_tenant() -> Generator[Session, None, None]:
    """Standard way to get a DB session."""
    with get_session_with_tenant(tenant_id=get_optional_tenant_id()) as session:
        yield session


@contextmanager
def get_session_with_current_tenant_if_none(
    session: Session | None,
) -> Generator[Session, None, None]:
    if session is None:
        with get_session_with_current_tenant() as session:
            yield session
    else:
        yield session


@contextmanager
def get_catalog_session() -> Generator[Session, None, None]:
    """Session against the shared `public` catalog tables.

    Always bound to the catalog database, never to the current tenant's shard —
    `user_tenant_mapping`, `tenant_shard` and friends exist in exactly one place.
    """
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(POSTGRES_DEFAULT_SCHEMA)
    try:
        schema = (
            POSTGRES_DEFAULT_SCHEMA
            if MULTI_TENANT
            else POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
        )
        with _session_on_schema(get_catalog_engine(), schema) as session:
            yield session
    finally:
        # Must be in a finally: an exception inside the block previously leaked the
        # token, leaving the contextvar pinned to `public` for the rest of the task.
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


# Deprecated alias. Prefer `get_catalog_session`, which names what it actually does.
get_session_with_shared_schema = get_catalog_session


def _safe_close_session(session: Session) -> None:
    """Close a session, catching connection-closed errors during cleanup.

    Long-running operations (e.g. multi-model LLM loops) can hold a session
    open for minutes.  If the underlying connection is dropped by cloud
    infrastructure (load-balancer timeouts, PgBouncer, idle-in-transaction
    timeouts, etc.), the implicit rollback in Session.close() raises
    OperationalError or InterfaceError.  Since the work is already complete,
    we log and move on — SQLAlchemy internally invalidates the connection
    for pool recycling.
    """
    try:
        session.close()
    except DBAPIError:
        logger.warning(
            "DB connection lost during session cleanup — the connection will be invalidated and recycled by the pool."
        )


@contextmanager
def get_session_with_tenant(*, tenant_id: str | None) -> Generator[Session, None, None]:
    """
    Generate a database session for a specific tenant.

    The tenant selects both the schema (via `schema_translate_map`, below) and the
    physical database (via the shard registry). With one shard configured the latter
    resolves to the single default engine.
    """
    tenant_id = require_tenant_schema(tenant_id)
    with _session_on_schema(get_engine_for_tenant(tenant_id), tenant_id) as session:
        yield session


@contextmanager
def get_session_for_schema_on_shard(
    *, shard_name: str, schema_name: str
) -> Generator[Session, None, None]:
    """Session on one schema of one physical database, with no tenant routing.

    For maintenance that must reach every physical copy of a schema: the template
    that every shard holds under one name, or both copies of a tenant mid-move.
    """
    if not is_valid_schema_name(schema_name):
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, "Invalid schema name")

    with _session_on_schema(get_engine_for_shard(shard_name), schema_name) as session:
        yield session


def requires_schema_translation(schema_name: str) -> bool:
    return MULTI_TENANT or schema_name != POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE


@contextmanager
def _open_session(bind: Engine | Connection) -> Generator[Session, None, None]:
    session = Session(bind=bind, expire_on_commit=False)
    try:
        yield session
    finally:
        _safe_close_session(session)


@contextmanager
def _session_on_schema(
    engine: Engine, schema_name: str
) -> Generator[Session, None, None]:
    if not requires_schema_translation(schema_name):
        with _open_session(engine) as session:
            yield session
        return

    schema_translate_map = {None: schema_name}
    with (
        engine.connect().execution_options(
            schema_translate_map=schema_translate_map
        ) as connection,
        _open_session(connection) as session,
    ):
        yield session


def get_session() -> Generator[Session, None, None]:
    """FastAPI dependency for a workspace session in a sync route. An async route
    uses `get_connected_session`."""
    tenant_id = require_tenant_schema(get_optional_tenant_id())
    engine = get_engine_for_tenant(tenant_id)
    # An engine-bound session takes its connection with the first query. A
    # connection taken here would stay with a request that waits for a thread.
    if requires_schema_translation(tenant_id):
        engine = engine.execution_options(schema_translate_map={None: tenant_id})
    with _open_session(engine) as session:
        yield session


def get_connected_session() -> Generator[Session, None, None]:
    """FastAPI dependency for a workspace session in an async route. FastAPI runs
    it in a thread, so the wait for a connection does not stop the event loop. The
    first query of the route would wait on the event loop.

    Make it the last dependency of the route, and do not use the shared thread
    pool in the route. The request holds a connection from here on, and all threads
    can be waiting for one."""
    with get_session_with_current_tenant() as session:
        session.connection()
        yield session


@contextmanager
def read_snapshot(db_session: Session) -> Generator[None, None, None]:
    """Run read-only queries that all see one snapshot of the database.

    Under the default READ COMMITTED each statement sees the commits before it,
    so related rows that load in separate statements (`selectinload`) can
    disagree while another transaction writes them.

    The rollbacks discard unsaved changes, so commit them first. They also
    expire the loaded objects, so no object keeps values from outside the
    snapshot."""
    db_session.rollback()
    db_session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    try:
        yield
    finally:
        db_session.rollback()


@contextmanager
def get_db_readonly_user_session_with_current_tenant() -> Generator[
    Session, None, None
]:
    """
    Generate a database session using a custom database user for the current tenant.
    The custom user credentials are obtained from environment variables.
    """
    tenant_id = require_tenant_schema(get_optional_tenant_id())
    with _session_on_schema(get_readonly_sqlalchemy_engine(), tenant_id) as session:
        yield session
