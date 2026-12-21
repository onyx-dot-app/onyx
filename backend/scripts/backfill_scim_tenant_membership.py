"""Give SCIM-provisioned users on cloud the workspace membership they lack.

A user without a row in `public.user_tenant_mapping` cannot sign in by address
and is not billed. This script adds the row for each active SCIM-managed user
that has none. An address that is active in another workspace gets a pending
invitation and no seat.

The rows of one tenant are added in batches. Each batch is one catalog
transaction that holds the tenant's seat lock, and before it commits the
script bills the seats that the new rows add in Stripe. A trial is charged
nothing, and its Stripe quantity follows. A pending invitation holds no seat,
so the rows of people who were invited and never signed up add nothing.
A second run adds nothing, because an address that has a row is skipped.

A dry run prints, for each tenant with work, the Stripe seat quantity now and
the highest quantity that a real run can set.

A tenant fails and gets no more rows when its billing cannot be read, it has
no subscription, its payment is declined or Stripe rejects the subscription.
The script prints each failed tenant, goes on to the next one and exits with
code 1.

A dry run locks nothing. A real run locks the user rows of the users it adds,
so a SCIM rename, deactivation or delete of them waits and then sees the row.

`--reconcile` also repairs rows that a rename left under the user's former
address. That happens when an API server from before the membership sync
renames a user during a rolling deploy. Run it after the old pods are gone.
It moves a row only when no user holds the former address and the address has
no pending invitation, and it skips a row that links another identity.

Must be run from inside an API server pod of a multi-tenant deployment.

Usage:
    python -m scripts.backfill_scim_tenant_membership --dry-run
    python -m scripts.backfill_scim_tenant_membership
    python -m scripts.backfill_scim_tenant_membership --tenant-id <tenant_id>
    python -m scripts.backfill_scim_tenant_membership --reconcile --dry-run
"""

import argparse
import os
import sys

parent_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(parent_dir)

from pydantic import BaseModel  # noqa: E402

from ee.onyx.db.scim import ScimDAL  # noqa: E402
from ee.onyx.db.user_tenant_mapping import (  # noqa: E402
    get_tenant_count,
    get_tenant_mapping_emails,
)
from ee.onyx.server.scim.tenant_membership import tenant_membership  # noqa: E402
from ee.onyx.server.tenants.billing import get_stripe_seat_quantity  # noqa: E402
from ee.onyx.server.usage_limits import is_tenant_on_trial_strict  # noqa: E402
from onyx.auth.invited_users import get_invited_users  # noqa: E402
from onyx.db.engine.sql_engine import (  # noqa: E402
    SqlEngine,
    get_session_with_tenant,
)
from onyx.db.engine.tenant_utils import get_all_tenant_ids  # noqa: E402
from onyx.error_handling.exceptions import OnyxError  # noqa: E402
from onyx.utils.variable_functionality import global_version  # noqa: E402
from shared_configs.configs import MULTI_TENANT  # noqa: E402
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR  # noqa: E402


class TenantBackfill(BaseModel):
    missing: int = 0
    members: int = 0
    invitations: int = 0
    stale: int = 0
    moved: int = 0
    skipped: int = 0
    # Set by a dry run. The target counts every missing user as a member and
    # every moved row as a new seat, so it is the most that a real run bills.
    stripe_quantity: int | None = None
    target_quantity: int | None = None

    def has_work(self) -> bool:
        return bool(self.missing or self.stale)


# Rows per catalog transaction. The seat lock is held for one batch, and other
# seat writes wait at most 10 seconds for it.
_BATCH_SIZE = 200


class _StaleRow(BaseModel):
    former_email: str
    current_email: str
    oauth_identities: list[tuple[str, str]]


class _Plan(BaseModel):
    missing_emails: set[str]
    stale_rows: list[_StaleRow]


