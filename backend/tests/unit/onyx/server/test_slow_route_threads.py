"""Slow sync routes do not use the threads that serve the other sync routes."""

import asyncio
import contextvars
import threading
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, patch

import anyio
import httpx
import pytest
from anyio import CapacityLimiter, to_thread
from fastapi import FastAPI

from ee.onyx.server.query_and_chat import search_backend
from onyx.server import slow_route_threads
from onyx.server.features.search import api as search_api
from onyx.server.features.web_search import api as web_search_api

_THREADS = 2
_SLOW_CALLS = 5


def test_slow_calls_wait_only_for_each_other(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        slow_route_threads, "_slow_route_threads", CapacityLimiter(_THREADS)
    )
    app = FastAPI()
    release = threading.Event()
    running = threading.Semaphore(0)
    lock = threading.Lock()
    now = peak = 0

    @app.get("/slow")
    @slow_route_threads.in_slow_route_threads
    def slow(number: int) -> int:
        nonlocal now, peak
        with lock:
            now += 1
            peak = max(peak, now)
        running.release()
        assert release.wait(30)
        with lock:
            now -= 1
        return number

    @app.get("/quick")
    def quick() -> str:
        return "ok"

    async def run() -> None:
        to_thread.current_default_thread_limiter().total_tokens = _THREADS
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            calls = [
                asyncio.create_task(client.get("/slow", params={"number": n}))
                for n in range(_SLOW_CALLS)
            ]
            try:
                for _ in range(_THREADS):
                    assert await asyncio.to_thread(running.acquire, timeout=30)
                with anyio.fail_after(30):
                    assert (await client.get("/quick")).json() == "ok"
                assert not any(call.done() for call in calls)
            finally:
                release.set()
            responses = await asyncio.gather(*calls)
        # A call above the limit waits. It does not fail.
        assert [response.json() for response in responses] == list(range(_SLOW_CALLS))

    asyncio.run(run())
    assert peak == _THREADS


def test_a_slow_route_keeps_context_and_errors() -> None:
    tenant: contextvars.ContextVar[str] = contextvars.ContextVar("tenant")

    @slow_route_threads.in_slow_route_threads
    def route() -> None:
        raise ValueError(tenant.get())

    async def run() -> None:
        tenant.set("tenant_a")
        await route()

    with pytest.raises(ValueError, match="tenant_a"):
        asyncio.run(run())


@pytest.mark.parametrize(
    ("module", "handler", "first_call"),
    [
        (search_api, search_api.search, "get_session_with_current_tenant"),
        (search_api, search_api.raw_search, "get_session_with_current_tenant"),
        (web_search_api, web_search_api.execute_web_search, "_run_web_search"),
        (web_search_api, web_search_api.execute_web_search_lite, "_run_web_search"),
        (web_search_api, web_search_api.execute_open_urls, "_open_urls"),
        (search_backend, search_backend.search_flow_classification, "get_default_llm"),
        (search_backend, search_backend.handle_send_search_message, "logger"),
    ],
)
def test_search_routes_run_when_all_default_threads_are_busy(
    module: Any, handler: Callable[..., Any], first_call: str
) -> None:
    class Reached(Exception):
        pass

    def reached(*_args: object, **_kwargs: object) -> None:
        assert threading.current_thread() is not threading.main_thread()
        raise Reached

    async def run() -> None:
        default_threads = to_thread.current_default_thread_limiter()
        for _ in range(int(default_threads.total_tokens)):
            default_threads.acquire_on_behalf_of_nowait(object())
        with anyio.fail_after(30):
            await handler(MagicMock(user_query="query"), MagicMock())

    stand_in = MagicMock(side_effect=reached)
    stand_in.debug.side_effect = reached
    with patch.object(module, first_call, stand_in), pytest.raises(Reached):
        asyncio.run(run())
