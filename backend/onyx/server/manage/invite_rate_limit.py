"""Rate limits for admin invite + remove-invited-user endpoints.

Defends against compromised-admin invite-spam and email-bomb abuse that
nginx IP-keyed `limit_req` cannot stop (per-pod counters in multi-replica
deployments, trivial IP rotation). Counters live in the tenant's cache
so multi-pod api-server instances share state and per-admin / per-tenant
quotas are enforced cluster-wide.

Check+increment runs under one cache lock per tenant, so two concurrent
replicas cannot both pass the pre-check and both increment past the limit.
When the cache is unavailable, or the lock is busy for too long, the rate
limiter fails open with a logged warning so core invite flows continue to
work.
"""

import time
from collections.abc import Callable
from typing import TypeVar
from uuid import UUID

from onyx.cache.interface import (
    CACHE_TRANSIENT_ERRORS,
    TTL_KEY_NOT_FOUND,
    TTL_NO_EXPIRY,
    CacheBackend,
    CacheLock,
    CacheLockLostError,
)
from onyx.configs.app_configs import (
    TRIAL_INVITES_PER_ADMIN_PER_DAY,
    TRIAL_INVITES_PER_TENANT_PER_DAY,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.models import (
    InviteRateLimitBucket,
    InviteRateLimitReceipt,
    InviteRateLimitRecord,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

_SECONDS_PER_MINUTE = 60
_SECONDS_PER_DAY = 24 * 60 * 60

# Rate limits apply to trial tenants only (enforced at call site). Paid tenants
# bypass entirely — their guardrails are seat limits and the per-admin lifetime
# counter. The limiter fails open when the cache is unavailable.
# The daily limits are settings, sized against the trial lifetime cap
# `NUM_FREE_TRIAL_USER_INVITES` and the invite -> remove -> invite bypass
# attack: they stay tight so a compromised or scripted trial admin cannot
# exceed the lifetime cap even across window rolls. The per-minute caps block
# burst automation while leaving headroom for a human typing emails by hand.
_INVITE_ADMIN_PER_MIN = 3
_REMOVE_ADMIN_PER_MIN = 3
_REMOVE_ADMIN_PER_DAY = 30

# Per-admin buckets are scoped by globally unique admin UUIDs. The tenant/day
# bucket also embeds the tenant_id directly so two tenants never share a bucket
# even when the keys collide post-prefixing — defence in depth alongside
# the per-tenant prefix the cache backend applies.
_INVITE_PUT_ADMIN_MIN_KEY = "ratelimit:invite_put:admin:{user_id}:min"
_INVITE_PUT_ADMIN_DAY_KEY = "ratelimit:invite_put:admin:{user_id}:day"
_INVITE_PUT_TENANT_DAY_KEY = "ratelimit:invite_put:tenant:{tenant_id}:day"
_INVITE_REMOVE_ADMIN_MIN_KEY = "ratelimit:invite_remove:admin:{user_id}:min"
_INVITE_REMOVE_ADMIN_DAY_KEY = "ratelimit:invite_remove:admin:{user_id}:day"

# Serializes check+increment for one tenant. The lease covers a few cache
# round trips; the wait bounds how long a request queues behind another.
_LOCK_KEY = "ratelimit:invite:lock"
_LOCK_LEASE_SECONDS = 10
_LOCK_WAIT_SECONDS = 5
# Longer than the lease: when this request's own release of the lock failed,
# the refund can still take the lock once the lease ends.
_REFUND_LOCK_WAIT_SECONDS = _LOCK_LEASE_SECONDS + 1

# Bounds each cache call of the limiter, so a stalled cache holds an invite
# request for seconds and the limiter then fails open.
INVITE_RATE_LIMIT_CACHE_TIMEOUT_S = 2.0

# A TTL is in whole seconds, so the same window can read as ending up to this
# much later than recorded. Far under the shortest window.
_WINDOW_END_SLACK_SECONDS = 2

_T = TypeVar("_T")


def _check_and_increment(
    cache: CacheBackend,
    buckets: list[InviteRateLimitBucket],
    lock: CacheLock,
    recorded: list[InviteRateLimitRecord],
) -> InviteRateLimitBucket | None:
    """Return the first bucket the request would exceed, or record the request.

    Each counter it writes is added to ``recorded``, so the caller knows what
    to refund when a later write fails.

    Checks every bucket before it increments any, so a rejected request does
    not consume budget. Buckets with limit <= 0 or increment <= 0 are skipped
    (a disabled tier). The TTL is set when a counter is created and kept on
    later increments (fixed window, not sliding). The caller holds ``lock``.
    Raises CacheLockLostError if the lease ended during the check, or if a
    counter changed after it was read. Counters written before that point stay,
    so the limiter can count high but never low.
    """
    active = [b for b in buckets if b.limit > 0 and b.increment > 0]
    raws: list[bytes | None] = []
    for bucket in active:
        raw = cache.get(bucket.key)
        if int(raw or 0) + bucket.increment > bucket.limit:
            return bucket
        raws.append(raw)
    if not lock.owned():
        raise CacheLockLostError("Invite rate limiter lock expired before the write")
    for bucket, raw in zip(active, raws, strict=True):
        remaining = cache.ttl(bucket.key) if raw is not None else TTL_KEY_NOT_FOUND
        # Each write is a compare-and-swap on the value read above. If the lease
        # ends here and another request counts first, the write fails and
        # cannot erase that request's increment.
        if raw is None or remaining == TTL_KEY_NOT_FOUND:
            # No counter, or its window ended after the read: start a new window.
            ttl_seconds = bucket.ttl_seconds
            stored = cache.set_if_absent(bucket.key, bucket.increment, ex=ttl_seconds)
        else:
            # Keep the window. A TTL of 0 is a window with under a second left.
            ttl_seconds = _kept_ttl(bucket, remaining)
            stored = cache.replace_if_value(
                bucket.key, raw, int(raw) + bucket.increment, ex=ttl_seconds
            )
        if not stored:
            raise CacheLockLostError(
                "Another request changed an invite counter during the write"
            )
        recorded.append(
            InviteRateLimitRecord(
                bucket=bucket, window_ends_at=time.monotonic() + ttl_seconds
            )
        )
    return None


def _kept_ttl(bucket: InviteRateLimitBucket, remaining: int) -> int:
    return bucket.ttl_seconds if remaining == TTL_NO_EXPIRY else max(1, remaining)


def _refund_bucket(cache: CacheBackend, entry: InviteRateLimitRecord) -> None:
    key = entry.bucket.key
    raw = cache.get(key)
    if raw is None:
        return
    remaining = cache.ttl(key)
    # A counter that ends later than the one this request was added to is
    # a newer window, which holds none of this request's count.
    if (
        remaining < 0
        or time.monotonic() + remaining
        > entry.window_ends_at + _WINDOW_END_SLACK_SECONDS
    ):
        return
    left = max(0, int(raw) - entry.bucket.increment)
    # A counter with nothing left goes away, so the next request starts a full
    # window and not the rest of this one.
    refunded = (
        cache.replace_if_value(key, raw, left, ex=max(1, remaining))
        if left
        else cache.delete_if_value(key, raw)
    )
    if not refunded:
        # Another request counted first. Its count stays, and so does this one.
        logger.warning(
            "Invite rate limit refund skipped for scope=%s key=%s: the "
            "counter changed.",
            entry.bucket.scope,
            key,
        )


def _refund(cache: CacheBackend, receipt: InviteRateLimitReceipt) -> None:
    for entry in receipt.recorded:
        # One counter that cannot be refunded must not keep the others charged.
        try:
            _refund_bucket(cache, entry)
        except (*CACHE_TRANSIENT_ERRORS, ValueError) as e:
            logger.warning(
                "Invite rate limit refund failed for scope=%s key=%s: %s.",
                entry.bucket.scope,
                entry.bucket.key,
                e,
            )


def _release(lock: CacheLock) -> None:
    """Never raises, so a failed release cannot replace the result of the
    action that ran under the lock. The lease frees the lock by itself."""
    try:
        lock.release()
    except CacheLockLostError:
        logger.warning("Invite rate limiter lock expired before release.")
    except CACHE_TRANSIENT_ERRORS as e:
        logger.warning("Invite rate limiter lock release failed: %s.", e)


def _under_tenant_lock(
    cache: CacheBackend,
    action: Callable[[CacheLock], _T],
    purpose: str,
    wait_seconds: int = _LOCK_WAIT_SECONDS,
) -> _T | None:
    """Run ``action`` under the tenant lock. Return None, with a logged warning,
    on cache errors or when the lock stays busy or is lost."""
    try:
        lock = cache.lock(_LOCK_KEY, timeout=_LOCK_LEASE_SECONDS)
        if not lock.acquire(blocking=True, blocking_timeout=wait_seconds):
            logger.warning("Invite rate limiter %s skipped: lock busy.", purpose)
            return None
        try:
            return action(lock)
        finally:
            _release(lock)
    except CACHE_TRANSIENT_ERRORS as e:
        logger.warning(
            "Invite rate limiter %s skipped: cache unavailable: %s.", purpose, e
        )
    except CacheLockLostError:
        logger.warning("Invite rate limiter %s skipped: lock lost during it.", purpose)
    return None


def _run_atomic(
    cache: CacheBackend, buckets: list[InviteRateLimitBucket]
) -> InviteRateLimitReceipt:
    """Check and record the request under the tenant lock. Raise OnyxError on rejection.

    On cache errors, or when the lock stays busy, the rate limiter fails open:
    the request is allowed through and the failure is logged. This keeps the
    invite flow usable during a cache outage.
    """
    recorded: list[InviteRateLimitRecord] = []
    if not buckets:
        return InviteRateLimitReceipt()

    failed_bucket = _under_tenant_lock(
        cache,
        lambda lock: _check_and_increment(cache, buckets, lock, recorded),
        "check",
    )
    if failed_bucket is None:
        # Passed, or failed open. A check that failed open part way still
        # reports the counters it wrote.
        return InviteRateLimitReceipt(recorded=tuple(recorded))

    logger.warning(
        "Invite rate limit hit: scope=%s key=%s adding=%d limit=%d",
        failed_bucket.scope,
        failed_bucket.key,
        failed_bucket.increment,
        failed_bucket.limit,
    )
    raise OnyxError(
        OnyxErrorCode.RATE_LIMITED,
        f"Invite rate limit exceeded ({failed_bucket.scope}). Try again later.",
    )


def enforce_invite_rate_limit(
    cache: CacheBackend,
    admin_user_id: UUID | str,
    num_invites: int,
    tenant_id: str,
) -> InviteRateLimitReceipt:
    """Check+record invite quotas for an admin user within their tenant.

    Three tiers. Daily tiers track invite volume (so bulk invite of 20
    users counts as 20); the minute tier tracks request cadence (so a
    single legitimate bulk call does not trip the burst guard while an
    attacker spamming single-email requests does).

    Raises OnyxError(RATE_LIMITED) without recording if any tier would be
    exceeded, so repeated rejected attempts do not consume budget.
    `num_invites` MUST be the count of new invites the request will send
    (not total emails in the body — deduplicate already-invited first).
    Zero-invite calls still tick the minute bucket so probe-floods of
    already-invited emails cannot bypass the burst guard.
    """
    user_key = str(admin_user_id)
    daily_increment = max(0, num_invites)
    buckets = [
        InviteRateLimitBucket(
            key=_INVITE_PUT_TENANT_DAY_KEY.format(tenant_id=tenant_id),
            limit=TRIAL_INVITES_PER_TENANT_PER_DAY,
            ttl_seconds=_SECONDS_PER_DAY,
            scope="tenant/day",
            increment=daily_increment,
        ),
        InviteRateLimitBucket(
            key=_INVITE_PUT_ADMIN_DAY_KEY.format(user_id=user_key),
            limit=TRIAL_INVITES_PER_ADMIN_PER_DAY,
            ttl_seconds=_SECONDS_PER_DAY,
            scope="admin/day",
            increment=daily_increment,
        ),
        InviteRateLimitBucket(
            key=_INVITE_PUT_ADMIN_MIN_KEY.format(user_id=user_key),
            limit=_INVITE_ADMIN_PER_MIN,
            ttl_seconds=_SECONDS_PER_MINUTE,
            scope="admin/minute",
            increment=1,
        ),
    ]
    return _run_atomic(cache, buckets)


def refund_invite_rate_limit(
    cache: CacheBackend, receipt: InviteRateLimitReceipt
) -> None:
    """Take back what a request added to the invite counters, for a request
    that failed after the check. Never raises. When the cache or the lock is
    not available the count stays, so the limiter counts high and never low."""
    if not receipt.recorded:
        return
    try:
        _under_tenant_lock(
            cache,
            lambda _lock: _refund(cache, receipt),
            "refund",
            wait_seconds=_REFUND_LOCK_WAIT_SECONDS,
        )
    except Exception:
        logger.exception("Invite rate limit refund failed.")


def enforce_remove_invited_rate_limit(
    cache: CacheBackend,
    admin_user_id: UUID | str,
) -> None:
    """Check+record remove-invited-user quotas for an admin user.

    Two tiers: per-admin per-day and per-admin per-minute. Removal itself
    does not send email, so there is no tenant-wide cap — the goal is to
    detect the PUT→PATCH abuse pattern by throttling PATCHes to roughly
    the cadence of legitimate administrative mistake correction.
    """
    user_key = str(admin_user_id)
    buckets = [
        InviteRateLimitBucket(
            key=_INVITE_REMOVE_ADMIN_DAY_KEY.format(user_id=user_key),
            limit=_REMOVE_ADMIN_PER_DAY,
            ttl_seconds=_SECONDS_PER_DAY,
            scope="admin/day",
            increment=1,
        ),
        InviteRateLimitBucket(
            key=_INVITE_REMOVE_ADMIN_MIN_KEY.format(user_id=user_key),
            limit=_REMOVE_ADMIN_PER_MIN,
            ttl_seconds=_SECONDS_PER_MINUTE,
            scope="admin/minute",
            increment=1,
        ),
    ]
    _run_atomic(cache, buckets)
