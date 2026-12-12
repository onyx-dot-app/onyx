"""Which groups the share and group access pickers offer
(``GET /user-groups/minimal``)."""

from collections.abc import Generator

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.server.user_group.api import list_minimal_user_groups
from onyx.db.enums import Permission
from onyx.db.models import User, User__UserGroup, UserGroup
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.craft.db_helpers import (
    add_user_to_group,
    make_group,
)


@pytest.fixture
def groups(db_session: Session) -> Generator[list[UserGroup], None, None]:
    made = [make_group(db_session), make_group(db_session)]
    db_session.commit()
    try:
        yield made
    finally:
        db_session.rollback()
        ids = [group.id for group in made]
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_group_id.in_(ids))
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id.in_(ids)))
        db_session.commit()


def _offered(user: User, db_session: Session, groups: list[UserGroup]) -> set[int]:
    wanted = {group.id for group in groups}
    return {
        group.id
        for group in list_minimal_user_groups(False, user, db_session)
        if group.id in wanted
    }


@pytest.mark.parametrize(
    "permission",
    [
        None,
        Permission.MANAGE_ACTIONS,
        Permission.MANAGE_PLUGINS,
    ],
)
def test_an_organization_wide_manager_picks_from_every_group(
    db_session: Session,
    make_test_user: MakeTestUser,
    groups: list[UserGroup],
    permission: Permission | None,
) -> None:
    mine, other = groups
    user = make_test_user(f"minimal-groups-{permission}")
    add_user_to_group(db_session, user, mine)
    if permission is not None:
        user.effective_permissions = [permission.value]
    db_session.commit()

    expected = {mine.id} if permission is None else {mine.id, other.id}
    assert _offered(user, db_session, groups) == expected


def test_for_data_access_expands_for_global_group_readers_only_when_requested(
    db_session: Session,
    make_test_user: MakeTestUser,
    groups: list[UserGroup],
) -> None:
    mine, other = groups
    user = make_test_user("global-group-reader-minimal")
    add_user_to_group(db_session, user, mine)
    user.effective_permissions = [Permission.READ_USER_GROUPS.value]
    db_session.commit()

    wanted = {mine.id, other.id}
    # Default minimal endpoint keeps member-only scope for agent/integration pickers.
    assert _offered(user, db_session, groups) == {mine.id}
    # Connector data-access mode returns every group for global READ_USER_GROUPS.
    data_access_offered = {
        group.id
        for group in list_minimal_user_groups(
            False, user, db_session, for_data_access=True
        )
        if group.id in wanted
    }
    assert data_access_offered == {mine.id, other.id}


def test_minimal_groups_returns_member_count_and_non_managed_member_groups(
    db_session: Session,
    make_test_user: MakeTestUser,
    groups: list[UserGroup],
) -> None:
    managed, member_only = groups
    user = make_test_user("scoped-manager-minimal")
    user.is_group_manager = True
    managed_link = add_user_to_group(db_session, user, managed)
    managed_link.is_manager = True
    add_user_to_group(db_session, user, member_only)
    other_member = make_test_user("other-member-minimal")
    add_user_to_group(db_session, other_member, member_only)
    db_session.commit()

    snapshots = {
        group.id: group
        for group in list_minimal_user_groups(False, user, db_session)
        if group.id in {managed.id, member_only.id}
    }

    assert set(snapshots) == {managed.id, member_only.id}
    assert snapshots[managed.id].member_count == 1
    assert snapshots[member_only.id].member_count == 2


@pytest.mark.parametrize(
    ("permission", "expected_count"),
    [(None, 0), (Permission.MANAGE_PLUGINS, 2)],
)
def test_manageable_for_offers_only_groups_whose_shares_the_user_can_change(
    db_session: Session,
    make_test_user: MakeTestUser,
    groups: list[UserGroup],
    permission: Permission | None,
    expected_count: int,
) -> None:
    mine, _ = groups
    user = make_test_user(f"manageable-groups-{permission}")
    add_user_to_group(db_session, user, mine)
    if permission is not None:
        user.effective_permissions = [permission.value]
    db_session.commit()

    wanted = {group.id for group in groups}
    offered = {
        group.id
        for group in list_minimal_user_groups(
            False, user, db_session, manageable_for=Permission.MANAGE_PLUGINS
        )
        if group.id in wanted
    }

    assert len(offered) == expected_count


def test_manageable_for_takes_only_a_permission_that_gives_resources(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("manageable-groups-basic")

    with pytest.raises(OnyxError) as error:
        list_minimal_user_groups(
            False, user, db_session, manageable_for=Permission.BASIC_ACCESS
        )

    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
