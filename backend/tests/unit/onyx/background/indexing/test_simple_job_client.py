"""`SimpleJobClient` forks its jobs from a fork server on Linux. These tests use real
processes, because the subject is what a forked child shares and who its parent is."""

import gc
import json
import multiprocessing as mp
import os
import random
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import forkserver
from multiprocessing.connection import wait
from multiprocessing.context import ForkServerProcess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, call

import numpy as np
import psutil
import pytest
import sentry_sdk
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

from onyx.background.indexing import job_client
from onyx.background.indexing.job_client import (
    SimpleJob,
    SimpleJobClient,
    SimpleJobException,
    _IdleForkServerStopper,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="Only Linux uses the fork server"
)

_ENV_VAR = "ONYX_TEST_SIMPLE_JOB_CLIENT"
_WAIT_SECONDS = 60.0

# Some libraries keep a generator like this one.
_LIBRARY_GENERATOR = random.Random()

_REPORT_LOG_FILES = """
import importlib, psutil, sys
for module in sys.argv[1:]:
    importlib.import_module(module)
    files = [file.path for file in psutil.Process().open_files()]
    print("REPORT", sum(path.endswith(".log") for path in files))
"""

# Runs in a new interpreter, as the fork server does.
_IMPORT_AND_REPORT = """
import atexit, gc, importlib, json, os, sys, threading
callbacks = []
register = atexit.register
def record(func, *args, **kwargs):
    callbacks.append(getattr(func, "__module__", None) or "")
    return register(func, *args, **kwargs)
atexit.register = record
before = set(os.listdir("/proc/self/fd"))
importlib.import_module(sys.argv[1])
open_files = []
for fd in set(os.listdir("/proc/self/fd")) - before:
    try:
        target = os.readlink(f"/proc/self/fd/{fd}")
    except FileNotFoundError:
        continue
    open_files.append(target)
lock_types = (type(threading.Lock()), type(threading.RLock()))
print("REPORT" + json.dumps(
    {
        "threads": len(os.listdir("/proc/self/task")),
        "open_files": open_files,
        "onyx_exit_callbacks": [
            module for module in callbacks if module.startswith(("onyx.", "ee."))
        ],
        "held_locks": sum(
            "unlocked" not in repr(lock)
            for lock in {
                id(value): value
                for owner in gc.get_objects()
                for value in gc.get_referents(owner)
                if isinstance(value, lock_types)
            }.values()
        ),
    }
))
"""


def _report_state(path: str) -> None:
    Path(path).write_text(
        json.dumps(
            {
                "parent_pid": os.getppid(),
                "env": os.environ.get(_ENV_VAR),
                "frozen_objects": gc.get_freeze_count(),
                "random": random.random(),
                "library": _LIBRARY_GENERATOR.random(),
                "numpy": float(np.random.rand()),
                "uuid": str(uuid.uuid4()),
            }
        )
    )


def _fail_with_code(code: int) -> None:
    raise SimpleJobException("the job failed", code=code)


def _fail() -> None:
    raise ValueError("the connector failed")


class _FlushMarker(Transport):
    def __init__(self, path: str) -> None:
        super().__init__()
        self._path = path

    def capture_envelope(self, envelope: Envelope) -> None:
        pass

    def flush(self, timeout: float, callback: Any = None) -> None:  # noqa: ARG002
        Path(self._path).touch()


def _fail_with_sentry(path: str) -> None:
    # Without the default integrations, Sentry registers no exit callback. The same
    # occurs in a child when the fork server registered it.
    sentry_sdk.init(
        dsn="http://key@127.0.0.1:9/1",
        transport=_FlushMarker(path),
        default_integrations=False,
    )
    raise ValueError("the connector failed")


def _multiply(path: str) -> None:
    ones = np.ones((600, 600))
    Path(path).write_text(str((ones @ ones)[0, 0]))


def _write_pid_and_sleep(path: str) -> None:
    Path(path).write_text(f"{os.getpid()} {os.getppid()}")
    threading.Event().wait(_WAIT_SECONDS * 2)


