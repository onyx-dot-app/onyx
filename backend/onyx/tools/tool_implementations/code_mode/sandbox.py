"""Run model-written Python in a Monty sandbox; tool calls run on host threads."""

import atexit
import inspect
import math
import os
import re
import signal
import sysconfig
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Iterator, Mapping
from concurrent.futures import Future
from contextlib import ExitStack, contextmanager, nullcontext
from functools import partial
from pathlib import Path
from typing import Literal, NamedTuple, NoReturn

import psutil
from pydantic_monty import (
    ExternalException,
    ExternalFuture,
    ExternalModule,
    ExternalResult,
    ExternalReturnValue,
    ExternalSettledResult,
    FunctionSnapshot,
    FutureSnapshot,
    Monty,
    MontyComplete,
    MontyCrashedError,
    MontyError,
    MontyRuntimeError,
    MontySession,
    MontySyntaxError,
    MontyTypingError,
    NameLookupSnapshot,
    OSPolicy,
    ResourceLimits,
    SyncSnapshot,
)

from onyx.llm.cancellation import CancellationSignal
from onyx.server.metrics import code_mode as metrics
from onyx.tools.tool_implementations.code_mode.models import (
    HOST_CALL_INDEX,
    MAX_CPU_SECONDS,
    ExternalCall,
    ParkedProgram,
    PendingCall,
    ProgramCompleted,
    ProgramState,
    ProgramStopped,
    ProgramSuspended,
    ProgramWaiting,
    SandboxLimits,
    SandboxResult,
    SandboxStatus,
    TypeDiagnostic,
)
from onyx.tools.tool_implementations.code_mode.store import json_value
from onyx.tools.tool_implementations.utils import cut_middle, truncate_output
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import call_later, start_thread_future

logger = setup_logger()

# Seconds a new program waits for a free sandbox worker. A resumed program waits
# until its lifetime ends: its tool calls already ran.
CHECKOUT_TIMEOUT_SECONDS = 15.0
# The pool's own checkout timeout. A waiting program retries in steps of this
# length, so it notices Stop while it waits; the pool has no other wake-up.
CHECKOUT_POLL_SECONDS = 0.25
REQUEST_TIMEOUT_SECONDS = MAX_CPU_SECONDS + 15.0
# Sandbox worker processes per server process. A program that waits on its tools
# keeps its worker only while no other program waits for one, so 8 workers serve
# dozens of concurrent users. The bound keeps worst-case sandbox memory (workers x
# the per-program memory limit) near 1 GB, within the default API server pod
# limit. It is a constant because os.cpu_count() reports the node's CPUs, not the
# pod's limit.
MAX_SANDBOX_PROCESSES = 8
# Bytes of the dumped programs that the server process holds while they wait on
# their tools. A waiting program whose dump does not fit keeps its worker.
MAX_SUSPENDED_BYTES = 256 * 1024 * 1024
# A dump needs about the program's heap plus twice the dump size inside the
# worker, within `SandboxLimits.max_memory_bytes`, which budgets the program's
# allocations and not the worker's own memory. A waiting program whose worker
# grew by more than this share of that limit since checkout keeps its worker
# instead of dumping. With the default 128 MB limit, dumps run out of memory
# from about 34 MB of heap. In the first segment the growth also counts the type
# checker's memory, about 20 MB, so the check is stricter there. Monty type-checks
# and starts a program in one call, so no baseline can leave that memory out.
# Known gap: resident memory counts only the pages a program has written. A
# large allocation that the program never writes, such as `bytes(36_000_000)`,
# grows the worker by about 2 MB, so the check lets its dump run out of memory;
# the worker is then lost and the program fails with DUMP_MEMORY_MESSAGE. Monty
# reports no heap size. The check catches written data, such as tool results.
MAX_DUMP_MEMORY_SHARE = 1 / 4
# Callers (users and tenants) do not trust each other, so each worker serves one
# session and the pool then replaces it, as Monty's security model expects. A
# dumped program resumes on a new worker too.
MAX_CHECKOUTS_PER_WORKER = 1
MAX_RECURSION_DEPTH = 200
# A program suspends at each external call and each await on one, so the bound
# grows with the tool call limit; the base covers store(), load() and sleeps.
MAX_SUSPENSIONS_BASE = 1_000
MAX_SUSPENSIONS_PER_TOOL_CALL = 4
SCRIPT_NAME = "main.py"
CRASH_MESSAGE = (
    "The sandbox stopped unexpectedly. Values stored by earlier programs are kept; "
    "this program's writes are discarded. Earlier tool calls may have completed; "
    "check before you retry."
)
BUSY_MESSAGE = "The code sandbox is busy. Try again, or answer without code."
DUMP_MEMORY_MESSAGE = (
    "The sandbox ran out of memory while pausing this program to wait for its "
    "tool calls. This program's writes are discarded. Earlier tool calls may have "
    "completed; check before you retry. Keep less data in memory, for example by "
    "storing results with store() and keeping only what you need."
)
PROGRAM_MEMORY_HINT = (
    "The program ran out of memory. Keep less data in memory: keep only the "
    "parts of tool results that you need, or, in a chat with a sandbox, save "
    "large results such as pages to files and read them back in parts."
)
# A program that waits for the user's approval when its dump runs out of
# memory. Its worker is lost, so it cannot continue without its waiting calls.
PARK_MEMORY_MESSAGE = (
    "The sandbox ran out of memory while pausing this program for the user's "
    "approval, so the program stopped and its calls that needed approval did "
    "not run. This program's writes are discarded. Make those calls from a "
    "program that keeps less data, or outside a program."
)
# Tool calls of one program that run at the same time, each on its own thread.
# Later calls wait in order for a free slot.
MAX_CONCURRENT_TOOL_CALLS = 16
# Cells whose program has not ended, in the server process
# (cells._RunningCells); each holds a driver thread. Programs give up their
# sandbox worker while they wait on tools, so most of these cells wait on
# tools, not on a worker.
MAX_RUNNING_CELLS = 64
# Threads of tool calls of all programs in the server process: a share of 3 for
# each running cell. Programs that want threads share them equally. A call that
# finds no thread within its program's share waits in its program's queue. A
# call that ignores cancellation keeps its thread until it returns.
MAX_TOOL_CALL_THREADS = MAX_RUNNING_CELLS * 3
# So at its limits a server process runs MAX_RUNNING_CELLS driver threads and
# MAX_TOOL_CALL_THREADS call threads for code mode, plus the threads of tools
# that run their own parallel work, such as a search that runs its queries in
# parallel.
# A call that returns this long after its program ended held its thread while
# ignoring cancellation; it is logged.
LATE_CALL_WARNING_SECONDS = 30.0
# A dumped program resumes on a new worker and loads its whole heap, so once one
# of its calls ends it waits this long for more of them, unless all end first.
# It is short against a tool call, so a program that awaits only some of its
# calls is barely delayed.
RESUME_BATCH_SECONDS = 0.1

YIELD_CONTROL_FUNCTION = "yield_control"
YIELD_CONTROL_STUB = '''def yield_control() -> None:
    """Return the output printed so far to the model now; the program keeps running."""
    ...'''
IMAGE_FUNCTION = "image"
IMAGE_STUB = '''async def image(ref: str) -> str:
    """Show an image to you after this result, and return its chat file ID.
    `ref` is the ID of a file of this chat, such as the `fileId` of an MCP
    tool's image or the `file_id` of a generated image, or the path of an
    image file in your VM."""
    ...'''
