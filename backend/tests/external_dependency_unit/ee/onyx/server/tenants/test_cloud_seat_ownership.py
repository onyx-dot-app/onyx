"""Every seat of a cloud tenant is billed once, by the write that makes a
person a member, against real Postgres: acceptance, sign-up, reactivation
and deactivation. An invitation holds no seat. One count, and one seat lock
on the catalog."""

import asyncio
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ee.onyx.db.license import hold_seat_lock, seat_lock_id_for_tenant
from ee.onyx.db.tenant_catalog import TENANT_CATALOG_TABLES
from ee.onyx.db.user_tenant_mapping import (
    accept_sole_invitation,
    accept_user_invite,
    add_users_to_tenant,
    approve_user_invite,
    ensure_tenant_membership,
    get_tenant_count,
    get_tenant_id_for_email,
    remove_invited_user_from_tenant,
)
from ee.onyx.server.scim.tenant_membership import TenantMembership
from ee.onyx.server.tenants.billing import (
    bill_new_user_seat,
    bill_reactivated_seat,
    release_freed_seats,
    release_member_seat,
)
from onyx.auth.users import _take_new_user_seat
from onyx.db.engine.async_sql_engine import get_async_session_context_manager
from onyx.db.engine.shard_registry import get_catalog_engine
from onyx.db.engine.sql_engine import get_catalog_session, get_session_with_tenant
from onyx.db.enums import AccountType
from onyx.db.models import PublicBase, User, UserTenantMapping
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE

# The lane has one schema, so the tenant is the schema the users live in.
TENANT_ID = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
OTHER_TENANT_ID = "tenant_other_workspace"
THIRD_TENANT_ID = "tenant_third_workspace"

_MEMBERSHIP = "ee.onyx.server.scim.tenant_membership"
_BILLING = "ee.onyx.server.tenants.billing"
_CATALOG = "ee.onyx.db.user_tenant_mapping"
_USAGE_LIMITS = "ee.onyx.server.usage_limits"
_LICENSE = "ee.onyx.db.license"

pytestmark = pytest.mark.usefixtures("catalog")


