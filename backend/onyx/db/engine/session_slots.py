"""Slots for work that opens more DB sessions while it holds one.

A burst of such work can take every connection of a pool, and then each holder
waits for another until the pool timeout. Each engine has its own slots, so few
that every holder can get all its connections, and a busy database does not
delay the tenants of another one.
Slots go to the waiters in the order in which they came.
"""

import threading
import time
import weakref
from collections import deque
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

from sqlalchemy.engine import Engine

from onyx.utils.logger import setup_logger

logger = setup_logger()

_CHECK_INTERVAL_S = 0.25
# The work in a slot takes much less than this.
_LOST_AFTER_S = 120.0


class SessionSlots:
    """A semaphore that keeps the order of its waiters. The one of `threading`
    puts a waiter that wakes to run its check behind all others.

    Without a limit for a holder, lost slots would stop all turns until a
    restart. So a waiter takes back a slot that is held for too long. The return
    of that slot then does nothing."""

    def __init__(self, count: int) -> None:
        self._count = count
        self._lock = threading.Lock()
        # Each slot is the event that its waiter waits for. The oldest is first.
        self._held: dict[threading.Event, float] = {}
        self._waiters: deque[threading.Event] = deque()

    @property
    def free(self) -> int:
        with self._lock:
            return self._count - len(self._held)

    @property
    def waiting(self) -> int:
        with self._lock:
            return len(self._waiters)

    def acquire(self, check: Callable[[], None] | None = None) -> threading.Event:
        """Returns the slot, for `release`."""
        slot = threading.Event()
        with self._lock:
            if len(self._held) < self._count:
                self._held[slot] = time.monotonic()
                return slot
            self._waiters.append(slot)
        try:
            while not slot.wait(_CHECK_INTERVAL_S):
                if check is not None:
                    check()
                self._take_back_lost_slot()
        except BaseException:
            with self._lock:
                if slot in self._waiters:
                    self._waiters.remove(slot)
                    raise
            # The slot came with the error. The next waiter gets it.
            self.release(slot)
            raise
        return slot

    def release(self, slot: threading.Event) -> None:
        with self._lock:
            if self._held.pop(slot, None) is not None:
                self._give_to_next_waiter()

    def _give_to_next_waiter(self) -> None:
        if self._waiters:
            slot = self._waiters.popleft()
            self._held[slot] = time.monotonic()
            slot.set()

    def _take_back_lost_slot(self) -> None:
        with self._lock:
            oldest = next(iter(self._held))
            if time.monotonic() - self._held[oldest] < _LOST_AFTER_S:
                return
            del self._held[oldest]
            self._give_to_next_waiter()
        logger.error("A DB session slot was held for %s s. Took it back", _LOST_AFTER_S)


_slots: weakref.WeakKeyDictionary[Engine, SessionSlots] = weakref.WeakKeyDictionary()


def add_session_slots(engine: Engine, engine_kwargs: dict[str, Any]) -> None:
    """Give a new engine the slots for the pool in its `create_engine` arguments.
    An engine that opens connections without a limit gets none: no pool, or a
    pool with the size 0 or the overflow -1."""
    pool_size = engine_kwargs.get("pool_size")
    max_overflow = engine_kwargs.get("max_overflow", 0)
    if pool_size and max_overflow != -1:
        # A turn can hold three connections: its own session, the session that
        # loads the LLM, and the read of the license tier in that session. With
        # the Postgres cache, the claim of a chat takes two beside the session.
        connections_per_holder = 3
        _slots[engine] = SessionSlots(
            max(1, (pool_size + max_overflow) // connections_per_holder)
        )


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
    slot = slots.acquire(check)
    try:
        if check is not None:
            check()
        yield
    finally:
        slots.release(slot)
