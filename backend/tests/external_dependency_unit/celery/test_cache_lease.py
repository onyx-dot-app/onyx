"""The lease that keeps two workers off one user file (real Redis)."""

import threading
from collections.abc import Generator
from unittest.mock import patch
from uuid import uuid4

import pytest

from onyx.cache import lease
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.cache.lease import cache_lease
from onyx.redis.redis_pool import get_redis_client
from onyx.utils.lease_heartbeat import LeaseHeartbeat
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE

_OTHER = b"other"
_LEASE_S = 1
_HEARTBEATS_PER_S = 10


@pytest.fixture
def cache(
    tenant_context: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> CacheBackend:
    monkeypatch.setattr(lease, "_LEASE_S", _LEASE_S)
    monkeypatch.setattr(lease, "_RENEW_INTERVAL_S", 1 / _HEARTBEATS_PER_S)
    return get_cache_backend()


@pytest.fixture
def key(cache: CacheBackend) -> Generator[str, None, None]:
    name = f"test_lease:{uuid4().hex}"
    yield name
    cache.delete(name)


def _wait_for_heartbeats(cache: CacheBackend, count: int) -> None:
    """Returns after the heartbeat tried `count` more times to renew the lease."""
    done = threading.Event()
    calls = 0
    renew = cache.renew_if_value

    def counted(key: str, expected: bytes, seconds: int) -> bool:
        nonlocal calls
        renewed = renew(key, expected, seconds)
        calls += 1
        # One more than `count`: what follows the last counted try is done too.
        if calls > count:
            done.set()
        return renewed

    with patch.object(cache, "renew_if_value", counted):
        assert done.wait(timeout=10)


def test_lease_outlives_its_length_and_is_released(
    cache: CacheBackend, key: str
) -> None:
    with cache_lease(cache, key) as held:
        assert held
        _wait_for_heartbeats(cache, 2 * _LEASE_S * _HEARTBEATS_PER_S)
        with cache_lease(cache, key) as second:
            assert not second
        # The refused holder did not release the lease of the first.
        assert cache.exists(key)
    assert not cache.exists(key)


def test_lease_is_taken_again_after_the_cache_lost_it(
    cache: CacheBackend, key: str
) -> None:
    with cache_lease(cache, key):
        cache.delete(key)
        _wait_for_heartbeats(cache, 1)
        assert cache.exists(key)
    assert not cache.exists(key)


def test_lease_of_a_successor_is_left_alone(cache: CacheBackend, key: str) -> None:
    with (
        patch.object(cache, "set_if_absent", wraps=cache.set_if_absent) as take,
        cache_lease(cache, key),
    ):
        first_try = take.call_count
        cache.set(key, _OTHER, ex=30)
        # The heartbeat stops after the first refusal.
        tried = threading.Event()
        take.side_effect = lambda *_, **__: tried.set()
        assert tried.wait(timeout=10)
        assert take.call_count == first_try + 1
    assert cache.get(key) == _OTHER


def test_a_slow_renewal_does_not_take_a_released_lease(
    cache: CacheBackend, key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads: list[threading.Thread] = []

    def stop_without_waiting(heartbeat: LeaseHeartbeat) -> None:
        heartbeat._stop.set()
        if heartbeat._thread is not None:
            threads.append(heartbeat._thread)

    monkeypatch.setattr(LeaseHeartbeat, "stop", stop_without_waiting)
    renewing = threading.Event()
    renew = cache.renew_if_value

    def slow(key: str, expected: bytes, seconds: int) -> bool:
        renewing.set()
        # The holder leaves the block meanwhile and waits to release the lease.
        threading.Event().wait(0.3)
        renew(key, expected, seconds)
        return False

    with patch.object(cache, "renew_if_value", slow), cache_lease(cache, key):
        assert renewing.wait(timeout=10)
    # The renewal must be over before the check: it is what could take the key.
    [thread] = threads
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert not cache.exists(key)


def test_lease_and_redis_lock_of_an_older_worker_exclude_each_other(
    cache: CacheBackend, key: str
) -> None:
    """During a rolling upgrade old workers still use a Redis lock on the key."""
    redis_client = get_redis_client(tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    old_lock = redis_client.lock(key, timeout=30)
    with cache_lease(cache, key):
        assert not old_lock.acquire(blocking=False)
    assert old_lock.acquire(blocking=False)
    with cache_lease(cache, key) as held:
        assert not held
    assert old_lock.owned()
    old_lock.release()
