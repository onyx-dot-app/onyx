"""The membership rows that a group sync writes, and what the write costs."""

from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ee.onyx.db.external_perm import (
    ExternalUserGroup,
    remove_unconfirmed_external_groups,
    upsert_external_groups,
)
from onyx.access.utils import build_ext_group_name_for_onyx
from onyx.configs.constants import DocumentSource
from onyx.db.enums import AccountType
from onyx.db.models import User, User__ExternalUserGroupId
from tests.external_dependency_unit.permission_sync.conftest import (
    create_test_connector_credential_pair,
    running_group_sync_attempt,
)

SOURCE = DocumentSource.GOOGLE_DRIVE


@pytest.fixture
def email_domain(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Iterator[str]:
    domain = f"group-sync-{uuid4().hex}.example.com"
    yield domain
    db_session.rollback()
    user_ids = select(User.id).where(User.email.endswith(domain))  # ty: ignore[no-matching-overload]
    db_session.execute(
        delete(User__ExternalUserGroupId).where(
            User__ExternalUserGroupId.user_id.in_(user_ids)
        )
    )
    db_session.execute(delete(User).where(User.email.endswith(domain)))  # ty: ignore[invalid-argument-type]
    db_session.commit()


def _memberships(db_session: Session, cc_pair_id: int) -> set[tuple[str, str, int]]:
    rows = db_session.execute(
        select(  # ty: ignore[no-matching-overload]
            User.email,
            User__ExternalUserGroupId.external_user_group_id,
            User__ExternalUserGroupId.last_seen_attempt_id,
        )
        .join(User, User.id == User__ExternalUserGroupId.user_id)
        .where(User__ExternalUserGroupId.cc_pair_id == cc_pair_id)
    )
    return {(email, group_id, attempt_id) for email, group_id, attempt_id in rows}


def test_membership_write_has_one_statement_for_all_group_sizes(
    db_session: Session, email_domain: str, executed_sql: list[str]
) -> None:
    """One VALUES row for each membership made each statement take longer to
    compile than to run."""
    cc_pair_id = create_test_connector_credential_pair(db_session, SOURCE).id
    emails = [f"member-{index}@{email_domain}" for index in range(4)]

    with running_group_sync_attempt(db_session, cc_pair_id) as attempt_id:
        for members in (emails[:1], emails):
            upsert_external_groups(
                db_session,
                cc_pair_id,
                [ExternalUserGroup(id="folder", user_emails=members)],
                SOURCE,
                attempt_id,
            )

    writes = [
        sql
        for sql in executed_sql
        if sql.startswith("INSERT INTO")
        and User__ExternalUserGroupId.__tablename__ in sql
    ]
    assert len(writes) == 2
    assert writes[0] == writes[1]


def test_group_sync_confirms_kept_rows_and_removes_the_others(
    db_session: Session, email_domain: str
) -> None:
    cc_pair_id = create_test_connector_credential_pair(db_session, SOURCE).id
    kept, removed, added = (
        f"{name}@{email_domain}" for name in ("kept", "removed", "added")
    )
    folder = build_ext_group_name_for_onyx("Folder", SOURCE)

    with running_group_sync_attempt(db_session, cc_pair_id) as attempt_id:
        upsert_external_groups(
            db_session,
            cc_pair_id,
            [ExternalUserGroup(id="Folder", user_emails=[kept, removed])],
            SOURCE,
            attempt_id,
        )
        remove_unconfirmed_external_groups(db_session, cc_pair_id, attempt_id)
        assert _memberships(db_session, cc_pair_id) == {
            (kept, folder, attempt_id),
            (removed, folder, attempt_id),
        }

    with running_group_sync_attempt(db_session, cc_pair_id) as attempt_id:
        upsert_external_groups(
            db_session,
            cc_pair_id,
            [ExternalUserGroup(id="Folder", user_emails=[kept, added])],
            SOURCE,
            attempt_id,
        )
        remove_unconfirmed_external_groups(db_session, cc_pair_id, attempt_id)
        assert _memberships(db_session, cc_pair_id) == {
            (kept, folder, attempt_id),
            (added, folder, attempt_id),
        }


def test_new_email_in_two_letter_cases_adds_one_user(
    db_session: Session, email_domain: str
) -> None:
    """The second insert broke the unique email, and the whole sync failed."""
    cc_pair_id = create_test_connector_credential_pair(db_session, SOURCE).id
    email = f"person@{email_domain}"

    with running_group_sync_attempt(db_session, cc_pair_id) as attempt_id:
        upsert_external_groups(
            db_session,
            cc_pair_id,
            [
                ExternalUserGroup(id="Folder", user_emails=[email, email.upper()]),
                ExternalUserGroup(id="folder", user_emails=[email.title()]),
            ],
            SOURCE,
            attempt_id,
        )
        assert _memberships(db_session, cc_pair_id) == {
            (email, build_ext_group_name_for_onyx("folder", SOURCE), attempt_id)
        }

    account_types = db_session.scalars(
        select(User.account_type).where(User.email == email)  # ty: ignore[invalid-argument-type]
    ).all()
    assert account_types == [AccountType.EXT_PERM_USER]