def _find_stale_rows(dal: ScimDAL, mapped_emails: set[str]) -> list[_StaleRow]:
    """Rows under an address that a SCIM-managed user was renamed away from.
    A row that a user or a pending invitation still answers to is left alone."""
    renamed_users = dal.list_provisioned_users_with_prior_emails()
    if not renamed_users:
        return []
    invited = {email.lower() for email in get_invited_users()}
    stale_rows: list[_StaleRow] = []
    for user in renamed_users:
        for former_email in {email.lower() for email in user.prior_emails}:
            if former_email not in mapped_emails or former_email in invited:
                continue
            if dal.get_user_by_email(former_email) is not None:
                continue
            stale_rows.append(
                _StaleRow(
                    former_email=former_email,
                    current_email=user.email.lower(),
                    oauth_identities=[
                        (account.oauth_name, account.account_id)
                        for account in user.oauth_accounts
                    ],
                )
            )
    return stale_rows


def _plan(dal: ScimDAL, tenant_id: str, reconcile: bool) -> _Plan:
    emails = {email.lower() for email in dal.list_active_provisioned_emails()}
    if not emails and not reconcile:
        return _Plan(missing_emails=set(), stale_rows=[])
    mapped_emails = get_tenant_mapping_emails(tenant_id, include_inactive=True)
    stale_rows = _find_stale_rows(dal, mapped_emails)
    missing_emails = emails - mapped_emails
    if not reconcile:
        # A renamed user has its row under its former address. A second row
        # would be in the way of the move, so its row waits for `--reconcile`.
        missing_emails -= {stale_row.current_email for stale_row in stale_rows}
        stale_rows = []
    return _Plan(missing_emails=missing_emails, stale_rows=stale_rows)


def _apply_batch(
    dal: ScimDAL,
    tenant_id: str,
    reconcile: bool,
    result: TenantBackfill,
    skipped_emails: set[str],
) -> bool:
    """Add and move up to ``_BATCH_SIZE`` rows in one catalog transaction.
    Returns whether rows are left for another batch."""
    with tenant_membership(tenant_id) as membership:
        # The plan from before the seat lock can be stale: a SCIM write may
        # have claimed a former address or renamed a user since. Every SCIM
        # write takes the lock, so this plan holds until the commit.
        dal.session.expire_all()
        plan = _plan(dal, tenant_id, reconcile)

        # Before the joins, so a renamed user keeps its row and gets no second one.
        movable_rows = [
            stale_row
            for stale_row in plan.stale_rows
            if stale_row.former_email not in skipped_emails
        ]
        for stale_row in movable_rows[:_BATCH_SIZE]:
            try:
                moved = membership.move(
                    stale_row.former_email,
                    stale_row.current_email,
                    stale_row.oauth_identities,
                )
            except OnyxError as e:
                print(f"    skipped the row of a former address: {e.detail}")
                skipped_emails.add(stale_row.former_email)
                result.skipped += 1
                continue
            if moved:
                result.moved += 1

        # A user whose row waits for a later batch under its former address
        # gets no second row now, which would be in the way of the move.
        waiting_for_a_move = {
            stale_row.current_email for stale_row in movable_rows[_BATCH_SIZE:]
        }
        missing_emails = sorted(plan.missing_emails - waiting_for_a_move)[:_BATCH_SIZE]
        # A user that left or was renamed since the read gets no row.
        for email in sorted(dal.lock_active_provisioned_emails(missing_emails)):
            is_member = membership.join(email)
            if is_member is None:
                continue
            if is_member:
                result.members += 1
            else:
                result.invitations += 1

        membership.bill_added_seats(dal.session, user_activated=False)
        membership.commit()
    # Ends the tenant transaction, which releases the user row locks.
    dal.commit()
    return len(movable_rows) > _BATCH_SIZE or len(plan.missing_emails) > _BATCH_SIZE


def backfill_tenant(tenant_id: str, dry_run: bool, reconcile: bool) -> TenantBackfill:
    # The invited-users store reads the tenant from the context.
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        with get_session_with_tenant(tenant_id=tenant_id) as tenant_session:
            return _backfill_tenant(
                ScimDAL(tenant_session), tenant_id, dry_run, reconcile
            )
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


