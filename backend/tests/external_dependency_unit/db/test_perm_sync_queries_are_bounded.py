"""The permission syncs read every document of a cc-pair, which can hold
millions. Each command must read a bounded number of rows: a role with
statement_timeout = '60s' cancels a command that reads them all, and then the
whole sync fails."""

from collections.abc import Callable, Generator
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import event, func, insert, literal, select, text
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from ee.onyx.db.connector_credential_pair import (
    PermSyncPendingPair,
    clear_perm_sync_pending__no_commit,
)
from ee.onyx.db.external_perm import fetch_referenced_external_group_ids_for_cc_pair
from onyx.configs.constants import DocumentSource
from onyx.db.document import (
    get_document_ids_for_connector_credential_pair,
    get_documents_for_connector_credential_pair_limited_columns,
)
from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
)
from onyx.db.utils import SortOrder
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

DOC_COUNT = 20000
BATCH_SIZE = 50
GROUP_COUNT = 7
MARKED_AT = datetime(2020, 1, 1, tzinfo=timezone.utc)
_DOCUMENT_TABLES = {
    Document.__tablename__,
    DocumentByConnectorCredentialPair.__tablename__,
}
# These read all their input before they return the first row.
_BLOCKING_NODES = {
    "Sort",
    "Incremental Sort",
    "Aggregate",
    "Unique",
    "SetOp",
    "Hash",
}


