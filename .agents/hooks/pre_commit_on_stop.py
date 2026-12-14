#!/usr/bin/env python3
"""Turn hooks for coding agents (Claude Code and Codex).

On `UserPromptSubmit` the hook names the turn in a file that every worktree of
the repository shares, and records HEAD, the HEAD reflog and every dirty file of
the session's checkout. On `PreToolUse` of an edit tool, when the file is in
another worktree, it makes the same record there, before the edit. That record
counts the commits since the turn started, from the reflog's times, and leaves
out of the starting state the dirty files changed since the turn started, so
shell edits made earlier in the turn are checked too. On `PostToolUse`, after the
edit succeeds, it writes each edited file to a log of the session's turn in the
checkout that holds the file. The session can change its working directory to
another worktree during the turn.

On `Stop` the hook checks each checkout where this turn's edit tools changed a
file, and no other checkout. A session that starts in the main checkout and works
in a worktree gets its worktree checked, and other sessions' work in the main
checkout is left alone. In a checked checkout, it compares against the record, so
it only looks at the files this turn changed (edited, created or committed), shell
commands included, never scratch files or older edits. It skips the files that
another session's edit tools changed during this turn, unless this session's edit
tools changed them too.

For the files of the turn it:

- runs the pre-commit hooks with prek;
- when the feature map has `stale_docs.py`, builds an editing brief: the parts of
  the feature-map documents that cite the changed code, and the questions that
  decide whether they need an edit. `stale_docs.py` prints nothing when no part
  cites the code and every changed file is mapped, so ownership alone never blocks.
  It measures each change from the HEAD of the turn's start, so edits the turn
  committed count too. A file that was already dirty is measured from its content
  at the turn's start, stored as a git blob, so edits made before the turn do not
  count.

Each checkout is checked on its own, so an error in one does not stop the
others. All checkouts share one time budget that ends before the client's
timeout. A hook failure exits with code 2 and prints to stderr, with the brief
after it. A brief alone blocks the stop once with `{"decision": "block", "reason": ...}`,
so the model reads it; Claude Code and Codex both accept that output. The next stop
(`stop_hook_active`) runs the hooks once more, so the edits the brief led to are
checked too. Any later stop in the turn is let through, so nothing loops, and
`stale_docs.py --session` names each section or key of a document once per
session. Without a record for the session, the stop does nothing.
"""

import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from agent_hook_io import edited_files

_BLOCK = 2
_TIMEOUT_SECONDS = 540
# The clients stop the hook after 600 seconds; the rest is time to report.
_STOP_BUDGET_SECONDS = 570
_MIN_CHECK_SECONDS = 20
_MAX_OUTPUT_LINES = 80
_REMINDER_TIMEOUT_SECONDS = 60
_STALE_DOCS = Path(".agents/feature-map/stale_docs.py")
_EDITS_KEPT_SECONDS = 24 * 60 * 60


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout


def _git_path(repo: Path, *args: str) -> Path:
    """A path Git prints, without the newline that ends Git's output."""
    return Path(_git(repo, *args).removesuffix("\n"))


def _git_paths(repo: Path, *args: str) -> set[str]:
    # -z keeps paths with non-ASCII characters unquoted.
    return {path for path in _git(repo, *args, "-z").split("\0") if path}


def _dirty_files(repo: Path) -> set[str]:
    """Uncommitted changes, including deletions and untracked files."""
    return _git_paths(repo, "diff", "--name-only", "HEAD") | _git_paths(
        repo, "ls-files", "--others", "--exclude-standard"
    )


def _digests(repo: Path, files: list[str]) -> dict[str, str]:
    """Content hash per file; an empty string for a file that does not exist."""
    return {
        path: (
            hashlib.sha256((repo / path).read_bytes()).hexdigest()
            if (repo / path).is_file()
            else ""
        )
        for path in files
    }


