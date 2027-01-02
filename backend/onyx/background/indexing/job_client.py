"""Custom client that works similarly to Dask, but simpler and more lightweight.
Dask jobs behaved very strangely - they would die all the time, retries would
not follow the expected behavior, etc.

NOTE: cannot use Celery directly due to
https://github.com/celery/celery/issues/7007#issuecomment-1740139367"""

import gc
import multiprocessing as mp
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from multiprocessing import forkserver, popen_forkserver
from multiprocessing.connection import Connection
from multiprocessing.context import ForkServerProcess, SpawnProcess
from multiprocessing.process import BaseProcess
from multiprocessing.queues import Queue
from typing import Any, Literal, Optional

import psutil
import sentry_sdk
from pydantic import BaseModel, ConfigDict, PrivateAttr

from onyx.configs.constants import POSTGRES_CELERY_WORKER_INDEXING_CHILD_APP_NAME
from onyx.db.engine.sql_engine import SqlEngine
from onyx.server.metrics.child_process_relay import (
    start_relay_writer,
    stop_relay_writer,
)
from onyx.utils.fleet_telemetry import (
    EXIT_FLUSH_SECONDS,
    start_telemetry,
    stop_telemetry,
)
from onyx.utils.logger import setup_logger
from onyx.utils.os_reaper import (
    SIGTERM_EXIT_CODE,
    become_child_subreaper,
    install_sigterm_drain,
    reap_children_before_exit,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA, TENANT_ID_PREFIX
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

logger = setup_logger()

# A fork server imports the job's module once and forks each job from it. The fork
# is safe because that process has no threads and no connections. macOS system
# libraries are not safe to fork, and Windows has no fork server.
_use_fork_server = sys.platform == "linux"
_FORK_SERVER_MODULE = "onyx.background.indexing.fork_server"
# The first reply comes after the import of the job's module, which can take many
# seconds in a new container.
_FORK_SERVER_REPLY_SECONDS = 120.0
# From the fork to the report that the process is ready.
_JOB_START_SECONDS = 30.0
_MAX_FAILED_JOB_STARTS = 3
_failed_job_starts = 0
_READY = b"ready"
_START = b"start"
_PARENT_CHECK_SECONDS = 1.0
# From the end of a job to the report of its exit code.
_EXIT_REPORT_SECONDS = 5.0
# An idle fork server holds about 300 MB. A new one costs one slow start.
_FORK_SERVER_IDLE_SECONDS = 10 * 60.0
_FORK_SERVER_IDLE_CHECK_SECONDS = 30.0
# What multiprocessing reports when the fork server is gone. A job that fails with this
# code also reports an exception.
_NO_EXIT_CODE = 255


class SimpleJobException(Exception):
    """lets us raise an exception that will return a specific error code"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        code: int | None = kwargs.pop("code", None)
        self.code = code
        super().__init__(*args, **kwargs)


JobStatusType = (
    Literal["error"]
    | Literal["finished"]
    | Literal["pending"]
    | Literal["running"]
    | Literal["cancelled"]
)


class _ForkServerPopen(popen_forkserver.Popen):
    """The fork server sends an exit code one time, and the start of a process polls all
    others too. Without the lock, two threads read the same code, and the second one
    stores a wrong code."""

    def __init__(self, process_obj: BaseProcess) -> None:
        self._poll_lock = threading.Lock()
        super().__init__(process_obj)

    def poll(self, flag: int = os.WNOHANG) -> int | None:
        with self._poll_lock:
            return super().poll(flag)


class _ForkedProcess(ForkServerProcess):
    @staticmethod
    def _Popen(process_obj: BaseProcess) -> _ForkServerPopen:
        return _ForkServerPopen(process_obj)


def _give_up_fork_server() -> None:
    """A server that died or hung once can do it again, and each time every running
    attempt is lost. So this worker spawns its jobs until it restarts, as it does where
    there is no fork server. The jobs only start slower."""
    global _use_fork_server
    if _use_fork_server:
        _use_fork_server = False
        logger.warning("The fork server failed. This worker now spawns its jobs.")


def _find_fork_server() -> psutil.Process | None:
    for child in psutil.Process().children():
        try:
            if "multiprocessing.forkserver" in " ".join(child.cmdline()):
                return child
        except psutil.Error:
            continue
    return None


def _kill_fork_server(server: psutil.Process | None) -> None:
    """For a fork server that does not reply. Its death closes the pipes that the
    worker waits on. Its other jobs end too."""
    if server is None:
        return
    logger.error("The fork server does not reply. Killing it.")
    try:
        server.kill()
    except psutil.NoSuchProcess:
        pass


class _IdleForkServerStopper:
    """Stops the fork server of this worker when it had no job for some minutes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._starts = 0
        self._last_use = 0.0
        self._watching = False

    @contextmanager
    def job_start(self) -> Iterator[None]:
        """The server does not stop during a start. After the start, the job is a child
        of the server until it ends."""
        with self._lock:
            self._starts += 1
        try:
            yield
        finally:
            with self._lock:
                self._starts -= 1
                self._last_use = time.monotonic()
                if not self._watching:
                    self._watching = True
                    threading.Thread(
                        target=self._watch, daemon=True, name="fork-server-idle"
                    ).start()

    def _watch(self) -> None:
        stopped = False
        while not stopped:
            time.sleep(_FORK_SERVER_IDLE_CHECK_SECONDS)
            stopped = self._stop_if_idle()

    def _stop_if_idle(self) -> bool:
        """Whether no fork server is left to watch."""
        # The search reads each process of the machine. It is slow when other threads
        # are busy, so a start must not wait for it.
        last_use = self._last_use
        server = _find_fork_server()
        try:
            has_job = server is not None and bool(server.children())
        except psutil.NoSuchProcess:
            server, has_job = None, False

        with self._lock:
            if has_job or self._starts or self._last_use != last_use:
                self._last_use = time.monotonic()
                return False
            if server is not None:
                if time.monotonic() - last_use < _FORK_SERVER_IDLE_SECONDS:
                    return False
                server.kill()
                # Wait, so that the next start sees a dead server and starts a new one.
                # WNOWAIT leaves the exit status for multiprocessing.
                os.waitid(os.P_PID, server.pid, os.WEXITED | os.WNOWAIT)
                logger.info("Stopped the idle fork server.")
            self._watching = False
            return True


_idle_stopper = _IdleForkServerStopper()


def _has_ended(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def _exit_if_orphaned(worker: BaseProcess, fork_server_pid: int | None) -> None:
    # The worker reads the exit code through the fork server. When either one is
    # gone, nothing can cancel this process or apply its memory limit.
    if worker.is_alive() and fork_server_pid in (None, os.getppid()):
        return
    logger.error("The parent of this worker child process is gone. Exiting.")
    reap_children_before_exit()
    stop_telemetry(flush_timeout=EXIT_FLUSH_SECONDS)
    os._exit(SIGTERM_EXIT_CODE)


def _watch_parent(worker: BaseProcess, fork_server_pid: int | None) -> None:
    while True:
        worker.join(timeout=_PARENT_CHECK_SECONDS)
        _exit_if_orphaned(worker, fork_server_pid)


def _may_start(start_signal: Connection) -> bool:
    """Tell the worker that this process is ready, and wait for its permission."""
    try:
        start_signal.send_bytes(_READY)
        return start_signal.recv_bytes() == _START
    except (OSError, EOFError):
        logger.error("The worker gave up on this process. It does no work.")
        return False


def _initializer(
    func: Callable,
    queue: mp.Queue,
    args: list | tuple,
    fork_server_pid: int | None,
    start_signal: Connection | None,
) -> Any:
    """Initialize the child process with a fresh SQLAlchemy Engine.

    Based on SQLAlchemy's recommendations to handle multiprocessing:
    https://docs.sqlalchemy.org/en/20/core/pooling.html#using-connection-pools-with-multiprocessing-or-os-fork
    """
    logger.info("Initializing spawned worker child process.")

    # adopt orphans (e.g. Chromium helpers) instead of leaking zombies to PID 1,
    # and drain them even when a watchdog cancels this child with SIGTERM
    become_child_subreaper()
    install_sigterm_drain()

    worker = mp.parent_process()
    if worker is not None:
        _exit_if_orphaned(worker, fork_server_pid)
        threading.Thread(
            target=_watch_parent,
            args=(worker, fork_server_pid),
            daemon=True,
            name="parent-watch",
        ).start()

    tenant_id = POSTGRES_DEFAULT_SCHEMA
    for arg in reversed(args):
        if isinstance(arg, str) and arg.startswith(TENANT_ID_PREFIX):
            tenant_id = arg
            break

    # 2. Set the tenant context before running anything
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)

    SqlEngine.reset_engine()

    SqlEngine.set_app_name(POSTGRES_CELERY_WORKER_INDEXING_CHILD_APP_NAME)

    SqlEngine.init_engine(
        pool_size=4, max_overflow=12, pool_recycle=60, pool_pre_ping=True
    )

    # The parent worker reports this container; the child only delivers its counters.
    start_telemetry("indexing", report_process=False)
    start_relay_writer()

    try:
        if start_signal is not None and not _may_start(start_signal):
            return None
        return func(*args)
    except SimpleJobException as e:
        logger.exception("SimpleJob raised a SimpleJobException")
        error_msg = traceback.format_exc()
        queue.put(error_msg)  # Send the exception to the parent process

        sys.exit(e.code)  # use the given exit code
    except Exception:
        logger.exception("SimpleJob raised an exception")
        error_msg = traceback.format_exc()
        queue.put(error_msg)  # Send the exception to the parent process

        sys.exit(255)  # use 255 to indicate a generic exception
    finally:
        stop_relay_writer()
        # Bounded: the child exits after at most this wait, delivered or not.
        stop_telemetry(flush_timeout=EXIT_FLUSH_SECONDS)
        # A forked child does not run the exit callbacks that an import registered, and
        # Sentry sends its last events in one.
        sentry_sdk.flush(timeout=EXIT_FLUSH_SECONDS)
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

        reaped = reap_children_before_exit()
        if reaped:
            logger.info("Spawned worker child reaped %s orphaned processes.", reaped)


def _run_in_process(
    func: Callable,
    queue: mp.Queue,
    args: list | tuple,
    environ: dict[str, str],
    start_signal: Connection | None,
) -> None:
    # A full collection writes to every object that it scans, so it copies the pages
    # that a forked child shares with the fork server.
    gc.freeze()

    # A forked child has the environment that the worker had when the fork server
    # started.
    os.environ.clear()
    os.environ.update(environ)

    fork_server_pid: int | None = None
    if start_signal is not None:
        from onyx.background.indexing.fork_server import (
            FORK_SERVER_PID,
            new_random_seeds,
        )

        fork_server_pid = FORK_SERVER_PID
        new_random_seeds()
    _initializer(func, queue, args, fork_server_pid, start_signal)


def _start_process(
    process_class: type[_ForkedProcess] | type[SpawnProcess],
    func: Callable,
    args: tuple,
    start_signal: Connection | None = None,
) -> tuple[BaseProcess, Queue]:
    # An explicit context, because other code can change the default one.
    queue = mp.get_context("spawn").Queue()
    process = process_class(
        target=_run_in_process,
        args=(func, queue, args, dict(os.environ), start_signal),
        daemon=True,
    )
    process.start()
    return process, queue


def _start_with_fork_server(
    func: Callable, args: tuple, start_signal: Connection
) -> tuple[BaseProcess, Queue]:
    forkserver.set_forkserver_preload([func.__module__, _FORK_SERVER_MODULE])

    # start() has no timeout. It raises when the fork server dies, and a dead server
    # cannot fork this job later.
    deadline = threading.Timer(
        _FORK_SERVER_REPLY_SECONDS, lambda: _kill_fork_server(_find_fork_server())
    )
    deadline.daemon = True
    deadline.start()
    try:
        with _idle_stopper.job_start():
            return _start_process(_ForkedProcess, func, args, start_signal)
    finally:
        deadline.cancel()


class SimpleJob(BaseModel):
    """Drop in replacement for `dask.distributed.Future`"""

    model_config = ConfigDict(strict=True, arbitrary_types_allowed=True)

    id: int
    process: BaseProcess | None = None
    queue: Queue | None = None
    _exception: Optional[str] = PrivateAttr(default=None)

    def wait(self, timeout: float) -> None:
        """Returns when the process ends, or after `timeout` seconds."""
        if self.process is None:
            return
        self.process.join(timeout=timeout)

        # The exit code of a forked job comes from the fork server.
        if (
            isinstance(self.process, ForkServerProcess)
            and self.process.is_alive()
            and self.process.pid is not None
            and _has_ended(self.process.pid)
        ):
            # Find the server before the check. While this job waits, its server is the
            # only one, so a new server of a later job is never killed.
            server = _find_fork_server()
            self.process.join(timeout=_EXIT_REPORT_SECONDS)
            if self.process.is_alive():
                _kill_fork_server(server)
                self.process.join(timeout=_EXIT_REPORT_SECONDS)

        if self.lost_fork_server():
            _give_up_fork_server()

    def cancel(self) -> bool:
        return self.release()

    def release(self) -> bool:
        if self.process is not None and self.process.is_alive():
            self.process.terminate()
            return True
        return False

    def terminate_and_wait(self, sigterm_grace_seconds: float) -> bool:
        """Best-effort hard-kill of the spawned process.

        Sends SIGTERM, waits up to `sigterm_grace_seconds` for the process to exit,
        then escalates to SIGKILL if the process is still alive. Joins after each
        signal so the OS can reap the child. Returns True if the process was alive
        when this was called (i.e. we actually had to do something).
        """
        if self.process is None:
            return False
        if not self.process.is_alive():
            return False

        pid = self.process.pid
        logger.warning(
            "SimpleJob.terminate_and_wait - sending SIGTERM to job: id=%s pid=%s",
            self.id,
            pid,
        )
        self.process.terminate()
        self.wait(timeout=sigterm_grace_seconds)

        if self.process.is_alive():
            logger.warning(
                "SimpleJob.terminate_and_wait - SIGTERM grace exceeded, sending SIGKILL: id=%s pid=%s grace=%ss",
                self.id,
                pid,
                sigterm_grace_seconds,
            )
            self.process.kill()
            self.wait(timeout=sigterm_grace_seconds)
            if self.process.is_alive():
                logger.error(
                    "SimpleJob.terminate_and_wait - no exit status after SIGKILL: id=%s pid=%s",
                    self.id,
                    pid,
                )

        return True

    @property
    def status(self) -> JobStatusType:
        if not self.process:
            return "pending"
        elif self.process.is_alive():
            return "running"
        elif self.process.exitcode is None:
            return "cancelled"
        elif self.process.exitcode != 0:
            return "error"
        else:
            return "finished"

    def done(self) -> bool:
        return (
            self.status == "finished"
            or self.status == "cancelled"
            or self.status == "error"
        )

    def lost_fork_server(self) -> bool:
        """The job ended because its fork server died, not because of an error."""
        return (
            isinstance(self.process, ForkServerProcess)
            and self.process.exitcode == _NO_EXIT_CODE
            and self._exception is None
            and (self.queue is None or self.queue.empty())
        )

    def exception(self) -> str:
        """Needed to match the Dask API, but not implemented since we don't currently
        have a way to get back the exception information from the child process."""

        """Retrieve exception from the multiprocessing queue if available."""
        if self._exception is None and self.queue and not self.queue.empty():
            self._exception = self.queue.get()  # Get exception from queue

        return (
            self._exception or f"Job with ID '{self.id}' did not report an exception."
        )


def _start_forked_job(job_id: int, func: Callable, args: tuple) -> SimpleJob | None:
    """None if the job must start with spawn. The forked process did no work then: it
    starts its work only after a permission, and it did not get one."""
    global _failed_job_starts
    worker_end, job_end = mp.Pipe()
    with worker_end:
        with job_end:
            try:
                process, queue = _start_with_fork_server(func, args, job_end)
            except (OSError, EOFError):
                logger.warning("The fork server did not start a job.", exc_info=True)
                _give_up_fork_server()
                return None

        job = SimpleJob(id=job_id, process=process, queue=queue)
        try:
            if worker_end.poll(_JOB_START_SECONDS):
                worker_end.recv_bytes()
                worker_end.send_bytes(_START)
                return job
        except (OSError, EOFError):
            pass  # The process ended before it was ready.

    logger.warning("A forked process did not start its job: pid=%s", process.pid)
    process.kill()
    job.wait(timeout=_EXIT_REPORT_SECONDS)
    _failed_job_starts += 1
    if _failed_job_starts >= _MAX_FAILED_JOB_STARTS:
        _give_up_fork_server()
    return None


class SimpleJobClient:
    """Drop in replacement for `dask.distributed.Client`"""

    def __init__(self, n_workers: int = 1) -> None:
        self.n_workers = n_workers
        self.job_id_counter = 0
        self.jobs: dict[int, SimpleJob] = {}

    def _cleanup_completed_jobs(self) -> None:
        current_job_ids = list(self.jobs.keys())
        for job_id in current_job_ids:
            job = self.jobs.get(job_id)
            if job and job.done():
                logger.debug("Cleaning up job with id: '%s'", job.id)
                del self.jobs[job.id]

    def submit(
        self,
        func: Callable,
        *args: Any,
        pure: bool = True,  # noqa: ARG002
    ) -> SimpleJob | None:
        """NOTE: `pure` arg is needed so this can be a drop in replacement for Dask"""
        self._cleanup_completed_jobs()
        if len(self.jobs) >= self.n_workers:
            logger.debug(
                "No available workers to run job. Currently running '%s' jobs, with a limit of '%s'.",
                len(self.jobs),
                self.n_workers,
            )
            return None

        job_id = self.job_id_counter
        self.job_id_counter += 1

        job = _start_forked_job(job_id, func, args) if _use_fork_server else None
        if job is None:
            process, queue = _start_process(SpawnProcess, func, args)
            job = SimpleJob(id=job_id, process=process, queue=queue)
        self.jobs[job_id] = job

        return job
