"""PostgresCacheBackend.count_keys and delete_all_keys reach one schema's
entries only. The Redis backend is covered in
ee/onyx/server/tenants/test_tenant_data_counts.py."""

from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from onyx.cache.postgres_backend import PostgresCacheBackend
from onyx.cache.redis_backend import RedisCacheBackend
from onyx.redis.redis_pool import redis_pool


def test_counts_and_deletes_the_entries_of_one_schema(db_session: Session) -> None:
    schemas = [f"count_test_{uuid4().hex}" for _ in range(2)]
    try:
        for schema in schemas:
            db_session.execute(CreateSchema(schema))
            db_session.execute(
                text(
                    f'CREATE TABLE "{schema}".cache_store (LIKE public.cache_store INCLUDING ALL)'
                )
            )
        db_session.commit()
        cache, other = (PostgresCacheBackend(schema) for schema in schemas)
        assert cache.count_keys() == 0

        cache.set("live", b"value")
        cache.set("expired", b"value")
        cache.expire("expired", 0)
        other.set("live", b"value")

        assert cache.count_keys() == 1
        assert other.count_keys() == 1

        cache.delete_all_keys()

        assert cache.count_keys() == 0
        assert other.count_keys() == 1
    finally:
        db_session.rollback()
        for schema in schemas:
            db_session.execute(DropSchema(schema, cascade=True, if_exists=True))
        db_session.commit()


def test_redis_deletes_a_key_whose_name_starts_with_the_prefix() -> None:
    namespace = f"count_test_{uuid4().hex}"
    cache = RedisCacheBackend(redis_pool.get_client(namespace))
    other = RedisCacheBackend(redis_pool.get_client(f"{namespace}x"))
    try:
        cache.set("plain", b"value")
        # Stored as written: the client does not add the prefix a second time.
        cache.set(f"{namespace}:{namespace}:nested", b"value")
        other.set("plain", b"value")

        cache.delete_all_keys()

        assert cache.count_keys() == 0
        assert other.count_keys() == 1
    finally:
        other.delete("plain")
