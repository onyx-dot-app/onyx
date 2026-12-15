"""The SQL table-name check flags tenant tables and sequences named as text in
SQL, leaves ORM objects, schema-qualified names and non-tenant tables alone, and
accepts an allow marker only when it gives a reason."""

from pathlib import Path

import pytest
from lint import check_sql_table_names

_TABLES = {"chat_message", "document", "document_by_connector_credential_pair"}


def _flagged(source: str) -> list[int]:
    return list(check_sql_table_names.find_text_table_names(source, _TABLES))


@pytest.mark.parametrize(
    "source",
    [
        # The shape that broke tool approvals on multi-tenant deployments.
        'select(func.nextval(func.pg_get_serial_sequence(ChatMessage.__tablename__, "id")))',
        'sa.func.pg_get_serial_sequence(ChatMessage.__table__.name, "id")',
        "func.pg_total_relation_size(cast(Table, Document.__table__).name)",
        'text(f"SELECT count(*) FROM {Document.__tablename__}")',
        'db_session.execute(text("DELETE FROM {}".format(Document.__tablename__)))',
        'query = "SELECT id FROM " + Document.__tablename__\ndb_session.execute(text(query))',
        'func.nextval("chat_message_id_seq")',
        'func.to_regclass("chat_message")',
        "func.setval('chat_message_id_seq', 1)",
        "text(\"SELECT nextval('chat_message_id_seq')\")",
        "text(\"SELECT pg_get_serial_sequence('chat_message', 'id')\")",
        "text(\"SELECT 'chat_message'::regclass\")",
        'text("SELECT d.id FROM document d LEFT JOIN document_by_connector_credential_pair dbcc ON d.id = dbcc.id")',
        'connection.exec_driver_sql("TRUNCATE document")',
        'text("""\nUPDATE document\nSET hidden = true\n""")',
        "text('INSERT INTO \"chat_message\" (id) VALUES (1)')",
        'text("CREATE INDEX IF NOT EXISTS ix ON document (id)")',
        '_QUERY = "SELECT id FROM document WHERE id = :id"\n\ndef f(s):\n    return s.execute(text(_QUERY))',
        'text(f"SELECT id FROM document LIMIT {limit}")',
        'text("SELECT id FROM document WHERE id = %s" % doc_id)',
        'text("SELECT id FROM DOCUMENT")',
        'text("WITH recent AS (SELECT id FROM document) SELECT id FROM recent")',
        'text("WITH document AS (SELECT id FROM document) SELECT id FROM document")',
        'QUERY = "SELECT id FROM document"\n\nclass Runner:\n    QUERY = "SELECT 1"\n\n'
        "    def run(self, s):\n        s.execute(text(QUERY))",
        'text(\'SELECT "id" FROM "document"\')',
        "text(\"SELECT nextval('chat_message_id_seq') -- next id\")",
        'query = "SELECT id FROM document"\n\ndef run(s, callback=lambda query: query):\n    s.execute(text(query))',
        'query = "SELECT id FROM {}".format(Document.__tablename__)\ns.execute(text(query))',
        'query = "SELECT id FROM %s" % Document.__tablename__\ns.execute(text(query))',
        'query = "SELECT id FROM %s.%s" % (schema, Document.__tablename__)\ns.execute(text(query))',
        "text(\"SELECT 'x' AS label FROM document\")",
        'query = "SELECT id FROM document"\n\ndef f(s):\n    s.execute(text(query))',
    ],
)
def test_text_table_or_sequence_name_is_flagged(source: str) -> None:
    assert _flagged(source)


