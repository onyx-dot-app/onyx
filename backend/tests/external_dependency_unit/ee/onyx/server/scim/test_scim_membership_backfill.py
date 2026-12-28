"""The SCIM membership backfill against real Postgres: the rows it adds, the
seats it bills, what a failed tenant keeps, and the rows `--reconcile` moves."""

from collections.abc import Generator
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from scripts import backfill_scim_tenant_membership as backfill
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ee.onyx.db.scim import ScimDAL
from ee.onyx.db.tenant_catalog import TENANT_CATALOG_TABLES
from ee.onyx.db.user_tenant_mapping import get_tenant_count
from ee.onyx.server.scim.models import ScimMappingFields
from ee.onyx.server.tenants.models import (
    BillingInformation,
    SubscriptionStatusResponse,
)
from onyx.auth.invited_users import add_invited_users, get_invited_users
from onyx.configs.constants import KV_USER_STORE_KEY
from onyx.db.engine.shard_registry import get_catalog_engine
from onyx.db.engine.sql_engine import get_catalog_session, get_session_with_tenant
from onyx.db.enums import AccountType
from onyx.db.models import PublicBase, ScimUserMapping, User, UserTenantMapping
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.key_value_store.factory import get_kv_store
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE

# The lane has one schema, so the tenant is the schema the users live in.
TENANT_ID = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
OTHER_TENANT_ID = "tenant_other_workspace"

_MEMBERSHIP = "ee.onyx.server.scim.tenant_membership"
_BILLING = "ee.onyx.server.tenants.billing"
_DOMAIN = "@scim-backfill.test"


def _subscription(status: str = "active") -> BillingInformation:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return BillingInformation(
        stripe_subscription_id="sub_123",
        status=status,
        current_period_start=now,
        current_period_end=now,
        number_of_seats=5,
        cancel_at_period_end=False,
        canceled_at=None,
        trial_start=None,
        trial_end=None,
        seats=5,
        payment_method_enabled=True,
    )


class _Billing:
    def __init__(self, read: MagicMock, bill_seats: MagicMock) -> None:
        self.read = read
        self.bill_seats = bill_seats


@pytest.fixture(autouse=True)
def cloud(db_session: Session) -> Generator[None, None, None]:
    """The catalog tables come from the `schema_private` migrations, which
    this lane does not run."""
    PublicBase.metadata.create_all(
        get_catalog_engine(), tables=list(TENANT_CATALOG_TABLES), checkfirst=True
    )
    invited_before = get_invited_users()
    with patch(f"{_MEMBERSHIP}.MULTI_TENANT", True):
        yield
    get_kv_store().store(KV_USER_STORE_KEY, invited_before)
    with get_catalog_session() as session:
        session.execute(
            delete(UserTenantMapping).where(UserTenantMapping.email.like(f"%{_DOMAIN}"))
        )
        session.commit()
    db_session.rollback()
    test_users = (
        select(User.id)  # ty: ignore[no-matching-overload]
        .where(User.email.like(f"%{_DOMAIN}"))  # ty: ignore[unresolved-attribute]
        .scalar_subquery()
    )
    db_session.execute(
        delete(ScimUserMapping).where(ScimUserMapping.user_id.in_(test_users))
    )
    db_session.execute(delete(User).where(User.email.like(f"%{_DOMAIN}")))  # ty: ignore[unresolved-attribute]
    db_session.commit()


@pytest.fixture
def billing() -> Generator[_Billing, None, None]:
    """A paying tenant with readable billing."""
    with (
        patch(
            "ee.onyx.server.usage_limits.cached_fetch_billing_information",
            return_value=_subscription(),
        ) as read,
        patch(
            f"{_BILLING}.attempt_seat_billing_increase", return_value=(True, None)
        ) as bill_seats,
        patch.object(backfill, "get_stripe_seat_quantity", return_value=5),
    ):
        yield _Billing(read, bill_seats)


def _email() -> str:
    return f"{uuid4().hex[:12]}{_DOMAIN}"


