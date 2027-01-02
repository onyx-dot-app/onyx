"""A group edit or a user listing loads permissions only for the users it
checks, not for every member. Each User row load computes the permissions with
two subqueries, so a load of every member of a large group is slow."""

from collections.abc import Generator
from dataclasses import dataclass
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.db.user_group import add_users_to_user_group, update_user_group
from ee.onyx.server.user_group.api import delete_user_group, set_group_manager
from ee.onyx.server.user_group.models import SetGroupManagerRequest, UserGroupUpdate
from onyx.db.api_key import get_api_key_fake_email
from onyx.db.enums import AccountType
from onyx.db.models import User, User__UserGroup, UserGroup
from onyx.server.manage.users import list_all_users_basic_info
from onyx.server.models import MinimalUserSnapshot
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user
from tests.external_dependency_unit.permission_grants import (
    permission_queries,
)

_MEMBERS = 12


@dataclass
class _Crowd:
    admin: User
    group_id: int
    member_ids: list[UUID]
    outsider_id: UUID


@pytest.fixture
def crowd(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    enable_ee: None,  # noqa: ARG001
) -> Generator[_Crowd, None, None]:
    """A custom group with many members, an admin to edit it, and a user who
    is not a member yet. Every user is also in Basic, so no edit strands one."""
    admin = create_test_user(db_session, "crowd_admin", is_admin=True)
    members = [create_test_user(db_session, f"crowd_{i}") for i in range(_MEMBERS)]
    outsider = create_test_user(db_session, "crowd_outsider")
    group = UserGroup(name=f"crowd-{admin.id.hex[:10]}", is_up_to_date=True)
    db_session.add(group)
    db_session.flush()
    db_session.add_all(
        User__UserGroup(user_id=member.id, user_group_id=group.id) for member in members
    )
    db_session.commit()
    group_id = group.id
    # A fresh identity map: the members load again the way a request loads them.
    db_session.expunge_all()
    acting = db_session.get(User, admin.id)
    assert acting is not None
    try:
        yield _Crowd(
            admin=acting,
            group_id=group_id,
            member_ids=[member.id for member in members],
            outsider_id=outsider.id,
        )
    finally:
        db_session.rollback()
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_group_id == group_id)
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id == group_id))
        delete_test_user(db_session, admin, *members, outsider)
        db_session.commit()


def test_adding_a_user_loads_no_member_permissions(
    db_session: Session, crowd: _Crowd
) -> None:
    with permission_queries() as queries:
        add_users_to_user_group(
            db_session, crowd.admin, crowd.group_id, [crowd.outsider_id]
        )
    assert queries == []


def test_updating_a_group_loads_no_member_permissions(
    db_session: Session, crowd: _Crowd
) -> None:
    with permission_queries() as queries:
        update_user_group(
            db_session,
            crowd.admin,
            crowd.group_id,
            UserGroupUpdate(user_ids=[*crowd.member_ids, crowd.outsider_id]),
        )
    assert queries == []


def test_setting_a_manager_loads_no_member_permissions(
    db_session: Session, crowd: _Crowd
) -> None:
    with permission_queries() as queries:
        set_group_manager(
            crowd.group_id,
            SetGroupManagerRequest(user_id=crowd.member_ids[0], is_manager=True),
            crowd.admin,
            db_session,
        )
    assert queries == []


def test_deleting_a_group_loads_no_member_permissions(
    db_session: Session, crowd: _Crowd
) -> None:
    with permission_queries() as queries:
        delete_user_group(crowd.group_id, crowd.admin, db_session)
    assert queries == []


def test_the_user_directory_loads_no_permissions(
    db_session: Session, crowd: _Crowd
) -> None:
    with permission_queries() as queries:
        listed = list_all_users_basic_info(
            SimpleNamespace(state=SimpleNamespace()),  # ty: ignore[invalid-argument-type]
            False,
            crowd.admin,
            db_session,
            None,
        )
    assert {snapshot.id for snapshot in listed} >= set(crowd.member_ids)
    assert queries == []


def test_the_user_picker_lists_people_in_one_statement(
    db_session: Session, crowd: _Crowd, executed_sql: list[str]
) -> None:
    """One statement for any number of users, with their names and photos, and
    no bot, external user or, unless asked for, API key."""
    bot = create_test_user(db_session, "crowd_bot", AccountType.BOT)
    external = create_test_user(db_session, "crowd_ext", AccountType.EXT_PERM_USER)
    api_key = create_test_user(db_session, "crowd_key", AccountType.SERVICE_ACCOUNT)
    api_key.email = get_api_key_fake_email("crowd", api_key.id.hex)
    db_session.commit()
    outsider = db_session.get_one(User, crowd.outsider_id)
    outsider.personal_name = "Ada Lovelace"
    outsider.preferred_name = "Ada"
    outsider.profile_image_file_id = "photo"
    db_session.commit()
    outsider_snapshot = MinimalUserSnapshot.from_user_model(outsider)
    others = {bot.id, external.id, api_key.id}
    api_key_id = api_key.id
    db_session.expunge_all()

    def picker(include_api_keys: bool) -> dict[UUID, MinimalUserSnapshot]:
        return {
            snapshot.id: snapshot
            for snapshot in list_all_users_basic_info(
                SimpleNamespace(state=SimpleNamespace()),  # ty: ignore[invalid-argument-type]
                include_api_keys,
                crowd.admin,
                db_session,
                None,
            )
        }

    try:
        with_keys = picker(True)
        executed_sql.clear()
        people = picker(False)
        assert len(executed_sql) == 1
    finally:
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_id.in_(others))
        )
        db_session.execute(delete(User).where(User.__table__.c.id.in_(others)))
        db_session.commit()
    assert people.keys() >= {crowd.outsider_id, *crowd.member_ids}
    assert people[crowd.outsider_id] == outsider_snapshot
    assert not people.keys() & others
    assert with_keys.keys() & others == {api_key_id}
