import threading
import time

from onyx.cache.interface import CacheBackend, CacheLock, CacheLockLostError
from onyx.utils.lease_heartbeat import LeaseHeartbeat

LEASE_SECONDS = 90.0
RENEW_INTERVAL_SECONDS = 20.0


class RenewedCacheLock(CacheLock):
    """A cache lock that a killed holder blocks for at most one short lease.

    A background thread renews the lease while the holder runs. The holder
    keeps the lock for at most `hold_seconds` from the acquire, and `extend`
    starts a new limit, so a holder that hangs still loses it. A hold that
    fits in one lease starts no thread.

    A holder that was frozen for longer than the lease can run next to its
    successor. It must check `owned` before it commits.
    """

    def __init__(self, cache: CacheBackend, name: str, hold_seconds: float) -> None:
        self._name = name
        self._hold_seconds = hold_seconds
        self._hold_until = 0.0
        self._lock = cache.lock(name, timeout=min(hold_seconds, LEASE_SECONDS))
        self._heartbeat: LeaseHeartbeat | None = None
        # Keeps a slow renewal from putting an older limit over a new one.
        self._extending = threading.Lock()

    def acquire(
        self, blocking: bool = True, blocking_timeout: float | None = None
    ) -> bool:
        if not self._lock.acquire(blocking, blocking_timeout):
            return False
        self._start_hold(self._hold_seconds)
        return True

    def release(self) -> None:
        self._stop_heartbeat()
        self._lock.release()

    def extend(self, ttl_seconds: float) -> None:
        self._stop_heartbeat()
        with self._extending:
            self._lock.extend(min(ttl_seconds, LEASE_SECONDS))
            self._start_hold(ttl_seconds)

    def owned(self) -> bool:
        return self._lock.owned()

    def _start_hold(self, seconds: float) -> None:
        self._hold_until = time.monotonic() + seconds
        if seconds <= LEASE_SECONDS:
            return
        self._heartbeat = LeaseHeartbeat(
            name=self._name,
            renew=self._renew,
            interval=RENEW_INTERVAL_SECONDS,
            max_silence=LEASE_SECONDS,
            # `_renew` ends the hold.
            max_duration=None,
        )
        self._heartbeat.start()

    def _stop_heartbeat(self) -> None:
        if self._heartbeat is not None:
            self._heartbeat.stop()
            self._heartbeat = None

    def _renew(self) -> bool:
        with self._extending:
            left = self._hold_until - time.monotonic()
            if left <= 0:
                return False
            try:
                self._lock.extend(min(left, LEASE_SECONDS))
            except CacheLockLostError:
                return False
            return True