def _scim_user(
    db_session: Session,
    is_active: bool = True,
    prior_emails: list[str] | None = None,
) -> str:
    email = _email()
    user = User(
        email=email,
        hashed_password="unused",
        account_type=AccountType.STANDARD,
        is_active=is_active,
        is_verified=True,
        prior_emails=prior_emails or [],
    )
    db_session.add(user)
    db_session.flush()
    ScimDAL(db_session).create_user_mapping(
        external_id=uuid4().hex,
        user_id=user.id,
        scim_username=email,
        fields=ScimMappingFields(),
    )
    db_session.commit()
    return email


def _add_row(email: str, tenant_id: str, active: bool) -> None:
    with get_catalog_session() as session:
        session.add(UserTenantMapping(email=email, tenant_id=tenant_id, active=active))
        session.commit()


def _row(email: str, tenant_id: str = TENANT_ID) -> UserTenantMapping | None:
    with get_catalog_session() as session:
        return session.get(UserTenantMapping, (email, tenant_id))


def test_adds_a_row_and_bills_each_user_without_one_and_a_second_run_adds_nothing(
    db_session: Session, billing: _Billing
) -> None:
    first, second, already_member = (_scim_user(db_session) for _ in range(3))
    inactive = _scim_user(db_session, is_active=False)
    _add_row(already_member, TENANT_ID, active=True)
    seats_before = get_tenant_count(TENANT_ID)

    result = backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=False)

    assert (result.missing, result.members, result.invitations) == (2, 2, 0)
    billing.bill_seats.assert_called_once_with(TENANT_ID, seats_before + 2)
    for email in (first, second):
        row = _row(email)
        assert row is not None and row.active
    assert _row(inactive) is None

    billing.bill_seats.reset_mock()
    again = backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=False)

    assert not again.has_work()
    billing.bill_seats.assert_not_called()


def test_a_dry_run_changes_nothing_and_waits_for_no_user_row(
    db_session: Session, billing: _Billing
) -> None:
    email = _scim_user(db_session)

    with get_session_with_tenant(tenant_id=TENANT_ID) as other:
        # A SCIM write in flight holds this lock.
        other.execute(
            select(User.id)  # ty: ignore[no-matching-overload]
            .where(User.email == email)
            .with_for_update()
        )
        result = backfill.backfill_tenant(TENANT_ID, dry_run=True, reconcile=False)

    assert result.missing == 1
    # What the tenant pays for now, and the most that a real run sets.
    assert result.stripe_quantity == 5
    assert result.target_quantity == max(5, get_tenant_count(TENANT_ID) + 1)
    assert _row(email) is None
    billing.bill_seats.assert_not_called()


def test_an_address_active_in_another_workspace_gets_an_invitation_and_no_seat(
    db_session: Session, billing: _Billing
) -> None:
    email = _scim_user(db_session)
    _add_row(email, OTHER_TENANT_ID, active=True)

    result = backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=False)

    assert (result.members, result.invitations) == (0, 1)
    row = _row(email)
    assert row is not None and not row.active
    billing.bill_seats.assert_not_called()


@pytest.mark.parametrize(
    "read",
    [
        ConnectionError("control plane down"),
        [SubscriptionStatusResponse(subscribed=False)],
    ],
    ids=["unreadable", "no_subscription"],
)
def test_a_tenant_without_readable_billing_gets_no_rows(
    db_session: Session, billing: _Billing, read: Exception | list[object]
) -> None:
    email = _scim_user(db_session)
    billing.read.side_effect = read

    with pytest.raises(OnyxError):
        backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=False)

    assert _row(email) is None
    billing.bill_seats.assert_not_called()


def test_billing_that_fails_at_the_seat_leaves_no_rows(
    db_session: Session, billing: _Billing
) -> None:
    """The first read passed. The read that decides the seat must not fall
    back to a trial and commit the rows unbilled."""
    email = _scim_user(db_session)
    billing.read.side_effect = [_subscription(), ConnectionError("control plane down")]

    with pytest.raises(OnyxError) as raised:
        backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=False)

    assert raised.value.error_code is OnyxErrorCode.SERVICE_UNAVAILABLE

    assert _row(email) is None
    billing.bill_seats.assert_not_called()


