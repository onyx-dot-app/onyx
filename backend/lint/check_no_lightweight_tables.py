#!/usr/bin/env python3
"""Fail when product code builds a lightweight `table()` without a schema.

A multi-tenant session selects its tenant through SQLAlchemy's
`schema_translate_map`. The map rewrites only `Table` objects with no schema,
such as the mapped ORM tables. A `sqlalchemy.table(...)` or `TableClause(...)`
is not a `Table`, so a query that names a tenant table through one reads the
schema on the connection's search path, not the tenant's.

A violation is a call of `sqlalchemy.table` or `TableClause` with no `schema=`
argument, in backend/onyx or backend/ee. A table with an explicit schema, such
as a `pg_catalog` table, is not translated and is not a violation. Migrations
are out of scope: they run inside one schema.

Usage, from the repo root:
    python3 backend/lint/check_no_lightweight_tables.py
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCAN_ROOTS = ("backend/onyx", "backend/ee")
ALLOW_MARKER = "lightweight-table: allow"
_ALLOW_WITH_REASON = re.compile(rf"{re.escape(ALLOW_MARKER)}\b[\s:(—-]*\w")
_TABLE_CONSTRUCTORS = frozenset(
    f"{module}.{name}"
    for module in ("sqlalchemy", "sqlalchemy.sql", "sqlalchemy.sql.expression")
    for name in ("table", "TableClause")
) | {"sqlalchemy.sql.selectable.TableClause"}
_CONSTRUCTOR_NAME = re.compile(r"\b(?:table|TableClause)\b")
_FIX = (
    "Name the mapped table instead, for example `User__UserGroup.__table__` or "
    "its `.alias(...)`, so schema translation selects the tenant's schema. A "
    "table outside the tenant schemas passes `schema=`. A deliberate exception "
    f"carries `# {ALLOW_MARKER} <reason>` on or directly above the line."
)


def _import_aliases(tree: ast.AST) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
                else:
                    head = alias.name.split(".")[0]
                    aliases[head] = head
    return aliases


def _qualified(node: ast.expr, aliases: dict[str, str]) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name) or node.id not in aliases:
        return None
    return ".".join([aliases[node.id], *reversed(parts)])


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


def find_violations(source: str) -> list[int]:
    """One-based line numbers of lightweight tables with no schema."""
    # A violation imports one of these names from SQLAlchemy, so skip the parse
    # without them.
    if "sqlalchemy" not in source or not _CONSTRUCTOR_NAME.search(source):
        return []
    tree = ast.parse(source)
    aliases = _import_aliases(tree)
    # The tokenizer is slow, so run it only for a file with a marker.
    allowed = _allowed_lines(source) if ALLOW_MARKER in source else set()
    found: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _qualified(node.func, aliases) not in _TABLE_CONSTRUCTORS:
            continue
        if any(keyword.arg == "schema" for keyword in node.keywords):
            continue
        last = node.end_lineno or node.lineno
        if any(line in allowed for line in range(node.lineno, last + 1)):
            continue
        found.append(node.lineno)
    return sorted(found)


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


def main(repo_root: Path = REPO_ROOT) -> int:
    violations = scan(repo_root)
    if not violations:
        return 0
    print("A lightweight table() with no schema escapes tenant schema translation.")
    for relative, lines in violations.items():
        for line in lines:
            print(f"  {relative}:{line}")
    print(_FIX)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
