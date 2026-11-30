"""Runs the Python tool's code in the user's harness sandbox
(`server/features/build/sandbox/harness_base.py:HarnessSandbox`), on
Firecracker or the container backend.

Each run gets a fresh directory under the chat's tool-results directory, so a
session purge deletes what a failed run leaves:
- `workspace/`: the working directory, with the staged chat files, and a
  link to the chat's file copies (`attachments/`) in its session directory.
- `code.py`, `runner.py`, `stderr`, `manifest.json`: outside the workspace,
  so they never come back as generated files.

The run matches the Code Interpreter: the last bare expression prints its
value, stderr is separate from stdout, `timeout_ms` ends the code, and new or
changed workspace files come back as chat files. The run directory is deleted
at the end.
"""

import hashlib
import json
import posixpath
import shlex
import time
from collections.abc import Generator
from contextlib import closing
from uuid import UUID, uuid4

from pydantic import ValidationError

from onyx.agents.tools import ToolInvocation, ToolProgress
from onyx.file_store.utils import (
    build_full_frontend_file_url,
    chat_output_file_type,
    save_chat_output_file,
)
from onyx.server.features.build.sandbox.exec_output import (
    EXEC_MAX_YIELD_MS,
    POLL_MAX_YIELD_MS,
)
from onyx.server.features.build.sandbox.harness_base import (
    CHAT_FILES_DIR,
    INTERRUPT_CHAR,
    HarnessSandbox,
    HarnessSandboxError,
    collect_exec_result,
    session_tool_results,
)
from onyx.server.features.build.sandbox.models import (
    ExecCommandResult,
    ExecEvent,
    HarnessSandboxRef,
    session_workspace,
)
from onyx.tools.models import PythonExecutionDelta, PythonExecutionFile
from onyx.tools.tool_implementations.python.models import (
    SandboxManifest,
    SandboxPythonRun,
    StagedFile,
)
from onyx.tools.tool_implementations.utils import cut_middle
from onyx.utils.logger import setup_logger

logger = setup_logger()

# `timeout` sends TERM at the limit and KILL this many seconds later.
_KILL_AFTER_SECONDS = 5
# Exit codes of `timeout` when it ended the code.
_TIMEOUT_EXIT_CODES = frozenset({124, 137})
# Time past the kill for the manifest step and the daemon's answer.
_GRACE_SECONDS = 30.0
# Generated files that one run returns, and the size of each.
MAX_GENERATED_FILES = 50
MAX_GENERATED_FILE_BYTES = 100 << 20
# Workspace entries that the manifest lists.
_MANIFEST_MAX_ENTRIES = 1000
_MANIFEST_MAX_BYTES = 1 << 20

# Runs the code with the Code Interpreter's last-line-interactive mode, and
# with `--manifest`, lists the workspace's regular files as JSON.
_RUNNER = """\
import ast
import hashlib
import json
import os
import sys
import types


def run(path):
    with open(path, encoding="utf-8") as f:
        source = f.read()
    tree = ast.parse(source, filename="<stdin>")
    body = tree.body
    last = body[-1] if body and isinstance(body[-1], ast.Expr) else None
    if last is not None:
        body = body[:-1]
    sys.argv = [""]
    # As `python -c`: the working directory comes first, so staged modules import.
    sys.path[0] = os.getcwd()
    # The code's own module is __main__, so pickle finds its classes.
    module = types.ModuleType("__main__")
    module.__builtins__ = __builtins__
    sys.modules["__main__"] = module
    scope = module.__dict__
    exec(compile(ast.Module(body=body, type_ignores=[]), "<stdin>", "exec"), scope)
    if last is not None:
        single = ast.Interactive(body=[last])
        ast.fix_missing_locations(single)
        exec(compile(single, "<stdin>", "single"), scope)


def manifest(root, max_entries, max_hash_bytes):
    entries = []
    truncated = False
    skipped = 0

    def unreadable(_error):
        nonlocal skipped
        skipped += 1

    for directory, dirs, files in os.walk(root, onerror=unreadable):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(directory, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            if len(entries) >= max_entries:
                truncated = True
                break
            digest = hashlib.sha256()
            try:
                size = os.path.getsize(path)
                # A file over the limit is never returned: no hash.
                if size <= max_hash_bytes:
                    with open(path, "rb") as f:
                        for block in iter(lambda: f.read(1 << 20), b""):
                            digest.update(block)
            except OSError:
                skipped += 1
                continue
            entries.append(
                {
                    "path": os.path.relpath(path, root),
                    "size": size,
                    "sha256": digest.hexdigest() if size <= max_hash_bytes else "",
                }
            )
        if truncated:
            break
    json.dump(
        {"entries": entries, "truncated": truncated, "skipped": skipped}, sys.stdout
    )


def reap(run_id):
    # Ends the processes that the code left (they carry its run ID), so they
    # release the stderr pipe and stop writing.
    marker = f"ONYX_PYTHON_RUN={run_id}".encode()
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            with open(f"/proc/{pid}/environ", "rb") as f:
                if marker in f.read().split(b"\\0"):
                    os.kill(int(pid), 9)
        except OSError:
            pass


def cap(path, max_bytes):
    # Keeps the head and the tail (the traceback) of stdin while the code
    # runs, so a noisy script cannot fill the sandbox's /tmp.
    half = max_bytes // 2
    head = b""
    tail = bytearray()
    total = 0
    source = sys.stdin.buffer
    for block in iter(lambda: source.read1(1 << 16), b""):
        total += len(block)
        if len(head) < half:
            room = half - len(head)
            head += block[:room]
            block = block[room:]
        tail += block
        if len(tail) > half:
            del tail[: len(tail) - half]
    with open(path, "wb") as f:
        f.write(head)
        if total > len(head) + len(tail):
            f.write(b"\\n[stderr cut]\\n")
        f.write(bytes(tail))


if sys.argv[1] == "--manifest":
    manifest(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
elif sys.argv[1] == "--reap":
    reap(sys.argv[2])
elif sys.argv[1] == "--cap":
    cap(sys.argv[2], int(sys.argv[3]))
else:
    run(sys.argv[1])
"""


