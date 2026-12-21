"""Unsubscribe links for the lifecycle emails a person can stop getting. A link
carries a signed token that names the workspace and the person, so it needs no
sign-in and cannot be changed to stop someone else's emails."""

import asyncio
import time
from functools import cache
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import jwt
from fastapi import Request
from fastapi_users.jwt import decode_jwt, generate_jwt

from onyx.cache.factory import get_shared_cache_backend
from onyx.configs.app_configs import USER_AUTH_SECRET, WEB_DOMAIN
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.client_ip import get_client_ip
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

UNSUBSCRIBE_PATH = "/email/unsubscribe"
_AUDIENCE = "onyx:email-unsubscribe"
_TENANT_CLAIM = "tenant_id"

# Gmail and Yahoo send one-click requests from shared servers, so the limit is
# generous; the signature, checked first, is what stops a guessed link.
_PER_IP_PER_HOUR = 60
_BUCKET_SECONDS = 3600
_RATE_KEY_PREFIX = "email_unsubscribe_rate:"


def make_token(tenant_id: str, user_id: UUID) -> str:
    """A token that never expires, since an old email's link must keep working."""
    data: dict[str, Any] = {
        _TENANT_CLAIM: tenant_id,
        "sub": str(user_id),
        "aud": _AUDIENCE,
    }
    return generate_jwt(data, USER_AUTH_SECRET)


def read_token(token: str) -> tuple[str, UUID] | None:
    """The workspace and person a link names, or None when we did not sign it.
    With no USER_AUTH_SECRET nothing is accepted, since anyone could sign."""
    if not USER_AUTH_SECRET:
        return None
    try:
        payload = decode_jwt(token, USER_AUTH_SECRET, [_AUDIENCE])
        return str(payload[_TENANT_CLAIM]), UUID(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None


@cache
def _warn_unsigned() -> None:
    logger.warning(
        "USER_AUTH_SECRET is not set, so optional emails go out without an "
        "unsubscribe link"
    )


def unsubscribe_url(user_id: UUID) -> str | None:
    """The link that stops ``user_id``'s optional emails in the current
    workspace, or None when links cannot be signed."""
    if not USER_AUTH_SECRET:
        _warn_unsigned()
        return None
    token = make_token(get_current_tenant_id(), user_id)
    # The API's access log leaves out query strings, so it does not log the token.
    return f"{WEB_DOMAIN}/api{UNSUBSCRIBE_PATH}?{urlencode({'token': token})}"


async def enforce_unsubscribe_rate_limit(request: Request) -> None:
    ip = get_client_ip(request) or "unknown"
    key = f"{_RATE_KEY_PREFIX}{ip}:{int(time.time() // _BUCKET_SECONDS)}"
    try:
        count = await asyncio.to_thread(
            get_shared_cache_backend().incr, key, _BUCKET_SECONDS
        )
    except Exception:
        # Opens on a cache failure: the signature still has to match.
        logger.exception("Unsubscribe rate limit unavailable")
        return
    if count > _PER_IP_PER_HOUR:
        logger.warning("Unsubscribe rate limit exceeded for ip=%s", ip)
        raise OnyxError(
            OnyxErrorCode.RATE_LIMITED,
            "Too many requests from this network. Please wait and try again.",
        )
