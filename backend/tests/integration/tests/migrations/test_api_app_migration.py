"""Migration c2caf6a8285c imports no application code."""

import ast
import sys
from pathlib import Path

from onyx.db.engine import migration_catalog, migration_lock_wait

REVISION = "c2caf6a8285c"

MIGRATION_PATH = (
    Path(__file__).resolve().parents[4]
    / "alembic"
    / "versions"
    / f"{REVISION}_add_api_app_table.py"
)


def test_migration_imports_no_app_code() -> None:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(MIGRATION_PATH.read_text())):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module)
    allowed_roots = sys.stdlib_module_names | {"alembic", "sqlalchemy"}
    assert (
        sorted(
            m
            for m in modules
            if m.split(".")[0] not in allowed_roots
            and m not in {migration_catalog.__name__, migration_lock_wait.__name__}
        )
        == []
    )