@pytest.fixture
def cc_pairs(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[tuple[ConnectorCredentialPair, ConnectorCredentialPair], None, None]:
    """Two pairs with DOC_COUNT documents each. Only the documents of the second
    wait for metadata sync."""
    pairs = [make_cc_pair(db_session, source=DocumentSource.SMB) for _ in range(2)]
    db_session.commit()
    try:
        synced, waiting = pairs
        _add_documents__no_commit(db_session, synced, last_synced=func.now())
        _add_documents__no_commit(db_session, waiting, last_synced=None)
        # The planner needs the size of the tables to choose as it does in production.
        db_session.execute(text("ANALYZE document"))
        db_session.execute(text("ANALYZE document_by_connector_credential_pair"))
        yield synced, waiting
    finally:
        # Also removes the documents, which no test commits.
        db_session.rollback()
        for pair in pairs:
            cleanup_cc_pair(db_session, pair)
        db_session.commit()


def _doc_id(pair: ConnectorCredentialPair, number: Any) -> Any:
    return func.concat(f"bounded-{pair.id}-", number)


def _add_documents__no_commit(
    db_session: Session, pair: ConnectorCredentialPair, last_synced: Any
) -> None:
    number = func.generate_series(1, DOC_COUNT).column_valued("number")
    db_session.execute(
        insert(Document).from_select(
            [
                "id",
                "semantic_id",
                "chunk_count",
                "external_user_group_ids",
                "last_modified",
                "last_synced",
            ],
            select(
                _doc_id(pair, number),
                literal("doc"),
                literal(1),
                array([func.concat("smb_group-", number % GROUP_COUNT), "other_x"]),
                # Not in the order of the ids
                literal(MARKED_AT) - func.make_interval(0, 0, 0, 0, 0, number),
                last_synced,
            ),
        )
    )
    db_session.execute(
        insert(DocumentByConnectorCredentialPair).from_select(
            ["id", "connector_id", "credential_id", "has_been_indexed"],
            select(
                _doc_id(pair, number),
                literal(pair.connector_id),
                literal(pair.credential_id),
                literal(True),
            ),
        )
    )


def _nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return [plan] + [node for child in plan.get("Plans", []) for node in _nodes(child)]


def _unbounded_reads(db_session: Session, run: Callable[[], object]) -> list[str]:
    """Runs `run` and describes each part of its statements that reads more than
    a batch in one command."""
    problems: list[str] = []

    def explain(
        conn: Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,  # noqa: ARG001
        executemany: bool,  # noqa: ARG001
    ) -> None:
        # Postgres runs a cursor one batch at a time, so only a node that needs
        # all its input first makes a fetch unbounded. Another statement runs to
        # its end, so the document rows that it reads count.
        # Only a server-side cursor has a name in psycopg2.
        is_cursor = cursor.name is not None
        prefix = (
            "EXPLAIN (FORMAT JSON) DECLARE plan CURSOR FOR"
            if is_cursor
            else "EXPLAIN (ANALYZE, FORMAT JSON)"
        )
        with closing(conn.connection.cursor()) as explain_cursor:
            explain_cursor.execute("SAVEPOINT explain")
            explain_cursor.execute(f"{prefix} {statement}", parameters)
            [(explained,)] = explain_cursor.fetchall()
            nodes = _nodes(explained[0]["Plan"])
            explain_cursor.execute("ROLLBACK TO SAVEPOINT explain")
        for node in nodes:
            if is_cursor:
                if node["Node Type"] in _BLOCKING_NODES and any(
                    child.get("Relation Name") in _DOCUMENT_TABLES
                    for child in _nodes(node)
                ):
                    problems.append(f"{node['Node Type']}: {statement}")
                continue
            if node.get("Relation Name") not in _DOCUMENT_TABLES:
                continue
            rows_read = node["Actual Loops"] * (
                node["Actual Rows"] + node.get("Rows Removed by Filter", 0)
            )
            if rows_read > BATCH_SIZE:
                problems.append(f"{rows_read} rows: {statement}")

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", explain)
    try:
        run()
    finally:
        event.remove(connection, "before_cursor_execute", explain)
    return problems


@pytest.fixture(autouse=True)
def small_batches() -> Generator[None, None, None]:
    with (
        patch("onyx.db.document._CC_PAIR_READ_BATCH_SIZE", BATCH_SIZE),
        patch("onyx.db.document._UNSYNCED_PAGE_SIZE", BATCH_SIZE),
        patch("ee.onyx.db.external_perm._READ_BATCH_SIZE", BATCH_SIZE),
    ):
        yield


CcPairs = tuple[ConnectorCredentialPair, ConnectorCredentialPair]


def test_document_ids(db_session: Session, cc_pairs: CcPairs) -> None:
    pair, _ = cc_pairs
    ids: list[str] = []
    assert not _unbounded_reads(
        db_session,
        lambda: ids.extend(
            get_document_ids_for_connector_credential_pair(
                db_session, pair.connector_id, pair.credential_id
            )
        ),
    )
    assert sorted(ids) == sorted(
        f"bounded-{pair.id}-{number}" for number in range(1, DOC_COUNT + 1)
    )


@pytest.mark.parametrize("sort_order", [None, SortOrder.ASC, SortOrder.DESC])
def test_document_rows(
    db_session: Session, cc_pairs: CcPairs, sort_order: SortOrder | None
) -> None:
    pair, _ = cc_pairs
    ids: list[str] = []
    assert not _unbounded_reads(
        db_session,
        lambda: ids.extend(
            row.id
            for row in get_documents_for_connector_credential_pair_limited_columns(
                db_session, pair.connector_id, pair.credential_id, sort_order
            )
        ),
    )
    # The document with the highest number was modified first.
    newest_first = [f"bounded-{pair.id}-{number}" for number in range(1, DOC_COUNT + 1)]
    if sort_order is None:
        assert sorted(ids) == sorted(newest_first)
    elif sort_order == SortOrder.DESC:
        assert ids == newest_first
    else:
        assert ids == newest_first[::-1]


def test_referenced_group_ids(db_session: Session, cc_pairs: CcPairs) -> None:
    pair, _ = cc_pairs
    group_ids: set[str] = set()
    assert not _unbounded_reads(
        db_session,
        lambda: group_ids.update(
            fetch_referenced_external_group_ids_for_cc_pair(db_session, pair, "smb_")
        ),
    )
    assert group_ids == {f"smb_group-{number}" for number in range(GROUP_COUNT)}


def test_clear_perm_sync_pending(db_session: Session, cc_pairs: CcPairs) -> None:
    synced, _ = cc_pairs
    for pair in cc_pairs:
        pair.perm_sync_pending_since = MARKED_AT
        pair.last_time_perm_sync = MARKED_AT + timedelta(seconds=1)
    db_session.flush()
    cleared: set[int] = set()
    pages: list[None] = []
    assert not _unbounded_reads(
        db_session,
        lambda: cleared.update(
            clear_perm_sync_pending__no_commit(
                db_session,
                [
                    PermSyncPendingPair(
                        cc_pair_id=pair.id, needs_doc_sync=True, needs_group_sync=False
                    )
                    for pair in cc_pairs
                ],
                on_page=lambda: pages.append(None),
            )
        ),
    )
    assert cleared == {synced.id}
    # One pass over the backlog, with a call after each full page
    waiting_doc_count = db_session.scalar(
        select(func.count()).where(Document.last_synced.is_(None))
    )
    assert waiting_doc_count is not None and waiting_doc_count >= DOC_COUNT
    assert len(pages) == waiting_doc_count // BATCH_SIZE
