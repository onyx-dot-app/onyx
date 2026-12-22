"""Expiring sets keep each member with its own TTL, read newest first, and
drop the members that expire first when the set is over its cap."""

import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import update

from onyx.cache.interface import CacheBackend
from onyx.cache.postgres_backend import PostgresCacheBackend
from onyx.cache.redis_backend import RedisCacheBackend
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import CacheStore


def _clear(cache: CacheBackend, key: str, members: list[str]) -> None:
    cache.expiring_set_remove(key, members)
    assert cache.expiring_set_members(key, limit=100) == []


def test_members_are_newest_first_renewed_and_removed(cache: CacheBackend) -> None:
    key = f"excluded:{uuid4().hex}"
    other_key = key + ":other"
    try:
        for member in ("a", "b", "c"):
            cache.expiring_set_add(key, member, 600, 10)
        cache.expiring_set_add(other_key, "kept", 600, 10)
        assert cache.expiring_set_members(key, limit=10) == ["c", "b", "a"]
        assert cache.expiring_set_members(key, limit=2) == ["c", "b"]

        # Renewing moves a member to the front and does not add a second copy.
        cache.expiring_set_add(key, "a", 600, 10)
        assert cache.expiring_set_members(key, limit=10) == ["a", "c", "b"]

        cache.expiring_set_remove(key, ["c", "missing"])
        cache.expiring_set_remove(key, [])
        assert cache.expiring_set_members(key, limit=10) == ["a", "b"]
        assert cache.expiring_set_members(other_key, limit=10) == ["kept"]
        with pytest.raises(ValueError, match="positive"):
            cache.expiring_set_members(key, limit=0)
    finally:
        _clear(cache, key, ["a", "b", "c"])
        _clear(cache, other_key, ["kept"])


def test_over_cap_the_member_that_expires_first_goes(cache: CacheBackend) -> None:
    key = f"excluded:{uuid4().hex}"
    members = ["long-1", "short", "long-2", "long-3"]
    try:
        cache.expiring_set_add(key, "long-1", 600, 3)
        cache.expiring_set_add(key, "short", 60, 3)
        cache.expiring_set_add(key, "long-2", 600, 3)
        assert set(cache.expiring_set_members(key, limit=10)) == {
            "long-1",
            "short",
            "long-2",
        }
        # The set is full: "short" expires first, so it goes, though
        # "long-1" is older.
        cache.expiring_set_add(key, "long-3", 600, 3)
        assert cache.expiring_set_members(key, limit=10) == [
            "long-3",
            "long-2",
            "long-1",
        ]

        many = [f"m{index}" for index in range(30)]
        for member in many:
            cache.expiring_set_add(key, member, 600, 5)
        assert cache.expiring_set_members(key, limit=100) == many[::-1][:5]
    finally:
        _clear(cache, key, members + [f"m{index}" for index in range(30)])


def test_redis_members_expire_and_the_key_expires_with_the_newest(
    redis_cache: RedisCacheBackend,
) -> None:
    key = f"excluded:{uuid4().hex}"
    try:
        redis_cache.expiring_set_add(key, "old", 100, 10)
        redis_cache.expiring_set_add(key, "new", 600, 10)
        assert 590 <= redis_cache.ttl(key) <= 600

        now = time.time()
        with patch("onyx.cache.redis_backend.time.time", return_value=now + 300):
            assert redis_cache.expiring_set_members(key, limit=10) == ["new"]
            # An add sweeps the expired member out of the set.
            redis_cache.expiring_set_add(key, "later", 600, 10)
        assert redis_cache.expiring_set_members(key, limit=10) == ["later", "new"]
    finally:
        redis_cache.delete(key)


def test_postgres_members_expire(pg_cache: PostgresCacheBackend) -> None:
    key = f"excluded:{uuid4().hex}"
    try:
        pg_cache.expiring_set_add(key, "old", 600, 10)
        pg_cache.expiring_set_add(key, "new", 600, 10)
        with get_session_with_current_tenant() as db_session:
            # Expire "old" by hand: its row is the one that holds its bytes.
            db_session.execute(
                update(CacheStore)
                .where(CacheStore.value == b"old", CacheStore.key.startswith("_x:"))
                .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
            )
            db_session.commit()
        assert pg_cache.expiring_set_members(key, limit=10) == ["new"]
        # The expired member does not count toward the cap.
        pg_cache.expiring_set_add(key, "newest", 600, 2)
        assert pg_cache.expiring_set_members(key, limit=10) == ["newest", "new"]
    finally:
        _clear(pg_cache, key, ["old", "new", "newest"])
