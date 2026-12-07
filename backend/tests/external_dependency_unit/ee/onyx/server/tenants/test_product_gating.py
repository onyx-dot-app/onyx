"""Settings writers that read, change and store the settings record: the
product-gating route that the control plane calls, and the startup GPU update.
Against a real database."""

import logging
import uuid
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from sqlalchemy.exc import OperationalError

from ee.onyx.server.tenants.control_plane_api import gate_product
from ee.onyx.server.tenants.models import ProductGatingRequest
from ee.onyx.server.tenants.product_gating import is_tenant_gated, update_tenant_gating
from onyx.configs.constants import KV_SETTINGS_KEY
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.key_value_store.store import PgRedisKVStore
from onyx.server.settings.models import ApplicationStatus, Settings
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
    kv_store = get_kv_store()
    try:
        original_settings = kv_store.load(KV_SETTINGS_KEY)
    except KvKeyNotFoundError:
        original_settings = None
    was_gated = is_tenant_gated(POSTGRES_DEFAULT_SCHEMA)
    try:
        response = gate_product(
            ProductGatingRequest(
                tenant_id=POSTGRES_DEFAULT_SCHEMA,
                application_status=ApplicationStatus.GATED_ACCESS,
            ),
            None,
        )

        assert response.updated is True, response.error
        assert load_settings().application_status == ApplicationStatus.GATED_ACCESS
        assert is_tenant_gated(POSTGRES_DEFAULT_SCHEMA)
    finally:
        if original_settings is None:
            kv_store.delete(KV_SETTINGS_KEY)
        else:
            kv_store.store(KV_SETTINGS_KEY, original_settings)
        update_tenant_gating(
            POSTGRES_DEFAULT_SCHEMA,
            ApplicationStatus.GATED_ACCESS if was_gated else ApplicationStatus.ACTIVE,
        )


@pytest.fixture
def stored_settings() -> Generator[Settings, None, None]:
    """A non-default settings record, restored afterwards."""
    kv_store = get_kv_store()
    try:
        original = kv_store.load(KV_SETTINGS_KEY)
    except KvKeyNotFoundError:
        original = None
    settings = Settings(company_name=f"company-{uuid.uuid4()}")
    kv_store.store(KV_SETTINGS_KEY, settings.model_dump())
    try:
        yield settings
    finally:
        if original is None:
            kv_store.delete(KV_SETTINGS_KEY)
        else:
            kv_store.store(KV_SETTINGS_KEY, original)


@contextmanager
def _settings_read_fails() -> Iterator[None]:
    real_load = PgRedisKVStore.load

    def load(self: PgRedisKVStore, key: str, refresh_cache: bool = False) -> object:
        if key == KV_SETTINGS_KEY:
            raise OperationalError("SELECT", {}, Exception("connection lost"))
        return real_load(self, key, refresh_cache)

    with patch.object(PgRedisKVStore, "load", load):
        yield


def test_failed_settings_read_keeps_stored_settings(
    stored_settings: Settings,
) -> None:
    was_gated = is_tenant_gated(POSTGRES_DEFAULT_SCHEMA)
    try:
        with _settings_read_fails():
            response = gate_product(
                ProductGatingRequest(
                    tenant_id=POSTGRES_DEFAULT_SCHEMA,
                    application_status=ApplicationStatus.GATED_ACCESS,
                ),
                None,
            )

        assert response.updated is False
        assert get_kv_store().load(KV_SETTINGS_KEY) == stored_settings.model_dump()
        assert is_tenant_gated(POSTGRES_DEFAULT_SCHEMA) == was_gated
    finally:
        update_tenant_gating(
            POSTGRES_DEFAULT_SCHEMA,
            ApplicationStatus.GATED_ACCESS if was_gated else ApplicationStatus.ACTIVE,
        )


def test_startup_gpu_update_keeps_stored_settings_on_failed_read(
    stored_settings: Settings,
) -> None:
    from onyx.db.engine.sql_engine import get_session_with_current_tenant
    from onyx.setup import update_default_multipass_indexing

    with (
        patch("onyx.setup.check_docs_exist", return_value=False),
        patch("onyx.setup.check_connectors_exist", return_value=False),
        patch("onyx.setup.gpu_status_request", return_value=True),
        patch("onyx.setup.update_current_search_settings"),
        _settings_read_fails(),
        get_session_with_current_tenant() as db_session,
        pytest.raises(OperationalError),
    ):
        update_default_multipass_indexing(db_session)

    assert get_kv_store().load(KV_SETTINGS_KEY) == stored_settings.model_dump()
