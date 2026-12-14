"""The emails to the people the daily sign-up cap refuses: "we got your request"
on the day, and "workspaces are available" on a later day."""

import asyncio
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from itertools import islice
from time import monotonic

from ee.onyx.db.user_tenant_mapping import user_owns_a_tenant
from ee.onyx.server.playground_emails.catalog import SIGNUP_FULL, SIGNUPS_OPEN
from ee.onyx.server.playground_emails.models import ToldSignups
from ee.onyx.server.playground_emails.sending import PLAYGROUND_EMAILS_ON, send_quietly
from ee.onyx.server.tenants.signup_cap import admitted_today, utc_day
from onyx.cache.factory import get_shared_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.configs.app_configs import PLAYGROUND_DAILY_SIGNUP_CAP
from onyx.server.features.lifecycle_emails.sender import send_lifecycle_email
from onyx.utils.logger import setup_logger

logger = setup_logger()

# The days before today whose refused addresses are told, oldest first, since
# those addresses drop out of the window soonest.
_DAYS_TO_TELL = (2, 1)
_KEY_TTL_SECONDS = (max(_DAYS_TO_TELL) + 1) * 24 * 60 * 60
_MAX_EMAILS_PER_RUN = 200
# Members read from each day's set, so a run gets past the addresses that wait
# to be retried.
_MAX_ADDRESSES_READ = 5 * _MAX_EMAILS_PER_RUN
# A mail server that keeps failing stops the run; the addresses stay.
_MAX_FAILURES_IN_A_ROW = 3
# A failed address waits this long before it is tried again.
_RETRY_AFTER_S = 60 * 60


def _refused_key(day: str) -> str:
    return f"playground_refused:{day}"


def _refusal_emailed_key(day: str, user_email: str) -> str:
    return f"playground_refusal_emailed:{day}:{user_email}"


def _record_refusal(cache: CacheBackend, day: str, user_email: str) -> bool:
    """Keeps the address for a later day's email. True for the one refusal
    today that claims the "we got your request" email."""
    key = _refused_key(day)
    cache.set_add(key, user_email)
    cache.expire(key, _KEY_TTL_SECONDS)
    return cache.set_if_absent(
        _refusal_emailed_key(day, user_email), "1", _KEY_TTL_SECONDS
    )


async def note_refused_signup(user_email: str) -> None:
    """Keeps a refused address and sends it "we got your request" once a day.
    Never raises, so the refusal always reaches the person."""
    if not PLAYGROUND_EMAILS_ON:
        return
    cache = get_shared_cache_backend()
    day = utc_day(datetime.now(timezone.utc))
    try:
        first_today = await asyncio.to_thread(_record_refusal, cache, day, user_email)
    except Exception:
        logger.exception("Playground sign-up cap: could not record a refusal")
        return
    if first_today:
        await send_quietly(user_email, SIGNUP_FULL)


def _retry_after_key(member: bytes) -> str:
    return f"playground_signups_open_retry_after:{member.decode()}"


def _addresses_to_tell(
    cache: CacheBackend, keys: list[str], deadline: float
) -> Iterator[bytes]:
    """Each refused address once, from the oldest day first, except those that
    wait to be retried. Stops at ``deadline``."""
    seen: set[bytes] = set()
    for key in keys:
        for member in cache.set_members(key, limit=_MAX_ADDRESSES_READ):
            if monotonic() > deadline:
                return
            if member in seen or cache.exists(_retry_after_key(member)):
                continue
            seen.add(member)
            yield member


def _forget(cache: CacheBackend, keys: list[str], member: bytes) -> None:
    for key in keys:
        cache.set_remove(key, member)


def tell_refused_signups(deadline: float) -> ToldSignups:
    """Emails the addresses refused on the days before today that workspaces
    are available, and forgets each one it told. An address that has a
    workspace by now is forgotten without an email.

    Stops once the people told fill today's room, at ``deadline`` (a
    ``time.monotonic()`` value), or after a few failures in a row. A failed
    address stays, and waits an hour before it is tried again, so the
    addresses behind it get their turn.
    """
    cache = get_shared_cache_backend()
    now = datetime.now(timezone.utc)
    keys = [
        _refused_key(utc_day(now - timedelta(days=days_back)))
        for days_back in _DAYS_TO_TELL
    ]
    told = ToldSignups()
    failures_in_a_row = 0
    addresses = _addresses_to_tell(cache, keys, deadline)
    for member in islice(addresses, _MAX_EMAILS_PER_RUN):
        if (
            failures_in_a_row >= _MAX_FAILURES_IN_A_ROW
            or told.sent >= PLAYGROUND_DAILY_SIGNUP_CAP - admitted_today(cache)
        ):
            break
        if user_owns_a_tenant(member.decode()):
            _forget(cache, keys, member)
            continue
        try:
            send_lifecycle_email(member.decode(), SIGNUPS_OPEN)
        except Exception as e:
            told.failed += 1
            told.last_error = repr(e)
            failures_in_a_row += 1
            cache.set(_retry_after_key(member), "1", ex=_RETRY_AFTER_S)
            continue
        failures_in_a_row = 0
        _forget(cache, keys, member)
        told.sent += 1
    return told
