"""A new user joins the default group for their role, in the transaction that
creates the user."""

from collections.abc import Callable, Generator
from unittest.mock import patch
from uuid import UUID

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session, SessionTransaction

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccountType
from onyx.db.models import User, User__UserGroup, UserGroup
from onyx.db.users import (
    DEFAULT_ADMIN_GROUP_NAME,
    DEFAULT_BASIC_GROUP_NAME,
    assign_user_to_default_groups__no_commit,
)
from tests.external_dependency_unit.conftest import (
    create_test_user,
    delete_test_users_and_owned_rows,
)

_MakeUser = Callable[[AccountType], User]


@pytest.fixture
def make_groupless_user(db_session: Session) -> Generator[_MakeUser, None, None]:
    created: list[tuple[UUID, str]] = []

    def make(account_type: AccountType) -> User:
        user = create_test_user(
            db_session, "default-group", account_type, assign_default_group=False
        )
        created.append((user.id, user.email))
        return user

    yield make
    delete_test_users_and_owned_rows(
        db_session,
        [user_id for user_id, _ in created],
        [email for _, email in created],
    )


def _group_names(db_session: Session, user_id: UUID) -> list[str]:
    return list(
        db_session.scalars(
            select(UserGroup.name)
            .join(User__UserGroup, User__UserGroup.user_group_id == UserGroup.id)
            .where(User__UserGroup.user_id == user_id)
        )
    )


@pytest.mark.parametrize(
    "account_type", [AccountType.STANDARD, AccountType.SERVICE_ACCOUNT]
)
@pytest.mark.parametrize(
    "is_admin, group_name",
    [(False, DEFAULT_BASIC_GROUP_NAME), (True, DEFAULT_ADMIN_GROUP_NAME)],
)
def test_a_user_joins_the_default_group_of_their_role(
    db_session: Session,
    make_groupless_user: _MakeUser,
    account_type: AccountType,
    is_admin: bool,
    group_name: str,
) -> None:
    user = make_groupless_user(account_type)

    assert assign_user_to_default_groups__no_commit(db_session, user, is_admin=is_admin)

    assert _group_names(db_session, user.id) == [group_name]
    with get_session_with_current_tenant() as other_session:
        assert _group_names(other_session, user.id) == [], "the caller must commit"


@pytest.mark.parametrize(
    "account_type",
    [AccountType.BOT, AccountType.EXT_PERM_USER, AccountType.ANONYMOUS],
)
def test_other_account_types_join_no_group(
    db_session: Session, make_groupless_user: _MakeUser, account_type: AccountType
) -> None:
    user = make_groupless_user(account_type)

    assert not assign_user_to_default_groups__no_commit(db_session, user)

    assert _group_names(db_session, user.id) == []


def test_a_group_that_is_not_marked_default_is_not_used(
    db_session: Session, make_groupless_user: _MakeUser
) -> None:
    user = make_groupless_user(AccountType.STANDARD)
    # Teardown rolls this back.
    db_session.execute(
        update(UserGroup)
        .where(UserGroup.name == DEFAULT_BASIC_GROUP_NAME)
        .values(is_default=False)
    )

    with pytest.raises(RuntimeError, match="Default group 'Basic' not found"):
        assign_user_to_default_groups__no_commit(db_session, user)


def test_a_member_is_not_added_again(
    db_session: Session, make_groupless_user: _MakeUser
) -> None:
    user = make_groupless_user(AccountType.STANDARD)
    assert assign_user_to_default_groups__no_commit(db_session, user)

    with patch.object(db_session, "begin_nested") as begin_nested:
        assert not assign_user_to_default_groups__no_commit(db_session, user)

    begin_nested.assert_not_called()
    assert _group_names(db_session, user.id) == [DEFAULT_BASIC_GROUP_NAME]


def test_a_membership_added_by_another_session_keeps_the_callers_changes(
    db_session: Session, make_groupless_user: _MakeUser
) -> None:
    """The other session adds the membership after the check for it and before
    the insert, so the insert breaks the primary key."""
    user = make_groupless_user(AccountType.STANDARD)
    user_id = user.id
    user.personal_name = "Set by the caller"
    db_session.flush()
    begin_nested = db_session.begin_nested

    def join_elsewhere_first() -> SessionTransaction:
        with get_session_with_current_tenant() as other_session:
            group_id = other_session.scalar(
                select(UserGroup.id).where(UserGroup.name == DEFAULT_BASIC_GROUP_NAME)
            )
            other_session.add(User__UserGroup(user_id=user_id, user_group_id=group_id))
            other_session.commit()
        return begin_nested()

    with patch.object(db_session, "begin_nested", side_effect=join_elsewhere_first):
        assert not assign_user_to_default_groups__no_commit(db_session, user)
    db_session.commit()

    db_session.expire_all()
    assert _group_names(db_session, user_id) == [DEFAULT_BASIC_GROUP_NAME]
    assert user.personal_name == "Set by the caller"
