"""The catalog side of a seat write on cloud: the tenant's rows, its seat
lock, and the Stripe quantity that follows them."""

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy.orm import Session

from ee.onyx.db.license import acquire_seat_lock
from ee.onyx.db.user_tenant_mapping import (
    count_tenant_seats,
    get_seat_count,
    join_tenant__no_commit,
)
from ee.onyx.server.tenants.billing import bill_seats, release_seats
from ee.onyx.server.usage_limits import is_tenant_on_trial_strict
from onyx.db.engine.sql_engine import get_catalog_session, get_session_with_tenant
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT
from shared_configs.contextvars import (
    CURRENT_TENANT_ID_CONTEXTVAR,
    get_current_tenant_id,
)

logger = setup_logger()


def _bill_seats_added(
    catalog_session: Session, tenant_session: Session, tenant_id: str
) -> None:
    """Bill the seats that the two transactions add to what is committed. The
    caller holds the tenant's seat lock on ``catalog_session``."""
    seats_before = get_seat_count(tenant_id)
    seats_after = count_tenant_seats(catalog_session, tenant_session, tenant_id)
    if seats_after <= seats_before:
        return
    if is_tenant_on_trial_strict(tenant_id):
        return
    bill_seats(tenant_id, seats_after)


def bill_seats_added_by_rows(catalog_session: Session, tenant_id: str) -> None:
    """Bill the seats that ``catalog_session``'s row changes add, for a request
    that writes nothing in the tenant. The caller holds the tenant's seat lock
    on that session and commits after this returns.

    Raises ``OnyxError`` when the seats cannot be billed. A trial is billed
    nothing."""
    catalog_session.flush()
    with get_session_with_tenant(tenant_id=tenant_id) as tenant_session:
        _bill_seats_added(catalog_session, tenant_session, tenant_id)


def release_seats_freed_by_rows(catalog_session: Session, tenant_id: str) -> None:
    """Give back the seats that ``catalog_session``'s row changes free. The
    caller holds the tenant's seat lock on that session and commits after this
    returns. Raises when Stripe cannot be reached."""
    catalog_session.flush()
    seats_before = get_seat_count(tenant_id)
    with get_session_with_tenant(tenant_id=tenant_id) as tenant_session:
        seats_after = count_tenant_seats(catalog_session, tenant_session, tenant_id)
    if seats_after < seats_before:
        release_seats(tenant_id, seats_before, seats_after)


class TenantMembership:
    """One request's writes to the tenant's rows in the catalog.

    The catalog is a different database from the tenant's, so the two commit
    apart. This keeps one catalog transaction, with the tenant's seat lock,
    open until the tenant commit has landed. A concurrent invite then counts
    the whole request or none of it, and a request that fails leaves no row
    behind. Does nothing on a single-tenant deployment, which has no catalog.
    """

    def __init__(self, catalog_session: Session | None, tenant_id: str) -> None:
        self._catalog_session = catalog_session
        self._tenant_id = tenant_id
        self._rows_changed = False
        if catalog_session is not None:
            acquire_seat_lock(catalog_session, tenant_id)

    def join(self, email: str) -> bool | None:
        """Returns whether the new row is active, or None when the address
        already had a row."""
        if self._catalog_session is None:
            return None
        active = join_tenant__no_commit(self._catalog_session, email, self._tenant_id)
        if active is not None:
            self._rows_changed = True
        return active

    def bill_added_seats(self, tenant_session: Session, user_activated: bool) -> None:
        """Bill the seats that the request adds, counted from what both
        transactions have written. ``user_activated`` says that the request
        made a user active. A request that did neither that nor change a row
        adds no seat and is not counted.

        Call it after the validation that can reject the request and before
        the tenant commit. Raises ``OnyxError`` when the seats cannot be
        billed. A request that fails after this call keeps the Stripe
        quantity, which the next seat then uses."""
        if self._catalog_session is None:
            return
        if not (user_activated or self._rows_changed):
            return
        tenant_session.flush()
        _bill_seats_added(self._catalog_session, tenant_session, self._tenant_id)

    def commit(self) -> None:
        """Call it after the tenant commit."""
        if self._catalog_session is None:
            return
        try:
            self._catalog_session.commit()
        except Exception:
            logger.exception(
                "The tenant commit landed and the catalog commit did not: tenant=%s",
                self._tenant_id,
            )
            raise


@contextmanager
def tenant_membership() -> Generator[TenantMembership, None, None]:
    tenant_id = get_current_tenant_id()
    if not MULTI_TENANT:
        yield TenantMembership(None, tenant_id)
        return
    with get_catalog_session() as catalog_session:
        # get_catalog_session points the context at the catalog schema, and
        # the request's own queries still need the tenant.
        token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
        try:
            yield TenantMembership(catalog_session, tenant_id)
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