@pytest.mark.parametrize(
    "source",
    [
        'select(DbSequence(f"{ChatMessage.__tablename__}_id_seq").next_value())',
        'select(Sequence("chat_message_id_seq").next_value())',
        "select(Document.id).where(Document.id == doc_id)",
        # Comparing names read from the catalog is not SQL.
        "sandbox_id = (cast(Table, Sandbox.__table__).name, Sandbox.id.key)",
        'logger.info(f"Rotated {Document.__tablename__}")',
        'text(f"SELECT count(*) FROM {schema}.document")',
        "text(f'SELECT count(*) FROM \"{tenant_id}\".document')",
        'text("SELECT * FROM public.document")',
        'func.to_regclass("public.alembic_version")',
        'text("SELECT to_regclass(:qualified_name)")',
        'text("SELECT nspname FROM pg_namespace")',
        'text("SELECT id FROM user_tenant_mapping")',
        'text("SELECT extract(epoch FROM created_at)")',
        'text("INSERT INTO x (id) VALUES (1) ON CONFLICT (id) DO NOTHING")',
        'text("SELECT d.id FROM other_table d JOIN another ON document.id = d.id")',
        'cursor.execute("SELECT id FROM salesforce_objects")',
        'server_default=text("now()")',
        'print("Copy rows FROM document to the archive")',
        "text('SELECT id FROM \"DOCUMENT\"')",
        "text(\"SELECT 'FROM document' AS label\")",
        'text("SELECT 1 -- FROM document\\n")',
        'query = "SELECT id FROM document"\n\ndef run(s, query):\n    s.execute(text(query))',
        "text(\"SELECT 1 -- nextval('chat_message_id_seq')\")",
        "text(\"SELECT 1 /* 'chat_message'::regclass */\")",
        "text('SELECT \"FROM document\" FROM public.document')",
        'QUERY = "SELECT 1"\n\nclass Runner:\n    QUERY = "SELECT id FROM document"\n\n'
        "    def run(self, s):\n        s.execute(text(QUERY))",
        # A local name in another function does not leak into this one.
        'def a():\n    query = "rows FROM document"\n    return query\n\n'
        'def b(s):\n    query = "SELECT 1"\n    s.execute(text(query))',
        'query = "SELECT id FROM document"\n\ndef f(s):\n    query = "SELECT 1"\n    s.execute(text(query))',
    ],
)
def test_orm_and_qualified_names_pass(source: str) -> None:
    assert _flagged(source) == []


def test_finding_names_the_fix() -> None:
    found = check_sql_table_names.find_text_table_names(
        'text("SELECT id FROM document")', _TABLES
    )
    assert found == {
        1: 'raw SQL names table "document" without a schema. '
        + check_sql_table_names._FIX
    }


def test_marker_with_a_reason_exempts_the_call() -> None:
    source = (
        "db_session.execute(\n"
        '    text("SELECT id FROM document")'
        "  # sql-table-name: allow (single-tenant maintenance on public)\n"
        ")\n"
    )
    assert _flagged(source) == []


def test_marker_on_the_call_line_exempts_a_model_name_inside_it() -> None:
    source = (
        "db_session.execute(\n"
        "    text(  # sql-table-name: allow (single-tenant maintenance on public)\n"
        '        f"SELECT id FROM {Document.__tablename__}"\n'
        "    )\n"
        ")\n"
    )
    assert _flagged(source) == []


def test_marker_without_a_reason_names_the_problem() -> None:
    source = 'text("SELECT id FROM document")  # sql-table-name: allow\n'
    found = check_sql_table_names.find_text_table_names(source, _TABLES)
    assert found == {1: check_sql_table_names._FIX_REASON}


def test_marker_in_a_string_does_not_exempt() -> None:
    source = 'text("SELECT id FROM document -- sql-table-name: allow (x)")\n'
    assert _flagged(source) == [1]


def test_tenant_tables_exclude_tables_with_their_own_schema() -> None:
    source = """\
class Document(Base):
    __tablename__ = "document"


class Widget(Base):
    __tablename__: str = "widget"


class TenantShard(Base):
    __tablename__ = "tenant_shard"
    __table_args__ = ({"schema": "public"},)


class UserTenantMapping(Base):
    __tablename__ = "user_tenant_mapping"
    __table_args__ = (
        UniqueConstraint("email"),
        {"schema": "public" if MULTI_TENANT else POSTGRES_DEFAULT_SCHEMA},
    )


Persona__Tool = Table("persona__tool", Base.metadata, Column("id", Integer))
Catalog = Table("catalog", Base.metadata, schema="public")
pdf_table = Table(rows, colWidths=widths)
"""
    assert check_sql_table_names.tenant_table_names(source) == {
        "document",
        "widget",
        "persona__tool",
    }


def test_main_reads_tables_from_the_backend_models(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text('text("SELECT id FROM chat_message")\n')
    good = tmp_path / "good.py"
    good.write_text("select(ChatMessage.id)\n")

    assert check_sql_table_names.main([str(good)]) == 0
    assert check_sql_table_names.main([str(bad)]) == 1
    assert f"{bad}:1: " in capsys.readouterr().out