def test_a_declined_payment_leaves_no_rows(
    db_session: Session, billing: _Billing
) -> None:
    email = _scim_user(db_session)
    billing.bill_seats.side_effect = OnyxError(
        OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "declined"
    )

    with pytest.raises(OnyxError):
        backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=False)

    assert _row(email) is None


def test_a_user_deactivated_after_the_read_gets_no_row(
    db_session: Session, billing: _Billing
) -> None:
    email = _scim_user(db_session, is_active=False)

    with patch.object(ScimDAL, "list_active_provisioned_emails", return_value=[email]):
        result = backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=False)

    assert (result.missing, result.members) == (1, 0)
    assert _row(email) is None
    billing.bill_seats.assert_not_called()


def test_reconcile_moves_the_row_a_rename_left_under_the_former_address(
    db_session: Session, billing: _Billing
) -> None:
    former = _email()
    current = _scim_user(db_session, prior_emails=[former])
    _add_row(former, TENANT_ID, active=True)
    seats_before = get_tenant_count(TENANT_ID)

    dry = backfill.backfill_tenant(TENANT_ID, dry_run=True, reconcile=True)
    assert dry.stale == 1
    # The move bills the user's seat, so the preview counts it.
    assert dry.target_quantity == max(5, seats_before + 1)
    assert _row(former) is not None

    result = backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=True)

    assert (result.moved, result.members) == (1, 0)
    assert _row(former) is None
    row = _row(current)
    assert row is not None and row.active
    # No user answered to the former address, so the row held no seat there.
    billing.bill_seats.assert_called_once_with(TENANT_ID, seats_before + 1)
    assert get_tenant_count(TENANT_ID) == seats_before + 1


def test_without_reconcile_a_former_address_row_stays(
    db_session: Session, billing: _Billing
) -> None:
    former = _email()
    current = _scim_user(db_session, prior_emails=[former])
    _add_row(former, TENANT_ID, active=True)
    _add_row(current, TENANT_ID, active=True)

    result = backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=False)

    assert not result.has_work()
    assert _row(former) is not None
    billing.bill_seats.assert_not_called()


def test_reconcile_leaves_a_former_address_that_has_a_pending_invitation(
    db_session: Session, billing: _Billing
) -> None:
    former = _email()
    current = _scim_user(db_session, prior_emails=[former])
    _add_row(former, TENANT_ID, active=True)
    _add_row(current, TENANT_ID, active=True)
    add_invited_users([former])

    result = backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=True)

    assert result.stale == 0
    assert _row(former) is not None
    billing.bill_seats.assert_not_called()


@pytest.mark.usefixtures("billing")
def test_reconcile_leaves_a_former_address_that_another_user_holds(
    db_session: Session,
) -> None:
    holder = _scim_user(db_session)
    current = _scim_user(db_session, prior_emails=[holder])
    _add_row(holder, TENANT_ID, active=True)
    _add_row(current, TENANT_ID, active=True)

    result = backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=True)

    assert result.stale == 0
    row = _row(holder)
    assert row is not None and row.active


@pytest.mark.parametrize("tenant_id", ["", "   "])
def test_an_empty_tenant_id_is_refused_before_any_tenant_is_read(
    tenant_id: str,
) -> None:
    """An unset shell variable must not turn one tenant into every tenant."""
    with (
        patch.object(backfill, "MULTI_TENANT", True),
        patch.object(backfill, "get_all_tenant_ids") as all_tenant_ids,
        patch.object(backfill, "run") as run,
        patch("sys.argv", ["backfill", "--tenant-id", tenant_id]),
        pytest.raises(SystemExit) as exited,
    ):
        backfill.main()

    assert exited.value.code == 2
    all_tenant_ids.assert_not_called()
    run.assert_not_called()


def test_an_unknown_tenant_id_is_refused() -> None:
    with (
        patch.object(backfill, "MULTI_TENANT", True),
        patch.object(backfill, "SqlEngine"),
        patch.object(backfill, "global_version"),
        patch.object(backfill, "get_all_tenant_ids", return_value=[TENANT_ID]),
        patch.object(backfill, "run") as run,
        patch("sys.argv", ["backfill", "--tenant-id", "tenant_typo"]),
        pytest.raises(SystemExit),
    ):
        backfill.main()

    run.assert_not_called()


