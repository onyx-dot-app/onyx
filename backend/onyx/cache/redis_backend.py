import builtins
import math
import time
from collections.abc import Collection
from itertools import batched, islice

from redis.exceptions import LockNotOwnedError
from redis.lock import Lock as RedisLock

from onyx.cache.interface import CacheBackend, CacheLock, CacheLockLostError
from onyx.redis.tenant_redis_client import TenantRedisClient

_DELETE_BATCH_SIZE = 100
_SET_SCAN_BATCH_SIZE = 100
# Counting and clearing a namespace read the whole keyspace, so they ask for
# larger pages.
_COUNT_SCAN_BATCH_SIZE = 4096
_EXISTS_BATCH_SIZE = 1000
_SET_REPLACE_BATCH_SIZE = 1000

# KEYS[1] = the set; ARGV = now, member expiry, cap, member. One script, so the
# sweep of expired members, the add, the cap and the key's expiry are atomic.
_EXPIRING_SET_ADD_SCRIPT = """
local key = KEYS[1]
redis.call('ZREMRANGEBYSCORE', key, '-inf', ARGV[1])
redis.call('ZADD', key, ARGV[2], ARGV[4])
local extra = redis.call('ZCARD', key) - tonumber(ARGV[3])
if extra > 0 then
    redis.call('ZREMRANGEBYRANK', key, 0, extra - 1)
end
local newest = redis.call('ZRANGE', key, -1, -1, 'WITHSCORES')
redis.call('PEXPIREAT', key, math.ceil(tonumber(newest[2]) * 1000))
return 1
"""


class RedisCacheLock(CacheLock):
    """Wraps ``redis.lock.Lock`` behind the ``CacheLock`` interface."""

    def __init__(self, lock: RedisLock) -> None:
        self._lock = lock

    def acquire(
        self,
        blocking: bool = True,
        blocking_timeout: float | None = None,
    ) -> bool:
        return bool(
            self._lock.acquire(
                blocking=blocking,
                blocking_timeout=blocking_timeout,
            )
        )

    def release(self) -> None:
        try:
            self._lock.release()
        except LockNotOwnedError as error:
            raise CacheLockLostError(str(error)) from error

    def extend(self, ttl_seconds: float) -> None:
        try:
            # redis-py extend takes int seconds; ceil so the lease is never shortened.
            self._lock.extend(math.ceil(ttl_seconds), replace_ttl=True)
        except LockNotOwnedError as e:
            raise CacheLockLostError(str(e)) from e

    def owned(self) -> bool:
        return bool(self._lock.owned())


