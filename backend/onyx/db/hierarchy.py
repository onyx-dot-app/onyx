"""CRUD operations for HierarchyNode."""

from collections import defaultdict
from collections.abc import Collection
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import (
    ColumnElement,
    Integer,
    and_,
    case,
    delete,
    exists,
    func,
    literal,
    or_,
    select,
    true,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from onyx.access.utils import build_ext_group_names_for_storage
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import HierarchyNode as PydanticHierarchyNode
from onyx.db.backfill_models import NewParentBackfill
from onyx.db.enums import HierarchyNodeType, IndexingStatus
from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
    IndexAttempt,
)
from onyx.db.new_parent_backfill import request_new_parent_backfill__no_commit
from onyx.utils.batching import batch_generator
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_versioned_implementation

logger = setup_logger()

_ANCESTOR_SEED_BATCH_SIZE = 1000
_PARENT_UPDATE_BATCH_SIZE = 1000

SOURCES_WITH_HIERARCHY_NODE_DOCUMENTS: set[DocumentSource] = {
    DocumentSource.NOTION,
    DocumentSource.CONFLUENCE,
}


def hierarchy_node_own_document_id() -> ColumnElement[str | None]:
    """The document that a hierarchy node is, such as a Confluence page, or
    NULL. The indexing links a node to its document only when both are in one
    batch. A page that gains its node later (its first child) keeps
    `document_id` NULL, so the raw id, which equals the document id for these
    sources, finds the document too."""
    return func.coalesce(
        HierarchyNode.document_id,
        case(
            (
                HierarchyNode.source.in_(SOURCES_WITH_HIERARCHY_NODE_DOCUMENTS),
                HierarchyNode.raw_node_id,
            ),
        ),
    )


def _get_source_display_name(source: DocumentSource) -> str:
    """Get a human-readable display name for a source type."""
    return source.value.replace("_", " ").title()


def get_hierarchy_node_by_raw_id(
    db_session: Session,
    raw_node_id: str,
    source: DocumentSource,
) -> HierarchyNode | None:
    """Get a hierarchy node by its raw ID and source."""
    stmt = select(HierarchyNode).where(
        HierarchyNode.raw_node_id == raw_node_id,
        HierarchyNode.source == source,
    )
    return db_session.execute(stmt).scalar_one_or_none()


def get_source_hierarchy_node(
    db_session: Session,
    source: DocumentSource,
) -> HierarchyNode | None:
    """Get the SOURCE-type root node for a given source."""
    stmt = select(HierarchyNode).where(
        HierarchyNode.source == source,
        HierarchyNode.node_type == HierarchyNodeType.SOURCE,
    )
    return db_session.execute(stmt).scalar_one_or_none()


def ensure_source_node_exists(
    db_session: Session,
    source: DocumentSource,
    commit: bool = True,
) -> HierarchyNode:
    """
    Ensure that a SOURCE-type root node exists for the given source.

    This function is idempotent - it will return the existing SOURCE node if one
    exists, or create a new one if not.

    The SOURCE node is the root of the hierarchy tree for a given source type
    (e.g., "Google Drive", "Confluence"). All other hierarchy nodes for that
    source should ultimately have this node as an ancestor.

    For the SOURCE node:
    - raw_node_id is set to the source name (e.g., "google_drive")
    - parent_id is None (it's the root)
    - display_name is a human-readable version (e.g., "Google Drive")

    Args:
        db_session: SQLAlchemy session
        source: The document source type
        commit: Whether to commit the transaction

    Returns:
        The existing or newly created SOURCE-type HierarchyNode
    """
    # Try to get existing SOURCE node first
    existing_node = get_source_hierarchy_node(db_session, source)
    if existing_node:
        if not existing_node.is_public:
            existing_node.is_public = True
            if commit:
                db_session.commit()
            else:
                db_session.flush()
        return existing_node

    display_name = _get_source_display_name(source)

    source_node = HierarchyNode(
        raw_node_id=source.value,
        display_name=display_name,
        link=None,
        source=source,
        node_type=HierarchyNodeType.SOURCE,
        document_id=None,
        parent_id=None,
        is_public=True,
    )

    db_session.add(source_node)

    # Flush to get the ID and detect any race conditions
    try:
        db_session.flush()
    except Exception:
        # Race condition - another worker created it. Roll back and fetch.
        db_session.rollback()
        existing_node = get_source_hierarchy_node(db_session, source)
        if existing_node:
            return existing_node
        raise

    if commit:
        db_session.commit()

    logger.info(
        "Created SOURCE hierarchy node for %s: id=%s, display_name=%s",
        source.value,
        source_node.id,
        display_name,
    )

    return source_node


def _create_stub_hierarchy_node(
    db_session: Session,
    raw_node_id: str,
    source: DocumentSource,
    source_node_id: int,
) -> HierarchyNode:
    """Create a STUB placeholder for a parent that hasn't been indexed yet.

    Flushed immediately so subsequent lookups in the same session find it,
    preventing duplicate stubs when multiple children share the same missing parent.
    The stub is promoted to the real node type when the parent page is processed.
    """
    stub = HierarchyNode(
        raw_node_id=raw_node_id,
        display_name="__stub__",
        link=None,
        source=source,
        node_type=HierarchyNodeType.STUB,
        parent_id=source_node_id,
        is_public=False,
    )
    db_session.add(stub)
    try:
        with db_session.begin_nested():
            db_session.flush()
        return stub
    except IntegrityError:
        # A concurrent worker inserted this stub first; return theirs.
        existing = get_hierarchy_node_by_raw_id(db_session, raw_node_id, source)
        if existing is not None:
            return existing
        raise


