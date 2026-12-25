"""Run a callable in a child process so a native crash (SIGSEGV/SIGABRT) or a hang
takes down the child, not the caller; the parent gets a typed error and decides how
to recover. ``run_in_isolated_process`` starts one child per call.
``IsolatedProcessPool`` keeps its children, for many calls whose imports are slow.

Uses subprocess, not multiprocessing: the indexing worker is a daemon process, and
daemons can't have multiprocessing children.
"""

import pickle
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from contextlib import suppress
from queue import LifoQueue
from typing import Any, TypeVar

import psutil

from onyx.utils.isolated_runner import (
    STATUS_EXC,
    STATUS_OK,
    read_message,
    write_message,
)

T = TypeVar("T")

_RUNNER_MODULE = "onyx.utils.isolated_runner"

# A pooled child above this size is replaced, since parsers leak and one large file
# can leave a large heap behind.
MAX_POOLED_CHILD_RSS_BYTES = 768 * 1024 * 1024


class IsolatedProcessError(Exception):
    """The isolated call did not return a value (crash, timeout, or lost result)."""


class IsolatedProcessCrashed(IsolatedProcessError):
    """Child was killed by a signal, e.g. a native abort/segfault in the callee."""

    def __init__(self, signal_number: int) -> None:
        self.signal_number = signal_number
        try:
            label = signal.Signals(signal_number).name
        except ValueError:
            label = f"signal {signal_number}"
        super().__init__(f"isolated process killed by {label}")


class IsolatedProcessTimeout(IsolatedProcessError):
    """Child exceeded the wall-clock timeout and was terminated."""

    def __init__(self, timeout_seconds: float) -> None:
        self.timeout_seconds = timeout_seconds
        super().__init__(f"isolated process exceeded {timeout_seconds:g}s timeout")


class _IsolatedWorker:
    """One child process, started by the first call and kept for the next one. A
    crash or a timeout ends the child, and the next call starts a new one."""

    def __init__(self) -> None:
        self._process: subprocess.Popen[bytes] | None = None

    def run(self, fn: Callable[..., T], *args: Any, timeout: float, **kwargs: Any) -> T:
        request = pickle.dumps((fn, args, kwargs))
        if self._process is not None and self._process.poll() is not None:
            self.close()  # died while idle
        reused = self._process is not None
        if self._process is None:
            try:
                self._process = subprocess.Popen(
                    [sys.executable, "-m", _RUNNER_MODULE],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    # Never read: the child dies when this end closes.
                    stderr=subprocess.PIPE,
                )
            except OSError as e:
                raise IsolatedProcessError(
                    f"could not start isolated process: {e}"
                ) from e
        process = self._process
        if process.stdin is None or process.stdout is None:
            raise RuntimeError("Bug: the isolated process has no pipes")

        timed_out = threading.Event()

        def expire() -> None:
            timed_out.set()
            process.kill()

        # Killing the child ends a blocked read or write below.
        timer = threading.Timer(timeout, expire)
        timer.daemon = True
        timer.start()
        sent = False
        result: bytes | None = None
        try:
            write_message(process.stdin, request)
            sent = True
            result = read_message(process.stdout)
        except (EOFError, OSError):
            process.wait()
        finally:
            timer.cancel()
            timer.join()
            if result is None or timed_out.is_set():
                self.close()

        if result is None:
            if timed_out.is_set():
                raise IsolatedProcessTimeout(timeout)
            if reused and not sent:
                # An idle child died after the check above. It never had the whole
                # request, so fn did not run and is not what killed it.
                return self.run(fn, *args, timeout=timeout, **kwargs)
            if process.returncode < 0:  # killed by signal -returncode
                raise IsolatedProcessCrashed(-process.returncode)
            raise IsolatedProcessError(
                f"isolated process exited with code {process.returncode}"
            )

        # Trusted input: our own child's result, not external data.
        status, value = pickle.loads(result)  # noqa: S301
        if status == STATUS_OK:
            return value
        if status == STATUS_EXC and isinstance(value, BaseException):
            raise value
        raise IsolatedProcessError(f"isolated process failed: {value!r}")

    def close_if_large(self) -> None:
        if self._process is None:
            return
        try:
            rss = psutil.Process(self._process.pid).memory_info().rss
        except psutil.Error:
            rss = None
        if rss is None or rss > MAX_POOLED_CHILD_RSS_BYTES:
            self.close()

    def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        process.kill()
        process.wait()
        for pipe in (process.stdin, process.stdout, process.stderr):
            if pipe is not None:
                # Closing flushes what a dead child did not read.
                with suppress(OSError):
                    pipe.close()


def run_in_isolated_process(
    fn: Callable[..., T], *args: Any, timeout: float, **kwargs: Any
) -> T:
    """Run ``fn(*args, **kwargs)`` in a child process and return its result.

    fn's own exceptions are re-raised unchanged. A native crash raises
    ``IsolatedProcessCrashed`` and a timeout raises ``IsolatedProcessTimeout`` (both
    subclass ``IsolatedProcessError``, so callers can catch the base and fall back).
    fn and args must be picklable.
    """
    worker = _IsolatedWorker()
    try:
        return worker.run(fn, *args, timeout=timeout, **kwargs)
    finally:
        worker.close()


class IsolatedProcessPool:
    """Runs calls as ``run_in_isolated_process`` does, but in at most ``size``
    children that stay for later calls, so the callee's imports are paid once per
    child. A crash or a timeout costs only its own call. A child starts when a call
    needs it. ``timeout`` starts when a child is free.

    The owner must ``close`` the pool after its last call. A call after ``close``
    starts a new child. When the owner dies, its children die too.
    """

    def __init__(self, size: int) -> None:
        self._workers = [_IsolatedWorker() for _ in range(size)]
        # Last in, first out: calls in sequence use one child.
        self._free: LifoQueue[_IsolatedWorker] = LifoQueue()
        for worker in self._workers:
            self._free.put(worker)

    def run(self, fn: Callable[..., T], *args: Any, timeout: float, **kwargs: Any) -> T:
        worker = self._free.get()
        try:
            return worker.run(fn, *args, timeout=timeout, **kwargs)
        finally:
            worker.close_if_large()
            self._free.put(worker)

    def close(self) -> None:
        for worker in self._workers:
            worker.close()
