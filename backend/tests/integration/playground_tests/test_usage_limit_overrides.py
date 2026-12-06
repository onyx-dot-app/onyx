"""Playground on: each limit applies at the amount the control plane sets for
the tenant, and the plan's amount applies when the control plane sets none or
cannot be read."""

import pytest

from onyx.db.enums import UsageType
from shared_configs.configs import USAGE_LIMIT_CONNECTORS_PLAYGROUND
from tests.integration.common_utils.managers.control_plane import ControlPlaneManager
from tests.integration.common_utils.usage_limit_cases import (
    LIMIT_CASES,
    LimitCase,
    create_file_connector,
    try_create_file_connector,
)
from tests.integration.playground_tests.conftest import PlaygroundTenant


@pytest.mark.parametrize("case", LIMIT_CASES, ids=lambda case: case.usage_type.value)
def test_override_is_enforced(
    case: LimitCase,
    playground_tenant: PlaygroundTenant,
    control_plane: ControlPlaneManager,
) -> None:
    # The data plane reads the override from the control plane on first use.
    control_plane.set(playground_tenant.tenant_id, {case.usage_type: case.override})
    case.fill(playground_tenant.admin)

    result = case.attempt(playground_tenant.admin)

    assert result.refused, result
    assert result.limit_type == case.usage_type.value
    assert 200 in control_plane.reads(playground_tenant.tenant_id)


def test_a_push_lifts_the_cap_at_once(playground_tenant: PlaygroundTenant) -> None:
    ControlPlaneManager.push(playground_tenant.tenant_id, {UsageType.CONNECTORS: 1})
    create_file_connector(playground_tenant.admin)
    assert try_create_file_connector(playground_tenant.admin).refused

    ControlPlaneManager.push(playground_tenant.tenant_id, {UsageType.CONNECTORS: 2})

    result = try_create_file_connector(playground_tenant.admin)
    assert result.allowed, result


def _fill_plan_connector_cap(playground_tenant: PlaygroundTenant) -> None:
    for _ in range(USAGE_LIMIT_CONNECTORS_PLAYGROUND):
        create_file_connector(playground_tenant.admin)


def test_without_overrides_the_plan_applies(
    playground_tenant: PlaygroundTenant,
) -> None:
    _fill_plan_connector_cap(playground_tenant)

    result = try_create_file_connector(playground_tenant.admin)

    assert result.refused, result
    assert result.limit_type == UsageType.CONNECTORS.value


def test_a_failing_control_plane_keeps_the_plan(
    playground_tenant: PlaygroundTenant, control_plane: ControlPlaneManager
) -> None:
    control_plane.set(playground_tenant.tenant_id, status=500)
    _fill_plan_connector_cap(playground_tenant)

    result = try_create_file_connector(playground_tenant.admin)

    assert result.refused, result
    assert result.limit_type == UsageType.CONNECTORS.value
    assert 500 in control_plane.reads(playground_tenant.tenant_id)