def upsert_parents(
    db_session: Session,
    node: PydanticHierarchyNode,
    source_node_id: int,
    source: DocumentSource,
    node_by_id: dict[str, PydanticHierarchyNode],
    done_ids: set[str],
    is_connector_public: bool = False,
    claim_only: bool = False,
) -> list[HierarchyNode]:
    """
    Upsert the in-batch ancestors of ``node`` in oldest-to-newest order.

    Walks ``raw_parent_id`` links iteratively (not recursively) so deeply nested
    hierarchies — Notion page chains can exceed Python's recursion limit — and
    cyclic parent references do not raise ``RecursionError``.
    """
    # Walk ancestors, newest-first, collecting any that still need upserting.
    # ``visiting`` seeded with ``node`` so a self-parent (A -> A) is treated as
    # a cycle, not appended to ``pending``.
    pending: list[PydanticHierarchyNode] = []
    visiting: set[str] = {node.raw_node_id}
    current = node
    while True:
        parent_raw_id = current.raw_parent_id
        if (
            current.node_type == HierarchyNodeType.SOURCE
            or parent_raw_id is None
            or parent_raw_id not in node_by_id
            or parent_raw_id in done_ids
        ):
            break
        if parent_raw_id in visiting:
            logger.warning(
                "Cycle detected in hierarchy parent chain for source=%s "
                "at raw_node_id=%s (raw_parent_id=%s); falling back to SOURCE "
                "for the cyclic ancestors.",
                source,
                current.raw_node_id,
                parent_raw_id,
            )
            break
        parent_node = node_by_id[parent_raw_id]
        pending.append(parent_node)
        visiting.add(parent_raw_id)
        current = parent_node

    # Drain oldest-first so each parent is persisted before its children.
    created: list[HierarchyNode] = []
    for parent_node in reversed(pending):
        created.extend(
            upsert_hierarchy_node(
                db_session,
                parent_node,
                source_node_id,
                source,
                commit=False,
                is_connector_public=is_connector_public,
                claim_only=claim_only,
            )
        )
        done_ids.add(parent_node.raw_node_id)
    return created


def upsert_hierarchy_node(
    db_session: Session,
    node: PydanticHierarchyNode,
    source_node_id: int,
    source: DocumentSource,
    commit: bool = True,
    is_connector_public: bool = False,
    claim_only: bool = False,
) -> list[HierarchyNode]:
    """
    Upsert a hierarchy node from a Pydantic model.

    With ``claim_only`` (a personal index USER pair), an existing node that
    is not a STUB stays as it is: the user's listing sees only part of the
    tree, so its parent, name and link must not change the node for others.

    If a node with the same raw_node_id and source exists, updates it.
    Otherwise, creates a new node.

    Returns a list containing the upserted node, plus a STUB node if one was
    created for a missing parent. The STUB is promoted when the real parent is
    later processed.

    Args:
        db_session: SQLAlchemy session
        node: The Pydantic hierarchy node to upsert
        source: Document source type
        commit: Whether to commit the transaction
        is_connector_public: If True, the connector is public (organization-wide access)
            and all hierarchy nodes should be marked as public regardless of their
            external_access settings. This ensures nodes from public connectors are
            accessible to all users.
        source_node_id: DB id of the SOURCE root node for this source, used to
            detect and replace the fallback with a STUB for missing cross-batch parents.
    """
    ret: list[HierarchyNode] = []
    if claim_only:
        stored = get_hierarchy_node_by_raw_id(db_session, node.raw_node_id, source)
        if stored is not None and stored.node_type != HierarchyNodeType.STUB:
            return [stored]
    if node.node_type == HierarchyNodeType.SOURCE:
        parent_id: int | None = None
    elif node.raw_parent_id is None:
        parent_id = source_node_id
    else:
        parent_node = get_hierarchy_node_by_raw_id(
            db_session, node.raw_parent_id, source
        )
        if parent_node is not None:
            parent_id = parent_node.id
        else:
            stub = _create_stub_hierarchy_node(
                db_session, node.raw_parent_id, source, source_node_id
            )
            parent_id = stub.id
            ret.append(stub)

    # For public connectors, all nodes are public
    # Otherwise, extract permission fields from external_access if present
    if is_connector_public:
        is_public = True
        external_user_emails: list[str] | None = None
        external_user_group_ids: list[str] | None = None
    elif node.external_access:
        is_public = node.external_access.is_public
        external_user_emails = (
            list(node.external_access.external_user_emails)
            if node.external_access.external_user_emails
            else None
        )
        external_user_group_ids = (
            list(
                build_ext_group_names_for_storage(
                    node.external_access.external_user_group_ids, source
                )
            )
            if node.external_access.external_user_group_ids
            else None
        )
    else:
        is_public = False
        external_user_emails = None
        external_user_group_ids = None

    existing_node = get_hierarchy_node_by_raw_id(db_session, node.raw_node_id, source)

    if existing_node:
        existing_node.display_name = node.display_name
        existing_node.link = node.link
        existing_node.node_type = node.node_type
        existing_node.parent_id = parent_id
        if is_connector_public or node.external_access is not None:
            existing_node.is_public = is_public
            existing_node.external_user_emails = external_user_emails
            existing_node.external_user_group_ids = external_user_group_ids
        hierarchy_node = existing_node
    else:
        hierarchy_node = HierarchyNode(
            raw_node_id=node.raw_node_id,
            display_name=node.display_name,
            link=node.link,
            source=source,
            node_type=node.node_type,
            parent_id=parent_id,
            is_public=is_public,
            external_user_emails=external_user_emails,
            external_user_group_ids=external_user_group_ids,
        )
        db_session.add(hierarchy_node)
    ret.append(hierarchy_node)

    if commit:
        db_session.commit()
    else:
        db_session.flush()

    return ret


def upsert_hierarchy_nodes_batch(
    db_session: Session,
    nodes: list[PydanticHierarchyNode],
    source: DocumentSource,
    commit: bool = True,
    is_connector_public: bool = False,
    claim_only: bool = False,
) -> list[HierarchyNode]:
    """
    Batch upsert hierarchy nodes.

    Handles parent dependencies automatically: in-batch ancestors are upserted
    before their children, and cross-batch missing parents get a STUB placeholder
    that is promoted when the real parent is later processed.

    Returns all upserted nodes including any STUB nodes created for missing parents,
    so callers can cache and register them all uniformly.

    Args:
        db_session: SQLAlchemy session
        nodes: List of Pydantic hierarchy nodes to upsert
        source: Document source type
        commit: Whether to commit the transaction
        is_connector_public: If True, the connector is public (organization-wide access)
            and all hierarchy nodes should be marked as public regardless of their
            external_access settings.
    """
    source_node = ensure_source_node_exists(db_session, source)
    source_node_id = source_node.id

    node_by_id = {}
    for node in nodes:
        if node.node_type != HierarchyNodeType.SOURCE:
            node_by_id[node.raw_node_id] = node
    done_ids: set[str] = set()

    all_nodes: list[HierarchyNode] = []
    for node in nodes:
        if node.raw_node_id in done_ids:
            continue
        all_nodes.extend(
            upsert_parents(
                db_session,
                node,
                source_node_id,
                source,
                node_by_id,
                done_ids,
                is_connector_public=is_connector_public,
                claim_only=claim_only,
            )
        )
        all_nodes.extend(
            upsert_hierarchy_node(
                db_session,
                node,
                source_node_id,
                source,
                commit=False,
                is_connector_public=is_connector_public,
                claim_only=claim_only,
            )
        )
        done_ids.add(node.raw_node_id)

    if commit:
        db_session.commit()

    return all_nodes