@pytest.fixture
def catalog(db_session: Session) -> Generator[None, None, None]:  # noqa: ARG001
    """The catalog tables come from the `schema_private` migrations, which
    this lane does not run. The lane is single-tenant, and these paths are
    cloud only."""
    PublicBase.metadata.create_all(
        get_catalog_engine(),
        tables=list(TENANT_CATALOG_TABLES),
        checkfirst=True,
    )
    with patch(f"{_CATALOG}.MULTI_TENANT", True):
        yield
    with get_catalog_session() as session:
        session.execute(
            delete(UserTenantMapping).where(
                UserTenantMapping.email.like("%@seat-ownership.test")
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
    """Yields the seat billing call, which every write that adds a member
    makes, with the quantity it asks for."""
    bill_seats = MagicMock()
    with (
        patch(f"{_MEMBERSHIP}.bill_seats", bill_seats),
        patch(f"{_BILLING}.bill_seats", bill_seats),
    ):
        yield bill_seats


def _new_email(emails: list[str]) -> str:
    email = f"{uuid4().hex[:12]}@seat-ownership.test"
    emails.append(email)
    return email


def _add_user(email: str, is_active: bool = True) -> None:
    with get_session_with_tenant(tenant_id=TENANT_ID) as session:
        session.add(
            User(
                email=email,
                hashed_password="unused",
                account_type=AccountType.STANDARD,
                is_active=is_active,
                is_verified=True,
            )
        )
        session.commit()


def _add_row(email: str, tenant_id: str, active: bool) -> None:
    with get_catalog_session() as session:
        session.add(UserTenantMapping(email=email, tenant_id=tenant_id, active=active))
        session.commit()


def _row(email: str, tenant_id: str = TENANT_ID) -> UserTenantMapping | None:
    with get_catalog_session() as session:
        return session.get(UserTenantMapping, (email, tenant_id))


def _is_active(email: str, tenant_id: str = TENANT_ID) -> bool:
    row = _row(email, tenant_id)
    return row is not None and row.active


def _add_member(emails: list[str]) -> None:
    """A workspace with no member is a new one, whose first user is billed
    nothing."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    _add_user(email)


def _sign_up(db_session: Session, email: str) -> None:
    """What the sign-up does on the request's own session."""
    bill_new_user_seat(db_session, TENANT_ID)
    db_session.add(
        User(
            email=email,
            hashed_password="unused",
            account_type=AccountType.STANDARD,
            is_verified=True,
        )
    )
    db_session.commit()


def _invited_from_another_workspace(emails: list[str], with_user: bool) -> str:
    """Someone who is a member of another workspace and has a pending
    invitation to this one. SCIM also creates their user here."""
    email = _new_email(emails)
    _add_row(email, OTHER_TENANT_ID, active=True)
    _add_row(email, TENANT_ID, active=False)
    if with_user:
        _add_user(email)
    return email


def _seat_lock_is_free() -> bool:
    with get_catalog_session() as other:
        other.execute(text("SET LOCAL lock_timeout = '200ms'"))
        try:
            other.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": seat_lock_id_for_tenant(TENANT_ID)},
            )
        except OperationalError:
            return False
    return True


def _wait_for_a_seat_lock_waiter() -> None:
    """Return once another connection waits for an advisory lock, so a test
    of two writers knows that the second one met the first one's lock."""
    deadline = monotonic() + 10
    while monotonic() < deadline:
        with get_catalog_session() as session:
            waiting = session.scalar(
                text(
                    "SELECT count(*) FROM pg_locks "
                    "WHERE locktype = 'advisory' AND NOT granted"
                )
            )
        if waiting:
            return
        sleep(0.02)  # test-flakes: allow pg_locks has no event to wait on
    raise AssertionError("No writer waited for the seat lock.")


# --- accepting an invitation ---


def test_accepting_bills_the_seat_of_a_user_who_is_already_here(
    emails: list[str], billing: MagicMock
) -> None:
    email = _invited_from_another_workspace(emails, with_user=True)
    seats_before = get_tenant_count(TENANT_ID)

    accept_user_invite(email, TENANT_ID)

    billing.assert_called_once_with(TENANT_ID, seats_before + 1)
    assert _is_active(email)
    assert not _is_active(email, OTHER_TENANT_ID)
    assert get_tenant_count(TENANT_ID) == seats_before + 1


def test_an_acceptance_before_the_sign_up_bills_the_seat_and_the_sign_up_no_more(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    """The acceptance bills the seat, so that a declined card leaves the
    invitation pending. The sign-up asks for the same quantity."""
    _add_member(emails)
    email = _invited_from_another_workspace(emails, with_user=False)
    seats_before = get_tenant_count(TENANT_ID)

    accept_user_invite(email, TENANT_ID)
    _sign_up(db_session, email)

    assert [call.args for call in billing.call_args_list] == [
        (TENANT_ID, seats_before + 1),
        (TENANT_ID, seats_before + 1),
    ]
    assert get_tenant_count(TENANT_ID) == seats_before + 1


def test_accepting_bills_no_seat_for_a_deactivated_user(
    emails: list[str], billing: MagicMock
) -> None:
    email = _new_email(emails)
    _add_row(email, OTHER_TENANT_ID, active=True)
    _add_row(email, TENANT_ID, active=False)
    _add_user(email, is_active=False)

    accept_user_invite(email, TENANT_ID)

    billing.assert_not_called()
    assert _is_active(email)


def test_billing_that_cannot_be_read_leaves_the_invitation_pending(
    emails: list[str],
) -> None:
    email = _invited_from_another_workspace(emails, with_user=True)
    with (
        patch(
            f"{_USAGE_LIMITS}.cached_fetch_billing_information",
            side_effect=ConnectionError("control plane down"),
        ),
        patch(f"{_BILLING}.attempt_seat_billing_increase") as stripe_write,
        pytest.raises(OnyxError) as raised,
    ):
        accept_user_invite(email, TENANT_ID)

    assert raised.value.error_code is OnyxErrorCode.SERVICE_UNAVAILABLE
    stripe_write.assert_not_called()
    assert not _is_active(email)
    assert _is_active(email, OTHER_TENANT_ID)


def test_a_declined_card_leaves_the_invitation_pending(
    emails: list[str], billing: MagicMock
) -> None:
    email = _invited_from_another_workspace(emails, with_user=True)
    billing.side_effect = OnyxError(OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "declined")

    with pytest.raises(OnyxError) as raised:
        accept_user_invite(email, TENANT_ID)

    assert raised.value.error_code is OnyxErrorCode.SEAT_LIMIT_EXCEEDED
    assert not _is_active(email)
    assert _is_active(email, OTHER_TENANT_ID)


def test_two_acceptances_at_once_bill_one_seat(
    emails: list[str], billing: MagicMock
) -> None:
    email = _invited_from_another_workspace(emails, with_user=True)
    seats_before = get_tenant_count(TENANT_ID)
    first_is_billing, second_is_waiting = Event(), Event()

    def stripe_until_the_second_waits(*_args: object) -> None:
        first_is_billing.set()
        assert second_is_waiting.wait(timeout=10)

    billing.side_effect = stripe_until_the_second_waits

    def accept() -> None:
        with patch(f"{_CATALOG}.MULTI_TENANT", True):
            accept_user_invite(email, TENANT_ID)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(accept)
        assert first_is_billing.wait(timeout=10)
        second = pool.submit(accept)
        _wait_for_a_seat_lock_waiter()
        second_is_waiting.set()
        first.result(timeout=30)
        second.result(timeout=30)

    billing.assert_called_once_with(TENANT_ID, seats_before + 1)
    assert _is_active(email)


def test_a_trial_accepts_for_free_and_its_quantity_follows(emails: list[str]) -> None:
    email = _invited_from_another_workspace(emails, with_user=True)
    seats_before = get_tenant_count(TENANT_ID)
    with (
        patch(f"{_USAGE_LIMITS}.is_tenant_on_trial_strict", return_value=True),
        patch(f"{_BILLING}.DEV_MODE", False),
        patch(
            f"{_BILLING}.attempt_seat_billing_increase",
            side_effect=ConnectionError("stripe is down"),
        ) as stripe_write,
    ):
        accept_user_invite(email, TENANT_ID)

    stripe_write.assert_called_once_with(TENANT_ID, seats_before + 1)
    assert _is_active(email)


def test_approving_a_join_request_bills_the_seat(
    emails: list[str], billing: MagicMock
) -> None:
    email = _invited_from_another_workspace(emails, with_user=True)
    seats_before = get_tenant_count(TENANT_ID)

    with (
        patch(f"{_CATALOG}.get_pending_users", return_value=[]),
        patch(f"{_CATALOG}.get_invited_users", return_value=[email]),
    ):
        approve_user_invite(email, TENANT_ID)

    billing.assert_called_once_with(TENANT_ID, seats_before + 1)
    assert _is_active(email)
    assert not _is_active(email, OTHER_TENANT_ID)


# --- the invitation that a sign-in accepts ---


def test_resolving_the_workspace_of_an_address_accepts_nothing(
    emails: list[str], billing: MagicMock
) -> None:
    """A sign-in resolves the workspace before it checks the password."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=False)
    _add_user(email)

    assert get_tenant_id_for_email(email) == TENANT_ID

    assert not _is_active(email)
    billing.assert_not_called()


def test_a_sign_in_accepts_the_only_invitation_and_bills_it_once(
    emails: list[str], billing: MagicMock
) -> None:
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=False)
    _add_user(email)
    seats_before = get_tenant_count(TENANT_ID)

    assert accept_sole_invitation(email, TENANT_ID)
    # The next sign-in finds a member.
    assert accept_sole_invitation(email, TENANT_ID)

    billing.assert_called_once_with(TENANT_ID, seats_before + 1)
    assert _is_active(email)


@pytest.mark.parametrize("other_row_is_active", [True, False])
def test_a_sign_in_accepts_nothing_when_the_address_has_another_row(
    emails: list[str], billing: MagicMock, other_row_is_active: bool
) -> None:
    """A membership elsewhere, or a second invitation, takes a choice that
    the sign-in does not make."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=False)
    _add_row(email, THIRD_TENANT_ID, active=other_row_is_active)
    _add_user(email)

    assert not accept_sole_invitation(email, TENANT_ID)

    assert not _is_active(email)
    billing.assert_not_called()


def test_a_sign_in_that_cannot_bill_the_seat_stays_invited(
    emails: list[str], billing: MagicMock
) -> None:
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=False)
    _add_user(email)
    billing.side_effect = OnyxError(OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "declined")

    with pytest.raises(OnyxError):
        accept_sole_invitation(email, TENANT_ID)

    assert not _is_active(email)


# --- inviting, and removing an invitation ---


def test_an_invite_holds_no_seat_and_bills_nothing(
    emails: list[str], billing: MagicMock
) -> None:
    first, second, third = (_new_email(emails) for _ in range(3))
    seats_before = get_tenant_count(TENANT_ID)
    billing.side_effect = OnyxError(OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "declined")

    add_users_to_tenant([first], TENANT_ID)
    add_users_to_tenant([second, third], TENANT_ID)

    billing.assert_not_called()
    assert _is_active(first) and _is_active(second) and _is_active(third)
    assert get_tenant_count(TENANT_ID) == seats_before


def test_an_invite_then_the_sign_up_bills_one_seat(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    _add_member(emails)
    email = _new_email(emails)
    seats_before = get_tenant_count(TENANT_ID)

    add_users_to_tenant([email], TENANT_ID)
    billing.assert_not_called()
    _sign_up(db_session, email)

    billing.assert_called_once_with(TENANT_ID, seats_before + 1)
    assert get_tenant_count(TENANT_ID) == seats_before + 1


def test_a_sign_up_that_cannot_be_billed_adds_no_user(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    _add_member(emails)
    email = _new_email(emails)
    add_users_to_tenant([email], TENANT_ID)
    seats_before = get_tenant_count(TENANT_ID)
    billing.side_effect = OnyxError(OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "declined")

    with pytest.raises(OnyxError):
        _sign_up(db_session, email)
    db_session.rollback()

    assert _is_active(email)
    assert get_tenant_count(TENANT_ID) == seats_before
    assert _seat_lock_is_free()


def test_an_invite_of_someone_in_another_workspace_bills_at_acceptance(
    emails: list[str], billing: MagicMock
) -> None:
    email = _new_email(emails)
    _add_row(email, OTHER_TENANT_ID, active=True)
    seats_before = get_tenant_count(TENANT_ID)

    add_users_to_tenant([email], TENANT_ID)
    billing.assert_not_called()
    assert get_tenant_count(TENANT_ID) == seats_before

    accept_user_invite(email, TENANT_ID)
    billing.assert_called_once_with(TENANT_ID, seats_before + 1)


def test_a_first_row_for_someone_with_a_user_here_bills_the_seat(
    emails: list[str], billing: MagicMock
) -> None:
    """A pinned SSO login adds the user first, and the row makes them a
    member."""
    email = _new_email(emails)
    _add_user(email)
    seats_before = get_tenant_count(TENANT_ID)

    ensure_tenant_membership(email, TENANT_ID, "oidc", "subject-1")

    billing.assert_called_once_with(TENANT_ID, seats_before + 1)
    assert get_tenant_count(TENANT_ID) == seats_before + 1


def test_a_first_row_that_cannot_be_billed_is_not_added(
    emails: list[str], billing: MagicMock
) -> None:
    email = _new_email(emails)
    _add_user(email)
    billing.side_effect = OnyxError(OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "declined")

    with pytest.raises(OnyxError):
        ensure_tenant_membership(email, TENANT_ID, "oidc", "subject-1")

    assert _row(email) is None


def test_a_login_of_a_member_takes_no_seat_lock(
    emails: list[str], billing: MagicMock
) -> None:
    """Every pinned SSO login gets here, and a seat write of the workspace
    can hold the lock for as long as Stripe takes."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    _add_user(email)

    with get_catalog_session() as holder:
        holder.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": seat_lock_id_for_tenant(TENANT_ID)},
        )
        ensure_tenant_membership(email, TENANT_ID, "oidc", "subject-1")

    billing.assert_not_called()


@pytest.mark.parametrize("row_is_active", [True, False])
def test_removing_an_invitation_writes_nothing_to_stripe(
    emails: list[str], row_is_active: bool
) -> None:
    email = _new_email(emails)
    if not row_is_active:
        _add_row(email, OTHER_TENANT_ID, active=True)
    _add_row(email, TENANT_ID, active=row_is_active)

    with patch(f"{_BILLING}.fetch_tenant_stripe_information") as stripe_read:
        remove_invited_user_from_tenant(email, TENANT_ID)

    stripe_read.assert_not_called()
    assert _row(email) is None


def test_removing_an_invitation_keeps_a_member_who_signed_up(
    emails: list[str],
) -> None:
    """The admin's list of invitations can be older than the sign-up."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    _add_user(email)

    remove_invited_user_from_tenant(email, TENANT_ID)

    assert _is_active(email)


def test_an_invite_returns_the_addresses_it_added(
    emails: list[str], billing: MagicMock
) -> None:
    del billing
    known, new = _new_email(emails), _new_email(emails)
    _add_row(known, TENANT_ID, active=True)

    assert add_users_to_tenant([known, new.upper()], TENANT_ID) == [new]


def test_the_first_member_of_a_new_tenant_is_billed_nothing(
    emails: list[str],
) -> None:
    """The control plane does not know the tenant yet, so its billing cannot
    be read."""
    email = _new_email(emails)
    with patch(f"{_USAGE_LIMITS}.is_tenant_on_trial_strict") as is_on_trial:
        add_users_to_tenant([email], TENANT_ID, is_new_tenant=True)

    is_on_trial.assert_not_called()
    assert _is_active(email)


# --- a member who is deactivated ---


def test_deactivating_a_member_gives_its_seat_back_under_the_lock(
    db_session: Session, emails: list[str]
) -> None:
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    _add_user(email)
    seats_before = get_tenant_count(TENANT_ID)

    with patch(f"{_BILLING}.release_seats") as release_seats:
        release_member_seat(db_session, TENANT_ID, email)
        # A second call, for a retried request, finds the lock held.
        release_member_seat(db_session, TENANT_ID, email)

    assert [call.args for call in release_seats.call_args_list] == [
        (TENANT_ID, seats_before, seats_before - 1),
        (TENANT_ID, seats_before, seats_before - 1),
    ]
    assert not _seat_lock_is_free()
    db_session.rollback()
    assert _seat_lock_is_free()


@pytest.mark.parametrize("has_row", [True, False])
def test_deactivating_someone_who_held_no_seat_gives_nothing_back(
    db_session: Session, emails: list[str], has_row: bool
) -> None:
    email = _new_email(emails)
    if has_row:
        _add_row(email, TENANT_ID, active=True)
    _add_user(email, is_active=not has_row)

    with patch(f"{_BILLING}.release_seats") as release_seats:
        release_member_seat(db_session, TENANT_ID, email)
    db_session.rollback()

    release_seats.assert_not_called()


def test_a_scim_deactivation_gives_the_seat_back_before_its_commit(
    emails: list[str],
) -> None:
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    _add_user(email)
    seats_before = get_tenant_count(TENANT_ID)

    with (
        patch(f"{_MEMBERSHIP}.release_seats") as release_seats,
        get_catalog_session() as catalog_session,
        get_session_with_tenant(tenant_id=TENANT_ID) as session,
    ):
        membership = TenantMembership(catalog_session, TENANT_ID)
        session.execute(
            text('UPDATE "user" SET is_active = false WHERE email = :email'),
            {"email": email},
        )
        membership.release_freed_seats(session, user_deactivated=True)
        session.commit()
        membership.commit()

    release_seats.assert_called_once_with(TENANT_ID, seats_before, seats_before - 1)


def test_a_row_that_turns_into_an_invitation_frees_the_seat_of_an_active_user(
    emails: list[str],
) -> None:
    """A SCIM rename onto an address that is active in another workspace
    leaves the row pending. The user stays active and holds no seat."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    _add_user(email)
    seats_before = get_tenant_count(TENANT_ID)

    with (
        patch(f"{_MEMBERSHIP}.release_seats") as release_seats,
        get_catalog_session() as catalog_session,
        get_session_with_tenant(tenant_id=TENANT_ID) as session,
    ):
        membership = TenantMembership(catalog_session, TENANT_ID)
        membership.release_freed_seats(session, user_deactivated=False)
        release_seats.assert_not_called()

        row = catalog_session.get(UserTenantMapping, (email, TENANT_ID))
        assert row is not None
        row.active = False
        membership._rows_changed = True
        membership.release_freed_seats(session, user_deactivated=False)

    release_seats.assert_called_once_with(TENANT_ID, seats_before, seats_before - 1)


def test_a_delete_gives_the_seat_back_only_once_it_is_staged(
    db_session: Session, emails: list[str]
) -> None:
    """Leaving a team can be refused after the seat lock is taken. The seat
    goes back from what the session has written, and a refused delete has
    written nothing."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    _add_user(email)
    seats_before = get_tenant_count(TENANT_ID)

    with patch(f"{_BILLING}.release_seats") as release_seats:
        hold_seat_lock(db_session, TENANT_ID)
        release_freed_seats(db_session, TENANT_ID)
        release_seats.assert_not_called()

        db_session.execute(delete(User).where(User.email == email))  # ty: ignore[invalid-argument-type]
        release_freed_seats(db_session, TENANT_ID)

    release_seats.assert_called_once_with(TENANT_ID, seats_before, seats_before - 1)
    db_session.rollback()
    assert _seat_lock_is_free()


def test_two_sign_ups_on_one_event_loop_do_not_stall_each_other(
    emails: list[str], billing: MagicMock
) -> None:
    """The second sign-up waits for the seat lock that the first one holds
    until its commit. On the event loop that wait would stop the first one
    from ever committing."""
    _add_member(emails)
    seats_before = get_tenant_count(TENANT_ID)
    first, second = _new_email(emails), _new_email(emails)
    add_users_to_tenant([first, second], TENANT_ID)

    async def sign_up(email: str, has_the_seat: asyncio.Event | None) -> None:
        async with get_async_session_context_manager(TENANT_ID) as session:
            await _take_new_user_seat(session)
            if has_the_seat is not None:
                has_the_seat.set()
                # The other sign-up reaches the lock while this one is open.
                await asyncio.sleep(
                    0.5
                )  # test-flakes: allow the lock wait has no event to await
            session.add(
                User(
                    email=email,
                    hashed_password="unused",
                    account_type=AccountType.STANDARD,
                    is_verified=True,
                )
            )
            await session.commit()

    async def both() -> None:
        has_the_seat = asyncio.Event()
        first_sign_up = asyncio.create_task(sign_up(first, has_the_seat))
        await has_the_seat.wait()
        await asyncio.wait_for(
            asyncio.gather(first_sign_up, sign_up(second, None)), timeout=8
        )

    with (
        patch("onyx.auth.users.MULTI_TENANT", True),
        patch("onyx.auth.users.get_current_tenant_id", return_value=TENANT_ID),
    ):
        asyncio.run(both())

    assert [call.args for call in billing.call_args_list] == [
        (TENANT_ID, seats_before + 1),
        (TENANT_ID, seats_before + 2),
    ]
    assert _seat_lock_is_free()


# --- one seat lock, on the catalog ---


def test_a_second_reactivation_of_one_user_bills_nothing(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    """Two admins reactivate one user. The second one gets the seat lock
    after the first one committed."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    _add_user(email, is_active=False)
    seats_before = get_tenant_count(TENANT_ID)

    bill_reactivated_seat(db_session, TENANT_ID, email)
    db_session.execute(
        text('UPDATE "user" SET is_active = true WHERE email = :email'),
        {"email": email},
    )
    db_session.commit()
    bill_reactivated_seat(db_session, TENANT_ID, email)
    db_session.rollback()

    billing.assert_called_once_with(TENANT_ID, seats_before + 1)


def test_reactivating_a_user_with_no_membership_row_bills_nothing(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    email = _new_email(emails)
    _add_user(email, is_active=False)

    bill_reactivated_seat(db_session, TENANT_ID, email)
    db_session.rollback()

    billing.assert_not_called()


def test_a_reactivation_holds_the_catalog_seat_lock_until_its_commit(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    """Invites and SCIM lock on a catalog session. The tenant's own database
    can be another one, and a lock on the request's session there would not
    exclude them."""
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    _add_user(email, is_active=False)
    seats_before = get_tenant_count(TENANT_ID)

    with patch(f"{_LICENSE}.get_catalog_engine", wraps=get_catalog_engine) as engine:
        bill_reactivated_seat(db_session, TENANT_ID, email)

    engine.assert_called_once_with()
    billing.assert_called_once_with(TENANT_ID, seats_before + 1)
    own_advisory_locks = db_session.scalar(
        text(
            "SELECT count(*) FROM pg_locks "
            "WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
        )
    )
    assert own_advisory_locks == 0
    assert not _seat_lock_is_free()

    with db_session.begin_nested():
        db_session.execute(text("SELECT 1"))
    # A savepoint ends inside the transaction that the write belongs to.
    assert not _seat_lock_is_free()

    db_session.commit()
    assert _seat_lock_is_free()


def test_a_rolled_back_user_write_releases_the_seat_lock(
    db_session: Session, emails: list[str], billing: MagicMock
) -> None:
    del billing
    email = _new_email(emails)
    _add_row(email, TENANT_ID, active=True)
    _add_user(email, is_active=False)

    bill_reactivated_seat(db_session, TENANT_ID, email)
    bill_reactivated_seat(db_session, TENANT_ID, email)
    assert not _seat_lock_is_free()

    db_session.rollback()
    assert _seat_lock_is_free()


def test_a_reactivation_and_a_scim_create_at_once_bill_both_seats(
    emails: list[str], billing: MagicMock
) -> None:
    """Each counts the seats under the lock, so the second one counts the
    first. With two locks they would both bill the same quantity."""
    returning, provisioned = _new_email(emails), _new_email(emails)
    _add_row(returning, TENANT_ID, active=True)
    _add_user(returning, is_active=False)
    seats_before = get_tenant_count(TENANT_ID)
    reactivation_holds_the_lock, scim_is_waiting = Event(), Event()

    def reactivate() -> None:
        with (
            patch(f"{_CATALOG}.MULTI_TENANT", True),
            get_session_with_tenant(tenant_id=TENANT_ID) as session,
        ):
            bill_reactivated_seat(session, TENANT_ID, returning)
            reactivation_holds_the_lock.set()
            assert scim_is_waiting.wait(timeout=10)
            session.execute(
                text('UPDATE "user" SET is_active = true WHERE email = :email'),
                {"email": returning},
            )
            session.commit()

    def scim_create() -> None:
        with (
            get_catalog_session() as catalog_session,
            get_session_with_tenant(tenant_id=TENANT_ID) as session,
        ):
            membership = TenantMembership(catalog_session, TENANT_ID)
            session.add(
                User(
                    email=provisioned,
                    hashed_password="unused",
                    account_type=AccountType.STANDARD,
                    is_verified=True,
                )
            )
            membership.join(provisioned)
            membership.bill_added_seats(session, user_activated=True)
            session.commit()
            membership.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(reactivate)
        assert reactivation_holds_the_lock.wait(timeout=10)
        second = pool.submit(scim_create)
        _wait_for_a_seat_lock_waiter()
        scim_is_waiting.set()
        first.result(timeout=30)
        second.result(timeout=30)

    assert [call.args for call in billing.call_args_list] == [
        (TENANT_ID, seats_before + 1),
        (TENANT_ID, seats_before + 2),
    ]
    assert get_tenant_count(TENANT_ID) == seats_before + 2