class RedisCacheBackend(CacheBackend):
    """``CacheBackend`` implementation that delegates to a tenant Redis client.

    ``TenantRedisClient`` applies the tenant prefix to every command and pipeline.
    """

    def __init__(self, redis_client: TenantRedisClient) -> None:
        self._r = redis_client

    # -- basic key/value ---------------------------------------------------

    def get(self, key: str) -> bytes | None:
        return self._r.get(key)

    def getdel(self, key: str) -> bytes | None:
        return self._r.getdel(key)

    def set(
        self,
        key: str,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> None:
        self._r.set(key, value, ex=ex)

    def set_if_absent(
        self,
        key: str,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> bool:
        return bool(self._r.set(key, value, ex=ex, nx=True))

    def replace_if_value(
        self,
        key: str,
        expected: bytes,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> bool:
        return self._r.replace_if_value(key, expected, value, ex)

    def incr(self, key: str, ex: int | None = None) -> int:
        if ex is None:
            return int(self._r.incr(key))
        # One transaction: a counter whose EXPIRE never lands would never reset.
        with self._r.pipeline(transaction=True) as pipeline:
            pipeline.incr(key)
            pipeline.expire(key, ex)
            count, _ = pipeline.execute()
        return int(count)

    def decr(self, key: str) -> int:
        return int(self._r.incr(key, -1))

    def delete(self, key: str) -> None:
        self._r.delete(key)

    def delete_if_value(self, key: str, expected: bytes) -> bool:
        return self._r.delete_if_value(key, expected)

    def delete_prefix(self, prefix: str) -> None:
        if not prefix:
            raise ValueError("Cache deletion requires a nonempty prefix")
        pattern = (
            "".join("\\" + char if char in "\\*?[]" else char for char in prefix) + "*"
        )
        batch: list[bytes] = []
        for key in self._r.scan_iter(match=pattern):
            batch.append(key)
            if len(batch) == _DELETE_BATCH_SIZE:
                self._r.delete(*batch)
                batch.clear()
        if batch:
            self._r.delete(*batch)

    def delete_all_keys(self) -> None:
        self._r.delete_namespace(count=_COUNT_SCAN_BATCH_SIZE)

    def count_keys(self) -> int:
        # With no pattern, the tenant client scans only its own `{prefix}:*` keys.
        return sum(1 for _ in self._r.scan_iter(count=_COUNT_SCAN_BATCH_SIZE))

    def exists(self, key: str) -> bool:
        return bool(self._r.exists(key))

    def exists_many(self, keys: Collection[str]) -> builtins.set[str]:
        existing: set[str] = set()
        for names in batched(keys, _EXISTS_BATCH_SIZE, strict=False):
            with self._r.pipeline(transaction=False) as pipeline:
                for name in names:
                    pipeline.exists(name)
                results = pipeline.execute()
            existing.update(
                name for name, exists in zip(names, results, strict=True) if exists
            )
        return existing

    def set_add(self, key: str, member: str | bytes) -> None:
        self._r.sadd(key, member)

    def set_remove(self, key: str, member: str | bytes) -> None:
        self._r.srem(key, member)

    def set_contains(self, key: str, member: str | bytes) -> bool:
        return bool(self._r.sismember(key, member))

    def set_replace(self, key: str, members: Collection[str | bytes]) -> None:
        with self._r.pipeline(transaction=True) as pipeline:
            pipeline.delete(key)
            for names in batched(members, _SET_REPLACE_BATCH_SIZE, strict=False):
                pipeline.sadd(key, *names)
            pipeline.execute()

    def set_members(self, key: str, *, limit: int) -> list[bytes]:
        if limit < 1:
            raise ValueError("Cache set member limit must be positive")
        return list(islice(self._r.sscan_iter(key, count=_SET_SCAN_BATCH_SIZE), limit))

    # -- expiring sets -----------------------------------------------------
    # A sorted set; the score of each member is its expiry in epoch seconds.

    def expiring_set_add(self, key: str, member: str, ttl_s: int, cap: int) -> None:
        if ttl_s < 1 or cap < 1:
            raise ValueError("Expiring set TTL and cap must be positive")
        now = time.time()
        self._r.eval(
            _EXPIRING_SET_ADD_SCRIPT,
            [key],
            [repr(now), repr(now + ttl_s), str(cap), member],
        )

    def expiring_set_members(self, key: str, *, limit: int) -> list[str]:
        if limit < 1:
            raise ValueError("Expiring set member limit must be positive")
        now = time.time()
        # Expired members have the lowest scores, so they sort last.
        newest = self._r.zrange(key, 0, limit - 1, desc=True, withscores=True)
        return [
            member.decode() if isinstance(member, bytes) else str(member)
            for member, score in newest
            if score > now
        ]

    def expiring_set_remove(self, key: str, members: Collection[str]) -> None:
        if members:
            self._r.zrem(key, *members)

    # -- TTL ---------------------------------------------------------------

    def expire(self, key: str, seconds: int) -> None:
        self._r.expire(key, seconds)

    def renew_if_value(self, key: str, expected: bytes, seconds: int) -> bool:
        return self._r.renew_if_value(key, expected, seconds)

    def ttl(self, key: str) -> int:
        return self._r.ttl(key)

    # -- distributed lock --------------------------------------------------

    def lock(self, name: str, timeout: float | None = None) -> CacheLock:
        return RedisCacheLock(self._r.lock(name, timeout=timeout, thread_local=False))

    # -- blocking list (MCP OAuth BLPOP pattern) ---------------------------

    def rpush(self, key: str, value: str | bytes) -> None:
        self._r.rpush(key, value)

    def blpop(self, keys: list[str], timeout: int = 0) -> tuple[bytes, bytes] | None:
        return self._r.blpop(keys, timeout=timeout)
