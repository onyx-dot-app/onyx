"""A burst of requests on small pools finishes: no request holds a database
connection while it waits for a thread, because the threads can all be waiting
for a connection."""

import asyncio
from collections.abc import Iterator

import httpx
import pytest
from anyio import to_thread
from fastapi import APIRouter, Depends, FastAPI
from pydantic import BaseModel
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from onyx import main
from onyx.db.engine import sql_engine
from onyx.db.engine.sql_engine import (
    SYNC_DB_API,
    build_connection_string,
    get_session,
)
from onyx.main import include_router_with_global_prefix_prepended

_THREADS = 2
_CONNECTIONS = 3
_REQUESTS = 24
_POOL_TIMEOUT_S = 2


class _Row(BaseModel):
    value: int


@pytest.fixture
def small_pool(
    db_session: Session,  # noqa: ARG001
    tenant_context: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Engine]:
    engine = create_engine(
        build_connection_string(db_api=SYNC_DB_API),
        pool_size=_CONNECTIONS,
        max_overflow=0,
        pool_timeout=_POOL_TIMEOUT_S,
    )
    monkeypatch.setattr(sql_engine, "get_engine_for_tenant", lambda _tenant_id: engine)
    monkeypatch.setattr(main, "APP_API_PREFIX", "")
    yield engine
    engine.dispose()


def _burst(router: APIRouter, path: str) -> list[int]:
    app = FastAPI()
    include_router_with_global_prefix_prepended(app, router)

    async def send() -> list[int]:
        to_thread.current_default_thread_limiter().total_tokens = _THREADS
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://burst",
        ) as client:
            responses = await asyncio.gather(
                *[client.get(path) for _ in range(_REQUESTS)]
            )
        return [response.status_code for response in responses]

    return asyncio.run(send())


def _read_row(db_session: Session) -> _Row:
    return _Row(value=db_session.scalar(text("SELECT 1 FROM pg_sleep(0.005)")) or 0)


@pytest.mark.usefixtures("small_pool")
def test_burst_of_sync_requests_finishes() -> None:
    router = APIRouter()

    @router.get("/row")
    def read_row(db_session: Session = Depends(get_session)) -> _Row:
        return _read_row(db_session)

    assert _burst(router, "/row") == [200] * _REQUESTS
