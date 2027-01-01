"""An open stream that waits holds no API thread, and its body is the same as
the one a sync generator gives."""

import asyncio
import contextvars
import json
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Generator
from concurrent.futures import Future
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from anyio import to_thread
from starlette.responses import StreamingResponse
from starlette.types import Message, Scope

from onyx.chat import stream_buffer
from onyx.chat.models import AnswerStream, AnswerStreamPart
from onyx.chat.stream_buffer import (
    ChatDelivery,
    ChatStream,
    StreamBufferWriter,
    _StreamStatus,
)
from onyx.server.query_and_chat import chat_backend
from onyx.server.query_and_chat.acp_stream import ChatAcpTranslator
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    AgentResponseDelta,
    OverallStop,
    Packet,
    heartbeat_packet,
)
from onyx.server.stream_body import (
    _STEP_MAX_CHARS,
    NotifyingQueue,
    StreamPause,
    stream_body,
)
from onyx.server.utils import get_json_line
from tests.unit.fakes import FakeCache
from tests.unit.stream_waits import BodyWaits

# More than the 40 threads of the default API pool.
_STREAMS = 45


def _delta(text: str) -> Packet:
    return Packet(
        placement=Placement(turn_index=0), obj=AgentResponseDelta(content=text)
    )


def _turn(
    reader: ChatStream, reader_future: Future[ChatStream] | None = None
) -> AnswerStream:
    """A turn's packets, which close the reader as `_stream_chat_turn` does."""
    try:
        if reader_future is not None:
            reader_future.set_result(reader)
        yield from reader
    finally:
        reader.close()


def _chat_body(reader: ChatStream, protocol_version: int = 1) -> AsyncIterator[Any]:
    reader_future = Future[ChatStream]()
    response = chat_backend._stream_chat_response(
        _turn(reader, reader_future), reader_future, protocol_version
    )
    return response.body_iterator.__aiter__()


async def _collect(body: AsyncIterator[Any]) -> list[str]:
    """The rest of the body as lines, as a client reads it."""
    return "".join([chunk async for chunk in body]).splitlines(keepends=True)


async def _assert_waiting_bodies_hold_no_thread(
    bodies: list[AsyncIterator[Any]],
    finish: Callable[[], None],
) -> list[list[str]]:
    """Read every body until all wait, check the pool, then finish them."""
    limiter = to_thread.current_default_thread_limiter()
    assert len(bodies) > limiter.total_tokens
    first = [await anext(body) for body in bodies]
    with BodyWaits(len(bodies)) as waits:
        readers = [asyncio.create_task(_collect(body)) for body in bodies]
        await waits.reached()
        held = limiter.borrowed_tokens
    finish()
    rest = await asyncio.gather(*readers)
    assert held == 0
    return [[chunk, *chunks] for chunk, chunks in zip(first, rest, strict=True)]


def test_waiting_chat_streams_hold_no_thread() -> None:
    readers = [ChatStream() for _ in range(_STREAMS)]
    for reader in readers:
        reader.publish(_delta("first"))

    def finish() -> None:
        for reader in readers:
            reader.publish(_delta("last"))
            reader.publish(_StreamStatus.DONE)

    bodies = asyncio.run(
        _assert_waiting_bodies_hold_no_thread(
            [_chat_body(reader) for reader in readers], finish
        )
    )
    expected = [get_json_line(_delta(text).model_dump()) for text in ("first", "last")]
    assert bodies == [expected] * _STREAMS


