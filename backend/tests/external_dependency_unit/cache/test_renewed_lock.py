"""RenewedCacheLock against the real cache."""

import threading
import time
from collections.abc import Iterator
from unittest.mock import patch
from uuid import uuid4

import pytest

from onyx.cache import renewed_lock
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend, CacheLockLostError
from onyx.cache.renewed_lock import LEASE_SECONDS, RenewedCacheLock
from shared_configs.contextvars import POSTGRES_DEFAULT_SCHEMA

_WAIT_SECONDS = 10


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
    with patch.object(renewed_lock, "_RENEW_INTERVAL_SECONDS", 0.01):
        yield


def _shorten(cache: CacheBackend, name: str) -> None:
    """Most of the lease is over."""
    raw = cache.get(name)
    assert raw is not None
    assert cache.renew_if_value(name, raw, 20)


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
    lock = RenewedCacheLock(cache, name, 3600)
    renewed = threading.Event()
    real_extend = lock._lock.extend

    def extend(seconds: float) -> None:
        real_extend(seconds)
        renewed.set()

    with patch.object(lock._lock, "extend", extend):
        assert lock.acquire(blocking=False)
        _shorten(cache, name)
        renewed.clear()
        assert renewed.wait(_WAIT_SECONDS)
        assert cache.ttl(name) > 20
        heartbeat = lock._heartbeat
        lock.release()
    assert heartbeat is not None and heartbeat._thread is not None
    assert not heartbeat._thread.is_alive()
    assert RenewedCacheLock(cache, name, 1).acquire(blocking=False)


@pytest.mark.usefixtures("quick_renewals")
def test_a_holder_that_hangs_is_not_renewed_past_its_limit(
    cache: CacheBackend, name: str
) -> None:
    lock = RenewedCacheLock(cache, name, 3600)
    assert lock.acquire(blocking=False)
    heartbeat = lock._heartbeat
    assert heartbeat is not None
    lock._hold_until = time.monotonic()
    assert heartbeat.lost.wait(_WAIT_SECONDS)
    lock.release()


@pytest.mark.usefixtures("quick_renewals")
def test_a_lost_lock_is_not_taken_back(cache: CacheBackend, name: str) -> None:
    lock = RenewedCacheLock(cache, name, 3600)
    assert lock.acquire(blocking=False)
    heartbeat = lock._heartbeat
    assert heartbeat is not None
    cache.delete(name)
    successor = RenewedCacheLock(cache, name, 1)
    assert successor.acquire(blocking=False)
    assert heartbeat.lost.wait(_WAIT_SECONDS)
    assert not lock.owned()
    with pytest.raises(CacheLockLostError):
        lock.extend(3600)
    with pytest.raises(CacheLockLostError):
        lock.release()
    assert successor.owned()
    successor.release()


def test_a_short_hold_starts_no_thread(cache: CacheBackend, name: str) -> None:
    lock = RenewedCacheLock(cache, name, LEASE_SECONDS)
    assert lock.acquire(blocking=False)
    assert lock._heartbeat is None
    lock.release()
