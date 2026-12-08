"""Signup rolls the data plane back when the control plane refuses the tenant.

Without the rollback the mapping stays, the next login resolves to the tenant,
and it runs with no control plane row: no billing, trial gating or decommission.
Real Postgres; the control plane call, pool dequeue, migrations and billing are
mocked.
"""

import uuid
from collections.abc import Generator
from contextlib import AbstractContextManager, ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import Table, text

from ee.onyx.db.user_tenant_mapping import add_users_to_tenant
from ee.onyx.server.tenants.provisioning import (
    ControlPlaneTenantCreationError,
    get_or_provision_tenant,
)
from onyx.db.engine.sql_engine import get_session_with_shared_schema
from onyx.db.models import AvailableTenant, PublicBase, TenantShard, UserTenantMapping
from onyx.db.tenant_shard import record_tenant_placement
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from shared_configs.configs import TENANT_ID_PREFIX

_MODULE = "ee.onyx.server.tenants.provisioning"
_DEFAULT_SHARD = "default"


def _execute(sql: str, params: dict[str, object] | None = None) -> None:
    with get_session_with_shared_schema() as session:
        session.execute(text(sql), params or {})
        session.commit()


def _scalar(sql: str, params: dict[str, object]) -> object:
    with get_session_with_shared_schema() as session:
        return session.execute(text(sql), params).scalar()


def _schema_exists(tenant_id: str) -> bool:
    return (
        _scalar("SELECT 1 FROM pg_namespace WHERE nspname = :s", {"s": tenant_id})
        is not None
    )


def _mapping_count(tenant_id: str) -> int:
    count = _scalar(
        "SELECT count(*) FROM public.user_tenant_mapping WHERE tenant_id = :t",
        {"t": tenant_id},
    )
    return int(str(count))


def _placement_exists(tenant_id: str) -> bool:
    return (
        _scalar(
            "SELECT 1 FROM public.tenant_shard WHERE tenant_id = :t", {"t": tenant_id}
        )
        is not None
    )


def _missing_catalog_tables() -> list[Table]:
    tables = [
        PublicBase.metadata.tables[f"public.{model.__tablename__}"]
        for model in (TenantShard, UserTenantMapping, AvailableTenant)
    ]
    return [
        table
        for table in tables
        if _scalar("SELECT to_regclass(:name)", {"name": f"public.{table.name}"})
        is None
    ]


class _SignupHarness:
    """Tracks the tenants a test makes, and hands out the next one."""

    def __init__(self) -> None:
        self.tenant_ids: list[str] = []
        self.email = f"{uuid.uuid4()}@example.com"

    def new_tenant(self) -> str:
        """A schema and shard placement, as a pool tenant or a create has."""
        tenant_id = f"{TENANT_ID_PREFIX}{uuid.uuid4()}"
        self.tenant_ids.append(tenant_id)
        record_tenant_placement(tenant_id, _DEFAULT_SHARD)
        _execute(f'CREATE SCHEMA "{tenant_id}"')
        return tenant_id


@pytest.fixture
def harness() -> Generator[_SignupHarness, None, None]:
    created_tables = _missing_catalog_tables()
    with get_session_with_shared_schema() as session:
        PublicBase.metadata.create_all(session.connection(), tables=created_tables)
        session.commit()

    harness = _SignupHarness()
    with ExitStack() as stack:
        for target, value in (
            (f"{_MODULE}.MULTI_TENANT", True),
            (f"{_MODULE}.IS_PLAYGROUND", False),
            (f"{_MODULE}.DEV_MODE", False),
            ("ee.onyx.db.user_tenant_mapping.MULTI_TENANT", True),
        ):
            stack.enter_context(patch(target, value))
        stack.enter_context(patch(f"{_MODULE}.run_alembic_migrations", MagicMock()))
        # Stripe seat billing is not under test.
        stack.enter_context(
            patch("ee.onyx.server.tenants.billing.enforce_cloud_seat_limit")
        )
        try:
            yield harness
        finally:
            # Rows go only from tables that existed before; created ones are dropped.
            kept_tables = [
                name
                for name in ("user_tenant_mapping", "tenant_shard")
                if name not in {table.name for table in created_tables}
            ]
            for tenant_id in harness.tenant_ids:
                _execute(f'DROP SCHEMA IF EXISTS "{tenant_id}" CASCADE')
                for name in kept_tables:
                    _execute(
                        f"DELETE FROM public.{name} WHERE tenant_id = :t",
                        {"t": tenant_id},
                    )
            with get_session_with_shared_schema() as session:
                PublicBase.metadata.drop_all(
                    session.connection(), tables=created_tables
                )
                session.commit()


