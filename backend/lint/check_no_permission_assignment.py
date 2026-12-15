#!/usr/bin/env python3
"""Fail when code sets a user's permissions or manager flag by hand.

`User.effective_permissions` and `User.is_group_manager` are computed from
group memberships and grants each time a user row loads. A value set on an
object is never stored, so a fixture that sets one on a saved user passes only
while nothing loads the user again, and a product path that sets one is wrong.

A violation is one of:
  * an assignment to an attribute named `effective_permissions` or
    `is_group_manager`, including `setattr(obj, "<name>", ...)`
  * one of those names as a keyword argument of a `User(...)` call

Uses that predate the check are recorded per file in the baseline. A file
fails when its count is not the baseline count.

Usage, from the repo root:
    python3 backend/lint/check_no_permission_assignment.py
    python3 backend/lint/check_no_permission_assignment.py --write-baseline
"""

from __future__ import annotations

import argparse
import ast
import io
import re
import tokenize
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = (
    Path(__file__).resolve().with_name("no_permission_assignment_baseline.txt")
)
SCAN_ROOTS = ("backend/onyx", "backend/ee", "backend/tests", "backend/scripts")
ENTERPRISE_ROOT = "backend/ee/"
ALLOW_MARKER = "permission-assignment: allow"
_ALLOW_WITH_REASON = re.compile(rf"{re.escape(ALLOW_MARKER)}\b[\s:(—-]*\w")
_COMPUTED = frozenset({"effective_permissions", "is_group_manager"})
_BASELINE_HEADER = """\
# Per-file counts of hand-set user permissions that predate the check in
# backend/lint/check_no_permission_assignment.py. Do not add entries or raise a
# count. After you remove uses, regenerate with:
#   python3 backend/lint/check_no_permission_assignment.py --write-baseline
"""
_FIX = (
    "Grant permissions through a group and a manager flag through a manager "
    "edge: `grant_through_group` in "
    "`backend/tests/external_dependency_unit/permission_grants.py`, or "
    "`create_test_user(..., is_admin=True)`. A unit test of permission logic "
    "uses a mock or a user that is never saved and carries "
    f"`# {ALLOW_MARKER} <reason>` on or directly above the line."
)


def _allowed_lines(source: str) -> set[int]:
    """Lines covered by a marker: its own line and, for a marker on a comment
    line, the next code line below the comment lines."""
    lines = source.splitlines()
    allowed: set[int] = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.COMMENT or not _ALLOW_WITH_REASON.search(
            token.string
        ):
            continue
        line = token.start[0]
        allowed.add(line)
        if not lines[line - 1].lstrip().startswith("#"):
            continue
        below = line
        while below < len(lines) and lines[below].lstrip().startswith("#"):
            below += 1
        allowed.add(below + 1)
    return allowed


def _call_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _violations(tree: ast.AST) -> list[ast.AST]:
    found: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            found.extend(
                target
                for root in targets
                for target in ast.walk(root)
                if isinstance(target, ast.Attribute)
                and isinstance(target.ctx, ast.Store)
                and target.attr in _COMPUTED
            )
        elif isinstance(node, ast.Call):
            name = _call_name(node.func)
            if name == "User":
                found.extend(
                    keyword for keyword in node.keywords if keyword.arg in _COMPUTED
                )
            elif (
                name == "setattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in _COMPUTED
            ):
                found.append(node)
    return found


def find_violations(source: str) -> list[int]:
    """One-based line numbers of violations, one entry per violation."""
    if not any(name in source for name in _COMPUTED):
        return []
    allowed = _allowed_lines(source)
    lines: list[int] = []
    for node in _violations(ast.parse(source)):
        first = node.lineno  # ty: ignore[unresolved-attribute]
        last = node.end_lineno or first  # ty: ignore[unresolved-attribute]
        if not any(line in allowed for line in range(first, last + 1)):
            lines.append(first)
    return sorted(lines)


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
                f"{relative}: {len(lines)} uses, baseline allows {allowed}. "
                f"Remove the ones this change added. All of them: {where}"
            )
        elif len(lines) < allowed:
            failures.append(
                f"{relative}: {len(lines)} uses, baseline records {allowed}. "
                "Lower the baseline with `--write-baseline` to keep the gain."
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
        print(f"Wrote {total} uses in {len(violations)} files to {args.baseline}")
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
    print("User permissions and the manager flag are computed; do not set them.")
    print("\n".join(f"  {failure}" for failure in failures))
    print(_FIX)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
