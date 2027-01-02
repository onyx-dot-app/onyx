import contextlib
import threading
from collections.abc import Generator
from uuid import uuid4

from onyx.cache.interface import CACHE_TRANSIENT_ERRORS, CacheBackend
from onyx.utils.lease_heartbeat import LeaseHeartbeat
from onyx.utils.logger import setup_logger

logger = setup_logger()

# A killed holder blocks the next one for at most one lease.
_LEASE_S = 90
_RENEW_INTERVAL_S = 15
# A holder whose thread hangs loses the lease after this.
_MAX_HOLD_S = 6 * 60 * 60


@contextlib.contextmanager
def cache_lease(cache: CacheBackend, key: str) -> Generator[bool, None, None]:
    """Try to hold `key` until the block ends, and yield whether it is held. Does
    not wait for another holder.

    The lease is short and a background thread renews it, so the work can take
    longer than the lease. When the cache lost the key (an outage, a restart),
    the holder takes it again unless another process did.

    A holder that was frozen for longer than the lease can run next to its
    successor. Work that must not overlap needs its own check, such as
    `document_write_lock`.
    """
    token = uuid4().hex.encode()
    released = False
    # Keeps a slow renewal from taking the key again after its release.
    renewing = threading.Lock()

    def take() -> bool:
        return cache.set_if_absent(key, token, ex=_LEASE_S)

    def renew() -> bool:
        with renewing:
            return not released and (
                cache.renew_if_value(key, token, _LEASE_S) or take()
            )

    if not take():
        yield False
        return

    heartbeat = LeaseHeartbeat(
        name=key,
        renew=renew,
        interval=_RENEW_INTERVAL_S,
        max_silence=_LEASE_S,
        max_duration=_MAX_HOLD_S,
    )
    try:
        with heartbeat:
            yield True
    finally:
        try:
            with renewing:
                released = True
                cache.delete_if_value(key, token)
        except CACHE_TRANSIENT_ERRORS:
            logger.warning(
                "Could not release %s; it expires with its lease", key, exc_info=True
            )