def test_a_failed_tenant_does_not_stop_the_run() -> None:
    def backfill_tenant(
        tenant_id: str, _dry_run: bool, _reconcile: bool
    ) -> backfill.TenantBackfill:
        if tenant_id == "tenant_bad":
            raise RuntimeError("no subscription on record")
        return backfill.TenantBackfill(missing=1, members=1)

    with patch.object(backfill, "backfill_tenant", side_effect=backfill_tenant) as ran:
        failed = backfill.run(
            ["tenant_bad", "tenant_good"], dry_run=False, reconcile=False
        )

    assert failed == ["tenant_bad"]
    assert ran.call_count == 2


def test_a_tenant_is_backfilled_in_batches(
    db_session: Session, billing: _Billing
) -> None:
    emails = [_scim_user(db_session) for _ in range(5)]
    seats_before = get_tenant_count(TENANT_ID)

    with patch.object(backfill, "_BATCH_SIZE", 2):
        result = backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=False)

    assert (result.missing, result.members) == (5, 5)
    assert [call.args[1] for call in billing.bill_seats.call_args_list] == [
        seats_before + 2,
        seats_before + 4,
        seats_before + 5,
    ]
    assert all(_row(email) is not None for email in emails)


def test_reconcile_plans_again_under_the_seat_lock(
    db_session: Session, billing: _Billing
) -> None:
    """A SCIM write provisions a new user at the former address after the
    first read. The row is that user's now and must stay."""
    former = _email()
    current = _scim_user(db_session, prior_emails=[former])
    _add_row(former, TENANT_ID, active=True)
    _add_row(current, TENANT_ID, active=True)
    first_plan = backfill._plan

    def plan_then_claim(dal: ScimDAL, tenant_id: str, reconcile: bool) -> object:
        plan = first_plan(dal, tenant_id, reconcile)
        if not claimed:
            claimed.append(True)
            with get_session_with_tenant(tenant_id=TENANT_ID) as other:
                other.add(
                    User(
                        email=former,
                        hashed_password="unused",
                        account_type=AccountType.STANDARD,
                        is_active=True,
                        is_verified=True,
                    )
                )
                other.commit()
        return plan

    claimed: list[bool] = []
    with patch.object(backfill, "_plan", side_effect=plan_then_claim):
        result = backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=True)

    assert (result.stale, result.moved) == (1, 0)
    row = _row(former)
    assert row is not None and row.active
    billing.bill_seats.assert_not_called()


def test_reconcile_in_small_batches_gives_no_user_a_second_row(
    db_session: Session, billing: _Billing
) -> None:
    """Each batch moves one row. A user whose move waits for a later batch
    must not get a new row first: the move would then find two rows for one
    user."""
    for _ in range(3):
        former = _email()
        _scim_user(db_session, prior_emails=[former])
        _add_row(former, TENANT_ID, active=True)
    seats_before = get_tenant_count(TENANT_ID)

    with patch.object(backfill, "_BATCH_SIZE", 1):
        result = backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=True)

    assert (result.moved, result.members) == (3, 0)
    assert [call.args for call in billing.bill_seats.call_args_list] == [
        (TENANT_ID, seats_before + 1),
        (TENANT_ID, seats_before + 2),
        (TENANT_ID, seats_before + 3),
    ]
    assert get_tenant_count(TENANT_ID) == seats_before + 3


def test_without_reconcile_a_renamed_user_gets_no_second_row(
    db_session: Session, billing: _Billing
) -> None:
    """The user's row is still under its former address and holds its seat.
    A row under the current address would hold a second one."""
    former = _email()
    current = _scim_user(db_session, prior_emails=[former])
    _add_row(former, TENANT_ID, active=True)

    result = backfill.backfill_tenant(TENANT_ID, dry_run=False, reconcile=False)

    assert not result.has_work()
    assert _row(current) is None
    billing.bill_seats.assert_not_called()
