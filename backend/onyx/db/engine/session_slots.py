"""Slots for work that opens more DB sessions while it holds one.

A burst of such work can take every connection of a pool, and then each holder
waits for another until the pool timeout. Each engine has its own slots, so few
that every holder can get all its connections, and a busy database does not
delay the tenants of another one.
Slots go to the waiters in the order in which they came.
"""

import threading
import weakref
from collections import deque
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

from sqlalchemy.engine import Engine

from onyx.configs.app_configs import CACHE_BACKEND
from onyx.configs.constants import CacheBackendType

_CHECK_INTERVAL_S = 0.25


class SessionSlots:
    """A semaphore that keeps the order of its waiters. The one of `threading`
    puts a waiter that wakes to run its check behind all others."""

    def __init__(self, count: int) -> None:
        self.free = count
        self._lock = threading.Lock()
        self._waiters: deque[threading.Event] = deque()

    @property
    def waiting(self) -> int:
        with self._lock:
            return len(self._waiters)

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


_slots: weakref.WeakKeyDictionary[Engine, SessionSlots] = weakref.WeakKeyDictionary()


def add_session_slots(engine: Engine, engine_kwargs: dict[str, Any]) -> None:
    """Give a new engine the slots for the pool in its `create_engine` arguments.
    An engine that opens connections without a limit gets none: no pool, or a
    pool with the size 0 or the overflow -1."""
    pool_size = engine_kwargs.get("pool_size")
    max_overflow = engine_kwargs.get("max_overflow", 0)
    if pool_size and max_overflow != -1:
        connections = pool_size + max_overflow
        # With the Postgres cache, the claim of a chat holds a connection for its
        # lock and opens another one for the key, beside the turn's session.
        per_holder = 3 if CACHE_BACKEND == CacheBackendType.POSTGRES else 2
        _slots[engine] = SessionSlots(max(1, connections // per_holder))


def get_session_slots(engine: Engine) -> SessionSlots | None:
    """The engine's slots, or None when it has no limit."""
    return _slots.get(engine)


@contextmanager
def session_slot(
    engine: Engine, check: Callable[[], None] | None = None
) -> Generator[None, None, None]:
    """Hold one of the engine's slots. `check` raises to end the wait."""
    slots = get_session_slots(engine)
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
