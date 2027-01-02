import contextlib
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from itertools import chain
from typing import Any, NamedTuple, TypeVar
from uuid import UUID

from psycopg2.errors import QueryCanceled
from sqlalchemy import (
    BigInteger,
    Boolean,
    CompoundSelect,
    DateTime,
    Integer,
    Result,
    Row,
    ScalarResult,
    Select,
    String,
    and_,
    case,
    cast,
    column,
    delete,
    exists,
    func,
    literal,
    or_,
    select,
    text,
    true,
    tuple_,
    update,
    values,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.expression import null

from onyx.access.models import ExternalAccess
from onyx.access.utils import build_ext_group_names_for_storage
from onyx.configs.app_configs import DB_YIELD_PER_DEFAULT
from onyx.configs.constants import DEFAULT_BOOST, DocumentSource
from onyx.db.chunk import delete_chunk_stats_by_connector_credential_pair__no_commit
from onyx.db.connector_credential_pair import get_connector_credential_pair_from_id
from onyx.db.document_access import apply_document_access_filter
from onyx.db.entities import (
    delete_from_kg_entities__no_commit,
    delete_from_kg_entities_extraction_staging__no_commit,
)
from onyx.db.enums import AccessType, ConnectorCredentialPairStatus
from onyx.db.feedback import delete_document_feedback_for_documents__no_commit
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    DocumentByConnectorCredentialPair,
    FileRecord,
    IndexAttempt,
    IndexAttemptError,
    User,
    UserGroup__CCPairDataAccess,
    UserGroup__ConnectorCredentialPair,
)
from onyx.db.models import Document as DbDocument
from onyx.db.relationships import (
    delete_from_kg_relationships__no_commit,
    delete_from_kg_relationships_extraction_staging__no_commit,
)
from onyx.db.tag import delete_document_tags_for_documents__no_commit
from onyx.db.utils import DocumentRow, SortOrder, model_to_dict
from onyx.document_index.document_metadata import DocumentMetadata
from onyx.file_processing.file_types import OnyxFileExtensions, OnyxMimeTypes
from onyx.file_store.staging import delete_files_best_effort
from onyx.kg.models import KGStage
from onyx.server.documents.models import (
    CCPairDocumentTypeBreakdown,
    ConnectorCredentialPairIdentifier,
    DocumentTypeCount,
)
from onyx.utils.batching import batch_generator
from onyx.utils.logger import setup_logger

logger = setup_logger()

ONE_HOUR_IN_SECONDS = 60 * 60


def check_docs_exist(db_session: Session) -> bool:
    stmt = select(exists(DbDocument))
    result = db_session.execute(stmt)
    return result.scalar() or False


def count_documents(db_session: Session) -> int:
    """How many documents the workspace has indexed."""
    return db_session.scalar(select(func.count(DbDocument.id))) or 0


def count_documents_by_needs_sync(session: Session) -> int:
    """Get the count of all documents where:
    1. last_modified is newer than last_synced
    2. last_synced is null (meaning we've never synced)
    AND the document has a relationship with a connector/credential pair

    TODO: The documents without a relationship with a connector/credential pair
    should be cleaned up somehow eventually.

    This function executes the query and returns the count of
    documents matching the criteria."""

    return (
        session.query(DbDocument.id)
        .filter(
            or_(
                DbDocument.last_modified > DbDocument.last_synced,
                DbDocument.last_synced.is_(None),
            )
        )
        .count()
    )


def count_secondary_only_sync_pending_documents(db_session: Session) -> int:
    """Global count of docs whose deferred FUTURE metadata sync hasn't drained (via
    ix_document_secondary_only_sync_pending)."""
    return db_session.execute(
        select(func.count()).where(DbDocument.secondary_only_sync_pending.is_(True))
    ).scalar_one()


def filter_document_ids_with_indexable_cc_pair(
    db_session: Session, document_ids: Collection[str]
) -> set[str]:
    """The documents with an owning cc_pair that is indexable (the doc can still
    be ported to FUTURE). The sync task uses this to skip deferring an un-portable
    doc's FUTURE write — an INVALID/DELETING-only doc's deferred flag would never
    clear."""
    if not document_ids:
        return set()
    return set(
        db_session.scalars(
            select(DocumentByConnectorCredentialPair.id)
            .join(
                ConnectorCredentialPair,
                and_(
                    DocumentByConnectorCredentialPair.connector_id
                    == ConnectorCredentialPair.connector_id,
                    DocumentByConnectorCredentialPair.credential_id
                    == ConnectorCredentialPair.credential_id,
                ),
            )
            .where(
                DocumentByConnectorCredentialPair.id.in_(document_ids),
                ConnectorCredentialPair.status.in_(
                    ConnectorCredentialPairStatus.indexable_statuses()
                ),
            )
        )
    )


def has_secondary_only_sync_pending_documents(
    db_session: Session, cc_pair_id: int
) -> bool:
    """Whether any doc owned by the cc_pair has a deferred FUTURE sync. Stops at
    the first match, so it stays cheap on a large backlog."""
    return bool(
        db_session.scalar(
            select(
                select(DbDocument.id)
                .join(
                    DocumentByConnectorCredentialPair,
                    DbDocument.id == DocumentByConnectorCredentialPair.id,
                )
                .join(
                    ConnectorCredentialPair,
                    and_(
                        DocumentByConnectorCredentialPair.connector_id
                        == ConnectorCredentialPair.connector_id,
                        DocumentByConnectorCredentialPair.credential_id
                        == ConnectorCredentialPair.credential_id,
                    ),
                )
                .where(
                    DbDocument.secondary_only_sync_pending.is_(True),
                    ConnectorCredentialPair.id == cc_pair_id,
                )
                .exists()
            )
        )
    )


def count_documents_by_needs_sync_or_secondary_pending(session: Session) -> int:
    """count_documents_by_needs_sync plus docs whose FUTURE sync was deferred.

    The document index sync producer gates on this so a deferred-only backlog still
    generates drain tasks — a deferred doc has its needs_sync already cleared, so
    count_documents_by_needs_sync alone would miss it.

    Counts the two-leg union so each leg uses its partial index. A single
    three-way OR matches neither index and scans the whole table.
    """
    docs = construct_document_id_select_by_needs_sync_or_secondary_pending().subquery()
    return session.execute(select(func.count()).select_from(docs)).scalar_one()


def construct_document_id_select_by_needs_sync_or_secondary_pending() -> CompoundSelect:
    """Document ids that need a metadata sync, each tagged whether it is a *purely
    deferred* FUTURE sync (so the producer can drop it to LOW while a port runs).

    Two SQL-disjoint legs, unioned:
      - needs_sync rows -> tag False. These have real work and drain at normal
        priority even if also flagged deferred.
      - deferred-only rows (flagged and NOT needs_sync) -> tag True.
    A doc that is both needs_sync and deferred falls in the first leg (tag False),
    so it is never under-prioritized to LOW.
    """
    needs_sync_predicate = or_(
        DbDocument.last_modified > DbDocument.last_synced,
        DbDocument.last_synced.is_(None),
    )
    needs_sync = select(
        DbDocument.id, literal(False).label("secondary_only_sync_pending")
    ).where(needs_sync_predicate)
    deferred_only = select(
        DbDocument.id, literal(True).label("secondary_only_sync_pending")
    ).where(
        DbDocument.secondary_only_sync_pending.is_(True),
        ~needs_sync_predicate,
    )
    return needs_sync.union_all(deferred_only)


# Row type of a single-column select; untyped builders leave it unknown.
T = TypeVar("T")


def stream_document_ids(
    db_session: Session,
    stmt: Select[tuple[T]],
    yield_per: int = DB_YIELD_PER_DEFAULT,
) -> ScalarResult[T]:
    """Runs a `construct_document_id_select_*` statement and streams the ids in
    batches of `yield_per`. Returns the live result, so the rows load lazily while
    the caller iterates on `db_session`."""
    return db_session.scalars(stmt).yield_per(yield_per)


def stream_document_ids_with_secondary_pending(
    db_session: Session,
    stmt: CompoundSelect,
    yield_per: int = DB_YIELD_PER_DEFAULT,
) -> Result[tuple[str, bool]]:
    """Same as `stream_document_ids`, for the two-column statement of
    `construct_document_id_select_by_needs_sync_or_secondary_pending`."""
    return db_session.execute(stmt).yield_per(yield_per)


def construct_document_id_select_for_connector_credential_pair(
    connector_id: int, credential_id: int | None = None
) -> Select:
    initial_doc_ids_stmt = select(DocumentByConnectorCredentialPair.id).where(
        and_(
            DocumentByConnectorCredentialPair.connector_id == connector_id,
            DocumentByConnectorCredentialPair.credential_id == credential_id,
        )
    )
    stmt = (
        select(DbDocument.id).where(DbDocument.id.in_(initial_doc_ids_stmt)).distinct()
    )
    return stmt


def construct_document_select_for_connector_credential_pair(
    connector_id: int, credential_id: int | None = None
) -> Select:
    initial_doc_ids_stmt = select(DocumentByConnectorCredentialPair.id).where(
        and_(
            DocumentByConnectorCredentialPair.connector_id == connector_id,
            DocumentByConnectorCredentialPair.credential_id == credential_id,
        )
    )
    stmt = select(DbDocument).where(DbDocument.id.in_(initial_doc_ids_stmt)).distinct()
    return stmt


def get_documents_for_cc_pair(
    db_session: Session,
    cc_pair_id: int,
) -> list[DbDocument]:
    cc_pair = get_connector_credential_pair_from_id(
        db_session=db_session,
        cc_pair_id=cc_pair_id,
    )
    if not cc_pair:
        raise ValueError(f"No CC pair found with ID: {cc_pair_id}")
    stmt = construct_document_select_for_connector_credential_pair(
        connector_id=cc_pair.connector_id, credential_id=cc_pair.credential_id
    )
    return list(db_session.scalars(stmt).all())


# Reads of every document of a cc-pair read at most this many rows per command,
# so that each stays far under a statement_timeout on the role. A pair can hold
# millions of documents.
_CC_PAIR_READ_BATCH_SIZE = 5000


def _stream_document_id_batches(
    db_session: Session, connector_id: int, credential_id: int
) -> Iterator[Sequence[str]]:
    """The ids of the pair's documents, through a server-side cursor."""
    doc_ids_stmt = select(DocumentByConnectorCredentialPair.id).where(
        DocumentByConnectorCredentialPair.connector_id == connector_id,
        DocumentByConnectorCredentialPair.credential_id == credential_id,
    )
    yield from db_session.scalars(
        doc_ids_stmt.execution_options(yield_per=_CC_PAIR_READ_BATCH_SIZE)
    ).partitions()


