"""Send a sync generator as an HTTP body without a thread per open response.

Starlette runs each step of a sync body on the API threadpool. A step that
waits for the next chunk holds its thread for the whole wait, so as many quiet
streams as the pool has threads stop every sync route. A body sent through
`stream_body` yields a `StreamPause` where it would wait. The event loop waits,
and a thread runs the work between two pauses. A body can say that its next
chunk is short work, which then runs on the event loop: with many busy streams,
a thread for each packet delays the loop more than the packet does.
"""

import asyncio
import contextvars
import inspect
import queue
from collections.abc import AsyncGenerator, Callable, Generator
from typing import NamedTuple, TypeVar

from anyio import CapacityLimiter, to_thread

T = TypeVar("T")

# One step returns at a pause or at this many characters. It bounds the memory
# of a step and how long its first chunk waits for the ones after it.
_STEP_MAX_CHARS = 16 * 1024
# The same for a step on the event loop, which other requests wait for: about
# 1 ms of chat packets.
_LOOP_STEP_MAX_CHARS = 4 * 1024


class StreamPause(NamedTuple):
    """The body has nothing to send. It runs again after `seconds`, or sooner
    when a thread calls the function that `notify` received.

    `next_is_short` is asked before each later chunk. True means that the chunk
    needs no I/O and little CPU, so it may run on the event loop."""

    seconds: float
    notify: Callable[[Callable[[], None]], None] | None = None
    next_is_short: Callable[[], bool] | None = None


class NotifyingQueue(queue.Queue[T]):
    """A queue that can call its one reader when an item arrives."""

    def _init(self, maxsize: int) -> None:
        super()._init(maxsize)
        self._on_item: Callable[[], None] | None = None

    def _put(self, item: T) -> None:
        super()._put(item)
        on_item, self._on_item = self._on_item, None
        if on_item is not None:
            on_item()

    def peek(self) -> T | None:
        """The next item, or None. Only the one reader may rely on it."""
        with self.mutex:
            return self.queue[0] if self._qsize() else None

    def notify(self, on_item: Callable[[], None]) -> None:
        """Call `on_item` one time: at the next item, or now when the queue
        holds one. It runs under the queue's lock and replaces an earlier one."""
        with self.mutex:
            if self._qsize():
                on_item()
            else:
                self._on_item = on_item


class _Step(NamedTuple):
    chunks: list[str]
    pause: StreamPause | None = None
    ended: bool = False
    error: Exception | None = None


def _run_step(
    body: Generator[str | StreamPause, None, None],
    max_chars: int = _STEP_MAX_CHARS,
    may_continue: Callable[[], bool] = lambda: True,
) -> _Step:
    chunks: list[str] = []
    size = 0
    try:
        while size < max_chars and may_continue():
            item = next(body)
            if isinstance(item, StreamPause):
                return _Step(chunks, pause=item)
            chunks.append(item)
            size += len(item)
    except StopIteration:
        return _Step(chunks, ended=True)
    except Exception as error:
        # The chunks before the error still go out first.
        return _Step(chunks, error=error)
    return _Step(chunks)


async def _wait(pause: StreamPause) -> None:
    if pause.notify is None:
        await asyncio.sleep(pause.seconds)
        return
    loop = asyncio.get_running_loop()
    ready = asyncio.Event()

    def wake() -> None:
        try:
            loop.call_soon_threadsafe(ready.set)
        except RuntimeError:
            # The server closed its loop. The producer must not fail for that.
            pass

    pause.notify(wake)
    try:
        async with asyncio.timeout(pause.seconds):
            await ready.wait()
    except TimeoutError:
        pass


async def stream_body(
    body: Generator[str | StreamPause, None, None],
    first_step_threads: CapacityLimiter | None = None,
) -> AsyncGenerator[str, None]:
    """The text of `body`, in order, as an async response body. The chunks of
    one step go out together. `body` closes in a thread when the client
    disconnects.

    A body whose first step can wait long gives `first_step_threads`, so that
    this wait takes no thread of the API threadpool."""
    threads = first_step_threads
    next_is_short: Callable[[], bool] | None = None
    try:
        while True:
            if next_is_short is not None and next_is_short():
                step = _run_step(body, _LOOP_STEP_MAX_CHARS, next_is_short)
                if step.pause is None:
                    # A stream that is always ready must let other requests run.
                    await asyncio.sleep(0)
            else:
                step = await to_thread.run_sync(_run_step, body, limiter=threads)
                threads = None
            if step.chunks:
                yield "".join(step.chunks)
            if step.error is not None:
                raise step.error
            if step.ended:
                return
            if step.pause is not None:
                next_is_short = step.pause.next_is_short
                await _wait(step.pause)
    finally:
        # Closing drops the unread backlog of the client, which can be long. It
        # is not awaited: the cancellation of the request must not stop it.
        # A forced shutdown can leave a step running. The body then closes when
        # that thread drops it.
        if inspect.getgeneratorstate(body) == inspect.GEN_SUSPENDED:
            asyncio.get_running_loop().run_in_executor(
                None, contextvars.copy_context().run, body.close
            )