def _wait_for_file(path: str) -> str:
    deadline = time.monotonic() + _WAIT_SECONDS
    while not Path(path).exists() and time.monotonic() < deadline:
        threading.Event().wait(0.05)
    return path


class _PausesForkedProcess:
    """The child loads its arguments before it calls any Onyx code. A spawned child
    does not pause: its parent is the worker."""

    def __init__(self, pids: Path, go: Path) -> None:
        self._args = (os.getpid(), str(pids), str(go))

    def __reduce__(self) -> tuple[Callable, tuple[int, str, str]]:
        return _pause_forked_process, self._args


def _pause_forked_process(worker_pid: int, pids: str, go: str) -> None:
    if os.getppid() != worker_pid:
        _write_pids_and_wait(pids, go)


def _write_pids_and_wait(pids: str, go: str) -> str:
    Path(pids).write_text(f"{os.getpid()} {os.getppid()}")
    return _wait_for_file(go)


def _append_parent(path: str, _pause: None = None) -> None:
    with open(path, "a") as f:
        f.write(f"{os.getppid()}\n")


def _submit(func: Callable, *args: Any) -> SimpleJob:
    job = SimpleJobClient().submit(func, *args)
    assert job is not None and job.process is not None
    return job


def _run(func: Callable, *args: Any) -> SimpleJob:
    job = _submit(func, *args)
    job.wait(timeout=_WAIT_SECONDS)
    return job


def _submit_and_sleep(path: str) -> None:
    job = _submit(_write_pid_and_sleep, path)
    job.wait(timeout=_WAIT_SECONDS * 2)


def _read_pids(path: Path) -> tuple[int, int]:
    deadline = time.monotonic() + _WAIT_SECONDS
    while time.monotonic() < deadline:
        if path.exists() and len(pids := path.read_text().split()) == 2:
            return int(pids[0]), int(pids[1])
        threading.Event().wait(0.05)
    raise TimeoutError("The job did not start")


def _wait_until_dead(pid: int) -> None:
    """A dead fork server stays a zombie until the next job starts. psutil's own wait
    would reap it, and multiprocessing would then not find its child."""
    deadline = time.monotonic() + _WAIT_SECONDS
    while time.monotonic() < deadline:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return
        except psutil.NoSuchProcess:
            return
        threading.Event().wait(0.05)
    raise TimeoutError(f"Process {pid} still runs")


def _kill_fork_server(server_pid: int) -> None:
    assert server_pid != os.getpid(), "The job was spawned"
    os.kill(server_pid, signal.SIGKILL)
    _wait_until_dead(server_pid)


def _stop_fork_server(server_pid: int) -> None:
    assert server_pid != os.getpid(), "The job was spawned"
    os.kill(server_pid, signal.SIGSTOP)


