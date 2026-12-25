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
from collections.abc import Callable
from pathlib import Path

import psutil
import pytest

from onyx.background.indexing.job_client import (
    SimpleJob,
    SimpleJobClient,
    SimpleJobException,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="Only Linux uses the fork server"
)

_ENV_VAR = "ONYX_TEST_SIMPLE_JOB_CLIENT"
_WAIT_SECONDS = 60.0

# Runs in a new interpreter, as the fork server does.
_IMPORT_AND_REPORT = """
import importlib, json, os, sys
before = set(os.listdir("/proc/self/fd"))
importlib.import_module(sys.argv[1])
sockets = []
for fd in set(os.listdir("/proc/self/fd")) - before:
    try:
        target = os.readlink(f"/proc/self/fd/{fd}")
    except FileNotFoundError:
        continue
    if target.startswith(("socket:", "anon_inode:")):
        sockets.append(target)
print("REPORT" + json.dumps(
    {
        "threads": len(os.listdir("/proc/self/task")),
        "sockets": sockets,
        "numpy_random": "numpy.random" in sys.modules,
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
                "uuid": str(uuid.uuid4()),
            }
        )
    )


def _fail_with_code(code: int) -> None:
    raise SimpleJobException("the job failed", code=code)


def _write_pid_and_sleep(path: str) -> None:
    Path(path).write_text(f"{os.getpid()} {os.getppid()}")
    threading.Event().wait(_WAIT_SECONDS * 2)


def _submit(func: Callable, *args: str | int) -> SimpleJob:
    job = SimpleJobClient().submit(func, *args)
    assert job is not None and job.process is not None
    return job


def _run(func: Callable, *args: str | int) -> SimpleJob:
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


def _wait_until_gone(pid: int) -> None:
    try:
        psutil.Process(pid).wait(timeout=_WAIT_SECONDS)
    except psutil.NoSuchProcess:
        pass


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
    assert report == {"threads": 1, "sockets": [], "numpy_random": False}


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
    for source in ("random", "uuid"):
        assert first[source] != second[source], source


def test_a_failed_job_keeps_its_exit_code_and_exception() -> None:
    job = _run(_fail_with_code, 250)

    assert job.status == "error"
    assert job.process is not None and job.process.exitcode == 250
    assert "the job failed" in job.exception()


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

    os.kill(server_pid, signal.SIGKILL)
    job.wait(timeout=_WAIT_SECONDS)

    assert job.status == "error"
    _wait_until_gone(pid)
    # The next job starts a new fork server.
    assert _run(_report_state, str(tmp_path / "next")).status == "finished"


def test_a_job_stops_when_the_worker_dies(tmp_path: Path) -> None:
    worker = mp.get_context("spawn").Process(
        target=_submit_and_sleep, args=(str(tmp_path / "pids"),)
    )
    worker.start()
    pid, server_pid = _read_pids(tmp_path / "pids")

    worker.kill()
    worker.join()

    _wait_until_gone(pid)
    _wait_until_gone(server_pid)


def test_a_job_is_spawned_when_the_fork_server_does_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _no_answer(_fds: list[int]) -> tuple[int, int]:
        raise EOFError("unexpected EOF")

    monkeypatch.setattr("multiprocessing.forkserver.connect_to_new_process", _no_answer)

    assert _run(_report_state, str(tmp_path / "state")).status == "finished"
    state = json.loads((tmp_path / "state").read_text())
    assert state["parent_pid"] == os.getpid()