def _pool_path(
    harness: _SignupHarness,
) -> tuple[str, list[AbstractContextManager[object]]]:
    """A pool tenant is dequeued; assignment is the real one."""
    tenant_id = harness.new_tenant()
    patches: list[AbstractContextManager[object]] = [
        patch(f"{_MODULE}.get_available_tenant", AsyncMock(return_value=tenant_id)),
    ]
    return tenant_id, patches


def _create_path(
    harness: _SignupHarness,
) -> tuple[str, list[AbstractContextManager[object]]]:
    """No pool tenant: `create_tenant` leaves a schema, placement and mapping."""
    tenant_id = harness.new_tenant()

    async def fake_create_tenant(email: str, referral_source: str | None) -> str:  # noqa: ARG001
        add_users_to_tenant([email], tenant_id)
        return tenant_id

    patches: list[AbstractContextManager[object]] = [
        patch(f"{_MODULE}.get_available_tenant", AsyncMock(return_value=None)),
        patch(f"{_MODULE}.create_tenant", fake_create_tenant),
    ]
    return tenant_id, patches


_PATHS = {"pool": _pool_path, "create": _create_path}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PATHS))
@pytest.mark.parametrize(
    ("status", "expected_code"),
    [(409, OnyxErrorCode.CONFLICT), (500, OnyxErrorCode.INTERNAL_ERROR)],
)
async def test_control_plane_refusal_rolls_back_the_data_plane(
    harness: _SignupHarness,
    path: str,
    status: int,
    expected_code: OnyxErrorCode,
) -> None:
    tenant_id, patches = _PATHS[path](harness)
    refusal = AsyncMock(side_effect=ControlPlaneTenantCreationError(status, "refused"))

    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        stack.enter_context(patch(f"{_MODULE}.notify_control_plane", refusal))
        with pytest.raises(OnyxError) as exc_info:
            await get_or_provision_tenant(email=harness.email)

    assert exc_info.value.error_code == expected_code
    refusal.assert_awaited_once()
    assert _mapping_count(tenant_id) == 0
    assert not _schema_exists(tenant_id)
    assert not _placement_exists(tenant_id)


@pytest.mark.asyncio
async def test_signup_retry_after_rollback_gets_a_new_tenant(
    harness: _SignupHarness,
) -> None:
    first_tenant_id, first_patches = _pool_path(harness)
    with ExitStack() as stack:
        for p in first_patches:
            stack.enter_context(p)
        stack.enter_context(
            patch(
                f"{_MODULE}.notify_control_plane",
                AsyncMock(side_effect=ControlPlaneTenantCreationError(500, "stripe")),
            )
        )
        with pytest.raises(OnyxError):
            await get_or_provision_tenant(email=harness.email)

    second_tenant_id, second_patches = _pool_path(harness)
    notify = AsyncMock()
    with ExitStack() as stack:
        for p in second_patches:
            stack.enter_context(p)
        stack.enter_context(patch(f"{_MODULE}.notify_control_plane", notify))
        tenant_id = await get_or_provision_tenant(email=harness.email)

    assert tenant_id == second_tenant_id != first_tenant_id
    notify.assert_awaited_once_with(second_tenant_id, harness.email, None)
    assert _mapping_count(second_tenant_id) == 1
    assert _schema_exists(second_tenant_id)
    assert not _schema_exists(first_tenant_id)
