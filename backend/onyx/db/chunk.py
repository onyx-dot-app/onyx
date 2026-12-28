from sqlalchemy import Float, Integer, delete, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.orm import Session

from onyx.db.models import ChunkStats, NullFilteredString
from onyx.indexing.models import UpdatableChunkData


def update_chunk_boost_components__no_commit(
    chunk_data: list[UpdatableChunkData],
    db_session: Session,
) -> None:
    """Stores the boost score of each chunk in one statement. A chunk with no
    row and a neutral score gets no row. When a chunk id repeats (a large
    chunk shares the id of its first chunk), the last score wins."""
    for data in chunk_data:
        if data.chunk_id < 0:
            raise ValueError(f"Chunk ID is empty for chunk {data}")
    # Keyed as stored: NullFilteredString drops NUL characters from the ids.
    chunk_data = list(
        {
            (data.document_id.replace("\x00", ""), data.chunk_id): data
            for data in chunk_data
        }.values()
    )
    if not chunk_data:
        return

    rows = (
        func.unnest(
            literal(
                [f"{data.document_id}__{data.chunk_id}" for data in chunk_data],
                ARRAY(NullFilteredString),
            ),
            literal(
                [data.document_id for data in chunk_data], ARRAY(NullFilteredString)
            ),
            literal([data.chunk_id for data in chunk_data], ARRAY(Integer)),
            literal([data.boost_score for data in chunk_data], ARRAY(Float)),
        )
        .table_valued("id", "document_id", "chunk_in_doc_id", "score")
        .render_derived()
    )
    stmt = insert(ChunkStats).from_select(
        [
            ChunkStats.id,
            ChunkStats.document_id,
            ChunkStats.chunk_in_doc_id,
            ChunkStats.information_content_boost,
            ChunkStats.last_modified,
        ],
        select(
            rows.c.id,
            rows.c.document_id,
            rows.c.chunk_in_doc_id,
            rows.c.score,
            func.now(),
        ).where(
            or_(
                rows.c.score != 1.0,
                select(ChunkStats.id).where(ChunkStats.id == rows.c.id).exists(),
            )
        ),
    )
    db_session.execute(
        stmt.on_conflict_do_update(
            index_elements=[ChunkStats.id],
            set_={
                ChunkStats.information_content_boost: stmt.excluded.information_content_boost,
                ChunkStats.last_modified: func.now(),
            },
        )
    )


def delete_chunk_stats_by_connector_credential_pair__no_commit(
    db_session: Session, document_ids: list[str]
) -> None:
    """This deletes just chunk stats in postgres."""
    stmt = delete(ChunkStats).where(ChunkStats.document_id.in_(document_ids))

    db_session.execute(stmt)
