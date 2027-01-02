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
from tests.external_dependency_unit.permission_grants import (
    delete_grant_group,
    grant_through_group,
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
    "permission", [None, Permission.MANAGE_ACTIONS, Permission.MANAGE_PLUGINS]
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


@pytest.mark.parametrize(
    ("permission", "expected_count"),
    [
        (None, 0),
        (Permission.MANAGE_AGENTS, 2),
        # A global groups admin sets any group's agent shares.
        (Permission.MANAGE_USER_GROUPS, 2),
    ],
)
def test_agent_share_pickers_offer_the_groups_the_user_can_share_with(
    db_session: Session,
    make_test_user: MakeTestUser,
    groups: list[UserGroup],
    permission: Permission | None,
    expected_count: int,
) -> None:
    """The agent share dialogs ask for MANAGE_AGENTS. A member of a group
    who cannot change agent group shares is offered none, so a save does not
    fail on a group the picker offered."""
    mine, _ = groups
    user = make_test_user(f"agent-share-groups-{permission}")
    add_user_to_group(db_session, user, mine)
    grant = (
        grant_through_group(db_session, user, [permission])
        if permission is not None
        else None
    )
    db_session.commit()
    try:
        wanted = {group.id for group in groups}
        offered = {
            group.id
            for group in list_minimal_user_groups(
                False, user, db_session, manageable_for=Permission.MANAGE_AGENTS
            )
            if group.id in wanted
        }
    finally:
        if grant is not None:
            delete_grant_group(db_session, grant.id)
            db_session.commit()

    assert len(offered) == expected_count