@pytest.fixture(autouse=True)
def fresh_job_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A test that kills the server makes this process spawn its later jobs."""
    stopper = _IdleForkServerStopper()
    monkeypatch.setattr(job_client, "_idle_stopper", stopper)
    monkeypatch.setattr(job_client, "_use_fork_server", True)
    monkeypatch.setattr(job_client, "_failed_job_starts", 0)
    yield
    # Its thread must not act in a later test, which can patch the limits.
    with stopper._lock:
        setattr(stopper, "_stop_if_idle", lambda: True)  # noqa: B010


def test_the_docfetching_import_starts_no_thread_and_opens_no_connection() -> None:
    """A fork copies only the calling thread, and it shares each open connection. An
    import that starts a thread or connects makes every docfetching process unsafe."""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            _IMPORT_AND_REPORT,
            "onyx.background.celery.tasks.docfetching.tasks",
        ],
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(sys.path),
            # The import of app_base starts Sentry when a DSN is set.
            "SENTRY_DSN": "http://key@127.0.0.1:9/1",
            # OpenBLAS stops its own thread pool before a fork.
            "OPENBLAS_NUM_THREADS": "1",
            # The fork server closes its log files.
            "LOG_TO_FILE": "false",
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout.rsplit("REPORT", 1)[1])
    # numpy seeds its global generator on import and not after a fork, so each job
    # would get the same numbers.
    # A forked child does not run the exit callbacks.
    assert report == {
        "threads": 1,
        "open_files": [],
        "onyx_exit_callbacks": [],
        "held_locks": 0,
    }


def test_the_fork_server_keeps_no_log_file_open(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            _REPORT_LOG_FILES,
            "onyx.background.indexing.job_client",
            "onyx.background.indexing.fork_server",
        ],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(sys.path),
            "DEV_LOGGING_ENABLED": "true",
            "LOG_TO_FILE": "true",
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    after_job_module, after_fork_server = [
        int(line.split()[1])
        for line in result.stdout.splitlines()
        if line.startswith("REPORT")
    ]
    assert after_job_module > 0
    assert after_fork_server == 0


def test_jobs_share_one_fork_server_but_not_its_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    states = []
    for name in ("first", "second"):
        # The second value is set after the fork server started.
        monkeypatch.setenv(_ENV_VAR, name)
        path = tmp_path / name
        assert _run(_report_state, str(path)).status == "finished"
        states.append(json.loads(path.read_text()))

    first, second = states
    assert first["parent_pid"] == second["parent_pid"] != os.getpid()
    assert (first["env"], second["env"]) == ("first", "second")
    assert first["frozen_objects"] > 0
    for source in ("random", "library", "numpy", "uuid"):
        assert first[source] != second[source], source


def test_a_failed_job_keeps_its_exit_code_and_exception() -> None:
    job = _run(_fail_with_code, 250)

    assert job.status == "error"
    assert job.process is not None and job.process.exitcode == 250
    assert "the job failed" in job.exception()


def test_two_threads_read_the_same_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """The start of a job polls the process of each other job. The fork server sends an
    exit code one time."""
    job = _submit(_fail_with_code, 250)
    process = job.process
    assert process is not None
    assert wait([process.sentinel], timeout=_WAIT_SECONDS)
    read = forkserver.read_signed

    def _slow_read(fd: int) -> int:
        threading.Event().wait(0.3)
        return read(fd)

    monkeypatch.setattr(forkserver, "read_signed", _slow_read)
    with ThreadPoolExecutor() as executor:
        codes = list(executor.map(lambda _: process.exitcode, range(4)))

    assert codes == [250] * 4
    assert process.exitcode == 250


def test_a_failed_job_sends_its_last_sentry_events(tmp_path: Path) -> None:
    job = _run(_fail_with_sentry, str(tmp_path / "flushed"))

    assert job.status == "error"
    assert (tmp_path / "flushed").exists()


def test_a_job_can_use_the_native_threads_of_the_fork_server(tmp_path: Path) -> None:
    """The import of numpy starts the OpenBLAS threads. A fork does not copy them."""
    job = _run(_multiply, str(tmp_path / "result"))

    assert job.status == "finished"
    assert float((tmp_path / "result").read_text()) == 600.0


def test_a_canceled_job_stops(tmp_path: Path) -> None:
    job = _submit(_write_pid_and_sleep, str(tmp_path / "pids"))
    pid, _ = _read_pids(tmp_path / "pids")

    assert job.terminate_and_wait(sigterm_grace_seconds=_WAIT_SECONDS) is True

    assert job.process is not None
    assert job.process.exitcode == 128 + signal.SIGTERM
    assert not psutil.pid_exists(pid)


def test_a_job_stops_when_the_fork_server_dies(tmp_path: Path) -> None:
    """The worker then reports the job as failed, so the job must not continue."""
    job = _submit(_write_pid_and_sleep, str(tmp_path / "pids"))
    pid, server_pid = _read_pids(tmp_path / "pids")

    _kill_fork_server(server_pid)
    job.wait(timeout=_WAIT_SECONDS)

    assert job.status == "error"
    _wait_until_dead(pid)


def test_a_worker_spawns_its_jobs_after_it_lost_the_fork_server(tmp_path: Path) -> None:
    """If the server dies after each fork, each attempt would be lost."""
    lost = _submit(_write_pid_and_sleep, str(tmp_path / "pids"))
    _, server_pid = _read_pids(tmp_path / "pids")
    _kill_fork_server(server_pid)
    lost.wait(timeout=_WAIT_SECONDS)
    assert lost.lost_fork_server() is True

    for name in ("second", "third"):
        assert _run(_report_state, str(tmp_path / name)).status == "finished"
        state = json.loads((tmp_path / name).read_text())
        assert state["parent_pid"] == os.getpid()


def test_a_job_stops_when_the_worker_dies(tmp_path: Path) -> None:
    worker = mp.get_context("spawn").Process(
        target=_submit_and_sleep, args=(str(tmp_path / "pids"),)
    )
    worker.start()
    pid, server_pid = _read_pids(tmp_path / "pids")

    worker.kill()
    worker.join()

    _wait_until_dead(pid)
    _wait_until_dead(server_pid)


def test_a_job_is_spawned_when_the_fork_server_does_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _no_answer(_fds: list[int]) -> tuple[int, int]:
        raise EOFError("unexpected EOF")

    monkeypatch.setattr("multiprocessing.forkserver.connect_to_new_process", _no_answer)

    assert _run(_report_state, str(tmp_path / "state")).status == "finished"
    state = json.loads((tmp_path / "state").read_text())
    assert state["parent_pid"] == os.getpid()
    assert job_client._use_fork_server is False


def test_a_job_runs_one_time_when_the_fork_server_dies_before_it_starts(
    tmp_path: Path,
) -> None:
    marker, go = tmp_path / "marker", tmp_path / "go"
    with ThreadPoolExecutor() as executor:
        run = executor.submit(
            _run,
            _append_parent,
            str(marker),
            _PausesForkedProcess(tmp_path / "pids", go),
        )
        pid, server_pid = _read_pids(tmp_path / "pids")
        _kill_fork_server(server_pid)
        go.touch()
        assert run.result(timeout=_WAIT_SECONDS).status == "finished"

    _wait_until_dead(pid)
    assert marker.read_text().split() == [str(os.getpid())]


def test_a_job_runs_one_time_with_spawn_when_the_forked_process_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_client, "_JOB_START_SECONDS", 0.5)
    marker = tmp_path / "marker"

    for number in range(1, 5):
        pids = tmp_path / f"pids{number}"
        pause = _PausesForkedProcess(pids, tmp_path / "never")
        assert _run(_append_parent, str(marker), pause).status == "finished"
        assert marker.read_text().split() == [str(os.getpid())] * number
        # After three such starts, this worker does not try the fork server again.
        assert pids.exists() is (number <= 3)
        assert job_client._use_fork_server is (number < 3)
        if pids.exists():
            _wait_until_dead(_read_pids(pids)[0])


def test_a_forked_process_that_is_late_does_no_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also if the kill does not reach it."""
    monkeypatch.setattr(job_client, "_JOB_START_SECONDS", 0.5)
    monkeypatch.setattr(job_client, "_EXIT_REPORT_SECONDS", 0.5)
    monkeypatch.setattr(ForkServerProcess, "kill", lambda _: None)
    marker, go = tmp_path / "marker", tmp_path / "go"
    pause = _PausesForkedProcess(tmp_path / "pids", go)

    assert _run(_append_parent, str(marker), pause).status == "finished"
    pid, _ = _read_pids(tmp_path / "pids")
    assert not job_client._has_ended(pid)
    go.touch()
    _wait_until_dead(pid)

    assert marker.read_text().split() == [str(os.getpid())]


