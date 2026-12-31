"""When a group's public access changes, group sync finds the documents that
grant access to the group. Without an index on external_user_group_ids, that
lookup reads every document of the cc-pair, and a role with
statement_timeout = '60s' cancelled it on a pair with millions of documents. A
lookup of many groups at once does the same, because the planner then does not
use the index. So does a join with connector_credential_pair, which has no
statistics on a new database."""

from collections.abc import Generator
from contextlib import closing
from typing import Any

import pytest
from sqlalchemy import event, func, insert, literal, select, text
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from ee.onyx.db.external_perm import _mark_group_documents_for_sync__no_commit
from onyx.configs.constants import DocumentSource
from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
)
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

DOC_COUNT = 20000
# As many groups as one group sync batch can hold
GROUP_COUNT = 100
DOC_ID_PREFIX = "group-lookup-plan-doc-"
GROUP_INDEX = "ix_document_external_user_group_ids"


@pytest.fixture
def cc_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session, source=DocumentSource.GOOGLE_DRIVE)
    db_session.commit()
    try:
        yield pair
    finally:
        # Also removes the documents, which no test commits.
        db_session.rollback()
        cleanup_cc_pair(db_session, pair)
        db_session.commit()


def _add_documents__no_commit(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    number = func.generate_series(1, DOC_COUNT).column_valued("number")
    doc_id = func.concat(DOC_ID_PREFIX, number)
    db_session.execute(
        insert(Document).from_select(
            ["id", "semantic_id", "chunk_count", "external_user_group_ids"],
            select(
                doc_id,
                literal("doc"),
                literal(1),
                array([func.concat("google_drive_folder-", number)]),
            ),
        )
    )
    db_session.execute(
        insert(DocumentByConnectorCredentialPair).from_select(
            ["id", "connector_id", "credential_id", "has_been_indexed"],
            select(
                doc_id,
                literal(cc_pair.connector_id),
                literal(cc_pair.credential_id),
                literal(True),
            ),
        )
    )
    # New index entries wait in a list that each lookup reads in full. On a table
    # this small, that makes the index look slower than a scan.
    db_session.execute(select(func.gin_clean_pending_list(GROUP_INDEX)))
    # The planner needs the size of the tables to choose as it does in production.
    db_session.execute(text("ANALYZE document"))
    db_session.execute(text("ANALYZE document_by_connector_credential_pair"))


def _index_names(plan: dict[str, Any]) -> set[str]:
    names = {plan["Index Name"]} if "Index Name" in plan else set()
    return names.union(*(_index_names(child) for child in plan.get("Plans", [])))


def test_group_document_lookup_uses_the_group_index(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    _add_documents__no_commit(db_session, cc_pair)
    plans: list[dict[str, Any]] = []

    def explain(
        conn: Connection,
        cursor: Any,  # noqa: ARG001
        statement: str,
        parameters: Any,
        context: Any,  # noqa: ARG001
        executemany: bool,  # noqa: ARG001
    ) -> None:
        # Explained as a cursor, because Postgres plans a cursor differently.
        if statement.startswith("SELECT") and " && " in statement:
            with closing(conn.connection.cursor()) as explain_cursor:
                explain_cursor.execute(
                    f"EXPLAIN (FORMAT JSON) DECLARE plan CURSOR FOR {statement}",
                    parameters,
                )
                [(explained,)] = explain_cursor.fetchall()
                plans.append(explained[0]["Plan"])

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", explain)
    try:
        _mark_group_documents_for_sync__no_commit(
            db_session,
            cc_pair.id,
            [f"google_drive_unused-{number}" for number in range(GROUP_COUNT)],
        )
    finally:
        event.remove(connection, "before_cursor_execute", explain)

    assert len(plans) == GROUP_COUNT
    assert all(GROUP_INDEX in _index_names(plan) for plan in plans)