def test_turns_that_wait_in_their_preparation_hold_no_api_thread() -> None:
    """In a burst, the turns wait for a database slot before their first packet.
    The other routes must not wait with them."""
    started = threading.Semaphore(0)
    slot = threading.Event()

    def turn(reader: ChatStream, reader_future: Future[ChatStream]) -> AnswerStream:
        started.release()
        slot.wait(10)
        yield from _turn(reader, reader_future)

    def body() -> AsyncIterator[Any]:
        reader = ChatStream()
        reader.publish(_delta("last"))
        reader.publish(_StreamStatus.DONE)
        reader_future = Future[ChatStream]()
        return chat_backend._stream_chat_response(
            turn(reader, reader_future), reader_future
        ).body_iterator.__aiter__()

    async def run() -> tuple[int, list[list[str]]]:
        readers = [asyncio.create_task(_collect(body())) for _ in range(_STREAMS)]
        for _ in range(int(chat_backend._preparation_threads.total_tokens)):
            assert await asyncio.to_thread(started.acquire, timeout=5)
        held = to_thread.current_default_thread_limiter().borrowed_tokens
        slot.set()
        return held, await asyncio.gather(*readers)

    held, bodies = asyncio.run(run())
    assert held == 0
    assert bodies == [[get_json_line(_delta("last").model_dump())]] * _STREAMS


def test_waiting_resumed_streams_hold_no_thread() -> None:
    cache = FakeCache()
    session_id = uuid4()
    writer = StreamBufferWriter(cache, session_id, 42)
    writer.open()

    def body() -> AsyncIterator[Any]:
        response: StreamingResponse = chat_backend._tail_stream_buffer(
            cache, session_id, 42, 0, lambda: True
        )
        return response.body_iterator.__aiter__()

    def finish() -> None:
        writer.append_line('{"content":"last"}\n')
        writer.mark_done()

    with patch.object(chat_backend, "CHAT_RESUME_POLL_INTERVAL_S", 2):
        bodies = asyncio.run(
            _assert_waiting_bodies_hold_no_thread(
                [body() for _ in range(_STREAMS)], finish
            )
        )
    assert all('{"content":"last"}\n' in chunks for chunks in bodies)


@pytest.mark.parametrize("protocol_version", [1, 2])
def test_chat_body_keeps_every_line_in_order(protocol_version: int) -> None:
    """A producer on its own thread, sometimes ahead of the reader and
    sometimes behind it, with lines larger than one step."""
    packets: list[AnswerStreamPart] = [
        _delta("x" * _STEP_MAX_CHARS if index % 50 == 0 else str(index))
        for index in range(500)
    ]
    packets.append(Packet(placement=Placement(turn_index=0), obj=OverallStop()))
    delivery = ChatDelivery(None)
    pause = threading.Event()

    def produce() -> None:
        for index, packet in enumerate(packets):
            if index % 100 == 0:
                pause.wait(0.01)
            delivery.publish(packet)
        delivery.reader.publish(_StreamStatus.DONE)

    async def read() -> list[str]:
        threading.Thread(target=produce).start()
        return await _collect(_chat_body(delivery.reader, protocol_version))

    acp = ChatAcpTranslator()
    objects = [packet.model_dump() for packet in packets]
    expected = (
        objects
        if protocol_version == 1
        else [update for obj in objects for update in acp.translate(obj)]
    )
    assert asyncio.run(read()) == [get_json_line(obj) for obj in expected]


def test_a_quiet_chat_stream_sends_heartbeats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stream_buffer, "CHAT_HEARTBEAT_INTERVAL_S", 0.01)
    reader = ChatStream()

    async def read() -> list[str]:
        body = _chat_body(reader)
        beats = [await anext(body) for _ in range(2)]
        monkeypatch.setattr(stream_buffer, "CHAT_HEARTBEAT_INTERVAL_S", 60)
        reader.publish(_delta("answer"))
        reader.publish(_StreamStatus.DONE)
        return beats + await _collect(body)

    lines = asyncio.run(read())
    beat = get_json_line(heartbeat_packet().model_dump())
    answer = get_json_line(_delta("answer").model_dump())
    # A pause of the short interval can end between the second beat and the
    # packet, so more beats are correct.
    assert lines[:2] == [beat, beat]
    assert lines[-1] == answer
    assert set(lines[:-1]) == {beat}


def test_a_disconnect_detaches_a_waiting_reader_at_once() -> None:
    """The server cancels the response. The reader closes without a wait for
    the heartbeat, and the producer still publishes."""
    reader = ChatStream()
    reader.publish(_delta("first"))

    async def disconnect() -> None:
        body = _chat_body(reader)
        await anext(body)
        with BodyWaits() as waits:
            task = asyncio.create_task(_collect(body))
            await waits.reached()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(disconnect())
    assert reader._closed
    reader.publish(_delta("after the disconnect"))
    assert list(reader) == []


