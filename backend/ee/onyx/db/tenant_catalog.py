"""A tenant's rows in the shared `public` catalog tables."""

from sqlalchemy import func, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from onyx.db.models import (
    AvailableTenant,
    TenantAnonymousUserPath,
    TenantInviteCounter,
    TenantShard,
    TenantSSODomain,
    UserTenantMapping,
    UserTenantMappingOAuthAccount,
)

# The tenant_id column of every catalog table that has one. Deleting the mapping
# rows also deletes the OAuth account rows (ON DELETE CASCADE).
TENANT_CATALOG_COLUMNS: tuple[InstrumentedAttribute[str], ...] = (
    UserTenantMapping.tenant_id,
    UserTenantMappingOAuthAccount.tenant_id,
    TenantSSODomain.tenant_id,
    TenantInviteCounter.tenant_id,
    TenantAnonymousUserPath.tenant_id,
    AvailableTenant.tenant_id,
    TenantShard.tenant_id,
)


def count_tenant_catalog_rows(db_session: Session, tenant_id: str) -> int:
    """Rows keyed by this tenant across the catalog tables. Pass a session from
    `get_catalog_session()`."""
    return sum(
        db_session.execute(
            select(func.count(column)).where(column == tenant_id)
        ).scalar_one()
        for column in TENANT_CATALOG_COLUMNS
    )
