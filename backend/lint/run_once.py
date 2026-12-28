#!/usr/bin/env python3
"""Run a whole-tree check, or skip it when it already passed on the same files.

A whole-tree check takes the same time for one changed file as for a thousand.
The same tree is often checked again with no edit in between: by hand, on
commit, and by the hook that runs when an agent's turn ends.

A pass is recorded in the Git directory of the checkout, under a key of the
command, the content of each input file and the stamps. A failure is never
recorded. The check always runs in CI, and when Git cannot read the inputs.

Usage, from the repo root:
    python3 backend/lint/run_once.py --input backend --input uv.lock \\
        --stamp '.venv/lib/python*/site-packages' -- uv run ty check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

_PASSES_DIR = "check-passes"
_KEEP_SECONDS = 7 * 24 * 60 * 60


def _git(repo: Path, *args: str, stdin: str | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        input=stdin,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _paths(repo: Path, *args: str) -> list[str]:
    return [path for path in _git(repo, *args).split("\0") if path]


def _contents(repo: Path, inputs: list[str]) -> dict[str, str]:
    """Blob id of each input file in the working tree.

    A file has the same id before and after `git add`, so a commit reuses the
    pass of the run before it.
    """
    blobs: dict[str, str] = {}
    for entry in _paths(repo, "ls-files", "--stage", "-z", "--", *inputs):
        meta, _, path = entry.partition("\t")
        blobs[path] = meta.split()[1]
    changed = _paths(repo, "diff-files", "--name-only", "-z", "--", *inputs)
    changed += _paths(
        repo, "ls-files", "--others", "--exclude-standard", "-z", "--", *inputs
    )
    to_hash = []
    for path in changed:
        blobs.pop(path, None)
        if (repo / path).is_symlink():
            blobs[path] = f"link:{os.readlink(repo / path)}"
        elif (repo / path).is_file():
            if "\n" in path:
                raise ValueError(f"cannot hash {path!r}")
            to_hash.append(path)
    if to_hash:
        ids = _git(repo, "hash-object", "--stdin-paths", stdin="\n".join(to_hash))
        blobs.update(zip(to_hash, ids.split(), strict=True))
    return blobs


def _key(
    repo: Path, command: list[str], inputs: list[str], stamps: list[str]
) -> str | None:
    """None when the inputs cannot be read, so the check runs."""
    try:
        state = {
            "command": command,
            "files": _contents(repo, inputs),
            # Installed dependencies are not in Git. An install changes the
            # modification time of the directory that holds them.
            "stamps": {
                str(path): path.stat().st_mtime_ns
                for stamp in stamps
                for path in repo.glob(stamp)
            },
        }
    except (subprocess.CalledProcessError, OSError, ValueError):
        return None
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def _record(passes: Path, key: str) -> None:
    passes.mkdir(exist_ok=True)
    cutoff = time.time() - _KEEP_SECONDS
    for old in passes.iterdir():
        if old.stat().st_mtime < cutoff:
            old.unlink(missing_ok=True)
    (passes / key).touch()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--input", action="append", required=True, dest="inputs")
    parser.add_argument("--stamp", action="append", default=[], dest="stamps")
    parser.add_argument("command", nargs="+")
    args = parser.parse_args(argv)

    if os.environ.get("CI"):
        return subprocess.run(args.command).returncode

    repo = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").removesuffix("\n"))
    git_dir = _git(repo, "rev-parse", "--absolute-git-dir").removesuffix("\n")
    passes = Path(git_dir) / _PASSES_DIR
    key = _key(repo, args.command, args.inputs, args.stamps)
    if key is not None and (passes / key).exists():
        print("Already passed on the same files.")
        return 0
    status = subprocess.run(args.command).returncode
    # An edit during the run can miss the check, so record only a stable tree.
    if (
        status == 0
        and key is not None
        and key == _key(repo, args.command, args.inputs, args.stamps)
    ):
        try:
            _record(passes, key)
        except OSError as e:
            print(f"Could not record the pass: {e}", file=sys.stderr)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
