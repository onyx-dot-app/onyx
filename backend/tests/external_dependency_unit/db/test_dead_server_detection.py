"""Each engine must set the socket options that close a connection to a dead server.

Without them a request hangs for about 16 minutes when the Postgres host goes away
without a TCP reset."""

import os
import socket
import sys

import asyncpg
import pytest
from psycopg2.extensions import connection as Psycopg2Connection
from sqlalchemy.ext.asyncio import AsyncEngine

from onyx.configs.app_configs import (
    POSTGRES_TCP_KEEPALIVES_IDLE,
    POSTGRES_TCP_KEEPALIVES_INTERVAL,
    POSTGRES_TCP_USER_TIMEOUT_MS,
)
from onyx.db.engine.async_sql_engine import _build_async_engine
from onyx.db.engine.shard_registry import (
    ShardRegistry,
    get_default_shard_name,
    get_shard_spec,
)
from onyx.db.engine.sql_engine import SqlEngine

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="Only Linux has these socket options"
)


def _assert_closes_on_dead_server(sock: socket.socket) -> None:
    assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) == 1
    assert {
        option: sock.getsockopt(socket.IPPROTO_TCP, option)
        for option in (
            socket.TCP_KEEPIDLE,
            socket.TCP_KEEPINTVL,
            socket.TCP_USER_TIMEOUT,
        )
    } == {
        socket.TCP_KEEPIDLE: POSTGRES_TCP_KEEPALIVES_IDLE,
        socket.TCP_KEEPINTVL: POSTGRES_TCP_KEEPALIVES_INTERVAL,
        socket.TCP_USER_TIMEOUT: POSTGRES_TCP_USER_TIMEOUT_MS,
    }


@pytest.mark.parametrize("extra_shard", [False, True])
@pytest.mark.usefixtures("db_session")
def test_sync_engines_detect_a_dead_server(extra_shard: bool) -> None:
    engine = (
        ShardRegistry._build_engine(get_shard_spec(get_default_shard_name()))
        if extra_shard
        else SqlEngine.get_engine()
    )
    connection = engine.raw_connection()
    try:
        driver_connection = connection.driver_connection
        assert isinstance(driver_connection, Psycopg2Connection)
        with socket.socket(fileno=os.dup(driver_connection.fileno())) as sock:
            _assert_closes_on_dead_server(sock)
    finally:
        connection.close()
        if extra_shard:
            engine.dispose()


@pytest.mark.asyncio
@pytest.mark.usefixtures("db_session")
async def test_async_engine_detects_a_dead_server() -> None:
    engine: AsyncEngine = _build_async_engine(get_shard_spec(get_default_shard_name()))
    try:
        async with engine.connect() as connection:
            driver_connection = (
                await connection.get_raw_connection()
            ).driver_connection
            assert isinstance(driver_connection, asyncpg.Connection)
            _assert_closes_on_dead_server(
                driver_connection._transport.get_extra_info("socket")
            )
    finally:
        await engine.dispose()