# A host function of one program. A plain one such as store() returns its value
# at once on the driver thread, and an async one returns it there when awaited.
# A blocking one, such as image(), which reads files, runs on a call thread as
# a tool call does, and returns its value when awaited. Its signature binds
# the program's arguments; TypeError and ValueError are raised inside the
# program.
HostFunction = Callable[..., object]

# Standard library modules that every program has imported, as it has `tools`;
# explicit imports of them also work. `os`, `sys` and `pathlib`
# import, but their file system, environment and process functions are denied.
IMPORTABLE_MODULES: tuple[str, ...] = (
    "asyncio",
    "base64",
    "collections",
    "csv",
    "dataclasses",
    "datetime",
    "decimal",
    "functools",
    "hashlib",
    "itertools",
    "json",
    "math",
    "os",
    "pathlib",
    "random",
    "re",
    "sys",
    "time",
    "typing",
)

# The module that holds the tool functions of a program: programs call
# `await tools.f(...)`. Bare names stay free for the program's own functions and
# do not read as tools that the model can call directly. Its stub is the
# `class tools` of the program's stubs, so the type checker checks each call.
# Models often import it anyway; `import tools` and `from tools import f` work.
TOOLS_NAMESPACE = "tools"
# Fed without a type check before each new program in the same session, so the
# modules are globals while the program's line numbers stay its own.
_PRELUDE = f"import {', '.join((*IMPORTABLE_MODULES, TOOLS_NAMESPACE))}"
# The same names for the type checker; each program's stubs include them.
PRELUDE_STUBS = "\n".join(f"import {name} as {name}" for name in IMPORTABLE_MODULES)
_SYNC_SLEEP = "system.sleep"
# Global names the sandbox gives every program; the result types that the stubs
# declare must not shadow them.
SANDBOX_NAMES: frozenset[str] = frozenset(
    {*IMPORTABLE_MODULES, TOOLS_NAMESPACE, YIELD_CONTROL_FUNCTION, IMAGE_FUNCTION}
)
_IMPORT_STUBS = "import_stubs"
_IMPORT_CALLS: frozenset[str] = frozenset({"import", _IMPORT_STUBS})
_ASYNC_SLEEP = "system.async_sleep"
_COMPUTE_LIMIT_MESSAGE = re.compile(r"feed time limit exceeded: \S+ > \S+")

# Type errors on calls to tool functions are reliable: the stubs are exact. Other
# diagnostics are often false positives for valid Python (a name rebound to a value
# of another type), so they do not stop the program.
_FATAL_CALL_DIAGNOSTICS = frozenset(
    {
        "missing-argument",
        "unknown-argument",
        "invalid-argument-type",
        "too-many-positional-arguments",
        "parameter-already-assigned",
    }
)
# Follows the name of a refused file, process or network function.
_NO_OS_ACCESS = (
    "is not available: a program has no files, processes or network. Pass "
    "text to a tool function as an argument, for example as the content of a "
    "file to publish. To work with files, call the tool function that runs "
    "commands."
)
# The checker in Monty names a missing module `import-not-found`, not ty's
# `unresolved-import`.
_MISSING_MODULE_DIAGNOSTICS = frozenset({"import-not-found", "unresolved-import"})
_IMPORT_DIAGNOSTICS = _MISSING_MODULE_DIAGNOSTICS | {"missing-module-member"}
_IMPORT_HINT = (
    f"A program can import only {', '.join(IMPORTABLE_MODULES)} and "
    f"{TOOLS_NAMESPACE}. To run other Python or work with files, call "
    "the tool that runs commands."
)
_DIAGNOSTIC = re.compile(r"^\S+:\d+:\d+: error\[(?P<code>[\w-]+)\] (?P<message>.*)$")
_FUNCTION_IN_MESSAGE = re.compile(r"function `(?P<name>[\w.]+)`")


class AwaitsInput:
    """What an ExternalCallHandler returns for a call that waits for the
    user's input: the call keeps the program waiting without a thread."""


AWAITS_INPUT = AwaitsInput()
# Runs on a worker thread. The return value goes to the program, except
# AWAITS_INPUT; an Exception is raised inside the program.
ExternalCallHandler = Callable[[ExternalCall], object]
_Waited = Literal["ended", "yield", "park"]


class StdoutCollector:
    """Collects printed text within a budget; the first `live_chars` are shown live.

    It keeps the first and the last half of `max_chars` characters and counts the
    ones in between, so a cut text always says how much it omitted.
    """

    def __init__(self, max_chars: int, live_chars: int) -> None:
        self._head_limit = max_chars // 2
        self._tail_limit = max_chars - self._head_limit
        self._live_limit = live_chars
        self._head: list[str] = []
        self._head_chars = 0
        self._tail: deque[str] = deque()
        self._tail_chars = 0
        self._dropped = 0
        self._live_chars = 0
        self._live_stopped = False

    def write(self, text: str) -> str:
        """Collect `text`; returns the part to show live."""
        live = self._live(text)
        head = text[: max(0, self._head_limit - self._head_chars)]
        if head:
            self._head.append(head)
            self._head_chars += len(head)
        rest = text[len(head) :]
        if rest:
            self._tail.append(rest)
            self._tail_chars += len(rest)
            self._trim_tail()
        return live

    def _trim_tail(self) -> None:
        excess = self._tail_chars - self._tail_limit
        while excess > 0:
            first = self._tail[0]
            if len(first) <= excess:
                self._tail.popleft()
                cut = len(first)
            else:
                self._tail[0] = first[excess:]
                cut = excess
            self._tail_chars -= cut
            self._dropped += cut
            excess -= cut

    def _live(self, text: str) -> str:
        if self._live_stopped:
            return ""
        remaining = self._live_limit - self._live_chars
        if len(text) > remaining:
            text = text[:remaining] + "\n... [further output is not shown live]\n"
            self._live_stopped = True
        self._live_chars += len(text)
        return text

    @property
    def dropped(self) -> int:
        """Characters the collector dropped from the middle."""
        return self._dropped

    @property
    def text(self) -> str:
        return self.cut(self._head_limit + self._tail_limit)

    def cut(self, max_chars: int) -> str:
        """The collected text within `max_chars`, cut in the middle; the marker
        counts every character omitted, also those the collector dropped."""
        return cut_middle(
            "".join(self._head),
            "".join(self._tail),
            max_chars,
            omitted=self._dropped,
            label="code mode output",
        )


def parse_type_diagnostics(text: str) -> list[TypeDiagnostic]:
    """Parse ty's concise diagnostic lines."""
    diagnostics: list[TypeDiagnostic] = []
    for line in text.splitlines():
        match = _DIAGNOSTIC.match(line.strip())
        if match:
            diagnostics.append(
                TypeDiagnostic(
                    code=match.group("code"),
                    message=match.group("message"),
                    line=line.strip(),
                )
            )
    return diagnostics


def is_fatal_diagnostic(
    diagnostic: TypeDiagnostic, function_names: Collection[str]
) -> bool:
    """`function_names` are the names that the type checker gives the checked
    functions, such as `tools.search` and `store`."""
    if diagnostic.code == "invalid-syntax" or diagnostic.code in _IMPORT_DIAGNOSTICS:
        return True
    if diagnostic.code not in _FATAL_CALL_DIAGNOSTICS:
        return False
    match = _FUNCTION_IN_MESSAGE.search(diagnostic.message)
    return match is not None and match.group("name") in function_names


_pool_lock = threading.Lock()
_pool: Monty | None = None