def get_document_ids_for_connector_credential_pair(
    db_session: Session, connector_id: int, credential_id: int
) -> list[str]:
    return [
        doc_id
        for batch in _stream_document_id_batches(
            db_session, connector_id, credential_id
        )
        for doc_id in batch
    ]


def stream_document_columns_for_connector_credential_pair(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    columns: Select[Any],
) -> Iterator[Row[Any]]:
    """The rows of `columns`, a select of Document columns, for the documents of
    the pair, in no order. Each batch loads its documents by id. One cursor over
    a join is not bounded: Postgres can read a whole table into a hash before it
    returns the first row."""
    for batch in _stream_document_id_batches(db_session, connector_id, credential_id):
        yield from db_session.execute(columns.where(DbDocument.id.in_(batch)))


def get_document_ids_for_cc_pair_batch(
    db_session: Session,
    cc_pair_id: int,
    after_doc_id: str | None,
    limit: int,
    up_to_doc_id: str | None = None,
) -> list[str]:
    """An ordered page of a cc_pair's document ids, for a cursor scan.

    Returns ids `> after_doc_id` ascending, capped at `limit`. Pass the last id
    of a page back as `after_doc_id` to resume past it — the reindex port stores
    that cursor on the PortAttempt so a fresh attempt continues deterministically
    rather than restarting.
    """
    cc_pair = get_connector_credential_pair_from_id(
        db_session=db_session, cc_pair_id=cc_pair_id
    )
    if not cc_pair:
        raise ValueError(f"No CC pair found with ID: {cc_pair_id}")

    stmt = (
        select(DocumentByConnectorCredentialPair.id)
        .where(
            DocumentByConnectorCredentialPair.connector_id == cc_pair.connector_id,
            DocumentByConnectorCredentialPair.credential_id == cc_pair.credential_id,
        )
        .distinct()
        .order_by(DocumentByConnectorCredentialPair.id)
        .limit(limit)
    )
    if after_doc_id is not None:
        stmt = stmt.where(DocumentByConnectorCredentialPair.id > after_doc_id)
    if up_to_doc_id is not None:
        stmt = stmt.where(DocumentByConnectorCredentialPair.id <= up_to_doc_id)
    return list(db_session.execute(stmt).scalars().all())


class TabularRechunkTarget(NamedTuple):
    document: DbDocument
    connector_id: int
    credential_id: int
    file_type: str | None


def get_oversized_tabular_documents(
    db_session: Session,
    *,
    chunk_count_above: int,
    after_doc_id: str | None,
    limit: int,
) -> list[TabularRechunkTarget]:
    """An ordered page of tabular documents still holding more chunks than the
    current chunker could produce for one, with the cc-pair to re-index under.

    Same cursor contract as `get_document_ids_for_cc_pair_batch`: ids
    `> after_doc_id` ascending, capped at `limit`. Every page is an ordered
    document_pkey scan, so the migration costs one pass of the table over its
    whole life rather than a sort per run.

    Left out: documents whose raw file was never stored, because only a crawl
    can rebuild their sections, documents whose cc-pairs are all DELETING, and
    hidden documents, whose head `id_based_retrieval` will not return.
    """
    # One row per document, lowest cc-pair winning, as any of them would write
    # the same chunks. A LATERAL, not DISTINCT ON: that would order the join by
    # (id, connector_id, credential_id) and lose the ordered scan.
    cc_pair = (
        select(
            DocumentByConnectorCredentialPair.connector_id,
            DocumentByConnectorCredentialPair.credential_id,
        )
        .join(
            ConnectorCredentialPair,
            and_(
                ConnectorCredentialPair.connector_id
                == DocumentByConnectorCredentialPair.connector_id,
                ConnectorCredentialPair.credential_id
                == DocumentByConnectorCredentialPair.credential_id,
            ),
        )
        .where(
            DocumentByConnectorCredentialPair.id == DbDocument.id,
            ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING,
        )
        .order_by(
            DocumentByConnectorCredentialPair.connector_id,
            DocumentByConnectorCredentialPair.credential_id,
        )
        .limit(1)
        .lateral("cc_pair")
    )

    stmt = (
        select(
            DbDocument,
            cc_pair.c.connector_id,
            cc_pair.c.credential_id,
            FileRecord.file_type,
        )
        .select_from(DbDocument)
        .outerjoin(FileRecord, FileRecord.file_id == DbDocument.file_id)
        .join(cc_pair, true())
        .where(
            DbDocument.chunk_count > chunk_count_above,
            DbDocument.file_id.isnot(None),
            DbDocument.hidden.is_(False),
            or_(
                # A Drive sheet's name often has no extension; its type does.
                FileRecord.file_type.in_(sorted(OnyxMimeTypes.TABULAR_MIME_TYPES)),
                *[
                    func.lower(DbDocument.semantic_id).like(f"%{extension}")
                    for extension in sorted(OnyxFileExtensions.TABULAR_EXTENSIONS)
                ],
            ),
        )
        .order_by(DbDocument.id)
        .limit(limit)
    )
    if after_doc_id is not None:
        stmt = stmt.where(DbDocument.id > after_doc_id)

    return [
        TabularRechunkTarget(
            document=document,
            connector_id=connector_id,
            credential_id=credential_id,
            file_type=file_type,
        )
        for document, connector_id, credential_id, file_type in db_session.execute(
            stmt
        ).all()
    ]


class PortedScope(NamedTuple):
    connector_id: int
    credential_id: int
    up_to_doc_id: str | None


def sample_ported_document_ids(
    db_session: Session,
    cc_pair_scopes: Sequence[PortedScope],
    per_scope_limit: int,
) -> list[str]:
    """Gets up to `per_scope_limit` document IDs per cc_pair that its port copied.

    A scope with a None `up_to_doc_id` is skipped: that port found no documents when it
    started, so it copied nothing. Documents with a NULL chunk_count are included; the
    column was added without a backfill and the port copies them too.

    The result is the same for the same scopes on every call. A fresh random sample on
    each retry would eventually miss the gap in a partly-missing index and pass.
    """
    scope_rows = [
        (scope.connector_id, scope.credential_id, scope.up_to_doc_id)
        for scope in cc_pair_scopes
        if scope.up_to_doc_id is not None
    ]
    if per_scope_limit <= 0 or not scope_rows:
        return []

    scopes = values(
        column("connector_id", Integer),
        column("credential_id", Integer),
        column("up_to_id", String),
        name="cc_pair_scope",
    ).data(scope_rows)

    per_cc_pair = (
        select(DocumentByConnectorCredentialPair.id)
        .join(DbDocument, DbDocument.id == DocumentByConnectorCredentialPair.id)
        .where(
            DocumentByConnectorCredentialPair.connector_id == scopes.c.connector_id,
            DocumentByConnectorCredentialPair.credential_id == scopes.c.credential_id,
            or_(DbDocument.chunk_count.is_(None), DbDocument.chunk_count > 0),
            DocumentByConnectorCredentialPair.id <= scopes.c.up_to_id,
        )
        .order_by(DocumentByConnectorCredentialPair.id)
        .limit(per_scope_limit)
        .lateral("sampled_document")
    )
    stmt = select(per_cc_pair.c.id).select_from(scopes.join(per_cc_pair, true()))
    return list(db_session.execute(stmt).scalars().all())


def get_max_document_id_for_cc_pair(db_session: Session, cc_pair_id: int) -> str | None:
    """The lexicographically-max Document.id linked to this cc_pair, or None if it
    has none. The reindex port snapshots this at start as its upper bound so it
    covers the backlog as of start, not docs added during the run."""
    cc_pair = get_connector_credential_pair_from_id(
        db_session=db_session, cc_pair_id=cc_pair_id
    )
    if not cc_pair:
        return None
    return db_session.execute(
        select(func.max(DocumentByConnectorCredentialPair.id)).where(
            DocumentByConnectorCredentialPair.connector_id == cc_pair.connector_id,
            DocumentByConnectorCredentialPair.credential_id == cc_pair.credential_id,
        )
    ).scalar()


def filter_existing_cc_pair_document_ids(
    db_session: Session,
    cc_pair_id: int,
    document_ids: list[str],
) -> set[str]:
    """Of `document_ids`, the subset still linked to this cc_pair. The reindex port
    calls this before writing a batch so a doc deleted mid-batch is dropped, not
    resurrected into FUTURE."""
    if not document_ids:
        return set()
    cc_pair = get_connector_credential_pair_from_id(
        db_session=db_session, cc_pair_id=cc_pair_id
    )
    if not cc_pair:
        return set()
    stmt = select(DocumentByConnectorCredentialPair.id).where(
        DocumentByConnectorCredentialPair.connector_id == cc_pair.connector_id,
        DocumentByConnectorCredentialPair.credential_id == cc_pair.credential_id,
        DocumentByConnectorCredentialPair.id.in_(document_ids),
    )
    return set(db_session.execute(stmt).scalars().all())


def get_documents_for_connector_credential_pair_limited_columns(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    sort_order: SortOrder | None = None,
) -> Sequence[DocumentRow]:
    columns = select(
        DbDocument.id,
        DbDocument.doc_metadata,
        DbDocument.external_user_group_ids,
        DbDocument.external_user_emails,
        DbDocument.last_modified,
    )
    rows = [
        (
            row.last_modified,
            DocumentRow(
                id=row.id,
                doc_metadata=row.doc_metadata or {},
                external_user_group_ids=row.external_user_group_ids or [],
                external_user_emails=row.external_user_emails or [],
            ),
        )
        for row in stream_document_columns_for_connector_credential_pair(
            db_session, connector_id, credential_id, columns
        )
    ]
    if sort_order is not None:
        rows.sort(key=lambda row: row[0], reverse=sort_order == SortOrder.DESC)
    return [doc_row for _, doc_row in rows]


def get_documents_for_connector_credential_pair(
    db_session: Session, connector_id: int, credential_id: int, limit: int | None = None
) -> Sequence[DbDocument]:
    initial_doc_ids_stmt = select(DocumentByConnectorCredentialPair.id).where(
        and_(
            DocumentByConnectorCredentialPair.connector_id == connector_id,
            DocumentByConnectorCredentialPair.credential_id == credential_id,
        )
    )
    stmt = select(DbDocument).where(DbDocument.id.in_(initial_doc_ids_stmt)).distinct()
    if limit:
        stmt = stmt.limit(limit)
    return db_session.scalars(stmt).all()


def get_documents_by_ids(
    db_session: Session,
    document_ids: list[str],
) -> list[DbDocument]:
    stmt = select(DbDocument).where(DbDocument.id.in_(document_ids))
    documents = db_session.execute(stmt).scalars().all()
    return list(documents)


