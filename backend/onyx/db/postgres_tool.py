"""Agent-facing restricted query layer for the Postgres tool.

These functions back the `postgres_query` built-in tool: structured, ACL-safe
queries over a small allowlist of tables, as an alternative to semantic search
for questions about metadata, structure, counting, or the user's own history.

They are a distinct layer on top of the internal query helpers — filters are
explicit typed parameters (the tool schema is the column allowlist), every
query is capped and runs under a statement timeout, and each table applies its
own access-control mechanism (document ACL, hierarchy versioned filter,
chat ownership).
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any
from uuid import UUID

from psycopg2.errors import QueryCanceled
from pydantic import BaseModel, ConfigDict
from sqlalchemy import (
    Select,
    String,
    and_,
    case,
    cast,
    exists,
    false,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
    union,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Result
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.expression import CTE, Subquery

from onyx.configs.constants import DocumentSource
from onyx.context.search.models import TimeRange
from onyx.db.document_access import (
    apply_document_access_branches,
    resolve_document_access_pairs,
    resolved_document_access_branches,
)
from onyx.db.enums import (
    AccessType,
    CCPairRole,
    ConnectorCredentialPairStatus,
    HierarchyNodeType,
)
from onyx.db.hierarchy import escape_like_pattern, hierarchy_node_own_document_id
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Document,
    Document__Tag,
    DocumentByConnectorCredentialPair,
    DocumentSet,
    DocumentSet__ConnectorCredentialPair,
    HierarchyNode,
)
from onyx.db.models import Tag as TagRow
from onyx.db.postgres_tool_models import (
    DocumentCursor,
    DocumentOrder,
    DocumentScope,
    GroupCount,
)
from onyx.document_index.opensearch.constants import ASSUMED_DOCUMENT_AGE_DAYS
from onyx.utils.variable_functionality import fetch_versioned_implementation

POSTGRES_TOOL_DEFAULT_LIMIT = 25
POSTGRES_TOOL_MAX_LIMIT = 100

# Substring filters are unindexed ILIKE scans and counts can join large tables;
# the tool runs synchronously in the chat loop, so a runaway query must die
# rather than stall the response.
_POSTGRES_TOOL_STATEMENT_TIMEOUT = "10s"
# A listing's total is extra information; it must not make a cheap first page
# slow or fail it.
_OPTIONAL_COUNT_TIMEOUT = "2s"
# The newest documents that a listing checks one at a time before it falls back
# to sorting every accessible document. A user who can read about 1% of them
# fills a default page; the bound limits what the walk costs everyone else.
_MAX_WALKED_DOCUMENTS = 2_500


class PostgresToolQueryTimeoutError(Exception):
    """Raised when a tool query exceeds the statement timeout.

    The tool layer converts this into an LLM-facing "query too broad — narrow
    your filters" error.
    """


class DocumentGroupBy(str, Enum):
    SOURCE = "source"
    OWNER = "owner"


def _clamp_limit(limit: int) -> int:
    return max(1, min(limit, POSTGRES_TOOL_MAX_LIMIT))


@contextmanager
def _timeouts_as_tool_errors() -> Iterator[None]:
    try:
        yield
    except OperationalError as e:
        if isinstance(e.orig, QueryCanceled):
            raise PostgresToolQueryTimeoutError(
                "Query exceeded the statement timeout"
            ) from e
        raise


@contextmanager
def tool_transaction(db_session: Session) -> Iterator[None]:
    """Run a tool call's read. One snapshot covers the access pairs that a
    document query resolves first and the rows they then filter, so a pair
    revoked in between cannot grant. The statement timeout covers every
    statement, the access lookups included, and each timeout raises
    PostgresToolQueryTimeoutError."""
    with _timeouts_as_tool_errors():
        db_session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        db_session.execute(
            select(
                func.set_config(
                    "statement_timeout", _POSTGRES_TOOL_STATEMENT_TIMEOUT, True
                )
            )
        )
        yield


def _execute_with_timeout(db_session: Session, stmt: Select) -> Result:
    """Execute under the tool's statement timeout.

    The timeout is transaction-local and stays in effect for the rest of the
    transaction — callers are expected to use a session dedicated to the tool
    query.
    """
    db_session.execute(
        select(
            func.set_config("statement_timeout", _POSTGRES_TOOL_STATEMENT_TIMEOUT, True)
        )
    )
    try:
        return db_session.execute(stmt)
    except OperationalError as e:
        if isinstance(e.orig, QueryCanceled):
            raise PostgresToolQueryTimeoutError(
                "Query exceeded the statement timeout"
            ) from e
        raise


def _ilike_contains(
    column: InstrumentedAttribute[str] | InstrumentedAttribute[str | None],
    substrings: list[str],
) -> ColumnElement[bool]:
    """The column contains any of the substrings."""
    return or_(
        *(
            column.ilike(f"%{escape_like_pattern(substring)}%", escape="\\")
            for substring in substrings
        )
    )


# =========================== Knowledge scope ===========================


def _hierarchy_subtree(node_ids: list[int]) -> CTE:
    """The given hierarchy nodes and all their descendants. UNION drops repeated
    rows, so a cycle in `parent_id` ends the walk."""
    subtree = (
        select(HierarchyNode.id)
        .where(HierarchyNode.id.in_(node_ids))
        .cte("knowledge_subtree", recursive=True)
    )
    child = aliased(HierarchyNode)
    return subtree.union(
        select(child.id).join(subtree, child.parent_id == subtree.c.id)
    )


def _scope_subtree(scope: DocumentScope) -> CTE | None:
    if not scope.hierarchy_node_ids:
        return None
    return _hierarchy_subtree(scope.hierarchy_node_ids)


def _in_document_sets(document_set_names: list[str]) -> ColumnElement[bool]:
    """A document is in one of the sets when any of its cc_pairs is, as for the
    document sets that sync writes to the index
    (`fetch_document_sets_for_documents`)."""
    doc_cc = aliased(DocumentByConnectorCredentialPair)
    cc_pair = aliased(ConnectorCredentialPair)
    return exists(
        select(1)
        .select_from(doc_cc)
        .join(
            cc_pair,
            and_(
                doc_cc.connector_id == cc_pair.connector_id,
                doc_cc.credential_id == cc_pair.credential_id,
            ),
        )
        .join(
            DocumentSet__ConnectorCredentialPair,
            and_(
                DocumentSet__ConnectorCredentialPair.connector_credential_pair_id
                == cc_pair.id,
                DocumentSet__ConnectorCredentialPair.is_current.is_(True),
            ),
        )
        .join(
            DocumentSet,
            DocumentSet.id == DocumentSet__ConnectorCredentialPair.document_set_id,
        )
        .where(
            doc_cc.id == Document.id,
            cc_pair.status != ConnectorCredentialPairStatus.DELETING,
            DocumentSet.name.in_(document_set_names),
        )
    )


def _document_knowledge_filter(
    scope: DocumentScope, subtree: CTE | None
) -> ColumnElement[bool]:
    """A document is in the knowledge when any knowledge element matches it.
    `subtree` is `_hierarchy_subtree` of the scope's nodes, built once per
    statement because a CTE name must be unique in it."""
    clauses: list[ColumnElement[bool]] = []
    if scope.document_set_names:
        clauses.append(_in_document_sets(scope.document_set_names))
    if scope.attached_document_ids:
        clauses.append(Document.id.in_(scope.attached_document_ids))
    if subtree is not None:
        clauses.append(Document.parent_hierarchy_node_id.in_(select(subtree.c.id)))
        # A selected node can itself be a document, such as a Confluence page.
        own_document_id = hierarchy_node_own_document_id()
        clauses.append(
            Document.id.in_(
                select(own_document_id).where(
                    HierarchyNode.id.in_(scope.hierarchy_node_ids),
                    own_document_id.is_not(None),
                )
            )
        )
    return or_(*clauses) if clauses else false()


def _date_range_filter(
    column: InstrumentedAttribute[datetime | None],
    time_range: TimeRange,
    *,
    include_undated: bool,
) -> ColumnElement[bool]:
    bounds: list[ColumnElement[bool]] = []
    if time_range.start is not None:
        bounds.append(column >= time_range.start)
    if time_range.end is not None:
        bounds.append(column <= time_range.end)
    in_range = and_(*bounds)
    return or_(column.is_(None), in_range) if include_undated else in_range


def _document_scope_filter(scope: DocumentScope) -> ColumnElement[bool]:
    """The knowledge clause ANDed with the request filters, except source
    types: those limit the pairs that grant access (`document_source_types`)."""
    return and_(true(), *_document_scope_clauses(scope))


def _document_scope_clauses(scope: DocumentScope) -> list[ColumnElement[bool]]:
    """The conditions of `_document_scope_filter`; empty when the scope does
    not filter documents."""
    clauses: list[ColumnElement[bool]] = []
    if scope.restricts_knowledge:
        clauses.append(_document_knowledge_filter(scope, _scope_subtree(scope)))
    if scope.required_document_set_names:
        clauses.append(_in_document_sets(scope.required_document_set_names))
    # Undated documents follow the search filter: a created range keeps them,
    # and an updated range keeps them only for an old, open-ended start.
    created = scope.created_at_range
    if created is not None and created.has_bounds():
        clauses.append(
            _date_range_filter(Document.doc_created_at, created, include_undated=True)
        )
    updated = scope.updated_at_range
    if updated is not None and updated.has_bounds():
        old_open_start = (
            updated.start is not None
            and updated.end is None
            and updated.start
            < datetime.now(timezone.utc) - timedelta(days=ASSUMED_DOCUMENT_AGE_DAYS)
        )
        clauses.append(
            _date_range_filter(
                Document.doc_updated_at, updated, include_undated=old_open_start
            )
        )
    if scope.tags:
        clauses.append(
            exists(
                select(1)
                .select_from(Document__Tag)
                .join(TagRow, TagRow.id == Document__Tag.tag_id)
                .where(
                    Document__Tag.document_id == Document.id,
                    or_(
                        *(
                            and_(
                                TagRow.tag_key == tag.tag_key,
                                TagRow.tag_value == tag.tag_value,
                            )
                            for tag in scope.tags
                        )
                    ),
                )
            )
        )
    return clauses


def _hierarchy_scope_filter(scope: DocumentScope) -> ColumnElement[bool]:
    """Folders in the selected subtrees, or that directly hold a document in
    the knowledge."""
    clauses: list[ColumnElement[bool]] = []
    if scope.source_types is not None:
        clauses.append(HierarchyNode.source.in_(scope.source_types))
    if scope.restricts_knowledge:
        knowledge: list[ColumnElement[bool]] = []
        subtree = _scope_subtree(scope)
        if subtree is not None:
            knowledge.append(HierarchyNode.id.in_(select(subtree.c.id)))
        if scope.has_document_knowledge:
            knowledge.append(
                HierarchyNode.id.in_(
                    select(Document.parent_hierarchy_node_id).where(
                        _document_knowledge_filter(scope, subtree)
                    )
                )
            )
        clauses.append(or_(*knowledge) if knowledge else false())
    if scope.required_document_set_names:
        clauses.append(
            HierarchyNode.id.in_(
                select(Document.parent_hierarchy_node_id).where(
                    _in_document_sets(scope.required_document_set_names)
                )
            )
        )
    return and_(true(), *clauses)


# ============================== Document ==============================


def document_source_types(
    source_type: list[DocumentSource] | None, scope: DocumentScope | None
) -> list[DocumentSource] | None:
    """The sources the request and the scope both allow; None allows all."""
    scope_sources = scope.source_types if scope is not None else None
    if source_type is None:
        return scope_sources
    if scope_sources is None:
        return source_type
    return [source for source in source_type if source in scope_sources]


def _document_access_branches(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    *,
    user_id: UUID | None,
    prior_emails: list[str] | None,
    source_type: list[DocumentSource] | None,
    scope: DocumentScope | None,
) -> list[ColumnElement[bool]]:
    """`resolved_document_access_branches` for the user and the requested
    sources."""
    with _timeouts_as_tool_errors():
        pairs = resolve_document_access_pairs(
            db_session, user_id, document_source_types(source_type, scope)
        )
        return resolved_document_access_branches(
            db_session,
            pairs,
            user_email,
            external_group_ids,
            user_id=user_id,
            prior_emails=prior_emails,
        )


def _needs_source_check() -> ColumnElement[bool]:
    """Documents that a pair holds whose grant can need the personal index
    re-check: a pair that is not STANDARD (a template's user or content
    pair), or a pair of a connector with search_time_check. Another pair can
    still grant such a document outright; the re-check decides. Aliased, so
    that it does not correlate with the pair join of the access filter."""
    pair_row = aliased(DocumentByConnectorCredentialPair)
    pair = aliased(ConnectorCredentialPair)
    connector = aliased(Connector)
    return (
        exists()
        .where(
            pair_row.id == Document.id,
            pair.connector_id == pair_row.connector_id,
            pair.credential_id == pair_row.credential_id,
            connector.id == pair.connector_id,
            or_(
                pair.role != CCPairRole.STANDARD,
                connector.search_time_check.is_(True),
            ),
        )
        .correlate(Document)
    )


def _apply_document_filters(
    db_session: Session,
    stmt: Select,
    user_email: str | None,
    external_group_ids: list[str],
    *,
    user_id: UUID | None,
    prior_emails: list[str] | None,
    source_type: list[DocumentSource] | None,
    title_contains: list[str] | None,
    updated_after: datetime | None,
    updated_before: datetime | None,
    owned_by: list[str] | None,
    parent_hierarchy_node_id: list[int] | None,
    scope: DocumentScope | None,
    ensure_connector_join: bool = False,
    document_ids: list[str] | None = None,
    access: ColumnElement[bool] | None = None,
    needs_source_check: bool | None = None,
) -> Select:
    """Apply the document ACL plus the allowlisted filters.

    The ACL is `apply_document_access_filter`'s, with the granting pairs
    resolved first (`resolve_document_access_pairs`), so the planner sees each
    pair's real size. `access` replaces it with a clause built from
    `_document_access_branches`. A document in multiple cc_pairs yields
    duplicate rows, so callers must dedupe (`GROUP BY` / `DISTINCT` /
    `UNION`). `needs_source_check`: None for every document, True for only
    the documents that can need the personal index re-check, False for only
    the others. `hidden` documents are excluded here — admins hid them from
    search, and this tool must not be a bypass.

    Date filters compare against `doc_updated_at` (source-updated time), so
    documents with an unknown source timestamp fall out of any date range.

    Source filtering limits the granting pairs, so a document is attributed to
    a source only when that source's cc_pair grants access. This only diverges
    for a doc id shared across cc_pairs of *different* sources — practically
    nonexistent, since doc ids embed source-specific URLs/ids.
    """
    if access is None:
        branches = _document_access_branches(
            db_session,
            user_email,
            external_group_ids,
            user_id=user_id,
            prior_emails=prior_emails,
            source_type=source_type,
            scope=scope,
        )
    else:
        branches = [access]
    stmt = apply_document_access_branches(stmt, branches).where(
        Document.hidden.is_(False)
    )

    if ensure_connector_join:
        stmt = stmt.join(
            Connector, Connector.id == DocumentByConnectorCredentialPair.connector_id
        )
    if title_contains is not None:
        stmt = stmt.where(_ilike_contains(Document.semantic_id, title_contains))
    if updated_after is not None:
        stmt = stmt.where(Document.doc_updated_at >= updated_after)
    if updated_before is not None:
        stmt = stmt.where(Document.doc_updated_at < updated_before)
    if owned_by is not None:
        stmt = stmt.where(
            Document.primary_owners.overlap(
                cast(postgresql.array(owned_by), postgresql.ARRAY(String))
            )
        )
    if parent_hierarchy_node_id is not None:
        stmt = stmt.where(
            Document.parent_hierarchy_node_id.in_(parent_hierarchy_node_id)
        )
    if scope is not None:
        stmt = stmt.where(_document_scope_filter(scope))
    if document_ids is not None:
        stmt = stmt.where(Document.id.in_(document_ids))
    if needs_source_check is not None:
        stmt = stmt.where(
            _needs_source_check() if needs_source_check else ~_needs_source_check()
        )
    return stmt


class DocumentPage(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    rows: list[tuple[Document, DocumentSource]]
    # Set when more documents match after this page.
    next_cursor: DocumentCursor | None


def _order_column(
    order: DocumentOrder,
) -> InstrumentedAttribute[datetime | None] | InstrumentedAttribute[str]:
    if order in (DocumentOrder.UPDATED_DESC, DocumentOrder.UPDATED_ASC):
        return Document.doc_updated_at
    if order in (DocumentOrder.CREATED_DESC, DocumentOrder.CREATED_ASC):
        return Document.doc_created_at
    return Document.semantic_id


def _after_document_cursor(
    cursor: DocumentCursor, order: DocumentOrder
) -> ColumnElement[bool]:
    """Documents after `cursor` in `order`: the ordered column with NULLS
    LAST, then `id` in the same direction."""
    column = _order_column(order)
    descending = order.is_descending
    id_after = (
        Document.id < cursor.document_id
        if descending
        else Document.id > cursor.document_id
    )
    if cursor.sort_value is None:
        return and_(column.is_(None), id_after)
    value_after = (
        column < cursor.sort_value if descending else column > cursor.sort_value
    )
    return or_(
        value_after,
        and_(column == cursor.sort_value, id_after),
        column.is_(None),
    )


def _document_order_by(
    order: DocumentOrder,
) -> tuple[ColumnElement[Any], ColumnElement[Any]]:
    column = _order_column(order)
    if order.is_descending:
        return column.desc().nulls_last(), Document.id.desc()
    return column.asc().nulls_last(), Document.id.asc()


def _filters_documents(scope: DocumentScope | None, *filters: object) -> bool:
    """Whether the request limits the documents, not only the pairs that grant
    access (`document_source_types`)."""
    return any(value is not None for value in filters) or (
        scope is not None and bool(_document_scope_clauses(scope))
    )


def _newest_documents(
    db_session: Session,
    access_branches: list[ColumnElement[bool]],
    after: DocumentCursor | None,
    limit: int,
) -> list[tuple[Document, DocumentSource, datetime | None]] | None:
    """The first `limit` accessible documents after `after` in UPDATED_DESC
    order, or None when the bounded walk does not find that many. The walk
    reads `ix_document_doc_updated_at_id` and checks the access of one document
    at a time, so it stops at the last row that it returns."""
    # The document id must stay the only way into the pair table. With missing
    # statistics, Postgres would otherwise start from the user's pairs or from
    # the connectors, and look up each document one time for each of them. An
    # index cannot match a CASE, and a subquery cannot start the lookup.
    source_of_pair = (
        select(Connector.source)
        .where(Connector.id == DocumentByConnectorCredentialPair.connector_id)
        .correlate(DocumentByConnectorCredentialPair)
        .scalar_subquery()
    )
    granted_source = (
        select(func.min(source_of_pair))
        .select_from(DocumentByConnectorCredentialPair)
        .where(
            DocumentByConnectorCredentialPair.id == Document.id,
            case((or_(*access_branches), true()), else_=false()),
        )
        .correlate(Document)
        .scalar_subquery()
    )
    # The bound counts every document, so nothing but the start of the walk may
    # filter here.
    walk = select(Document, granted_source.label("granted_source"))
    if after is not None and after.sort_value is not None:
        # The OR in `_after_document_cursor` cannot start an index scan. This
        # leaves out the undated documents, which sort after all of these.
        walk = walk.where(
            tuple_(Document.doc_updated_at, Document.id)
            < tuple_(literal(after.sort_value), literal(after.document_id))
        )
    elif after is not None:
        walk = walk.where(_after_document_cursor(after, DocumentOrder.UPDATED_DESC))
    walked = (
        walk.order_by(*_document_order_by(DocumentOrder.UPDATED_DESC))
        .limit(_MAX_WALKED_DOCUMENTS)
        .subquery()
    )
    document = aliased(Document, walked)
    stmt = (
        select(document, walked.c.granted_source, document.doc_updated_at)
        .where(walked.c.granted_source.is_not(None), document.hidden.is_(False))
        .order_by(document.doc_updated_at.desc().nulls_last(), document.id.desc())
        .limit(limit)
    )
    # With missing statistics, Postgres can spend seconds to compile this
    # statement, which then runs for milliseconds. Ends with the transaction.
    db_session.execute(select(func.set_config("jit", "off", True)))
    rows = list(_execute_with_timeout(db_session, stmt).tuples())
    return rows if len(rows) == limit else None


def query_documents_for_tool(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    *,
    user_id: UUID | None = None,
    prior_emails: list[str] | None = None,
    source_type: list[DocumentSource] | None = None,
    title_contains: list[str] | None = None,
    updated_after: datetime | None = None,
    updated_before: datetime | None = None,
    owned_by: list[str] | None = None,
    parent_hierarchy_node_id: list[int] | None = None,
    scope: DocumentScope | None = None,
    order: DocumentOrder = DocumentOrder.UPDATED_DESC,
    after: DocumentCursor | None = None,
    limit: int = POSTGRES_TOOL_DEFAULT_LIMIT,
    document_ids: list[str] | None = None,
) -> DocumentPage:
    """One page of accessible documents matching the filters, with their
    connector source, in `order`. `after` continues from the previous page's
    `next_cursor`, which must come from the same order. Keyset paging:
    documents indexed between pages cannot shift the pages. A document whose
    ordered value changes between pages moves in the order, so it can be
    skipped or repeated. A listing in the newest-updated order with no document
    filter first tries `_newest_documents`; the others sort the matching
    documents."""
    branches = _document_access_branches(
        db_session,
        user_email,
        external_group_ids,
        user_id=user_id,
        prior_emails=prior_emails,
        source_type=source_type,
        scope=scope,
    )
    if not branches:
        return DocumentPage(rows=[], next_cursor=None)
    page_size = _clamp_limit(limit)
    if order == DocumentOrder.UPDATED_DESC and not _filters_documents(
        scope,
        title_contains,
        updated_after,
        updated_before,
        owned_by,
        parent_hierarchy_node_id,
        document_ids,
    ):
        newest = _newest_documents(db_session, branches, after, page_size + 1)
        if newest is not None:
            return _document_page(newest, page_size)
    column = _order_column(order)
    # One row per document even when cc_pairs of two sources grant access.
    # The ordered value is selected as a column too: the cursor must not read
    # it from a Document the session loaded earlier.
    stmt = select(Document, func.min(Connector.source), column)
    stmt = _apply_document_filters(
        db_session,
        stmt,
        user_email,
        external_group_ids,
        user_id=user_id,
        prior_emails=prior_emails,
        source_type=source_type,
        title_contains=title_contains,
        updated_after=updated_after,
        updated_before=updated_before,
        owned_by=owned_by,
        parent_hierarchy_node_id=parent_hierarchy_node_id,
        scope=scope,
        ensure_connector_join=True,
        document_ids=document_ids,
        access=or_(*branches),
    )
    if after is not None:
        stmt = stmt.where(_after_document_cursor(after, order))
    stmt = (
        stmt.group_by(Document.id)
        .order_by(*_document_order_by(order))
        .limit(page_size + 1)
    )
    return _document_page(
        list(_execute_with_timeout(db_session, stmt).tuples()), page_size
    )


def _document_page(
    result: list[tuple[Document, DocumentSource, Any]], page_size: int
) -> DocumentPage:
    """The page of a listing that read one row more than `page_size`, which
    tells whether another page exists."""
    rows = [(doc, source) for doc, source, _ in result[:page_size]]
    if len(result) <= page_size:
        return DocumentPage(rows=rows, next_cursor=None)
    last_doc, _, last_value = result[page_size - 1]
    return DocumentPage(
        rows=rows,
        next_cursor=DocumentCursor(sort_value=last_value, document_id=last_doc.id),
    )


def query_document_keys_for_tool(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    *,
    user_id: UUID | None,
    prior_emails: list[str] | None,
    source_type: list[DocumentSource] | None,
    title_contains: list[str] | None,
    updated_after: datetime | None,
    updated_before: datetime | None,
    owned_by: list[str] | None,
    parent_hierarchy_node_id: list[int] | None,
    scope: DocumentScope | None,
    order: DocumentOrder,
    after: DocumentCursor | None,
    limit: int,
    needs_source_check: bool | None = None,
) -> list[DocumentCursor]:
    """The positions of the next `limit` accessible documents after `after`
    in `order`, without loading the documents. A content filter checks them
    in batches larger than a listing page."""
    column = _order_column(order)
    stmt = select(Document.id, column)
    stmt = _apply_document_filters(
        db_session,
        stmt,
        user_email,
        external_group_ids,
        user_id=user_id,
        prior_emails=prior_emails,
        source_type=source_type,
        title_contains=title_contains,
        updated_after=updated_after,
        updated_before=updated_before,
        owned_by=owned_by,
        parent_hierarchy_node_id=parent_hierarchy_node_id,
        scope=scope,
        needs_source_check=needs_source_check,
    )
    if after is not None:
        stmt = stmt.where(_after_document_cursor(after, order))
    stmt = stmt.group_by(Document.id).order_by(*_document_order_by(order)).limit(limit)
    return [
        DocumentCursor(sort_value=sort_value, document_id=document_id)
        for document_id, sort_value in _execute_with_timeout(db_session, stmt).tuples()
    ]


def filter_document_ids_for_tool(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    document_ids: list[str],
    *,
    user_id: UUID | None,
    prior_emails: list[str] | None,
    source_type: list[DocumentSource] | None,
    title_contains: list[str] | None,
    updated_after: datetime | None,
    updated_before: datetime | None,
    owned_by: list[str] | None,
    parent_hierarchy_node_id: list[int] | None,
    scope: DocumentScope | None,
    needs_source_check: bool | None = None,
) -> set[str]:
    """The given documents that are accessible and match the filters."""
    stmt = _apply_document_filters(
        db_session,
        select(Document.id).distinct(),
        user_email,
        external_group_ids,
        user_id=user_id,
        prior_emails=prior_emails,
        source_type=source_type,
        title_contains=title_contains,
        updated_after=updated_after,
        updated_before=updated_before,
        owned_by=owned_by,
        parent_hierarchy_node_id=parent_hierarchy_node_id,
        scope=scope,
        document_ids=document_ids,
        needs_source_check=needs_source_check,
    )
    return set(_execute_with_timeout(db_session, stmt).scalars())


def hierarchy_node_own_document_ids(
    db_session: Session, node_ids: list[int]
) -> list[str]:
    """The documents that the nodes themselves are, such as Confluence pages."""
    own_document_id = hierarchy_node_own_document_id()
    stmt = select(own_document_id).where(
        HierarchyNode.id.in_(node_ids), own_document_id.is_not(None)
    )
    return [
        document_id
        for document_id in _execute_with_timeout(db_session, stmt).scalars()
        if document_id is not None
    ]


def public_cc_pair_ids_for_sources(
    db_session: Session, sources: list[DocumentSource]
) -> list[int]:
    """The live public cc-pairs of the sources."""
    stmt = (
        select(ConnectorCredentialPair.id)
        .join(Connector, Connector.id == ConnectorCredentialPair.connector_id)
        .where(
            Connector.source.in_(sources),
            ConnectorCredentialPair.access_type == AccessType.PUBLIC,
            ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING,
        )
    )
    return list(_execute_with_timeout(db_session, stmt).scalars())


def _count_documents_stmt(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    *,
    user_id: UUID | None,
    prior_emails: list[str] | None,
    source_type: list[DocumentSource] | None,
    title_contains: list[str] | None,
    updated_after: datetime | None,
    updated_before: datetime | None,
    owned_by: list[str] | None,
    parent_hierarchy_node_id: list[int] | None,
    scope: DocumentScope | None,
    needs_source_check: bool | None = None,
) -> Select:
    rows = _distinct_accessible_document_rows(
        db_session,
        lambda: select(_document_id_key()).select_from(Document),
        user_email,
        external_group_ids,
        user_id=user_id,
        prior_emails=prior_emails,
        source_type=source_type,
        title_contains=title_contains,
        updated_after=updated_after,
        updated_before=updated_before,
        owned_by=owned_by,
        parent_hierarchy_node_id=parent_hierarchy_node_id,
        scope=scope,
        needs_source_check=needs_source_check,
    )
    if rows is None:
        return select(literal(0))
    return select(func.count()).select_from(rows)


def _document_id_key() -> ColumnElement[str]:
    """`Document.id` for removing duplicate rows. Byte order ("C") sorts
    much faster than the database's text collation and gives the same
    equality."""
    return Document.id.collate("C").label("id")


def _distinct_accessible_document_rows(
    db_session: Session,
    make_rows: Callable[[], Select],
    user_email: str | None,
    external_group_ids: list[str],
    *,
    user_id: UUID | None,
    prior_emails: list[str] | None,
    source_type: list[DocumentSource] | None,
    title_contains: list[str] | None,
    updated_after: datetime | None,
    updated_before: datetime | None,
    owned_by: list[str] | None,
    parent_hierarchy_node_id: list[int] | None,
    scope: DocumentScope | None,
    ensure_connector_join: bool = False,
    needs_source_check: bool | None = None,
) -> Subquery | None:
    """The rows of `make_rows()` for the accessible documents that match the
    filters, without duplicates; None when no pair grants the user anything.
    The rows must include `_document_id_key()`.

    Without a document filter, each access branch is its own SELECT under
    UNION, so the ACL branch checks the document ACL before it joins the pair
    table. With a document filter, one scan that applies it is faster."""
    branches = _document_access_branches(
        db_session,
        user_email,
        external_group_ids,
        user_id=user_id,
        prior_emails=prior_emails,
        source_type=source_type,
        scope=scope,
    )
    filters_documents = _filters_documents(
        scope,
        title_contains,
        updated_after,
        updated_before,
        owned_by,
        parent_hierarchy_node_id,
    )
    # The scope's knowledge clause counts as a document filter, so its CTE,
    # whose name must be unique in a statement, never reaches two branches.
    if filters_documents and len(branches) > 1:
        branches = [or_(*branches)]
    selects = [
        _apply_document_filters(
            db_session,
            make_rows(),
            user_email,
            external_group_ids,
            user_id=user_id,
            prior_emails=prior_emails,
            source_type=source_type,
            title_contains=title_contains,
            updated_after=updated_after,
            updated_before=updated_before,
            owned_by=owned_by,
            parent_hierarchy_node_id=parent_hierarchy_node_id,
            scope=scope,
            ensure_connector_join=ensure_connector_join,
            access=branch,
            needs_source_check=needs_source_check,
        )
        for branch in branches
    ]
    if not selects:
        return None
    if len(selects) == 1:
        return selects[0].distinct().subquery()
    return union(*selects).subquery()


def count_documents_for_tool(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    *,
    user_id: UUID | None = None,
    prior_emails: list[str] | None = None,
    source_type: list[DocumentSource] | None = None,
    title_contains: list[str] | None = None,
    updated_after: datetime | None = None,
    updated_before: datetime | None = None,
    owned_by: list[str] | None = None,
    parent_hierarchy_node_id: list[int] | None = None,
    scope: DocumentScope | None = None,
    needs_source_check: bool | None = None,
) -> int:
    """Exact count of accessible documents matching the filters."""
    stmt = _count_documents_stmt(
        db_session,
        user_email,
        external_group_ids,
        user_id=user_id,
        prior_emails=prior_emails,
        source_type=source_type,
        title_contains=title_contains,
        updated_after=updated_after,
        updated_before=updated_before,
        owned_by=owned_by,
        parent_hierarchy_node_id=parent_hierarchy_node_id,
        scope=scope,
        needs_source_check=needs_source_check,
    )
    return _execute_with_timeout(db_session, stmt).scalar_one()


def try_count_documents_for_tool(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    *,
    user_id: UUID | None = None,
    prior_emails: list[str] | None = None,
    source_type: list[DocumentSource] | None = None,
    title_contains: list[str] | None = None,
    updated_after: datetime | None = None,
    updated_before: datetime | None = None,
    owned_by: list[str] | None = None,
    parent_hierarchy_node_id: list[int] | None = None,
    scope: DocumentScope | None = None,
    needs_source_check: bool | None = None,
) -> int | None:
    """`count_documents_for_tool` under a short timeout, or None when it runs
    out. A savepoint keeps the session usable after the cancel. The timeout
    also covers the access lookups that build the statement."""
    savepoint = db_session.begin_nested()
    try:
        with _timeouts_as_tool_errors():
            db_session.execute(
                select(
                    func.set_config("statement_timeout", _OPTIONAL_COUNT_TIMEOUT, True)
                )
            )
            stmt = _count_documents_stmt(
                db_session,
                user_email,
                external_group_ids,
                user_id=user_id,
                prior_emails=prior_emails,
                source_type=source_type,
                title_contains=title_contains,
                updated_after=updated_after,
                updated_before=updated_before,
                owned_by=owned_by,
                parent_hierarchy_node_id=parent_hierarchy_node_id,
                scope=scope,
                needs_source_check=needs_source_check,
            )
            count = db_session.execute(stmt).scalar_one()
    except PostgresToolQueryTimeoutError:
        savepoint.rollback()
        return None
    # Also ends the savepoint's shorter timeout.
    savepoint.rollback()
    return count


def count_documents_grouped_for_tool(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    group_by: DocumentGroupBy,
    *,
    user_id: UUID | None = None,
    prior_emails: list[str] | None = None,
    source_type: list[DocumentSource] | None = None,
    title_contains: list[str] | None = None,
    updated_after: datetime | None = None,
    updated_before: datetime | None = None,
    owned_by: list[str] | None = None,
    parent_hierarchy_node_id: list[int] | None = None,
    scope: DocumentScope | None = None,
    needs_source_check: bool | None = None,
) -> list[GroupCount]:
    """Accessible-document counts grouped by source or owner, largest first.

    Owner grouping unnests `primary_owners`: a document with several owners
    counts once per owner, and documents with no recorded owner are absent —
    so owner-group counts don't necessarily sum to the ungrouped total.

    Returns at most `POSTGRES_TOOL_MAX_LIMIT + 1` groups, so a caller can tell
    that the list was cut off.
    """

    def group_rows() -> Select:
        if group_by == DocumentGroupBy.SOURCE:
            return select(
                Connector.source.label("group_key"), _document_id_key()
            ).select_from(Document)
        # Implicit-lateral set-returning function: unnest may reference the
        # document row it's joined against.
        owner_tv = (
            func.unnest(Document.primary_owners).table_valued("owner").render_derived()
        )
        return (
            select(owner_tv.c.owner.label("group_key"), _document_id_key())
            .select_from(Document)
            .join(owner_tv, true())
        )

    rows = _distinct_accessible_document_rows(
        db_session,
        group_rows,
        user_email,
        external_group_ids,
        user_id=user_id,
        prior_emails=prior_emails,
        source_type=source_type,
        title_contains=title_contains,
        updated_after=updated_after,
        updated_before=updated_before,
        owned_by=owned_by,
        parent_hierarchy_node_id=parent_hierarchy_node_id,
        scope=scope,
        ensure_connector_join=group_by == DocumentGroupBy.SOURCE,
        needs_source_check=needs_source_check,
    )
    if rows is None:
        return []
    count_col = func.count().label("count")
    stmt = (
        select(rows.c.group_key, count_col)
        .group_by(rows.c.group_key)
        .order_by(count_col.desc(), rows.c.group_key.asc())
        .limit(POSTGRES_TOOL_MAX_LIMIT + 1)
    )

    result = _execute_with_timeout(db_session, stmt).all()
    return [
        GroupCount(
            group=group.value if isinstance(group, DocumentSource) else str(group),
            count=count,
        )
        for group, count in result
    ]


def query_document_ids_to_recheck_for_tool(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    *,
    user_id: UUID | None = None,
    prior_emails: list[str] | None = None,
    source_type: list[DocumentSource] | None = None,
    title_contains: list[str] | None = None,
    updated_after: datetime | None = None,
    updated_before: datetime | None = None,
    owned_by: list[str] | None = None,
    parent_hierarchy_node_id: list[int] | None = None,
    scope: DocumentScope | None = None,
    limit: int,
) -> list[str]:
    """The accessible documents matching the filters that can need the
    personal index re-check: the ones that ``needs_source_check=False``
    leaves out of a count. Reads at most ``limit`` + 1, so that the caller
    can tell that more match."""
    stmt = _apply_document_filters(
        db_session,
        select(Document.id).distinct(),
        user_email,
        external_group_ids,
        user_id=user_id,
        prior_emails=prior_emails,
        source_type=source_type,
        title_contains=title_contains,
        updated_after=updated_after,
        updated_before=updated_before,
        owned_by=owned_by,
        parent_hierarchy_node_id=parent_hierarchy_node_id,
        scope=scope,
        needs_source_check=True,
    )
    stmt = stmt.order_by(Document.id).limit(limit + 1)
    return list(_execute_with_timeout(db_session, stmt).scalars())


# ============================ HierarchyNode ============================


def _hierarchy_node_access_filter(
    db_session: Session,  # noqa: ARG001
    user_email: str | None,  # noqa: ARG001
    external_group_ids: list[str],  # noqa: ARG001
    user_id: UUID | None,  # noqa: ARG001
) -> ColumnElement[bool]:
    """MIT version: no permission filtering, matching `onyx.db.hierarchy`
    semantics (MIT has no permission sync). The EE version applies the
    hierarchy access filter."""
    return true()


def _get_hierarchy_node_access_filter(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    user_id: UUID | None,
) -> ColumnElement[bool]:
    versioned_fn = fetch_versioned_implementation(
        "onyx.db.postgres_tool", "_hierarchy_node_access_filter"
    )
    return versioned_fn(db_session, user_email, external_group_ids, user_id)


def _get_hierarchy_node_count_access_filter(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    user_id: UUID | None,
) -> ColumnElement[bool]:
    versioned_fn = fetch_versioned_implementation(
        "onyx.db.postgres_tool", "_hierarchy_node_count_access_filter"
    )
    return versioned_fn(db_session, user_email, external_group_ids, user_id)


def _hierarchy_node_count_access_filter(
    db_session: Session,  # noqa: ARG001
    user_email: str | None,  # noqa: ARG001
    external_group_ids: list[str],  # noqa: ARG001
    user_id: UUID | None,  # noqa: ARG001
) -> ColumnElement[bool]:
    """MIT version: as ``_hierarchy_node_access_filter``. The EE version
    leaves out the nodes that need the personal index re-check."""
    return true()


def _apply_hierarchy_node_filters(
    stmt: Select,
    access_filter: ColumnElement[bool],
    *,
    source_type: list[DocumentSource] | None,
    name_contains: list[str] | None,
    parent_id: list[int] | None,
    node_type: list[HierarchyNodeType] | None,
    scope: DocumentScope | None,
) -> Select:
    # STUB nodes are internal placeholders and never surfaced (existing
    # precedent in hierarchy search).
    stmt = stmt.where(HierarchyNode.node_type != HierarchyNodeType.STUB, access_filter)

    if source_type is not None:
        stmt = stmt.where(HierarchyNode.source.in_(source_type))
    if name_contains is not None:
        stmt = stmt.where(_ilike_contains(HierarchyNode.display_name, name_contains))
    if parent_id is not None:
        stmt = stmt.where(HierarchyNode.parent_id.in_(parent_id))
    if node_type is not None:
        stmt = stmt.where(HierarchyNode.node_type.in_(node_type))
    if scope is not None:
        stmt = stmt.where(_hierarchy_scope_filter(scope))
    return stmt


def _query_hierarchy_nodes(
    db_session: Session,
    access_filter: ColumnElement[bool],
    *,
    source_type: list[DocumentSource] | None = None,
    name_contains: list[str] | None = None,
    parent_id: list[int] | None = None,
    node_type: list[HierarchyNodeType] | None = None,
    scope: DocumentScope | None = None,
    limit: int = POSTGRES_TOOL_DEFAULT_LIMIT,
    read_ahead: int = 1,
) -> list[HierarchyNode]:
    stmt = select(HierarchyNode)
    stmt = _apply_hierarchy_node_filters(
        stmt,
        access_filter,
        source_type=source_type,
        name_contains=name_contains,
        parent_id=parent_id,
        node_type=node_type,
        scope=scope,
    )
    stmt = stmt.order_by(HierarchyNode.display_name, HierarchyNode.id).limit(
        _clamp_limit(limit) * read_ahead
    )
    return list(_execute_with_timeout(db_session, stmt).scalars().all())


def _count_hierarchy_nodes(
    db_session: Session,
    access_filter: ColumnElement[bool],
    *,
    source_type: list[DocumentSource] | None = None,
    name_contains: list[str] | None = None,
    parent_id: list[int] | None = None,
    node_type: list[HierarchyNodeType] | None = None,
    scope: DocumentScope | None = None,
) -> int:
    stmt = select(func.count()).select_from(HierarchyNode)
    stmt = _apply_hierarchy_node_filters(
        stmt,
        access_filter,
        source_type=source_type,
        name_contains=name_contains,
        parent_id=parent_id,
        node_type=node_type,
        scope=scope,
    )
    return _execute_with_timeout(db_session, stmt).scalar_one()


def query_hierarchy_nodes_for_tool(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    *,
    user_id: UUID | None = None,
    source_type: list[DocumentSource] | None = None,
    name_contains: list[str] | None = None,
    parent_id: list[int] | None = None,
    node_type: list[HierarchyNodeType] | None = None,
    scope: DocumentScope | None = None,
    limit: int = POSTGRES_TOOL_DEFAULT_LIMIT,
    read_ahead: int = 1,
) -> list[HierarchyNode]:
    """Accessible hierarchy nodes matching the filters, by display name, capped.
    ``read_ahead`` reads that many times the capped limit, for a caller that
    hides some rows after the read."""
    access_filter = _get_hierarchy_node_access_filter(
        db_session, user_email, external_group_ids, user_id
    )
    return _query_hierarchy_nodes(
        db_session,
        access_filter,
        source_type=source_type,
        name_contains=name_contains,
        parent_id=parent_id,
        node_type=node_type,
        scope=scope,
        limit=limit,
        read_ahead=read_ahead,
    )


def count_hierarchy_nodes_for_tool(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    *,
    user_id: UUID | None = None,
    source_type: list[DocumentSource] | None = None,
    name_contains: list[str] | None = None,
    parent_id: list[int] | None = None,
    node_type: list[HierarchyNodeType] | None = None,
    scope: DocumentScope | None = None,
) -> int:
    """Exact count of accessible hierarchy nodes matching the filters. A
    node whose grant needs the personal index re-check is not counted:
    ``query_hierarchy_nodes_to_recheck_for_tool`` reads those."""
    access_filter = _get_hierarchy_node_count_access_filter(
        db_session, user_email, external_group_ids, user_id
    )
    return _count_hierarchy_nodes(
        db_session,
        access_filter,
        source_type=source_type,
        name_contains=name_contains,
        parent_id=parent_id,
        node_type=node_type,
        scope=scope,
    )


def query_hierarchy_nodes_to_recheck_for_tool(
    db_session: Session,
    user_email: str | None,
    external_group_ids: list[str],
    *,
    user_id: UUID | None = None,
    source_type: list[DocumentSource] | None = None,
    name_contains: list[str] | None = None,
    parent_id: list[int] | None = None,
    node_type: list[HierarchyNodeType] | None = None,
    scope: DocumentScope | None = None,
    limit: int,
) -> list[HierarchyNode]:
    """The accessible nodes matching the filters that
    ``count_hierarchy_nodes_for_tool`` does not count: each needs the personal
    index re-check. Reads at most ``limit`` + 1, so that the caller can tell
    that more match."""
    access_filter = and_(
        _get_hierarchy_node_access_filter(
            db_session, user_email, external_group_ids, user_id
        ),
        # A NULL from the ACL match means no grant: the node is not counted.
        func.coalesce(
            _get_hierarchy_node_count_access_filter(
                db_session, user_email, external_group_ids, user_id
            ),
            false(),
        ).is_(False),
    )
    stmt = _apply_hierarchy_node_filters(
        select(HierarchyNode),
        access_filter,
        source_type=source_type,
        name_contains=name_contains,
        parent_id=parent_id,
        node_type=node_type,
        scope=scope,
    )
    stmt = stmt.order_by(HierarchyNode.display_name, HierarchyNode.id).limit(limit + 1)
    return list(_execute_with_timeout(db_session, stmt).scalars().all())
