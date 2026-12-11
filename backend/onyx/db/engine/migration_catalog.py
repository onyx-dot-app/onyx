"""Catalog lookups for Alembic migrations.

SQLAlchemy's Inspector.get_columns also loads every domain and enum in the
database from pg_type, which holds a row for each table in every schema.
Inspector.get_table_names reads every row of pg_class. The Inspector's index
and constraint lookups first find the table's oid by a scan of pg_class. A multi-tenant
deployment runs each revision once per tenant schema, so those scans run once
per schema. These lookups read only the catalog rows of the named table,
through the catalog indexes.

Migration revisions import this module, so keep its path and the signatures of
its functions unchanged.
"""

from pydantic import BaseModel, ConfigDict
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


class ForeignKeyInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    referred_table: str
    constrained_columns: list[str]


def index_names(bind: Connection, table: str, schema: str | None = None) -> set[str]:
    """The names of the indexes of `table` that Inspector.get_indexes lists:
    every index except the primary key's. Without `schema`, the search_path
    resolves the table. Empty when the table does not exist."""
    return set(
        bind.execute(
            text(
                "SELECT c.relname FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE i.indrelid = to_regclass(:qualified_name) "
                "AND NOT i.indisprimary"
            ),
            {"qualified_name": _qualified_name(bind, table, schema)},
        ).scalars()
    )


def foreign_keys(
    bind: Connection, table: str, schema: str | None = None
) -> list[ForeignKeyInfo]:
    """The foreign keys of `table`, with the name of the referred table and the
    constrained columns in key order. Without `schema`, the search_path
    resolves the table. Empty when the table does not exist."""
    rows = bind.execute(
        text(
            "SELECT c.conname, r.relname, ARRAY("
            "SELECT a.attname::text FROM unnest(c.conkey) WITH ORDINALITY k(attnum, n) "
            "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum "
            "ORDER BY k.n) "
            "FROM pg_constraint c JOIN pg_class r ON r.oid = c.confrelid "
            "WHERE c.conrelid = to_regclass(:qualified_name) AND c.contype = 'f'"
        ),
        {"qualified_name": _qualified_name(bind, table, schema)},
    ).all()
    return [
        ForeignKeyInfo(name=name, referred_table=referred, constrained_columns=columns)
        for name, referred, columns in rows
    ]


def check_constraint_definitions(
    bind: Connection, table: str, schema: str | None = None
) -> dict[str, str]:
    """The CHECK constraints of `table`, each with its definition from
    pg_get_constraintdef, for example "CHECK (a > 1)". Without `schema`, the
    search_path resolves the table. Empty when the table does not exist."""
    rows = bind.execute(
        text(
            "SELECT c.conname, pg_get_constraintdef(c.oid, true) FROM pg_constraint c "
            "WHERE c.conrelid = to_regclass(:qualified_name) AND c.contype = 'c'"
        ),
        {"qualified_name": _qualified_name(bind, table, schema)},
    ).all()
    return {str(name): str(definition) for name, definition in rows}
