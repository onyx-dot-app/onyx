"""Runs the source-API limiter on simulated time.

``VirtualClock`` runs real threads one at a time. When every thread waits, the
clock jumps to the next wake time. So a simulation of many minutes takes only
its CPU time, and a slow machine does not change its result.

The limiter code and its Redis scripts stay the real ones. Only their clock
changes: ``install`` gives the simulated time to the limiter's sleeps, its
events, its scripts and its pauses.
"""

import heapq
import random
import threading
from collections.abc import Callable, Sequence
from itertools import count
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from typing_extensions import override

from onyx.connectors import source_api_limiter
from onyx.redis.redis_pool import TenantRedisClient, get_raw_redis_client
from onyx.redis.redis_rate_window import RedisRateWindows

# Keys do not expire: Redis would count their TTL in real time, and a slow
# machine would then lose state that is still live on the simulated clock.
_SCRIPT_PRELUDE = """
local real_redis = redis
local redis = {}
function redis.call(command, ...)
  if command == 'TIME' then
    return {ARGV[#ARGV - 1], ARGV[#ARGV]}
  end
  if command == 'PEXPIRE' then
    return 1
  end
  return real_redis.call(command, ...)
end
"""
# The time from a caller to Redis. Other callers can go first in it, as they
# can over a network.
_SCRIPT_SECONDS = 0.001


class _Aborted(BaseException):
    """Ends the other threads after one thread failed."""


class _SimThread:
    def __init__(self) -> None:
        self.turn = threading.Semaphore(0)
        # A wake-up counts only for the wait that it was made for.
        self.wait_id = 0


class VirtualEvent:
    """``threading.Event`` on the simulated clock."""

    def __init__(self, clock: "VirtualClock") -> None:
        self._clock = clock
        self._set = False
        self._waiters: list[_SimThread] = []

    def is_set(self) -> bool:
        return self._set

    def set(self) -> None:
        self._set = True
        for waiter in self._waiters:
            self._clock.wake(waiter)
        self._waiters.clear()

    def wait(self, timeout: float | None = None) -> bool:
        if not self._set:
            thread = self._clock.current()
            self._waiters.append(thread)
            self._clock.block(timeout)
            if thread in self._waiters:
                self._waiters.remove(thread)
        return self._set


class VirtualClock:
    def __init__(self) -> None:
        # Redis keeps milliseconds since 1970, so start at a possible date.
        self._now = 1_700_000_000.0
        self._wakeups: list[tuple[float, int, _SimThread, int]] = []
        self._order = count()
        self._local = threading.local()
        self._alive: list[_SimThread] = []
        self._done = threading.Event()
        self._error: BaseException | None = None
        # The number of Redis scripts that the limiter ran.
        self.script_calls = 0

    def monotonic(self) -> float:
        return self._now

    def time_module(self) -> SimpleNamespace:
        """Replaces the ``time`` module of the code under test."""
        return SimpleNamespace(monotonic=self.monotonic, sleep=self.sleep)

    def event(self) -> VirtualEvent:
        return VirtualEvent(self)

    def sleep(self, seconds: float) -> None:
        self.block(max(0.0, seconds))

    def current(self) -> _SimThread:
        return self._local.thread

    def wake(self, thread: _SimThread) -> None:
        self._wake_at(self._now, thread)

    def block(self, seconds: float | None) -> None:
        """Gives the turn to the next thread, and returns when this thread is
        woken or after ``seconds``."""
        thread = self.current()
        if seconds is not None:
            self._wake_at(self._now + seconds, thread)
        self._run_next()
        thread.turn.acquire()
        thread.wait_id += 1
        if self._error is not None:
            raise _Aborted

    def run(self, targets: Sequence[Callable[[], None]]) -> None:
        """Runs each target in a thread of its own until all end."""
        threads: list[threading.Thread] = []
        try:
            for target in targets:
                sim_thread = _SimThread()
                thread = threading.Thread(
                    target=self._main, args=(sim_thread, target), daemon=True
                )
                thread.start()
                threads.append(thread)
                self._alive.append(sim_thread)
                self.wake(sim_thread)
        except RuntimeError as error:
            # The machine has no room for more threads. End the started ones.
            if not threads:
                raise
            self._fail(error)
        self._run_next()
        self._done.wait()
        for thread in threads:
            thread.join()
        if self._error is not None:
            raise self._error

    def _main(self, thread: _SimThread, target: Callable[[], None]) -> None:
        self._local.thread = thread
        thread.turn.acquire()
        thread.wait_id += 1
        try:
            if self._error is None:
                target()
        except _Aborted:
            pass
        except BaseException as error:
            self._fail(error)
        # A wake-up for this thread that is still in the queue is void.
        thread.wait_id += 1
        self._alive.remove(thread)
        if not self._alive:
            self._done.set()
            return
        try:
            self._run_next()
        except RuntimeError as error:
            self._fail(error)
            self._run_next()

    def _fail(self, error: BaseException) -> None:
        if self._error is None:
            self._error = error
            for thread in self._alive:
                self.wake(thread)

    def _wake_at(self, at: float, thread: _SimThread) -> None:
        heapq.heappush(self._wakeups, (at, next(self._order), thread, thread.wait_id))

    def _run_next(self) -> None:
        while self._wakeups:
            at, _, thread, wait_id = heapq.heappop(self._wakeups)
            if wait_id != thread.wait_id:
                continue
            if at > self._now:
                self._now = at
            thread.turn.release()
            return
        raise RuntimeError("Every simulated thread waits, and nothing wakes one")


