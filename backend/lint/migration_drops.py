"""Keep destructive revisions outside Alembic until Cloud has shipped the transition."""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import urllib.request
from collections.abc import Iterator
from functools import cache
from pathlib import Path

from .check_migration_design import _metadata, destructive_lines

_ROOT = Path(__file__).resolve().parents[2]
_CHAINS = (Path("backend/alembic"), Path("backend/alembic_tenants"))
_PLACEHOLDER = "down_revision = None"


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=_ROOT, text=True).rstrip("\n")


@cache
def live_tag() -> str:
    with urllib.request.urlopen("https://cloud.onyx.app/api/version", timeout=10) as r:
        tag = json.load(r)["backend_version"]
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+-cloud\.[0-9]+", tag):
        raise ValueError(f"Unexpected Cloud version: {tag!r}")
    return tag


def _release(base: str) -> str:
    tag = live_tag()
    subprocess.run(
        ["git", "merge-base", "--is-ancestor", f"refs/tags/{tag}", base],
        cwd=_ROOT,
        check=True,
    )
    return tag


def _at(ref: str, path: Path) -> str | None:
    if not _git("ls-tree", ref, "--", str(path)):
        return None
    return subprocess.check_output(
        ["git", "show", f"{ref}:{path}"], cwd=_ROOT, text=True
    )


def _attach(source: str, parent: str) -> str:
    return re.sub(
        r"^down_revision = None$",
        f'down_revision = "{parent}"',
        source,
        flags=re.MULTILINE,
    )


def changed_paths(base: str) -> set[Path]:
    paths = _git(
        "diff",
        "--no-renames",
        "--name-only",
        "--diff-filter=AM",
        base,
        "--",
        *(
            f"{chain}/{folder}/*.py"
            for chain in _CHAINS
            for folder in ("versions", "pending")
        ),
    )
    return {_ROOT / name for name in paths.splitlines()}


def check_drop(base: str, path: Path, *, require_live: bool) -> str | None:
    queued = path.parents[1] / "pending" / path.name
    relative = queued.relative_to(_ROOT)
    original = _at(base, relative)
    source = path.read_text()
    parent = ast.literal_eval(_metadata(ast.parse(source))["down_revision"])
    if (
        not original
        or queued.exists()
        or not isinstance(parent, str)
        or _attach(original, parent) != source
    ):
        return (
            f"{path}: Old pods still use the schema during migration. "
            f"Move drops or renames to {relative} with '{_PLACEHOLDER}' and ship "
            "compatible readers and writers first. See backend/AGENTS.md."
        )
    if require_live:
        tag = _release(base)
        if _at(f"refs/tags/{tag}", relative) != original:
            return f"{path}: Cloud {tag} has not shipped this exact cleanup yet."
    return None


def check(base: str, *, require_live: bool = False) -> Iterator[str]:
    for path in sorted(changed_paths(base)):
        source = path.read_text()
        tree = ast.parse(source, str(path))
        if path.parent.name == "pending":
            metadata = _metadata(tree)
            if (
                source.splitlines().count(_PLACEHOLDER) != 1
                or "revision" not in metadata
                or not isinstance(ast.literal_eval(metadata["revision"]), str)
                or "down_revision" not in metadata
                or ast.literal_eval(metadata["down_revision"]) is not None
            ):
                yield f"{path}:1: Use a unique revision ID and '{_PLACEHOLDER}'."
        elif destructive_lines(tree):
            if error := check_drop(base, path, require_live=require_live):
                yield error


def _head(directory: Path) -> str:
    revisions: set[str] = set()
    parents: set[str] = set()
    for path in directory.glob("*.py"):
        if path.name == "__init__.py":
            continue
        metadata = _metadata(ast.parse(path.read_text()))
        revisions.add(ast.literal_eval(metadata["revision"]))
        down = ast.literal_eval(metadata["down_revision"])
        if down:
            parents.update([down] if isinstance(down, str) else down)
    (head,) = revisions - parents
    return head


def promote() -> str | None:
    """Append eligible revisions in a stable order without importing their code."""
    tag = None
    changed = False
    for chain in _CHAINS:
        versions = chain / "versions"
        head = None
        for path in sorted((chain / "pending").glob("*.py")):
            tag = tag or _release("HEAD")
            source = path.read_text()
            if _at(f"refs/tags/{tag}", path) != source:
                continue
            head = head or _head(versions)
            with (versions / path.name).open("x") as target:
                target.write(_attach(source, head))
            path.unlink()
            head = ast.literal_eval(_metadata(ast.parse(source))["revision"])
            changed = True
    return tag if changed else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--promote", action="store_true")
    if parser.parse_args().promote:
        if tag := promote():
            print(tag)
        return 0
    base = os.environ.get("PRE_COMMIT_FROM_REF")
    failures = list(check(base or "HEAD", require_live=bool(base)))
    for failure in failures:
        print(failure)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
