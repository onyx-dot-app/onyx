"""Tests for PgRedisKVStore's cache layer integration with CacheBackend.

Verifies that the KV store correctly uses the CacheBackend for caching
in front of PostgreSQL: cache hits, cache misses falling through to PG,
cache population after PG reads, cache invalidation on delete, and
graceful degradation when the cache backend raises.

Requires running PostgreSQL.
"""

import json
from collections.abc import Generator
from unittest.mock import MagicMock

import pytest
from sqlalchemy import delete, select

from onyx.auth.invited_users import add_invited_users, get_invited_users
from onyx.cache.interface import CacheBackend
from onyx.cache.postgres_backend import PostgresCacheBackend
from onyx.configs.constants import KV_USER_STORE_KEY
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.kv_store import (
    lock_kv_store_row__no_commit,
    upsert_kv_store_row__no_commit,
)
from onyx.db.models import CacheStore, KVStore
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.key_value_store.store import REDIS_KEY_PREFIX, PgRedisKVStore
from onyx.utils.threadpool_concurrency import run_in_background, wait_on_background
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import wait_for_lock_waiter


@pytest.fixture(autouse=True)
def _clean_kv() -> Generator[None, None, None]:
    yield
    with get_session_with_tenant(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    ) as session:
        session.execute(delete(KVStore))
        session.execute(delete(CacheStore))
        session.commit()


@pytest.fixture
def kv_store(pg_cache: PostgresCacheBackend) -> PgRedisKVStore:
    return PgRedisKVStore(cache=pg_cache)


class TestStoreAndLoad:
    def test_store_populates_cache_and_pg(
        self, kv_store: PgRedisKVStore, pg_cache: PostgresCacheBackend
    ) -> None:
        kv_store.store("k1", {"hello": "world"})

        cached = pg_cache.get(REDIS_KEY_PREFIX + "k1")
        assert cached is not None
        assert json.loads(cached) == {"hello": "world"}

        loaded = kv_store.load("k1")
        assert loaded == {"hello": "world"}

    def test_load_returns_cached_value_without_pg_hit(
        self, pg_cache: PostgresCacheBackend
    ) -> None:
        """If the cache already has the value, PG should not be queried."""
        pg_cache.set(REDIS_KEY_PREFIX + "cached_only", json.dumps({"from": "cache"}))
        kv = PgRedisKVStore(cache=pg_cache)
        assert kv.load("cached_only") == {"from": "cache"}

    def test_load_falls_through_to_pg_on_cache_miss(
        self, kv_store: PgRedisKVStore, pg_cache: PostgresCacheBackend
    ) -> None:
        kv_store.store("k2", [1, 2, 3])

        pg_cache.delete(REDIS_KEY_PREFIX + "k2")
        assert pg_cache.get(REDIS_KEY_PREFIX + "k2") is None

        loaded = kv_store.load("k2")
        assert loaded == [1, 2, 3]

        repopulated = pg_cache.get(REDIS_KEY_PREFIX + "k2")
        assert repopulated is not None
        assert json.loads(repopulated) == [1, 2, 3]

    def test_load_with_refresh_cache_skips_cache(
        self, kv_store: PgRedisKVStore, pg_cache: PostgresCacheBackend
    ) -> None:
        kv_store.store("k3", "original")

        pg_cache.set(REDIS_KEY_PREFIX + "k3", json.dumps("stale"))

        loaded = kv_store.load("k3", refresh_cache=True)
        assert loaded == "original"


class TestDelete:
    def test_delete_removes_from_cache_and_pg(
        self, kv_store: PgRedisKVStore, pg_cache: PostgresCacheBackend
    ) -> None:
        kv_store.store("del_me", "bye")
        kv_store.delete("del_me")

        assert pg_cache.get(REDIS_KEY_PREFIX + "del_me") is None

        with pytest.raises(KvKeyNotFoundError):
            kv_store.load("del_me")

    def test_delete_missing_key_raises(self, kv_store: PgRedisKVStore) -> None:
        with pytest.raises(KvKeyNotFoundError):
            kv_store.delete("nonexistent")


