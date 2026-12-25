from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from onyx.access.hierarchy_access import get_user_external_group_ids
from onyx.auth.permissions import require_permission
from onyx.configs.constants import DocumentSource
from onyx.db.document import get_accessible_documents_for_hierarchy_node_paginated
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import HierarchyNodeType, Permission
from onyx.db.hierarchy import (
    HierarchyNodeListing,
    get_accessible_hierarchy_node,
    get_accessible_hierarchy_nodes_for_source,
    search_accessible_hierarchy_nodes,
)
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.hierarchy.constants import (
    DOCUMENT_PAGE_SIZE,
    HIERARCHY_NODE_DOCUMENTS_PATH,
    HIERARCHY_NODE_PATH,
    HIERARCHY_NODE_SEARCH_LIMIT,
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

router = APIRouter(prefix=HIERARCHY_NODES_PREFIX)


def _get_user_access_info(user: User, db_session: Session) -> tuple[str, list[str]]:
    return user.email, get_user_external_group_ids(db_session, user)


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
    return HierarchyNodesResponse(nodes=_reparent_under_root(nodes))


def _reparent_under_root(
    nodes: list[HierarchyNodeListing],
) -> list[HierarchyNodeSummary]:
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

    documents = get_accessible_documents_for_hierarchy_node_paginated(
        db_session=db_session,
        parent_hierarchy_node_id=documents_request.parent_hierarchy_node_id,
        user_email=user_email,
        external_group_ids=external_group_ids,
        user_id=user.id,
        limit=DOCUMENT_PAGE_SIZE + 1,
        sort_by_name=sort_by_name,
        sort_ascending=sort_ascending,
        cursor_last_modified=cursor.last_modified if cursor else None,
        cursor_last_synced=cursor.last_synced if cursor else None,
        cursor_name=cursor.name if cursor else None,
        cursor_document_id=cursor.document_id if cursor else None,
    )
    document_summaries = [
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
    next_cursor = None
    if len(documents) > DOCUMENT_PAGE_SIZE and document_summaries:
        last_document = document_summaries[-1]
        # For name sorting, we always have a title; for last_updated, we need last_modified
        can_create_cursor = sort_by_name or last_document.last_modified is not None
        if can_create_cursor:
            next_cursor = DocumentPageCursor.from_document(last_document, sort_field)
    return HierarchyNodeDocumentsResponse(
        documents=document_summaries,
        next_cursor=next_cursor,
        sort_field=sort_field,
        sort_direction=sort_direction,
        folder_position=documents_request.folder_position,
    )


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
        limit=HIERARCHY_NODE_SEARCH_LIMIT,
        user_id=user.id,
    )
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
        ]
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
    # An inaccessible node looks the same as a missing one.
    if node is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Hierarchy node not found")
    return HierarchyNodeSearchSummary(
        id=node.id,
        title=node.display_name,
        link=node.link,
        parent_id=node.parent_id,
        source=node.source,
    )
