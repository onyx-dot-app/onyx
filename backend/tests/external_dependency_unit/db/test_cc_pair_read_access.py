"""The READ access level on cc-pairs: who sees a pair, and that the query
returns one row for each pair without DISTINCT."""

import pytest
from sqlalchemy.orm import Session

from onyx.auth.users import get_anonymous_user
from onyx.db.connector_credential_pair import (
    CCPairAccessLevel,
    select_cc_pair_ids_for_user,
)
from onyx.db.enums import AccessType, ConnectorManageRole
from onyx.db.models import (
    ConnectorCredentialPair,
    User,
    UserGroup,
    UserGroup__ConnectorCredentialPair,
)
from tests.external_dependency_unit.conftest import create_test_user
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_user_group,
)
from tests.external_dependency_unit.indexing_helpers import make_cc_pair


def _pair(
    db_session: Session, access_type: AccessType, groups: list[UserGroup]
) -> ConnectorCredentialPair:
    cc_pair = make_cc_pair(db_session)
    cc_pair.access_type = access_type
    db_session.add_all(
        UserGroup__ConnectorCredentialPair(
            user_group_id=group.id,
            cc_pair_id=cc_pair.id,
            role=ConnectorManageRole.OPERATOR,
        )
        for group in groups
    )
    db_session.commit()
    return cc_pair


def _rows(db_session: Session, cc_pair: ConnectorCredentialPair, user: User) -> int:
    stmt = select_cc_pair_ids_for_user(user, CCPairAccessLevel.READ)
    return list(db_session.scalars(stmt)).count(cc_pair.id)


@pytest.mark.parametrize(
    "access_type,member,outsider,anonymous",
    [
        (AccessType.PRIVATE, True, False, False),
        (AccessType.PUBLIC, True, True, True),
        (AccessType.SYNC, True, True, False),
        (AccessType.SYNC_RESTRICTED, True, False, False),
    ],
)
def test_read_rules(
    db_session: Session,
    access_type: AccessType,
    member: bool,
    outsider: bool,
    anonymous: bool,
) -> None:
    member_user = create_test_user(db_session, "pair-read-member")
    outsider_user = create_test_user(db_session, "pair-read-outsider")
    group = create_test_user_group(db_session, members=[member_user])
    cc_pair = _pair(db_session, access_type, [group])

    assert _rows(db_session, cc_pair, member_user) == member
    assert _rows(db_session, cc_pair, outsider_user) == outsider
    assert _rows(db_session, cc_pair, get_anonymous_user()) == anonymous


def test_pair_of_many_groups_gives_one_row_without_distinct(
    db_session: Session, executed_sql: list[str]
) -> None:
    """A join to the groups gives one row for each member of each group. With no
    DISTINCT, such a join would return the pair more than once."""
    users = [create_test_user(db_session, f"pair-read-{i}") for i in range(3)]
    groups = [create_test_user_group(db_session, members=users) for _ in range(3)]
    cc_pair = _pair(db_session, AccessType.PRIVATE, groups)
    for user in users:
        db_session.refresh(user)
    executed_sql.clear()

    assert _rows(db_session, cc_pair, users[0]) == 1
    [sql] = executed_sql
    assert "DISTINCT" not in sql
    assert "JOIN user__user_group" not in sql
