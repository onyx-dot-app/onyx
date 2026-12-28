"""When a user takes over the email of a shadow external-permission user, the
shadow user's group memberships move to the user. A merged membership keeps
the newer last_seen_attempt_id, so that the next group sync does not delete a
membership that a sync confirmed."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.enums import AccountType
from onyx.db.models import User__ExternalUserGroupId
from onyx.db.users import reconcile_user_email__no_commit
from tests.external_dependency_unit.conftest import create_test_user
from tests.external_dependency_unit.permission_sync.conftest import (
    create_test_connector_credential_pair,
)


def _membership(
    user_id: UUID, group_id: str, cc_pair_id: int, last_seen: int | None
) -> User__ExternalUserGroupId:
    return User__ExternalUserGroupId(
        user_id=user_id,
        external_user_group_id=group_id,
        cc_pair_id=cc_pair_id,
        last_seen_attempt_id=last_seen,
    )


def test_merged_membership_keeps_the_newer_confirmation(
    db_session: Session,
) -> None:
    cc_pair = create_test_connector_credential_pair(db_session)
    user = create_test_user(db_session, "merge-target")
    shadow = create_test_user(
        db_session, "merge-shadow", account_type=AccountType.EXT_PERM_USER
    )
    # (group, user's last_seen, shadow's last_seen, expected after the merge)
    cases = [
        ("both-confirmed", 5, 9, 9),
        ("user-newer", 9, 5, 9),
        ("user-unconfirmed", None, 7, 7),
        ("shadow-unconfirmed", 7, None, 7),
        ("shadow-only", None, 3, 3),
    ]
    for group, user_seen, shadow_seen, _ in cases:
        if group != "shadow-only":
            db_session.add(_membership(user.id, group, cc_pair.id, user_seen))
        db_session.add(_membership(shadow.id, group, cc_pair.id, shadow_seen))
    db_session.commit()

    reconcile_user_email__no_commit(user.id, shadow.email, db_session)
    db_session.commit()

    db_session.expire_all()
    merged = {
        row.external_user_group_id: row.last_seen_attempt_id
        for row in db_session.scalars(
            select(User__ExternalUserGroupId).where(
                User__ExternalUserGroupId.user_id == user.id
            )
        )
    }
    assert merged == {group: expected for group, _, _, expected in cases}
