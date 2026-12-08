"""Catalog lookups for Alembic migrations.

SQLAlchemy's Inspector.get_columns also loads every domain and enum in the
database from pg_type, which holds a row for each table in every schema.
Inspector.get_table_names reads every row of pg_class. A multi-tenant
deployment runs each revision once per tenant schema, so those scans run once
per schema. These lookups read only the catalog rows of the named table,
through the catalog indexes.

Migration revisions import this module, so keep its path and the signatures of
its functions unchanged.
"""

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import NoSuchTableError


def _qualified_name(bind: Connection, table: str, schema: str | None) -> str:
    preparer = bind.dialect.identifier_preparer
    qualified_name = preparer.quote(table)
    if schema is not None:
        qualified_name = f"{preparer.quote_schema(schema)}.{qualified_name}"
    return qualified_name


def column_types(
    bind: Connection, table: str, schema: str | None = None
) -> dict[str, str]:
    """The columns of `table`, each with the Postgres name of its type, for
    example "uuid" or "character varying(255)". Without `schema`, the
    search_path resolves the table. Raises NoSuchTableError when the table does
    not exist."""
    qualified_name = _qualified_name(bind, table, schema)
    row = bind.execute(
        text(
            "SELECT ARRAY("
            "SELECT ARRAY[a.attname::text, format_type(a.atttypid, a.atttypmod)] "
            "FROM pg_attribute a "
            "WHERE a.attrelid = t.oid AND a.attnum > 0 AND NOT a.attisdropped"
            ") FROM (SELECT to_regclass(:qualified_name)::oid AS oid) t "
            "WHERE t.oid IS NOT NULL"
        ),
        {"qualified_name": qualified_name},
    ).scalar_one_or_none()
    if row is None:
        raise NoSuchTableError(qualified_name)
    return dict(row)


def column_names(bind: Connection, table: str, schema: str | None = None) -> set[str]:
    """The names of the columns of `table`, as Inspector.get_columns returns
    them. Without `schema`, the search_path resolves the table. Raises
    NoSuchTableError when the table does not exist."""
    return set(column_types(bind, table, schema))


def table_exists(bind: Connection, table: str, schema: str | None = None) -> bool:
    """Whether Inspector.get_table_names(schema) lists `table`: a plain or
    partitioned table that is not temporary and not in pg_catalog. Without
    `schema`, the search_path resolves the table."""
    return bool(
        bind.execute(
            text(
                "SELECT EXISTS ("
                "SELECT 1 FROM pg_class c "
                "WHERE c.oid = to_regclass(:qualified_name) "
                "AND c.relkind IN ('r', 'p') "
                "AND c.relpersistence <> 't' "
                "AND c.relnamespace <> 'pg_catalog'::regnamespace)"
            ),
            {"qualified_name": _qualified_name(bind, table, schema)},
        ).scalar_one()
    )


def table_is_empty(bind: Connection, table: str, schema: str | None = None) -> bool:
    """Whether `table` holds no row that `bind` can see. Without `schema`, the
    search_path resolves the table. Reads at most one row."""
    # The identifier preparer quotes both names.
    qualified_name = _qualified_name(bind, table, schema)
    return not bind.execute(
        text(f"SELECT EXISTS (SELECT 1 FROM {qualified_name})")  # noqa: S608
    ).scalar_one()