class _Output:
    """The stdout of the run's exec calls: the first and the last
    `max_chars`, and how many characters fell between them. `streamed`
    counts the live output."""

    def __init__(self, max_chars: int) -> None:
        self._max_chars = max_chars
        self.head = ""
        self.tail = ""
        self.omitted = 0
        self.streamed = 0
        # Output was left out: later text goes to the tail.
        self._gap = False

    def add_call(self, result: ExecCommandResult) -> None:
        """The output that one exec call kept: its head, the characters its
        byte cap left out, and its tail."""
        self.add(result.head)
        if result.omitted_chars:
            self.omitted += result.omitted_chars
            self._gap = True
        self.add(result.tail)

    def add(self, text: str) -> None:
        room = 0 if self._gap else self._max_chars - len(self.head)
        if room > 0:
            self.head += text[:room]
            text = text[room:]
        if not text:
            return
        self.tail += text
        if len(self.tail) > self._max_chars:
            self.omitted += len(self.tail) - self._max_chars
            self.tail = self.tail[-self._max_chars :]

    def text(self) -> str:
        return cut_middle(
            self.head, self.tail, self._max_chars, omitted=self.omitted, label="stdout"
        )


def run_directory(session_id: UUID, run_id: str) -> str:
    return f"{session_tool_results(session_id)}/python/{run_id}"


def _command(
    run_dir: str,
    workspace: str,
    attachments: str,
    timeout_seconds: int,
    stderr_max_bytes: int,
) -> str:
    q = shlex.quote
    runner = q(f"{run_dir}/runner.py")
    stderr = q(f"{run_dir}/stderr")
    link = q(f"{workspace}/{CHAT_FILES_DIR}")
    run_id = q(posixpath.basename(run_dir))
    return (
        f"mkdir -p {q(workspace)} && cd {q(workspace)} && "
        # The chat's file copies, at the relative path that the sandbox tools
        # name. The manifest does not follow the link.
        f"{{ [ -e {link} ] || ln -s {q(attachments)} {link}; }} && "
        # stdout stays on fd 1; stderr goes through the cap while the code
        # runs. --foreground keeps Python in the command's process group,
        # which a Stop kills. No bytecode: an imported attachment leaves no
        # __pycache__ output.
        f"{{ {{ s=$SECONDS; "
        f"MPLBACKEND=Agg PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 "
        f"ONYX_PYTHON_RUN={run_id} "
        f"timeout --foreground --kill-after={_KILL_AFTER_SECONDS} "
        f"{timeout_seconds} python3 {runner} {q(f'{run_dir}/code.py')} "
        f"2>&1 1>&3 3>&- < /dev/null; rc=$?; "
        # A timeout, not the code's own exit code: the run lasted the limit.
        f"if [ $((SECONDS - s)) -ge {timeout_seconds} ]; then "
        f"case $rc in {'|'.join(map(str, sorted(_TIMEOUT_EXIT_CODES)))}) echo 1 > {q(f'{run_dir}/timed_out')};; esac; fi; "
        f"echo $rc > {q(f'{run_dir}/rc')}; "
        # Processes that the code left end with it.
        f"python3 {runner} --reap {run_id} > /dev/null 2>&1 3>&-; }} | "
        f"python3 {runner} --cap {stderr} {stderr_max_bytes}; }} 3>&1; "
        f"rc=$(cat {q(f'{run_dir}/rc')} 2> /dev/null || echo 1); "
        f"timeout --foreground --kill-after={_KILL_AFTER_SECONDS} {int(_GRACE_SECONDS)} "
        f"python3 {runner} --manifest {q(workspace)} {_MANIFEST_MAX_ENTRIES} "
        f"{MAX_GENERATED_FILE_BYTES} "
        f"> {q(f'{run_dir}/manifest.json')} 2> /dev/null; exit $rc"
    )


