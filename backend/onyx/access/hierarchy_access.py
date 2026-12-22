from sqlalchemy.orm import Session

from onyx.context.search.models import RecheckNotice
from onyx.db.models import HierarchyNode, User
from onyx.utils.variable_functionality import (
    fetch_ee_implementation_or_noop,
    fetch_versioned_implementation,
)


def _get_user_external_group_ids(
    db_session: Session,  # noqa: ARG001
    user: User,  # noqa: ARG001
) -> list[str]:
    return []


def get_user_external_group_ids(db_session: Session, user: User) -> list[str]:
    versioned_get_user_external_group_ids = fetch_versioned_implementation(
        "onyx.access.hierarchy_access", "_get_user_external_group_ids"
    )
    return versioned_get_user_external_group_ids(db_session, user)


def recheck_hierarchy_nodes_for_user(
    db_session: Session, user: User, nodes: list[HierarchyNode]
) -> tuple[list[HierarchyNode], list[RecheckNotice]]:
    """The personal index node re-check (EE) for every reader of hierarchy
    nodes: hides the nodes whose grant needs the source's answer and that the
    source does not confirm. Keeps the input order. CE has no personal
    index."""
    result = fetch_ee_implementation_or_noop(
        "onyx.personal_index.recheck.hierarchy", "recheck_hierarchy_nodes"
    )(db_session, user, nodes)
    if result is None:
        return nodes, []
    return result
