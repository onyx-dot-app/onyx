"""A tenant's rows in the shared `public` catalog tables."""

from typing import cast

from sqlalchemy import Table, delete, func, select
from sqlalchemy.orm import Session

from onyx.db.models import (
    AvailableTenant,
    TenantAnonymousUserPath,
    TenantInviteCounter,
    TenantShard,
    TenantSSODomain,
    UserTenantMapping,
    UserTenantMappingOAuthAccount,
)

# Every catalog table with a tenant_id column. Deleting the mapping rows also
# deletes the OAuth account rows (ON DELETE CASCADE).
TENANT_CATALOG_TABLES: tuple[Table, ...] = tuple(
    cast(Table, model.__table__)
    for model in (
        UserTenantMapping,
        UserTenantMappingOAuthAccount,
        TenantSSODomain,
        TenantInviteCounter,
        TenantAnonymousUserPath,
        AvailableTenant,
        TenantShard,
    )
)


def count_tenant_catalog_rows(db_session: Session, tenant_id: str) -> int:
    """Rows keyed by this tenant across the catalog tables. Pass a session from
    `get_catalog_session()`."""
    return sum(
        db_session.execute(
            select(func.count())
            .select_from(table)
            .where(table.c.tenant_id == tenant_id)
        ).scalar_one()
        for table in TENANT_CATALOG_TABLES
    )


def delete_tenant_catalog_rows__no_commit(db_session: Session, tenant_id: str) -> None:
    """Delete the tenant's rows from every catalog table. Pass a session from
    `get_catalog_session()`."""
    for table in TENANT_CATALOG_TABLES:
        db_session.execute(delete(table).where(table.c.tenant_id == tenant_id))
