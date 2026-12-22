"""The catalog transaction of a SCIM user write, against real Postgres: what it
counts, what it bills, what a concurrent seat write sees, how a rename and a
delete change the rows, and what a failed request leaves behind."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import Index, delete, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ee.onyx.db.license import seat_lock_id_for_tenant
from ee.onyx.db.scim import ScimDAL
from ee.onyx.db.tenant_catalog import TENANT_CATALOG_TABLES
from ee.onyx.db.user_tenant_mapping import count_tenant_seats, get_tenant_count
from ee.onyx.server.scim.tenant_membership import TenantMembership
from ee.onyx.server.tenants.models import SubscriptionStatusResponse
from onyx.db.engine.shard_registry import get_catalog_engine
from onyx.db.engine.sql_engine import get_catalog_session, get_session_with_tenant
from onyx.db.enums import AccountType
from onyx.db.models import (
    PublicBase,
    User,
    UserTenantMapping,
    UserTenantMappingOAuthAccount,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE

# The lane has one schema, so the tenant is the schema the users live in.
TENANT_ID = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
OTHER_TENANT_ID = "tenant_other_workspace"

_MEMBERSHIP = "ee.onyx.server.scim.tenant_membership"
_BILLING = "ee.onyx.server.tenants.billing"
_CATALOG = "ee.onyx.db.user_tenant_mapping"
_USAGE_LIMITS = "ee.onyx.server.usage_limits"

pytestmark = pytest.mark.usefixtures("catalog")


@pytest.fixture
def catalog(db_session: Session) -> Generator[None, None, None]:  # noqa: ARG001
    """The catalog tables come from the `schema_private` migrations, which
    this lane does not run."""
    PublicBase.metadata.create_all(
        get_catalog_engine(),
        tables=list(TENANT_CATALOG_TABLES),
        checkfirst=True,
    )
    yield
    with get_catalog_session() as session:
        session.execute(
            delete(UserTenantMapping).where(
                UserTenantMapping.email.like("%@scim-membership.test")
            )
        )
        session.commit()


@pytest.fixture
def emails(db_session: Session) -> Generator[list[str], None, None]:
    created: list[str] = []
    yield created
    db_session.rollback()
    db_session.execute(delete(User).where(User.email.in_(created)))  # ty: ignore[unresolved-attribute]
    db_session.commit()


@pytest.fixture
def billing() -> Generator[MagicMock, None, None]:
    """Yields the seat billing call."""
    with patch(f"{_MEMBERSHIP}.bill_seats") as bill_seats:
        yield bill_seats


def _one_active_row_per_address() -> Index:
    """The index comes from the `schema_private` migrations, like the tables."""
    index = Index(
        "uq_user_active_email_idx",
        UserTenantMapping.email,
        unique=True,
        postgresql_where=UserTenantMapping.active.is_(True),
    )
    index.create(get_catalog_engine(), checkfirst=True)
    return index


def _drop(index: Index) -> None:
    index.drop(get_catalog_engine(), checkfirst=True)
    # Building the index added it to the model's table.
    UserTenantMapping.__table__.indexes.discard(index)  # ty: ignore[unresolved-attribute]


def _new_email(emails: list[str]) -> str:
    email = f"{uuid4().hex[:12]}@scim-membership.test"
    emails.append(email)
    return email


def _add_user(session: Session, email: str, is_active: bool = True) -> User:
    user = User(
        email=email,
        hashed_password="unused",
        account_type=AccountType.STANDARD,
        is_active=is_active,
        is_verified=True,
    )
    session.add(user)
    session.flush()
    return user


def _add_row(email: str, tenant_id: str, active: bool) -> None:
    with get_catalog_session() as session:
        session.add(UserTenantMapping(email=email, tenant_id=tenant_id, active=active))
        session.commit()


def _row(email: str, tenant_id: str = TENANT_ID) -> UserTenantMapping | None:
    with get_catalog_session() as session:
        return session.get(UserTenantMapping, (email, tenant_id))


def test_a_new_active_user_is_billed_from_the_uncommitted_count(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    email = _new_email(emails)
    seats_before = get_tenant_count(TENANT_ID)

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        _add_user(db_session, email)
        membership.join(email)
        membership.bill_added_seats(db_session, user_activated=True)

        billing.assert_called_once_with(TENANT_ID, seats_before + 1)
        # Neither side has committed, so nobody else counts the user yet.
        assert get_tenant_count(TENANT_ID) == seats_before
        db_session.commit()
        membership.commit()

    assert get_tenant_count(TENANT_ID) == seats_before + 1
    row = _row(email)
    assert row is not None and row.active


def test_a_user_with_an_invitation_row_takes_its_seat_now(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    """An invited address has an active row and no user. The invitation held
    no seat, so the user that SCIM adds is the one that is billed."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    seats_before = get_tenant_count(TENANT_ID)

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        _add_user(db_session, email)
        membership.join(email)
        membership.bill_added_seats(db_session, user_activated=True)

    billing.assert_called_once_with(TENANT_ID, seats_before + 1)


