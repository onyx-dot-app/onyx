"""EE hierarchy access control for source and connector permissions."""

from uuid import UUID

from sqlalchemy import String, and_, any_, cast, or_, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from ee.onyx.db.user_linked_email import fetch_linked_emails
from onyx.configs.constants import DocumentSource
from onyx.db.connector_credential_pair import (
    build_restricted_acl_guard,
    build_user_cc_pair_access_filter,
    has_guarded_cc_pairs,
)
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    HierarchyNodeType,
)
from onyx.db.hierarchy import HIERARCHY_NODE_SEARCH_LIMIT, escape_like_pattern
from onyx.db.models import (
    ConnectorCredentialPair,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
)


def _build_connector_access_filter(user_id: UUID) -> ColumnElement[bool]:
    """Grant the connector-level access applied to indexed documents."""
    node_cc_pair = HierarchyNodeByConnectorCredentialPair
    cc_pair = ConnectorCredentialPair

    stmt = (
        select(1)
        .select_from(node_cc_pair)
        .join(
            cc_pair,
            and_(
                cc_pair.connector_id == node_cc_pair.connector_id,
                cc_pair.credential_id == node_cc_pair.credential_id,
            ),
        )
        .where(
            node_cc_pair.hierarchy_node_id == HierarchyNode.id,
            cc_pair.status != ConnectorCredentialPairStatus.DELETING,
            build_user_cc_pair_access_filter(user_id),
        )
    )
    return stmt.exists()


def build_hierarchy_access_filter(
    db_session: Session,
    user_email: str,
    external_group_ids: list[str],
    user_id: UUID | None = None,
) -> ColumnElement[bool]:
    """Grant access through the node ACL or an associated connector."""
    acl_filters: list[ColumnElement[bool]] = [HierarchyNode.is_public.is_(True)]
    if user_email:
        acl_filters.append(any_(HierarchyNode.external_user_emails) == user_email)
    linked_emails = fetch_linked_emails(db_session, user_id) if user_id else []
    if linked_emails:
        acl_filters.append(
            HierarchyNode.external_user_emails.overlap(
                cast(postgresql.array(linked_emails), postgresql.ARRAY(String))
            )
        )
    if external_group_ids:
        acl_filters.append(
            HierarchyNode.external_user_group_ids.overlap(
                cast(postgresql.array(external_group_ids), postgresql.ARRAY(String))
            )
        )
    acl_match = or_(*acl_filters)
    # The guard's per-row EXISTS checks can only matter once a guarded pair exists.
    if has_guarded_cc_pairs(db_session):
        acl_match = and_(
            acl_match, build_restricted_acl_guard(user_id, _node_has_cc_pair)
        )
    access_filters: list[ColumnElement[bool]] = [
        HierarchyNode.node_type == HierarchyNodeType.SOURCE,
        acl_match,
    ]
    if user_id:
        access_filters.append(_build_connector_access_filter(user_id))
    return or_(*access_filters)


def _node_has_cc_pair(clause: ColumnElement[bool]) -> ColumnElement[bool]:
    node_cc_pair = HierarchyNodeByConnectorCredentialPair
    return (
        select(1)
        .select_from(node_cc_pair)
        .join(
            ConnectorCredentialPair,
            and_(
                ConnectorCredentialPair.connector_id == node_cc_pair.connector_id,
                ConnectorCredentialPair.credential_id == node_cc_pair.credential_id,
            ),
        )
        .where(node_cc_pair.hierarchy_node_id == HierarchyNode.id, clause)
        .correlate(HierarchyNode)
        .exists()
    )


def _get_accessible_hierarchy_nodes_for_source(
    db_session: Session,
    source: DocumentSource,
    user_email: str,
    external_group_ids: list[str],
    user_id: UUID | None = None,
) -> list[HierarchyNode]:
    """EE version: hierarchy nodes the user can access, always including the SOURCE root."""
    stmt = select(HierarchyNode).where(
        HierarchyNode.source == source,
        HierarchyNode.node_type != HierarchyNodeType.STUB,
    )
    stmt = stmt.where(
        build_hierarchy_access_filter(
            db_session, user_email, external_group_ids, user_id
        )
    )
    stmt = stmt.order_by(HierarchyNode.display_name)
    return list(db_session.execute(stmt).scalars().all())


def _search_accessible_hierarchy_nodes(
    db_session: Session,
    query: str,
    sources: list[DocumentSource] | None,
    user_email: str,
    external_group_ids: list[str],
    limit: int = HIERARCHY_NODE_SEARCH_LIMIT,
    user_id: UUID | None = None,
) -> list[HierarchyNode]:
    """EE version: ACL-filtered case-insensitive display_name search."""
    pattern = f"%{escape_like_pattern(query)}%"
    stmt = (
        select(HierarchyNode)
        .where(
            HierarchyNode.node_type.notin_(
                [HierarchyNodeType.STUB, HierarchyNodeType.SOURCE]
            ),
            HierarchyNode.display_name.ilike(pattern, escape="\\"),
            build_hierarchy_access_filter(
                db_session, user_email, external_group_ids, user_id
            ),
        )
        .order_by(HierarchyNode.display_name)
        .limit(limit)
    )
    if sources:
        stmt = stmt.where(HierarchyNode.source.in_(sources))
    return list(db_session.execute(stmt).scalars().all())


def _filter_accessible_hierarchy_node_ids(
    db_session: Session,
    node_ids: list[int],
    user_email: str,
    external_group_ids: list[str],
    user_id: UUID | None = None,
) -> set[int]:
    """EE version: keep only the node ids the user can access."""
    stmt = select(HierarchyNode.id).where(HierarchyNode.id.in_(node_ids))
    stmt = stmt.where(
        build_hierarchy_access_filter(
            db_session, user_email, external_group_ids, user_id
        )
    )
    return set(db_session.execute(stmt).scalars().all())
