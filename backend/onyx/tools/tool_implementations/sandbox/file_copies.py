"""Background copies of chat files and of search result files into the
chat's sandbox VM, in the chat's working directory. No call waits for a copy.

Three roots, each with its own copy:
- Chat files: at the turn's first sandbox call, `SandboxTurn` starts the
  turn's `TurnFileCopies` with the chat's complete set of chat files in
  attachments/, attachments/project/, attachments/agent/ and, for the files
  that tools returned in earlier turns, attachments/tools/.
- Search result files: when a search returns, `TurnSearchFiles.offer` takes
  the files of the results that the model is shown and copies them into
  attachments/search/.
- Tool files of the turn: after each step, `TurnToolFiles.offer` takes the
  files that the step's tool results saved and copies them into
  attachments/tools/. The files are the chat's own (stamped with its
  session), so no access check runs. The next turn's chat file copy has them
  again, and finds them in place.

The rules:

- Paths. A path names one file for good: it holds 8 hex digits of the file
  store ID, or for a search file of the ID's SHA-256
  (`harness_base.search_file_name`). Writes are atomic (the daemon renames
  each file into place), so a path holds a whole file or nothing.
- In place. The chat file copy lists the session directory and its
  directories, and the search file copy lists attachments/search/, one level
  each, so a large tree that the model makes there costs the listing
  nothing. A file is in place when the listing shows a regular file of its
  size at its path; a search file's copy must also be newer than its file
  record's last write by SEARCH_COPY_CLOCK_SKEW, as a connector keeps a
  file's ID when its content changes. The copy writes any other file. So a
  VM restart, or a file that is missing, has another size or changed, gets
  the file again. A listing that fails other than by a timeout is unknown,
  and the copy writes every file.
- Cleanup. The chat file copy deletes the entries of attachments/project/
  and attachments/agent/ that are not in its set of chat files (a file that
  left the project or the agent). Other entries in attachments/ (the
  model's own) stay, and a deleted upload's copy stays until the VM
  restarts. It never deletes in attachments/search/ or attachments/artifacts/.
  A file that a copy leaves out (over a limit, or not in the file store)
  keeps what is at its path.
- Search files. A search offers the files of its shown results that a tool
  can open (`search_tool.py:SearchTool._build_search_result`: connector
  files whose object is not confirmed missing, at most
  SEARCH_FILE_MAX_BYTES), each once per turn, while the turn's budget lasts:
  MAX_TURN_SEARCH_FILES files and MAX_TURN_SEARCH_BYTES, shared by the root
  and its subagents. The search result names exactly the offered files, so a
  cancelled search offers nothing. A file that the turn does not write (in
  place, refused or failed intake) gives its share back; a record with no
  size is checked against the limits with its real size. The copy checks
  once, in one query, which files a document that the user can read still
  has, and copies only those. An offered file can still miss: refused at
  copy time, over a limit by its real size, dropped by the cap, or failed;
  its path stays in the result, and a search in a later turn copies it
  again. Before it writes, the copy picks the writes that fit in
  MAX_CHAT_SEARCH_BYTES next to the turn's offered files and its earlier
  writes, then deletes the chat's oldest other search files (by
  modification time) to make room for them, and for nothing else; a
  truncated or failed listing deletes nothing. A failed delete stops the
  intake: no other file is deleted or written. Only this eviction deletes
  search files. Accepted: an eviction can delete a file that a later
  command of an earlier turn's result opens; until its write lands, a
  changed file's path holds the earlier content; and a write of a file's
  earlier content that lands over SEARCH_COPY_CLOCK_SKEW after a re-save of
  its file ID keeps that content.
- Links. A directory of chat files that the model replaced with a link or a
  file is not listed, cleaned up or written to; its files are not copied, and
  the link stays. A directory whose type a failed or truncated listing did
  not show is treated the same way. The search file copy has no such check:
  a link that the model makes in its own session can redirect its writes and
  evictions, which is accepted.
- Generations. Each turn takes the chat's next copy generation when its
  `SandboxTurn` is created, for the copies of both roots, and a chat purge
  takes one too. So a later turn always holds a higher generation than an
  earlier turn's late copies (a background subagent's search). Before the
  listing, each delete, and each write once its file is
  downloaded, a copy reads the generation; a copy whose generation is not
  the chat's is superseded and stops. So the newest turn wins, and a purge
  stops the chat's copies. A late write of a file that just left the project
  can stay until the next turn's cleanup. A late write after a purge deletes
  the session directory that it made (`SessionFiles.write`).
- No response. A write, delete or listing that times out, or finds the VM
  instance gone, fails the copy's remaining files at once. Per-VM slot caps
  keep a hung VM from holding the other VMs' copies.
- Linked files. The chat copy also keeps each Library file that the chat
  links with an `@` mention (library/linked_files.py) in the working
  directory, at its safe name: the newest version that the user can read,
  with a checkout of that version, so a publish of the path adds a version.
  A missing copy is written without replacing a file that appears in the
  meantime. A copy of an older version is replaced only when it still
  holds that version (its hash), and the daemon checks the hash again just
  before it replaces the file: a changed copy stays, and its publish
  merges the newer versions in. A message sent while the turn runs can link
  more files (`offer_linked`); a later intake copies them by the same rule,
  after the turn's first intake. The path stays the chat's only while its
  checkout (or the chat's own publish of the path) names the file; another
  file there is never written over. A file the user can no longer read is
  not copied, and its checkout goes; the copy stays.
- Status. Only chat files and linked files have the `[files]` status line; the search result
  is the only place that names search files. No result names a VM path of
  a tool file.
- Session saves skip attachments/, since the copies come from the file store
  again after a restart.
- Pod shutdown stops the copies before their next try; a write in flight
  runs to its end, or until the pod is killed.
"""

import itertools
import posixpath
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context, copy_context
from datetime import datetime, timedelta, timezone
from enum import Enum
from functools import partial
from typing import IO, NamedTuple, cast
from uuid import UUID

import grpc

