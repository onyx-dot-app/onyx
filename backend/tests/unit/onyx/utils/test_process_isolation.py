"""The process-isolation helper must convert a native child crash and a hang into
typed parent-side exceptions, while passing normal return values and ordinary
exceptions through unchanged."""

import ctypes
import multiprocessing as mp
import operator
import os
import select
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from multiprocessing.context import ForkServerContext, SpawnContext
from pathlib import Path
from unittest.mock import MagicMock

import psutil
import pytest

from onyx.utils import process_isolation
from onyx.utils.process_isolation import (
    IsolatedProcessCrashed,
    IsolatedProcessError,
    IsolatedProcessPool,
    IsolatedProcessTimeout,
    run_in_isolated_process,
)

# The start methods of the daemon process that runs a connector.
each_daemon_context = pytest.mark.parametrize(
    "ctx",
    [mp.get_context("spawn"), mp.get_context("forkserver")],
    ids=["spawn", "forkserver"],
)


def test_returns_value() -> None:
    assert run_in_isolated_process(abs, -42, timeout=30) == 42


def test_passes_kwargs() -> None:
    assert run_in_isolated_process(int, "ff", base=16, timeout=30) == 255


def test_large_result_crosses_the_boundary() -> None:
    out = run_in_isolated_process(operator.mul, "ab", 3_000_000, timeout=60)
    assert len(out) == 6_000_000


def test_ordinary_exception_is_reraised() -> None:
    with pytest.raises(ValueError):
        run_in_isolated_process(int, "not-an-int", timeout=30)


def test_native_abort_becomes_crash() -> None:
    with pytest.raises(IsolatedProcessCrashed) as exc_info:
        run_in_isolated_process(os.abort, timeout=30)
    # SIGABRT, the signal libpdfium raises on a malformed PDF
    assert exc_info.value.signal_number == 6


def test_native_segfault_becomes_crash() -> None:
    # Null-pointer deref segfaults the child; the parent must see a crash.
    with pytest.raises(IsolatedProcessCrashed):
        run_in_isolated_process(ctypes.string_at, 0, timeout=30)


def test_timeout_is_enforced_and_child_reaped() -> None:
    started = time.monotonic()
    with pytest.raises(IsolatedProcessTimeout):
        run_in_isolated_process(time.sleep, 30, timeout=1)
    # returns near the timeout, not after the full 30s sleep
    assert time.monotonic() - started < 15


def _isolate_from_within(queue: "mp.Queue") -> None:
    try:
        pool = IsolatedProcessPool(1)
        pool_pids = [pool.run(os.getpid, timeout=30) for _ in range(2)]
        pool.close()
        result = run_in_isolated_process(abs, -7, timeout=30)
        queue.put(("ok", (result, len(set(pool_pids)))))
    except Exception as e:
        queue.put(("err", repr(e)))


@each_daemon_context
def test_works_when_caller_is_a_daemon_process(
    ctx: SpawnContext | ForkServerContext,
) -> None:
    # The indexing worker runs as a daemon, and daemons can't have multiprocessing
    # children. Isolation must still work from there (it shells out to subprocess).
    queue: "mp.Queue" = ctx.Queue()
    proc = ctx.Process(target=_isolate_from_within, args=(queue,))
    proc.daemon = True
    proc.start()
    proc.join(60)
    assert proc.exitcode == 0, proc.exitcode
    status, value = queue.get(timeout=5)
    assert status == "ok", value
    assert value == (7, 1)


@pytest.fixture
def pool() -> Iterator[IsolatedProcessPool]:
    pool = IsolatedProcessPool(1)
    yield pool
    pool.close()


def test_pool_reuses_one_child(pool: IsolatedProcessPool) -> None:
    pids = {pool.run(os.getpid, timeout=30) for _ in range(25)}
    assert len(pids) == 1
    assert os.getpid() not in pids


def test_pool_starts_no_child_before_a_call(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object, **__: object) -> None:
        raise AssertionError("a child started")

    monkeypatch.setattr(process_isolation.subprocess, "Popen", fail)
    IsolatedProcessPool(4).close()


def test_pool_child_survives_an_ordinary_exception(pool: IsolatedProcessPool) -> None:
    pid = pool.run(os.getpid, timeout=30)
    with pytest.raises(ValueError):
        pool.run(int, "not-an-int", timeout=30)
    assert pool.run(os.getpid, timeout=30) == pid