class _VirtualRedis(TenantRedisClient):
    """The real Redis, whose scripts and TIME read the simulated clock."""

    def __init__(self, tenant_id: str, clock: VirtualClock) -> None:
        super().__init__(tenant_id, get_raw_redis_client())
        self._clock = clock

    @override
    def time(self) -> tuple[int, int]:
        # Round, because the scripts cut the time to whole milliseconds. A float
        # just below one would make a caller that woke on time wait again.
        return divmod(round(self._clock.monotonic() * 1_000_000), 1_000_000)

    @override
    def eval(self, script: str, keys: Any, args: Any = None) -> Any:
        self._clock.script_calls += 1
        self._clock.sleep(_SCRIPT_SECONDS)
        return super().eval(
            _SCRIPT_PRELUDE + script, keys=keys, args=[*(args or []), *self.time()]
        )


def install(
    monkeypatch: pytest.MonkeyPatch,
    clock: VirtualClock,
    redis_tenant: str | None = None,
) -> None:
    """Puts the source-API limiter on the simulated clock. With
    ``redis_tenant``, limiters of different tenants share the Redis state of
    that tenant and keep their own state in the process, as the limiters of
    different pods do."""
    pause_ends: dict[str, float] = {}

    class _VirtualRateWindows(RedisRateWindows):
        """Redis keeps a pause as the TTL of a key, on its own clock. So the
        simulation keeps the pauses here."""

        @override
        def pause(self, key: str, seconds: float) -> float:
            end = max(pause_ends.get(key, 0.0), clock.monotonic() + seconds)
            pause_ends[key] = end
            return end - clock.monotonic()

        @override
        def pause_left(self, key: str) -> float:
            return max(0.0, pause_ends.get(key, 0.0) - clock.monotonic())

    # The queue orders waiters of the same millisecond by token, so fixed tokens
    # give each run the same result.
    tokens = random.Random(0)
    module = source_api_limiter
    monkeypatch.setattr(module, "uuid4", lambda: UUID(int=tokens.getrandbits(128)))
    monkeypatch.setattr(
        module,
        "get_redis_client",
        lambda tenant_id: _VirtualRedis(redis_tenant or tenant_id, clock),
    )
    monkeypatch.setattr(module, "RedisRateWindows", _VirtualRateWindows)
    monkeypatch.setattr(module, "time", clock.time_module())
    monkeypatch.setattr(
        module,
        "threading",
        SimpleNamespace(Event=clock.event, Lock=threading.Lock, local=threading.local),
    )
