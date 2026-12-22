import builtins
from collections.abc import Collection
from uuid import uuid4

import pytest

from onyx.cache.interface import CacheBackend, CacheLock
from onyx.db.enums import ApprovalDecision
from onyx.sandbox_proxy.approval_cache import (
    _wake_key,
    wait_for_wake,
)


class _MemoryCache(CacheBackend):
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}
        self.sets: dict[str, set[bytes]] = {}
        self.expirations: list[tuple[str, int]] = []
        self.blpop_result: tuple[bytes, bytes] | None = None
        self.blpop_calls: list[tuple[list[str], int]] = []

    def get(self, key: str) -> bytes | None:
        return self.values.get(key)

    def getdel(self, key: str) -> bytes | None:
        return self.values.pop(key, None)

    def set(
        self,
        key: str,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> None:
        self.values[key] = str(value).encode()
        if ex is not None:
            self.expire(key, ex)

    def set_if_absent(
        self,
        key: str,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> bool:
        if key in self.values:
            return False
        self.set(key, value, ex=ex)
        return True

    def expire(self, key: str, seconds: int) -> None:
        self.expirations.append((key, seconds))

    def replace_if_value(
        self,
        key: str,  # noqa: ARG002
        expected: bytes,  # noqa: ARG002
        value: str | bytes | int | float,  # noqa: ARG002
        ex: int | None = None,  # noqa: ARG002
    ) -> bool:
        raise NotImplementedError

    def delete_if_value(self, key: str, expected: bytes) -> bool:  # noqa: ARG002
        raise NotImplementedError

    def incr(self, key: str, ex: int | None = None) -> int:  # noqa: ARG002
        count = int(self.values.get(key, b"0")) + 1
        self.values[key] = str(count).encode()
        return count

    def decr(self, key: str) -> int:
        count = int(self.values.get(key, b"0")) - 1
        self.values[key] = str(count).encode()
        return count

    def delete(self, key: str) -> None:
        self.values.pop(key, None)

    def delete_prefix(self, prefix: str) -> None:
        if not prefix:
            raise ValueError("Cache deletion requires a nonempty prefix")
        for key in list(self.values):
            if key.startswith(prefix):
                self.delete(key)

    def delete_all_keys(self) -> None:
        self.values.clear()
        self.sets.clear()

    def count_keys(self) -> int:
        return len(self.values.keys() | self.sets.keys())

    def exists_many(self, keys: Collection[str]) -> builtins.set[str]:
        return {key for key in keys if key in self.values}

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
        raise NotImplementedError

    def expiring_set_members(self, key: str, *, limit: int) -> list[str]:
        raise NotImplementedError

    def expiring_set_remove(self, key: str, members: Collection[str]) -> None:
        raise NotImplementedError

    def exists(self, key: str) -> bool:
        return key in self.values

    def renew_if_value(self, key: str, expected: bytes, seconds: int) -> bool:
        if self.get(key) != expected:
            return False
        self.expire(key, seconds)
        return True

    def ttl(self, key: str) -> int:  # noqa: ARG002
        raise NotImplementedError

    def lock(self, name: str, timeout: float | None = None) -> CacheLock:  # noqa: ARG002
        raise NotImplementedError

    def rpush(self, key: str, value: str | bytes) -> None:  # noqa: ARG002
        raise NotImplementedError

    def blpop(self, keys: list[str], timeout: int = 0) -> tuple[bytes, bytes] | None:
        self.blpop_calls.append((keys, timeout))
        return self.blpop_result


@pytest.mark.asyncio
async def test_wait_for_wake_uses_short_poll_timeout() -> None:
    cache = _MemoryCache()
    approval_id = uuid4()
    cache.blpop_result = (
        _wake_key(approval_id).encode(),
        ApprovalDecision.APPROVED.value.encode(),
    )

    decision = await wait_for_wake(approval_id, timeout_s=30, cache=cache)

    assert decision == ApprovalDecision.APPROVED
    assert cache.blpop_calls == [([_wake_key(approval_id)], 1)]
