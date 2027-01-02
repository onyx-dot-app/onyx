"""Slow sync routes do not use the threads that serve the other sync routes."""

import asyncio
import contextvars
import json
import threading
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import anyio
import httpx
import pytest
from anyio import CapacityLimiter, to_thread
from fastapi import FastAPI
from fastapi.dependencies.utils import get_dependant
from fastapi.responses import StreamingResponse

from ee.onyx.server.query_and_chat import search_backend
from ee.onyx.server.query_and_chat.models import SendSearchQueryRequest
from ee.onyx.server.query_and_chat.streaming_models import SearchQueriesPacket
from onyx.db.engine.sql_engine import get_session
from onyx.server import slow_route_threads
from onyx.server.api_key_usage import check_api_key_usage
from onyx.server.features.search import api as search_api
from onyx.server.features.web_search import api as web_search_api
from onyx.server.query_and_chat import chat_backend
from onyx.server.query_and_chat.models import SendMessageRequest
from onyx.server.query_and_chat.token_limit import check_token_rate_limits

_THREADS = 2


def _fill_default_threads() -> None:
    default_threads = to_thread.current_default_thread_limiter()
    for _ in range(int(default_threads.total_tokens)):
        default_threads.acquire_on_behalf_of_nowait(object())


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
        _fill_default_threads()
        with anyio.fail_after(30):
            await handler(MagicMock(user_query="query"), MagicMock())

    stand_in = MagicMock(side_effect=reached)
    stand_in.debug.side_effect = reached
    with patch.object(module, first_call, stand_in), pytest.raises(Reached):
        asyncio.run(run())


def test_a_streamed_search_runs_when_all_default_threads_are_busy() -> None:
    def packets(*_args: object, **_kwargs: object) -> Iterator[SearchQueriesPacket]:
        for query in ("first", "second"):
            assert threading.current_thread() is not threading.main_thread()
            yield SearchQueriesPacket(all_executed_queries=[query])

    async def run() -> list[str]:
        _fill_default_threads()
        with anyio.fail_after(30):
            response = await search_backend.handle_send_search_message(
                SendSearchQueryRequest(search_query="query", stream=True), MagicMock()
            )
            assert isinstance(response, StreamingResponse)
            return [str(chunk) async for chunk in response.body_iterator]

    with patch.object(search_backend, "stream_search_query", packets):
        lines = asyncio.run(run())
    assert [json.loads(line)["all_executed_queries"] for line in lines] == [
        ["first"],
        ["second"],
    ]


@pytest.mark.parametrize(
    "handler",
    [
        chat_backend.submit_pending_chat_message,
        chat_backend.interrupt_with_pending_chat_message,
    ],
)
def test_checks_run_before_the_request_session_opens(
    handler: Callable[..., Any],
) -> None:
    # A multi-tenant session holds its connection from the start, and the checks
    # need one of their own.
    order = [call.call for call in get_dependant(path="/", call=handler).dependencies]
    session = order.index(get_session)
    assert order.index(check_token_rate_limits) < session
    assert order.index(check_api_key_usage) < session


@pytest.mark.parametrize("stream", [False, True])
def test_only_a_chat_without_a_stream_runs_in_the_slow_threads(
    monkeypatch: pytest.MonkeyPatch, stream: bool
) -> None:
    slow_threads = CapacityLimiter(_THREADS)
    monkeypatch.setattr(slow_route_threads, "_slow_route_threads", slow_threads)
    borrowed: list[int] = []

    class Reached(Exception):
        pass

    def reached(*_args: object, **_kwargs: object) -> None:
        borrowed.append(slow_threads.borrowed_tokens)
        raise Reached

    monkeypatch.setattr(chat_backend, "resolve_action_names", reached)
    with pytest.raises(Reached):
        asyncio.run(
            chat_backend.handle_send_chat_message(
                chat_message_req=SendMessageRequest(message="hello", stream=stream),
                request=MagicMock(),
                user=MagicMock(),
                _rate_limit_check=None,
                _api_key_usage_check=None,
            )
        )
    assert borrowed == [0 if stream else 1]