def test_a_disconnect_during_the_preparation_still_starts_the_turn() -> None:
    """The preparation runs to its end in its thread. The turn starts, and
    only its reader closes."""
    preparing = threading.Event()
    prepared = threading.Event()
    reader = ChatStream()
    reader_future = Future[ChatStream]()

    def turn() -> AnswerStream:
        preparing.set()
        prepared.wait(10)
        yield from _turn(reader, reader_future)

    async def receive() -> Message:
        await asyncio.to_thread(preparing.wait, 10)
        # After the server sees the disconnect.
        asyncio.get_running_loop().call_later(0.05, prepared.set)
        return {"type": "http.disconnect"}

    async def send(_message: Message) -> None:
        pass

    response = chat_backend._stream_chat_response(turn(), reader_future)
    scope: Scope = {"type": "http", "asgi": {"spec_version": "2.3"}}
    asyncio.run(response(scope, receive, send))
    assert reader_future.result(timeout=0) is reader
    assert reader._closed


def test_a_wake_after_the_server_closed_its_loop_does_not_fail_the_producer() -> None:
    items = NotifyingQueue[str]()
    wakes: list[Callable[[], None]] = []

    def notify(on_item: Callable[[], None]) -> None:
        wakes.append(on_item)
        items.notify(on_item)

    def body() -> Generator[str | StreamPause, None, None]:
        yield StreamPause(0.01, notify)
        yield "timed out"

    assert asyncio.run(_collect(stream_body(body()))) == ["timed out"]
    items.put("late")
    assert len(wakes) == 1
    assert items.get_nowait() == "late"


def test_notifying_queue_calls_its_reader_one_time() -> None:
    items = NotifyingQueue[int]()
    calls: list[str] = []
    items.notify(lambda: calls.append("replaced"))
    items.notify(lambda: calls.append("next item"))
    items.put(1)
    items.put(2)
    assert calls == ["next item"]
    items.notify(lambda: calls.append("already there"))
    assert calls == ["next item", "already there"]


def test_an_error_follows_the_chunks_before_it() -> None:
    def body() -> Generator[str | StreamPause, None, None]:
        yield "sent"
        raise ConnectionError("cache is gone")

    async def read() -> None:
        chunks = stream_body(body())
        assert await anext(chunks) == "sent"
        with pytest.raises(ConnectionError):
            await anext(chunks)

    asyncio.run(read())


