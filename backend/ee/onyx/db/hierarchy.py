"""EE hierarchy access control for source and connector permissions."""

from collections.abc import Collection
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import String, and_, any_, cast, or_, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from onyx.configs.constants import DocumentSource
from onyx.db.connector_credential_pair import (
    build_restricted_acl_guard,
    build_user_acl_cc_pair_filter,
    build_user_cc_pair_access_filter,
    granting_cc_pair_clause,
    has_guarded_cc_pairs,
)
from onyx.db.enums import (
    CCPairRole,
    ConnectorCredentialPairStatus,
    HierarchyNodeType,
)
from onyx.db.hierarchy import HIERARCHY_NODE_SEARCH_LIMIT, escape_like_pattern
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
)


def _build_connector_access_filter(
    user_id: UUID, *pair_clauses: ColumnElement[bool]
) -> ColumnElement[bool]:
    """Grant the connector-level access applied to indexed documents.
    ``pair_clauses`` narrow the pairs that count."""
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
            *pair_clauses,
        )
    )
    return stmt.exists()


def _build_node_acl_filter(
    db_session: Session,
    user_email: str,
    external_group_ids: list[str],
    user_id: UUID | None,
) -> ColumnElement[bool]:
    """Grant access through the node's own ACL columns."""
    acl_filters: list[ColumnElement[bool]] = [HierarchyNode.is_public.is_(True)]
    if user_email:
        acl_filters.append(any_(HierarchyNode.external_user_emails) == user_email)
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
            acl_match, build_restricted_acl_guard(user_id, _node_claim_exists)
        )
    return acl_match


def build_hierarchy_access_filter(
    db_session: Session,
    user_email: str,
    external_group_ids: list[str],
    user_id: UUID | None = None,
) -> ColumnElement[bool]:
    """Grant access through the node ACL or an associated connector."""
    access_filters: list[ColumnElement[bool]] = [
        HierarchyNode.node_type == HierarchyNodeType.SOURCE,
        _build_node_acl_filter(db_session, user_email, external_group_ids, user_id),
    ]
    if user_id:
        access_filters.append(_build_connector_access_filter(user_id))
    return or_(*access_filters)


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


class UserPairNodeClaim(BaseModel):
    """A claim of the user's own user pair on a node that nothing else grants
    to the user."""

    model_config = ConfigDict(frozen=True)

    hierarchy_node_id: int
    raw_node_id: str
    cc_pair_id: int
    connector_id: int
    credential_id: int
    integration_id: int | None
    hidden_from_chat: bool


def get_user_pair_node_claims(
    db_session: Session, node_ids: Collection[int], user_id: UUID
) -> list[UserPairNodeClaim]:
    """The claims of the user's own user pairs (not DELETING) on the nodes,
    ordered by node and pair."""
    if not node_ids:
        return []
    stmt = (
        select(
            HierarchyNode.id,
            HierarchyNode.raw_node_id,
            ConnectorCredentialPair.id,
            ConnectorCredentialPair.connector_id,
            ConnectorCredentialPair.credential_id,
            Connector.integration_id,
            ConnectorCredentialPair.hidden_from_chat,
        )
        .select_from(HierarchyNode)
        .join(
            HierarchyNodeByConnectorCredentialPair,
            HierarchyNodeByConnectorCredentialPair.hierarchy_node_id
            == HierarchyNode.id,
        )
        .join(
            ConnectorCredentialPair,
            and_(
                ConnectorCredentialPair.connector_id
                == HierarchyNodeByConnectorCredentialPair.connector_id,
                ConnectorCredentialPair.credential_id
                == HierarchyNodeByConnectorCredentialPair.credential_id,
            ),
        )
        .join(Credential, Credential.id == ConnectorCredentialPair.credential_id)
        .join(Connector, Connector.id == ConnectorCredentialPair.connector_id)
        .where(
            HierarchyNode.id.in_(list(node_ids)),
            ConnectorCredentialPair.role == CCPairRole.USER,
            ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING,
            Credential.user_id == user_id,
        )
        .order_by(HierarchyNode.id, ConnectorCredentialPair.id)
    )
    return [
        UserPairNodeClaim(
            hierarchy_node_id=node_id,
            raw_node_id=raw_node_id,
            cc_pair_id=cc_pair_id,
            connector_id=connector_id,
            credential_id=credential_id,
            integration_id=integration_id,
            hidden_from_chat=hidden_from_chat,
        )
        for (
            node_id,
            raw_node_id,
            cc_pair_id,
            connector_id,
            credential_id,
            integration_id,
            hidden_from_chat,
        ) in db_session.execute(stmt).tuples()
    ]


