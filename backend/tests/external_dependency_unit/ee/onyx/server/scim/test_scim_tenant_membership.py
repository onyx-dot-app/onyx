"""The catalog transaction of a SCIM user write, against real Postgres: what it
counts, what it bills, what a concurrent seat write sees, and what a failed
request leaves behind."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import Index, delete, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ee.onyx.db.license import seat_lock_id_for_tenant
from ee.onyx.db.tenant_catalog import TENANT_CATALOG_TABLES
from ee.onyx.db.user_tenant_mapping import count_tenant_seats, get_tenant_count
from ee.onyx.server.scim.tenant_membership import TenantMembership
from ee.onyx.server.tenants.models import SubscriptionStatusResponse
from onyx.db.engine.shard_registry import get_catalog_engine
from onyx.db.engine.sql_engine import get_catalog_session
from onyx.db.enums import AccountType
from onyx.db.models import PublicBase, User, UserTenantMapping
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
    # The index comes from the `schema_private` migrations, like the tables.
    one_active_row_per_address = Index(
        "uq_user_active_email_idx",
        UserTenantMapping.email,
        unique=True,
        postgresql_where=UserTenantMapping.active.is_(True),
    )
    one_active_row_per_address.create(get_catalog_engine(), checkfirst=True)

    try:
        with (
            patch(f"{_CATALOG}._is_address_active_elsewhere", return_value=False),
            get_catalog_session() as catalog_session,
        ):
            membership = TenantMembership(catalog_session, TENANT_ID)
            assert membership.join(email) is False
            membership.commit()
    finally:
        one_active_row_per_address.drop(get_catalog_engine(), checkfirst=True)
        # Building the index added it to the model's table.
        UserTenantMapping.__table__.indexes.discard(  # ty: ignore[unresolved-attribute]
            one_active_row_per_address
        )

    row = _row(email)
    assert row is not None and not row.active