def link_hierarchy_nodes_to_documents(
    db_session: Session,
    document_ids: list[str],
    source: DocumentSource,
    commit: bool = True,
) -> int:
    """
    Link hierarchy nodes to their corresponding documents.

    For connectors like Notion and Confluence where pages can be both hierarchy nodes
    AND documents, we need to set the document_id field on hierarchy nodes after the
    documents are created. This is because hierarchy nodes are processed before documents,
    and the FK constraint on document_id requires the document to exist first.

    Args:
        db_session: SQLAlchemy session
        document_ids: List of document IDs that were just created/updated
        source: The document source (e.g., NOTION, CONFLUENCE)
        commit: Whether to commit the transaction

    Returns:
        Number of hierarchy nodes that were linked to documents
    """
    # Skip for sources where hierarchy nodes cannot also be documents
    if source not in SOURCES_WITH_HIERARCHY_NODE_DOCUMENTS:
        return 0

    if not document_ids:
        return 0

    # Find hierarchy nodes where raw_node_id matches a document_id
    # These are pages that are both hierarchy nodes and documents
    stmt = select(HierarchyNode).where(
        HierarchyNode.source == source,
        HierarchyNode.raw_node_id.in_(document_ids),
        HierarchyNode.document_id.is_(None),
    )
    nodes_to_update = list(db_session.execute(stmt).scalars().all())

    for node in nodes_to_update:
        node.document_id = node.raw_node_id

    if commit:
        db_session.commit()

    if nodes_to_update:
        logger.debug(
            "Linked %s hierarchy nodes to documents for source %s",
            len(nodes_to_update),
            source.value,
        )

    return len(nodes_to_update)


def get_hierarchy_node_by_id(
    db_session: Session,
    node_id: int,
) -> HierarchyNode | None:
    """Get a hierarchy node by its database ID."""
    return db_session.get(HierarchyNode, node_id)


def get_all_hierarchy_nodes_for_source(
    db_session: Session,
    source: DocumentSource,
) -> list[HierarchyNode]:
    """
    Get ALL hierarchy nodes for a given source.

    This is used to populate the Redis cache. Returns all nodes including
    the SOURCE-type root node.

    Args:
        db_session: SQLAlchemy session
        source: The document source to get nodes for

    Returns:
        List of all HierarchyNode objects for the source
    """
    stmt = select(HierarchyNode).where(HierarchyNode.source == source)
    return list(db_session.execute(stmt).scalars().all())


# MIT hierarchy queries intentionally omit permission filters.
# Supported Community connectors are public; private/group and permission-sync
# connector access are Enterprise features handled by the EE implementation.
def _get_accessible_hierarchy_nodes_for_source(
    db_session: Session,
    source: DocumentSource,
    user_email: str,  # noqa: ARG001
    external_group_ids: list[str],  # noqa: ARG001
    user_id: UUID | None = None,  # noqa: ARG001
) -> list[HierarchyNode]:
    """MIT version: return all non-stub nodes for the source."""
    stmt = select(HierarchyNode).where(
        HierarchyNode.source == source,
        HierarchyNode.node_type != HierarchyNodeType.STUB,
    )
    stmt = stmt.order_by(HierarchyNode.display_name)
    return list(db_session.execute(stmt).scalars().all())


def get_accessible_hierarchy_nodes_for_source(
    db_session: Session,
    source: DocumentSource,
    user_email: str,
    external_group_ids: list[str],
    user_id: UUID | None = None,
) -> list[HierarchyNode]:
    """Get source nodes allowed by the edition-specific access policy.

    EE combines node ACLs with associated connector permissions; MIT returns all.
    """
    versioned_fn = fetch_versioned_implementation(
        "onyx.db.hierarchy", "_get_accessible_hierarchy_nodes_for_source"
    )
    return versioned_fn(
        db_session, source, user_email, external_group_ids, user_id=user_id
    )


HIERARCHY_NODE_SEARCH_LIMIT = 30