def _backfill_tenant(
    dal: ScimDAL, tenant_id: str, dry_run: bool, reconcile: bool
) -> TenantBackfill:
    plan = _plan(dal, tenant_id, reconcile)
    result = TenantBackfill(
        missing=len(plan.missing_emails), stale=len(plan.stale_rows)
    )
    if not result.has_work():
        return result

    # Raises when billing cannot be read or the tenant has no subscription,
    # so a dry run reports the tenant that a real run would fail.
    is_tenant_on_trial_strict(tenant_id)
    if dry_run:
        result.stripe_quantity = get_stripe_seat_quantity(tenant_id)
        result.target_quantity = max(
            result.stripe_quantity or 0,
            get_tenant_count(tenant_id) + result.missing + result.stale,
        )
        return result

    skipped_emails: set[str] = set()
    # Bounded by the first plan, so rows that keep arriving cannot hold the
    # script on one tenant.
    for _ in range(result.missing // _BATCH_SIZE + result.stale // _BATCH_SIZE + 1):
        if not _apply_batch(dal, tenant_id, reconcile, result, skipped_emails):
            break
    return result


def run(tenant_ids: list[str], dry_run: bool, reconcile: bool) -> list[str]:
    """Returns the tenants that failed."""
    total = TenantBackfill()
    failed_tenant_ids: list[str] = []
    for tenant_id in tenant_ids:
        try:
            result = backfill_tenant(tenant_id, dry_run, reconcile)
        except Exception as e:
            print(f"  {tenant_id}: ERROR: {e}")
            failed_tenant_ids.append(tenant_id)
            continue
        if not result.has_work():
            continue
        total.missing += result.missing
        total.stale += result.stale
        total.members += result.members
        total.invitations += result.invitations
        total.moved += result.moved
        total.skipped += result.skipped
        if dry_run:
            print(
                f"  {tenant_id}: {result.missing} user(s) without a row, "
                f"{result.stale} row(s) under a former address, Stripe seat "
                f"quantity {result.stripe_quantity} now and at most "
                f"{result.target_quantity} after"
            )
            continue
        print(
            f"  {tenant_id}: {result.members} added as members, "
            f"{result.invitations} left as invitations, {result.moved} row(s) "
            f"moved, {result.skipped} skipped"
        )

    if dry_run:
        print(f"\nUsers without a row: {total.missing}")
        print(f"Rows under a former address: {total.stale}")
        print("Dry run: no rows changed and no seats billed.")
        return failed_tenant_ids

    print(f"\nAdded as members: {total.members}")
    print(f"Left as invitations (active in another workspace): {total.invitations}")
    print(f"Rows moved to the current address: {total.moved}")
    print(f"Rows skipped (linked to another identity): {total.skipped}")
    return failed_tenant_ids


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill tenant membership for SCIM-provisioned users"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Count the users and change nothing"
    )
    parser.add_argument(
        "--tenant-id", default=None, help="Target one tenant. Omit for all tenants."
    )
    parser.add_argument(
        "--reconcile",
        action="store_true",
        help="Also move rows left under a renamed user's former address",
    )
    args = parser.parse_args()

    if not MULTI_TENANT:
        print("Nothing to do: tenant membership exists only on multi-tenant.")
        return
    # An empty value, as from an unset shell variable, must not mean every tenant.
    if args.tenant_id is not None and not args.tenant_id.strip():
        parser.error("--tenant-id must not be empty")

    global_version.set_ee()
    SqlEngine.init_engine(pool_size=5, max_overflow=2)

    tenant_ids = get_all_tenant_ids()
    if args.tenant_id is not None:
        if args.tenant_id not in tenant_ids:
            parser.error(f"unknown tenant: {args.tenant_id}")
        tenant_ids = [args.tenant_id]
    print(f"Targeting {len(tenant_ids)} tenant(s)")

    failed_tenant_ids = run(tenant_ids, args.dry_run, args.reconcile)
    if failed_tenant_ids:
        print(f"\nFAILED tenants ({len(failed_tenant_ids)}): {failed_tenant_ids}")
        sys.exit(1)


if __name__ == "__main__":
    main()
