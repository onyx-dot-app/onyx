from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from onyx.access.hierarchy_access import (
    get_user_external_group_ids,
    recheck_hierarchy_nodes_for_user,
)
from onyx.auth.permissions import require_permission
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import RecheckNotice
from onyx.db.document import get_accessible_documents_for_hierarchy_node_paginated
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import HierarchyNodeType, Permission
from onyx.db.hierarchy import (
    get_accessible_hierarchy_node,
    get_accessible_hierarchy_nodes_for_source,
    get_hierarchy_node_by_id,
    search_accessible_hierarchy_nodes,
)
from onyx.db.models import HierarchyNode, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.hierarchy.constants import (
    DOCUMENT_PAGE_SIZE,
    HIERARCHY_NODE_DOCUMENTS_PATH,
    HIERARCHY_NODE_PATH,
    HIERARCHY_NODE_SEARCH_LIMIT,
    HIERARCHY_NODE_SEARCH_READ_AHEAD,
    HIERARCHY_NODES_LIST_PATH,
    HIERARCHY_NODES_PREFIX,
    HIERARCHY_NODES_SEARCH_PATH,
)
from onyx.server.features.hierarchy.models import (
    DocumentPageCursor,
    DocumentSortDirection,
    DocumentSortField,
    DocumentSummary,
    HierarchyNodeDocumentsRequest,
    HierarchyNodeDocumentsResponse,
    HierarchyNodeSearchResponse,
    HierarchyNodeSearchSummary,
    HierarchyNodesResponse,
    HierarchyNodeSummary,
)
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop

_PERSONAL_INDEX_HIERARCHY_MODULE = "onyx.personal_index.recheck.hierarchy"
# Raw pages one node-documents request reads when the personal index hides
# every document of a page.
_MAX_RAW_PAGES_PER_REQUEST = 5

router = APIRouter(prefix=HIERARCHY_NODES_PREFIX)


def _get_user_access_info(user: User, db_session: Session) -> tuple[str, list[str]]:
    return user.email, get_user_external_group_ids(db_session, user)


def _hidden_node_document_ids(
    db_session: Session,
    user: User,
    node_id: int,
    document_ids: list[str],
    notices: list[RecheckNotice],
) -> set[str]:
    hidden = fetch_ee_implementation_or_noop(
        _PERSONAL_INDEX_HIERARCHY_MODULE, "hidden_node_document_ids"
    )(db_session, user, node_id, document_ids, notices)
    return hidden or set()


