"""The playground's daily sign-up cap and the emails around a sign-up.

A new tenant takes one of the day's slots before it is taken from the pool or
built, so a tenant still being built already counts.
"""

import asyncio
import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from time import monotonic

from ee.onyx.server.tenants.models import PlaygroundEmail
from ee.onyx.server.tenants.playground_emails import (
    PLAYGROUND_SIGNUP_FULL_EMAIL,
    PLAYGROUND_SIGNUPS_OPEN_EMAIL,
    send_playground_email,
)
from onyx.cache.factory import get_shared_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.configs.app_configs import EMAIL_CONFIGURED, PLAYGROUND_DAILY_SIGNUP_CAP
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger
from shared_configs.configs import IS_PLAYGROUND

logger = setup_logger()

# Today's sign-ups are full. The web shows a page for it.
PLAYGROUND_SIGNUP_FULL_CODE = "PLAYGROUND_SIGNUP_FULL"

# The days before today whose refused addresses the pool task tells, oldest
# first, since those addresses drop out of the window soonest.
_DAYS_TO_TELL = (2, 1)
_KEY_TTL_SECONDS = (max(_DAYS_TO_TELL) + 1) * 24 * 60 * 60
# Keeps one pool-task run short, since it holds the provisioning lock.
_MAX_EMAILS_PER_RUN = 200


def _utc_day(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%d")


def _daily_cap() -> int:
    # Unset or invalid counts as no room; the playground does not start then.
    return PLAYGROUND_DAILY_SIGNUP_CAP or 0


def _admissions_key(day: str) -> str:
    return f"playground_admissions:{day}"


def _admitted_today(cache: CacheBackend) -> int:
    return int(cache.get(_admissions_key(_utc_day(datetime.now(timezone.utc)))) or 0)


def _refused_key(day: str) -> str:
    return f"playground_refused:{day}"


def _refusal_emailed_key(day: str, user_email: str) -> str:
    digest = hashlib.sha256(user_email.lower().encode("utf-8")).hexdigest()
    return f"playground_refusal_emailed:{day}:{digest}"


async def send_email_quietly(user_email: str, email: PlaygroundEmail) -> None:
    """Sends a playground email. A failed send is logged and never fails the sign-up."""
    if not EMAIL_CONFIGURED:
        return
    try:
        await asyncio.to_thread(send_playground_email, user_email, email)
    except Exception:
        logger.exception("Playground email failed: %s", email.subject)


def _record_refusal(cache: CacheBackend, day: str, user_email: str) -> bool:
    """Keeps the address for the next day's email. True for the one refusal
    today that claims the "we got your request" email."""
    key = _refused_key(day)
    cache.set_add(key, user_email)
    cache.expire(key, _KEY_TTL_SECONDS)
    return cache.set_if_absent(
        _refusal_emailed_key(day, user_email), "1", _KEY_TTL_SECONDS
    )


async def _give_back(cache: CacheBackend, day: str) -> None:
    try:
        await asyncio.to_thread(cache.decr, _admissions_key(day))
    except Exception:
        logger.exception("Playground sign-up cap: could not give a slot back")


@asynccontextmanager
async def playground_signup_slot(user_email: str) -> AsyncIterator[None]:
    """Holds one of today's sign-up slots on the playground while a tenant is
    taken or built. Past the cap it refuses with PLAYGROUND_SIGNUP_FULL.

    A sign-up that fails gives its slot back. A cache that does not answer lets
    the sign-up in.
    """
    if not IS_PLAYGROUND:
        yield
        return

    cache = get_shared_cache_backend()
    day = _utc_day(datetime.now(timezone.utc))
    taken: int | None
    try:
        taken = await asyncio.to_thread(
            cache.incr, _admissions_key(day), _KEY_TTL_SECONDS
        )
    except Exception:
        logger.exception("Playground sign-up cap: cache error, letting the sign-up in")
        taken = None

    if taken is not None and taken > _daily_cap():
        await _give_back(cache, day)
        try:
            first_refusal = await asyncio.to_thread(
                _record_refusal, cache, day, user_email
            )
        except Exception:
            logger.exception("Playground sign-up cap: could not record a refusal")
            first_refusal = False
        if first_refusal:
            await send_email_quietly(user_email, PLAYGROUND_SIGNUP_FULL_EMAIL)
        raise OnyxError(
            OnyxErrorCode.REGISTRATION_DISABLED, PLAYGROUND_SIGNUP_FULL_CODE
        )

    try:
        yield
    except BaseException:
        if taken is not None:
            await _give_back(cache, day)
        raise


def tell_refused_signups(deadline: float) -> tuple[int, int]:
    """Emails the addresses the cap refused on the days before today that
    workspaces are available, and forgets each one it told.

    Stops once the people told fill today's room, or at ``deadline`` (a
    ``time.monotonic()`` value). Returns the counts sent and failed. A failed
    address stays for the next run.
    """
    if not EMAIL_CONFIGURED:
        return 0, 0
    cache = get_shared_cache_backend()
    now = datetime.now(timezone.utc)
    sent = failed = 0
    for days_back in _DAYS_TO_TELL:
        key = _refused_key(_utc_day(now - timedelta(days=days_back)))
        for member in cache.set_members(key, limit=_MAX_EMAILS_PER_RUN):
            if (
                sent + failed >= _MAX_EMAILS_PER_RUN
                or monotonic() > deadline
                or sent >= _daily_cap() - _admitted_today(cache)
            ):
                return sent, failed
            try:
                send_playground_email(member.decode(), PLAYGROUND_SIGNUPS_OPEN_EMAIL)
            except Exception:
                logger.exception("Playground sign-ups-open email failed")
                failed += 1
                continue
            cache.set_remove(key, member)
            sent += 1
    return sent, failed