def test_a_write_that_adds_no_seat_bills_nothing(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    user = _add_user(db_session, email)
    db_session.commit()

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        user.personal_name = "Renamed"
        membership.join(email)
        membership.bill_added_seats(db_session, user_activated=True)

    billing.assert_not_called()


def test_an_address_active_in_another_workspace_joins_as_an_invitation(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    email = _new_email(emails)
    _add_row(email, OTHER_TENANT_ID, active=True)

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        _add_user(db_session, email)
        membership.join(email)
        membership.bill_added_seats(db_session, user_activated=True)
        db_session.commit()
        membership.commit()

    billing.assert_not_called()
    row = _row(email)
    assert row is not None and not row.active


def test_a_trial_is_charged_nothing_and_its_quantity_follows(
    db_session: Session, emails: list[str]
) -> None:
    """The trial's first invoice bills the seats that SCIM provisioned, and a
    Stripe failure fails no provisioning."""
    email = _new_email(emails)
    seats_before = get_tenant_count(TENANT_ID)
    with (
        patch(f"{_USAGE_LIMITS}.is_tenant_on_trial_strict", return_value=True),
        patch(f"{_BILLING}.DEV_MODE", False),
        patch(
            f"{_BILLING}.attempt_seat_billing_increase",
            side_effect=ConnectionError("stripe is down"),
        ) as stripe_write,
        get_catalog_session() as catalog_session,
    ):
        membership = TenantMembership(catalog_session, TENANT_ID)
        _add_user(db_session, email)
        membership.join(email)
        membership.bill_added_seats(db_session, user_activated=True)

    stripe_write.assert_called_once_with(TENANT_ID, seats_before + 1)


def test_unreadable_billing_fails_the_write(
    db_session: Session, emails: list[str]
) -> None:
    """A control plane outage must not read as a trial and hand out the seat."""
    email = _new_email(emails)
    with (
        patch(
            f"{_USAGE_LIMITS}.cached_fetch_billing_information",
            side_effect=ConnectionError("control plane down"),
        ),
        patch(f"{_BILLING}.attempt_seat_billing_increase") as stripe_write,
        get_catalog_session() as catalog_session,
    ):
        membership = TenantMembership(catalog_session, TENANT_ID)
        _add_user(db_session, email)
        membership.join(email)
        with pytest.raises(OnyxError) as raised:
            membership.bill_added_seats(db_session, user_activated=True)

    assert raised.value.error_code is OnyxErrorCode.SERVICE_UNAVAILABLE
    stripe_write.assert_not_called()


def test_a_request_that_does_not_commit_leaves_no_row(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    email = _new_email(emails)
    billing.side_effect = OnyxError(OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "declined")

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        _add_user(db_session, email)
        membership.join(email)
        with pytest.raises(OnyxError):
            membership.bill_added_seats(db_session, user_activated=True)
        db_session.rollback()

    assert _row(email) is None


@pytest.mark.usefixtures("billing")
def test_the_seat_lock_is_held_until_the_catalog_commit(
    db_session: Session, emails: list[str]
) -> None:
    """A concurrent invite takes the same lock before it counts, so it waits
    until the request's user and row are both committed."""
    email = _new_email(emails)

    def try_seat_lock() -> None:
        with get_catalog_session() as other:
            other.execute(text("SET LOCAL lock_timeout = '200ms'"))
            other.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": seat_lock_id_for_tenant(TENANT_ID)},
            )

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        _add_user(db_session, email)
        membership.join(email)
        membership.bill_added_seats(db_session, user_activated=True)
        db_session.commit()
        # The tenant commit has landed and the catalog commit has not.
        with pytest.raises(OperationalError):
            try_seat_lock()
        membership.commit()
        try_seat_lock()


def test_count_tenant_seats_needs_an_active_row_and_an_active_user(
    db_session: Session, emails: list[str]
) -> None:
    member, invited, inactive_user, pending_row, no_row = (
        _new_email(emails) for _ in range(5)
    )
    _add_user(db_session, member)
    _add_user(db_session, inactive_user, is_active=False)
    _add_user(db_session, pending_row)
    _add_user(db_session, no_row)
    _add_row(pending_row, TENANT_ID, active=False)

    with get_catalog_session() as catalog_session:
        seats_before = count_tenant_seats(catalog_session, db_session, TENANT_ID)
        catalog_session.add_all(
            [
                UserTenantMapping(email=address, tenant_id=TENANT_ID, active=True)
                # The invited address has no user yet, and holds no seat.
                for address in (member, invited, inactive_user)
            ]
        )
        catalog_session.flush()
        assert (
            count_tenant_seats(catalog_session, db_session, TENANT_ID)
            == seats_before + 1
        )


def test_a_tenant_without_a_subscription_gets_no_free_seat(
    db_session: Session, emails: list[str]
) -> None:
    """The usage limits read a missing subscription as a trial. A seat must
    not."""
    email = _new_email(emails)
    with (
        patch(
            f"{_USAGE_LIMITS}.cached_fetch_billing_information",
            return_value=SubscriptionStatusResponse(subscribed=False),
        ),
        patch(f"{_BILLING}.attempt_seat_billing_increase") as stripe_write,
        get_catalog_session() as catalog_session,
    ):
        membership = TenantMembership(catalog_session, TENANT_ID)
        _add_user(db_session, email)
        membership.join(email)
        with pytest.raises(OnyxError) as raised:
            membership.bill_added_seats(db_session, user_activated=True)

    assert raised.value.error_code is OnyxErrorCode.SEAT_LIMIT_EXCEEDED
    stripe_write.assert_not_called()


def test_a_write_that_activates_no_user_and_changes_no_row_counts_nothing(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    """Most writes are attribute updates. They must not count the tenant."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    _add_user(db_session, email)
    db_session.commit()

    with (
        patch(f"{_MEMBERSHIP}.get_tenant_count") as committed_count,
        patch(f"{_MEMBERSHIP}.count_tenant_seats") as request_count,
        get_catalog_session() as catalog_session,
    ):
        membership = TenantMembership(catalog_session, TENANT_ID)
        membership.join(email)
        membership.bill_added_seats(db_session, user_activated=False)

    committed_count.assert_not_called()
    request_count.assert_not_called()
    billing.assert_not_called()


def test_a_join_that_loses_the_address_to_another_workspace_is_an_invitation(
    emails: list[str],
) -> None:
    """Two workspaces provision one address at the same time. The other one
    committed its row after this one looked."""
    email = _new_email(emails)
    _add_row(email, OTHER_TENANT_ID, active=True)
    one_active_row_per_address = _one_active_row_per_address()

    try:
        with (
            patch(f"{_CATALOG}._is_address_active_elsewhere", return_value=False),
            get_catalog_session() as catalog_session,
        ):
            membership = TenantMembership(catalog_session, TENANT_ID)
            assert membership.join(email) is False
            membership.commit()
    finally:
        _drop(one_active_row_per_address)

    row = _row(email)
    assert row is not None and not row.active


def _add_link(email: str, account_id: str, tenant_id: str = TENANT_ID) -> None:
    with get_catalog_session() as session:
        session.add(
            UserTenantMappingOAuthAccount(
                oauth_name="oidc",
                account_id=account_id,
                email=email,
                tenant_id=tenant_id,
            )
        )
        session.commit()


def _links(email: str, tenant_id: str = TENANT_ID) -> set[str]:
    with get_catalog_session() as session:
        return set(
            session.scalars(
                select(UserTenantMappingOAuthAccount.account_id).where(
                    UserTenantMappingOAuthAccount.email == email,
                    UserTenantMappingOAuthAccount.tenant_id == tenant_id,
                )
            )
        )


def test_a_rename_moves_the_row_and_its_subject_links(emails: list[str]) -> None:
    old, new = _new_email(emails), _new_email(emails)
    subject = uuid4().hex
    _add_row(old, TENANT_ID, active=True)
    _add_link(old, subject)

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        membership.move(old, new, [("oidc", subject)])
        membership.commit()

    assert _row(old) is None
    row = _row(new)
    assert row is not None and row.active
    assert _links(new) == {subject}


def test_a_failed_rename_onto_an_invitation_leaves_both_rows_as_they_were(
    emails: list[str],
) -> None:
    """The move merges the two rows. The request then fails, and the
    invitation and the membership must both still be there with their links."""
    old, new = _new_email(emails), _new_email(emails)
    subject = uuid4().hex
    _add_row(old, TENANT_ID, active=True)
    _add_link(old, subject)
    _add_row(new, TENANT_ID, active=False)

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        membership.move(old, new, [("oidc", subject)])
        merged = catalog_session.get(UserTenantMapping, (new, TENANT_ID))
        assert merged is not None and merged.active
        # The request ends without a catalog commit.

    old_row, new_row = _row(old), _row(new)
    assert old_row is not None and old_row.active
    assert new_row is not None and not new_row.active
    assert _links(old) == {subject}
    assert _links(new) == set()


def test_a_rename_onto_a_row_with_another_identity_is_refused(
    emails: list[str],
) -> None:
    """The login-driven rename refuses the same merge."""
    old, new = _new_email(emails), _new_email(emails)
    own_subject, former_holder_subject = uuid4().hex, uuid4().hex
    _add_row(old, TENANT_ID, active=True)
    _add_link(old, own_subject)
    _add_row(new, TENANT_ID, active=False)
    _add_link(new, former_holder_subject)

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        with pytest.raises(OnyxError) as raised:
            membership.move(old, new, [("oidc", own_subject)])

    assert raised.value.error_code is OnyxErrorCode.CONFLICT
    assert _row(old) is not None
    assert _links(new) == {former_holder_subject}


def test_a_rename_of_a_row_with_a_former_holders_subject_is_refused(
    emails: list[str],
) -> None:
    """The subject would follow the row to the new address."""
    old, new = _new_email(emails), _new_email(emails)
    former_holder_subject = uuid4().hex
    _add_row(old, TENANT_ID, active=True)
    _add_link(old, former_holder_subject)

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        with pytest.raises(OnyxError):
            membership.move(old, new, [])

    assert _links(old) == {former_holder_subject}


def test_a_rename_onto_an_address_active_elsewhere_becomes_an_invitation(
    emails: list[str],
) -> None:
    old, new = _new_email(emails), _new_email(emails)
    _add_row(old, TENANT_ID, active=True)
    _add_row(new, OTHER_TENANT_ID, active=True)

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        membership.move(old, new, [])
        membership.commit()

    row = _row(new)
    assert row is not None and not row.active
    other = _row(new, OTHER_TENANT_ID)
    assert other is not None and other.active


def test_a_rename_that_loses_the_address_to_another_workspace_is_an_invitation(
    emails: list[str],
) -> None:
    """The other workspace committed its row after this one looked."""
    old, new = _new_email(emails), _new_email(emails)
    subject = uuid4().hex
    _add_row(old, TENANT_ID, active=True)
    _add_link(old, subject)
    _add_row(new, OTHER_TENANT_ID, active=True)
    one_active_row_per_address = _one_active_row_per_address()

    try:
        with (
            patch(f"{_CATALOG}._is_address_active_elsewhere", return_value=False),
            get_catalog_session() as catalog_session,
        ):
            membership = TenantMembership(catalog_session, TENANT_ID)
            assert membership.move(old, new, [("oidc", subject)])
            membership.commit()
    finally:
        _drop(one_active_row_per_address)

    assert _row(old) is None
    row = _row(new)
    assert row is not None and not row.active
    assert _links(new) == {subject}


def test_a_rename_with_reactivation_that_activates_an_invitation_is_billed(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    """The user is inactive with an active row. The new address has a pending
    invitation. The merge activates it and the user turns active, so the user
    starts to count through a row that no one billed."""
    old, new = _new_email(emails), _new_email(emails)
    _add_row(old, TENANT_ID, active=True)
    _add_row(new, TENANT_ID, active=False)
    user = _add_user(db_session, old, is_active=False)
    db_session.commit()
    seats_before = get_tenant_count(TENANT_ID)

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        user.email = new
        user.is_active = True
        emails.append(new)
        membership.move(old, new, [])
        membership.bill_added_seats(db_session, user_activated=True)

    billing.assert_called_once_with(TENANT_ID, seats_before + 1)


def test_a_rename_that_keeps_the_seat_bills_nothing(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    old, new = _new_email(emails), _new_email(emails)
    _add_row(old, TENANT_ID, active=True)
    user = _add_user(db_session, old)
    db_session.commit()

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        user.email = new
        membership.move(old, new, [])
        membership.bill_added_seats(db_session, user_activated=True)

    billing.assert_not_called()


def test_a_delete_removes_the_row_only_with_the_catalog_commit(
    emails: list[str],
) -> None:
    kept, removed = _new_email(emails), _new_email(emails)
    subject = uuid4().hex
    _add_row(kept, TENANT_ID, active=True)
    _add_link(kept, subject)
    _add_row(removed, TENANT_ID, active=True)

    with get_catalog_session() as catalog_session:
        TenantMembership(catalog_session, TENANT_ID).leave(kept, [("oidc", subject)])
        # The tenant commit failed, so the request ends here.

    assert _row(kept) is not None
    assert _links(kept) == {subject}

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        membership.leave(removed, [])
        membership.commit()

    assert _row(removed) is None


def test_a_delete_keeps_a_row_that_links_another_identity(
    emails: list[str],
) -> None:
    """The address had another holder, whose sign-in link sits on the row. The
    delete would cascade to that link."""
    email = _new_email(emails)
    former_holder_subject = uuid4().hex
    _add_row(email, TENANT_ID, active=True)
    _add_link(email, former_holder_subject)

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        membership.leave(email, [("oidc", uuid4().hex)])
        membership.commit()

    assert _row(email) is not None
    assert _links(email) == {former_holder_subject}


def test_lock_user_reloads_the_address_a_concurrent_rename_committed(
    db_session: Session, emails: list[str]
) -> None:
    """A delete reads the user, and a rename commits before the delete takes
    the lock. The delete must remove the row under the new address."""
    old, new = _new_email(emails), _new_email(emails)
    user = _add_user(db_session, old)
    db_session.commit()
    assert user.email == old

    with get_session_with_tenant(tenant_id=TENANT_ID) as other:
        other.execute(update(User).where(User.id == user.id).values(email=new))  # ty: ignore[invalid-argument-type]
        other.commit()

    ScimDAL(db_session).lock_user(user)

    assert user.email == new
    with get_session_with_tenant(tenant_id=TENANT_ID) as other:
        other.execute(text("SET LOCAL lock_timeout = '200ms'"))
        with pytest.raises(OperationalError):
            other.execute(update(User).where(User.id == user.id).values(email=old))  # ty: ignore[invalid-argument-type]
