"""What the SCIM group reads cost, and which members they return."""

import json
from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.db.scim import ScimDAL
from ee.onyx.server.scim.api import list_groups
from ee.onyx.server.scim.providers.base import get_default_provider
from ee.onyx.server.scim.responses import ScimJSONResponse
from onyx.db.models import ScimToken, User, User__UserGroup, UserGroup
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user

_GROUP_COUNT = 4


@pytest.fixture
def token(db_session: Session) -> Generator[ScimToken, None, None]:
    owner = create_test_user(db_session, "scim_reads_owner")
    scim_token = ScimToken(
        name="okta-prod",
        hashed_token=uuid4().hex,
        token_display="onyx_scim_****abcd",
        created_by_id=owner.id,
    )
    db_session.add(scim_token)
    db_session.commit()
    yield scim_token
    db_session.delete(scim_token)
    db_session.commit()
    delete_test_user(db_session, owner)


@pytest.fixture
def members(db_session: Session) -> Generator[list[User], None, None]:
    users = [
        create_test_user(db_session, "scim_reads_member", assign_default_group=False)
        for _ in range(3)
    ]
    users[1].is_active = False
    db_session.commit()
    yield users
    for user in users:
        delete_test_user(db_session, user)


@pytest.fixture
def groups(
    db_session: Session, members: list[User]
) -> Generator[list[UserGroup], None, None]:
    """Groups with a shared name prefix. Group i has the members from i on, so
    no two groups have the same ones and the last has none."""
    prefix = f"scim-reads-{uuid4().hex[:12]}"
    created = [
        UserGroup(name=f"{prefix}-{i}", is_up_to_date=True) for i in range(_GROUP_COUNT)
    ]
    db_session.add_all(created)
    db_session.flush()
    group_ids = [group.id for group in created]
    db_session.add_all(
        User__UserGroup(user_group_id=group_id, user_id=member.id)
        for i, group_id in enumerate(group_ids)
        for member in members[i:]
    )
    db_session.commit()
    yield created
    db_session.execute(
        delete(User__UserGroup).where(User__UserGroup.user_group_id.in_(group_ids))
    )
    db_session.execute(delete(UserGroup).where(UserGroup.id.in_(group_ids)))
    db_session.commit()


def _list(
    db_session: Session,
    token: ScimToken,
    groups: list[UserGroup],
    count: int,
    excluded: str | None = None,
) -> list[dict]:
    prefix = groups[0].name.rsplit("-", 1)[0]
    result = list_groups(
        filter=f'displayName sw "{prefix}"',
        excludedAttributes=excluded,
        startIndex=1,
        count=count,
        _token=token,
        provider=get_default_provider(),
        db_session=db_session,
    )
    assert isinstance(result, ScimJSONResponse)
    return json.loads(bytes(result.body))["Resources"]


def test_group_list_returns_the_members_of_each_group(
    db_session: Session,
    token: ScimToken,
    members: list[User],
    groups: list[UserGroup],
) -> None:
    resources = _list(db_session, token, groups, count=100)

    assert [r["id"] for r in resources] == [str(g.id) for g in groups]
    for i, resource in enumerate(resources):
        listed = {(m["value"], m["display"]) for m in resource["members"]}
        assert listed == {(str(m.id), m.email) for m in members[i:]}
    assert resources[-1]["members"] == []


def test_group_list_query_count_does_not_grow_with_the_page(
    db_session: Session,
    token: ScimToken,
    groups: list[UserGroup],
    executed_sql: list[str],
) -> None:
    _list(db_session, token, groups, count=1)
    one_group = len(executed_sql)
    executed_sql.clear()

    _list(db_session, token, groups, count=100)

    assert len(executed_sql) == one_group


def test_group_list_does_not_read_excluded_members(
    db_session: Session,
    token: ScimToken,
    groups: list[UserGroup],
    executed_sql: list[str],
) -> None:
    resources = _list(db_session, token, groups, count=100, excluded="members")

    assert len(resources) == _GROUP_COUNT
    assert all("members" not in r for r in resources)
    assert not [s for s in executed_sql if "user__user_group" in s]


def test_group_members_read_does_not_compute_permissions(
    db_session: Session,
    members: list[User],
    groups: list[UserGroup],
    executed_sql: list[str],
) -> None:
    """The group writes read the members while they hold the membership lock."""
    dal = ScimDAL(db_session)
    group_id = groups[0].id
    member_ids = [m.id for m in members]
    executed_sql.clear()

    assert {uid for uid, _ in dal.get_group_members(group_id)} == set(member_ids)
    assert dal.validate_member_ids(member_ids) == []
    assert not [s for s in executed_sql if "permission_grant" in s]
