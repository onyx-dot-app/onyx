#!/usr/bin/env python3
"""Fail when product code loads `User` rows without deciding about permissions.

Every load of a `User` row computes the user's permissions and manager flag
with two subqueries (`onyx/db/models.py`). A bulk load that never checks them
pays for both on every row.

A violation is a `select(...)` or `<session>.query(...)` that names the `User`
entity, alone or with other entities, unless one of these holds:
  * a `.options(...)` call chained on the load passes `SKIP_USER_PERMISSIONS`
  * the statement carries `# user-permissions: needed (<reason>)` on one of its
    lines or directly above it
A select of `User` columns, such as `select(User.id, User.email)`, loads no
`User` row and is not a violation.

Loads that predate the check are recorded per file in the baseline. A file
fails when its count is not the baseline count.

Usage, from the repo root:
    python3 backend/lint/check_user_load_permissions.py
    python3 backend/lint/check_user_load_permissions.py --write-baseline
"""

from __future__ import annotations

import argparse
import ast
import io
import re
import tokenize
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = Path(__file__).resolve().with_name("user_load_permissions_baseline.txt")
SCAN_ROOTS = ("backend/onyx", "backend/ee")
ENTERPRISE_ROOT = "backend/ee/"
_MARKER = re.compile(r"user-permissions:\s*needed\s*\(\s*\w")
_USER_NAME = re.compile(r"\bUser\b")
_LOAD_NAME = re.compile(r"\b(?:select|query)\b")
_SKIP_NAME = "SKIP_USER_PERMISSIONS"
_BASELINE_HEADER = """\
# Per-file counts of User row loads that predate the check in
# backend/lint/check_user_load_permissions.py. Do not add entries or raise a
# count. After you remove loads, regenerate with:
#   python3 backend/lint/check_user_load_permissions.py --write-baseline
"""
_FIX = (
    "Every User row load computes permissions. Bulk loads use "
    "SKIP_USER_PERMISSIONS or select only the columns they need; a load that "
    "needs permissions (e.g. a single user for an auth check) adds "
    "`# user-permissions: needed (<reason>)`."
)


def _marked_lines(source: str) -> tuple[set[int], set[int]]:
    """Lines with a marker comment, and comment-only lines."""
    marked: set[int] = set()
    comment_only: set[int] = set()
    lines = source.splitlines()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.COMMENT:
            continue
        line = token.start[0]
        if _MARKER.search(token.string):
            marked.add(line)
        if lines[line - 1].lstrip().startswith("#"):
            comment_only.add(line)
    return marked, comment_only


def _loads_user_entity(call: ast.Call) -> bool:
    func = call.func
    is_select = (isinstance(func, ast.Name) and func.id == "select") or (
        isinstance(func, ast.Attribute) and func.attr == "select"
    )
    is_query = isinstance(func, ast.Attribute) and func.attr == "query"
    if not (is_select or is_query):
        return False
    return any(isinstance(arg, ast.Name) and arg.id == "User" for arg in call.args)


def _passes_skip(call: ast.Call) -> bool:
    return any(
        isinstance(node, ast.Name) and node.id == _SKIP_NAME
        for arg in [*call.args, *(keyword.value for keyword in call.keywords)]
        for node in ast.walk(arg)
    )


def _header_nodes(statement: ast.stmt) -> list[ast.AST]:
    """The parts of a statement outside its nested statement bodies."""
    parts: list[ast.AST] = []
    for _, value in ast.iter_fields(statement):
        values = value if isinstance(value, list) else [value]
        parts.extend(
            item
            for item in values
            if isinstance(item, ast.AST)
            and not isinstance(item, (ast.stmt, ast.excepthandler, ast.match_case))
        )
    if isinstance(statement, ast.Match):
        parts.extend(case.guard for case in statement.cases if case.guard)
    return parts


def _chain_skips(load: ast.Call, parents: dict[ast.AST, ast.AST]) -> bool:
    """Whether a `.options(...)` call chained on this load passes
    SKIP_USER_PERMISSIONS, as in `select(User).where(...).options(...)`."""
    node: ast.AST = load
    while True:
        attribute = parents.get(node)
        if not isinstance(attribute, ast.Attribute) or attribute.value is not node:
            return False
        call = parents.get(attribute)
        if not isinstance(call, ast.Call) or call.func is not attribute:
            return False
        if attribute.attr == "options" and _passes_skip(call):
            return True
        node = call