def get_external_user_emails_by_document_id(
    db_session: Session,
    document_ids: Sequence[str],
) -> dict[str, list[str]]:
    """The synced external user emails of each stored document. Documents
    with none are left out. A row with them can exist for a document that
    never finished indexing: the pipeline writes it before chunking, and
    permission sync writes one for each document it lists."""
    if not document_ids:
        return {}
    rows = db_session.execute(
        select(DbDocument.id, DbDocument.external_user_emails).where(
            DbDocument.id.in_(document_ids),
            DbDocument.external_user_emails.is_not(None),
        )
    ).all()
    return {document_id: list(emails) for document_id, emails in rows if emails}


def _apply_last_updated_cursor_filter(
    stmt: Select,
    cursor_last_modified: datetime | None,
    cursor_last_synced: datetime | None,
    cursor_document_id: str | None,
    is_ascending: bool,
) -> Select:
    """Apply cursor filter for last_updated sorting.

    ASC uses nulls_first (NULLs at start), DESC uses nulls_last (NULLs at end).
    This affects which extra clauses are needed when the cursor has NULL last_synced
    vs non-NULL last_synced.
    """
    if not cursor_last_modified or not cursor_document_id:
        return stmt

    if is_ascending:
        modified_cmp = DbDocument.last_modified > cursor_last_modified
        id_cmp = DbDocument.id > cursor_document_id
    else:
        modified_cmp = DbDocument.last_modified < cursor_last_modified
        id_cmp = DbDocument.id < cursor_document_id

    if cursor_last_synced is None:
        # Cursor has NULL last_synced
        # ASC (nulls_first): NULL is at start, so non-NULL values come after
        # DESC (nulls_last): NULL is at end, so nothing with non-NULL comes after
        base_clauses = [
            modified_cmp,
            and_(
                DbDocument.last_modified == cursor_last_modified,
                DbDocument.last_synced.is_(None),
                id_cmp,
            ),
        ]
        if is_ascending:
            # Any non-NULL last_synced comes after NULL when nulls_first
            base_clauses.append(
                and_(
                    DbDocument.last_modified == cursor_last_modified,
                    DbDocument.last_synced.is_not(None),
                )
            )
        return stmt.where(or_(*base_clauses))

    # Cursor has non-NULL last_synced
    # ASC (nulls_first): NULLs came before, so no NULL clause needed
    # DESC (nulls_last): NULLs come after non-NULL values
    synced_cmp = (
        DbDocument.last_synced > cursor_last_synced
        if is_ascending
        else DbDocument.last_synced < cursor_last_synced
    )
    synced_clauses = [
        synced_cmp,
        and_(DbDocument.last_synced == cursor_last_synced, id_cmp),
    ]
    if not is_ascending:
        # NULLs come after all non-NULL values when nulls_last
        synced_clauses.append(DbDocument.last_synced.is_(None))

    return stmt.where(
        or_(
            modified_cmp,
            and_(
                DbDocument.last_modified == cursor_last_modified,
                or_(*synced_clauses),
            ),
        )
    )


def _apply_name_cursor_filter_asc(
    stmt: Select,
    cursor_name: str | None,
    cursor_document_id: str | None,
) -> Select:
    """Apply cursor filter for name ASC sorting."""
    if not cursor_name or not cursor_document_id:
        return stmt
    return stmt.where(
        or_(
            DbDocument.semantic_id > cursor_name,
            and_(
                DbDocument.semantic_id == cursor_name,
                DbDocument.id > cursor_document_id,
            ),
        )
    )


def _apply_name_cursor_filter_desc(
    stmt: Select,
    cursor_name: str | None,
    cursor_document_id: str | None,
) -> Select:
    """Apply cursor filter for name DESC sorting."""
    if not cursor_name or not cursor_document_id:
        return stmt
    return stmt.where(
        or_(
            DbDocument.semantic_id < cursor_name,
            and_(
                DbDocument.semantic_id == cursor_name,
                DbDocument.id < cursor_document_id,
            ),
        )
    )


def get_accessible_documents_for_hierarchy_node_paginated(
    db_session: Session,
    parent_hierarchy_node_id: int,
    user_email: str | None,
    external_group_ids: list[str],
    user_id: UUID | None,
    limit: int,
    sort_by_name: bool = False,
    sort_ascending: bool = False,
    cursor_last_modified: datetime | None = None,
    cursor_last_synced: datetime | None = None,
    cursor_name: str | None = None,
    # Document ID for tie-breaking (used by both sort types)
    cursor_document_id: str | None = None,
) -> list[DbDocument]:
    stmt = select(DbDocument).where(
        DbDocument.parent_hierarchy_node_id == parent_hierarchy_node_id
    )
    stmt = apply_document_access_filter(
        db_session, stmt, user_email, external_group_ids, user_id=user_id
    )

    if sort_by_name:
        if sort_ascending:
            stmt = _apply_name_cursor_filter_asc(stmt, cursor_name, cursor_document_id)
            stmt = stmt.order_by(DbDocument.semantic_id.asc(), DbDocument.id.asc())
        else:
            stmt = _apply_name_cursor_filter_desc(stmt, cursor_name, cursor_document_id)
            stmt = stmt.order_by(DbDocument.semantic_id.desc(), DbDocument.id.desc())
    else:
        if sort_ascending:
            stmt = _apply_last_updated_cursor_filter(
                stmt,
                cursor_last_modified,
                cursor_last_synced,
                cursor_document_id,
                is_ascending=True,
            )
            stmt = stmt.order_by(
                DbDocument.last_modified.asc(),
                DbDocument.last_synced.asc().nulls_first(),
                DbDocument.id.asc(),
            )
        else:
            stmt = _apply_last_updated_cursor_filter(
                stmt,
                cursor_last_modified,
                cursor_last_synced,
                cursor_document_id,
                is_ascending=False,
            )
            stmt = stmt.order_by(
                DbDocument.last_modified.desc(),
                DbDocument.last_synced.desc().nulls_last(),
                DbDocument.id.desc(),
            )

    # Use distinct to avoid duplicates when a document belongs to multiple cc_pairs
    stmt = stmt.distinct()
    stmt = stmt.limit(limit)
    return list(db_session.execute(stmt).scalars().all())


def filter_existing_document_ids(
    db_session: Session,
    document_ids: list[str],
) -> set[str]:
    """Filter a list of document IDs to only those that exist in the database.

    Args:
        db_session: Database session
        document_ids: List of document IDs to check for existence

    Returns:
        Set of document IDs from the input list that exist in the database
    """
    if not document_ids:
        return set()
    stmt = select(DbDocument.id).where(DbDocument.id.in_(document_ids))
    return set(db_session.execute(stmt).scalars().all())


def fetch_document_ids_by_links(
    db_session: Session,
    links: list[str],
) -> dict[str, str]:
    """Fetch document IDs for documents whose link matches any of the provided values."""
    if not links:
        return {}

    stmt = select(DbDocument.link, DbDocument.id).where(DbDocument.link.in_(links))
    rows = db_session.execute(stmt).all()
    return {link: doc_id for link, doc_id in rows if link}


def get_document_source_types(
    db_session: Session,
    document_ids: list[str],
) -> dict[str, tuple[DocumentSource, ...]]:
    if not document_ids:
        return {}

    rows = db_session.execute(
        select(DocumentByConnectorCredentialPair.id, Connector.source)
        .join(
            Connector,
            DocumentByConnectorCredentialPair.connector_id == Connector.id,
        )
        .where(DocumentByConnectorCredentialPair.id.in_(document_ids))
        .distinct()
    ).all()

    sources_by_document: dict[str, set[DocumentSource]] = {}
    for document_id, source in rows:
        sources_by_document.setdefault(document_id, set()).add(source)
    return {
        document_id: tuple(sorted(sources, key=lambda source: source.value))
        for document_id, sources in sources_by_document.items()
    }


# OneDrive and SharePoint index the same drive items under the same ids.
_SOURCES_SHARING_DOCUMENT_IDS: frozenset[DocumentSource] = frozenset(
    {DocumentSource.ONEDRIVE, DocumentSource.SHAREPOINT}
)


def get_document_ids_claimed_by_other_sources(
    db_session: Session,
    document_ids: list[str],
    connector_id: int,
    credential_id: int,
    source: DocumentSource,
) -> set[str]:
    """Ids that a pair of another source serves and this pair does not yet.

    Indexing such an id would rewrite the other source's row and chunks and add
    this pair's readers to them. Links that already exist are left alone.
    """
    if not document_ids:
        return set()

    allowed_sources = (
        _SOURCES_SHARING_DOCUMENT_IDS
        if source in _SOURCES_SHARING_DOCUMENT_IDS
        else frozenset({source})
    )
    already_linked = select(DocumentByConnectorCredentialPair.id).where(
        DocumentByConnectorCredentialPair.connector_id == connector_id,
        DocumentByConnectorCredentialPair.credential_id == credential_id,
        DocumentByConnectorCredentialPair.id.in_(document_ids),
    )
    return set(
        db_session.scalars(
            select(DocumentByConnectorCredentialPair.id)
            .join(
                Connector,
                DocumentByConnectorCredentialPair.connector_id == Connector.id,
            )
            .where(
                DocumentByConnectorCredentialPair.id.in_(document_ids),
                Connector.source.not_in(allowed_sources),
                DocumentByConnectorCredentialPair.id.not_in(already_linked),
            )
            .distinct()
        )
    )


def get_document_connector_count(
    db_session: Session,
    document_id: str,
) -> int:
    results = get_document_connector_counts(db_session, [document_id])
    if not results or len(results) == 0:
        return 0

    return results[0][1]


def get_document_connector_counts(
    db_session: Session,
    document_ids: list[str],
) -> Sequence[tuple[str, int]]:
    stmt = (
        select(
            DocumentByConnectorCredentialPair.id,
            func.count(),
        )
        .where(DocumentByConnectorCredentialPair.id.in_(document_ids))
        .group_by(DocumentByConnectorCredentialPair.id)
    )
    return db_session.execute(stmt).all()  # ty: ignore[invalid-return-type]


def get_document_ids_linked_to_other_cc_pairs(
    db_session: Session,
    document_ids: list[str],
    connector_id: int,
    credential_id: int,
) -> set[str]:
    """The given documents that some cc-pair other than this one still links."""
    stmt = (
        select(DocumentByConnectorCredentialPair.id)
        .where(
            DocumentByConnectorCredentialPair.id.in_(document_ids),
            ~and_(
                DocumentByConnectorCredentialPair.connector_id == connector_id,
                DocumentByConnectorCredentialPair.credential_id == credential_id,
            ),
        )
        .distinct()
    )
    return set(db_session.scalars(stmt))


