"""The product-gating route that the control plane calls, against a real database."""

import logging
import uuid

import pytest

from ee.onyx.server.tenants.control_plane_api import gate_product
from ee.onyx.server.tenants.models import ProductGatingRequest
from ee.onyx.server.tenants.product_gating import is_tenant_gated
from onyx.server.settings.models import ApplicationStatus
from onyx.server.settings.store import load_settings
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA, TENANT_ID_PREFIX


def test_tenant_without_schema_is_not_found(caplog: pytest.LogCaptureFixture) -> None:
    tenant_id = f"{TENANT_ID_PREFIX}{uuid.uuid4()}"

    with caplog.at_level(logging.INFO):
        response = gate_product(
            ProductGatingRequest(
                tenant_id=tenant_id, application_status=ApplicationStatus.GATED_ACCESS
            ),
            None,
        )

    assert response.updated is False
    assert response.error == "Tenant not found"
    assert not is_tenant_gated(tenant_id)
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


def test_tenant_with_schema_is_gated() -> None:
    original_status = load_settings().application_status
    try:
        response = gate_product(
            ProductGatingRequest(
                tenant_id=POSTGRES_DEFAULT_SCHEMA,
                application_status=ApplicationStatus.GATED_ACCESS,
            ),
            None,
        )

        assert response.updated is True
        assert load_settings().application_status == ApplicationStatus.GATED_ACCESS
        assert is_tenant_gated(POSTGRES_DEFAULT_SCHEMA)
    finally:
        gate_product(
            ProductGatingRequest(
                tenant_id=POSTGRES_DEFAULT_SCHEMA, application_status=original_status
            ),
            None,
        )