@router.get(HIERARCHY_NODES_LIST_PATH)
def list_accessible_hierarchy_nodes(
    source: DocumentSource,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> HierarchyNodesResponse:
    user_email, external_group_ids = _get_user_access_info(user, db_session)
    nodes = get_accessible_hierarchy_nodes_for_source(
        db_session=db_session,
        source=source,
        user_email=user_email,
        external_group_ids=external_group_ids,
        user_id=user.id,
    )
    nodes, notices = recheck_hierarchy_nodes_for_user(db_session, user, nodes)
    return HierarchyNodesResponse(
        nodes=_reparent_under_root(nodes), recheck_notices=notices
    )


def _reparent_under_root(nodes: list[HierarchyNode]) -> list[HierarchyNodeSummary]:
    """Put each node whose parent the list leaves out under the source root.

    A user can read a folder but not the site or folder above it, as in a
    "shared with me" item. The list never names that parent, so the browser
    would not reach the folder by walking down from the root.
    """
    listed_ids = {node.id for node in nodes}
    root_id = next(
        (node.id for node in nodes if node.node_type == HierarchyNodeType.SOURCE),
        None,
    )
    summaries: list[HierarchyNodeSummary] = []
    for node in nodes:
        parent_hidden = node.parent_id is not None and node.parent_id not in listed_ids
        summaries.append(
            HierarchyNodeSummary(
                id=node.id,
                title=node.display_name,
                link=node.link,
                parent_id=root_id if parent_hidden else node.parent_id,
                parent_hidden=parent_hidden,
            )
        )
    return summaries


@router.post(HIERARCHY_NODE_DOCUMENTS_PATH)
def list_accessible_hierarchy_node_documents(
    documents_request: HierarchyNodeDocumentsRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> HierarchyNodeDocumentsResponse:
    user_email, external_group_ids = _get_user_access_info(user, db_session)
    cursor = documents_request.cursor
    sort_field = documents_request.sort_field
    sort_direction = documents_request.sort_direction

    sort_by_name = sort_field == DocumentSortField.NAME
    sort_ascending = sort_direction == DocumentSortDirection.ASC

    parent = get_hierarchy_node_by_id(
        db_session, documents_request.parent_hierarchy_node_id
    )
    notices: list[RecheckNotice] = []
    if parent is not None:
        kept, notices = recheck_hierarchy_nodes_for_user(db_session, user, [parent])
        if not kept:
            # The source did not confirm the folder: list none of its
            # documents.
            return HierarchyNodeDocumentsResponse(
                documents=[],
                next_cursor=None,
                sort_field=sort_field,
                sort_direction=sort_direction,
                folder_position=documents_request.folder_position,
                recheck_notices=notices,
            )

    visible: list[DocumentSummary] = []
    has_more = False
    raw_cursor = cursor
    for _ in range(_MAX_RAW_PAGES_PER_REQUEST):
        documents = get_accessible_documents_for_hierarchy_node_paginated(
            db_session=db_session,
            parent_hierarchy_node_id=documents_request.parent_hierarchy_node_id,
            user_email=user_email,
            external_group_ids=external_group_ids,
            user_id=user.id,
            limit=DOCUMENT_PAGE_SIZE + 1,
            sort_by_name=sort_by_name,
            sort_ascending=sort_ascending,
            cursor_last_modified=raw_cursor.last_modified if raw_cursor else None,
            cursor_last_synced=raw_cursor.last_synced if raw_cursor else None,
            cursor_name=raw_cursor.name if raw_cursor else None,
            cursor_document_id=raw_cursor.document_id if raw_cursor else None,
        )
        page = [
            DocumentSummary(
                id=document.id,
                title=document.semantic_id,
                link=document.link,
                parent_id=document.parent_hierarchy_node_id,
                last_modified=document.last_modified,
                last_synced=document.last_synced,
            )
            for document in documents[:DOCUMENT_PAGE_SIZE]
        ]
        has_more = len(documents) > DOCUMENT_PAGE_SIZE and bool(page)
        hidden_document_ids = _hidden_node_document_ids(
            db_session,
            user,
            documents_request.parent_hierarchy_node_id,
            [summary.id for summary in page],
            notices,
        )
        page_visible = [
            summary for summary in page if summary.id not in hidden_document_ids
        ]
        room = DOCUMENT_PAGE_SIZE - len(visible)
        if len(page_visible) > room:
            visible.extend(page_visible[:room])
            has_more = True
            break
        visible.extend(page_visible)
        if len(visible) == DOCUMENT_PAGE_SIZE or not has_more:
            break
        # Hidden documents left the page short. The next read starts after
        # the raw page on the server; this cursor never reaches the client.
        # A short page gives the browser no scroll to load more.
        raw_cursor = _cursor_after(page[-1], sort_field)
        if raw_cursor is None:
            has_more = False
            break

    # The cursor comes from the last visible document only: a hidden
    # document's title or dates must not reach the client. Hidden documents
    # after it are read and hidden again on the next page.
    next_cursor = (
        _cursor_after(visible[-1], sort_field) if has_more and visible else None
    )
    return HierarchyNodeDocumentsResponse(
        documents=visible,
        next_cursor=next_cursor,
        sort_field=sort_field,
        sort_direction=sort_direction,
        folder_position=documents_request.folder_position,
        recheck_notices=notices,
        more_results_hidden=has_more and not visible,
    )


def _cursor_after(
    document: DocumentSummary, sort_field: DocumentSortField
) -> DocumentPageCursor | None:
    # For name sorting, we always have a title; for last_updated, we need last_modified
    if sort_field != DocumentSortField.NAME and document.last_modified is None:
        return None
    return DocumentPageCursor.from_document(document, sort_field)


@router.get(HIERARCHY_NODES_SEARCH_PATH)
def search_hierarchy_nodes(
    query: str = Query(min_length=1),
    source: list[DocumentSource] | None = Query(default=None),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> HierarchyNodeSearchResponse:
    user_email, external_group_ids = _get_user_access_info(user, db_session)
    nodes = search_accessible_hierarchy_nodes(
        db_session=db_session,
        query=query,
        sources=source,
        user_email=user_email,
        external_group_ids=external_group_ids,
        # The re-check can hide candidates, and the search has no cursor:
        # read ahead so that hidden ones do not use up the result.
        limit=HIERARCHY_NODE_SEARCH_LIMIT * HIERARCHY_NODE_SEARCH_READ_AHEAD,
        user_id=user.id,
    )
    nodes, notices = recheck_hierarchy_nodes_for_user(db_session, user, nodes)
    nodes = nodes[:HIERARCHY_NODE_SEARCH_LIMIT]
    return HierarchyNodeSearchResponse(
        nodes=[
            HierarchyNodeSearchSummary(
                id=node.id,
                title=node.display_name,
                link=node.link,
                parent_id=node.parent_id,
                source=node.source,
            )
            for node in nodes
        ],
        recheck_notices=notices,
    )


# Registered after the fixed paths so that "/search" does not match it.
@router.get(HIERARCHY_NODE_PATH)
def get_hierarchy_node(
    node_id: int,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> HierarchyNodeSearchSummary:
    user_email, external_group_ids = _get_user_access_info(user, db_session)
    node = get_accessible_hierarchy_node(
        db_session, node_id, user_email, external_group_ids, user_id=user.id
    )
    if node is not None:
        kept, _notices = recheck_hierarchy_nodes_for_user(db_session, user, [node])
        node = kept[0] if kept else None
    # An inaccessible node looks the same as a missing one, and so does a node
    # of the user's personal index that the source did not confirm.
    if node is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Hierarchy node not found")
    return HierarchyNodeSearchSummary(
        id=node.id,
        title=node.display_name,
        link=node.link,
        parent_id=node.parent_id,
        source=node.source,
    )