@pytest.mark.parametrize(
    ("unsafe_import", "error"),
    [
        (
            "import threading as t; "
            "t.Thread(target=t.Event().wait, daemon=True).start()",
            "An import started a thread",
        ),
        ("import socket; a, b = socket.socketpair()", "An import left a socket open"),
    ],
)
def test_the_fork_server_does_not_start_after_an_unsafe_import(
    unsafe_import: str, error: str
) -> None:
    with subprocess.Popen(
        [
            sys.executable,
            "-c",
            f"{unsafe_import}\nimport onyx.background.indexing.fork_server",
        ],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        _, stderr = process.communicate(timeout=_WAIT_SECONDS)
    assert process.returncode != 0
    assert error in stderr


def test_a_job_is_spawned_when_the_fork_server_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = _submit(_write_pid_and_sleep, str(tmp_path / "pids"))
    pid, server_pid = _read_pids(tmp_path / "pids")
    monkeypatch.setattr(job_client, "_FORK_SERVER_REPLY_SECONDS", 0.5)

    _stop_fork_server(server_pid)
    assert _run(_report_state, str(tmp_path / "state")).status == "finished"

    state = json.loads((tmp_path / "state").read_text())
    assert state["parent_pid"] == os.getpid()
    # The hung server cannot fork the job later, and its other job ends.
    _wait_until_dead(server_pid)
    _wait_until_dead(pid)
    assert running.status == "error"
    # Another hang would cost the whole deadline again.
    assert job_client._use_fork_server is False


def test_a_job_that_ends_after_the_fork_server_hung_gives_its_slot_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    go = tmp_path / "go"
    job = _submit(_write_pids_and_wait, str(tmp_path / "pids"), str(go))
    pid, server_pid = _read_pids(tmp_path / "pids")
    monkeypatch.setattr(job_client, "_EXIT_REPORT_SECONDS", 0.5)

    _stop_fork_server(server_pid)
    # The job still runs, so its server stays.
    job.wait(timeout=0.5)
    assert job.status == "running"
    assert psutil.Process(server_pid).status() == psutil.STATUS_STOPPED

    go.touch()
    _wait_until_dead(pid)
    job.wait(timeout=0.5)

    assert job.status == "error"
    _wait_until_dead(server_pid)


def test_a_late_kill_does_not_hit_the_next_fork_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another thread can replace the hung server just before this thread looks for it."""
    go = tmp_path / "go"
    job = _submit(_write_pids_and_wait, str(tmp_path / "pids"), str(go))
    pid, server_pid = _read_pids(tmp_path / "pids")
    monkeypatch.setattr(job_client, "_EXIT_REPORT_SECONDS", 0.5)
    _stop_fork_server(server_pid)
    go.touch()
    _wait_until_dead(pid)
    find_fork_server = job_client._find_fork_server
    next_jobs: list[SimpleJob] = []

    def _find_after_a_replacement() -> psutil.Process | None:
        _kill_fork_server(server_pid)
        next_jobs.append(_submit(_write_pid_and_sleep, str(tmp_path / "next")))
        _read_pids(tmp_path / "next")
        return find_fork_server()

    monkeypatch.setattr(job_client, "_find_fork_server", _find_after_a_replacement)
    job.wait(timeout=0.5)

    next_pid, next_server_pid = _read_pids(tmp_path / "next")
    assert next_server_pid not in (server_pid, os.getpid())
    # A job ends at once when its fork server is killed.
    next_jobs[0].wait(timeout=2)
    assert next_jobs[0].status == "running"
    os.kill(next_pid, signal.SIGKILL)
    next_jobs[0].wait(timeout=_WAIT_SECONDS)


def test_a_cancel_returns_when_the_fork_server_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _submit(_write_pid_and_sleep, str(tmp_path / "pids"))
    pid, server_pid = _read_pids(tmp_path / "pids")
    monkeypatch.setattr(job_client, "_EXIT_REPORT_SECONDS", 0.5)

    _stop_fork_server(server_pid)
    assert job.terminate_and_wait(sigterm_grace_seconds=0.5) is True

    assert job.status == "error"
    _wait_until_dead(pid)
    _wait_until_dead(server_pid)


@pytest.fixture
def fast_idle_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(job_client, "_FORK_SERVER_IDLE_SECONDS", 0.0)
    monkeypatch.setattr(job_client, "_FORK_SERVER_IDLE_CHECK_SECONDS", 0.02)


@pytest.mark.usefixtures("fast_idle_stop")
def test_an_idle_fork_server_stops_and_the_next_job_starts_a_new_one(
    tmp_path: Path,
) -> None:
    server_pids = []
    for name in ("first", "second"):
        assert _run(_report_state, str(tmp_path / name)).status == "finished"
        server_pid = json.loads((tmp_path / name).read_text())["parent_pid"]
        assert server_pid != os.getpid(), "The job was spawned"
        _wait_until_dead(server_pid)
        server_pids.append(server_pid)
    assert server_pids[0] != server_pids[1]


@pytest.mark.usefixtures("fast_idle_stop")
def test_the_idle_stop_spares_a_running_job(tmp_path: Path) -> None:
    go = tmp_path / "go"
    job = _submit(_write_pids_and_wait, str(tmp_path / "pids"), str(go))
    _, server_pid = _read_pids(tmp_path / "pids")

    # About 50 idle checks.
    job.wait(timeout=1)
    assert job.status == "running"

    go.touch()
    job.wait(timeout=_WAIT_SECONDS)
    assert job.status == "finished"
    _wait_until_dead(server_pid)


@pytest.mark.usefixtures("fast_idle_stop")
def test_the_idle_stop_spares_a_job_that_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server has no child yet when a start is in progress."""
    connect = forkserver.connect_to_new_process
    stopped: list[bool] = []

    def _check_and_connect(fds: list[int]) -> tuple[int, int]:
        forkserver.ensure_running()
        stopped.append(job_client._idle_stopper._stop_if_idle())
        return connect(fds)

    monkeypatch.setattr(forkserver, "connect_to_new_process", _check_and_connect)

    assert _run(_report_state, str(tmp_path / "state")).status == "finished"
    assert stopped == [False]
    state = json.loads((tmp_path / "state").read_text())
    assert state["parent_pid"] != os.getpid(), "The job was spawned"


def test_a_start_does_not_wait_for_the_search_of_the_idle_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The search reads each process of the machine, which can take many seconds."""
    searching, end_search = threading.Event(), threading.Event()
    stopper = job_client._idle_stopper

    def _slow_search() -> None:
        searching.set()
        end_search.wait(_WAIT_SECONDS)

    monkeypatch.setattr(job_client, "_find_fork_server", _slow_search)
    with ThreadPoolExecutor() as executor:
        check = executor.submit(stopper._stop_if_idle)
        assert searching.wait(_WAIT_SECONDS)
        job = executor.submit(_run, _report_state, str(tmp_path / "state"))
        try:
            assert job.result(timeout=_WAIT_SECONDS / 4).status == "finished"
        finally:
            end_search.set()
        # A job started during the search, so its result is out of date.
        assert check.result(timeout=_WAIT_SECONDS) is False


def test_only_a_job_without_an_exception_lost_its_fork_server(tmp_path: Path) -> None:
    assert _run(_fail).lost_fork_server() is False

    job = _submit(_write_pid_and_sleep, str(tmp_path / "pids"))
    _, server_pid = _read_pids(tmp_path / "pids")
    assert job.lost_fork_server() is False
    _kill_fork_server(server_pid)
    job.wait(timeout=_WAIT_SECONDS)
    assert job.lost_fork_server() is True


def test_an_orphaned_job_flushes_telemetry_before_it_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = MagicMock()
    calls.exit.side_effect = SystemExit
    monkeypatch.setattr(job_client, "reap_children_before_exit", calls.reap)
    monkeypatch.setattr(job_client, "stop_telemetry", calls.stop_telemetry)
    monkeypatch.setattr(os, "_exit", calls.exit)
    worker = MagicMock()
    worker.is_alive.return_value = False

    with pytest.raises(SystemExit):
        job_client._exit_if_orphaned(worker, None)

    assert calls.mock_calls == [
        call.reap(),
        call.stop_telemetry(flush_timeout=job_client.EXIT_FLUSH_SECONDS),
        call.exit(job_client.SIGTERM_EXIT_CODE),
    ]
