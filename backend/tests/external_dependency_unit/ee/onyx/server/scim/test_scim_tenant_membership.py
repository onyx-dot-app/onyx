"""The catalog transaction of a SCIM user write, against real Postgres: what it
counts, what it bills, what a concurrent seat write sees, and what a failed
request leaves behind."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ee.onyx.db.license import seat_lock_id_for_tenant
from ee.onyx.db.tenant_catalog import TENANT_CATALOG_TABLES
from ee.onyx.db.user_tenant_mapping import (
    accept_user_invite,
    count_tenant_seats,
    get_tenant_count,
)
from ee.onyx.server.scim.tenant_membership import TenantMembership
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
_CATALOG = "ee.onyx.db.user_tenant_mapping"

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
    """A paying tenant. Yields the Stripe seat call."""
    with (
        patch(f"{_MEMBERSHIP}.is_tenant_on_trial_strict", return_value=False),
        patch(f"{_MEMBERSHIP}.bill_seats") as bill_seats,
    ):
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
        membership.bill_added_seats(db_session)

        billing.assert_called_once_with(TENANT_ID, seats_before + 1)
        # Neither side has committed, so nobody else counts the user yet.
        assert get_tenant_count(TENANT_ID) == seats_before
        db_session.commit()
        membership.commit()

    assert get_tenant_count(TENANT_ID) == seats_before + 1
    row = _row(email)
    assert row is not None and row.active


def test_a_user_with_an_invitation_row_is_billed_when_it_starts_to_count(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    """An invited address has an active row and no user. The row is not new,
    and the seat still is."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    seats_before = get_tenant_count(TENANT_ID)

    with get_catalog_session() as catalog_session:
        membership = TenantMembership(catalog_session, TENANT_ID)
        _add_user(db_session, email)
        membership.join(email)
        membership.bill_added_seats(db_session)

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
        membership.bill_added_seats(db_session)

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
        membership.bill_added_seats(db_session)
        db_session.commit()
        membership.commit()

    billing.assert_not_called()
    row = _row(email)
    assert row is not None and not row.active


def test_a_trial_tenant_is_not_billed(db_session: Session, emails: list[str]) -> None:
    email = _new_email(emails)
    with (
        patch(f"{_MEMBERSHIP}.is_tenant_on_trial_strict", return_value=True),
        patch(f"{_MEMBERSHIP}.bill_seats") as bill_seats,
        get_catalog_session() as catalog_session,
    ):
        membership = TenantMembership(catalog_session, TENANT_ID)
        _add_user(db_session, email)
        membership.join(email)
        membership.bill_added_seats(db_session)

    bill_seats.assert_not_called()


def test_unreadable_billing_fails_the_write(
    db_session: Session, emails: list[str]
) -> None:
    """A control plane outage must not read as a trial and hand out the seat."""
    email = _new_email(emails)
    with (
        patch(
            "ee.onyx.server.usage_limits.cached_fetch_billing_information",
            side_effect=ConnectionError("control plane down"),
        ),
        patch(f"{_MEMBERSHIP}.bill_seats") as bill_seats,
        get_catalog_session() as catalog_session,
    ):
        membership = TenantMembership(catalog_session, TENANT_ID)
        _add_user(db_session, email)
        membership.join(email)
        with pytest.raises(OnyxError) as raised:
            membership.bill_added_seats(db_session)

    assert raised.value.error_code is OnyxErrorCode.SERVICE_UNAVAILABLE
    bill_seats.assert_not_called()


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
            membership.bill_added_seats(db_session)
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
        membership.bill_added_seats(db_session)
        db_session.commit()
        # The tenant commit has landed and the catalog commit has not.
        with pytest.raises(OperationalError):
            try_seat_lock()
        membership.commit()
        try_seat_lock()


def test_count_tenant_seats_needs_an_active_user_and_an_active_row(
    db_session: Session, emails: list[str]
) -> None:
    counted, inactive_user, pending_row, no_row = (_new_email(emails) for _ in range(4))
    _add_user(db_session, counted)
    _add_user(db_session, inactive_user, is_active=False)
    _add_user(db_session, pending_row)
    _add_user(db_session, no_row)
    _add_row(pending_row, TENANT_ID, active=False)

    with get_catalog_session() as catalog_session:
        seats_before = count_tenant_seats(catalog_session, db_session, TENANT_ID)
        catalog_session.add_all(
            [
                UserTenantMapping(email=counted, tenant_id=TENANT_ID, active=True),
                UserTenantMapping(
                    email=inactive_user, tenant_id=TENANT_ID, active=True
                ),
            ]
        )
        catalog_session.flush()
        assert (
            count_tenant_seats(catalog_session, db_session, TENANT_ID)
            == seats_before + 1
        )


def test_accepting_an_invitation_bills_a_user_that_scim_already_created(
    db_session: Session, emails: list[str]
) -> None:
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=False)
    _add_user(db_session, email)
    db_session.commit()
    seats_before = get_tenant_count(TENANT_ID)

    with (
        patch("ee.onyx.server.usage_limits.is_tenant_on_trial_strict") as on_trial,
        patch("ee.onyx.server.tenants.billing.bill_seats") as bill_seats,
        patch(f"{_CATALOG}.get_invited_users", return_value=[]),
    ):
        on_trial.return_value = False
        accept_user_invite(email, TENANT_ID)

    bill_seats.assert_called_once_with(TENANT_ID, seats_before + 1)
    row = _row(email)
    assert row is not None and row.active


def test_accepting_an_invitation_with_a_declined_seat_stays_pending(
    db_session: Session, emails: list[str]
) -> None:
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=False)
    _add_user(db_session, email)
    db_session.commit()

    with (
        patch(
            "ee.onyx.server.usage_limits.is_tenant_on_trial_strict",
            return_value=False,
        ),
        patch(
            "ee.onyx.server.tenants.billing.bill_seats",
            side_effect=OnyxError(OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "declined"),
        ),
        pytest.raises(OnyxError),
    ):
        accept_user_invite(email, TENANT_ID)

    row = _row(email)
    assert row is not None and not row.active


def test_accepting_an_invitation_before_the_user_exists_bills_nothing(
    emails: list[str],
) -> None:
    """No user counts until the first login."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=False)

    with (
        patch("ee.onyx.server.tenants.billing.bill_seats") as bill_seats,
        patch(f"{_CATALOG}.get_invited_users", return_value=[]),
    ):
        accept_user_invite(email, TENANT_ID)

    bill_seats.assert_not_called()