class TestCacheFailureGracefulDegradation:
    def test_store_succeeds_when_cache_set_raises(self) -> None:
        failing_cache = MagicMock(spec=CacheBackend)
        failing_cache.set.side_effect = ConnectionError("cache down")

        kv = PgRedisKVStore(cache=failing_cache)
        kv.store("resilient", {"data": True})

        working_cache = MagicMock(spec=CacheBackend)
        working_cache.get.return_value = None
        kv_reader = PgRedisKVStore(cache=working_cache)
        loaded = kv_reader.load("resilient")
        assert loaded == {"data": True}

    def test_load_falls_through_when_cache_get_raises(self) -> None:
        failing_cache = MagicMock(spec=CacheBackend)
        failing_cache.get.side_effect = ConnectionError("cache down")
        failing_cache.set.side_effect = ConnectionError("cache down")

        kv = PgRedisKVStore(cache=failing_cache)
        kv.store("survive", 42)
        loaded = kv.load("survive")
        assert loaded == 42


def test_first_writes_of_a_key_from_two_sessions_both_succeed(
    kv_store: PgRedisKVStore,
) -> None:
    """A first writer holds its insert open while a second writer stores the same
    new key. The second write waits for the first and then overwrites it."""
    with get_session_with_tenant(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    ) as first_writer:
        first_writer.add(KVStore(key="race", value="first"))
        first_writer.flush()

        second_write = run_in_background(kv_store.store, "race", "second")
        wait_for_lock_waiter(first_writer)
        first_writer.commit()
        wait_on_background(second_write)

    assert kv_store.load("race", refresh_cache=True) == "second"


@pytest.mark.parametrize("stored", [None, ["kept"]])
def test_an_update_that_meets_another_update_keeps_both_changes(
    kv_store: PgRedisKVStore, stored: list[str] | None
) -> None:
    """Without the lock, the second update reads the list before the first one
    commits, and its write drops the change of the first."""
    if stored is not None:
        kv_store.store("list", stored)
    before = stored or []
    with get_session_with_tenant(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    ) as first_update:
        lock_kv_store_row__no_commit(first_update, "list")

        second_update = run_in_background(
            kv_store.update, "list", lambda value: [*(value or []), "second"]
        )
        wait_for_lock_waiter(first_update)
        upsert_kv_store_row__no_commit(first_update, "list", [*before, "first"])
        first_update.commit()
        wait_on_background(second_update)

    assert kv_store.load("list", refresh_cache=True) == [*before, "first", "second"]


def test_an_update_holds_no_connection_while_it_clears_the_cache(
    pg_cache: PostgresCacheBackend,
) -> None:
    """The Postgres cache takes a connection of its own. An update that holds one
    meanwhile can wait for a pool that its own request emptied."""
    cache = MagicMock(spec=CacheBackend, wraps=pg_cache)
    kv = PgRedisKVStore(cache=cache)
    kv.store("list", ["old"])
    seen: list[object] = []

    def delete_key(key: str) -> None:
        with get_session_with_tenant(
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
        ) as other:
            # Raises when the update still holds the row lock.
            seen.append(
                other.scalar(
                    select(KVStore.value)
                    .where(KVStore.key == "list")
                    .with_for_update(nowait=True)
                )
            )
        pg_cache.delete(key)

    cache.delete.side_effect = delete_key

    kv.update("list", lambda _value: ["new"])

    assert seen == [["new"]]
    assert kv.load("list") == ["new"]


def test_an_invitation_is_read_past_a_stale_cache(
    kv_store: PgRedisKVStore,
    pg_cache: PostgresCacheBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("onyx.auth.invited_users.get_kv_store", lambda: kv_store)
    add_invited_users(["alice@example.com", "bob@example.com"])
    pg_cache.set(
        REDIS_KEY_PREFIX + KV_USER_STORE_KEY, json.dumps(["alice@example.com"])
    )

    assert get_invited_users() == ["alice@example.com", "bob@example.com"]