def get_document_counts_for_cc_pairs(
    db_session: Session, cc_pairs: list[ConnectorCredentialPairIdentifier]
) -> Sequence[tuple[int, int, int]]:
    """Returns a sequence of tuples of (connector_id, credential_id, document count)"""

    if not cc_pairs:
        return []

    cc_ids = [(x.connector_id, x.credential_id) for x in cc_pairs]

    # Batch to avoid generating extremely large IN clauses that can blow Postgres stack depth
    batch_size = 1000
    aggregated_counts: dict[tuple[int, int], int] = {}

    for start_idx in range(0, len(cc_ids), batch_size):
        batch = cc_ids[start_idx : start_idx + batch_size]

        stmt = (
            select(
                DocumentByConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id,
                func.count(),
            )
            .where(
                and_(
                    tuple_(
                        DocumentByConnectorCredentialPair.connector_id,
                        DocumentByConnectorCredentialPair.credential_id,
                    ).in_(batch),
                    DocumentByConnectorCredentialPair.has_been_indexed.is_(True),
                )
            )
            .group_by(
                DocumentByConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id,
            )
        )

        for connector_id, credential_id, cnt in db_session.execute(stmt).all():
            aggregated_counts[(connector_id, credential_id)] = cnt

    return [
        (connector_id, credential_id, cnt)
        for (connector_id, credential_id), cnt in aggregated_counts.items()
    ]


# A cold read of a 135k-document pair takes about 0.9 s, so this covers pairs
# into the low millions and still frees the API worker on larger ones.
_DOCUMENT_TYPE_BREAKDOWN_TIMEOUT_MS = 10_000


def get_document_type_breakdown_for_cc_pair(
    db_session: Session, connector_id: int, credential_id: int
) -> CCPairDocumentTypeBreakdown:
    """Indexed documents of the pair per source MIME type, largest first. Empty
    with `timed_out` set when the read takes longer than the timeout."""
    stmt = (
        select(
            DbDocument.source_mime_type,
            func.count(),
            func.count(DbDocument.source_size_bytes),
            cast(func.sum(DbDocument.source_size_bytes), BigInteger),
        )
        .select_from(DocumentByConnectorCredentialPair)
        .join(DbDocument, DbDocument.id == DocumentByConnectorCredentialPair.id)
        .where(
            DocumentByConnectorCredentialPair.connector_id == connector_id,
            DocumentByConnectorCredentialPair.credential_id == credential_id,
            DocumentByConnectorCredentialPair.has_been_indexed.is_(True),
        )
        .group_by(DbDocument.source_mime_type)
        .order_by(func.count().desc(), DbDocument.source_mime_type)
    )
    # Always rolled back: the savepoint only scopes the timeout to this read.
    savepoint = db_session.begin_nested()
    try:
        db_session.execute(
            select(
                func.set_config(
                    "statement_timeout", str(_DOCUMENT_TYPE_BREAKDOWN_TIMEOUT_MS), True
                )
            )
        )
        rows = db_session.execute(stmt).all()
    except Exception as e:
        if not (isinstance(e, OperationalError) and isinstance(e.orig, QueryCanceled)):
            # On a dead connection the rollback fails too; raise the read's error.
            with contextlib.suppress(SQLAlchemyError):
                savepoint.rollback()
            raise
        savepoint.rollback()
        logger.warning(
            "Document type breakdown timed out for connector %s, credential %s",
            connector_id,
            credential_id,
        )
        return CCPairDocumentTypeBreakdown(types=[], untyped_count=0, timed_out=True)
    savepoint.rollback()

    types: list[DocumentTypeCount] = []
    untyped_count = 0
    for mime_type, count, sized_count, size_bytes in rows:
        if mime_type is None:
            untyped_count = count
            continue
        types.append(
            DocumentTypeCount(
                mime_type=mime_type,
                count=count,
                sized_count=sized_count,
                size_bytes=size_bytes,
            )
        )
    return CCPairDocumentTypeBreakdown(types=types, untyped_count=untyped_count)


def indexed_document_counts_by_cc_pair_id(
    db_session: Session, cc_pairs: Sequence[ConnectorCredentialPair]
) -> dict[int, int]:
    """The indexed document count of each cc-pair, by cc-pair ID, from the
    query the admin connector page uses (``get_document_counts_for_cc_pairs``).
    A cc-pair with no indexed document maps to 0."""
    ids_by_key = {(pair.connector_id, pair.credential_id): pair.id for pair in cc_pairs}
    counts = dict.fromkeys(ids_by_key.values(), 0)
    for connector_id, credential_id, count in get_document_counts_for_cc_pairs(
        db_session,
        [
            ConnectorCredentialPairIdentifier(
                connector_id=connector_id, credential_id=credential_id
            )
            for connector_id, credential_id in ids_by_key
        ],
    ):
        counts[ids_by_key[(connector_id, credential_id)]] = count
    return counts