class _Finder:
    def __init__(self, marked: set[int], comment_only: set[int]) -> None:
        self._marked = marked
        self._comment_only = comment_only
        self.found: list[int] = []

    def _marked_above(self, line: int) -> bool:
        line -= 1
        while line in self._comment_only:
            if line in self._marked:
                return True
            line -= 1
        return False

    def _covered(self, first: int, last: int) -> bool:
        if any(line in self._marked for line in range(first, last + 1)):
            return True
        return self._marked_above(first)

    def check(self, tree: ast.AST) -> None:
        parents = {
            child: parent
            for parent in ast.walk(tree)
            for child in ast.iter_child_nodes(parent)
        }
        for statement in ast.walk(tree):
            if not isinstance(statement, ast.stmt):
                continue
            parts = _header_nodes(statement)
            nodes = [node for part in parts for node in ast.walk(part)]
            loads = [
                node
                for node in nodes
                if isinstance(node, ast.Call)
                and _loads_user_entity(node)
                and not _chain_skips(node, parents)
            ]
            if not loads:
                continue
            last = max(
                node.end_lineno or node.lineno
                for node in nodes
                if isinstance(node, ast.expr)
            )
            if self._covered(statement.lineno, last):
                continue
            self.found.extend(load.lineno for load in loads)


def find_violations(source: str) -> list[int]:
    """One-based line numbers of User row loads, one entry per load."""
    # A load names both, so skip the parse without them.
    if not _USER_NAME.search(source) or not _LOAD_NAME.search(source):
        return []
    # The tokenizer is slow, so run it only for a file with a marker.
    has_marker = _MARKER.search(source) is not None
    finder = _Finder(*(_marked_lines(source) if has_marker else (set(), set())))
    finder.check(ast.parse(source))
    return sorted(finder.found)


def scan(repo_root: Path) -> dict[str, list[int]]:
    violations: dict[str, list[int]] = {}
    for root in SCAN_ROOTS:
        for path in sorted((repo_root / root).rglob("*.py")):
            relative = path.relative_to(repo_root).as_posix()
            try:
                lines = find_violations(path.read_text(encoding="utf-8"))
            except SyntaxError as e:
                raise SystemExit(f"{relative}: cannot parse: {e}") from e
            if lines:
                violations[relative] = lines
    return violations


def read_baseline(path: Path) -> dict[str, int]:
    baseline: dict[str, int] = {}
    if not path.exists():
        return baseline
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split()
        if len(fields) != 2 or not fields[1].isdigit() or fields[0] in baseline:
            raise SystemExit(
                f"{path}:{number}: expected one `<path> <count>` row for each file. "
                "Regenerate the file with `--write-baseline`."
            )
        baseline[fields[0]] = int(fields[1])
    return baseline


def format_baseline(violations: dict[str, list[int]]) -> str:
    rows = [
        f"{relative} {len(lines)}\n" for relative, lines in sorted(violations.items())
    ]
    return _BASELINE_HEADER + "".join(rows)


def check(violations: dict[str, list[int]], baseline: dict[str, int]) -> list[str]:
    """Failure messages for each file whose count is not its baseline count."""
    failures: list[str] = []
    for relative in sorted(set(violations) | set(baseline)):
        lines = violations.get(relative, [])
        allowed = baseline.get(relative, 0)
        if len(lines) > allowed:
            where = ", ".join(f"{relative}:{line}" for line in lines)
            failures.append(
                f"{relative}: {len(lines)} User row loads, baseline allows "
                f"{allowed}. Decide for the ones this change added. All of them: "
                f"{where}"
            )
        elif len(lines) < allowed:
            failures.append(
                f"{relative}: {len(lines)} User row loads, baseline records "
                f"{allowed}. Lower the baseline with `--write-baseline` to keep "
                "the gain."
            )
    return failures


def main(argv: list[str] | None = None, repo_root: Path = REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    parser.add_argument("--write-baseline", action="store_true")
    args = parser.parse_args(argv)

    violations = scan(repo_root)
    if args.write_baseline:
        args.baseline.write_text(format_baseline(violations), encoding="utf-8")
        total = sum(len(lines) for lines in violations.values())
        print(f"Wrote {total} loads in {len(violations)} files to {args.baseline}")
        return 0

    baseline = read_baseline(args.baseline)
    if not (repo_root / ENTERPRISE_ROOT).is_dir():
        baseline = {
            relative: count
            for relative, count in baseline.items()
            if not relative.startswith(ENTERPRISE_ROOT)
        }
    failures = check(violations, baseline)
    if not failures:
        return 0
    print("A User row load must decide whether it needs permissions.")
    print("\n".join(f"  {failure}" for failure in failures))
    print(_FIX)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
