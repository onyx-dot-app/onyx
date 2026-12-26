"""Slots for work that opens a second DB session while it holds one.

A burst of such work can take every connection of a pool, and then each holder
waits for another until the pool timeout. Each engine has its own slots, half
as many as its pool has connections: every holder can get its second
connection, and a busy database does not delay the tenants of another one.
Slots go to the waiters in the order in which they came.
"""

import threading
import weakref
from collections import deque
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

from sqlalchemy.engine import Engine

_CHECK_INTERVAL_S = 0.25


class _Slots:
    """A semaphore that keeps the order of its waiters. The one of `threading`
    puts a waiter that wakes to run its check behind all others."""

    def __init__(self, count: int) -> None:
        self.free = count
        self._lock = threading.Lock()
        self._waiters: deque[threading.Event] = deque()

    def acquire(self, check: Callable[[], None] | None = None) -> None:
        with self._lock:
            if self.free:
                self.free -= 1
                return
            given = threading.Event()
            self._waiters.append(given)
        try:
            while not given.wait(None if check is None else _CHECK_INTERVAL_S):
                if check is not None:
                    check()
        except BaseException:
            with self._lock:
                if given in self._waiters:
                    self._waiters.remove(given)
                    raise
            # The slot came with the error. The next waiter gets it.
            self.release()
            raise

    def release(self) -> None:
        with self._lock:
            if self._waiters:
                self._waiters.popleft().set()
            else:
                self.free += 1


_slots: weakref.WeakKeyDictionary[Engine, _Slots] = weakref.WeakKeyDictionary()


def add_session_slots(engine: Engine, engine_kwargs: dict[str, Any]) -> None:
    """Give a new engine the slots for the pool in its `create_engine` arguments.
    An engine without a pool opens connections without a limit and gets none."""
    pool_size = engine_kwargs.get("pool_size")
    if pool_size is not None:
        connections = pool_size + engine_kwargs.get("max_overflow", 0)
        _slots[engine] = _Slots(max(1, connections // 2))


@contextmanager
def session_slot(
    engine: Engine, check: Callable[[], None] | None = None
) -> Generator[None, None, None]:
    """Hold one of the engine's slots. `check` raises to end the wait."""
    slots = _slots.get(engine)
    if slots is None:
        yield
        return
    slots.acquire(check)
    try:
        if check is not None:
            check()
        yield
    finally:
        slots.release()
