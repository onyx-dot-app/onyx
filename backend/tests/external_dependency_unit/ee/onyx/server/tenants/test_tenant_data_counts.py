"""count_tenant_data reads what one tenant has in each real store, and nothing of
another tenant's. OpenSearch counts with chunks are in
opensearch/test_opensearch_client.py (TestIndexReclaimPrimitive)."""

from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import delete

from ee.onyx.db.tenant_catalog import TENANT_CATALOG_COLUMNS
from ee.onyx.server.tenants.tenant_delete import count_tenant_data
from onyx.cache.factory import get_cache_backend
from onyx.db.engine.shard_registry import get_catalog_engine, get_default_shard_name
from onyx.db.engine.sql_engine import SqlEngine, get_catalog_session
from onyx.db.models import PublicBase, TenantInviteCounter, UserTenantMapping
from onyx.file_store.file_store import S3BackedFileStore, get_default_file_store
from tests.external_dependency_unit.db.shard_test_utils import (
    create_schema,
    drop_schema,
)

_CACHE_KEYS = ("first", "second")
_OBJECT_NAMES = ("upload-1", "upload-2", "sandbox-snapshots/archive")


@pytest.fixture
def seeded_tenant() -> Generator[str, None, None]:
    """A tenant with a schema, two catalog rows, two cache keys and three objects."""
    SqlEngine.init_engine(pool_size=5, max_overflow=2)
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
    if not isinstance(store, S3BackedFileStore):
        raise RuntimeError("These tests need the S3 file store")
    store.initialize()
    s3_client = store._get_s3_client()
    bucket = store._get_bucket_name()
    object_keys = [f"{store._tenant_key_prefix(tenant_id)}{n}" for n in _OBJECT_NAMES]
    cache = get_cache_backend(tenant_id=tenant_id)

    create_schema(get_catalog_engine(), tenant_id)
    with get_catalog_session() as db_session:
        db_session.add(
            UserTenantMapping(email=f"{uuid4().hex}@example.com", tenant_id=tenant_id)
        )
        db_session.add(TenantInviteCounter(tenant_id=tenant_id))
        db_session.commit()
    for key in _CACHE_KEYS:
        cache.set(key, b"value")
    for key in object_keys:
        s3_client.put_object(Bucket=bucket, Key=key, Body=b"content")

    yield tenant_id

    for key in object_keys:
        s3_client.delete_object(Bucket=bucket, Key=key)
    for key in _CACHE_KEYS:
        cache.delete(key)
    with get_catalog_session() as db_session:
        db_session.execute(
            delete(UserTenantMapping).where(UserTenantMapping.tenant_id == tenant_id)
        )
        db_session.execute(
            delete(TenantInviteCounter).where(
                TenantInviteCounter.tenant_id == tenant_id
            )
        )
        db_session.commit()
    drop_schema(get_catalog_engine(), tenant_id)


def test_counts_each_store_of_one_tenant(seeded_tenant: str) -> None:
    counts = count_tenant_data(seeded_tenant)

    assert counts.opensearch_chunks == 0
    assert counts.s3_objects == len(_OBJECT_NAMES)
    assert counts.redis_keys == len(_CACHE_KEYS)
    assert counts.schema_shards == [get_default_shard_name()]
    assert counts.catalog_rows == 2
    assert not counts.nothing_left()


def test_a_tenant_whose_id_is_a_prefix_has_nothing(seeded_tenant: str) -> None:
    counts = count_tenant_data(seeded_tenant[:-1])

    assert counts.nothing_left()