def sandbox_pool() -> Monty:
    """Process-wide pool of sandbox worker processes, started on first use."""
    global _pool
    with _pool_lock:
        if _pool is None:
            # Where pydantic-monty-runtime installs it: /usr/local/bin in the
            # Docker image, .venv/bin locally. MONTY_BIN and PATH never choose it.
            binary = Path(sysconfig.get_path("scripts")) / "monty"
            if not binary.is_file():
                raise FileNotFoundError(
                    f"The code mode sandbox binary {binary} is missing; install "
                    "pydantic-monty-runtime in this environment."
                )
            pool = Monty(
                binary_path=binary,
                min_processes=1,
                max_processes=MAX_SANDBOX_PROCESSES,
                checkout_timeout=CHECKOUT_POLL_SECONDS,
                request_timeout=REQUEST_TIMEOUT_SECONDS,
                max_checkouts_per_worker=MAX_CHECKOUTS_PER_WORKER,
            )
            pool.__enter__()
            atexit.register(pool.__exit__, None, None, None)
            _pool = pool
            metrics.set_code_mode_limits(
                sandbox_workers=MAX_SANDBOX_PROCESSES,
                suspended_bytes=MAX_SUSPENDED_BYTES,
                tool_call_threads=MAX_TOOL_CALL_THREADS,
                running_cells=MAX_RUNNING_CELLS,
            )
        return _pool


def _resource_limits(limits: SandboxLimits) -> ResourceLimits:
    return {
        "max_memory": limits.max_memory_bytes,
        "max_feed_duration_secs": limits.max_cpu_seconds,
        "max_recursion_depth": MAX_RECURSION_DEPTH,
        "max_suspensions": MAX_SUSPENSIONS_BASE
        + MAX_SUSPENSIONS_PER_TOOL_CALL * limits.max_tool_calls,
    }


_OS_POLICY: OSPolicy = {
    "datetime": "system",
    "timezone": "utc",
    "process_time": "zero",
    "random_start": "system",
    # The run's lifetime bounds sleeps; Monty's per-sleep cap would shorten them silently.
    "sleep_system_max": math.inf,
}


class _Aborted(Exception):
    def __init__(self, status: SandboxStatus, message: str) -> None:
        super().__init__(message)
        self.status: SandboxStatus = status


def _function_reference(name: str) -> Callable[..., NoReturn]:
    """A host function value for a tool name the program reads without calling."""

    def reference(*_args: object, **_kwargs: object) -> NoReturn:
        raise RuntimeError("Tool functions run through sandbox snapshots")

    reference.__name__ = name
    reference.__qualname__ = name
    return reference


def _sandbox_exception(error: BaseException) -> Exception:
    # Monty maps builtin exception types; other classes lose their name.
    if type(error).__module__ == "builtins" and isinstance(error, Exception):
        return error
    return RuntimeError(str(error))


def _sleep_seconds(call: FunctionSnapshot) -> float:
    requested = call.args[0] if call.args else call.kwargs.get("seconds", 0)
    seconds = float(requested) if isinstance(requested, (int, float)) else 0.0
    return seconds if seconds > 0 else 0.0


def _is_compute_limit(error: MontyRuntimeError) -> bool:
    """Whether Monty stopped the program at its compute limit.

    Matches Monty's TimeoutError, whose message gives the measured and allowed
    durations, not other errors that mention a time limit.
    """
    return (
        isinstance(error.exception(), TimeoutError)
        and _COMPUTE_LIMIT_MESSAGE.fullmatch(error.display("msg")) is not None
    )


