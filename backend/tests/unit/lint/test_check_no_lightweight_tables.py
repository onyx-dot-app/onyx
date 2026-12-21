"""The lightweight-table check flags a sqlalchemy table() with no schema, which
tenant schema translation cannot rewrite, leaves mapped tables and tables with
an explicit schema alone, and honours the allow marker only with a reason."""

from pathlib import Path

import pytest
from lint import check_no_lightweight_tables


@pytest.mark.parametrize(
    "source",
    [
        "from sqlalchemy import table, column\n_m = table('user__user_group', column('user_id'))",
        "import sqlalchemy as sa\n_m = sa.table('permission_grant', sa.column('group_id'))",
        "from sqlalchemy.sql import table\n_m = table('user')",
        "from sqlalchemy.sql.expression import TableClause\n_m = TableClause('user')",
        "from sqlalchemy import table as t\n_m = t('user').alias('m')",
    ],
)
def test_table_without_schema_is_flagged(source: str) -> None:
    assert check_no_lightweight_tables.find_violations(source) == [2]


@pytest.mark.parametrize(
    "source",
    [
        "from sqlalchemy import table, column\n_p = table('pg_class', column('oid'), schema='pg_catalog')",
        "from onyx.db.models import User__UserGroup\n_m = User__UserGroup.__table__.alias('m')",
        "from sqlalchemy import column, values\n_v = values(column('id'), name='v')",
        "def table(name):\n    return name\n_m = table('user')",
        "from sqlalchemy import table\n# lightweight-table: allow a catalog view\n_m = table('x')",
    ],
)
def test_other_use_is_not_flagged(source: str) -> None:
    assert check_no_lightweight_tables.find_violations(source) == []


def test_marker_needs_a_reason() -> None:
    source = (
        "from sqlalchemy import table\n_m = table('x')  # lightweight-table: allow\n"
    )
    assert check_no_lightweight_tables.find_violations(source) == [2]


def test_main_fails_on_a_product_file(tmp_path: Path) -> None:
    product = tmp_path / "backend" / "onyx" / "db" / "perm.py"
    product.parent.mkdir(parents=True)
    (tmp_path / "backend" / "ee").mkdir()
    product.write_text("from sqlalchemy import table\n_m = table('user')\n")
    assert check_no_lightweight_tables.main(repo_root=tmp_path) == 1

    product.write_text("from onyx.db.models import User\n_m = User.__table__\n")
    assert check_no_lightweight_tables.main(repo_root=tmp_path) == 0


def test_an_inline_marker_covers_only_its_own_line() -> None:
    source = (
        "from sqlalchemy import table\n"
        "a = table('view')  # lightweight-table: allow a catalog view\n"
        "b = table('user')\n"
    )
    assert check_no_lightweight_tables.find_violations(source) == [3]