from onyx.access.hierarchy_access import get_user_external_group_ids
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.chat.mention_models import RecordedFileMention
from onyx.db.chat import get_user_published_file
from onyx.db.document_access import get_accessible_documents_by_ids
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.file_record import get_filerecords_by_file_ids
from onyx.db.library import (
    LibraryVersionRef,
    delete_library_checkout__no_commit,
    get_chat_file_at_path,
    get_library_checkouts,
    get_library_version_ref,
    upsert_library_checkout,
)
from onyx.db.users import fetch_user_by_id
from onyx.file_store.file_store import (
    FILE_SIZE_MISSING_SENTINEL,
    get_default_file_store,
)
from onyx.library.commit import sha256, version_sha
from onyx.microvm.agent_client import (
    HostAgentError,
    InstanceMismatchError,
    VmNotRunningError,
)
from onyx.microvm.daemon_client import SandboxDaemonError, SandboxDaemonErrorReason
from onyx.microvm.models import (
    FileEntry,
    FileListing,
    FileType,
    HostAgentErrorReason,
)
from onyx.server.features.sandbox.file_copy_state import copy_generation_key
from onyx.server.features.sandbox.harness_base import (
    AGENT_FILES_DIR,
    CHAT_FILES_DIR,
    PROJECT_FILES_DIR,
    SEARCH_FILES_DIR,
    TOOL_FILES_DIR,
    HarnessSandbox,
    SandboxPathError,
    SessionFiles,
    chat_file_name,
    safe_file_name,
    search_file_name,
    session_relative_path,
)
from onyx.server.features.sandbox.models import HarnessSandboxRef, session_workspace
from onyx.server.settings.store import load_settings
from onyx.tools.models import ToolResultFile
from onyx.tools.tool_implementations.sandbox.models import (
    SEARCH_FILE_MAX_BYTES,
    SearchResultFile,
    VmChatFile,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

_MIB = 1 << 20
_GIB = 1 << 30
# Tries of one file: the first and two retries.
COPY_TRIES = 3
RETRY_PAUSE_SECONDS = 1.0
# The timeout of one try: this much, plus the file's size at this rate.
COPY_BASE_SECONDS = 30.0
COPY_MIN_BYTES_PER_SECOND = 2 * _MIB
MAX_TURN_BYTES = _GIB
# The longest cache call of a copy.
COPY_CACHE_SECONDS = 5.0
BUSY_MARK_SECONDS = 120.0
MAX_LISTED = 100_000
_CHAT_FILE_DIRS = (CHAT_FILES_DIR, PROJECT_FILES_DIR, AGENT_FILES_DIR, TOOL_FILES_DIR)
_CLEANED_DIRS = (PROJECT_FILES_DIR, AGENT_FILES_DIR)
MAX_TURN_SEARCH_FILES = 50
MAX_TURN_SEARCH_BYTES = 512 * _MIB
MAX_CHAT_SEARCH_BYTES = _GIB
# A search file's copy stays only when it is this much newer than its file
# record's last write, so a VM clock that runs ahead of the database's still
# gets a changed file again.
SEARCH_COPY_CLOCK_SKEW = timedelta(minutes=1)
_UNKNOWN_AGE = datetime.max.replace(tzinfo=timezone.utc)
_NAMED_FILES = 5
_INDENT = "\n        "
# Threads per API pod, and per VM. With the Postgres cache and file store,
# copies hold at most 6 * 3 + 12 of the API server's database connections.
POD_INTAKE_THREADS = 6
POD_COPY_THREADS = 12
VM_INTAKES = 2
VM_COPY_WRITES = 2


Task = Callable[[], None]


class _Slots:
    """Tasks of the pod's copies on one thread pool, at most `per_vm` at a
    time in one VM, taken in turn by the copies that wait for that VM. A copy
    gives its next task, or None when it has none left. Each task runs in a
    copy of the context of the `want` call that queued its copy."""

    def __init__(
        self, threads: int, name: str, per_vm: int, stopped: threading.Event
    ) -> None:
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(threads, thread_name_prefix=name)
        self._per_vm = per_vm
        self._stopped = stopped
        self._running: dict[UUID, int] = {}
        self._waiting: dict[UUID, deque[tuple[Context, Callable[[], Task | None]]]] = {}

    def want(self, sandbox_id: UUID, next_task: Callable[[], Task | None]) -> None:
        context = copy_context()
        with self._lock:
            if self._stopped.is_set():
                return
            self._waiting.setdefault(sandbox_id, deque()).append((context, next_task))
            starts = self._take(sandbox_id)
        self._start(sandbox_id, starts)

    def shutdown(self) -> None:
        """Drop the waiting tasks and cancel the queued ones; running ones end
        on their own."""
        with self._lock:
            self._waiting.clear()
        self._pool.shutdown(wait=False, cancel_futures=True)

    def idle(self) -> bool:
        """Whether no task runs or waits."""
        with self._lock:
            return not self._running and not self._waiting

    def _take(self, sandbox_id: UUID) -> list[tuple[Context, Task]]:
        """Give the VM's free slots to its waiting copies, one task each in
        turn (under the lock)."""
        starts: list[tuple[Context, Task]] = []
        waiting = self._waiting.get(sandbox_id)
        while waiting and self._running.get(sandbox_id, 0) < self._per_vm:
            context, next_task = waiting.popleft()
            task = next_task()
            if task is None:
                continue
            waiting.append((context, next_task))
            self._running[sandbox_id] = self._running.get(sandbox_id, 0) + 1
            starts.append((context.copy(), task))
        if not waiting:
            self._waiting.pop(sandbox_id, None)
        return starts

    def _start(self, sandbox_id: UUID, starts: list[tuple[Context, Task]]) -> None:
        for context, task in starts:

            def in_slot(task: Task = task) -> None:
                try:
                    task()
                except Exception:
                    logger.exception("sandbox_file_copy_task_failed")
                finally:
                    with self._lock:
                        self._running[sandbox_id] -= 1
                        if not self._running[sandbox_id]:
                            del self._running[sandbox_id]
                        starts = self._take(sandbox_id)
                    self._start(sandbox_id, starts)

            self._pool.submit(context.run, in_slot)


class FileCopyPool:
    """The copy work of the API pod: intakes (set the session up, list the
    files, clean up) in intake slots, and writes in write slots. A VM has at
    most VM_INTAKES intake slots and VM_COPY_WRITES write slots in use, so a
    slow or hung VM leaves the other threads to other VMs."""

    def __init__(self) -> None:
        # Pod shutdown: no task starts, and copies stop before their next try.
        self.stopped = threading.Event()
        self.intake = _Slots(
            POD_INTAKE_THREADS, "sandbox-file-intake", VM_INTAKES, self.stopped
        )
        self.writes = _Slots(
            POD_COPY_THREADS, "sandbox-file-copy", VM_COPY_WRITES, self.stopped
        )

    def idle(self) -> bool:
        """Whether the copies have no task running or waiting. The intake
        slots go first: an intake queues its writes before it ends."""
        return self.intake.idle() and self.writes.idle()

    def shutdown(self) -> None:
        self.stopped.set()
        self.intake.shutdown()
        self.writes.shutdown()


# The pod's pool: the first copy makes it, and API shutdown stops it.
_pool: FileCopyPool | None = None
_pool_lock = threading.Lock()


def file_copy_pool() -> FileCopyPool:
    """The pod's pool, made on first use."""
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = FileCopyPool()
        return _pool


def shutdown_file_copies() -> None:
    """Stop the pod's copies (API shutdown). The chat's next turn copies
    what they left."""
    with _pool_lock:
        if _pool is not None:
            _pool.shutdown()


class CopyState(str, Enum):
    COPYING = "copying"
    DONE = "done"
    FAILED = "failed"
    # Over a limit, or not in the file store.
    NOT_COPIED = "not_copied"


class CopyFailure(NamedTuple):
    # For the status line only.
    reason: str
    ends_copy: bool = False


_SUPERSEDED = CopyFailure("the copy stopped", ends_copy=True)
NO_RESPONSE = CopyFailure("the sandbox did not respond", ends_copy=True)
_NO_START = CopyFailure("the sandbox did not start")
_ERROR = CopyFailure("the copy stopped on an error")
_NO_DOWNLOAD = CopyFailure("the file store did not return the file")
_NOT_TAKEN = CopyFailure("the sandbox did not take the file")
# A write without overwrite found a file at its path.
EXISTS = CopyFailure("a file is already at the path")
# A conditional replace found a file without the hash it names.
CHANGED = CopyFailure("the file changed since the copy checked it")


class FileWrite(NamedTuple):
    path: str
    file_id: str
    size: int
    overwrite: bool = True
    # Replace only a file with this hex SHA-256.
    replace_sha256: str | None = None


class _Listing(NamedTuple):
    # By path: the entries in the session directory and the directories of
    # chat files; None: unknown.
    entries: dict[str, FileEntry] | None
    # By directory of chat files that is not a verified directory: why. The
    # copy neither lists nor writes in it.
    not_dirs: dict[str, str]


def _list_chat_dirs(files: SessionFiles, sandbox_id: UUID) -> _Listing | None:
    """List the session directory and the directories of chat files; None
    when the instance did not respond. A listing that fails or is truncated
    marks the chat directories below it whose type it did not show; the copy
    neither lists nor writes in them."""
    entries: dict[str, FileEntry] = {}
    not_dirs: dict[str, str] = {}

    def unchecked(directory: str, seen: set[str]) -> None:
        """Mark the chat directories below `directory` whose entry, or whose
        parent's entry, the listing of `directory` did not show."""
        prefix = f"{directory}/" if directory else ""
        for chat_dir in _CHAT_FILE_DIRS:
            if chat_dir in not_dirs or not chat_dir.startswith(prefix):
                continue
            child = prefix + chat_dir.removeprefix(prefix).split("/", 1)[0]
            if child not in seen:
                not_dirs[chat_dir] = "could not be checked"

    for directory in ("", *_CHAT_FILE_DIRS):
        if directory in not_dirs:
            continue
        try:
            listing = files.list_files(directory, max_entries=MAX_LISTED)
        except Exception as error:
            if no_response(error):
                return None
            logger.warning(
                "sandbox_file_listing_failed sandbox=%s path=%s",
                sandbox_id,
                directory,
                exc_info=True,
            )
            unchecked(directory, set())
            return _Listing(None, not_dirs)
        for entry in listing.entries:
            if entry.path in _CHAT_FILE_DIRS and entry.type is not FileType.DIRECTORY:
                not_dirs.update(
                    (chat_dir, f"{entry.path} is not a directory")
                    for chat_dir in _CHAT_FILE_DIRS
                    if f"{chat_dir}/".startswith(f"{entry.path}/")
                )
        if listing.truncated:
            unchecked(directory, {entry.path for entry in listing.entries})
        entries.update((entry.path, entry) for entry in listing.entries)
    return _Listing(entries, not_dirs)


def in_place(
    entry: FileEntry | None, size: int, *, updated_at: datetime | None = None
) -> bool:
    """Whether a listed entry is the file of `size` that a copy would write
    (the In place rule): a regular file of that size. `updated_at` is the
    file record's last write, for a file ID whose content can change (a
    search file); the entry must then also be newer than it by
    SEARCH_COPY_CLOCK_SKEW. A copy with no time may hold an earlier
    content."""
    return (
        entry is not None
        and entry.type is FileType.REGULAR
        and entry.size == size
        and (
            updated_at is None
            or (
                entry.modified_at is not None
                and entry.modified_at >= updated_at + SEARCH_COPY_CLOCK_SKEW
            )
        )
    )


def no_response(error: Exception) -> bool:
    """The call timed out, or the VM instance stopped, was replaced or is
    gone from its node."""
    if isinstance(error, (TimeoutError, VmNotRunningError, InstanceMismatchError)):
        return True
    if (
        isinstance(error, HostAgentError)
        and error.reason is HostAgentErrorReason.SANDBOX_NOT_FOUND
    ):
        return True
    if isinstance(error, SandboxDaemonError) and error.vm_unusable:
        return True
    return (
        isinstance(error, (HostAgentError, SandboxDaemonError))
        and error.code is grpc.StatusCode.DEADLINE_EXCEEDED
    )


def _size_text(size: int) -> str:
    if size >= _GIB:
        return f"{size / _GIB:.1f} GB"
    if size >= _MIB:
        return f"{size / _MIB:.0f} MB"
    return f"{size} bytes"


def _named(names: Iterable[str], count: int, separator: str = ", ") -> str:
    shown = list(itertools.islice(names, _NAMED_FILES))
    more = count - len(shown)
    text = separator.join(shown)
    return f"{text}{separator}and {more:,} more" if more > 0 else text


class CopyStatus:
    """The states of the turn's files, and the `[files]` status line. Each
    file is in one state; the line counts every file and names at most
    _NAMED_FILES of each state."""

    def __init__(self, paths: Iterable[str]) -> None:
        self._lock = threading.Lock()
        # By path, in the order that the files got their states: the state
        # and the text that the line names.
        self._files: dict[str, tuple[CopyState, str]] = {
            path: (CopyState.COPYING, path) for path in paths
        }
        self._new_done: list[str] = []
        self._new_done_count = 0
        self._changed = True
        self._last: str | None = None
        self._saw_copying = False

    def update(
        self,
        changes: Iterable[tuple[str, CopyState, str | None]],
        *,
        written: bool = False,
    ) -> None:
        """Set the states of files. `written`: the files are done because
        they were just written."""
        with self._lock:
            for path, state, reason in changes:
                self._files.pop(path, None)
                self._files[path] = (state, f"{path} ({reason})" if reason else path)
                if written and state is CopyState.DONE:
                    if len(self._new_done) < _NAMED_FILES:
                        self._new_done.append(path)
                    self._new_done_count += 1
            self._changed = True

    def settle(self, reason: str) -> None:
        """Fail every file that is still copying."""
        with self._lock:
            copying = [
                path
                for path, (state, _) in self._files.items()
                if state is CopyState.COPYING
            ]
        self.update((path, CopyState.FAILED, reason) for path in copying)

    def line(self) -> str | None:
        """The `[files]` line when it differs from the last line given; the
        model sees it now (also when the result that it goes into is then
        cancelled). Files that were all in place have nothing to say, unless
        the model saw files copying."""
        with self._lock:
            if not self._changed:
                return None
            self._changed = False
            by_state: dict[CopyState, list[str]] = {state: [] for state in CopyState}
            for state, text in self._files.values():
                by_state[state].append(text)
            done, copying = by_state[CopyState.DONE], by_state[CopyState.COPYING]
            if (
                not self._saw_copying
                and not self._new_done_count
                and len(done) == len(self._files)
            ):
                return None

            def part(state: CopyState, separator: str = ", ") -> str:
                return _named(by_state[state], len(by_state[state]), separator)

            lines: list[str] = []
            if copying:
                lines.append(f"Copying: {part(CopyState.COPYING)}.")
            if by_state[CopyState.FAILED]:
                lines.append(
                    f"Failed: {part(CopyState.FAILED, '; ')}; retrying next turn."
                )
            if by_state[CopyState.NOT_COPIED]:
                lines.append(f"Not copied: {part(CopyState.NOT_COPIED, '; ')}.")
            if self._new_done_count:
                named = _named(self._new_done, self._new_done_count)
                lines.append(f"Done since last status: {named}.")
            if done and not copying:
                lines.append(
                    f"All files are in {CHAT_FILES_DIR}/."
                    if len(done) == len(self._files)
                    else f"All other files are in {CHAT_FILES_DIR}/."
                )
            self._new_done, self._new_done_count = [], 0
            line = "[files] " + _INDENT.join(lines) if lines else None
            if line is None or line == self._last:
                return None
            self._last = line
            self._saw_copying = bool(copying)
            return line


def _superseded(cache: CacheBackend, session_id: UUID, generation: int) -> bool:
    """The chat's generation is not the copy's (a newer turn or a purge)."""
    raw = cache.get(copy_generation_key(session_id))
    return raw is None or int(raw) != generation


class FileWrites:
    """The writes of one intake, in the VM's write slots: each file with its
    tries from one download, all under one busy mark of `files`. Creating it
    queues the writes. `on_end` gets every file once: None when it was
    written, or why it failed."""

    def __init__(
        self,
        ref: HarnessSandboxRef,
        pool: FileCopyPool,
        files: SessionFiles,
        writes: Sequence[FileWrite],
        superseded: Callable[[], bool],
        on_end: Callable[[Sequence[FileWrite], CopyFailure | None], None],
    ) -> None:
        self._pool = pool
        self._files = files
        self._superseded = superseded
        self._on_end = on_end
        self._lock = threading.Lock()
        self._pending = deque(sorted(writes, key=lambda file: file.size))
        self._writing = 0
        self._no_response = False
        # Until when (monotonic) the busy mark lasts, once it is set; the
        # lock keeps the writes from setting it twice.
        self._mark_lock = threading.Lock()
        self._busy_until = 0.0
        pool.writes.want(ref.sandbox_id, self._next_write)

    def _next_write(self) -> Task | None:
        """The next file's write task, if any (for the pool)."""
        with self._lock:
            if not self._pending:
                return None
            file = self._pending.popleft()
            self._writing += 1

        def write() -> None:
            """Write the file. A failure that ends the copy fails its
            waiting files too. The busy mark is cleared before the last end
            is reported: the caller may then set it again."""
            try:
                failure = self._write(file)
            except Exception:
                logger.exception("sandbox_file_copy_failed path=%s", file.path)
                failure = _ERROR
            ended = [file]
            with self._lock:
                if failure is not None and failure.ends_copy:
                    ended.extend(self._pending)
                    self._pending.clear()
                self._writing -= 1
                end = not self._writing and not self._pending
            if end:
                with self._mark_lock:
                    if self._busy_until:
                        try:
                            self._files.mark_busy(None)
                        except Exception:
                            logger.warning(
                                "sandbox_file_copy_mark_clear_failed", exc_info=True
                            )
            self._on_end(ended, failure)

        return write

    def _renew_busy_mark(self, seconds: float) -> None:
        """Keep the VM busy for at least `seconds` from now. A mark that
        fails to set leaves the copy running; only an idle stop can come
        sooner."""
        with self._mark_lock:
            now = time.monotonic()
            if now + seconds + COPY_CACHE_SECONDS <= self._busy_until:
                return
            ttl = max(seconds, BUSY_MARK_SECONDS) + COPY_CACHE_SECONDS
            try:
                self._files.mark_busy(ttl)
            except Exception:
                logger.warning("sandbox_file_copy_mark_failed", exc_info=True)
                return
            self._busy_until = now + ttl

    def _write(self, file: FileWrite) -> CopyFailure | None:
        """Copy the file with its tries from one download; None, or why it
        failed."""
        timeout = COPY_BASE_SECONDS + file.size / COPY_MIN_BYTES_PER_SECOND
        content: IO[bytes] | None = None
        failure = _ERROR
        try:
            for attempt in range(COPY_TRIES):
                if attempt:
                    time.sleep(RETRY_PAUSE_SECONDS)
                if self._no_response:
                    return NO_RESPONSE
                if content is None:
                    if self._pool.stopped.is_set() or self._superseded():
                        return _SUPERSEDED
                    # The download, at the write's rate, and then the write.
                    self._renew_busy_mark(2 * timeout)
                    try:
                        content = get_default_file_store().read_file(
                            file.file_id, use_tempfile=True
                        )
                    except Exception:
                        failure = _NO_DOWNLOAD
                        logger.warning(
                            "sandbox_file_download_failed file=%s try=%d",
                            file.file_id,
                            attempt + 1,
                            exc_info=True,
                        )
                        continue
                # The download, the mark and the cache call can block; check
                # the flags last, just before the write.
                self._renew_busy_mark(timeout)
                if self._superseded():
                    return _SUPERSEDED
                if self._no_response:
                    return NO_RESPONSE
                if self._pool.stopped.is_set():
                    return _SUPERSEDED
                try:
                    self._files.write(
                        file.path,
                        content,
                        timeout_seconds=timeout,
                        overwrite=file.overwrite,
                        replace_sha256=file.replace_sha256,
                    )
                except Exception as error:
                    if isinstance(error, SandboxDaemonError):
                        if error.reason is SandboxDaemonErrorReason.FILE_EXISTS:
                            return EXISTS
                        if error.reason is SandboxDaemonErrorReason.FILE_CHANGED:
                            return CHANGED
                    logger.warning(
                        "sandbox_file_write_failed path=%s try=%d",
                        file.path,
                        attempt + 1,
                        exc_info=True,
                    )
                    if no_response(error):
                        self._no_response = True
                        return NO_RESPONSE
                    failure = _NOT_TAKEN
                    continue
                return None
            return failure
        finally:
            if content is not None:
                content.close()


class _LinkedWrite(NamedTuple):
    """The file and version that a linked file's write puts at its path,
    for its checkout, and the version that the write replaces, if any."""

    file_id: UUID
    version: int
    replaces: int | None = None


class TurnFileCopies:
    """The chat file copies of one turn of a chat session. Creating it
    starts the copy and returns at once; `status` has its progress.
    `offer_linked` links more files while the turn runs."""

    def __init__(
        self,
        ref: HarnessSandboxRef,
        sandbox: HarnessSandbox,
        vm_chat_files: Sequence[VmChatFile],
        *,
        generation: int,
        user_id: UUID | None = None,
        linked_files: Sequence[RecordedFileMention] = (),
    ) -> None:
        """Copy `vm_chat_files`, the chat's complete set of chat files, and
        `linked_files`, the Library files that the chat links, into `ref`'s
        session under the turn's copy `generation`. The copy reads any file
        store file that it gets, so callers must authorize every `file_id`;
        it checks that `user_id` can read each linked file. Raises
        SandboxPathError for a path outside the directories of chat files."""
        if linked_files and user_id is None:
            raise ValueError("Linked files need the user who reads them")
        self._user_id = user_id
        # By path in the working directory; a name that two files share is
        # the first's.
        self._linked: dict[str, RecordedFileMention] = {}
        for linked in linked_files:
            self._linked.setdefault(safe_file_name([linked.name]), linked)
        # By path: the linked files whose writes are queued or run. An
        # intake does not plan them again.
        self._linked_writes: dict[str, _LinkedWrite] = {}
        self._lock = threading.Lock()
        # The turn's copy budget that is left. Intakes never overlap, so only
        # the running one uses it.
        self._budget = MAX_TURN_BYTES
        # Paths that offer_linked linked, which no intake planned yet; an
        # offer intake starts once the first intake ended.
        self._offered: list[str] = []
        self._first_intake_done = False
        self._offer_queued = False
        self._vm_chat_files: dict[str, str] = {}
        for chat_file in vm_chat_files:
            path = session_relative_path(ref.session_id, chat_file.path)
            if posixpath.dirname(path) not in _CHAT_FILE_DIRS:
                raise SandboxPathError(
                    f"{chat_file.path!r} is not in a directory of chat files"
                )
            self._vm_chat_files[path] = chat_file.file_id
        self._ref = ref
        self._sandbox = sandbox
        self._pool = file_copy_pool()
        self._superseded = partial(
            _superseded,
            get_cache_backend(
                tenant_id=ref.tenant_id, operation_timeout_s=COPY_CACHE_SECONDS
            ),
            ref.session_id,
            generation,
        )
        self.status = CopyStatus([*self._vm_chat_files, *self._linked])
        intake = [self._intake]
        self._pool.intake.want(ref.sandbox_id, lambda: intake.pop() if intake else None)

    def offer_linked(self, files: Sequence[RecordedFileMention]) -> None:
        """Link more Library files while the turn runs, as a message sent
        into the running response does. A file that the chat links already
        gets its newest version again, by the Linked files rule; a file
        whose name another linked file has is left out."""
        paths: list[str] = []
        with self._lock:
            for linked in files:
                path = safe_file_name([linked.name])
                known = self._linked.setdefault(path, linked)
                if known.library_file_id == linked.library_file_id:
                    paths.append(path)
            self._offered.extend(paths)
            start = (
                bool(self._offered)
                and self._first_intake_done
                and not self._offer_queued
            )
            if start:
                self._offer_queued = True
        self.status.update((path, CopyState.COPYING, None) for path in paths)
        if start:
            self._queue_offer_intake()

    def _queue_offer_intake(self) -> None:
        intake = [self._offer_intake]
        self._pool.intake.want(
            self._ref.sandbox_id, lambda: intake.pop() if intake else None
        )

    def _intake_ended(self, *, first: bool) -> None:
        """Start the next offer intake when offers wait, so that intakes
        never overlap."""
        with self._lock:
            if first:
                self._first_intake_done = True
            else:
                self._offer_queued = False
            start = bool(self._offered) and not self._offer_queued
            if start:
                self._offer_queued = True
        if start:
            self._queue_offer_intake()

    def _offer_intake(self) -> None:
        with self._lock:
            paths = list(dict.fromkeys(self._offered))
            self._offered.clear()
        try:
            if self._superseded() or self._pool.stopped.is_set():
                self.status.update(
                    (path, CopyState.FAILED, _SUPERSEDED.reason) for path in paths
                )
            else:
                self._take_offered(paths)
        except Exception:
            logger.exception(
                "sandbox_linked_offer_failed session=%s", self._ref.session_id
            )
            self.status.update(
                (path, CopyState.FAILED, _ERROR.reason) for path in paths
            )
        finally:
            self._intake_ended(first=False)

    def _take_offered(self, paths: Sequence[str]) -> None:
        """List the working directory and queue the offered files' writes."""
        ref = self._ref
        try:
            files = self._sandbox.session_files(ref)
        except Exception:
            logger.warning(
                "sandbox_file_copy_no_vm sandbox=%s", ref.sandbox_id, exc_info=True
            )
            self.status.update(
                (path, CopyState.FAILED, _NO_START.reason) for path in paths
            )
            return
        entries: dict[str, FileEntry] | None
        try:
            listing = files.list_files("", max_entries=MAX_LISTED)
            entries = {entry.path: entry for entry in listing.entries}
        except Exception as error:
            if no_response(error):
                self.status.update(
                    (path, CopyState.FAILED, NO_RESPONSE.reason) for path in paths
                )
                return
            logger.warning(
                "sandbox_file_listing_failed sandbox=%s path=",
                ref.sandbox_id,
                exc_info=True,
            )
            entries = None
        changes: list[tuple[str, CopyState, str | None]] = []
        writes: list[FileWrite] = []
        self._take_linked(entries, paths, _max_file_bytes(), changes, writes)
        self.status.update(changes)
        if writes:
            FileWrites(ref, self._pool, files, writes, self._superseded, self._written)

    def _written(self, files: Sequence[FileWrite], failure: CopyFailure | None) -> None:
        with self._lock:
            linked = {
                file.path: written
                for file in files
                if (written := self._linked_writes.pop(file.path, None)) is not None
            }
        if failure is None:
            for path, written in linked.items():
                self._check_out(path, written)
            self.status.update(
                ((file.path, CopyState.DONE, None) for file in files), written=True
            )
        elif failure == EXISTS:
            # Only a linked file's write keeps a file that appeared.
            self.status.update(
                (file.path, CopyState.NOT_COPIED, "another file is at the path")
                for file in files
            )
        elif failure == CHANGED:
            # Only a linked file's write replaces a version that it names.
            self.status.update(
                (
                    file.path,
                    CopyState.NOT_COPIED,
                    _changed_copy(linked[file.path])
                    if file.path in linked
                    else CHANGED.reason,
                )
                for file in files
            )
        else:
            self.status.update(
                (file.path, CopyState.FAILED, failure.reason) for file in files
            )

    def _check_out(self, path: str, written: _LinkedWrite) -> None:
        """Record the version that a linked file's write put at `path`, so
        that a publish of the path adds a version."""
        try:
            upsert_library_checkout(
                self._ref.session_id,
                posixpath.join(session_workspace(self._ref.session_id), path),
                written.file_id,
                written.version,
            )
        except Exception:
            logger.warning(
                "sandbox_linked_file_checkout_failed path=%s", path, exc_info=True
            )

    def _take_linked(
        self,
        entries: Mapping[str, FileEntry] | None,
        paths: Iterable[str],
        max_file_bytes: int,
        changes: list[tuple[str, CopyState, str | None]],
        writes: list[FileWrite],
    ) -> None:
        """Add the state of each linked file at `paths` to `changes` and its
        write, within the limits and the turn's budget that is left, to
        `writes`. A file whose write is queued or runs keeps its state."""
        with self._lock:
            planned = {
                path: self._linked[path]
                for path in paths
                if path in self._linked and path not in self._linked_writes
            }
        for path, state, reason, write, written in self._plan_linked(entries, planned):
            if write is not None and write.size > min(max_file_bytes, MAX_TURN_BYTES):
                state, reason = (
                    CopyState.NOT_COPIED,
                    f"{_size_text(write.size)}, over the copy limit of one file",
                )
            elif write is not None and write.size > self._budget:
                state = CopyState.NOT_COPIED
                reason = "over the copy limit of one turn; copying next turn"
            elif write is not None and written is not None:
                self._budget -= write.size
                with self._lock:
                    self._linked_writes[path] = written
                writes.append(write)
            changes.append((path, state, reason))

    def _plan_linked(
        self,
        entries: Mapping[str, FileEntry] | None,
        linked_files: Mapping[str, RecordedFileMention],
    ) -> list[tuple[str, CopyState, str | None, FileWrite | None, _LinkedWrite | None]]:
        """The state of each file of `linked_files` (by path), and its write
        and checkout if it needs one (the Linked files rule). The lookups
        come first, in one session; the hash reads of the VM come after
        it."""
        if not linked_files or self._user_id is None:
            return []
        ref = self._ref
        workspace = session_workspace(ref.session_id)
        planned: list[
            tuple[str, CopyState, str | None, FileWrite | None, _LinkedWrite | None]
        ] = []
        # Copies of an older version, to replace when they still hold it.
        older: list[tuple[str, FileEntry, FileWrite, UUID, LibraryVersionRef, int]] = []
        with get_session_with_current_tenant() as db_session:
            checkouts = {
                checkout.vm_path: checkout
                for checkout in get_library_checkouts(db_session, ref.session_id)
            }
            for path, linked in linked_files.items():
                vm_path = posixpath.join(workspace, path)
                file_id = linked.library_file_id
                checkout = checkouts.get(vm_path)
                file = get_user_published_file(
                    db_session, self._user_id, artifact_id=file_id
                )
                if file is None:
                    if checkout is not None and checkout.file_id == file_id:
                        delete_library_checkout__no_commit(
                            db_session, ref.session_id, vm_path
                        )
                        db_session.commit()
                    planned.append(
                        (
                            path,
                            CopyState.NOT_COPIED,
                            "no longer in your Library",
                            None,
                            None,
                        )
                    )
                    continue
                newest = file.version_number
                write = FileWrite(path, file.file_id, file.file_size_bytes)
                entry = None if entries is None else entries.get(path)
                if entry is None:
                    # Missing, or unknown: never replace a file there.
                    planned.append(
                        (
                            path,
                            CopyState.COPYING,
                            None,
                            write._replace(overwrite=False),
                            _LinkedWrite(file_id, newest),
                        )
                    )
                    continue
                ours = (
                    checkout.file_id == file_id
                    if checkout is not None
                    else get_chat_file_at_path(db_session, ref.session_id, vm_path)
                    == file_id
                )
                if entry.type is not FileType.REGULAR or not ours:
                    planned.append(
                        (
                            path,
                            CopyState.NOT_COPIED,
                            "another file is at the path",
                            None,
                            None,
                        )
                    )
                    continue
                base = (
                    None
                    if checkout is None or checkout.base_version >= newest
                    else get_library_version_ref(
                        db_session, file_id, checkout.base_version
                    )
                )
                if base is None:
                    # Newest already, or the chat's own publish, which merges
                    # against what the chat wrote.
                    planned.append((path, CopyState.DONE, None, None, None))
                    continue
                older.append((path, entry, write, file_id, base, newest))
        for path, entry, write, file_id, base, newest in older:
            written = _LinkedWrite(file_id, newest, base.version)
            held = version_sha(base)
            if self._holds(path, entry, held):
                # The daemon checks the hash again just before the rename,
                # so an edit made after this read stays.
                planned.append(
                    (
                        path,
                        CopyState.COPYING,
                        None,
                        write._replace(replace_sha256=held),
                        written,
                    )
                )
            else:
                planned.append(
                    (path, CopyState.NOT_COPIED, _changed_copy(written), None, None)
                )
        return planned

    def _holds(self, path: str, entry: FileEntry, held: str) -> bool:
        """Whether the VM file at `path` has the hash `held`. A read that
        fails counts as changed, so the copy stays."""
        try:
            data = self._sandbox.read_file(self._ref, path, max_bytes=entry.size + 1)
            return sha256(data) == held
        except Exception:
            logger.warning(
                "sandbox_linked_file_hash_failed path=%s", path, exc_info=True
            )
            return False

    def _intake(self) -> None:
        try:
            # Before the session setup, the listing and the size lookups.
            if self._superseded() or self._pool.stopped.is_set():
                self.status.settle(_SUPERSEDED.reason)
            else:
                self._take_in()
        except Exception:
            logger.exception(
                "sandbox_file_copies_failed session=%s", self._ref.session_id
            )
            self.status.settle(_ERROR.reason)
        finally:
            self._intake_ended(first=True)

    def _take_in(self) -> None:
        """List the files, classify them, clean up, and queue the writes."""
        ref = self._ref
        try:
            files = self._sandbox.session_files(ref)
        except Exception:
            logger.warning(
                "sandbox_file_copy_no_vm sandbox=%s", ref.sandbox_id, exc_info=True
            )
            self.status.settle(_NO_START.reason)
            return
        listing = _list_chat_dirs(files, ref.sandbox_id)
        if listing is None:
            self.status.settle(NO_RESPONSE.reason)
            return

        with get_session_with_current_tenant() as db_session:
            sizes: dict[str, int | None] = {
                record.file_id: record.file_size
                for record in get_filerecords_by_file_ids(
                    list(set(self._vm_chat_files.values())), db_session
                )
            }
        store = get_default_file_store()
        max_file_bytes = _max_file_bytes()
        budget = MAX_TURN_BYTES
        changes: list[tuple[str, CopyState, str | None]] = []
        writes: list[FileWrite] = []
        for path, file_id in self._vm_chat_files.items():
            size: int | None = None
            if file_id in sizes:
                size = sizes[file_id]
                if size is None:
                    try:
                        size = store.get_file_size(file_id)
                    except FileNotFoundError:
                        pass
                elif size == FILE_SIZE_MISSING_SENTINEL:
                    size = None
            entry = None if listing.entries is None else listing.entries.get(path)
            state, reason = CopyState.COPYING, None
            not_dir = listing.not_dirs.get(posixpath.dirname(path))
            if not_dir is not None:
                state, reason = CopyState.NOT_COPIED, not_dir
            elif size is None:
                state, reason = (
                    CopyState.NOT_COPIED,
                    "the file is not in the file store",
                )
            elif in_place(entry, size):
                state = CopyState.DONE
            elif size > max_file_bytes:
                state = CopyState.NOT_COPIED
                reason = (
                    f"{_size_text(size)}, over the {_size_text(max_file_bytes)} "
                    "limit for one file"
                )
            elif size > MAX_TURN_BYTES:
                state = CopyState.NOT_COPIED
                reason = (
                    f"{_size_text(size)}, over the {_size_text(MAX_TURN_BYTES)} "
                    "copy limit of one turn"
                )
            elif size > budget:
                state = CopyState.NOT_COPIED
                reason = "over the copy limit of one turn; copying next turn"
            else:
                budget -= size
                writes.append(FileWrite(path, file_id, size))
            changes.append((path, state, reason))
        self._budget = budget
        with self._lock:
            linked_paths = list(self._linked)
        self._take_linked(
            listing.entries, linked_paths, max_file_bytes, changes, writes
        )
        self.status.update(changes)

        stale = (
            []
            if listing.entries is None
            else sorted(
                path
                for path, entry in listing.entries.items()
                if posixpath.dirname(path) in _CLEANED_DIRS
                and entry.type is not FileType.DIRECTORY
                and path not in self._vm_chat_files
            )
        )
        for path in stale:
            # The cache call can block; check the stop after it.
            if self._superseded() or self._pool.stopped.is_set():
                self.status.settle(_SUPERSEDED.reason)
                return
            try:
                files.delete(path)
            except Exception as error:
                logger.warning(
                    "sandbox_file_delete_failed sandbox=%s path=%s",
                    ref.sandbox_id,
                    path,
                    exc_info=True,
                )
                if no_response(error):
                    self.status.settle(NO_RESPONSE.reason)
                    return
        if writes:
            FileWrites(ref, self._pool, files, writes, self._superseded, self._written)


def _max_file_bytes() -> int:
    # load_settings fills the upload limit.
    return cast(int, load_settings().user_file_max_upload_size_mb) * _MIB


def _changed_copy(written: _LinkedWrite) -> str:
    return (
        f"you changed your copy of v{written.replaces}; "
        f"publishing it merges v{written.version} in"
    )


def _evictions(
    held: Mapping[str, FileEntry],
    writing: Mapping[str, int],
    writes: Sequence[FileWrite],
    protected: set[str],
) -> tuple[list[str], list[FileWrite]]:
    """The search files to delete, oldest first, and the writes that go
    ahead, so that attachments/search/ holds at most MAX_CHAT_SEARCH_BYTES.
    `held`: the listed entries of the folder; `writing`: by path, the sizes of
    the turn's earlier writes that are queued or running, which the listing
    may not show yet. A `protected` path (the turn's offers) stays. The writes
    that fit next to the protected files and earlier writes go ahead, in
    order; deletes make room only for them, so no write means no delete. A
    write can fail and keep what is at its path, so until it lands its path
    counts the larger of its current bytes and the write's."""
    kept = {path: entry.size for path, entry in held.items() if path in protected}
    for path, size in writing.items():
        kept[path] = max(size, held[path].size if path in held else 0)
    room = MAX_CHAT_SEARCH_BYTES - sum(kept.values())
    fitting: list[FileWrite] = []
    for write in writes:
        listed = held[write.path].size if write.path in held else 0
        charge = max(write.size, kept.get(write.path, listed))
        growth = charge - kept.get(write.path, 0)
        if growth <= room:
            fitting.append(write)
            room -= growth
            kept[write.path] = charge
    if not fitting:
        return [], []
    others = [entry for path, entry in held.items() if path not in kept]
    excess = sum(entry.size for entry in others) - room
    evicted: list[str] = []
    for entry in sorted(others, key=lambda entry: entry.modified_at or _UNKNOWN_AGE):
        if excess <= 0:
            break
        evicted.append(entry.path)
        excess -= entry.size
    return evicted, fitting


class CopyTarget(NamedTuple):
    """Where a turn copies: the chat's session in the user's sandbox, and
    the turn's copy generation."""

    ref: HarnessSandboxRef
    sandbox: HarnessSandbox
    generation: int


class _SearchFile(NamedTuple):
    file_id: str
    path: str
    # The file record's size; None: not recorded.
    size: int | None
    updated_at: datetime
    document_ids: tuple[str, ...]


class TurnSearchFiles:
    """The search result files of one turn of a chat, which the root agent
    and its subagents share. `offer` runs on a search's thread and only
    counts and queues; the access check, the listing, the eviction and the
    writes run in the pod's copy slots."""

    def __init__(self, target: Callable[[], CopyTarget], user_id: UUID) -> None:
        """`target`: the turn's copy target, which the first offer of new
        files resolves. `user_id`: the chat's user, whose access the copy
        checks."""
        self._target = target
        self._user_id = user_id
        self._lock = threading.Lock()
        self._offered: dict[str, _SearchFile] = {}
        # By file store ID: the bytes that each offered file holds of the
        # turn's budget; MAX_TURN_SEARCH_FILES counts the entries.
        self._shares: dict[str, int] = {}
        self._bytes = 0
        # Offered files that no intake took yet, and whether an intake is
        # queued or runs; it takes them all.
        self._waiting: list[_SearchFile] = []
        self._intake_queued = False
        self._writing: dict[str, int] = {}

    def offer(self, files: Mapping[str, SearchResultFile]) -> dict[str, str]:
        """Offer the files of a search's shown results, by file store ID. The
        path, relative to the working directory, of each file that the turn
        copies: a file that it offered before, and a new one while the turn's
        budget lasts. A new file's copy starts in the background."""
        with self._lock:
            fresh = any(file_id not in self._offered for file_id in files)
        target: CopyTarget | None = None
        if fresh:
            try:
                target = self._target()
            except Exception:
                logger.exception("sandbox_search_files_no_sandbox")
        paths: dict[str, str] = {}
        new: list[_SearchFile] = []
        again = over_budget = 0
        with self._lock:
            for file_id, file in files.items():
                known = self._offered.get(file_id)
                if known is not None:
                    paths[file_id] = known.path
                    again += 1
                    continue
                if target is None:
                    continue
                if (
                    len(self._shares) >= MAX_TURN_SEARCH_FILES
                    or self._bytes + (file.size or 0) > MAX_TURN_SEARCH_BYTES
                ):
                    over_budget += 1
                    continue
                self._shares[file_id] = file.size or 0
                self._bytes += file.size or 0
                offered = _SearchFile(
                    file_id,
                    f"{SEARCH_FILES_DIR}/{search_file_name(file_id, file.title)}",
                    file.size,
                    file.updated_at,
                    file.document_ids,
                )
                self._offered[file_id] = offered
                paths[file_id] = offered.path
                new.append(offered)
            self._waiting.extend(new)
            start = bool(new) and not self._intake_queued
            if start:
                self._intake_queued = True
        if files:
            logger.info(
                "sandbox_search_files_offered new=%d again=%d over_budget=%d",
                len(new),
                again,
                over_budget,
            )
        if start and target is not None:
            self._start_intake(target)
        return paths

    def _start_intake(self, target: CopyTarget) -> None:
        pool = file_copy_pool()
        intake = [partial(self._intake, target, pool)]
        pool.intake.want(
            target.ref.sandbox_id, lambda: intake.pop() if intake else None
        )

    def _intake(self, target: CopyTarget, pool: FileCopyPool) -> None:
        """Take in the waiting files: check access, list attachments/search/,
        evict, and queue the writes of the files that are not in place. A file
        that the turn does not write gives its budget back, also when the
        intake fails. Files that an offer queues meanwhile get the next
        intake."""
        superseded = partial(
            _superseded,
            get_cache_backend(
                tenant_id=target.ref.tenant_id, operation_timeout_s=COPY_CACHE_SECONDS
            ),
            target.ref.session_id,
            target.generation,
        )
        with self._lock:
            batch, self._waiting = self._waiting, []
        released = {file.file_id for file in batch}
        try:
            if superseded() or pool.stopped.is_set():
                logger.info(
                    "sandbox_search_files_superseded session=%s files=%d",
                    target.ref.session_id,
                    len(batch),
                )
                return
            with get_session_with_current_tenant() as db_session:
                user = fetch_user_by_id(db_session, self._user_id)
                readable = (
                    set()
                    if user is None
                    else {
                        document.file_id
                        for document in get_accessible_documents_by_ids(
                            db_session,
                            list({d for file in batch for d in file.document_ids}),
                            user.email,
                            get_user_external_group_ids(db_session, user),
                            user_id=user.id,
                            prior_emails=user.prior_emails,
                        )
                    }
                )
            store = get_default_file_store()
            sized: list[tuple[_SearchFile, int]] = []
            for file in batch:
                if file.file_id not in readable:
                    continue
                size = file.size
                if size is None:
                    try:
                        size = store.get_file_size(file.file_id)
                    except Exception:
                        logger.warning(
                            "sandbox_search_file_size_failed file=%s",
                            file.file_id,
                            exc_info=True,
                        )
                    with self._lock:
                        # The record had no size: the limits apply to
                        # the real one.
                        if (
                            size is not None
                            and size <= SEARCH_FILE_MAX_BYTES
                            and self._bytes + size <= MAX_TURN_SEARCH_BYTES
                        ):
                            self._shares[file.file_id] = size
                            self._bytes += size
                        else:
                            size = None
                if size is not None:
                    sized.append((file, size))
            no_access = sum(file.file_id not in readable for file in batch)
            not_copied = len(batch) - no_access - len(sized)
            if not sized:
                logger.info(
                    "sandbox_search_files_intake session=%s in_place=0 "
                    "copying=0 not_copied=%d no_access=%d evicted=0",
                    target.ref.session_id,
                    not_copied,
                    no_access,
                )
                return
            files = target.sandbox.session_files(target.ref)
            # Before the listing: a write that ends while it runs is counted
            # here or listed there.
            with self._lock:
                protected = {file.path for file in self._offered.values()}
                writing = dict(self._writing)
            # None: unknown, so every file is written and none deleted.
            listing: FileListing | None = None
            try:
                listing = files.list_files(SEARCH_FILES_DIR, max_entries=MAX_LISTED)
            except Exception as error:
                logger.warning(
                    "sandbox_file_listing_failed sandbox=%s path=%s",
                    target.ref.sandbox_id,
                    SEARCH_FILES_DIR,
                    exc_info=True,
                )
                if no_response(error):
                    return
            held = {
                entry.path: entry
                for entry in (listing.entries if listing else [])
                if entry.type is not FileType.DIRECTORY
            }
            writes = [
                FileWrite(file.path, file.file_id, size)
                for file, size in sized
                if not in_place(held.get(file.path), size, updated_at=file.updated_at)
            ]
            placed = len(sized) - len(writes)
            evicted: list[str] = []
            if listing is not None and not listing.truncated:
                evicted, fitting = _evictions(held, writing, writes, protected)
                not_copied += len(writes) - len(fitting)
                writes = fitting
            for path in evicted:
                # The cache call can block; check the stop after it.
                if superseded() or pool.stopped.is_set():
                    writes = []
                    break
                try:
                    files.delete(path)
                except Exception:
                    logger.warning(
                        "sandbox_file_delete_failed sandbox=%s path=%s",
                        target.ref.sandbox_id,
                        path,
                        exc_info=True,
                    )
                    # The writes fit only if every eviction deletes its file.
                    return
            logger.info(
                "sandbox_search_files_intake session=%s in_place=%d "
                "copying=%d not_copied=%d no_access=%d evicted=%d",
                target.ref.session_id,
                placed,
                len(writes),
                not_copied,
                no_access,
                len(evicted),
            )
            if writes:
                with self._lock:
                    self._writing.update((write.path, write.size) for write in writes)
                released -= {write.file_id for write in writes}
                FileWrites(target.ref, pool, files, writes, superseded, self._written)
        except Exception:
            logger.exception(
                "sandbox_search_files_failed session=%s", target.ref.session_id
            )
        finally:
            with self._lock:
                for file_id in released:
                    self._bytes -= self._shares.pop(file_id, 0)
                restart = bool(self._waiting) and not pool.stopped.is_set()
                self._intake_queued = restart
            if restart:
                self._start_intake(target)

    def _written(self, files: Sequence[FileWrite], failure: CopyFailure | None) -> None:
        with self._lock:
            for file in files:
                self._writing.pop(file.path, None)
                if failure is not None:
                    self._bytes -= self._shares.pop(file.file_id, 0)
        for file in files:
            if failure is None:
                logger.info("sandbox_search_file_copied path=%s", file.path)
            else:
                logger.warning(
                    "sandbox_search_file_not_copied path=%s reason=%r",
                    file.path,
                    failure.reason,
                )


class TurnToolFiles:
    """The files that tools returned in one turn of a chat, which the root
    agent and its subagents share. `offer` only queues; the listing and the
    writes run in the pod's copy slots."""

    def __init__(self, target: Callable[[], CopyTarget]) -> None:
        """`target`: the turn's copy target, which the first offer of new
        files resolves."""
        self._target = target
        self._lock = threading.Lock()
        self._offered: set[str] = set()
        # Offered files that no intake took yet, and whether an intake is
        # queued or runs; it takes them all.
        self._waiting: list[VmChatFile] = []
        self._intake_queued = False

    def offer(self, files: Sequence[ToolResultFile]) -> None:
        """Copy each file that the turn did not offer before into
        attachments/tools/, in the background."""
        with self._lock:
            new = {
                file.file_id: VmChatFile(
                    file_id=file.file_id,
                    path=f"{TOOL_FILES_DIR}/{chat_file_name(file.file_id, file.name)}",
                )
                for file in files
                if file.file_id not in self._offered
            }
            self._offered.update(new)
            self._waiting.extend(new.values())
            start = bool(new) and not self._intake_queued
            self._intake_queued = self._intake_queued or start
        if not start:
            return
        try:
            target = self._target()
        except Exception:
            logger.exception("sandbox_tool_files_no_sandbox")
            with self._lock:
                self._waiting = []
                self._intake_queued = False
            return
        self._start_intake(target)

    def _start_intake(self, target: CopyTarget) -> None:
        pool = file_copy_pool()
        intake = [partial(self._intake, target, pool)]
        pool.intake.want(
            target.ref.sandbox_id, lambda: intake.pop() if intake else None
        )

    def _intake(self, target: CopyTarget, pool: FileCopyPool) -> None:
        """Take in the waiting files: list attachments/tools/ and queue the
        writes of the files that are not in place. Files that an offer queues
        meanwhile get the next intake."""
        superseded = partial(
            _superseded,
            get_cache_backend(
                tenant_id=target.ref.tenant_id, operation_timeout_s=COPY_CACHE_SECONDS
            ),
            target.ref.session_id,
            target.generation,
        )
        with self._lock:
            batch, self._waiting = self._waiting, []
        try:
            if superseded() or pool.stopped.is_set():
                return
            with get_session_with_current_tenant() as db_session:
                sizes = {
                    record.file_id: record.file_size
                    for record in get_filerecords_by_file_ids(
                        [file.file_id for file in batch], db_session
                    )
                    if record.file_size is not None
                    and record.file_size != FILE_SIZE_MISSING_SENTINEL
                }
            files = target.sandbox.session_files(target.ref)
            held: dict[str, FileEntry] = {}
            try:
                held = {
                    entry.path: entry
                    for entry in files.list_files(
                        TOOL_FILES_DIR, max_entries=MAX_LISTED
                    ).entries
                }
            except Exception as error:
                # An unknown listing writes every file.
                logger.warning(
                    "sandbox_file_listing_failed sandbox=%s path=%s",
                    target.ref.sandbox_id,
                    TOOL_FILES_DIR,
                    exc_info=True,
                )
                if no_response(error):
                    return
            writes = [
                FileWrite(file.path, file.file_id, sizes[file.file_id])
                for file in batch
                if file.file_id in sizes
                and not in_place(held.get(file.path), sizes[file.file_id])
            ]
            logger.info(
                "sandbox_tool_files_intake session=%s offered=%d copying=%d",
                target.ref.session_id,
                len(batch),
                len(writes),
            )
            if writes:
                FileWrites(target.ref, pool, files, writes, superseded, self._written)
        except Exception:
            logger.exception(
                "sandbox_tool_files_failed session=%s", target.ref.session_id
            )
        finally:
            with self._lock:
                restart = bool(self._waiting) and not pool.stopped.is_set()
                self._intake_queued = restart
            if restart:
                self._start_intake(target)

    def _written(self, files: Sequence[FileWrite], failure: CopyFailure | None) -> None:
        for file in files:
            if failure is None:
                logger.info("sandbox_tool_file_copied path=%s", file.path)
            else:
                logger.warning(
                    "sandbox_tool_file_not_copied path=%s reason=%r",
                    file.path,
                    failure.reason,
                )
