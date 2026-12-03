"""The chunk boost update of the post-index step: one statement for a batch,
with the results of a per-chunk update. Uses real Postgres."""

from uuid import uuid4

from sqlalchemy.orm import Session

from onyx.db.chunk import update_chunk_boost_components__no_commit
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ChunkStats
from onyx.db.models import Document as DbDocument
from onyx.indexing.models import UpdatableChunkData


def test_chunk_boosts_are_stored_in_one_statement(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    executed_sql: list[str],
) -> None:
    doc_id = f"write-lock-boost-{uuid4().hex[:8]}"
    try:
        with get_session_with_current_tenant() as setup:
            setup.add(DbDocument(id=doc_id, semantic_id=doc_id))
            setup.flush()
            setup.add(
                ChunkStats(
                    document_id=doc_id, chunk_in_doc_id=0, information_content_boost=0.5
                )
            )
            setup.commit()
        executed_sql.clear()

        update_chunk_boost_components__no_commit(
            chunk_data=[
                # A stored chunk takes the new score, even a neutral one. A large
                # chunk repeats the id of its first chunk; the last score wins.
                UpdatableChunkData(chunk_id=0, document_id=doc_id, boost_score=0.9),
                UpdatableChunkData(chunk_id=0, document_id=doc_id, boost_score=1.0),
                # A new chunk with a neutral score gets no row.
                UpdatableChunkData(chunk_id=1, document_id=doc_id, boost_score=1.0),
                # A new chunk with another score gets a row.
                UpdatableChunkData(chunk_id=2, document_id=doc_id, boost_score=0.25),
                # NUL characters are dropped, as from the document id itself, so
                # these two are one chunk.
                UpdatableChunkData(chunk_id=3, document_id=doc_id, boost_score=0.5),
                UpdatableChunkData(
                    chunk_id=3, document_id=f"{doc_id}\x00", boost_score=0.75
                ),
            ],
            db_session=db_session,
        )
        db_session.commit()

        assert len([sql for sql in executed_sql if "chunk_stats" in sql]) == 1
        stored = {
            stats.id: stats.information_content_boost
            for stats in db_session.query(ChunkStats).filter(
                ChunkStats.document_id == doc_id
            )
        }
        assert stored == {
            f"{doc_id}__0": 1.0,
            f"{doc_id}__2": 0.25,
            f"{doc_id}__3": 0.75,
        }
    finally:
        db_session.rollback()
        db_session.query(ChunkStats).filter(ChunkStats.document_id == doc_id).delete()
        db_session.query(DbDocument).filter(DbDocument.id == doc_id).delete()
        db_session.commit()