def test_pool_replaces_a_child_that_dies(
    pool: IsolatedProcessPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    popen = MagicMock(wraps=subprocess.Popen)
    monkeypatch.setattr(process_isolation.subprocess, "Popen", popen)
    first = pool.run(os.getpid, timeout=30)
    with pytest.raises(IsolatedProcessCrashed):
        pool.run(os.abort, timeout=30)
    second = pool.run(os.getpid, timeout=30)
    with pytest.raises(IsolatedProcessError, match="code 3"):
        pool.run(os._exit, 3, timeout=30)
    third = pool.run(os.getpid, timeout=30)
    assert len({first, second, third}) == 3
    # A call that kills its child is not repeated in a new one.
    assert popen.call_count == 3


@pytest.mark.parametrize("dies_after_the_check", [False, True])
def test_pool_replaces_a_child_that_died_while_idle(
    pool: IsolatedProcessPool,
    monkeypatch: pytest.MonkeyPatch,
    dies_after_the_check: bool,
) -> None:
    pid = pool.run(os.getpid, timeout=30)
    os.kill(pid, signal.SIGKILL)
    os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
    if dies_after_the_check:
        monkeypatch.setattr(subprocess.Popen, "poll", lambda _: None)
    assert pool.run(os.getpid, timeout=30) != pid


def test_pool_replaces_a_child_that_hangs(pool: IsolatedProcessPool) -> None:
    pid = pool.run(os.getpid, timeout=30)
    with pytest.raises(IsolatedProcessTimeout):
        pool.run(time.sleep, 30, timeout=1)
    assert not psutil.pid_exists(pid)
    assert pool.run(abs, -7, timeout=30) == 7


def test_pool_replaces_a_child_that_grew(
    pool: IsolatedProcessPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = pool.run(os.getpid, timeout=30)
    monkeypatch.setattr(process_isolation, "MAX_POOLED_CHILD_RSS_BYTES", 1)
    assert pool.run(os.getpid, timeout=30) == pid
    assert not psutil.pid_exists(pid)
    assert pool.run(os.getpid, timeout=30) != pid


def test_pool_runs_at_most_size_children() -> None:
    pool = IsolatedProcessPool(2)
    try:
        with ThreadPoolExecutor(8) as executor:
            calls = [
                executor.submit(pool.run, os.getpid, timeout=30) for _ in range(16)
            ]
        assert len({c.result() for c in calls}) <= 2
    finally:
        pool.close()


def test_pool_timeout_does_not_count_the_wait_for_a_child(
    pool: IsolatedProcessPool,
) -> None:
    pool.run(abs, 0, timeout=30)
    with ThreadPoolExecutor(2) as executor:
        calls = [executor.submit(pool.run, time.sleep, 2, timeout=3) for _ in range(2)]
    assert [call.result() for call in calls] == [None, None]


def test_closed_pool_leaves_no_child(pool: IsolatedProcessPool) -> None:
    pid = pool.run(os.getpid, timeout=30)
    pool.close()
    assert not psutil.pid_exists(pid)


# Backtracks for ever without releasing the GIL, so no thread in the child can act.
_HANG_WITH_GIL = """
import re
held_open = open({fifo!r}, "w")
held_open.write("started")
held_open.flush()
re.match("(a+)+$", "a" * 60 + "b")
"""


def _hang_in_pool(fifo: str) -> None:
    IsolatedProcessPool(1).run(exec, _HANG_WITH_GIL.format(fifo=fifo), timeout=60)


@pytest.mark.skipif(sys.platform != "linux", reason="uses Linux pipe signals")
@each_daemon_context
def test_busy_child_dies_with_a_killed_parent(
    ctx: SpawnContext | ForkServerContext, tmp_path: Path
) -> None:
    fifo = tmp_path / "child"
    os.mkfifo(fifo)
    # The child holds the other end, so the end of the file is the child's death.
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    parent = ctx.Process(target=_hang_in_pool, args=(str(fifo),), daemon=True)
    parent.start()
    try:
        assert select.select([reader], [], [], 60)[0]
        assert os.read(reader, 100) == b"started"
        parent.kill()
        parent.join(10)
        assert select.select([reader], [], [], 10)[0], "the child is still alive"
        assert os.read(reader, 100) == b""
    finally:
        parent.kill()
        os.close(reader)
