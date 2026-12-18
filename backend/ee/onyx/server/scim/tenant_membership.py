"""The catalog side of a SCIM user write on cloud."""

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy.orm import Session

from ee.onyx.db.license import acquire_seat_lock
from ee.onyx.db.user_tenant_mapping import (
    count_tenant_seats,
    get_tenant_count,
    join_tenant__no_commit,
)
from ee.onyx.server.tenants.billing import bill_seats
from ee.onyx.server.usage_limits import is_tenant_on_trial_strict
from onyx.db.engine.sql_engine import get_catalog_session
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT
from shared_configs.contextvars import (
    CURRENT_TENANT_ID_CONTEXTVAR,
    get_current_tenant_id,
)

logger = setup_logger()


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
        if catalog_session is not None:
            acquire_seat_lock(catalog_session, tenant_id)

    def join(self, email: str) -> None:
        if self._catalog_session is None:
            return
        join_tenant__no_commit(self._catalog_session, email, self._tenant_id)

    def bill_added_seats(self, tenant_session: Session) -> None:
        """Bill the seats that the request adds, counted from what both
        transactions have written. Call it after the last write that can fail
        and before the tenant commit. Raises ``OnyxError`` when the seats
        cannot be billed."""
        if self._catalog_session is None:
            return
        tenant_session.flush()
        seats_before = get_tenant_count(self._tenant_id)
        seats_after = count_tenant_seats(
            self._catalog_session, tenant_session, self._tenant_id
        )
        if seats_after <= seats_before:
            return
        if is_tenant_on_trial_strict(self._tenant_id):
            return
        bill_seats(self._tenant_id, seats_after)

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
