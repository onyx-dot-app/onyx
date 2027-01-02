from __future__ import annotations

import builtins
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager

import pytest

from onyx.cache.interface import CacheBackend, CacheLock
from onyx.integrations.models import CallCredentials
from onyx.key_value_store.interface import KeyValueStore, KvKeyNotFoundError
from onyx.server.features.lifecycle_emails import sent_record
from onyx.utils.special_types import JSON_ro


class FakeLock(CacheLock):
    def __init__(self) -> None:
        self._owned = False

    def acquire(
        self,
        blocking: bool = True,
        blocking_timeout: float | None = None,
    ) -> bool:
        _ = blocking
        _ = blocking_timeout
        if self._owned:
            return False
        self._owned = True
        return True

    def release(self) -> None:
        self._owned = False

    def extend(self, ttl_seconds: float) -> None:
        pass

    def owned(self) -> bool:
        return self._owned


class FakeCache(CacheBackend):
    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}
        self.sets: dict[str, set[bytes]] = {}
        self.expiring_sets: dict[str, dict[str, float]] = {}
        self.expiries: dict[str, int] = {}
        self.locks: dict[str, FakeLock] = {}

    def get(self, key: str) -> bytes | None:
        return self.store.get(key)

    def getdel(self, key: str) -> bytes | None:
        self.expiries.pop(key, None)
        return self.store.pop(key, None)

    def set(
        self,
        key: str,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> None:
        self.store[key] = value if isinstance(value, bytes) else str(value).encode()
        if ex is not None:
            self.expiries[key] = ex

    def set_if_absent(
        self,
        key: str,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> bool:
        if key in self.store:
            return False
        self.set(key, value, ex=ex)
        return True

    def replace_if_value(
        self,
        key: str,
        expected: bytes,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> bool:
        if self.store.get(key) != expected:
            return False
        self.expiries.pop(key, None)
        self.set(key, value, ex=ex)
        return True

    def incr(self, key: str, ex: int | None = None) -> int:
        count = int(self.store.get(key, b"0")) + 1
        self.store[key] = str(count).encode()
        if ex is not None:
            self.expiries[key] = ex
        return count

    def decr(self, key: str) -> int:
        count = int(self.store.get(key, b"0")) - 1
        self.store[key] = str(count).encode()
        return count

    def delete(self, key: str) -> None:
        self.store.pop(key, None)
        self.sets.pop(key, None)
        self.expiries.pop(key, None)

    def delete_if_value(self, key: str, expected: bytes) -> bool:
        if self.store.get(key) != expected:
            return False
        self.delete(key)
        return True

    def delete_prefix(self, prefix: str) -> None:
        if not prefix:
            raise ValueError("Cache deletion requires a nonempty prefix")
        for key in list(self.store):
            if key.startswith(prefix):
                self.delete(key)

    def delete_all_keys(self) -> None:
        self.store.clear()
        self.sets.clear()
        self.expiries.clear()

    def count_keys(self) -> int:
        return len(self.store.keys() | self.sets.keys())

    def exists_many(self, keys: Collection[str]) -> builtins.set[str]:
        return {key for key in keys if key in self.store}

    def set_add(self, key: str, member: str | bytes) -> None:
        value = member if isinstance(member, bytes) else member.encode()
        self.sets.setdefault(key, set()).add(value)

    def set_remove(self, key: str, member: str | bytes) -> None:
        value = member if isinstance(member, bytes) else member.encode()
        self.sets.get(key, set()).discard(value)

    def set_contains(self, key: str, member: str | bytes) -> bool:
        value = member if isinstance(member, bytes) else member.encode()
        return value in self.sets.get(key, set())

    def set_replace(self, key: str, members: Collection[str | bytes]) -> None:
        self.sets[key] = {
            member if isinstance(member, bytes) else member.encode()
            for member in members
        }

    def set_members(self, key: str, *, limit: int) -> list[bytes]:
        if limit < 1:
            raise ValueError("Cache set member limit must be positive")
        return list(self.sets.get(key, set()))[:limit]

    def expiring_set_add(self, key: str, member: str, ttl_s: int, cap: int) -> None:
        now = time.monotonic()
        members = {
            name: expiry
            for name, expiry in self.expiring_sets.get(key, {}).items()
            if expiry > now and name != member
        }
        members[member] = now + ttl_s
        newest = sorted(members.items(), key=lambda item: item[1], reverse=True)
        self.expiring_sets[key] = dict(newest[:cap])

    def expiring_set_members(self, key: str, *, limit: int) -> list[str]:
        if limit < 1:
            raise ValueError("Expiring set member limit must be positive")
        now = time.monotonic()
        members = self.expiring_sets.get(key, {})
        newest = sorted(members.items(), key=lambda item: item[1], reverse=True)
        return [name for name, expiry in newest if expiry > now][:limit]

    def expiring_set_remove(self, key: str, members: Collection[str]) -> None:
        for member in members:
            self.expiring_sets.get(key, {}).pop(member, None)

    def exists(self, key: str) -> bool:
        return key in self.store

    def expire(self, key: str, seconds: int) -> None:
        self.expiries[key] = seconds

    def renew_if_value(self, key: str, expected: bytes, seconds: int) -> bool:
        if self.get(key) != expected:
            return False
        self.expire(key, seconds)
        return True

    def ttl(self, key: str) -> int:
        return 60 if key in self.store else -2

    def lock(self, name: str, timeout: float | None = None) -> CacheLock:
        _ = timeout
        return self.locks.setdefault(name, FakeLock())

    def rpush(self, key: str, value: str | bytes) -> None:
        raise NotImplementedError

    def blpop(self, keys: list[str], timeout: int = 0) -> tuple[bytes, bytes] | None:
        raise NotImplementedError


NO_CREDENTIALS = CallCredentials(
    integration_id=0,
    auth_method=None,
    connection_id=None,
    connection_user_id=None,
    headers={},
)


class FakeKvStore(KeyValueStore):
    """An in-memory key-value store; ``writes`` counts the stores."""

    def __init__(self) -> None:
        self.data: dict[str, JSON_ro] = {}
        self.writes = 0

    def store(self, key: str, val: JSON_ro) -> None:
        self.data[key] = val
        self.writes += 1

    def load(self, key: str, refresh_cache: bool = False) -> JSON_ro:  # noqa: ARG002
        if key not in self.data:
            raise KvKeyNotFoundError()
        return self.data[key]

    def update(self, key: str, change: Callable[[JSON_ro | None], JSON_ro]) -> JSON_ro:
        value = change(self.data.get(key))
        self.store(key, value)
        return value

    def delete(self, key: str) -> None:
        self.data.pop(key, None)


@contextmanager
def no_lock(**_kwargs: object) -> Iterator[None]:
    """Stands in for ``cache_shared_lock``."""
    yield


def fake_sent_records(monkeypatch: pytest.MonkeyPatch) -> FakeKvStore:
    """Keeps lifecycle email sent records in memory, with no lock."""
    fake = FakeKvStore()
    monkeypatch.setattr(sent_record, "get_kv_store", lambda: fake)
    monkeypatch.setattr(sent_record, "cache_shared_lock", no_lock)
    monkeypatch.setattr(sent_record, "get_current_tenant_id", lambda: "tenant")
    return fake