def test_a_reader_that_stops_reading_stops_the_body() -> None:
    line = "x" * 1023 + "\n"
    produced: list[int] = []
    closed = threading.Event()

    def body() -> Generator[str | StreamPause, None, None]:
        try:
            while True:
                produced.append(1)
                yield line
        finally:
            closed.set()

    async def read_one() -> None:
        chunks = stream_body(body())
        assert await anext(chunks) == line * (_STEP_MAX_CHARS // len(line))
        assert len(produced) == _STEP_MAX_CHARS // len(line)
        await chunks.aclose()

    asyncio.run(read_one())
    assert closed.is_set()


def test_each_step_runs_in_the_context_of_the_request() -> None:
    tenant: contextvars.ContextVar[str] = contextvars.ContextVar("tenant")

    def body() -> Generator[str | StreamPause, None, None]:
        yield f"{tenant.get()}\n"
        yield StreamPause(0)
        yield f"{tenant.get()}\n"

    async def request(name: str) -> list[str]:
        tenant.set(name)
        return await _collect(stream_body(body()))

    async def requests() -> list[list[str]]:
        calls: list[Awaitable[list[str]]] = [
            asyncio.create_task(request(name)) for name in ("a", "b")
        ]
        return await asyncio.gather(*calls)

    assert asyncio.run(requests()) == [["a\n", "a\n"], ["b\n", "b\n"]]


def test_a_failure_of_the_turn_reaches_the_client_as_a_line() -> None:
    reader = ChatStream()
    reader.publish(_delta("first"))
    reader_future = Future[ChatStream]()

    def crashing() -> AnswerStream:
        reader_future.set_result(reader)
        yield next(reader)
        raise RuntimeError("secret")

    async def read() -> list[str]:
        response = chat_backend._stream_chat_response(crashing(), reader_future)
        body = response.body_iterator.__aiter__()
        first = await anext(body)
        reader.publish(_delta("wakes the body"))
        return [str(first), *await _collect(body)]

    lines = asyncio.run(read())
    assert len(lines) == 2
    assert json.loads(lines[1])["error_code"]
    assert "secret" not in lines[1]


def test_only_short_packets_are_serialized_on_the_event_loop() -> None:
    """The preparation, a long packet and the end of the turn use a thread."""
    loop_thread = threading.get_ident()
    on_loop: dict[str, bool] = {}
    delivery = ChatDelivery(StreamBufferWriter(FakeCache(), uuid4(), 42))
    reader_future = Future[ChatStream]()

    def turn() -> AnswerStream:
        on_loop["preparation"] = threading.get_ident() == loop_thread
        yield from _turn(delivery.reader, reader_future)
        on_loop["end"] = threading.get_ident() == loop_thread

    def serialize(line: dict[str, Any]) -> str:
        content = line["obj"].get("content", "")
        on_loop["long" if len(content) > 100 else content] = (
            threading.get_ident() == loop_thread
        )
        return get_json_line(line)

    async def read() -> list[str]:
        # A turn publishes its IDs before it returns the reader.
        delivery.publish(_delta("first"))
        body = chat_backend._stream_chat_response(turn(), reader_future)
        with BodyWaits() as waits:
            task = asyncio.create_task(_collect(body.body_iterator.__aiter__()))
            await waits.reached()
        delivery.publish(_delta("short"))
        delivery.publish(_delta("x" * 5_000))
        delivery.reader.publish(_StreamStatus.DONE)
        return await task

    with patch.object(chat_backend, "get_json_line", side_effect=serialize):
        lines = asyncio.run(read())
    assert len(lines) == 3
    assert on_loop == {
        "preparation": False,
        "first": False,
        "short": True,
        "long": False,
        "end": False,
    }


def test_resumed_streams_read_the_cache_only_in_threads() -> None:
    cache = FakeCache()
    session_id = uuid4()
    writer = StreamBufferWriter(cache, session_id, 42)
    writer.open()
    reads: list[int] = []
    original_read = chat_backend.read_stream_chunks

    def read_chunks(*args: Any, **kwargs: Any) -> Any:
        reads.append(threading.get_ident())
        if len(reads) == 5:
            writer.mark_done()
        return original_read(*args, **kwargs)

    async def read() -> None:
        response = await asyncio.to_thread(
            chat_backend._tail_stream_buffer, cache, session_id, 42, 0, lambda: True
        )
        await _collect(response.body_iterator.__aiter__())

    with (
        patch.object(chat_backend, "CHAT_RESUME_POLL_INTERVAL_S", 0.01),
        patch.object(chat_backend, "read_stream_chunks", side_effect=read_chunks),
    ):
        asyncio.run(read())
    assert len(reads) >= 5
    assert threading.get_ident() not in reads


def test_a_disconnected_body_closes_in_a_thread() -> None:
    """The backlog that a slow client leaves can take long to drop. The close
    also completes when the request is cancelled a second time."""
    loop_thread = threading.get_ident()
    release = threading.Event()
    closed_by: list[int] = []

    def body() -> Generator[str | StreamPause, None, None]:
        try:
            yield "sent"
            yield StreamPause(60)
        finally:
            release.wait(10)
            closed_by.append(threading.get_ident())

    async def disconnect() -> None:
        with BodyWaits() as waits:
            task = asyncio.create_task(_collect(stream_body(body())))
            await waits.reached()
        task.cancel()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The request ended, and the loop is free, before the close ends.
        assert closed_by == []
        release.set()

    asyncio.run(disconnect())
    assert len(closed_by) == 1
    assert closed_by != [loop_thread]