def _drain(
    events: Generator[ExecEvent],
    invocation: ToolInvocation,
    output: _Output,
    max_streamed: int,
) -> ExecCommandResult:
    result: ExecCommandResult | None = None
    # Closed at once when the progress callback raises for a Stop, so the
    # client kills the command before the call ends.
    with closing(events):
        for event in events:
            if isinstance(event, ExecCommandResult):
                result = event
                continue
            text = event.text[: max(max_streamed - output.streamed, 0)]
            output.streamed += len(text)
            if text:
                invocation.update(
                    ToolProgress(details=PythonExecutionDelta(stdout=text, stderr=""))
                )
    if result is None:
        raise RuntimeError("The exec stream ended without a result")
    # The result keeps the call's output, also what live output skipped.
    output.add_call(result)
    return result


def _read_text(
    sandbox: HarnessSandbox, ref: HarnessSandboxRef, path: str, max_bytes: int
) -> str:
    try:
        data = sandbox.read_file(ref, path, max_bytes=max_bytes)
    except Exception:
        logger.warning("python_sandbox_read_failed path=%s", path, exc_info=True)
        return ""
    return data.decode("utf-8", errors="replace")


def _read_manifest(
    sandbox: HarnessSandbox, ref: HarnessSandboxRef, run_dir: str
) -> SandboxManifest | None:
    raw = _read_text(sandbox, ref, f"{run_dir}/manifest.json", _MANIFEST_MAX_BYTES)
    if not raw:
        return None
    try:
        return SandboxManifest.model_validate(json.loads(raw))
    except (ValueError, ValidationError):
        logger.warning("python_sandbox_manifest_invalid")
        return None


def _collect_generated_files(
    sandbox: HarnessSandbox,
    ref: HarnessSandboxRef,
    workspace: str,
    staged_hashes: dict[str, str],
    staged_sizes: dict[str, int],
    chat_session_id: UUID,
) -> tuple[list[PythonExecutionFile], str | None]:
    """Save the new and changed workspace files as chat files."""
    manifest = _read_manifest(sandbox, ref, posixpath.dirname(workspace))
    if manifest is None:
        return [], "The files that the code wrote could not be listed or returned."
    changed = [
        entry
        for entry in manifest.entries
        if staged_hashes.get(entry.path) != entry.sha256
        # An input over the hash limit counts as unchanged at its size.
        and not (entry.sha256 == "" and staged_sizes.get(entry.path) == entry.size)
    ]
    files: list[PythonExecutionFile] = []
    skipped = 0
    for entry in changed:
        if len(files) >= MAX_GENERATED_FILES or entry.size > MAX_GENERATED_FILE_BYTES:
            skipped += 1
            continue
        try:
            content = sandbox.read_file(
                ref,
                f"{workspace}/{entry.path}",
                max_bytes=MAX_GENERATED_FILE_BYTES,
            )
            filename = posixpath.basename(entry.path)
            file_id = save_chat_output_file(
                content,
                display_name=filename,
                file_type=chat_output_file_type(filename),
                chat_session_id=chat_session_id,
            )
        except Exception as e:
            skipped += 1
            logger.error(
                "Failed to handle generated file %s: %s",
                entry.path,
                type(e).__name__,
            )
            continue
        files.append(
            PythonExecutionFile(
                filename=filename, file_link=build_full_frontend_file_url(file_id)
            )
        )
    notice = None
    if skipped or manifest.truncated or manifest.skipped:
        notice = (
            f"Some generated files were not returned: they could not be read, "
            f"or they are over the limit of {MAX_GENERATED_FILES} files of up to "
            f"{MAX_GENERATED_FILE_BYTES} bytes each per execution."
        )
    return files, notice


