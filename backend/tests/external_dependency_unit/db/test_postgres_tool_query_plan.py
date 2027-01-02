"""Query plans of the postgres_query document queries on a skewed corpus.

One large connector and many small ones make Postgres underestimate the
large pair when a query joins the pair table. On large deployments it then
visited every document of that pair to apply a selective date filter, and the
query timed out.
"""

from collections.abc import Callable, Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete, event, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
)
from onyx.db.postgres_tool import count_documents_for_tool, query_documents_for_tool
from onyx.db.postgres_tool_models import DocumentScope
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

_LARGE_PAIR_DOCS = 40_000
_SMALL_PAIRS = 40
_SMALL_PAIR_DOCS = 25
_RECENT_DOCS = 50


@pytest.fixture
def skewed_pairs(
    db_session: Session,
) -> Generator[tuple[ConnectorCredentialPair, str], None, None]:
    prefix = f"plan-{uuid4().hex[:8]}-"
    pairs = [make_cc_pair(db_session) for _ in range(_SMALL_PAIRS + 1)]
    large = pairs[0]
    try:
        params_by_pair = [
            {
                "prefix": f"{prefix}{pair.id}-",
                "size": _LARGE_PAIR_DOCS if pair is large else _SMALL_PAIR_DOCS,
                # Only the large pair has recent documents.
                "recent": _RECENT_DOCS if pair is large else 0,
                "connector_id": pair.connector_id,
                "credential_id": pair.credential_id,
            }
            for pair in pairs
        ]
        for params in params_by_pair:
            db_session.execute(
                text(
                    "INSERT INTO document (id, boost, hidden, semantic_id, doc_updated_at) "
                    "SELECT :prefix || i, 0, false, 'doc ' || i, "
                    "CASE WHEN i <= :recent THEN now() - interval '1 day' "
                    "ELSE now() - interval '400 days' END "
                    "FROM generate_series(1, :size) i"
                ),
                params,
            )
        # The pair rows below check their foreign key to document once per row.
        # A connection that an earlier test used can hold a plan for that check
        # from when the table was small: a sequential scan. ANALYZE drops the plan.
        db_session.execute(text("ANALYZE document"))
        for params in params_by_pair:
            db_session.execute(
                text(
                    "INSERT INTO document_by_connector_credential_pair "
                    "(id, connector_id, credential_id, has_been_indexed) "
                    "SELECT :prefix || i, :connector_id, :credential_id, true "
                    "FROM generate_series(1, :size) i"
                ),
                params,
            )
        db_session.commit()
        db_session.execute(text("ANALYZE document"))
        db_session.execute(text("ANALYZE document_by_connector_credential_pair"))
        # Statistics are transactional: a rollback would drop them.
        db_session.commit()
        yield large, prefix
    finally:
        db_session.rollback()
        db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.id.startswith(prefix)
            )
        )
        db_session.execute(delete(Document).where(Document.id.startswith(prefix)))
        db_session.commit()
        for pair in pairs:
            cleanup_cc_pair(db_session, pair)


def _pair_row_underestimates(plan: dict[str, Any]) -> list[float]:
    """Actual over estimated rows per loop of each scan of the pair table."""
    ratios = [
        plan["Actual Rows"] / max(plan["Plan Rows"], 1)
        for _ in [None]
        if plan.get("Relation Name") == "document_by_connector_credential_pair"
    ]
    for child in plan.get("Plans", []):
        ratios.extend(_pair_row_underestimates(child))
    return ratios


def _plan_of(
    db_session: Session,
    read: Callable[[], object],
    marker: str,
    prepare: Callable[[], object] = lambda: None,
) -> dict[str, Any]:
    """The plan of the last statement that `read` sends with `marker` in it.
    `prepare` runs first in each transaction, and rolls back with it."""
    statements: list[tuple[str, Any]] = []

    def capture(
        conn: Connection,  # noqa: ARG001
        cursor: Any,  # noqa: ARG001
        statement: str,
        parameters: Any,
        context: Any,  # noqa: ARG001
        executemany: bool,  # noqa: ARG001
    ) -> None:
        if marker in statement:
            statements.append((statement, parameters))

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        prepare()
        read()
    finally:
        event.remove(engine, "before_cursor_execute", capture)
        db_session.rollback()

    statement, parameters = statements[-1]
    prepare()
    raw = db_session.connection().connection.cursor()
    try:
        raw.execute(
            "EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) " + statement, parameters
        )
        row = raw.fetchone()
        assert row is not None
        return row[0][0]["Plan"]
    finally:
        raw.close()
        db_session.rollback()


def _document_rows_read(plan: dict[str, Any]) -> int:
    """The rows that the scans of the table visit, discarded ones included."""
    rows = 0
    if plan.get("Relation Name") == "document":
        rows = plan["Actual Loops"] * (
            plan["Actual Rows"]
            + plan.get("Rows Removed by Filter", 0)
            + plan.get("Rows Removed by Index Recheck", 0)
        )
    return rows + sum(_document_rows_read(child) for child in plan.get("Plans", []))


def _pair_table_lookups(plan: dict[str, Any]) -> int:
    lookups = 0
    if plan.get("Relation Name") == "document_by_connector_credential_pair":
        lookups = plan["Actual Loops"]
    return lookups + sum(_pair_table_lookups(child) for child in plan.get("Plans", []))


@pytest.mark.usefixtures("skewed_pairs")
def test_planner_sees_the_size_of_a_large_pair(db_session: Session) -> None:
    def count_recent() -> None:
        count = count_documents_for_tool(
            db_session,
            None,
            [],
            updated_after=datetime.now(timezone.utc) - timedelta(days=7),
            scope=DocumentScope(),
        )
        assert count >= _RECENT_DOCS

    ratios = _pair_row_underestimates(
        _plan_of(db_session, count_recent, "SELECT count(*)")
    )
    assert ratios
    assert max(ratios) < 10


@pytest.mark.usefixtures("skewed_pairs")
def test_newest_listing_reads_only_its_page(db_session: Session) -> None:
    after = None
    for _ in range(3):

        def list_page() -> None:
            nonlocal after
            page = query_documents_for_tool(db_session, None, [], after=after, limit=25)
            assert len(page.rows) == 25
            after = page.next_cursor

        plan = _plan_of(db_session, list_page, "doc_metadata")
        assert _document_rows_read(plan) < 100


@pytest.mark.usefixtures("skewed_pairs")
def test_newest_listing_looks_up_each_document_once_without_statistics(
    db_session: Session,
) -> None:
    """Such as just after a restore. The planner then takes the connector table
    for tiny, and a plan that starts from it looks up each document one time for
    each connector."""

    def drop_statistics() -> None:
        db_session.execute(
            text(
                "DELETE FROM pg_statistic WHERE starelid IN ('document'::regclass, "
                "'document_by_connector_credential_pair'::regclass, "
                "'connector'::regclass)"
            )
        )
        db_session.execute(
            text(
                "UPDATE pg_class SET reltuples = -1, relpages = 0 WHERE oid IN "
                "('document'::regclass, "
                "'document_by_connector_credential_pair'::regclass)"
            )
        )
        db_session.execute(
            text(
                "UPDATE pg_class SET reltuples = 1, relpages = 1 "
                "WHERE oid = 'connector'::regclass"
            )
        )

    def list_page() -> None:
        assert len(query_documents_for_tool(db_session, None, [], limit=25).rows) == 25

    plan = _plan_of(db_session, list_page, "doc_metadata", drop_statistics)
    assert _pair_table_lookups(plan) < 100
