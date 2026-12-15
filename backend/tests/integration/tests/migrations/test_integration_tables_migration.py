"""Migration 730bce2814a0 imports no application code."""

import ast
import sys
from pathlib import Path

from onyx.db.engine import migration_catalog, migration_lock_wait

REVISION = "730bce2814a0"


def test_migration_imports_no_app_code() -> None:
    """A later move or rename in the app must not break the revision. Only the
    shared migration helpers are allowed."""
    path = (
        Path(__file__).resolve().parents[4]
        / "alembic"
        / "versions"
        / f"{REVISION}_add_integration_tables.py"
    )
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level != 0 or node.module is None:
                modules.add("." * node.level + (node.module or ""))
            else:
                modules.add(node.module)
    allowed_roots = sys.stdlib_module_names | {"alembic", "cryptography", "sqlalchemy"}
    assert (
        sorted(
            m
            for m in modules
            if m.split(".")[0] not in allowed_roots
            and m not in {migration_catalog.__name__, migration_lock_wait.__name__}
        )
        == []
    )
