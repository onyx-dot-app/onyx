import abc
import builtins
from collections.abc import Collection

from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

TTL_KEY_NOT_FOUND = -2
TTL_NO_EXPIRY = -1

CACHE_TRANSIENT_ERRORS: tuple[type[Exception], ...] = (RedisError, SQLAlchemyError)
"""
Exception types that represent transient cache connectivity / operational
failures. Callers that want to fail-open (or fail-closed) on cache errors should
catch this tuple instead of bare ``Exception``.

When adding a new ``CacheBackend`` implementation, add its transient error base
class(es) here so all call-sites pick it up automatically.
"""


class CacheLockLostError(Exception):
    """The lock's lease expired (or was taken over) while we thought we held
    it — mutual exclusion is already gone, unlike CACHE_TRANSIENT_ERRORS."""


class CacheLockAcquisitionError(Exception):
    """A shared cache lock could not be acquired within the allotted wait — a
    concurrent holder still owns it. Distinct from CacheLockLostError, which is
    about losing a lock already held."""


class CacheLock(abc.ABC):
    """Abstract distributed lock returned by CacheBackend.lock()."""

    @abc.abstractmethod
    def acquire(
        self,
        blocking: bool = True,
        blocking_timeout: float | None = None,
    ) -> bool:
        raise NotImplementedError

    @abc.abstractmethod
    def release(self) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def extend(self, ttl_seconds: float) -> None:
        """Reset the lock's expiry to *ttl_seconds* from now. Only valid while owned."""
        raise NotImplementedError

    @abc.abstractmethod
    def owned(self) -> bool:
        raise NotImplementedError

    def __enter__(self) -> "CacheLock":
        if not self.acquire():
            raise RuntimeError("Failed to acquire lock")
        return self

    def __exit__(self, *args: object) -> None:
        self.release()


class CacheBackend(abc.ABC):
    """Thin abstraction over a cache with TTL, locks, sets, and blocking lists.

    Covers the subset of Redis operations used outside of Celery. When
    CACHE_BACKEND=postgres, a PostgreSQL-backed implementation is used instead.
    """

    # -- basic key/value ---------------------------------------------------

    @abc.abstractmethod
    def get(self, key: str) -> bytes | None:
        raise NotImplementedError

    @abc.abstractmethod
    def getdel(self, key: str) -> bytes | None:
        """Atomically return and remove an unexpired value."""
        raise NotImplementedError

    @abc.abstractmethod
    def set(
        self,
        key: str,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def set_if_absent(
        self,
        key: str,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> bool:
        """Set a value only if no unexpired value uses the key."""
        raise NotImplementedError

    @abc.abstractmethod
    def replace_if_value(
        self,
        key: str,
        expected: bytes,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> bool:
        """Atomically replace an unexpired value only while it equals ``expected``.

        ``ex=None`` stores the new value without a TTL. Returns whether it replaced.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def incr(self, key: str, ex: int | None = None) -> int:
        """Atomically add 1 to an integer counter and return the new count.

        A missing or expired key counts from 0. ``ex`` sets the TTL on every
        call; ``None`` keeps the TTL the key has.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def decr(self, key: str) -> int:
        """Atomically subtract 1 from an integer counter and return the new count.

        A missing or expired key counts from 0. The key keeps its TTL.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def delete(self, key: str) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def delete_if_value(self, key: str, expected: bytes) -> bool:
        """Atomically delete an unexpired value only while it equals ``expected``."""
        raise NotImplementedError

    @abc.abstractmethod
    def delete_prefix(self, prefix: str) -> None:
        """Delete tenant-local keys with this literal, nonempty prefix.

        Concurrent writers can add keys during deletion. Callers must stop or
        fence writers before using this operation for teardown.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def delete_all_keys(self) -> None:
        """Delete every entry in this backend's namespace (its tenant).

        Concurrent writers can add entries during deletion. Callers must stop
        or fence writers before using this operation for teardown.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def count_keys(self) -> int:
        """Number of unexpired entries in this backend's namespace (its tenant).

        Zero means the namespace is empty; other values differ by backend (Redis
        counts keys and can count a key twice, PostgreSQL counts rows, one per
        set member). Redis walks its whole keyspace to answer.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def exists(self, key: str) -> bool:
        raise NotImplementedError

    @abc.abstractmethod
    def exists_many(self, keys: Collection[str]) -> builtins.set[str]:
        """Return existing keys without reading their values."""
        raise NotImplementedError

    # -- sets --------------------------------------------------------------

    @abc.abstractmethod
    def set_add(self, key: str, member: str | bytes) -> None:
        """Add a member atomically; adding an existing member does nothing.

        Use set_* methods for collections. Key/value and TTL methods do not
        address their PostgreSQL member rows.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def set_remove(self, key: str, member: str | bytes) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def set_contains(self, key: str, member: str | bytes) -> bool:
        raise NotImplementedError

    @abc.abstractmethod
    def set_replace(self, key: str, members: Collection[str | bytes]) -> None:
        """Atomically replace every member. An empty collection clears the set."""
        raise NotImplementedError

    @abc.abstractmethod
    def set_members(self, key: str, *, limit: int) -> list[bytes]:
        """Read at most limit members without removing them. Ordering is unspecified."""
        raise NotImplementedError

    # -- expiring sets -----------------------------------------------------

    @abc.abstractmethod
    def expiring_set_add(self, key: str, member: str, ttl_s: int, cap: int) -> None:
        """Add or renew a member with its own TTL. Past cap, the members that
        expire first go first. The key itself expires with its newest member.

        Use a key with expiring_set_* methods only. Redis stores the set under
        the key itself, so other methods on the same key fail or mix data.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def expiring_set_members(self, key: str, *, limit: int) -> list[str]:
        """Unexpired members, newest first, at most limit."""
        raise NotImplementedError

    @abc.abstractmethod
    def expiring_set_remove(self, key: str, members: Collection[str]) -> None:
        """Remove the members. A member that is not in the set is ignored."""
        raise NotImplementedError

    # -- TTL ---------------------------------------------------------------

    @abc.abstractmethod
    def expire(self, key: str, seconds: int) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def renew_if_value(self, key: str, expected: bytes, seconds: int) -> bool:
        """Reset an unexpired key's TTL to ``seconds`` only while it holds ``expected``.

        Returns whether the key was renewed.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def ttl(self, key: str) -> int:
        """Return remaining TTL in seconds.

        Returns ``TTL_NO_EXPIRY`` (-1) if key exists without expiry,
        ``TTL_KEY_NOT_FOUND`` (-2) if key is missing or expired.
        """
        raise NotImplementedError

    # -- distributed lock --------------------------------------------------

    @abc.abstractmethod
    def lock(self, name: str, timeout: float | None = None) -> CacheLock:
        raise NotImplementedError

    # -- blocking list (used by MCP OAuth BLPOP pattern) -------------------

    @abc.abstractmethod
    def rpush(self, key: str, value: str | bytes) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def blpop(self, keys: list[str], timeout: int = 0) -> tuple[bytes, bytes] | None:
        """Block until a value is available on one of *keys*, or *timeout* expires.

        Returns ``(key, value)`` or ``None`` on timeout.
        """
        raise NotImplementedError
