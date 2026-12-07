"""Catalog lookups for Alembic migrations.

SQLAlchemy's Inspector.get_columns also loads every domain and enum in the
database from pg_type, which holds a row for each table in every schema. A
multi-tenant deployment runs each revision once per tenant schema, so that scan
runs once per schema. These lookups read only the catalog rows of the named
table, through the catalog indexes.

Migration revisions import this module, so keep its path and the signatures of
its functions unchanged.
"""

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import NoSuchTableError


def column_names(bind: Connection, table: str, schema: str | None = None) -> set[str]:
    """The names of the columns of `table`, as Inspector.get_columns returns
    them. Without `schema`, the search_path resolves the table. Raises
    NoSuchTableError when the table does not exist."""
    preparer = bind.dialect.identifier_preparer
    qualified_name = preparer.quote(table)
    if schema is not None:
        qualified_name = f"{preparer.quote_schema(schema)}.{qualified_name}"
    names = bind.execute(
        text(
            "SELECT ARRAY("
            "SELECT a.attname::text FROM pg_attribute a "
            "WHERE a.attrelid = t.oid AND a.attnum > 0 AND NOT a.attisdropped"
            ") FROM (SELECT to_regclass(:qualified_name)::oid AS oid) t "
            "WHERE t.oid IS NOT NULL"
        ),
        {"qualified_name": qualified_name},
    ).scalar_one_or_none()
    if names is None:
        raise NoSuchTableError(qualified_name)
    return set(names)
