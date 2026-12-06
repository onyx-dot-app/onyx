"""count_tenant_data reads what one tenant has in each real store, and nothing of
another tenant's. OpenSearch counts with chunks are in
opensearch/test_opensearch_client.py (TestIndexReclaimPrimitive)."""

from collections.abc import Generator
from contextlib import ExitStack
from io import BytesIO
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.db.tenant_catalog import TENANT_CATALOG_COLUMNS
from ee.onyx.server.tenants.tenant_delete import count_tenant_data
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import FileOrigin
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


@pytest.fixture
def seeded_tenant(db_session: Session) -> Generator[str, None, None]:
    """A tenant with a schema, two catalog rows, two cache keys and three files.
    The file records go to the session's schema; the objects go under the
    tenant's key prefix, as every write in the tenant's context does."""
    # The catalog tables come from the `schema_private` migrations, which this
    # lane does not run.
    PublicBase.metadata.create_all(
        get_catalog_engine(),
        tables=[
            PublicBase.metadata.tables[f"public.{column.class_.__tablename__}"]
            for column in TENANT_CATALOG_COLUMNS
        ],
        checkfirst=True,
    )
    # An instance-id tenant, so a shorter id can be a prefix of it.
    tenant_id = f"tenant_i-{uuid4().hex}0"
    store = get_default_file_store()
    store.initialize()
    cache = get_cache_backend(tenant_id=tenant_id)

    with ExitStack() as cleanup:
        # Each cleanup is registered before its write, and all of them run
        # even when one fails.
        cleanup.callback(drop_schema, get_catalog_engine(), tenant_id)
        create_schema(get_catalog_engine(), tenant_id)

        cleanup.callback(_delete_catalog_rows, tenant_id)
        with get_catalog_session() as catalog_session:
            catalog_session.add(
                UserTenantMapping(
                    email=f"{uuid4().hex}@example.com", tenant_id=tenant_id
                )
            )
            catalog_session.add(TenantInviteCounter(tenant_id=tenant_id))
            catalog_session.commit()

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
                cleanup.callback(store.delete_file, file_id, db_session=db_session)
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

        yield tenant_id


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


def test_counts_each_store_of_one_tenant(seeded_tenant: str) -> None:
    counts = count_tenant_data(seeded_tenant)

    assert counts.opensearch_chunks == 0
    assert counts.s3_objects == len(_FILE_ORIGINS)
    assert counts.redis_keys == len(_CACHE_KEYS)
    assert counts.schema_shards == [get_default_shard_name()]
    assert counts.catalog_rows == 2
    assert not counts.nothing_left()


def test_a_tenant_whose_id_is_a_prefix_has_nothing(seeded_tenant: str) -> None:
    counts = count_tenant_data(seeded_tenant[:-1])

    assert counts.nothing_left()