def build_outright_node_grant_filter(
    db_session: Session,
    user_email: str,
    external_group_ids: list[str],
    user_id: UUID | None,
) -> ColumnElement[bool]:
    """The nodes that a grant other than a user pair gives the user, with no
    source check: the SOURCE root, a node ACL match, or a claim of a STANDARD
    pair the user can open. ``build_hierarchy_access_filter`` minus the
    grants that the personal index re-check decides."""
    grants: list[ColumnElement[bool]] = [
        HierarchyNode.node_type == HierarchyNodeType.SOURCE,
        # A node ACL is synced. On a node that no gating pair claims it
        # grants as on main. On a gated node it grants outright, as for a
        # document (_is_synced_grant), only through a claiming pair that may
        # grant now, is in the user's ACL set and whose connector has no
        # search-time check. Through checked connectors only, the node is a
        # SYNC_CHECK target.
        and_(
            _build_node_acl_filter(db_session, user_email, external_group_ids, user_id),
            or_(
                ~_node_claim_exists(_acl_gating_pair_clause()),
                _node_claim_exists(
                    granting_cc_pair_clause(),
                    build_user_acl_cc_pair_filter(user_id),
                    Connector.search_time_check.is_(False),
                ),
            ),
        ),
    ]
    if user_id is not None:
        # A user pair is PERSONAL with the user's credential, so the open-set
        # filter matches it. Only STANDARD pairs grant outright.
        grants.append(
            _build_connector_access_filter(
                user_id, ConnectorCredentialPair.role == CCPairRole.STANDARD
            )
        )
    return or_(*grants)


def _acl_gating_pair_clause() -> ColumnElement[bool]:
    """Pairs whose claim stops a node ACL match from granting by itself: a
    pair of a connector with a search-time check (the source decides), and a
    content pair (it grants no one). In any status: a DELETING pair grants
    nothing, but its claim stays until the cleanup removes it."""
    return or_(
        Connector.search_time_check.is_(True),
        ConnectorCredentialPair.role == CCPairRole.CONTENT,
    )


def _node_claim_exists(*clauses: ColumnElement[bool]) -> ColumnElement[bool]:
    """A pair that matches ``clauses`` (on the pair, its connector or its
    credential) claims the node."""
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
        .join(Connector, Connector.id == ConnectorCredentialPair.connector_id)
        .join(Credential, Credential.id == ConnectorCredentialPair.credential_id)
        .where(node_cc_pair.hierarchy_node_id == HierarchyNode.id, *clauses)
        .correlate(HierarchyNode)
        .exists()
    )


def get_fail_closed_node_ids(
    db_session: Session, node_ids: Collection[int], user_id: UUID
) -> set[int]:
    """The nodes in ``node_ids`` that the personal index re-check decides for
    the user: the user's own user pair claims the node, or a pair that gates
    the node ACL does (``_acl_gating_pair_clause``). Such a node is shown
    only with an outright grant or a GRANTED answer of the source. Every
    other node keeps the access that ``build_hierarchy_access_filter`` gave
    it. The claiming pair can have any status."""
    if not node_ids:
        return set()
    return set(
        db_session.scalars(
            select(HierarchyNode.id).where(
                HierarchyNode.id.in_(list(node_ids)),
                _node_claim_exists(
                    or_(
                        and_(
                            ConnectorCredentialPair.role == CCPairRole.USER,
                            Credential.user_id == user_id,
                        ),
                        _acl_gating_pair_clause(),
                    )
                ),
            )
        )
    )


