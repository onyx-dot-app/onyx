"""The playground's daily sign-up cap.

A new tenant takes one of the day's slots before it is taken from the pool or
built, so a tenant still being built already counts.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from onyx.cache.factory import get_shared_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.configs.app_configs import PLAYGROUND_DAILY_SIGNUP_CAP
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger
from shared_configs.configs import IS_PLAYGROUND

logger = setup_logger()

# Today's sign-ups are full. The web shows a page for it.
PLAYGROUND_SIGNUP_FULL_CODE = "PLAYGROUND_SIGNUP_FULL"

# A day's counter outlives its day, then expires.
_KEY_TTL_SECONDS = 2 * 24 * 60 * 60


def _utc_day(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%d")


def _admissions_key(day: str) -> str:
    return f"playground_admissions:{day}"


async def _give_back(cache: CacheBackend, day: str) -> None:
    try:
        await asyncio.to_thread(cache.decr, _admissions_key(day))
    except Exception:
        logger.exception("Playground sign-up cap: could not give a slot back")


@asynccontextmanager
async def playground_signup_slot() -> AsyncIterator[None]:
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

    if taken is not None and taken > PLAYGROUND_DAILY_SIGNUP_CAP:
        await _give_back(cache, day)
        raise OnyxError(
            OnyxErrorCode.REGISTRATION_DISABLED, PLAYGROUND_SIGNUP_FULL_CODE
        )

    try:
        yield
    except BaseException:
        if taken is not None:
            await _give_back(cache, day)
        raise
