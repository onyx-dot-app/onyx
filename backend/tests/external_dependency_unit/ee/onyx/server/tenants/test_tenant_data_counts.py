"""count_tenant_data and delete_tenant_data against the real stores: one
tenant's data is counted and deleted, and nothing of another tenant's. Chunks in
OpenSearch are tested in opensearch/test_opensearch_client.py
(TestIndexReclaimPrimitive)."""

from collections.abc import Callable, Generator
from contextlib import ExitStack
from io import BytesIO
from uuid import uuid4

import pytest
from sqlalchemy import delete, text
from sqlalchemy.orm import Session

from ee.onyx.configs.app_configs import GATED_TENANTS_KEY
from ee.onyx.db.tenant_catalog import TENANT_CATALOG_TABLES
from ee.onyx.server.tenants import tenant_delete
from ee.onyx.server.tenants.deleting_tenants import (
    DELETING_TENANTS_KEY,
    unmark_tenant_deleting,
)
from ee.onyx.server.tenants.tenant_delete import count_tenant_data, delete_tenant_data
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import ONYX_CLOUD_TENANT_ID, FileOrigin
from onyx.db.engine.shard_registry import get_catalog_engine, get_default_shard_name
from onyx.db.engine.sql_engine import get_catalog_session
from onyx.db.models import PublicBase, TenantInviteCounter, UserTenantMapping
from onyx.file_store.file_store import get_default_file_store
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.external_dependency_unit.db.shard_test_utils import (
    create_schema,
    drop_schema,
)

_CACHE_KEYS = ("first", "second")
_FILE_ORIGINS = (
    FileOrigin.CHAT_UPLOAD,
    FileOrigin.CHAT_UPLOAD,
    FileOrigin.SANDBOX_SNAPSHOT,
)

SeedTenant = Callable[[str], None]


@pytest.fixture
def seed_tenant(db_session: Session) -> Generator[SeedTenant, None, None]:
    """Gives a tenant a schema, two catalog rows, two cache keys and three files.
    The file records go to the session's schema; the objects go under the
    tenant's key prefix, as every write in the tenant's context does."""
    # The catalog tables come from the `schema_private` migrations, which this
    # lane does not run.
    PublicBase.metadata.create_all(
        get_catalog_engine(), tables=list(TENANT_CATALOG_TABLES), checkfirst=True
    )
    store = get_default_file_store()
    store.initialize()

    with ExitStack() as cleanup:
        # Each cleanup is registered before its write, and all of them run
        # even when one fails.
        def seed(tenant_id: str) -> None:
            cleanup.callback(drop_schema, get_catalog_engine(), tenant_id)
            create_schema(get_catalog_engine(), tenant_id)
            # The delete's guard reads the tenant's index attempts.
            with get_catalog_engine().connect() as connection:
                connection.execute(
                    text(
                        f'CREATE TABLE "{tenant_id}".index_attempt '
                        "(LIKE public.index_attempt INCLUDING ALL)"
                    )
                )
                connection.commit()

            cleanup.callback(_delete_catalog_rows, tenant_id)
            with get_catalog_session() as catalog_session:
                catalog_session.add(
                    UserTenantMapping(
                        email=f"{uuid4().hex}@example.com", tenant_id=tenant_id
                    )
                )
                catalog_session.add(TenantInviteCounter(tenant_id=tenant_id))
                catalog_session.commit()

            cache = get_cache_backend(tenant_id=tenant_id)
            for key in _CACHE_KEYS:
                cleanup.callback(cache.delete, key)
                cache.set(key, b"value")

            token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
            try:
                for origin in _FILE_ORIGINS:
                    file_id = store.save_file(
                        content=BytesIO(b"content"),
                        display_name=None,
                        file_origin=origin,
                        file_type="text/plain",
                        db_session=db_session,
                    )
                    cleanup.callback(
                        store.delete_file,
                        file_id,
                        error_on_missing=False,
                        db_session=db_session,
                    )
            finally:
                CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

        yield seed


def _delete_catalog_rows(tenant_id: str) -> None:
    with get_catalog_session() as catalog_session:
        catalog_session.execute(
            delete(UserTenantMapping).where(UserTenantMapping.tenant_id == tenant_id)
        )
        catalog_session.execute(
            delete(TenantInviteCounter).where(
                TenantInviteCounter.tenant_id == tenant_id
            )
        )
        catalog_session.commit()


def _instance_tenant_ids() -> tuple[str, str]:
    """Two instance-id tenants, the second id a prefix of the first."""
    tenant_id = f"tenant_i-{uuid4().hex}0"
    return tenant_id, tenant_id[:-1]


def test_counts_each_store_of_one_tenant(seed_tenant: SeedTenant) -> None:
    tenant_id, prefix_tenant_id = _instance_tenant_ids()
    seed_tenant(tenant_id)

    counts = count_tenant_data(tenant_id)

    assert counts.opensearch_chunks == 0
    assert counts.s3_objects == len(_FILE_ORIGINS)
    assert counts.redis_keys == len(_CACHE_KEYS)
    assert counts.schema_shards == [get_default_shard_name()]
    assert counts.catalog_rows == 2
    assert count_tenant_data(prefix_tenant_id).nothing_left()


def test_deletes_one_tenant_and_nothing_of_another(
    seed_tenant: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tenant_delete, "IS_PLAYGROUND", True)
    tenant_id, prefix_tenant_id = _instance_tenant_ids()
    seed_tenant(tenant_id)
    seed_tenant(prefix_tenant_id)
    before = count_tenant_data(prefix_tenant_id)
    cloud_cache = get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID)
    # The delete refuses a tenant that is not gated.
    assert delete_tenant_data(tenant_id) == count_tenant_data(tenant_id)
    assert count_tenant_data(tenant_id).s3_objects == len(_FILE_ORIGINS)
    cloud_cache.set_add(GATED_TENANTS_KEY, tenant_id)
    try:
        left = delete_tenant_data(tenant_id)

        assert left.nothing_left()
        assert count_tenant_data(prefix_tenant_id) == before
        assert not cloud_cache.set_contains(DELETING_TENANTS_KEY, tenant_id)
        # A second run finds nothing to do.
        assert delete_tenant_data(tenant_id).nothing_left()
    finally:
        cloud_cache.set_remove(GATED_TENANTS_KEY, tenant_id)
        unmark_tenant_deleting(tenant_id)