class _ToolCallThreads:
    """The process-wide budget of tool call threads (MAX_TOOL_CALL_THREADS).

    Programs are keyed by their wake-up callable. While several programs hold or
    wait for threads, each takes at most an equal share of the budget, so one
    program's calls cannot hold every thread while another program waits.
    """

    def __init__(self, limit: int) -> None:
        self._lock = threading.Lock()
        self._limit = limit
        self._in_use = 0
        self._held: dict[Callable[[], None], int] = {}
        self._waiting: set[Callable[[], None]] = set()
        # Programs that ended while their calls still held threads: calls that
        # ignore cancellation, such as hung tools.
        self._ended: set[Callable[[], None]] = set()
        self._held_after_end = 0

    def acquire(self, wake: Callable[[], None]) -> bool:
        """Take a thread for the program of `wake`; when none is free within its
        share, call `wake` once one is released."""
        with self._lock:
            programs = len(self._held.keys() | self._waiting | {wake})
            share = max(1, self._limit // programs)
            held = self._held.get(wake, 0)
            if self._in_use < self._limit and held < share:
                self._in_use += 1
                metrics.TOOL_CALL_THREADS_IN_USE.set(self._in_use)
                self._held[wake] = held + 1
                self._waiting.discard(wake)
                return True
            self._waiting.add(wake)
            return False

    def release(self, wake: Callable[[], None]) -> None:
        with self._lock:
            self._in_use -= 1
            metrics.TOOL_CALL_THREADS_IN_USE.set(self._in_use)
            held = self._held.pop(wake) - 1
            if held:
                self._held[wake] = held
            if wake in self._ended:
                self._held_after_end -= 1
                metrics.TOOL_CALL_THREADS_HELD_AFTER_END.set(self._held_after_end)
                if not held:
                    self._ended.discard(wake)
            # Waiting programs keep their place in the share until they take a
            # thread or end (`end_program`).
            waiting = tuple(self._waiting)
        for program_wake in waiting:
            program_wake()

    def end_program(self, wake: Callable[[], None]) -> int:
        """The program of `wake` ended; returns the threads its calls still hold."""
        with self._lock:
            self._waiting.discard(wake)
            held = self._held.get(wake, 0)
            if held:
                self._ended.add(wake)
                self._held_after_end += held
                metrics.TOOL_CALL_THREADS_HELD_AFTER_END.set(self._held_after_end)
            return held


_tool_call_threads = _ToolCallThreads(MAX_TOOL_CALL_THREADS)


# A program's wake-up; it names the program as a holder and as a waiter.
_Wake = Callable[[], None]


class _WorkerDemand:
    """The sandbox workers this process has checked out, the programs that wait
    for one, and holders: programs that keep their worker while they wait on
    their tool calls.

    Each waiting program claims one holder, which gives up its worker; the other
    holders keep theirs. Before a claimed holder returns its worker, the claim
    becomes a credit of the waiter that made it, so the credit exists whenever
    that worker is free. A waiter with a claim or a credit claims no other
    holder. At the waiter's next checkout timeout the credit stands in for the
    claim, since the pool can still be replacing the worker, and is used up: if
    another program took the worker, the waiter claims again at the timeout
    after that. When a waiter stops waiting, its claim passes to the oldest
    waiter with neither a claim nor a credit. Without one, the claim is
    withdrawn from a holder that has not given up yet; a holder that has gives
    the credit to such a waiter when it returns its worker.
    """

    def __init__(self, workers: int) -> None:
        self._lock = threading.Lock()
        self._workers = workers
        self._busy = 0
        # Waiting programs, oldest first, and whether each has a credit.
        self._waiters: dict[_Wake, bool] = {}
        # Holders that keep their worker, oldest first.
        self._holders: dict[_Wake, None] = {}
        # Claimed holders, also those that gave up and still have the worker,
        # and the waiter each one frees a worker for; None when that waiter
        # stopped waiting and no other waiter needed the claim.
        self._claims: dict[_Wake, _Wake | None] = {}

    @property
    def all_busy(self) -> bool:
        with self._lock:
            return self._busy >= self._workers

    def _unserved(self) -> _Wake | None:
        """The oldest waiter with neither a claim nor a credit; the caller holds
        the lock."""
        served = set(self._claims.values())
        return next(
            (
                w
                for w, credit in self._waiters.items()
                if not credit and w not in served
            ),
            None,
        )

    def _pair(self) -> list[_Wake]:
        """Claim an unclaimed holder for each waiter with neither a claim nor a
        credit, oldest first; returns the holders to wake. The caller holds the
        lock and wakes them after it releases the lock."""
        served = set(self._claims.values())
        unclaimed = [h for h in self._holders if h not in self._claims]
        woken: list[_Wake] = []
        for waiter, credit in self._waiters.items():
            if len(woken) == len(unclaimed):
                break
            if credit or waiter in served:
                continue
            holder = unclaimed[len(woken)]
            self._claims[holder] = waiter
            woken.append(holder)
        return woken

    def _paired(self) -> None:
        with self._lock:
            woken = self._pair()
        for holder in woken:
            holder()

    @contextmanager
    def worker(
        self, session: MontySession, wake: _Wake, tenant_id: str
    ) -> Iterator[MontySession]:
        """Check out the session's worker; raises TimeoutError when none is free.

        A claim on the program becomes its waiter's credit before the worker is
        back in the pool; the time it held the worker counts for its tenant.
        """
        with session:
            with self._lock:
                self._busy += 1
            checked_out = time.monotonic()
            try:
                yield session
            finally:
                with self._lock:
                    self._busy -= 1
                    if wake in self._claims:
                        waiter = self._claims.pop(wake)
                        if waiter is None:
                            waiter = self._unserved()
                        if waiter is not None:
                            self._waiters[waiter] = True
                metrics.SANDBOX_WORKER_SECONDS.labels(tenant_id=tenant_id).inc(
                    time.monotonic() - checked_out
                )

    @contextmanager
    def waiting(self, wake: _Wake) -> Iterator[None]:
        with self._lock:
            self._waiters[wake] = False
        self._paired()
        try:
            yield
        finally:
            with self._lock:
                del self._waiters[wake]
                claimed = next((h for h, w in self._claims.items() if w == wake), None)
                if claimed is not None:
                    heir = self._unserved()
                    if heir is not None:
                        self._claims[claimed] = heir
                    elif claimed in self._holders:
                        del self._claims[claimed]
                    else:
                        self._claims[claimed] = None

    def claim(self, wake: _Wake) -> None:
        """At a checkout timeout of the waiter `wake`: use up its credit, or
        claim a holder for it when it has neither a credit nor a claim."""
        with self._lock:
            if self._waiters.get(wake):
                self._waiters[wake] = False
                return
        self._paired()

    def gives_up(self, wake: _Wake) -> bool:
        """Whether the holder of `wake` is claimed. A claimed holder stops
        holding; its claim counts until it returns or keeps its worker."""
        with self._lock:
            if wake not in self._claims:
                return False
            self._holders.pop(wake, None)
            return True

    def kept(self, wake: _Wake) -> None:
        """The program that gave up its worker keeps it: its dump does not fit.
        Its waiter claims another holder."""
        with self._lock:
            self._claims.pop(wake, None)
        self._paired()

    @contextmanager
    def holding(self, wake: _Wake) -> Iterator[None]:
        with self._lock:
            self._holders[wake] = None
        self._paired()
        try:
            yield
        finally:
            with self._lock:
                # A holder that did not give up drops a claim it had not seen;
                # its waiter claims another holder.
                dropped = wake in self._holders
                if dropped:
                    del self._holders[wake]
                    self._claims.pop(wake, None)
            if dropped:
                self._paired()


class _SuspendedBytes:
    """The budget of dumped programs held in the server process
    (MAX_SUSPENDED_BYTES): suspended ones and parked ones."""

    def __init__(self, limit: int) -> None:
        self._lock = threading.RLock()
        self._free = limit

    @property
    def free(self) -> int:
        with self._lock:
            return self._free

    def reserve(self, size: int) -> bool:
        with self._lock:
            if size > self._free:
                return False
            self._free -= size
            metrics.SUSPENDED_BYTES.inc(size)
            return True

    def release(self, size: int) -> None:
        with self._lock:
            self._free += size
            metrics.SUSPENDED_BYTES.dec(size)


_worker_demand = _WorkerDemand(MAX_SANDBOX_PROCESSES)
suspended_bytes = _SuspendedBytes(MAX_SUSPENDED_BYTES)


def _bind_error(
    name: str, signature: inspect.Signature, call: FunctionSnapshot
) -> ExternalException | None:
    """The TypeError that the program gets for arguments that do not bind."""
    try:
        signature.bind(*call.args, **call.kwargs)
    except TypeError as error:
        return ExternalException(exception=TypeError(f"{name}(): {error}"))
    return None


def _call_host(
    name: str,
    function: HostFunction,
    signature: inspect.Signature,
    call: FunctionSnapshot,
) -> ExternalReturnValue | ExternalException:
    refused = _bind_error(name, signature, call)
    if refused is not None:
        return refused
    try:
        return ExternalReturnValue(return_value=function(*call.args, **call.kwargs))
    except (TypeError, ValueError) as error:
        return ExternalException(exception=error)


class _Run:
    """State of one execution: pending tool calls, limits and output."""

    def __init__(
        self,
        *,
        limits: SandboxLimits,
        function_names: Collection[str],
        plain_functions: Mapping[str, HostFunction],
        async_functions: Mapping[str, HostFunction],
        blocking_functions: Mapping[str, HostFunction],
        handler: ExternalCallHandler,
        cancellation: CancellationSignal,
        on_print: Callable[[str], None],
        on_yield: Callable[[], None],
        on_call_started: Callable[[Future[object]], None] | None = None,
        on_call_queued: Callable[[ExternalCall], None] | None = None,
        elapsed_seconds: float = 0.0,
        global_values: Mapping[str, object] | None = None,
    ) -> None:
        self.limits = limits
        self.on_call_started = on_call_started
        self.on_call_queued = on_call_queued
        self.function_names = frozenset(function_names)
        self.tenant_id = metrics.current_tenant_id()

        def yield_control() -> None:
            on_yield()

        functions: dict[str, HostFunction] = {
            **plain_functions,
            YIELD_CONTROL_FUNCTION: yield_control,
        }
        self.plain_functions = {
            name: (function, inspect.signature(function))
            for name, function in functions.items()
        }
        self.async_functions = {
            name: (function, inspect.signature(function))
            for name, function in async_functions.items()
        }
        self.blocking_functions = {
            name: (function, inspect.signature(function))
            for name, function in blocking_functions.items()
        }
        # Results of async host function calls, until the program awaits them.
        self.host_results: dict[int, ExternalSettledResult] = {}
        self.host_names = (
            frozenset(functions)
            | frozenset(async_functions)
            | frozenset(blocking_functions)
        )
        # Globals that hold data, such as `ALL_TOOLS`.
        self.global_values = dict(global_values or {})
        # Every function a program can call, as the type checker names it; it
        # stops calls to these with wrong arguments.
        self.checked_names = self.host_names | frozenset(
            f"{TOOLS_NAMESPACE}.{name}" for name in self.function_names
        )
        self.handler = handler
        self.cancellation = cancellation

        def print_callback(_stream: str, text: str) -> None:
            on_print(text)

        self.print_callback = print_callback
        # The clock starts when the first worker is checked out, so time spent
        # queueing for a worker does not count. A resumed program counts the
        # time it ran before it parked.
        self.started: float | None = None
        self.elapsed_before = elapsed_seconds
        self.deadline = math.inf
        # When the program ended; its calls that still run hold their threads.
        self.ended: float | None = None
        # Unfinished tool calls by sandbox call id, in call order.
        self.calls: dict[int, PendingCall] = {}
        self.sleeps: dict[int, float] = {}
        self.wake = threading.Event()
        self.tool_calls = 0
        # Bytes of the program's last dump; a dump this large that cannot fit is
        # not attempted.
        self.last_dump_bytes = 0
        self.type_check_notes: str | None = None

    def start_clock(self) -> None:
        if self.started is None:
            self.started = time.monotonic() - self.elapsed_before
            self.deadline = self.started + self.limits.lifetime_seconds

    def abort_reason(self) -> "_Aborted | None":
        if self.cancellation.cancelled:
            return _Aborted("cancelled", "The execution was cancelled.")
        if time.monotonic() >= self.deadline:
            return _Aborted(
                "timed_out",
                f"TimeoutError: the program did not finish within "
                f"{self.limits.lifetime_seconds:g} seconds (wall clock, including "
                "tool calls).",
            )
        return None

    def check(self) -> None:
        aborted = self.abort_reason()
        if aborted is not None:
            raise aborted

    def drive(
        self, state: SyncSnapshot
    ) -> MontyComplete | FutureSnapshot | FunctionSnapshot:
        """Run until the program completes or waits.

        It waits at a FutureSnapshot whose calls and sleeps are all unfinished, or
        at a FunctionSnapshot of a synchronous sleep that has not ended.
        """
        while not isinstance(state, MontyComplete):
            self.check()
            if isinstance(state, NameLookupSnapshot):
                name = state.variable_name
                if name in self.host_names:
                    state = state.resume(value=_function_reference(name))
                elif name in self.global_values:
                    state = state.resume(value=self.global_values[name])
                else:
                    state = state.resume()
            elif isinstance(state, FunctionSnapshot):
                if state.is_os_function and state.function_name in _IMPORT_CALLS:
                    state = state.resume_auto()
                elif state.is_os_function and state.function_name == _SYNC_SLEEP:
                    self.sleeps.setdefault(
                        state.call_id, time.monotonic() + _sleep_seconds(state)
                    )
                    if not self._finished(state.call_id):
                        return state
                    del self.sleeps[state.call_id]
                    state = state.resume(ExternalReturnValue(return_value=None))
                else:
                    state = state.resume(self._answer_call(state))
            elif isinstance(state, FutureSnapshot):
                settled = self.settled(state.pending_call_ids)
                if not settled:
                    return state
                state = state.resume(settled)
        return state

    def _answer_call(self, call: FunctionSnapshot) -> ExternalResult:
        name = call.function_name
        if call.is_os_function:
            if name == _ASYNC_SLEEP:
                self.sleeps[call.call_id] = time.monotonic() + _sleep_seconds(call)
                return ExternalFuture(future=...)
            return ExternalException(
                exception=PermissionError(f"{name} {_NO_OS_ACCESS}")
            )
        if name in self.plain_functions:
            return _call_host(name, *self.plain_functions[name], call)
        if name in self.async_functions:
            self.host_results[call.call_id] = _call_host(
                name, *self.async_functions[name], call
            )
            return ExternalFuture(future=...)
        if name in self.blocking_functions:
            function, signature = self.blocking_functions[name]
            refused = _bind_error(name, signature, call)
            if refused is not None:
                self.host_results[call.call_id] = refused
                return ExternalFuture(future=...)
            self.calls[call.call_id] = PendingCall(
                external=ExternalCall(
                    index=HOST_CALL_INDEX, function_name=name, kwargs=dict(call.kwargs)
                ),
                host=partial(function, *call.args, **call.kwargs),
            )
            self.start_queued()
            return ExternalFuture(future=...)
        prefix, _, name = name.rpartition(".")
        if prefix != TOOLS_NAMESPACE or name not in self.function_names:
            hint = (
                f"; call the tool function as {TOOLS_NAMESPACE}.{name}(...)"
                if not prefix and name in self.function_names
                else ""
            )
            return ExternalException(
                exception=NameError(f"name '{name}' is not defined{hint}")
            )
        if call.args:
            return ExternalException(
                exception=TypeError(
                    f"{TOOLS_NAMESPACE}.{name}() takes keyword arguments only, for "
                    f"example {TOOLS_NAMESPACE}.{name}(argument=value)"
                )
            )
        if self.tool_calls >= self.limits.max_tool_calls:
            return ExternalException(
                exception=RuntimeError(
                    f"Tool call limit reached: at most {self.limits.max_tool_calls} "
                    "tool calls per execution."
                )
            )
        pending = PendingCall(
            external=ExternalCall(
                index=self.tool_calls, function_name=name, kwargs=dict(call.kwargs)
            )
        )
        self.calls[call.call_id] = pending
        self.tool_calls += 1
        if self.on_call_queued is not None:
            self.on_call_queued(pending.external)
        self.start_queued()
        return ExternalFuture(future=...)

    def start_queued(self) -> None:
        """Start queued calls, in call order, while fewer than
        MAX_CONCURRENT_TOOL_CALLS run and the process has a free call thread."""
        running = sum(
            1
            for pending in self.calls.values()
            if pending.future is not None and not pending.future.done()
        )
        for pending in self.calls.values():
            if pending.future is not None:
                continue
            if running >= MAX_CONCURRENT_TOOL_CALLS or not _tool_call_threads.acquire(
                self.wake.set
            ):
                return
            try:
                pending.future = start_thread_future(
                    partial(self._call_thread, pending),
                    name=f"code-mode-{pending.external.function_name}",
                )
            except BaseException:
                _tool_call_threads.release(self.wake.set)
                raise
            pending.future.add_done_callback(lambda _future: self.wake.set())
            if self.on_call_started is not None:
                self.on_call_started(pending.future)
            running += 1

    def _call_thread(self, pending: PendingCall) -> object:
        external = pending.external
        try:
            if pending.host is not None:
                return pending.host()
            result = self.handler(external)
            # Before the future completes, so the driver sees it with the end.
            pending.awaits_input = result is AWAITS_INPUT
            return result
        finally:
            _tool_call_threads.release(self.wake.set)
            ended = self.ended
            if (
                ended is not None
                and (late := time.monotonic() - ended) >= LATE_CALL_WARNING_SECONDS
            ):
                logger.warning(
                    "Code mode tool call %s returned %.0f s after its program ended",
                    external.function_name,
                    late,
                )

    def running_call_names(self) -> list[str]:
        return [
            pending.external.function_name
            for pending in self.calls.values()
            if pending.future is not None and not pending.future.done()
        ]

    def _finished(self, call_id: int) -> bool:
        """Whether a call or sleep has ended; an unknown id counts as ended."""
        if call_id in self.sleeps:
            return self.sleeps[call_id] <= time.monotonic()
        if call_id in self.host_results:
            return True
        pending = self.calls.get(call_id)
        return pending is None or (
            pending.future is not None
            and pending.future.done()
            and not pending.awaits_input
        )

    def parkable(self, pending: list[int]) -> bool:
        """Whether the program waits only for calls that wait for input: each
        unfinished call or sleep that it awaits is one, and no other call or
        sleep of it still runs."""
        now = time.monotonic()
        return (
            bool(pending)
            and all(
                call_id in self.calls and self.calls[call_id].awaits_input
                for call_id in pending
            )
            and all(
                call.future is not None and call.future.done()
                for call in self.calls.values()
            )
            and all(end <= now for end in self.sleeps.values())
        )

    def requeue_waiting(self) -> None:
        """Queue the calls that wait for input to run again through the handler,
        which now answers them."""
        for pending in self.calls.values():
            if pending.awaits_input:
                pending.future = None
                pending.awaits_input = False
                if self.on_call_queued is not None:
                    self.on_call_queued(pending.external)
        self.start_queued()

    def parked(self, snapshot: bytes) -> ParkedProgram | None:
        """The parked form of a parkable program; None when it holds a result
        that it has not received, such as of a call that it never awaited."""
        waiting = {
            call_id: pending.external
            for call_id, pending in self.calls.items()
            if pending.awaits_input
        }
        if self.host_results or self.sleeps or len(waiting) < len(self.calls):
            return None
        return ParkedProgram(
            state=ProgramState(
                waiting=waiting,
                tool_calls=self.tool_calls,
                elapsed_seconds=self.elapsed,
                type_check_notes=self.type_check_notes,
            ),
            snapshot=snapshot,
        )

    def wait_for_any(
        self,
        call_ids: list[int],
        *,
        yield_worker: bool = False,
        batch_seconds: float = 0.0,
        park: bool = False,
    ) -> _Waited:
        """Wait until one of the calls or sleeps ends.

        With `yield_worker`, the program keeps its worker while it waits and
        stops waiting as soon as another program waits for a worker. With
        `batch_seconds`, it then waits that long for the others, unless all of
        them end first. With `park`, it stops waiting once it is `parkable`.
        """
        batch_end = math.inf
        with _worker_demand.holding(self.wake.set) if yield_worker else nullcontext():
            while True:
                # Cleared before the checks, so a wake-up during them is not lost.
                self.wake.clear()
                self.check()
                self.start_queued()
                pending = [i for i in call_ids if not self._finished(i)]
                now = time.monotonic()
                if len(pending) < len(call_ids):
                    batch_end = min(batch_end, now + batch_seconds)
                    if not pending or now >= batch_end:
                        return "ended"
                elif park and self.parkable(pending):
                    return "park"
                if yield_worker and _worker_demand.gives_up(self.wake.set):
                    return "yield"
                wakeup = min(
                    (self.sleeps[i] for i in pending if i in self.sleeps),
                    default=math.inf,
                )
                timeout = min(wakeup, batch_end, self.deadline) - now
                self.wake.wait(None if math.isinf(timeout) else max(0.0, timeout))

    def settled(self, call_ids: list[int]) -> dict[int, ExternalSettledResult]:
        """Results of the calls and sleeps that ended; takes them out of the run."""
        unknown: dict[int, ExternalSettledResult] = {
            call_id: ExternalException(
                exception=RuntimeError("Unknown pending call in the sandbox")
            )
            for call_id in call_ids
            if call_id not in self.calls
            and call_id not in self.sleeps
            and call_id not in self.host_results
        }
        if unknown:
            return unknown
        results: dict[int, ExternalSettledResult] = {}
        for call_id in call_ids:
            if not self._finished(call_id):
                continue
            if call_id in self.sleeps:
                del self.sleeps[call_id]
                results[call_id] = ExternalReturnValue(return_value=None)
                continue
            if call_id in self.host_results:
                results[call_id] = self.host_results.pop(call_id)
                continue
            future = self.calls.pop(call_id).future
            if future is None:
                continue
            error = future.exception()
            if error is None:
                results[call_id] = ExternalReturnValue(return_value=future.result())
            elif isinstance(error, Exception):
                results[call_id] = ExternalException(
                    exception=_sandbox_exception(error)
                )
            else:
                raise error
        return results

    def unawaited_calls(self) -> tuple[ExternalCall, ...]:
        """Tool calls the program started and never awaited that have not finished."""
        return tuple(
            pending.external
            for pending in self.calls.values()
            if pending.host is None
            and pending.future is not None
            and (not pending.future.done() or pending.awaits_input)
        )

    def unstarted_calls(self) -> tuple[ExternalCall, ...]:
        """Tool calls the program never awaited that are still queued."""
        return tuple(
            pending.external
            for pending in self.calls.values()
            if pending.host is None and pending.future is None
        )

    @property
    def elapsed(self) -> float:
        return 0.0 if self.started is None else time.monotonic() - self.started


def _kill_worker(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


@contextmanager
def _watched(run: _Run, pid: int | None) -> Iterator[None]:
    """Kill the worker if the run is cancelled, or reaches its deadline, while the
    program computes on it.

    The driver checks the run only between snapshots, so a busy loop would
    otherwise ignore Stop and the wall clock until the compute limit. A timer runs
    only when the deadline can fall within the segment's compute limit. The pool
    replaces a killed worker.
    """
    lock = threading.Lock()
    computing = pid

    def kill() -> None:
        nonlocal computing
        with lock:
            if computing is not None:
                _kill_worker(computing)
                metrics.count_worker_lost("killed")
                computing = None

    remaining = run.deadline - time.monotonic()
    cancel_timer = (
        call_later(max(0.0, remaining), kill)
        if remaining < run.limits.max_cpu_seconds
        else None
    )
    try:
        with run.cancellation.on_cancel(kill):
            yield
    finally:
        if cancel_timer is not None:
            cancel_timer()
        # Under the lock, so the worker is never killed after it is returned.
        with lock:
            computing = None


def _start(
    session: MontySession, code: str, run: _Run
) -> SyncSnapshot | ProgramStopped:
    """Type-check and start the program.

    Invalid syntax and type errors in calls stop it; other diagnostics become
    notes.
    """
    with metrics.PROGRAM_START_DURATION.time():
        try:
            state = session.feed_start(code, print_callback=run.print_callback)
            # A program that imports a module is type-checked when the checker
            # asks for the module's stubs, before the program runs.
            while (
                isinstance(state, FunctionSnapshot)
                and state.is_os_function
                and state.function_name == _IMPORT_STUBS
            ):
                state = state.resume_auto()
            return state
        except MontyTypingError as error:
            diagnostics = parse_type_diagnostics(error.display())
            text = "\n".join(d.line for d in diagnostics) or error.display()
            if any(is_fatal_diagnostic(d, run.checked_names) for d in diagnostics):
                if any(d.code in _MISSING_MODULE_DIAGNOSTICS for d in diagnostics):
                    text = f"{text}\n{_IMPORT_HINT}"
                return ProgramStopped(
                    status="failed",
                    error="Type check failed; the program did not run.\n" + text,
                )
            run.type_check_notes = text
            return session.feed_start(
                code, print_callback=run.print_callback, skip_type_check=True
            )


def _load(
    session: MontySession, run: _Run, suspended: ProgramSuspended
) -> SyncSnapshot:
    try:
        return session.load_snapshot(
            suspended.snapshot, print_callback=run.print_callback
        )
    finally:
        suspended_bytes.release(len(suspended.snapshot))


def _segment(
    session: MontySession,
    run: _Run,
    begin: Callable[[], SyncSnapshot | ProgramStopped],
) -> ProgramWaiting | ProgramCompleted | ProgramStopped:
    """Run the program on its worker from `begin` until it completes, fails or
    waits."""
    try:
        with _watched(run, session.worker_pid):
            state = begin()
            if isinstance(state, ProgramStopped):
                return state
            outcome = run.drive(state)
    except MontySyntaxError as error:
        return ProgramStopped(status="failed", error=error.display())
    except MontyRuntimeError as error:
        if _is_compute_limit(error):
            return ProgramStopped(status="timed_out", error=error.display())
        return ProgramStopped(
            status="failed",
            error=f"{error.display()}\n{PROGRAM_MEMORY_HINT}"
            if isinstance(error.exception(), MemoryError)
            else error.display(),
            raised=True,
        )
    if isinstance(outcome, MontyComplete):
        return ProgramCompleted(output=outcome.output)
    return ProgramWaiting(state=outcome)


def _resumed(waiting: ProgramWaiting) -> SyncSnapshot:
    return waiting.state


def _worker_memory_bytes(pid: int | None) -> int | None:
    """Resident memory of a sandbox worker; None when it cannot be read."""
    if pid is None:
        return None
    try:
        return psutil.Process(pid).memory_info().rss
    except psutil.Error:
        return None


class _Worker(NamedTuple):
    """A checked-out worker and its resident memory before the program ran."""

    pid: int | None
    idle_bytes: int | None

    def memory_growth(self) -> int | None:
        """Bytes the worker grew by since checkout; None when unknown."""
        memory = _worker_memory_bytes(self.pid)
        if memory is None or self.idle_bytes is None:
            return None
        return memory - self.idle_bytes


def _checked_out(session: MontySession) -> _Worker:
    return _Worker(session.worker_pid, _worker_memory_bytes(session.worker_pid))


def _dump(
    run: _Run, waiting: ProgramWaiting, worker: _Worker, out_of_memory: str
) -> bytes | None:
    """Dump a waiting program; None when its worker grew too much since
    checkout to dump (MAX_DUMP_MEMORY_SHARE), or its memory cannot be read.
    Raises `_Aborted` with `out_of_memory` when the dump still runs out of
    memory: the worker is gone, so the program cannot continue."""
    growth = worker.memory_growth()
    if growth is None or growth > run.limits.max_memory_bytes * MAX_DUMP_MEMORY_SHARE:
        return None
    try:
        return waiting.state.dump()
    except MontyRuntimeError as error:
        if not isinstance(error.exception(), MemoryError):
            raise
        logger.warning("Code mode sandbox worker ran out of memory in a dump")
        metrics.count_worker_lost("out_of_memory")
        raise _Aborted("failed", out_of_memory) from error


def _suspend(
    run: _Run, waiting: ProgramWaiting, worker: _Worker
) -> ProgramSuspended | None:
    """Dump a waiting program; None when it keeps its worker instead.

    It keeps its worker when its dump does not fit MAX_SUSPENDED_BYTES, or when
    `_dump` cannot dump it. The program's last dump size estimates the next, so
    a dump that cannot fit is skipped.
    """
    if run.last_dump_bytes > suspended_bytes.free:
        metrics.count_suspension("over_budget")
        return None
    snapshot = _dump(run, waiting, worker, DUMP_MEMORY_MESSAGE)
    if snapshot is None:
        metrics.count_suspension("over_memory")
        return None
    run.last_dump_bytes = len(snapshot)
    if not suspended_bytes.reserve(len(snapshot)):
        metrics.count_suspension("over_budget")
        return None
    metrics.count_suspension("dumped")
    return ProgramSuspended(snapshot=snapshot, call_ids=waiting.call_ids)


def _offered(
    run: _Run,
    snapshot: bytes | None,
    park: Callable[[ParkedProgram | None], bool],
    *,
    reserved: bool,
) -> ParkedProgram | None:
    """Offer a parkable program to `park`; None when it does not park. Then its
    calls that wait for input run again, and the handler answers them.

    The dump counts against MAX_SUSPENDED_BYTES: its existing reservation when
    `reserved`, else a new one, and a dump that does not fit is not offered.
    A parked program's reservation passes to `park`, which releases it."""
    parked = run.parked(snapshot) if snapshot is not None else None
    if (
        parked is not None
        and not reserved
        and not suspended_bytes.reserve(len(parked.snapshot))
    ):
        metrics.count_suspension("over_budget")
        parked = None
    try:
        accepted = park(parked)
    except BaseException:
        if parked is not None and not reserved:
            suspended_bytes.release(len(parked.snapshot))
        raise
    if accepted and parked is not None:
        metrics.count_suspension("parked")
        return parked
    if parked is not None and not reserved:
        suspended_bytes.release(len(parked.snapshot))
    metrics.count_suspension("park_refused")
    run.requeue_waiting()
    return None


def _tools_module(run: _Run, stubs: str) -> ExternalModule:
    """The `tools` module: the tool functions of the program. Its stubs are
    the program's, with each function a module attribute, so `import tools`
    and `from tools import f` type-check as `tools.f` does."""
    return ExternalModule(
        {name: _function_reference(name) for name in run.function_names},
        stubs="\n".join(
            [
                stubs,
                *(
                    f"{name} = {TOOLS_NAMESPACE}.{name}"
                    for name in sorted(run.function_names)
                ),
            ]
        ),
    )


@contextmanager
def _checkout(
    pool: Monty,
    run: _Run,
    *,
    resumed: bool,
    stubs: str,
    limits: ResourceLimits,
    tools: Callable[[], ExternalModule],
) -> Iterator[MontySession]:
    """Check out a worker; stop waiting once the run is cancelled or late.

    Raises `_Aborted` when the run stops. A new program raises TimeoutError when
    no worker is free within CHECKOUT_TIMEOUT_SECONDS; a resumed one waits until
    its lifetime ends. It waits at once when every worker is checked out. While
    it waits, programs that keep a worker give theirs up.
    """
    give_up = math.inf if resumed else time.monotonic() + CHECKOUT_TIMEOUT_SECONDS
    with ExitStack() as stack:
        with ExitStack() as demand:
            waiting = False

            def wait() -> None:
                nonlocal waiting
                demand.enter_context(_worker_demand.waiting(run.wake.set))
                demand.enter_context(
                    metrics.PROGRAMS_WAITING_FOR_WORKER.track_inprogress()
                )
                waiting = True

            while True:
                run.check()
                if not waiting and _worker_demand.all_busy:
                    wait()
                session = pool.checkout(
                    script_name=SCRIPT_NAME,
                    limits=limits,
                    type_check=not resumed,
                    type_check_stubs=None if resumed else stubs,
                    type_check_format="concise",
                    os_policy=_OS_POLICY,
                    external_modules={TOOLS_NAMESPACE: tools},
                )
                try:
                    stack.enter_context(
                        _worker_demand.worker(session, run.wake.set, run.tenant_id)
                    )
                    stack.enter_context(metrics.SANDBOX_WORKERS_BUSY.track_inprogress())
                    break
                except TimeoutError:
                    if time.monotonic() >= give_up:
                        raise
                    if waiting:
                        _worker_demand.claim(run.wake.set)
                    else:
                        wait()
        yield session


def execute_program(
    code: str,
    *,
    stubs: str,
    function_names: Collection[str],
    plain_functions: Mapping[str, HostFunction],
    async_functions: Mapping[str, HostFunction],
    blocking_functions: Mapping[str, HostFunction],
    handler: ExternalCallHandler,
    cancellation: CancellationSignal,
    limits: SandboxLimits,
    global_values: Mapping[str, object],
    on_print: Callable[[str], None],
    on_yield: Callable[[], None],
    on_call_started: Callable[[Future[object]], None] | None = None,
    on_call_queued: Callable[[ExternalCall], None] | None = None,
    park: Callable[[ParkedProgram | None], bool] | None = None,
    parked: ParkedProgram | None = None,
    pool: Callable[[], Monty] = sandbox_pool,
) -> SandboxResult | ParkedProgram:
    """Run one program in a fresh interpreter, or continue `parked` on a new
    worker. Raises the handler's BaseException.

    `stubs` types the program's functions and includes PRELUDE_STUBS.
    `global_values` holds the data globals, such as `ALL_TOOLS`, that `stubs`
    declares.
    `cancellation` stops the program at once, also while it computes or waits.
    `on_print` receives the printed text and `on_yield` each yield_control() call,
    both on the driver thread. `blocking_functions` run on call threads, as
    tool calls do, and do not count as tool calls. `on_call_started` receives
    the future of each call thread, on the driver thread, as the thread starts.
    `on_call_queued` receives each tool call in the order that the program
    makes it, on the driver thread, before its thread starts; the waiting
    calls of a parked or refused program again before they run again. Nothing carries over from earlier programs; plain
    functions such as load() give a program outside state.
    The program waits at each await on unfinished tool calls or sleeps, and at
    each synchronous sleep. It keeps its worker while it waits, until another
    program waits for one; then it is dumped, its worker returned to the pool, and
    it resumes on a new worker once its calls and sleeps end, or
    RESUME_BATCH_SECONDS after the first of them ends. When the program
    ends, calls it never awaited are not waited for, and queued calls never start;
    the caller cancels the running ones.

    A call for which the handler returns AWAITS_INPUT waits for the user's
    input. Once the program waits only for such calls (`_Run.parkable`), it is
    dumped and offered to `park`, on the driver thread. When `park` accepts
    it, the worker is returned and the parked program is returned. When `park`
    refuses it, or the dump is not possible (`park(None)`, which refuses),
    those calls run again through the handler. Without `park`, such calls wait
    until the program ends. A `parked` program runs its waiting calls again
    through the handler, which now answers them, and its lifetime counts the
    time it ran before it parked.
    """
    run = _Run(
        limits=limits,
        function_names=function_names,
        plain_functions=plain_functions,
        async_functions=async_functions,
        blocking_functions=blocking_functions,
        handler=handler,
        cancellation=cancellation,
        on_print=on_print,
        on_yield=on_yield,
        on_call_started=on_call_started,
        on_call_queued=on_call_queued,
        elapsed_seconds=parked.state.elapsed_seconds if parked is not None else 0.0,
        global_values=global_values,
    )
    if parked is not None:
        run.tool_calls = parked.state.tool_calls
        run.type_check_notes = parked.state.type_check_notes
        run.calls = {
            call_id: PendingCall(external=external)
            for call_id, external in sorted(
                parked.state.waiting.items(), key=lambda item: item[1].index
            )
        }
        if on_call_queued is not None:
            for pending in run.calls.values():
                on_call_queued(pending.external)
        run.start_queued()

    def begin(session: MontySession) -> SyncSnapshot | ProgramStopped:
        if parked is None:
            return _start(session, code, run)
        return session.load_snapshot(parked.snapshot, print_callback=run.print_callback)

    def bounded(text: str | None, label: str) -> str | None:
        if text is None:
            return None
        return truncate_output(text, limits.max_output_chars, label, keep_tail=True)

    def finish(
        status: SandboxStatus,
        *,
        result: str | None = None,
        error: str | None = None,
        raised: bool = False,
    ) -> SandboxResult:
        return SandboxResult(
            status=status,
            result=bounded(result, "code mode result"),
            error=bounded(error, "code mode error"),
            duration_seconds=run.elapsed,
            type_check_notes=None
            if status == "completed"
            else bounded(run.type_check_notes, "type checker notes"),
            commits_store=status == "completed"
            or (raised and run.abort_reason() is None),
            unawaited_calls=run.unawaited_calls() if status == "completed" else (),
            unstarted_calls=run.unstarted_calls() if status == "completed" else (),
        )

    try:
        ended = _drive(
            run,
            begin=begin,
            resumed=parked is not None,
            stubs=stubs,
            park=park,
            pool=pool,
        )
        if isinstance(ended, ParkedProgram):
            return ended
        if isinstance(ended, ProgramStopped):
            return finish(ended.status, error=ended.error, raised=ended.raised)
    except _Aborted as aborted:
        return finish(aborted.status, error=str(aborted))
    except MontyCrashedError as error:
        aborted = run.abort_reason()
        if aborted is not None:
            return finish(aborted.status, error=str(aborted))
        logger.warning("Code mode sandbox worker crashed: %s", error)
        metrics.count_worker_lost("crashed")
        return finish("timed_out" if error.timed_out else "failed", error=CRASH_MESSAGE)
    except MontyError as error:
        logger.warning("Code mode sandbox failed: %s", error)
        return finish("failed", error=f"{type(error).__name__}: {error}")
    except TimeoutError:
        metrics.SANDBOX_BUSY_REJECTIONS.labels(tenant_id=run.tenant_id).inc()
        return finish("failed", error=BUSY_MESSAGE)
    finally:
        run.ended = time.monotonic()
        if _tool_call_threads.end_program(run.wake.set):
            logger.info(
                "Code mode program ended with tool calls still running: %s",
                ", ".join(run.running_call_names()),
            )
    if ended.output is None:
        return finish("completed")
    try:
        output = json_value(
            ended.output, "The value of the last expression", limits.max_result_bytes
        ).value
    except (TypeError, ValueError) as error:
        return finish("completed", error=str(error))
    return finish("completed", result=repr(output))


def _drive(
    run: _Run,
    *,
    begin: Callable[[MontySession], SyncSnapshot | ProgramStopped],
    resumed: bool,
    stubs: str,
    park: Callable[[ParkedProgram | None], bool] | None,
    pool: Callable[[], Monty],
) -> ProgramCompleted | ProgramStopped | ParkedProgram:
    """Run the program from `begin` on workers until it ends or parks."""
    resource_limits = _resource_limits(run.limits)
    tools = partial(_tools_module, run, stubs)
    parks = park is not None
    # A dumped program that waits for its calls without a worker.
    suspended: ProgramSuspended | None = None
    try:
        with run.cancellation.on_cancel(run.wake.set):
            while True:
                with _checkout(
                    pool(),
                    run,
                    resumed=resumed or suspended is not None,
                    stubs=stubs,
                    limits=resource_limits,
                    tools=tools,
                ) as session:
                    run.start_clock()
                    loading, suspended = suspended, None
                    if loading is None and not resumed:
                        with _watched(run, session.worker_pid):
                            session.feed_run(_PRELUDE, skip_type_check=True)
                    worker = _checked_out(session)
                    step = _segment(
                        session,
                        run,
                        partial(begin, session)
                        if loading is None
                        else partial(_load, session, run, loading),
                    )
                    while isinstance(step, ProgramWaiting):
                        waited = run.wait_for_any(
                            step.call_ids, yield_worker=True, park=parks
                        )
                        if waited == "yield":
                            suspended = _suspend(run, step, worker)
                            if suspended is not None:
                                break
                            _worker_demand.kept(run.wake.set)
                            waited = run.wait_for_any(step.call_ids, park=parks)
                        if waited == "park" and park is not None:
                            offered = _offered(
                                run,
                                _dump(run, step, worker, PARK_MEMORY_MESSAGE),
                                park,
                                reserved=False,
                            )
                            if offered is not None:
                                return offered
                            continue
                        step = _segment(session, run, partial(_resumed, step))
                if not isinstance(step, ProgramWaiting):
                    return step
                if suspended is not None:
                    while (
                        run.wait_for_any(
                            suspended.call_ids,
                            batch_seconds=RESUME_BATCH_SECONDS,
                            park=parks,
                        )
                        == "park"
                        and park is not None
                    ):
                        offered = _offered(run, suspended.snapshot, park, reserved=True)
                        if offered is not None:
                            suspended = None
                            return offered
    finally:
        if suspended is not None:
            suspended_bytes.release(len(suspended.snapshot))
