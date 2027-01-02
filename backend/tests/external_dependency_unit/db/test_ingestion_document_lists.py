"""The ingestion API lists can have 100,000 rows, so they read three columns
and build no ORM objects."""

from uuid import uuid4

from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.db.document import get_documents_by_cc_pair, get_ingestion_documents
from onyx.db.models import Document, DocumentByConnectorCredentialPair
from tests.external_dependency_unit.indexing_helpers import make_cc_pair


def test_lists_read_the_answer_columns_only(db_session: Session) -> None:
    pair = make_cc_pair(db_session, DocumentSource.INGESTION_API, commit=False)
    prefix = uuid4().hex
    own = (f"{prefix}-own", "Own", "https://example.com/own")
    connector_only = (f"{prefix}-connector", "From a connector", None)
    other_pair = (f"{prefix}-other", "Of another pair", None)
    for document_id, semantic_id, link in (own, connector_only, other_pair):
        db_session.add(
            Document(
                id=document_id,
                semantic_id=semantic_id,
                link=link,
                from_ingestion_api=document_id != connector_only[0],
            )
        )
    db_session.flush()
    for document_id in (own[0], connector_only[0]):
        db_session.add(
            DocumentByConnectorCredentialPair(
                id=document_id,
                connector_id=pair.connector_id,
                credential_id=pair.credential_id,
                has_been_indexed=True,
            )
        )
    db_session.flush()
    pair_id = pair.id
    db_session.expunge_all()

    of_pair = get_documents_by_cc_pair(pair_id, db_session)
    ingested = get_ingestion_documents(db_session)

    assert sorted((doc.id, doc.semantic_id, doc.link) for doc in of_pair) == [
        connector_only,
        own,
    ]
    assert sorted(
        (doc.id, doc.semantic_id, doc.link)
        for doc in ingested
        if doc.id.startswith(prefix)
    ) == [other_pair, own]
    assert not any(isinstance(row, Document) for row in db_session)
