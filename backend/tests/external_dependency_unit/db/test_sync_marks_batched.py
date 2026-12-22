"""The bulk marks for metadata sync update a pair's documents in batches. A
role with statement_timeout = '60s' failed one UPDATE over every document of a
pair with millions of documents."""

from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import Table, Update, delete, event
from sqlalchemy.engine import ExecutionContext
from sqlalchemy.orm import Session

from ee.onyx.db.external_perm import ExternalUserGroup, upsert_external_groups
from onyx.access.models import ExternalAccess
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document as ConnectorDocument
from onyx.connectors.models import IndexAttemptMetadata
from onyx.db.document import (
    mark_cc_pair_documents_for_sync__no_commit,
    upsert_document_by_connector_credential_pair,
)
from onyx.db.enums import AccessType
from onyx.db.models import ConnectorCredentialPair, Document
from onyx.indexing.indexing_pipeline import _upsert_documents_in_db
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)
from tests.external_dependency_unit.permission_sync.conftest import (
    running_group_sync_attempt,
)

SOURCE = DocumentSource.GOOGLE_DRIVE
DOC_ID_PREFIX = "batched-mark-doc-"
GROUP_ID = f"folder-{uuid4().hex}"
BATCH_SIZE = 2
INDEXED_DOC_COUNT = 5
EARLIER = datetime(2020, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def cc_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session, source=SOURCE)
    pair.access_type = AccessType.SYNC
    db_session.commit()
    try:
        yield pair
    finally:
        db_session.rollback()
        cleanup_cc_pair(db_session, pair)
        db_session.execute(
            delete(Document).where(Document.id.startswith(DOC_ID_PREFIX))
        )
        db_session.commit()


def _index_docs(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> tuple[list[str], str]:
    """INDEXED_DOC_COUNT indexed documents and one document without a chunk
    count, all with an early last_modified."""
    doc_ids = [f"{DOC_ID_PREFIX}{uuid4().hex}" for _ in range(INDEXED_DOC_COUNT + 1)]
    _upsert_documents_in_db(
        [
            ConnectorDocument(
                id=doc_id,
                source=SOURCE,
                sections=[],
                semantic_identifier=doc_id,
                metadata={},
                external_access=ExternalAccess(
                    external_user_emails=set(),
                    external_user_group_ids={GROUP_ID},
                    is_public=False,
                ),
            )
            for doc_id in doc_ids
        ],
        IndexAttemptMetadata(
            connector_id=cc_pair.connector_id,
            credential_id=cc_pair.credential_id,
        ),
        db_session,
    )
    upsert_document_by_connector_credential_pair(
        db_session, cc_pair.connector_id, cc_pair.credential_id, doc_ids
    )
    indexed_ids, unindexed_id = doc_ids[:-1], doc_ids[-1]
    for doc_id in doc_ids:
        doc = db_session.get(Document, doc_id)
        assert doc is not None
        doc.chunk_count = 1 if doc_id in indexed_ids else None
        doc.last_modified = EARLIER
    db_session.commit()
    return indexed_ids, unindexed_id


@contextmanager
def _document_update_row_counts(db_session: Session) -> Iterator[list[int]]:
    row_counts: list[int] = []

    def record(
        conn: Any,  # noqa: ARG001
        cursor: Any,
        statement: str,  # noqa: ARG001
        parameters: Any,  # noqa: ARG001
        context: ExecutionContext,
        executemany: bool,  # noqa: ARG001
    ) -> None:
        # A tenant session renders the table with its schema, so match the
        # compiled statement's table, not the SQL text.
        compiled = context.compiled
        if (
            context.isupdate
            and compiled is not None
            and isinstance(compiled.statement, Update)
            and isinstance(compiled.statement.table, Table)
            and compiled.statement.table.name == Document.__tablename__
        ):
            row_counts.append(cursor.rowcount)

    engine = db_session.get_bind()
    event.listen(engine, "after_cursor_execute", record)
    try:
        yield row_counts
    finally:
        event.remove(engine, "after_cursor_execute", record)


def _mark_pair(db_session: Session, cc_pair: ConnectorCredentialPair) -> None:
    mark_cc_pair_documents_for_sync__no_commit(db_session, [cc_pair.id])
    db_session.commit()


def _make_group_public(db_session: Session, cc_pair: ConnectorCredentialPair) -> None:
    with running_group_sync_attempt(db_session, cc_pair.id) as attempt_id:
        upsert_external_groups(
            db_session,
            cc_pair.id,
            [ExternalUserGroup(id=GROUP_ID, user_emails=[], gives_anyone_access=True)],
            SOURCE,
            attempt_id,
        )


@pytest.mark.parametrize(
    "mark",
    [_mark_pair, _make_group_public],
    ids=["cc_pair_mark", "group_mark"],
)
def test_marks_update_documents_in_batches(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    mark: Callable[[Session, ConnectorCredentialPair], None],
) -> None:
    indexed_ids, unindexed_id = _index_docs(db_session, cc_pair)

    with (
        patch("onyx.db.document._SYNC_MARK_BATCH_SIZE", BATCH_SIZE),
        _document_update_row_counts(db_session) as row_counts,
    ):
        mark(db_session, cc_pair)

    assert sum(row_counts) == INDEXED_DOC_COUNT
    assert max(row_counts) <= BATCH_SIZE

    db_session.expire_all()
    for doc_id in indexed_ids:
        doc = db_session.get(Document, doc_id)
        assert doc is not None and doc.last_modified is not None
        assert doc.last_modified > EARLIER + timedelta(days=1)
    unindexed = db_session.get(Document, unindexed_id)
    assert unindexed is not None
    assert unindexed.last_modified == EARLIER