def _blobs(repo: Path, files: list[str]) -> dict[str, str]:
    """Store each file's content as a git blob; an empty id for a missing file.

    Paths go as arguments, which need no quoting, so any file name works. A
    failure leaves the files without a blob, and the brief then compares them
    with the turn's starting commit.
    """
    present = [path for path in files if (repo / path).is_file()]
    blobs = dict.fromkeys(files, "")
    if not present:
        return blobs
    try:
        ids = subprocess.run(
            ["git", "hash-object", "-w", "--no-filters", "--", *present],
            cwd=repo,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
    except (subprocess.CalledProcessError, OSError):
        return {path: blob for path, blob in blobs.items() if path not in present}
    blobs.update(zip(present, ids, strict=True))
    return blobs


def _snapshot_path(repo: Path, session: str) -> Path:
    git_dir = _git_path(repo, "rev-parse", "--absolute-git-dir")
    return git_dir / "agent-turns" / f"{re.sub(r'[^A-Za-z0-9_-]', '_', session)}.json"


def _edits_path(repo: Path, session: str) -> Path:
    return _snapshot_path(repo, session).with_suffix(".edits")


def _toplevel(directory: Path) -> Path:
    return _git_path(directory, "rev-parse", "--show-toplevel").resolve()


def _common_dir(repo: Path) -> Path:
    return _git_path(
        repo, "rev-parse", "--path-format=absolute", "--git-common-dir"
    ).resolve()


def _repo_of(path: Path) -> Path | None:
    """The checkout that holds `path`; None outside a Git checkout."""
    directory = path.parent
    while not directory.is_dir():
        directory = directory.parent
    try:
        return _toplevel(directory)
    except subprocess.CalledProcessError:
        return None


def _worktrees(repo: Path) -> list[Path]:
    # -z keeps paths with newlines whole.
    return [
        Path(field.removeprefix("worktree ")).resolve()
        for field in _git(repo, "worktree", "list", "--porcelain", "-z").split("\0")
        if field.startswith("worktree ")
    ]


def _turn_path(repo: Path, session: str) -> Path:
    """The file that names the session's turn, shared by every worktree."""
    name = re.sub(r"[^A-Za-z0-9_-]", "_", session)
    return _common_dir(repo) / "agent-turns" / f"{name}.turn"


def _read_turn(repo: Path, session: str) -> dict[str, Any] | None:
    try:
        turn = json.loads(_turn_path(repo, session).read_text())
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(turn, dict) or not isinstance(turn.get("turn"), (int, float)):
        return None
    return turn


def _start_turn(repo: Path, session: str) -> None:
    path = _turn_path(repo, session)
    path.parent.mkdir(exist_ok=True)
    started_at = time.time()
    path.write_text(json.dumps({"turn": started_at}))
    _record_turn_start(repo, session, started_at, mid_turn=False)


def _set_recheck(repo: Path, session: str, recheck: bool) -> None:
    """Mark whether the next stop of the turn runs the hooks again."""
    turn = _read_turn(repo, session)
    if turn is not None and turn.get("recheck", False) != recheck:
        turn["recheck"] = recheck
        _turn_path(repo, session).write_text(json.dumps(turn))


def _tool_checkouts(repo: Path, payload: dict[str, Any]) -> list[tuple[Path, Path]]:
    """(checkout, absolute path) for each file the tool call writes or deletes,
    when the checkout is `repo` or another worktree of its repository."""
    common = _common_dir(repo)
    found = []
    for path, _ in edited_files(payload, include_deleted=True):
        try:
            target = _repo_of(path)
            if target is not None and _common_dir(target) == common:
                found.append((target, path))
        except (subprocess.CalledProcessError, OSError):
            continue
    return found


def _record_worktree_starts(repo: Path, session: str, payload: dict[str, Any]) -> None:
    """Before an edit, record each edited worktree's state for this turn once.

    A lock makes parallel first edits wait for one record, so no edit lands
    before the record and becomes part of the starting state.
    """
    turn = _read_turn(repo, session)
    if turn is None:
        return
    for target in {target for target, _ in _tool_checkouts(repo, payload)}:
        lock_path = _snapshot_path(target, session).with_suffix(".lock")
        lock_path.parent.mkdir(exist_ok=True)
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            start = _read_turn_start(target, session)
            if start is None or start.get("turn") != turn["turn"]:
                _record_turn_start(target, session, turn["turn"], mid_turn=True)


def _record_edits(repo: Path, session: str, payload: dict[str, Any]) -> None:
    """After an edit succeeds, append a line per file: the time, a tab, the path.

    The line goes to the log of the checkout that holds the file. Each call writes
    its lines at once in append mode, so the lines of parallel tool calls do not
    mix.
    """
    if _read_turn(repo, session) is None:
        return
    lines: dict[Path, list[str]] = {}
    for target, path in _tool_checkouts(repo, payload):
        relative = path.relative_to(target).as_posix()
        lines.setdefault(target, []).append(f"{time.time()}\t{relative}\n")
    for target, entries in lines.items():
        log_path = _edits_path(target, session)
        log_path.parent.mkdir(exist_ok=True)
        with log_path.open("a") as log:
            log.write("".join(entries))


def _prune_edits(repo: Path, session: str) -> None:
    """Drop the session's log lines older than a day.

    Newer lines stay after the session's turn ends, because the turn of another
    session that started earlier still reads them.
    """
    log = _edits_path(repo, session)
    try:
        lines = log.read_text().splitlines(keepends=True)
    except OSError:
        return
    cutoff = time.time() - _EDITS_KEPT_SECONDS
    kept = []
    for line in lines:
        try:
            if float(line.partition("\t")[0]) >= cutoff:
                kept.append(line)
        except ValueError:
            continue
    if len(kept) < len(lines):
        # Another session's stop reads the log, so it never sees a partial file.
        pruned = log.with_suffix(".edits.tmp")
        pruned.write_text("".join(kept))
        pruned.replace(log)


def _tool_edits(log: Path, since: float) -> set[str]:
    """Files the log names with an edit at or after `since`."""
    try:
        text = log.read_text()
    except OSError:
        return set()
    files = set()
    for line in text.splitlines():
        stamp, separator, path = line.partition("\t")
        try:
            if separator and float(stamp) >= since:
                files.add(path)
        except ValueError:
            continue
    return files


def _other_sessions_edits(repo: Path, session: str, since: float) -> set[str]:
    """Files the edit tools of other sessions changed at or after `since`."""
    own = _edits_path(repo, session)
    return {
        path
        for log in own.parent.glob("*.edits")
        if log != own
        for path in _tool_edits(log, since)
    }


def _head_reflog(repo: Path) -> bytes:
    path = _git_path(repo, "rev-parse", "--git-path", "logs/HEAD")
    try:
        return (repo / path).read_bytes()
    except FileNotFoundError:
        return b""


def _automatic_merge(repo: Path, *merge_args: str) -> str | None:
    """Tree of Git's automatic merge, with conflict markers where it conflicts."""
    result = subprocess.run(
        ["git", "merge-tree", "--write-tree", *merge_args],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    # Exit code 1 means the automatic merge had conflicts; the tree still exists.
    if result.returncode not in (0, 1) or not result.stdout:
        return None
    return result.stdout.split()[0]


def _merge_resolution_files(repo: Path, merge: str) -> set[str]:
    """Files a merge commit changed beyond Git's automatic merge of its parents."""
    first, *others = _git(repo, "rev-list", "--parents", "-n", "1", merge).split()[1:]
    combined = first
    for index, parent in enumerate(others, start=1):
        tree = _automatic_merge(repo, "--allow-unrelated-histories", combined, parent)
        if tree is None:
            return _git_paths(repo, "diff", "--name-only", first, merge)
        # An octopus merge folds each parent into the result of the ones before.
        combined = (
            tree
            if index == len(others)
            else _git(
                repo, "commit-tree", tree, "-p", combined, "-p", parent, "-m", "merge"
            ).strip()
        )
    return _git_paths(repo, "diff", "--name-only", combined, merge) if others else set()


def _committed_files(repo: Path, offset: int, digest: str) -> set[str]:
    """Read local commits and conflict resolutions, not imported branch updates."""
    log = _head_reflog(repo)
    if hashlib.sha256(log[:offset]).hexdigest() != digest:
        return set()  # The reflog was expired or rewritten during the turn.
    files: set[str] = set()
    for entry in log[offset:].decode("utf-8", errors="replace").splitlines():
        refs, separator, action = entry.partition("\t")
        if not separator:
            continue
        before, after = refs.split()[:2]
        if action.startswith("commit (merge):"):
            files |= _merge_resolution_files(repo, after)
        elif action.startswith(
            (
                "commit:",
                "commit (amend):",
                "commit (cherry-pick):",
                "cherry-pick:",
                "revert:",
                # A conflict resolved during a rebase; clean picks are skipped.
                "rebase (continue):",
            )
        ):
            files |= _git_paths(repo, "diff", "--name-only", before, after)
    return files


def _head(repo: Path) -> str | None:
    """The HEAD commit; None in a repository with no commits."""
    result = subprocess.run(
        ["git", "rev-parse", "-q", "--verify", "HEAD^{commit}"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() or None


def _reflog_since(reflog: bytes, since: float) -> tuple[int, str | None]:
    """The offset of the first reflog entry at or after `since`, and HEAD before it.

    Reflog times have whole seconds, so an entry from the second the turn started
    counts as part of the turn.
    """
    offset = 0
    for line in reflog.splitlines(keepends=True):
        refs = line.split(b"\t", 1)[0].split()
        try:
            stamp = int(refs[-2])
        except (IndexError, ValueError):
            offset += len(line)
            continue
        if stamp >= int(since):
            before = refs[0].decode()
            if set(before) != {"0"}:
                return offset, before
            # A new worktree starts at the commit it checked out; a new
            # repository's first commit has no HEAD before it.
            action = line.split(b"\t", 1)[-1]
            return offset, None if action.startswith(b"commit") else refs[1].decode()
        offset += len(line)
    return offset, None


def _modified_since(path: Path, since: float) -> bool:
    try:
        return path.stat().st_mtime >= since
    except OSError:
        return False


def _record_turn_start(repo: Path, session: str, turn: float, mid_turn: bool) -> None:
    """Record the checkout's state at the start of `turn`.

    A record made `mid_turn` rebuilds that state: it starts at the turn's first
    reflog entry, and a dirty file changed since the turn started is left out, so
    it counts as changed by the turn. A file dirty before the turn is then measured
    from the turn's HEAD in the brief.
    """
    snapshot = _snapshot_path(repo, session)
    snapshot.parent.mkdir(exist_ok=True)
    reflog = _head_reflog(repo)
    dirty = sorted(_dirty_files(repo))
    head = _head(repo)
    offset = len(reflog)
    if mid_turn:
        dirty = [path for path in dirty if not _modified_since(repo / path, turn)]
        offset, before = _reflog_since(reflog, turn)
        if offset < len(reflog):
            head = before
    _prune_edits(repo, session)
    snapshot.write_text(
        json.dumps(
            {
                "turn": turn,
                "started_at": turn,
                "head": head,
                "reflog_offset": offset,
                "reflog_digest": hashlib.sha256(reflog[:offset]).hexdigest(),
                "files": _digests(repo, dirty),
                # The content before the turn, so the brief skips older edits.
                "blobs": _blobs(repo, dirty),
            }
        )
    )


def _read_turn_start(repo: Path, session: str) -> dict[str, Any] | None:
    try:
        start = json.loads(_snapshot_path(repo, session).read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return start if isinstance(start, dict) else None


def _turn_changes(repo: Path, session: str) -> set[str] | None:
    """Files the turn edited, created, deleted or committed; None without a record."""
    start = _read_turn_start(repo, session)
    if start is None:
        return None
    start_files: dict[str, str] = start.get("files", {})
    changed = {
        path
        for path, digest in _digests(repo, sorted(_dirty_files(repo))).items()
        if start_files.get(path) != digest
    }
    try:
        offset = start.get("reflog_offset")
        digest = start.get("reflog_digest")
        if isinstance(offset, int) and offset >= 0 and isinstance(digest, str):
            changed |= _committed_files(repo, offset, digest)
    except (subprocess.CalledProcessError, KeyError):
        pass
    started_at = start.get("started_at")
    if isinstance(started_at, (int, float)):
        changed -= _other_sessions_edits(repo, session, started_at) - _tool_edits(
            _edits_path(repo, session), started_at
        )
    return changed


def _prek(repo: Path) -> str | None:
    on_path = shutil.which("prek")
    if on_path:
        return on_path
    in_venv = repo / ".venv" / "bin" / "prek"
    return str(in_venv) if in_venv.exists() else None


def _pre_commit_failures(repo: Path, files: list[str], deadline: float) -> str | None:
    """prek's failures on `files`; `deadline` is a `time.monotonic()` value."""
    prek = _prek(repo)
    if not files or prek is None:
        return None

    # prek spots formatter rewrites through `git diff`, which cannot see
    # untracked files, so compare contents to catch rewrites of new files too.
    before = _digests(repo, files)
    # A new session lets a timeout stop the hooks prek started, not only prek
    # itself.
    try:
        proc = subprocess.Popen(
            [prek, "run", "--files", *files],
            cwd=repo,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except OSError as e:
        return f"Could not run prek ({e}); run it yourself before finishing."
    try:
        stdout, stderr = proc.communicate(
            timeout=max(0.0, min(_TIMEOUT_SECONDS, deadline - time.monotonic()))
        )
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        return "prek timed out; run it yourself before finishing."
    rewritten = sorted(
        path
        for path, digest in _digests(repo, files).items()
        if before.get(path) != digest
    )
    if proc.returncode == 0 and not rewritten:
        return None

    lines = [
        line
        for line in (stdout + stderr).splitlines()
        if not line.rstrip().endswith(("Passed", "Skipped"))
    ]
    return (
        "prek failed on the files you changed this turn. Fix these before you "
        "finish. "
        "Formatters may already have rewritten some files.\n"
        + "\n".join(lines[-_MAX_OUTPUT_LINES:])
        + ("\nRewritten by hooks: " + ", ".join(rewritten) if rewritten else "")
    )


def _editing_brief(
    repo: Path,
    session: str,
    turn: set[str],
    base: str | None,
    start_blobs: dict[str, str],
    deadline: float,
) -> str | None:
    """The feature-map parts that cite the turn's code; documents it edited are skipped.

    `base` is HEAD at the turn's start; the brief measures each change from it. A
    file that was dirty then is measured from its blob in `start_blobs` instead.
    """
    script = repo / _STALE_DOCS
    if not script.is_file() or not turn:
        return None
    options = ["--session", session] + (["--base", base] if base else [])
    options += [
        f"--start-blob={path}={start_blobs[path]}"
        for path in sorted(turn)
        if path in start_blobs
    ]
    try:
        result = subprocess.run(
            [sys.executable, str(script), *options, "--", *sorted(turn)],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=max(
                0.0, min(_REMINDER_TIMEOUT_SECONDS, deadline - time.monotonic())
            ),
        )
    except subprocess.TimeoutExpired:
        return None
    return result.stdout.strip() or None


def _check(
    repo: Path, session: str, with_brief: bool, deadline: float
) -> tuple[str | None, str | None]:
    """The pre-commit failure and the editing brief for one checkout."""
    turn = _turn_changes(repo, session)
    start = _read_turn_start(repo, session) or {}
    if not turn:
        return None, None
    brief = None
    if with_brief:
        head = start.get("head")
        blobs = start.get("blobs")
        start_blobs = (
            {
                path: blob
                for path, blob in blobs.items()
                if isinstance(path, str) and isinstance(blob, str)
            }
            if isinstance(blobs, dict)
            else {}
        )
        try:
            brief = _editing_brief(
                repo,
                session,
                turn,
                head if isinstance(head, str) else None,
                start_blobs,
                deadline,
            )
        except (subprocess.CalledProcessError, OSError):
            brief = None
    files = sorted(path for path in turn if (repo / path).is_file())
    return _pre_commit_failures(repo, files, deadline), brief


def _turn_repos(repo: Path, session: str, turn: float) -> tuple[list[Path], list[Path]]:
    """The checkouts where this turn's edit tools changed a file, and those of
    them that have no record of the turn's start, because recording it failed.

    A worktree that cannot be read, such as one whose directory was deleted, is
    skipped.
    """
    repos = []
    unrecorded = []
    for worktree in _worktrees(repo):
        try:
            if not _tool_edits(_edits_path(worktree, session), turn):
                continue
            start = _read_turn_start(worktree, session)
            if start is not None and start.get("turn") == turn:
                repos.append(worktree)
            else:
                unrecorded.append(worktree)
        except (subprocess.CalledProcessError, OSError):
            continue
    return repos, unrecorded


def main() -> int:
    started = time.monotonic()
    payload: dict[str, Any]
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        payload = {}
    session: str | None = payload.get("session_id")
    if not session:
        return 0
    continued = bool(payload.get("stop_hook_active"))
    event = payload.get("hook_event_name")

    try:
        repo = _toplevel(Path(payload.get("cwd") or os.getcwd()))
        if event == "UserPromptSubmit":
            _start_turn(repo, session)
            return 0
        if event == "PreToolUse":
            _record_worktree_starts(repo, session, payload)
            return 0
        if event == "PostToolUse":
            _record_edits(repo, session, payload)
            return 0
        turn = _read_turn(repo, session)
        if turn is None:
            return 0
        if continued:
            # Only the stop right after a brief runs again, and only once. It
            # checks every checkout of the turn, because the brief can lead to
            # edits in any of them.
            if not turn.get("recheck"):
                return 0
            _set_recheck(repo, session, False)
        repos, unrecorded = _turn_repos(repo, session, turn["turn"])
    except (subprocess.CalledProcessError, OSError):
        return 0

    deadline = started + _STOP_BUDGET_SECONDS
    failures: list[str] = []
    briefs: list[str] = []
    errors = [
        f"The stop hook could not record the start of this turn in {checkout}, so "
        "it did not check it. Run prek on the files you changed there yourself."
        for checkout in unrecorded
    ]
    for checkout in repos:
        label = f"In {checkout}:\n" if len(repos) > 1 else ""
        if deadline - time.monotonic() < _MIN_CHECK_SECONDS:
            failures.append(
                f"{label}The stop hook ran out of time before it checked this "
                "checkout. Run prek on the files you changed there yourself."
            )
            continue
        try:
            failure, brief = _check(checkout, session, not continued, deadline)
        except (subprocess.CalledProcessError, OSError) as e:
            errors.append(f"{label}The stop hook could not check this checkout: {e}")
            continue
        if failure:
            failures.append(label + failure)
        if brief:
            briefs.append(label + brief)
    if briefs:
        # The next stop checks the edits the brief leads to, with or without a
        # failure now.
        try:
            _set_recheck(repo, session, True)
        except OSError:
            pass
    if failures or errors:
        print("\n\n".join(failures + errors + briefs), file=sys.stderr)
        return _BLOCK
    if briefs:
        print(json.dumps({"decision": "block", "reason": "\n\n".join(briefs)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