class SyncNodeClaim(BaseModel):
    """A claim on a node by a pair whose connector checks synced grants at
    search time."""

    model_config = ConfigDict(frozen=True)

    hierarchy_node_id: int
    raw_node_id: str
    connector_id: int
    integration_id: int | None


def get_sync_check_node_claims(
    db_session: Session,
    node_ids: Collection[int],
    user_id: UUID | None,
    user_email: str,
    external_group_ids: list[str],
) -> list[SyncNodeClaim]:
    """For each node whose ACL names the user: the claims of pairs that may
    grant now, are in the user's ACL set and whose connector has
    ``search_time_check``. Ordered by node and connector."""
    if not node_ids:
        return []
    stmt = (
        select(
            HierarchyNode.id,
            HierarchyNode.raw_node_id,
            Connector.id,
            Connector.integration_id,
        )
        .distinct()
        .select_from(HierarchyNode)
        .join(
            HierarchyNodeByConnectorCredentialPair,
            HierarchyNodeByConnectorCredentialPair.hierarchy_node_id
            == HierarchyNode.id,
        )
        .join(
            ConnectorCredentialPair,
            and_(
                ConnectorCredentialPair.connector_id
                == HierarchyNodeByConnectorCredentialPair.connector_id,
                ConnectorCredentialPair.credential_id
                == HierarchyNodeByConnectorCredentialPair.credential_id,
            ),
        )
        .join(Connector, Connector.id == ConnectorCredentialPair.connector_id)
        .where(
            HierarchyNode.id.in_(list(node_ids)),
            _build_node_acl_filter(db_session, user_email, external_group_ids, user_id),
            granting_cc_pair_clause(),
            build_user_acl_cc_pair_filter(user_id),
            Connector.search_time_check.is_(True),
        )
        .order_by(HierarchyNode.id, Connector.id)
    )
    return [
        SyncNodeClaim(
            hierarchy_node_id=node_id,
            raw_node_id=raw_node_id,
            connector_id=connector_id,
            integration_id=integration_id,
        )
        for node_id, raw_node_id, connector_id, integration_id in db_session.execute(
            stmt
        ).tuples()
    ]


def get_outright_granted_node_ids(
    db_session: Session,
    node_ids: Collection[int],
    user_id: UUID,
    user_email: str,
    external_group_ids: list[str],
) -> set[int]:
    """The nodes in ``node_ids`` that ``build_outright_node_grant_filter``
    grants."""
    if not node_ids:
        return set()
    return set(
        db_session.scalars(
            select(HierarchyNode.id).where(
                HierarchyNode.id.in_(list(node_ids)),
                build_outright_node_grant_filter(
                    db_session, user_email, external_group_ids, user_id
                ),
            )
        )
    )


def get_pair_ids_claiming_node(
    db_session: Session, hierarchy_node_id: int, cc_pair_ids: Collection[int]
) -> set[int]:
    """The pairs in ``cc_pair_ids`` that claim the node."""
    if not cc_pair_ids:
        return set()
    return set(
        db_session.scalars(
            select(ConnectorCredentialPair.id)
            .join(
                HierarchyNodeByConnectorCredentialPair,
                and_(
                    HierarchyNodeByConnectorCredentialPair.connector_id
                    == ConnectorCredentialPair.connector_id,
                    HierarchyNodeByConnectorCredentialPair.credential_id
                    == ConnectorCredentialPair.credential_id,
                ),
            )
            .where(
                ConnectorCredentialPair.id.in_(list(cc_pair_ids)),
                HierarchyNodeByConnectorCredentialPair.hierarchy_node_id
                == hierarchy_node_id,
            )
        )
    )
