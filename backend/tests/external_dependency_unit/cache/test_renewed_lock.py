"""RenewedCacheLock against the real cache."""

import threading
from collections.abc import Iterator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.cache import renewed_lock
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend, CacheLock, CacheLockLostError
from onyx.cache.renewed_lock import LEASE_SECONDS, RenewedCacheLock
from shared_configs.contextvars import POSTGRES_DEFAULT_SCHEMA

_WAIT_SECONDS = 10


class _WatchedLock(CacheLock):
    """A real lock that tells when it was renewed or found lost."""

    def __init__(self, lock: CacheLock) -> None:
        self._real = lock
        self.renewed = threading.Event()
        self.lost = threading.Event()

    def acquire(
        self, blocking: bool = True, blocking_timeout: float | None = None
    ) -> bool:
        return self._real.acquire(blocking, blocking_timeout)

    def release(self) -> None:
        self._real.release()

    def owned(self) -> bool:
        return self._real.owned()

    def extend(self, ttl_seconds: float) -> None:
        try:
            self._real.extend(ttl_seconds)
        except CacheLockLostError:
            self.lost.set()
            raise
        self.renewed.set()


@pytest.fixture
def cache() -> CacheBackend:
    return get_cache_backend(tenant_id=POSTGRES_DEFAULT_SCHEMA)


@pytest.fixture
def name(cache: CacheBackend) -> Iterator[str]:
    name = f"renewed-lock-test:{uuid4()}"
    yield name
    cache.delete(name)


@pytest.fixture
def quick_renewals() -> Iterator[None]:
    with patch.object(renewed_lock, "RENEW_INTERVAL_SECONDS", 0.01):
        yield


def _watched(cache: CacheBackend, name: str) -> tuple[RenewedCacheLock, _WatchedLock]:
    watched = _WatchedLock(cache.lock(name, timeout=LEASE_SECONDS))
    source = MagicMock(spec=CacheBackend)
    source.lock.return_value = watched
    return RenewedCacheLock(source, name, 3600), watched


def test_a_long_hold_starts_with_one_short_lease(
    cache: CacheBackend, name: str
) -> None:
    lock = RenewedCacheLock(cache, name, 3600)
    assert lock.acquire(blocking=False)
    assert 0 < cache.ttl(name) <= LEASE_SECONDS
    lock.extend(7200)
    assert 0 < cache.ttl(name) <= LEASE_SECONDS
    lock.release()
    assert cache.get(name) is None


@pytest.mark.usefixtures("quick_renewals")
def test_the_lease_is_renewed_until_the_release(cache: CacheBackend, name: str) -> None:
    threads = threading.active_count()
    lock, watched = _watched(cache, name)
    assert lock.acquire(blocking=False)
    raw = cache.get(name)
    assert raw is not None
    # Most of the lease is over.
    assert cache.renew_if_value(name, raw, 20)
    watched.renewed.clear()
    assert watched.renewed.wait(_WAIT_SECONDS)
    assert cache.ttl(name) > 20

    lock.release()
    assert threading.active_count() == threads
    assert cache.get(name) is None


@pytest.mark.usefixtures("quick_renewals")
def test_a_holder_that_hangs_loses_the_lock_at_its_limit(
    cache: CacheBackend, name: str
) -> None:
    with patch.object(renewed_lock, "LEASE_SECONDS", 1):
        hanging = RenewedCacheLock(cache, name, 1.5)
        assert hanging.acquire(blocking=False)
        successor = RenewedCacheLock(cache, name, 1)
        assert successor.acquire(blocking_timeout=_WAIT_SECONDS)
    assert not hanging.owned()


@pytest.mark.usefixtures("quick_renewals")
def test_a_lost_lock_is_not_taken_back(cache: CacheBackend, name: str) -> None:
    lock, watched = _watched(cache, name)
    assert lock.acquire(blocking=False)
    cache.delete(name)
    successor = RenewedCacheLock(cache, name, LEASE_SECONDS)
    assert successor.acquire(blocking=False)

    assert watched.lost.wait(_WAIT_SECONDS)
    assert not lock.owned()
    with pytest.raises(CacheLockLostError):
        lock.extend(3600)
    with pytest.raises(CacheLockLostError):
        lock.release()
    assert successor.owned()
    successor.release()


def test_a_short_hold_starts_no_thread(cache: CacheBackend, name: str) -> None:
    threads = threading.active_count()
    lock = RenewedCacheLock(cache, name, LEASE_SECONDS)
    assert lock.acquire(blocking=False)
    assert threading.active_count() == threads
    lock.release()