def escape_like_pattern(s: str) -> str:
    """Escape LIKE metacharacters so user input is treated as a literal substring."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_accessible_hierarchy_nodes(
    db_session: Session,
    query: str,
    sources: list[DocumentSource] | None,
    user_email: str,  # noqa: ARG001
    external_group_ids: list[str],  # noqa: ARG001
    limit: int = HIERARCHY_NODE_SEARCH_LIMIT,
    user_id: UUID | None = None,  # noqa: ARG001
) -> list[HierarchyNode]:
    """MIT version: case-insensitive display_name search without ACL filtering."""
    pattern = f"%{escape_like_pattern(query)}%"
    stmt = (
        select(HierarchyNode)
        .where(
            HierarchyNode.node_type.notin_(
                [HierarchyNodeType.STUB, HierarchyNodeType.SOURCE]
            ),
            HierarchyNode.display_name.ilike(pattern, escape="\\"),
        )
        .order_by(HierarchyNode.display_name)
        .limit(limit)
    )
    if sources:
        stmt = stmt.where(HierarchyNode.source.in_(sources))
    return list(db_session.execute(stmt).scalars().all())


def search_accessible_hierarchy_nodes(
    db_session: Session,
    query: str,
    sources: list[DocumentSource] | None,
    user_email: str,
    external_group_ids: list[str],
    limit: int = HIERARCHY_NODE_SEARCH_LIMIT,
    user_id: UUID | None = None,
) -> list[HierarchyNode]:
    """Search hierarchy nodes by display_name substring, ACL-gated.

    MIT version returns all matching nodes; EE version applies permission filtering.
    STUB and SOURCE nodes are always excluded.
    """
    versioned_fn = fetch_versioned_implementation(
        "onyx.db.hierarchy", "_search_accessible_hierarchy_nodes"
    )
    return versioned_fn(
        db_session,
        query,
        sources,
        user_email,
        external_group_ids,
        limit,
        user_id=user_id,
    )


def _filter_accessible_hierarchy_node_ids(
    db_session: Session,  # noqa: ARG001
    node_ids: list[int],
    user_email: str,  # noqa: ARG001
    external_group_ids: list[str],  # noqa: ARG001
    user_id: UUID | None = None,  # noqa: ARG001
) -> set[int]:
    """MIT version: hierarchy nodes carry no permission filtering — all
    requested ids pass. The EE version applies the access filter."""
    return set(node_ids)


def filter_accessible_hierarchy_node_ids(
    db_session: Session,
    node_ids: list[int],
    user_email: str,
    external_group_ids: list[str],
    user_id: UUID | None = None,
) -> set[int]:
    """Return the subset of ``node_ids`` the user can access (EE filters,
    MIT passes everything through)."""
    if not node_ids:
        return set()
    versioned_fn = fetch_versioned_implementation(
        "onyx.db.hierarchy", "_filter_accessible_hierarchy_node_ids"
    )
    return versioned_fn(
        db_session, node_ids, user_email, external_group_ids, user_id=user_id
    )


def get_accessible_hierarchy_node(
    db_session: Session,
    node_id: int,
    user_email: str,
    external_group_ids: list[str],
    user_id: UUID | None = None,
) -> HierarchyNode | None:
    """The node, or None when it does not exist or the user cannot access it."""
    if not filter_accessible_hierarchy_node_ids(
        db_session, [node_id], user_email, external_group_ids, user_id=user_id
    ):
        return None
    return get_hierarchy_node_by_id(db_session, node_id)


def get_document_parent_hierarchy_node_ids(
    db_session: Session,
    document_ids: list[str],
) -> dict[str, int | None]:
    """
    Get the parent_hierarchy_node_id for multiple documents in a single query.

    Args:
        db_session: SQLAlchemy session
        document_ids: List of document IDs to look up

    Returns:
        Dict mapping document_id -> parent_hierarchy_node_id (or None if not set)
    """

    if not document_ids:
        return {}

    stmt = select(Document.id, Document.parent_hierarchy_node_id).where(
        Document.id.in_(document_ids)
    )
    results = db_session.execute(stmt).all()

    return {doc_id: parent_id for doc_id, parent_id in results}  # noqa: C416  # unpacking types the SQLAlchemy Row


def update_document_parent_hierarchy_nodes(
    db_session: Session,
    doc_parent_map: dict[str, int | None],
    commit: bool = True,
) -> int:
    """Bulk-update Document.parent_hierarchy_node_id for multiple documents.

    Only updates rows whose current value differs from the desired value to
    avoid unnecessary writes.

    Args:
        db_session: SQLAlchemy session
        doc_parent_map: Mapping of document_id → desired parent_hierarchy_node_id
        commit: Whether to commit the transaction

    Returns:
        Number of documents actually updated
    """
    if not doc_parent_map:
        return 0

    updated = 0
    # A prune passes every document of the connector; one IN over 1M ids
    # costs the worker far more memory than batches do.
    for doc_ids in batch_generator(doc_parent_map, _PARENT_UPDATE_BATCH_SIZE):
        existing = get_document_parent_hierarchy_node_ids(db_session, doc_ids)

        by_parent: dict[int | None, list[str]] = defaultdict(list)
        for doc_id in doc_ids:
            desired_parent_id = doc_parent_map[doc_id]
            if doc_id not in existing or existing[doc_id] == desired_parent_id:
                continue
            by_parent[desired_parent_id].append(doc_id)

        for desired_parent_id, ids in by_parent.items():
            db_session.query(Document).filter(Document.id.in_(ids)).update(
                {Document.parent_hierarchy_node_id: desired_parent_id},
                synchronize_session=False,
            )
            updated += len(ids)

    if commit:
        db_session.commit()
    elif updated:
        db_session.flush()

    return updated


def update_hierarchy_node_permissions(
    db_session: Session,
    raw_node_id: str,
    source: DocumentSource,
    is_public: bool,
    external_user_emails: list[str] | None,
    external_user_group_ids: list[str] | None,
    commit: bool = True,
) -> bool:
    """
    Update permissions for an existing hierarchy node.

    This is used during permission sync to update folder permissions
    without needing the full Pydantic HierarchyNode model.

    Args:
        db_session: SQLAlchemy session
        raw_node_id: Raw node ID from the source system
        source: Document source type
        is_public: Whether the node is public
        external_user_emails: List of user emails with access
        external_user_group_ids: List of group IDs with access
        commit: Whether to commit the transaction

    Returns:
        True if the node was found and updated, False if not found
    """
    existing_node = get_hierarchy_node_by_raw_id(db_session, raw_node_id, source)

    if not existing_node:
        logger.warning(
            "Hierarchy node not found for permission update: raw_node_id=%s, source=%s",
            raw_node_id,
            source,
        )
        return False

    existing_node.is_public = is_public
    existing_node.external_user_emails = external_user_emails
    existing_node.external_user_group_ids = (
        list(build_ext_group_names_for_storage(external_user_group_ids, source))
        if external_user_group_ids
        else None
    )

    if commit:
        db_session.commit()
    else:
        db_session.flush()

    return True


def upsert_hierarchy_node_cc_pair_entries(
    db_session: Session,
    hierarchy_node_ids: list[int],
    connector_id: int,
    credential_id: int,
    commit: bool = True,
) -> set[int]:
    """Insert rows into HierarchyNodeByConnectorCredentialPair, ignoring conflicts.

    This records that the given cc_pair "owns" these hierarchy nodes. Used by
    indexing, pruning, and hierarchy-fetching paths. Returns the ids of the
    nodes that the cc_pair did not own before.
    """
    if not hierarchy_node_ids:
        return set()

    _M = HierarchyNodeByConnectorCredentialPair
    stmt = pg_insert(_M).values(
        [
            {
                _M.hierarchy_node_id: node_id,
                _M.connector_id: connector_id,
                _M.credential_id: credential_id,
            }
            for node_id in hierarchy_node_ids
        ]
    )
    stmt = stmt.on_conflict_do_nothing().returning(_M.hierarchy_node_id)
    new_node_ids = set(db_session.scalars(stmt).all())

    if commit:
        db_session.commit()
    else:
        db_session.flush()
    return new_node_ids


def _parents_to_backfill(
    nodes: list[PydanticHierarchyNode],
    upserted: list[HierarchyNode],
    new_node_ids: set[int],
    backfill: NewParentBackfill,
) -> list[str]:
    """The raw ids of the yielded parents that are new on the pair and can
    hold documents from before ``backfill.covered_from``. A stub parent that
    the upsert made for a missing ancestor is not a yielded node."""
    yielded = {node.raw_node_id: node for node in nodes}
    parent_raw_ids: list[str] = []
    for db_node in upserted:
        node = yielded.get(db_node.raw_node_id)
        if (
            node is None
            or db_node.id not in new_node_ids
            or db_node.node_type != backfill.node_type
        ):
            continue
        if (
            backfill.covered_from is not None
            and node.created_at is not None
            and node.created_at >= backfill.covered_from
        ):
            continue
        parent_raw_ids.append(db_node.raw_node_id)
    return parent_raw_ids


def persist_hierarchy_nodes_for_cc_pair(
    db_session: Session,
    nodes: list[PydanticHierarchyNode],
    source: DocumentSource,
    connector_id: int,
    credential_id: int,
    *,
    new_parent_backfill: NewParentBackfill | None,
    claim_only: bool,
    is_connector_public: bool = False,
    commit: bool = True,
) -> list[HierarchyNode]:
    """Upsert nodes and their cc_pair ownership links in one transaction.

    ``claim_only`` is for a personal index USER pair: see
    ``upsert_hierarchy_node``.

    Orphan cleanup deletes nodes with no join-table row. The node insert and
    ownership insert must commit together so a concurrent cleanup cannot
    remove a node before its link exists.

    With ``new_parent_backfill``, the same transaction queues a backfill of
    the parents that are new on the pair, so a run that fails later cannot
    lose the request. The first link of a parent is the only sign that it is
    new, so each caller states its choice: None only when its run and the
    update runs after it read the parent from the indexing start.
    """
    if not nodes:
        return []

    upserted = upsert_hierarchy_nodes_batch(
        db_session=db_session,
        nodes=nodes,
        source=source,
        commit=False,
        is_connector_public=is_connector_public,
        claim_only=claim_only,
    )
    new_node_ids = upsert_hierarchy_node_cc_pair_entries(
        db_session=db_session,
        hierarchy_node_ids=[n.id for n in upserted],
        connector_id=connector_id,
        credential_id=credential_id,
        commit=False,
    )
    if new_parent_backfill is not None and new_node_ids:
        parent_raw_ids = _parents_to_backfill(
            nodes, upserted, new_node_ids, new_parent_backfill
        )
        if parent_raw_ids and request_new_parent_backfill__no_commit(
            db_session, connector_id, credential_id, parent_raw_ids
        ):
            logger.info(
                "Queued a backfill of parents that are new on the pair: "
                "connector=%s credential=%s parents=%s",
                connector_id,
                credential_id,
                len(parent_raw_ids),
            )
    if commit:
        db_session.commit()
    return upserted


def persist_stub_hierarchy_nodes_for_cc_pair(
    db_session: Session,
    raw_node_ids: list[str],
    source: DocumentSource,
    source_node_id: int,
    connector_id: int,
    credential_id: int,
) -> list[HierarchyNode]:
    """The nodes for these raw ids, with a STUB for each one that is not
    stored yet. A document whose parent arrives later points at the STUB, and
    the STUB becomes the real node when the parent is upserted. One insert
    for the missing STUBs, one read, and one insert for the cc_pair links,
    committed together. A node that a concurrent cleanup removes before the
    read gets a second insert and read."""
    raw_ids = sorted(set(raw_node_ids))
    if not raw_ids:
        return []
    nodes_by_raw_id: dict[str, HierarchyNode] = {}
    missing = raw_ids
    # The insert does not lock a node that is already stored. A concurrent
    # STUB cleanup can delete that node before the read below, so the read
    # does not find it. Insert and read the missing ids again until each one
    # maps, or the document would fall back to the source root.
    while missing:
        # Sorted, so concurrent workers insert in the same order. A node that
        # another worker inserted first is kept as it is.
        db_session.execute(
            pg_insert(HierarchyNode)
            .values(
                [
                    {
                        "raw_node_id": raw_id,
                        "display_name": "__stub__",
                        "link": None,
                        "source": source,
                        "node_type": HierarchyNodeType.STUB,
                        "parent_id": source_node_id,
                        "is_public": False,
                    }
                    for raw_id in missing
                ]
            )
            .on_conflict_do_nothing(index_elements=["raw_node_id", "source"])
        )
        # The key-share lock makes a concurrent STUB cleanup wait for this
        # commit, so it cannot delete a node between this read and the link
        # insert.
        for node in db_session.execute(
            select(HierarchyNode)
            .where(
                HierarchyNode.source == source,
                HierarchyNode.raw_node_id.in_(missing),
            )
            .order_by(HierarchyNode.id)
            .with_for_update(read=True, key_share=True)
        ).scalars():
            nodes_by_raw_id[node.raw_node_id] = node
        missing = [raw_id for raw_id in missing if raw_id not in nodes_by_raw_id]
        if missing:
            logger.info(
                "A STUB cleanup removed %s hierarchy nodes during their read; "
                "inserting them again",
                len(missing),
            )
    nodes = sorted(nodes_by_raw_id.values(), key=lambda node: node.id)
    upsert_hierarchy_node_cc_pair_entries(
        db_session=db_session,
        hierarchy_node_ids=[node.id for node in nodes],
        connector_id=connector_id,
        credential_id=credential_id,
        commit=False,
    )
    db_session.commit()
    return nodes


def link_cached_stub_nodes_for_cc_pair(
    db_session: Session,
    node_ids: list[int],
    connector_id: int,
    credential_id: int,
) -> set[int]:
    """Links the cc_pair to each STUB among ``node_ids``, which came from the
    hierarchy cache. Without the link, another pair's STUB cleanup would
    remove a STUB that this pair's documents use. The key-share lock makes a
    concurrent cleanup wait for this commit, or this read wait for its
    delete. Returns the ids that no longer exist."""
    if not node_ids:
        return set()
    rows = db_session.execute(
        select(HierarchyNode.id, HierarchyNode.node_type)
        .where(HierarchyNode.id.in_(node_ids))
        .order_by(HierarchyNode.id)
        .with_for_update(read=True, key_share=True)
    ).all()
    upsert_hierarchy_node_cc_pair_entries(
        db_session=db_session,
        hierarchy_node_ids=[
            node_id
            for node_id, node_type in rows
            if node_type == HierarchyNodeType.STUB
        ],
        connector_id=connector_id,
        credential_id=credential_id,
        commit=False,
    )
    db_session.commit()
    return set(node_ids) - {node_id for node_id, _ in rows}


_STUB_CLEANUP_BATCH_SIZE = 1000


def remove_unfilled_stub_hierarchy_nodes_for_cc_pair(
    db_session: Session,
    source: DocumentSource,
    connector_id: int,
    credential_id: int,
) -> list[str]:
    """Removes the cc_pair's STUB nodes that no parent filled. Call it when an
    index attempt finishes with success: the parents that did not arrive in
    this attempt are not in the source, or the connector cannot see them.

    The documents and nodes under each STUB move to the source root, so they
    stay in the tree. A STUB that another cc_pair also links to stays: that
    pair's attempt can still fill it. This pair's link to it is removed, so
    the STUB goes when the last pair that waits for it succeeds. Each batch
    locks its STUBs and then checks them again in a new statement, so a STUB
    that a concurrent attempt fills or links keeps its children. Commits in
    batches. Returns the raw ids of the removed STUBs, for the hierarchy
    cache.

    Attempts of one cc_pair for different search settings can run at the
    same time, and they share the pair's STUBs and links. While another
    attempt of the pair is not finished, the cleanup stops: that attempt can
    still give a document a STUB parent and fill it. The next attempt that
    completes its listing removes the STUBs that stay."""
    source_node = get_source_hierarchy_node(db_session, source)
    if source_node is None:
        return []
    other_attempt_runs = exists().where(
        IndexAttempt.connector_credential_pair_id == ConnectorCredentialPair.id,
        ConnectorCredentialPair.connector_id == connector_id,
        ConnectorCredentialPair.credential_id == credential_id,
        IndexAttempt.status.in_(
            [IndexingStatus.NOT_STARTED, IndexingStatus.IN_PROGRESS]
        ),
    )
    link = HierarchyNodeByConnectorCredentialPair
    other_link = aliased(HierarchyNodeByConnectorCredentialPair)
    only_this_pair = ~exists().where(
        other_link.hierarchy_node_id == HierarchyNode.id,
        or_(
            other_link.connector_id != connector_id,
            other_link.credential_id != credential_id,
        ),
    )
    candidate_ids = (
        db_session.execute(
            select(HierarchyNode.id)
            .join(link, link.hierarchy_node_id == HierarchyNode.id)
            .where(
                link.connector_id == connector_id,
                link.credential_id == credential_id,
                HierarchyNode.source == source,
                HierarchyNode.node_type == HierarchyNodeType.STUB,
            )
            .order_by(HierarchyNode.id)
        )
        .scalars()
        .all()
    )
    removed: list[str] = []
    for batch in batch_generator(candidate_ids, _STUB_CLEANUP_BATCH_SIZE):
        # Lock first. The check below is a new statement, so it sees every
        # link that committed before the locks were granted. A check in the
        # locking statement would use the snapshot from before the wait.
        locked_ids = list(
            db_session.execute(
                select(HierarchyNode.id)
                .where(HierarchyNode.id.in_(batch))
                .order_by(HierarchyNode.id)
                .with_for_update(of=HierarchyNode)
            ).scalars()
        )
        # Checked after the locks: an attempt that starts later must wait for
        # this commit to link one of these STUBs. It then finds the STUB gone
        # and makes a new one.
        if db_session.execute(select(other_attempt_runs)).scalar():
            logger.info(
                "Another index attempt of cc_pair %s/%s is not finished; "
                "keeping its unfilled STUB hierarchy nodes",
                connector_id,
                credential_id,
            )
            db_session.commit()
            break
        still_stub_ids = list(
            db_session.execute(
                select(HierarchyNode.id).where(
                    HierarchyNode.id.in_(locked_ids),
                    HierarchyNode.node_type == HierarchyNodeType.STUB,
                )
            ).scalars()
        )
        stub_ids = list(
            db_session.execute(
                select(HierarchyNode.id).where(
                    HierarchyNode.id.in_(still_stub_ids), only_this_pair
                )
            ).scalars()
        )
        # Another pair still waits for these. This pair's attempt succeeded
        # without the parent, so it waits no more: drop its link. The STUB
        # and what is under it go when the last pair lets go.
        shared_ids = sorted(set(still_stub_ids) - set(stub_ids))
        if shared_ids:
            db_session.execute(
                delete(link).where(
                    link.hierarchy_node_id.in_(shared_ids),
                    link.connector_id == connector_id,
                    link.credential_id == credential_id,
                )
            )
        if not stub_ids:
            db_session.commit()
            continue
        db_session.execute(
            update(Document)
            .where(Document.parent_hierarchy_node_id.in_(stub_ids))
            .values(parent_hierarchy_node_id=source_node.id)
        )
        db_session.execute(
            update(HierarchyNode)
            .where(HierarchyNode.parent_id.in_(stub_ids))
            .values(parent_id=source_node.id)
        )
        deleted = db_session.execute(
            delete(HierarchyNode)
            .where(HierarchyNode.id.in_(stub_ids))
            .returning(HierarchyNode.raw_node_id)
        ).scalars()
        removed.extend(deleted)
        db_session.commit()
    return removed


def remove_stale_hierarchy_node_cc_pair_entries(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    live_hierarchy_node_ids: set[int],
    commit: bool = True,
) -> int:
    """Delete join-table rows for this cc_pair that are NOT in the live set.

    If ``live_hierarchy_node_ids`` is empty ALL rows for the cc_pair are deleted
    (i.e. the connector no longer has any hierarchy nodes). Callers that want a
    no-op when there are no live nodes must guard before calling.

    Returns the number of deleted rows.
    """
    stmt = delete(HierarchyNodeByConnectorCredentialPair).where(
        HierarchyNodeByConnectorCredentialPair.connector_id == connector_id,
        HierarchyNodeByConnectorCredentialPair.credential_id == credential_id,
    )
    if live_hierarchy_node_ids:
        stmt = stmt.where(
            HierarchyNodeByConnectorCredentialPair.hierarchy_node_id.notin_(
                live_hierarchy_node_ids
            )
        )

    result: CursorResult = db_session.execute(stmt)  # ty: ignore[invalid-assignment]
    deleted = result.rowcount

    if commit:
        db_session.commit()
    elif deleted:
        db_session.flush()

    return deleted


def _get_ids_with_ancestors(db_session: Session, seed: ColumnElement[bool]) -> set[int]:
    """Ids of the nodes that match ``seed`` and of all their ancestors, in one
    recursive query over the stored parent links."""
    walk = (
        select(HierarchyNode.id, HierarchyNode.parent_id)
        .where(seed)
        .cte("hierarchy_ancestors", recursive=True)
    )
    parent = aliased(HierarchyNode)
    # UNION (not UNION ALL) drops repeated rows, so shared ancestors are
    # walked once and a parent cycle ends the walk.
    walk = walk.union(
        select(parent.id, parent.parent_id).join(walk, parent.id == walk.c.parent_id)
    )
    return set(db_session.execute(select(walk.c.id)).scalars().all())


def source_has_document_hierarchy_nodes(
    db_session: Session, source: DocumentSource
) -> bool:
    """True when a hierarchy node of ``source`` is also a document (e.g. a
    Confluence page). Without one, a document-id seed matches no node."""
    return bool(
        db_session.scalar(
            select(
                select(HierarchyNode.id)
                .where(
                    HierarchyNode.source == source,
                    HierarchyNode.document_id.is_not(None),
                )
                .exists()
            )
        )
    )


def get_hierarchy_node_ids_with_ancestors(
    db_session: Session,
    source: DocumentSource,
    raw_node_ids: set[str],
    node_ids: set[int],
    document_ids: set[str] | None = None,
) -> set[int]:
    """Ids of the given nodes and of all their ancestors up to the root.

    ``raw_node_ids`` resolve within ``source``. ``document_ids`` select the
    nodes that are also those documents (e.g. Confluence pages). A seed with
    no node is skipped. Seeds go in batches, and each batch is one recursive
    query.
    """
    result: set[int] = set()
    for doc_batch in batch_generator(
        sorted(document_ids or set()), _ANCESTOR_SEED_BATCH_SIZE
    ):
        result |= _get_ids_with_ancestors(
            db_session,
            and_(
                HierarchyNode.source == source,
                HierarchyNode.document_id.in_(doc_batch),
            ),
        )
    for raw_batch in batch_generator(sorted(raw_node_ids), _ANCESTOR_SEED_BATCH_SIZE):
        result |= _get_ids_with_ancestors(
            db_session,
            and_(
                HierarchyNode.source == source,
                HierarchyNode.raw_node_id.in_(raw_batch),
            ),
        )
    for id_batch in batch_generator(
        sorted(node_ids - result), _ANCESTOR_SEED_BATCH_SIZE
    ):
        result |= _get_ids_with_ancestors(db_session, HierarchyNode.id.in_(id_batch))
    return result


def delete_orphaned_hierarchy_nodes(
    db_session: Session,
    source: DocumentSource,
    commit: bool = True,
) -> list[str]:
    """Delete hierarchy nodes for a source that have zero cc_pair associations.

    SOURCE-type nodes are excluded (they are synthetic roots).

    Returns the list of raw_node_ids that were deleted (for cache eviction).
    """
    # Find orphaned nodes: no rows in the join table
    orphan_stmt = (
        select(HierarchyNode.id, HierarchyNode.raw_node_id)
        .outerjoin(
            HierarchyNodeByConnectorCredentialPair,
            HierarchyNode.id
            == HierarchyNodeByConnectorCredentialPair.hierarchy_node_id,
        )
        .where(
            HierarchyNode.source == source,
            HierarchyNode.node_type != HierarchyNodeType.SOURCE,
            HierarchyNodeByConnectorCredentialPair.hierarchy_node_id.is_(None),
        )
    )
    orphans = db_session.execute(orphan_stmt).all()
    if not orphans:
        return []

    orphan_ids = [row[0] for row in orphans]
    deleted_raw_ids = [row[1] for row in orphans]

    db_session.execute(delete(HierarchyNode).where(HierarchyNode.id.in_(orphan_ids)))

    if commit:
        db_session.commit()
    else:
        db_session.flush()

    return deleted_raw_ids


def reparent_orphaned_hierarchy_nodes(
    db_session: Session,
    source: DocumentSource,
    commit: bool = True,
) -> list[HierarchyNode]:
    """Re-parent hierarchy nodes whose parent_id is NULL to the SOURCE node.

    After parent nodes are deleted, former children get parent_id=NULL via
    SET NULL. This points them back to the SOURCE root.

    Returns the reparented HierarchyNode objects (with updated parent_id)
    so callers can refresh downstream caches.
    """
    source_node = get_source_hierarchy_node(db_session, source)
    if not source_node:
        return []

    stmt = select(HierarchyNode).where(
        HierarchyNode.source == source,
        HierarchyNode.parent_id.is_(None),
        HierarchyNode.node_type != HierarchyNodeType.SOURCE,
    )
    orphans = list(db_session.execute(stmt).scalars().all())
    if not orphans:
        return []

    for node in orphans:
        node.parent_id = source_node.id

    if commit:
        db_session.commit()
    else:
        db_session.flush()

    return orphans


def cleanup_unowned_hierarchy_nodes(
    db_session: Session,
    source: DocumentSource,
    commit: bool = True,
) -> tuple[list[str], list[HierarchyNode]]:
    """Delete nodes with no remaining cc_pair links; reparent leftover children.

    SOURCE roots are kept. Call after join-table rows for a cc_pair are gone
    (cc_pair delete CASCADE, or prune's stale-entry removal).

    Returns (deleted raw_node_ids, reparented nodes) for cache updates.
    """
    deleted_raw_ids = delete_orphaned_hierarchy_nodes(db_session, source, commit=False)
    reparented_nodes = reparent_orphaned_hierarchy_nodes(
        db_session, source, commit=False
    )
    if commit:
        db_session.commit()
    return deleted_raw_ids, reparented_nodes


def get_node_ids_of_documents(
    db_session: Session, document_ids: Collection[str]
) -> set[int]:
    """The hierarchy nodes that are these documents (a Confluence page), as
    ``hierarchy_node_own_document_id`` matches them."""
    if not document_ids:
        return set()
    ids = sorted(set(document_ids))
    # The same rule as hierarchy_node_own_document_id, written out so that
    # each branch can use its index (a coalesce() IN cannot).
    return set(
        db_session.scalars(
            select(HierarchyNode.id).where(
                or_(
                    HierarchyNode.document_id.in_(ids),
                    and_(
                        HierarchyNode.document_id.is_(None),
                        HierarchyNode.source.in_(SOURCES_WITH_HIERARCHY_NODE_DOCUMENTS),
                        HierarchyNode.raw_node_id.in_(ids),
                    ),
                )
            )
        )
    )


def remove_pair_claims_without_documents__no_commit(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    hierarchy_node_ids: Collection[int],
) -> list[int]:
    """Removes the pair's claim on each node (and its ancestors) under which
    the pair holds no document. A node that is itself a document the pair
    holds (e.g. a Confluence page) keeps its claim. SOURCE roots keep theirs.

    The personal index revoke task calls this for the parents of the documents
    it removed, so a folder leaves the user's tree with its last document.
    Returns the ids of the nodes whose claim was removed."""
    if not hierarchy_node_ids:
        return []
    link = HierarchyNodeByConnectorCredentialPair
    candidate_ids: set[int] = set()
    for batch in batch_generator(
        sorted(set(hierarchy_node_ids)), _ANCESTOR_SEED_BATCH_SIZE
    ):
        candidate_ids |= _get_ids_with_ancestors(
            db_session, HierarchyNode.id.in_(batch)
        )
    claimed_ids = sorted(
        db_session.execute(
            select(link.hierarchy_node_id)
            .join(HierarchyNode, HierarchyNode.id == link.hierarchy_node_id)
            .where(
                link.connector_id == connector_id,
                link.credential_id == credential_id,
                link.hierarchy_node_id.in_(candidate_ids),
                HierarchyNode.node_type != HierarchyNodeType.SOURCE,
            )
        ).scalars()
    )
    pair_doc = DocumentByConnectorCredentialPair
    held_by_pair = and_(
        pair_doc.connector_id == connector_id,
        pair_doc.credential_id == credential_id,
    )
    removed: list[int] = []
    for batch in batch_generator(claimed_ids, _ANCESTOR_SEED_BATCH_SIZE):
        # (claimed node, node in its subtree). UNION drops repeated rows, so a
        # parent cycle ends the walk.
        walk = (
            select(HierarchyNode.id.label("root_id"), HierarchyNode.id.label("node_id"))
            .where(HierarchyNode.id.in_(batch))
            .cte("claim_subtree", recursive=True)
        )
        child = aliased(HierarchyNode)
        walk = walk.union(
            select(walk.c.root_id, child.id).join(
                walk, child.parent_id == walk.c.node_id
            )
        )
        kept_ids = set(
            db_session.execute(
                select(walk.c.root_id)
                .join(Document, Document.parent_hierarchy_node_id == walk.c.node_id)
                .join(pair_doc, and_(pair_doc.id == Document.id, held_by_pair))
                .union(
                    select(walk.c.root_id)
                    .join(HierarchyNode, HierarchyNode.id == walk.c.node_id)
                    .join(
                        pair_doc,
                        and_(
                            pair_doc.id == hierarchy_node_own_document_id(),
                            held_by_pair,
                        ),
                    )
                )
            ).scalars()
        )
        unclaim_ids = [node_id for node_id in batch if node_id not in kept_ids]
        if not unclaim_ids:
            continue
        db_session.execute(
            delete(link).where(
                link.connector_id == connector_id,
                link.credential_id == credential_id,
                link.hierarchy_node_id.in_(unclaim_ids),
            )
        )
        removed.extend(unclaim_ids)
    return removed


def get_hierarchy_nodes_for_cc_pair(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    *,
    parent_id: int | None = None,
    node_types: Collection[HierarchyNodeType] | None = None,
) -> list[HierarchyNode]:
    """The cc-pair's hierarchy nodes, optionally only the children of
    ``parent_id`` or only the given types. SOURCE roots and STUB placeholders
    are never returned."""
    stmt = (
        select(HierarchyNode)
        .join(
            HierarchyNodeByConnectorCredentialPair,
            HierarchyNodeByConnectorCredentialPair.hierarchy_node_id
            == HierarchyNode.id,
        )
        .where(
            HierarchyNodeByConnectorCredentialPair.connector_id == connector_id,
            HierarchyNodeByConnectorCredentialPair.credential_id == credential_id,
            HierarchyNode.node_type.not_in(
                [HierarchyNodeType.SOURCE, HierarchyNodeType.STUB]
            ),
        )
    )
    if parent_id is not None:
        stmt = stmt.where(HierarchyNode.parent_id == parent_id)
    if node_types is not None:
        stmt = stmt.where(HierarchyNode.node_type.in_(node_types))
    return list(db_session.execute(stmt).scalars().all())


class SubtreeDocumentCounts(BaseModel):
    by_root: dict[int, int]
    other: int


def get_subtree_document_counts_for_cc_pair(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    root_node_ids: Collection[int],
    standalone_document_ids: Collection[str] = (),
) -> SubtreeDocumentCounts:
    """The cc-pair's indexed documents in the subtree of each root node, and
    the documents outside of all of them.

    A recursive CTE walks down ``parent_id`` from every root and keeps the root
    on each row. A document is in a root's subtree when its parent node is in
    the subtree, or when it is the root itself (e.g. a Confluence page root).
    No document needs a dedup: a document has one parent, and the root's own
    document has its parent above the root. Lower nodes that are documents
    (pages) count through their parent. The walk does not filter nodes by
    cc-pair: the document filter is enough, and a node shared with another
    cc-pair must not cut the walk.

    ``standalone_document_ids`` are documents that the caller shows as rows of
    their own (e.g. a configured page without a node). They are not "other".
    One statement reads all counts, so they come from one snapshot.
    """
    pair_document = aliased(DocumentByConnectorCredentialPair)
    indexed_for_pair = and_(
        pair_document.connector_id == connector_id,
        pair_document.credential_id == credential_id,
        pair_document.has_been_indexed.is_(True),
    )

    subtree = (
        select(
            HierarchyNode.id.label("root_id"),
            HierarchyNode.id.label("node_id"),
        )
        .where(HierarchyNode.id.in_(root_node_ids))
        .cte("breakdown_subtree", recursive=True)
    )
    child = aliased(HierarchyNode)
    # OFFSET 0 keeps the lateral subquery from being flattened into a join, so
    # each step reads the children by the parent_id index. As a plain join, the
    # planner over-estimates the step size and scans the whole index on each
    # level of a deep tree.
    children = (
        select(child.id)
        .where(child.parent_id == subtree.c.node_id)
        .offset(0)
        .lateral("breakdown_children")
    )
    subtree = subtree.union(
        select(subtree.c.root_id, children.c.id).select_from(
            subtree.join(children, true())
        )
    )

    child_documents = (
        select(subtree.c.root_id)
        .join(Document, Document.parent_hierarchy_node_id == subtree.c.node_id)
        .join(pair_document, and_(pair_document.id == Document.id, indexed_for_pair))
    )
    root_own_document_id = hierarchy_node_own_document_id()
    root_documents = (
        select(HierarchyNode.id.label("root_id"))
        .join(
            pair_document,
            and_(pair_document.id == root_own_document_id, indexed_for_pair),
        )
        .where(HierarchyNode.id.in_(root_node_ids))
    )
    subtree_documents = union_all(child_documents, root_documents).subquery()
    per_root = select(
        subtree_documents.c.root_id, func.count().label("document_count")
    ).group_by(subtree_documents.c.root_id)

    covered_document_ids = select(root_own_document_id).where(
        HierarchyNode.id.in_(root_node_ids),
        root_own_document_id.is_not(None),
    )
    other_conditions = [
        ~exists().where(subtree.c.node_id == Document.parent_hierarchy_node_id),
        Document.id.not_in(covered_document_ids),
    ]
    if standalone_document_ids:
        other_conditions.append(Document.id.not_in(standalone_document_ids))
    other = (
        select(literal(None, Integer).label("root_id"), func.count())
        .select_from(Document)
        .join(pair_document, and_(pair_document.id == Document.id, indexed_for_pair))
        .where(*other_conditions)
    )

    by_root: dict[int, int] = {}
    other_count = 0
    for root_id, document_count in db_session.execute(
        union_all(per_root, other)
    ).tuples():
        if root_id is None:
            other_count = document_count
        else:
            by_root[root_id] = document_count
    return SubtreeDocumentCounts(by_root=by_root, other=other_count)
