"""Emails for people that the daily sign-up limit turns away.

On the day they are turned away, they get "we got your request". One or two
days later, when there is space again, they get "workspaces are available"."""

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

# We email the people turned away 2 days ago and 1 day ago. The older day goes
# first, because its list is the next to expire.
_DAYS_TO_TELL = (2, 1)
# A day's list must still exist 2 days later, when we email it.
_KEY_TTL_SECONDS = (max(_DAYS_TO_TELL) + 1) * 24 * 60 * 60
_MAX_EMAILS_PER_RUN = 200
# A run skips the addresses that wait for a retry, so it reads more addresses
# than it can email.
_MAX_ADDRESSES_READ = 5 * _MAX_EMAILS_PER_RUN
# Three failed sends in a row mean the mail server is down, so the run stops.
# The addresses stay in the lists for the next run.
_MAX_FAILURES_IN_A_ROW = 3
# After a failed send, we wait one hour before we try that address again.
_RETRY_AFTER_S = 60 * 60


def _refused_key(day: str) -> str:
    return f"playground_refused:{day}"


def _refusal_emailed_key(day: str, user_email: str) -> str:
    return f"playground_refusal_emailed:{day}:{user_email}"


def _record_refusal(cache: CacheBackend, day: str, user_email: str) -> bool:
    """Adds the address to today's list. Returns True only the first time
    today, so "we got your request" goes once a day."""
    key = _refused_key(day)
    cache.set_add(key, user_email)
    cache.expire(key, _KEY_TTL_SECONDS)
    return cache.set_if_absent(
        _refusal_emailed_key(day, user_email), "1", _KEY_TTL_SECONDS
    )


async def note_refused_signup(user_email: str) -> None:
    """Called when the daily limit turns someone away. Saves their address
    and sends "we got your request", once a day. It does not raise, so an
    email problem cannot break the "today is full" page."""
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
    """Gives the saved addresses one at a time, older day first, each one
    once. Skips the addresses that wait for a retry. Stops at ``deadline``."""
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
    """Removes the address from every day's list, so it gets no more emails."""
    for key in keys:
        cache.set_remove(key, member)


def tell_refused_signups(deadline: float) -> ToldSignups:
    """Sends "workspaces are available" to the people turned away 1 or 2 days
    ago, and removes each one from the lists.

    The run stops when the emails sent fill today's free sign-up slots, when
    ``deadline`` (a ``time.monotonic()`` value) passes, or after three failed
    sends in a row. A failed address stays in the list, and we try it again
    after one hour.
    """
    cache = get_shared_cache_backend()
    now = datetime.now(timezone.utc)
    keys = [
        _refused_key(utc_day(now - timedelta(days=days_back)))
        for days_back in _DAYS_TO_TELL
    ]
    # A person told today may also be on today's list. We remove them from it
    # too, so tomorrow's run does not tell them again.
    every_list = [*keys, _refused_key(utc_day(now))]
    told = ToldSignups()
    failures_in_a_row = 0
    addresses = _addresses_to_tell(cache, keys, deadline)
    for member in islice(addresses, _MAX_EMAILS_PER_RUN):
        # Each email invites one sign-up, so we stop when today has no free
        # slots left.
        if (
            failures_in_a_row >= _MAX_FAILURES_IN_A_ROW
            or told.sent >= PLAYGROUND_DAILY_SIGNUP_CAP - admitted_today(cache)
        ):
            break
        # They signed up or joined a workspace since we turned them away.
        if user_owns_a_tenant(member.decode()):
            _forget(cache, every_list, member)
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
        _forget(cache, every_list, member)
        told.sent += 1
    return told
