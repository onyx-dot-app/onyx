"""PostgresCacheBackend.count_keys counts one schema's live entries. The Redis
backend is counted in ee/onyx/server/tenants/test_tenant_data_counts.py."""

from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from onyx.cache.postgres_backend import PostgresCacheBackend


def test_counts_live_entries_of_one_schema(db_session: Session) -> None:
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
    finally:
        db_session.rollback()
        for schema in schemas:
            db_session.execute(DropSchema(schema, cascade=True, if_exists=True))
        db_session.commit()