def count_documents_by_cc_pair_ids(
    db_session: Session, cc_pair_ids: list[int]
) -> dict[int, int]:
    """Number of documents of each cc-pair, indexed or not. cc-pairs with no
    documents are left out."""
    if not cc_pair_ids:
        return {}
    stmt = (
        select(ConnectorCredentialPair.id, func.count())
        .join(
            DocumentByConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .where(ConnectorCredentialPair.id.in_(cc_pair_ids))
        .group_by(ConnectorCredentialPair.id)
    )
    return dict(db_session.execute(stmt).tuples().all())


def get_document_counts_for_all_cc_pairs(
    db_session: Session,
) -> Sequence[tuple[int, int, int]]:
    """Return (connector_id, credential_id, count) for ALL CC pairs with indexed docs.

    Executes a single grouped query so Postgres can fully leverage indexes,
    avoiding large batched IN-lists.
    """
    stmt = (
        select(
            DocumentByConnectorCredentialPair.connector_id,
            DocumentByConnectorCredentialPair.credential_id,
            func.count(),
        )
        .where(DocumentByConnectorCredentialPair.has_been_indexed.is_(True))
        .group_by(
            DocumentByConnectorCredentialPair.connector_id,
            DocumentByConnectorCredentialPair.credential_id,
        )
    )
    return db_session.execute(stmt).all()  # ty: ignore[invalid-return-type]


def get_access_info_for_document(
    db_session: Session,
    document_id: str,
) -> tuple[str, list[str | None], bool] | None:
    """Gets access info for a single document by calling the get_access_info_for_documents function
    and passing a list with a single document ID.
    Args:
        db_session (Session): The database session to use.
        document_id (str): The document ID to fetch access info for.
    Returns:
        Optional[Tuple[str, List[str | None], bool]]: A tuple containing the document ID, a list of user emails,
        and a boolean indicating if the document is globally public, or None if no results are found.
    """
    results = get_access_info_for_documents(db_session, [document_id])
    if not results:
        return None

    return results[0]


def get_access_info_for_documents(
    db_session: Session,
    document_ids: list[str],
) -> Sequence[tuple[str, list[str | None], bool]]:
    """Gets back all relevant access info for the given documents. This includes
    the user_ids for cc pairs that the document is associated with + whether any
    of the associated cc pairs are intending to make the document globally public.
    Returns the list where each element contains:
    - Document ID (which is also the ID of the DocumentByConnectorCredentialPair)
    - List of emails of Onyx users with direct access to the doc (includes a "None" element if
      the connector was set up by an admin when auth was off
    - bool for whether the document is public (the document later can also be marked public by
      automatic permission sync step)
    """
    stmt = select(
        DocumentByConnectorCredentialPair.id,
        func.array_agg(func.coalesce(User.email, null())).label("user_emails"),
        func.bool_or(ConnectorCredentialPair.access_type == AccessType.PUBLIC).label(
            "public_doc"
        ),
    ).where(DocumentByConnectorCredentialPair.id.in_(document_ids))

    stmt = (
        stmt.join(
            Credential,
            DocumentByConnectorCredentialPair.credential_id == Credential.id,
        )
        .join(
            ConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .outerjoin(
            User,
            and_(
                case(
                    (
                        ConnectorCredentialPair.access_type == AccessType.PERSONAL,
                        func.coalesce(
                            Credential.user_id, ConnectorCredentialPair.creator_id
                        ),
                    ),
                    else_=Credential.user_id,
                )
                == User.id,
                ConnectorCredentialPair.access_type.notin_(
                    AccessType.perm_synced_types()
                ),
            ),
        )
        # don't include CC pairs that are being deleted
        # NOTE: CC pairs can never go from DELETING to any other state -> it's safe to ignore them
        .where(ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING)
        .group_by(DocumentByConnectorCredentialPair.id)
    )
    return db_session.execute(stmt).all()  # ty: ignore[invalid-return-type]


def get_cc_pair_ids_for_documents(
    db_session: Session,
    document_ids: list[str],
) -> dict[str, list[int]]:
    """Maps each document to the sorted IDs of the cc-pairs it belongs to.

    Uses the same DocumentByConnectorCredentialPair rows that document access is
    built from (get_access_info_for_documents, fetch_user_groups_for_documents):
    rows with has_been_indexed=False count, rows whose cc-pair is DELETING do
    not. DELETING SYNC_RESTRICTED pairs stay, so their documents stay hidden
    until they are deleted. Documents with no such row are left out.
    """
    stmt = (
        select(DocumentByConnectorCredentialPair.id, ConnectorCredentialPair.id)
        .join(
            ConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .where(DocumentByConnectorCredentialPair.id.in_(document_ids))
        .where(
            or_(
                ConnectorCredentialPair.status
                != ConnectorCredentialPairStatus.DELETING,
                ConnectorCredentialPair.access_type == AccessType.SYNC_RESTRICTED,
            )
        )
    )
    doc_id_to_cc_pair_ids: dict[str, list[int]] = defaultdict(list)
    for document_id, cc_pair_id in db_session.execute(stmt):
        doc_id_to_cc_pair_ids[document_id].append(cc_pair_id)
    return {
        document_id: sorted(cc_pair_ids)
        for document_id, cc_pair_ids in doc_id_to_cc_pair_ids.items()
    }


def get_last_modified_for_documents(
    db_session: Session,
    document_ids: list[str],
) -> dict[str, datetime | None]:
    stmt = select(DbDocument.id, DbDocument.last_modified).where(
        DbDocument.id.in_(document_ids)
    )
    return dict(db_session.execute(stmt).tuples().all())


def get_onedrive_permission_owned_doc_ids(
    db_session: Session, doc_ids: list[str]
) -> set[str]:
    """IDs of documents whose permissions an indexed, perm-synced OneDrive pair owns.

    Kept as a separate query: a correlated subquery in the ON CONFLICT SET clause
    renders its FROM tables without the tenant schema and does not correlate.

    Not serialized with OneDrive marking its relationship indexed, so an overlapping
    SharePoint write can land on a OneDrive-owned row. OneDrive's next permission
    sync takes ownership back.
    """
    stmt = (
        select(DocumentByConnectorCredentialPair.id)
        .join(
            Connector,
            Connector.id == DocumentByConnectorCredentialPair.connector_id,
        )
        .join(
            ConnectorCredentialPair,
            and_(
                ConnectorCredentialPair.connector_id
                == DocumentByConnectorCredentialPair.connector_id,
                ConnectorCredentialPair.credential_id
                == DocumentByConnectorCredentialPair.credential_id,
            ),
        )
        .where(
            DocumentByConnectorCredentialPair.id.in_(doc_ids),
            DocumentByConnectorCredentialPair.has_been_indexed.is_(True),
            Connector.source == DocumentSource.ONEDRIVE,
            ConnectorCredentialPair.access_type.in_(AccessType.perm_synced_types()),
        )
    )
    return set(db_session.scalars(stmt))


def upsert_documents(
    db_session: Session,
    document_metadata_batch: list[DocumentMetadata],
    initial_boost: int = DEFAULT_BOOST,
    source: DocumentSource | None = None,
    *,
    keep_existing_parent: bool,
) -> None:
    """NOTE: this function is Postgres specific. Not all DBs support the ON CONFLICT clause.
    Also note, this function should not be used for updating documents, only creating and
    ensuring that it exists. It IGNORES the doc_updated_at field.

    ``keep_existing_parent``: a stored document keeps its parent node. For a
    personal index USER pair, whose listing sees only part of the tree."""
    seen_documents: dict[str, DocumentMetadata] = {}
    for document_metadata in document_metadata_batch:
        doc_id = document_metadata.document_id
        if doc_id not in seen_documents:
            seen_documents[doc_id] = document_metadata

    if not seen_documents:
        logger.info("No documents to upsert. Skipping.")
        return

    includes_permissions = any(doc.external_access for doc in seen_documents.values())

    def stored_group_ids(access: ExternalAccess) -> list[str]:
        if source is None:
            raise ValueError("Cannot store external access without a source.")
        return list(
            build_ext_group_names_for_storage(access.external_user_group_ids, source)
        )

    insert_stmt = insert(DbDocument).values(
        [
            model_to_dict(
                DbDocument(
                    id=doc.document_id,
                    from_ingestion_api=doc.from_ingestion_api,
                    boost=initial_boost,
                    hidden=False,
                    # set explicitly: model_to_dict reads the unflushed object, so a
                    # Python-side default isn't applied yet and would insert NULL.
                    secondary_only_sync_pending=False,
                    semantic_id=doc.semantic_identifier,
                    link=doc.first_link,
                    doc_updated_at=None,  # this is intentional
                    last_modified=datetime.now(timezone.utc),
                    primary_owners=doc.primary_owners,
                    secondary_owners=doc.secondary_owners,
                    kg_stage=KGStage.NOT_STARTED,
                    parent_hierarchy_node_id=doc.parent_hierarchy_node_id,
                    **(
                        {
                            "external_user_emails": list(
                                doc.external_access.external_user_emails
                            ),
                            "external_user_group_ids": stored_group_ids(
                                doc.external_access
                            ),
                            "is_public": doc.external_access.is_public,
                        }
                        if doc.external_access
                        else {}
                    ),
                    doc_metadata=doc.doc_metadata,
                    file_id=doc.file_id,
                    source_mime_type=doc.source_mime_type,
                    source_size_bytes=doc.source_size_bytes,
                )
            )
            for doc in seen_documents.values()
        ]
    )

    update_set = {
        "from_ingestion_api": insert_stmt.excluded.from_ingestion_api,
        "boost": insert_stmt.excluded.boost,
        "hidden": insert_stmt.excluded.hidden,
        "semantic_id": insert_stmt.excluded.semantic_id,
        "link": insert_stmt.excluded.link,
        "primary_owners": insert_stmt.excluded.primary_owners,
        "secondary_owners": insert_stmt.excluded.secondary_owners,
        "doc_metadata": insert_stmt.excluded.doc_metadata,
        "parent_hierarchy_node_id": (
            func.coalesce(
                DbDocument.parent_hierarchy_node_id,
                insert_stmt.excluded.parent_hierarchy_node_id,
            )
            if keep_existing_parent
            else insert_stmt.excluded.parent_hierarchy_node_id
        ),
        "file_id": insert_stmt.excluded.file_id,
        # The source type and size change on an existing row only after the
        # index write, so a failed write is retried on the next sync.
    }
    if includes_permissions:
        # Use COALESCE to preserve existing permissions when new values are NULL.
        # This prevents subsequent indexing runs (which don't fetch permissions)
        # from overwriting permissions set by permission sync jobs.
        external_user_emails = func.coalesce(
            insert_stmt.excluded.external_user_emails,
            DbDocument.external_user_emails,
        )
        external_user_group_ids = func.coalesce(
            insert_stmt.excluded.external_user_group_ids,
            DbDocument.external_user_group_ids,
        )
        is_public = func.coalesce(
            insert_stmt.excluded.is_public,
            DbDocument.is_public,
        )
        onedrive_owned_doc_ids = (
            get_onedrive_permission_owned_doc_ids(
                db_session, list(seen_documents.keys())
            )
            if source == DocumentSource.SHAREPOINT
            else set()
        )
        if onedrive_owned_doc_ids:
            preserve_onedrive_permissions = DbDocument.id.in_(onedrive_owned_doc_ids)
            external_user_emails = case(
                (preserve_onedrive_permissions, DbDocument.external_user_emails),
                else_=external_user_emails,
            )
            external_user_group_ids = case(
                (preserve_onedrive_permissions, DbDocument.external_user_group_ids),
                else_=external_user_group_ids,
            )
            is_public = case(
                (preserve_onedrive_permissions, DbDocument.is_public),
                else_=is_public,
            )
        update_set.update(
            {
                "external_user_emails": external_user_emails,
                "external_user_group_ids": external_user_group_ids,
                "is_public": is_public,
            }
        )
    on_conflict_stmt = insert_stmt.on_conflict_do_update(
        index_elements=["id"],
        set_=update_set,  # Conflict target
    )
    db_session.execute(on_conflict_stmt)
    db_session.commit()


def upsert_document_by_connector_credential_pair(
    db_session: Session, connector_id: int, credential_id: int, document_ids: list[str]
) -> list[str]:
    """Returns the IDs that got a new row.
    NOTE: this function is Postgres specific. Not all DBs support the ON CONFLICT clause."""
    if not document_ids:
        logger.info("`document_ids` is empty. Skipping.")
        return []

    insert_stmt = insert(DocumentByConnectorCredentialPair).values(
        [
            model_to_dict(
                DocumentByConnectorCredentialPair(
                    id=doc_id,
                    connector_id=connector_id,
                    credential_id=credential_id,
                    has_been_indexed=False,
                )
            )
            for doc_id in document_ids
        ]
    )
    # this must be `on_conflict_do_nothing` rather than `on_conflict_do_update`
    # since we don't want to update the `has_been_indexed` field for documents
    # that already exist
    on_conflict_stmt = insert_stmt.on_conflict_do_nothing().returning(
        DocumentByConnectorCredentialPair.id
    )
    inserted_document_ids = list(db_session.scalars(on_conflict_stmt))
    if inserted_document_ids:
        db_session.execute(
            update(DbDocument)
            .where(
                DbDocument.id.in_(inserted_document_ids),
                DbDocument.chunk_count.is_not(None),
            )
            .values(last_modified=later_last_modified())
        )
    db_session.commit()
    return inserted_document_ids


def mark_document_as_indexed_for_cc_pair__no_commit(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    document_ids: Iterable[str],
) -> None:
    """Should be called only after a successful index operation for a batch."""
    db_session.execute(
        update(DocumentByConnectorCredentialPair)
        .where(
            and_(
                DocumentByConnectorCredentialPair.connector_id == connector_id,
                DocumentByConnectorCredentialPair.credential_id == credential_id,
                DocumentByConnectorCredentialPair.id.in_(document_ids),
            )
        )
        .values(has_been_indexed=True)
    )


def get_unchanged_document_ids(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    listed: dict[str, tuple[datetime, int | None]],
    *,
    match_any_pair: bool = False,
) -> set[str]:
    """Returns the ids in `listed` (document id to source modified time and
    size) whose stored document is the same version: this cc_pair indexed it,
    with the same modified time and the same size. `doc_updated_at` is written
    only after a document is written to the index, so a match means that
    version is in the index. A document with no stored size matches only a
    listing with no size. A document with no content hash never matches: a
    reindex swap clears the hash of what the new index may lack, so the next
    run writes it again.

    With `match_any_pair`, a document that any cc_pair of the same connector
    indexed also matches (personal index user pairs of one template). Only
    the same connector: another connector's conversion did not apply this
    connector's filters (e.g. Drive's exclude_domain_link_only, which the
    listing cannot check). It must also have a chunk count: the caller adds
    this pair's row and marks the document for the metadata sync, which
    cannot update chunks of a document with no chunk count.
    """
    if not listed:
        return set()
    indexed_row = exists().where(
        DocumentByConnectorCredentialPair.id == DbDocument.id,
        DocumentByConnectorCredentialPair.has_been_indexed.is_(True),
        DocumentByConnectorCredentialPair.connector_id == connector_id,
    )
    if match_any_pair:
        version_clauses = [DbDocument.chunk_count.is_not(None)]
    else:
        indexed_row = indexed_row.where(
            DocumentByConnectorCredentialPair.credential_id == credential_id,
        )
        version_clauses = []
    rows = db_session.execute(
        select(
            DbDocument.id, DbDocument.doc_updated_at, DbDocument.source_size_bytes
        ).where(
            DbDocument.id.in_(list(listed)),
            DbDocument.doc_updated_at.is_not(None),
            DbDocument.content_hash.is_not(None),
            indexed_row,
            *version_clauses,
        )
    ).all()
    return {
        doc_id
        for doc_id, stored_updated_at, stored_size in rows
        if (stored_updated_at, stored_size) == listed[doc_id]
    }


def add_pair_rows_for_unchanged__no_commit(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    document_ids: Collection[str],
) -> list[str]:
    """Returns the IDs whose row is new or was not indexed before.

    Adds this pair's row, as indexed, for documents that another pair
    indexed at the listed version (`get_unchanged_document_ids` with
    `match_any_pair`). A new row, or a row of an earlier attempt that did not
    finish, bumps `last_modified`, as upsert_document_by_connector_credential_pair
    does, so the metadata sync writes the access and cc_pair_ids of the chunks.
    Hold each document's write lock: a cleanup between its plan and its delete
    would remove the new row with the document."""
    if not document_ids:
        return []
    insert_stmt = insert(DocumentByConnectorCredentialPair).values(
        [
            {
                "id": document_id,
                "connector_id": connector_id,
                "credential_id": credential_id,
                "has_been_indexed": True,
            }
            for document_id in document_ids
        ]
    )
    changed_ids = list(
        db_session.scalars(
            insert_stmt.on_conflict_do_update(
                index_elements=["id", "connector_id", "credential_id"],
                set_={"has_been_indexed": True},
                where=DocumentByConnectorCredentialPair.has_been_indexed.is_not(True),
            ).returning(DocumentByConnectorCredentialPair.id)
        )
    )
    if changed_ids:
        db_session.execute(
            update(DbDocument)
            .where(DbDocument.id.in_(changed_ids))
            .values(last_modified=later_last_modified())
        )
    return changed_ids


def update_docs_updated_at__no_commit(
    ids_to_new_updated_at: dict[str, datetime],
    db_session: Session,
) -> None:
    doc_ids = list(ids_to_new_updated_at.keys())
    documents_to_update = (
        db_session.query(DbDocument).filter(DbDocument.id.in_(doc_ids)).all()
    )

    for document in documents_to_update:
        document.doc_updated_at = ids_to_new_updated_at[document.id]


def update_docs_created_at__no_commit(
    ids_to_new_created_at: dict[str, datetime],
    db_session: Session,
) -> None:
    doc_ids = list(ids_to_new_created_at.keys())
    documents_to_update = (
        db_session.query(DbDocument).filter(DbDocument.id.in_(doc_ids)).all()
    )

    for document in documents_to_update:
        document.doc_created_at = ids_to_new_created_at[document.id]


_CREATED_AT_BACKFILL_BATCH_SIZE = 1000


def backfill_docs_created_at__no_commit(
    ids_to_created_at: dict[str, datetime],
    db_session: Session,
) -> None:
    """Set ``doc_created_at`` for docs whose value is newly available or changed,
    bumping ``last_modified`` so the metadata sync task propagates it to the index.

    Only touches rows that actually change, so a repeated sweep doesn't needlessly
    re-dirty every document.
    """
    if not ids_to_created_at:
        return

    # Columns only, in batches: a prune passes every document of the connector,
    # and full rows for 1M documents do not fit in a worker.
    now = datetime.now(timezone.utc)
    for batch in batch_generator(ids_to_created_at, _CREATED_AT_BACKFILL_BATCH_SIZE):
        rows = db_session.execute(
            select(DbDocument.id, DbDocument.doc_created_at).where(
                DbDocument.id.in_(batch),
                DbDocument.chunk_count.is_not(None),
            )
        ).all()
        changes = [
            {
                "id": doc_id,
                "doc_created_at": ids_to_created_at[doc_id],
                "last_modified": now,
            }
            for doc_id, current_created_at in rows
            if current_created_at != ids_to_created_at[doc_id]
        ]
        if changes:
            db_session.execute(update(DbDocument), changes)


def update_docs_last_modified__no_commit(
    document_ids: list[str],
    db_session: Session,
) -> None:
    documents_to_update = (
        db_session.query(DbDocument).filter(DbDocument.id.in_(document_ids)).all()
    )

    now = datetime.now(timezone.utc)
    for doc in documents_to_update:
        doc.last_modified = now


def later_last_modified() -> ColumnElement[datetime]:
    """A last_modified value for a bulk UPDATE that marks documents for sync.

    Postgres reads clock_timestamp() for each row after the row lock, and the
    value always moves past the stored one. A timestamp taken before the
    UPDATE can be older than a change that commits while the UPDATE waits for
    a lock, and would replace it, so metadata sync would skip that change."""
    return func.greatest(
        func.clock_timestamp(),
        DbDocument.last_modified + timedelta(microseconds=1),
    )


# Each UPDATE marks at most this many documents, so that it stays far under a
# statement_timeout on the role. A pair can hold millions of documents.
_SYNC_MARK_BATCH_SIZE = 5000


def select_indexed_cc_pair_document_ids(cc_pair_ids: Collection[int]) -> Select:
    """The ids of the indexed documents of these pairs. A document of more than
    one of the pairs comes once for each pair."""
    return (
        select(DocumentByConnectorCredentialPair.id)
        .join(
            ConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .join(DbDocument, DbDocument.id == DocumentByConnectorCredentialPair.id)
        .where(
            ConnectorCredentialPair.id.in_(cc_pair_ids),
            DbDocument.chunk_count.is_not(None),
        )
    )


def mark_documents_for_sync__no_commit(
    db_session: Session, document_ids: Select[tuple[str]]
) -> None:
    """Marks the documents that `document_ids` selects as modified, so metadata
    sync rewrites their chunk access.

    A server-side cursor streams the ids, and each batch is a separate UPDATE.
    All batches stay in the caller's transaction, so the marks still commit
    together with the change that needs them."""
    streamed_ids = db_session.scalars(
        document_ids.execution_options(yield_per=_SYNC_MARK_BATCH_SIZE)
    )
    for batch in streamed_ids.partitions():
        db_session.execute(
            update(DbDocument)
            .where(DbDocument.id.in_(batch))
            .values(last_modified=later_last_modified())
        )


def mark_cc_pair_documents_for_sync__no_commit(
    db_session: Session, cc_pair_ids: Collection[int]
) -> None:
    """Marks the indexed documents of these pairs as modified, so metadata sync
    rewrites their chunk access."""
    if not cc_pair_ids:
        return
    mark_documents_for_sync__no_commit(
        db_session, select_indexed_cc_pair_document_ids(cc_pair_ids)
    )


# Each query reads at most this many documents that wait for metadata sync.
_UNSYNCED_PAGE_SIZE = 5000


def fetch_cc_pair_ids_with_unsynced_documents(
    db_session: Session,
    cc_pair_ids: Collection[int],
    on_page: Callable[[], object] | None = None,
) -> set[int]:
    """Of these pairs, the ones with an indexed document that waits for metadata
    sync: the documents mark_cc_pair_documents_for_sync__no_commit marks, not yet
    synced.

    Reads the waiting documents of the tenant once for all the pairs, in pages
    in the order of ix_document_needs_sync, and looks up each page in the pairs.
    One EXISTS query for a pair can read every waiting document in one
    statement. A backlog of millions takes many pages, so `on_page` runs after
    each, for example to keep a lock.

    Documents with a NULL chunk_count (indexed before the column existed) are
    left out. Metadata sync skips their chunks and still marks them synced, so
    waiting for them protects nothing. Only a re-index rewrites their access,
    and the perm-sync-pending guarantee does not cover them."""
    unmatched = {
        (row.connector_id, row.credential_id): row.id
        for row in db_session.execute(
            select(
                ConnectorCredentialPair.id,
                ConnectorCredentialPair.connector_id,
                ConnectorCredentialPair.credential_id,
            ).where(ConnectorCredentialPair.id.in_(cc_pair_ids))
        )
    }
    waiting_cc_pair_ids: set[int] = set()
    after_doc_id = ""
    while unmatched:
        page = db_session.execute(
            select(DbDocument.id, DbDocument.chunk_count)
            .where(
                or_(
                    DbDocument.last_modified > DbDocument.last_synced,
                    DbDocument.last_synced.is_(None),
                ),
                DbDocument.id > after_doc_id,
            )
            .order_by(DbDocument.id)
            .limit(_UNSYNCED_PAGE_SIZE)
        ).all()
        indexed_ids = [row.id for row in page if row.chunk_count is not None]
        if indexed_ids:
            links = db_session.execute(
                select(
                    DocumentByConnectorCredentialPair.connector_id,
                    DocumentByConnectorCredentialPair.credential_id,
                )
                .where(DocumentByConnectorCredentialPair.id.in_(indexed_ids))
                .distinct()
            )
            for connector_id, credential_id in links:
                cc_pair_id = unmatched.pop((connector_id, credential_id), None)
                if cc_pair_id is not None:
                    waiting_cc_pair_ids.add(cc_pair_id)
        if len(page) < _UNSYNCED_PAGE_SIZE:
            break
        after_doc_id = page[-1].id
        if on_page is not None:
            on_page()
    return waiting_cc_pair_ids


def update_docs_chunk_count__no_commit(
    document_ids: list[str],
    doc_id_to_chunk_count: dict[str, int],
    db_session: Session,
) -> None:
    documents_to_update = (
        db_session.query(DbDocument).filter(DbDocument.id.in_(document_ids)).all()
    )
    for doc in documents_to_update:
        doc.chunk_count = doc_id_to_chunk_count[doc.id]


def update_docs_content_hash__no_commit(
    ids_to_new_hash: dict[str, str],
    db_session: Session,
) -> None:
    documents_to_update = (
        db_session.query(DbDocument)
        .filter(DbDocument.id.in_(ids_to_new_hash.keys()))
        .all()
    )
    for doc in documents_to_update:
        doc.content_hash = ids_to_new_hash[doc.id]


def update_docs_source_info__no_commit(
    ids_to_source_info: dict[str, tuple[str | None, int | None]],
    db_session: Session,
) -> None:
    """The reported type and size, written once the document reached the index
    so a failed write keeps them new and the change gates let it through again.
    A source that stops reporting sets them back to null."""
    if not ids_to_source_info:
        return
    documents_to_update = (
        db_session.query(DbDocument)
        .filter(DbDocument.id.in_(ids_to_source_info.keys()))
        .all()
    )
    for doc in documents_to_update:
        doc.source_mime_type, doc.source_size_bytes = ids_to_source_info[doc.id]


def _update_documents__no_commit(
    db_session: Session,
    targets: Select,
    changes: dict[str, Any],
    skip_locked: bool,
) -> int:
    """Updates the documents `targets` selects (a plain id select, no DISTINCT).
    With `skip_locked`, rows another transaction holds are left out, not waited
    for. The swap uses it for its pass inside the status flip: a batch that
    still holds a row reads PAST and stamps nothing, and the pass after the
    commit clears that row. Returns the row count."""
    if skip_locked:
        targets = targets.with_for_update(skip_locked=True)
    result = db_session.execute(
        update(DbDocument)
        .where(DbDocument.id.in_(targets))
        .values(**changes)
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount)  # ty: ignore[unresolved-attribute]


def clear_content_hash_for_cc_pair_since__no_commit(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    since: datetime,
    *,
    skip_locked: bool = False,
) -> int:
    """Forget what the index holds for this cc_pair's documents modified at or
    after `since`: a NULL hash never matches, so the next poll re-indexes them.
    Used at a reindex swap. Caller commits. Returns the rows cleared."""
    targets = select(DbDocument.id).where(
        DbDocument.id.in_(
            construct_document_id_select_for_connector_credential_pair(
                connector_id, credential_id
            )
        ),
        DbDocument.last_modified >= since,
        DbDocument.content_hash.isnot(None),
    )
    return _update_documents__no_commit(
        db_session, targets, {"content_hash": None}, skip_locked
    )


def clear_content_hash_for_failed_documents__no_commit(
    db_session: Session, search_settings_id: int, *, skip_locked: bool = False
) -> int:
    """Forget what the index holds for every document an attempt on these
    search settings failed on, resolved or not (UI Resolve does not re-index).
    The attempt moved the cursor past the document, so only a retry or a source
    change fetches it again, and a NULL hash makes that fetch index it. Used at
    a reindex swap for the FUTURE settings. Caller commits."""
    failed_ids = (
        select(IndexAttemptError.document_id)
        .join(IndexAttempt, IndexAttempt.id == IndexAttemptError.index_attempt_id)
        .where(
            IndexAttempt.search_settings_id == search_settings_id,
            IndexAttemptError.document_id.isnot(None),
        )
    )
    targets = select(DbDocument.id).where(
        DbDocument.id.in_(failed_ids), DbDocument.content_hash.isnot(None)
    )
    return _update_documents__no_commit(
        db_session, targets, {"content_hash": None}, skip_locked
    )


def mark_secondary_pending_documents_needs_sync__no_commit(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    *,
    skip_locked: bool = False,
) -> int:
    """Turn this cc_pair's deferred-FUTURE-write flags into a plain needs-sync,
    so the next metadata sync re-applies permissions and document sets on the
    current index. Used at a reindex swap. Caller commits."""
    targets = select(DbDocument.id).where(
        DbDocument.id.in_(
            construct_document_id_select_for_connector_credential_pair(
                connector_id, credential_id
            )
        ),
        DbDocument.secondary_only_sync_pending.is_(True),
    )
    return _update_documents__no_commit(
        db_session,
        targets,
        {"secondary_only_sync_pending": False, "last_synced": None},
        skip_locked,
    )


def mark_document_as_modified__no_commit(
    document_id: str,
    db_session: Session,
) -> datetime:
    stmt = select(DbDocument).where(DbDocument.id == document_id)
    doc = db_session.scalar(stmt)
    if doc is None:
        raise ValueError(f"No document with ID: {document_id}")

    modified_at = datetime.now(timezone.utc)
    doc.last_modified = modified_at
    return modified_at


def mark_documents_as_modified__no_commit(
    document_ids: list[str],
    db_session: Session,
) -> datetime:
    """Stamps one last_modified on every given document that exists and
    returns it."""
    modified_at = datetime.now(timezone.utc)
    db_session.execute(
        update(DbDocument)
        .where(DbDocument.id.in_(document_ids))
        .values(last_modified=modified_at)
    )
    return modified_at


def mark_document_as_modified(
    document_id: str,
    db_session: Session,
) -> None:
    mark_document_as_modified__no_commit(document_id, db_session)
    db_session.commit()


def _commit_free_documents_first(
    db_session: Session, document_ids: Collection[str]
) -> Iterator[Collection[str]]:
    """Yields the documents in batches to write, and commits after each: first those
    that no other transaction holds, then each of the others alone. So a transaction
    never waits for a row while it holds another one, and does not add a deadlock, in
    whatever order the other writers take the rows. When two other writers deadlock
    on a row that it waits for, Postgres can still stop this one. The session must
    hold no locks at the start."""
    free_ids = set(
        db_session.scalars(
            select(DbDocument.id)
            .where(DbDocument.id.in_(document_ids))
            .with_for_update(key_share=True, skip_locked=True)
        )
    )
    if free_ids:
        yield free_ids
    db_session.commit()
    for document_id in document_ids:
        if document_id not in free_ids:
            yield [document_id]
            db_session.commit()


# The check of a tenant marks documents, and other documents wait for that check.
_SYNC_MARK_LOCK_TIMEOUT = "2s"


def mark_document_ids_for_sync(
    db_session: Session, document_ids: Collection[str]
) -> None:
    """Marks the documents as modified, so metadata sync rewrites them. Commits.
    Raises when another transaction holds a row for too long. The documents before
    it are marked then, and the caller must try again later."""
    for batch in _commit_free_documents_first(db_session, document_ids):
        db_session.execute(
            text(f"SET LOCAL lock_timeout = '{_SYNC_MARK_LOCK_TIMEOUT}'")
        )
        db_session.execute(
            update(DbDocument)
            .where(DbDocument.id.in_(batch))
            .values(last_modified=later_last_modified())
            .execution_options(synchronize_session=False)
        )


def get_metadata_entry_counts(
    db_session: Session, document_ids: Collection[str]
) -> dict[str, int]:
    """How many chunks, external emails, external groups and user groups each
    document has. The memory of its metadata sync grows with them. The user groups
    are an upper bound: those that manage a cc_pair and those that read its data."""
    counts = (
        func.coalesce(DbDocument.chunk_count, 0)
        + func.coalesce(func.cardinality(DbDocument.external_user_emails), 0)
        + func.coalesce(func.cardinality(DbDocument.external_user_group_ids), 0)
    )
    stmt = select(DbDocument.id, counts).where(DbDocument.id.in_(document_ids))
    entry_counts = dict(db_session.execute(stmt).tuples().all())

    cc_pair_ids_by_document = get_cc_pair_ids_for_documents(
        db_session, list(entry_counts)
    )
    cc_pair_ids = set(chain.from_iterable(cc_pair_ids_by_document.values()))
    group_counts: Counter[int] = Counter()
    for link in (UserGroup__ConnectorCredentialPair, UserGroup__CCPairDataAccess):
        rows = db_session.execute(
            select(link.cc_pair_id, func.count())
            .where(link.cc_pair_id.in_(cc_pair_ids))
            .group_by(link.cc_pair_id)
        )
        group_counts.update(dict(rows.tuples().all()))
    for document_id, document_cc_pair_ids in cc_pair_ids_by_document.items():
        entry_counts[document_id] += sum(
            group_counts[cc_pair_id] for cc_pair_id in document_cc_pair_ids
        )
    return entry_counts


def mark_documents_as_synced__no_commit(
    db_session: Session,
    synced_as_of: Mapping[str, datetime],
    secondary_pending_ids: Collection[str] = (),
) -> None:
    """Stamps each document's own ``last_modified``, captured when the synced
    state was read.

    A document that was modified since is not stamped, and its ``last_modified``
    moves again. A sync that overlapped this one may have read the change already,
    and its index write may have landed before the older one of this sync. The move
    keeps the document stale in each order of the two calls. The next sync has no
    overlap and ends this.

    ``secondary_pending_ids``: reindex-port docs that PRESENT has but FUTURE does
    not have yet. Their needs-sync clears too, and the flag keeps the deferred
    FUTURE write until a sync reaches FUTURE."""
    if not synced_as_of:
        return
    synced = values(
        column("id", String),
        column("synced_as_of", DateTime(timezone=True)),
        column("secondary_pending", Boolean),
        name="synced",
    ).data(
        [
            (document_id, watermark, document_id in secondary_pending_ids)
            for document_id, watermark in synced_as_of.items()
        ]
    )
    is_unchanged = DbDocument.last_modified == synced.c.synced_as_of
    db_session.execute(
        update(DbDocument)
        .where(DbDocument.id == synced.c.id)
        .values(
            last_synced=case(
                (is_unchanged, synced.c.synced_as_of), else_=DbDocument.last_synced
            ),
            secondary_only_sync_pending=case(
                (is_unchanged, synced.c.secondary_pending),
                else_=DbDocument.secondary_only_sync_pending,
            ),
            last_modified=case(
                (is_unchanged, DbDocument.last_modified), else_=later_last_modified()
            ),
        )
        .execution_options(synchronize_session=False)
    )


def mark_documents_as_synced(
    db_session: Session,
    synced_as_of: Mapping[str, datetime],
    secondary_pending_ids: Collection[str] = (),
) -> None:
    """mark_documents_as_synced__no_commit in transactions of its own that never
    wait for a row while they hold another one."""
    for batch in _commit_free_documents_first(db_session, synced_as_of):
        mark_documents_as_synced__no_commit(
            db_session,
            {document_id: synced_as_of[document_id] for document_id in batch},
            secondary_pending_ids,
        )


def delete_documents_by_connector_credential_pair__no_commit(
    db_session: Session,
    document_ids: list[str],
    connector_credential_pair_identifier: (
        ConnectorCredentialPairIdentifier | None
    ) = None,
) -> None:
    """This deletes just the document by cc pair entries for a particular cc pair.
    Foreign key rows are left in place.
    The implicit assumption is that the document itself still has other cc_pair
    references and needs to continue existing.
    """
    stmt = delete(DocumentByConnectorCredentialPair).where(
        DocumentByConnectorCredentialPair.id.in_(document_ids)
    )
    if connector_credential_pair_identifier:
        stmt = stmt.where(
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == connector_credential_pair_identifier.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == connector_credential_pair_identifier.credential_id,
            )
        )
    db_session.execute(stmt)


def delete_all_documents_by_connector_credential_pair__no_commit(
    db_session: Session,
    connector_id: int,
    credential_id: int,
) -> None:
    """Deletes all document by connector credential pair entries for a specific connector and credential.
    This is primarily used during connector deletion to ensure all references are removed
    before deleting the connector itself. This is crucial because connector_id is part of the
    primary key in DocumentByConnectorCredentialPair, and attempting to delete the Connector
    would otherwise try to set the foreign key to NULL, which fails for primary keys.

    NOTE: Does not commit the transaction, this must be done by the caller.
    """
    stmt = delete(DocumentByConnectorCredentialPair).where(
        and_(
            DocumentByConnectorCredentialPair.connector_id == connector_id,
            DocumentByConnectorCredentialPair.credential_id == credential_id,
        )
    )
    db_session.execute(stmt)


def delete_documents__no_commit(db_session: Session, document_ids: list[str]) -> None:
    db_session.execute(delete(DbDocument).where(DbDocument.id.in_(document_ids)))


def get_file_ids_for_document_ids(
    db_session: Session,
    document_ids: list[str],
) -> list[str]:
    """Return the files that the given documents own: their non-null
    `file_id` values, without files that a connector owns."""
    if not document_ids:
        return []
    rows = (
        db_session.query(DbDocument.file_id)
        .filter(DbDocument.id.in_(document_ids))
        .filter(DbDocument.file_id.isnot(None))
        .all()
    )
    return without_connector_owned_files(
        db_session, [row.file_id for row in rows if row.file_id is not None]
    )


def without_connector_owned_files(
    db_session: Session, file_ids: list[str]
) -> list[str]:
    """Drop the files that a connector's `file_locations` lists. A File
    connector owns its uploads, so a document that stops using one must not
    delete it while the connector still reads it."""
    if not file_ids:
        return []
    listed = func.jsonb_array_elements_text(
        Connector.connector_specific_config["file_locations"]
    ).table_valued("value")
    owned = set(
        db_session.scalars(
            select(listed.c.value)
            .select_from(Connector)
            .join(listed, true())
            .where(listed.c.value.in_(file_ids))
        )
    )
    return [file_id for file_id in file_ids if file_id not in owned]


def get_document_id_to_file_id_map(
    db_session: Session,
    document_ids: list[str],
) -> dict[str, str]:
    """Return a `{document_id: file_id}` map for docs that have a file_id."""
    if not document_ids:
        return {}
    rows = (
        db_session.query(DbDocument.id, DbDocument.file_id)
        .filter(DbDocument.id.in_(document_ids))
        .filter(DbDocument.file_id.isnot(None))
        .all()
    )
    return {doc_id: file_id for doc_id, file_id in rows}  # noqa: C416  # unpacking types the SQLAlchemy Row


def delete_documents_complete__no_commit(
    db_session: Session, document_ids: list[str]
) -> None:
    """This completely deletes the documents from the db, including all foreign key relationships"""

    delete_from_kg_relationships__no_commit(
        db_session=db_session,
        document_ids=document_ids,
    )

    delete_from_kg_entities__no_commit(
        db_session=db_session,
        document_ids=document_ids,
    )

    delete_from_kg_relationships_extraction_staging__no_commit(
        db_session=db_session,
        document_ids=document_ids,
    )

    delete_from_kg_entities_extraction_staging__no_commit(
        db_session=db_session,
        document_ids=document_ids,
    )

    delete_chunk_stats_by_connector_credential_pair__no_commit(
        db_session=db_session,
        document_ids=document_ids,
    )

    delete_documents_by_connector_credential_pair__no_commit(db_session, document_ids)
    delete_document_feedback_for_documents__no_commit(
        document_ids=document_ids, db_session=db_session
    )
    delete_document_tags_for_documents__no_commit(
        document_ids=document_ids, db_session=db_session
    )
    delete_documents__no_commit(db_session, document_ids)


def delete_documents_complete(
    db_session: Session,
    document_ids: list[str],
) -> None:
    """Fully remove documents AND best-effort delete their attached files.

    To be used when a document is finished and should be disposed of.
    Removes the row and the potentially associated file.
    """
    file_ids_to_delete = get_file_ids_for_document_ids(
        db_session=db_session,
        document_ids=document_ids,
    )
    delete_documents_complete__no_commit(
        db_session=db_session,
        document_ids=document_ids,
    )
    db_session.commit()
    delete_files_best_effort(file_ids_to_delete)


def delete_all_documents_for_connector_credential_pair__no_commit(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    timeout: int = ONE_HOUR_IN_SECONDS,
) -> list[str]:
    """Delete all documents for a given connector credential pair, with their
    associated data (chunks, feedback, tags, etc.). Returns the ids of their
    attached files; the caller deletes those after its commit.

    NOTE: a bit inefficient, but it's not a big deal since this is done rarely - only during
    an index swap. If we wanted to make this more efficient, we could use a single delete
    statement + cascade.
    """
    batch_size = 1000
    start_time = time.monotonic()
    file_ids: list[str] = []

    while True:
        stmt = (
            select(DocumentByConnectorCredentialPair.id)
            .where(
                DocumentByConnectorCredentialPair.connector_id == connector_id,
                DocumentByConnectorCredentialPair.credential_id == credential_id,
            )
            .limit(batch_size)
        )
        document_ids = list(db_session.scalars(stmt).all())

        if not document_ids:
            return file_ids

        file_ids.extend(
            get_file_ids_for_document_ids(
                db_session=db_session, document_ids=document_ids
            )
        )
        delete_documents_complete__no_commit(
            db_session=db_session, document_ids=document_ids
        )

        if time.monotonic() - start_time > timeout:
            raise RuntimeError("Timeout reached while deleting documents")


def get_ingestion_documents(
    db_session: Session,
) -> list[DbDocument]:
    stmt = select(DbDocument).where(DbDocument.from_ingestion_api.is_(True))
    documents = db_session.execute(stmt).scalars().all()
    return list(documents)


def get_documents_by_cc_pair(
    cc_pair_id: int,
    db_session: Session,
) -> list[DbDocument]:
    return (
        db_session.query(DbDocument)
        .join(
            DocumentByConnectorCredentialPair,
            DbDocument.id == DocumentByConnectorCredentialPair.id,
        )
        .join(
            ConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .filter(ConnectorCredentialPair.id == cc_pair_id)
        .all()
    )


def get_document(
    document_id: str,
    db_session: Session,
) -> DbDocument | None:
    stmt = select(DbDocument).where(DbDocument.id == document_id)
    doc: DbDocument | None = db_session.execute(stmt).scalar_one_or_none()
    return doc


def get_documents_for_update(
    document_ids: list[str],
    db_session: Session,
) -> list[DbDocument]:
    """Locks the existing documents among the given ids. Rows are locked in id
    order so two batches that share documents cannot deadlock."""
    stmt = (
        select(DbDocument)
        .where(DbDocument.id.in_(document_ids))
        .order_by(DbDocument.id)
        .with_for_update()
    )
    return list(db_session.scalars(stmt))


def get_linked_cc_pair_ids_for_documents(
    db_session: Session,
    document_ids: list[str],
) -> dict[str, list[int]]:
    """Maps each document to every cc-pair that links it, DELETING ones
    included (unlike get_cc_pair_ids_for_documents)."""
    stmt = (
        select(DocumentByConnectorCredentialPair.id, ConnectorCredentialPair.id)
        .join(
            ConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .where(DocumentByConnectorCredentialPair.id.in_(document_ids))
    )
    doc_id_to_cc_pair_ids: dict[str, list[int]] = defaultdict(list)
    for document_id, cc_pair_id in db_session.execute(stmt):
        doc_id_to_cc_pair_ids[document_id].append(cc_pair_id)
    return dict(doc_id_to_cc_pair_ids)


def get_cc_pairs_for_document(
    db_session: Session,
    document_id: str,
) -> list[ConnectorCredentialPair]:
    stmt = (
        select(ConnectorCredentialPair)
        .join(
            DocumentByConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .where(DocumentByConnectorCredentialPair.id == document_id)
    )
    return list(db_session.execute(stmt).scalars().all())


def get_document_sources(
    db_session: Session,
    document_ids: list[str],
) -> dict[str, DocumentSource]:
    """Gets the sources for a list of document IDs.
    Returns a dictionary mapping document ID to its source.
    If a document has multiple sources (multiple CC pairs), returns the first one found.
    """
    stmt = (
        select(
            DocumentByConnectorCredentialPair.id,
            Connector.source,
        )
        .join(
            ConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .join(
            Connector,
            ConnectorCredentialPair.connector_id == Connector.id,
        )
        .where(DocumentByConnectorCredentialPair.id.in_(document_ids))
        .distinct()
    )

    results = db_session.execute(stmt).all()
    return {doc_id: source for doc_id, source in results}  # noqa: C416  # unpacking types the SQLAlchemy Row


def get_document_access_types(
    db_session: Session,
    document_ids: list[str],
) -> dict[str, set[AccessType]]:
    """Access types of every cc_pair each document is indexed under, except
    ones being deleted."""
    stmt: Select[tuple[str, AccessType]] = (
        select(
            DocumentByConnectorCredentialPair.id,
            ConnectorCredentialPair.access_type,
        )
        .join(
            ConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .where(DocumentByConnectorCredentialPair.id.in_(document_ids))
        .where(ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING)
    )
    access_types: dict[str, set[AccessType]] = defaultdict(set)
    for doc_id, access_type in db_session.execute(stmt).all():
        access_types[doc_id].add(access_type)
    return dict(access_types)


def fetch_chunk_counts_for_documents(
    document_ids: list[str],
    db_session: Session,
) -> list[tuple[str, int]]:
    """
    Return a list of (document_id, chunk_count) tuples.
    If a document_id is not found in the database, it will be returned with a chunk_count of 0.
    """
    stmt = select(DbDocument.id, DbDocument.chunk_count).where(
        DbDocument.id.in_(document_ids)
    )

    results = db_session.execute(stmt).all()

    chunk_counts = {str(row.id): row.chunk_count or 0 for row in results}

    return [(doc_id, chunk_counts.get(doc_id, 0)) for doc_id in document_ids]


def fetch_known_chunk_counts_for_documents(
    document_ids: list[str],
    db_session: Session,
) -> list[tuple[str, int | None]]:
    """(document_id, chunk_count) in the order given. The count is None when the
    document is missing or its chunk count is not known."""
    stmt = select(DbDocument.id, DbDocument.chunk_count).where(
        DbDocument.id.in_(document_ids)
    )
    chunk_counts = {str(row.id): row.chunk_count for row in db_session.execute(stmt)}
    return [(doc_id, chunk_counts.get(doc_id)) for doc_id in document_ids]


def reset_all_document_kg_stages(db_session: Session) -> int:
    """Reset the KG stage of all documents that are not in NOT_STARTED state to NOT_STARTED.

    Args:
        db_session (Session): The database session to use

    Returns:
        int: Number of documents that were reset
    """
    stmt = (
        update(DbDocument)
        .where(DbDocument.kg_stage != KGStage.NOT_STARTED)
        .values(kg_stage=KGStage.NOT_STARTED)
    )
    result = db_session.execute(stmt)

    return (
        result.rowcount  # ty: ignore[invalid-return-type]
        if hasattr(result, "rowcount")
        else 0
    )


def get_indexed_documents_for_cc_pair_with_id_containing(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    id_substring: str,
) -> list[DbDocument]:
    """The cc-pair's indexed documents whose id contains ``id_substring``
    (matched as a literal, not as a pattern)."""
    stmt = (
        select(DbDocument)
        .join(
            DocumentByConnectorCredentialPair,
            DocumentByConnectorCredentialPair.id == DbDocument.id,
        )
        .where(
            DocumentByConnectorCredentialPair.connector_id == connector_id,
            DocumentByConnectorCredentialPair.credential_id == credential_id,
            DocumentByConnectorCredentialPair.has_been_indexed.is_(True),
            DbDocument.id.contains(id_substring, autoescape=True),
        )
    )
    return list(db_session.execute(stmt).scalars().all())