def _remove(sandbox: HarnessSandbox, ref: HarnessSandboxRef, run_dir: str) -> None:
    try:
        collect_exec_result(
            sandbox.exec_command(
                ref, f"rm -rf {shlex.quote(run_dir)}", yield_time_ms=EXEC_MAX_YIELD_MS
            )
        )
    except Exception:
        # The session purge, or the sandbox stop, deletes it later.
        logger.warning("python_sandbox_cleanup_failed dir=%s", run_dir, exc_info=True)


def run_python_in_sandbox(
    sandbox: HarnessSandbox,
    ref: HarnessSandboxRef,
    *,
    code: str,
    files: list[StagedFile],
    invocation: ToolInvocation,
    timeout_ms: int,
    max_output_chars: int,
) -> SandboxPythonRun:
    """Run `code` with `files` in its working directory, in the session
    `ref` names. Sandbox errors raise; a Stop raises AgentCancelled and kills
    the code."""
    run_dir = run_directory(ref.session_id, uuid4().hex)
    workspace = f"{run_dir}/workspace"
    try:
        sandbox.write_file(ref, f"{run_dir}/runner.py", _RUNNER.encode())
        sandbox.write_file(ref, f"{run_dir}/code.py", code.encode())
        staged_hashes: dict[str, str] = {}
        staged_sizes: dict[str, int] = {}
        for staged in files:
            sandbox.write_file(ref, f"{workspace}/{staged.name}", staged.content)
            staged_hashes[staged.name] = hashlib.sha256(staged.content).hexdigest()
            staged_sizes[staged.name] = len(staged.content)

        timeout_seconds = max(1, -(-timeout_ms // 1000))
        until = (
            # The code's limit, then the manifest's, each with its kill delay.
            time.monotonic()
            + timeout_seconds
            + 2 * (_KILL_AFTER_SECONDS + _GRACE_SECONDS)
        )
        stderr_max_bytes = max_output_chars * 4
        output = _Output(max_output_chars)
        result = _drain(
            sandbox.exec_command(
                ref,
                _command(
                    run_dir,
                    workspace,
                    f"{session_workspace(ref.session_id)}/{CHAT_FILES_DIR}",
                    timeout_seconds,
                    stderr_max_bytes,
                ),
                yield_time_ms=EXEC_MAX_YIELD_MS,
            ),
            invocation,
            output,
            max_output_chars,
        )
        killed = False
        while result.session_id is not None:
            remaining_ms = int((until - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                # `timeout` did not end it (for example a stuck manifest).
                result = _drain(
                    sandbox.write_stdin(ref, result.session_id, INTERRUPT_CHAR),
                    invocation,
                    output,
                    max_output_chars,
                )
                killed = True
                break
            result = _drain(
                sandbox.write_stdin(
                    ref,
                    result.session_id,
                    yield_time_ms=min(remaining_ms, POLL_MAX_YIELD_MS),
                ),
                invocation,
                output,
                max_output_chars,
            )

        if result.session_id is not None:
            # Never report a run as ended while its command can still write.
            raise HarnessSandboxError(
                "The Python run did not stop after its time limit."
            )

        stderr = _read_text(sandbox, ref, f"{run_dir}/stderr", stderr_max_bytes + 1024)
        generated, notice = _collect_generated_files(
            sandbox, ref, workspace, staged_hashes, staged_sizes, ref.session_id
        )
        timed_out = killed or (
            _read_text(sandbox, ref, f"{run_dir}/timed_out", 16).strip() == "1"
        )
        if timed_out:
            stderr += f"\nExecution timed out after {timeout_seconds} seconds."
        stderr = cut_middle(stderr, "", max_output_chars, label="stderr")
        if stderr:
            # stderr goes to a file, so it streams once, at the end: the
            # renderer keeps only live output once stdout streamed.
            invocation.update(
                ToolProgress(details=PythonExecutionDelta(stdout="", stderr=stderr))
            )
        return SandboxPythonRun(
            stdout=output.text(),
            stderr=stderr,
            exit_code=result.exit_code,
            timed_out=timed_out,
            generated_files=generated,
            notice=notice,
        )
    finally:
        _remove(sandbox, ref, run_dir)
