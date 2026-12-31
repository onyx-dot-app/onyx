"""A renewed grant waits in the cache until the database has it: the service can
have ended the old refresh token. The next renewal saves a grant that it finds
there, and does not ask the service.

The key of the encryption comes from the old refresh token. So the cache holds no
readable token, also on a deployment with no encryption key, and a grant opens
only while the row still has the token that it replaces: not after a reconnect.
With ``CACHE_BACKEND=postgres`` the cache is the database that did not take the
save, so nothing waits there."""

import base64
import hashlib
from datetime import datetime

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ValidationError

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS
from onyx.configs.app_configs import CACHE_BACKEND
from onyx.configs.constants import CacheBackendType
from onyx.integrations.connection_models import ConnectionSecret
from onyx.utils.logger import setup_logger

logger = setup_logger()

# Longer than the day between two renewals of a sign-in that no call uses.
_TTL_S = 2 * 24 * 60 * 60
_CACHE_TIMEOUT_S = 1.0


class UnsavedGrant(BaseModel):
    secret: ConnectionSecret
    expires_at: datetime | None


def _entry(connection_id: int, old_refresh_token: str) -> tuple[str, Fernet]:
    name, key = (
        hashlib.sha256(f"{use}:{connection_id}:{old_refresh_token}".encode()).digest()
        for use in ("name", "key")
    )
    cipher = Fernet(base64.urlsafe_b64encode(key))
    return f"integration_unsaved_grant:{name.hex()}", cipher


def keep_unsaved_grant(
    connection_id: int, old_refresh_token: str | None, grant: UnsavedGrant | None
) -> None:
    """None removes the entry. Never raises: without the cache, only the save can
    keep the grant."""
    if not old_refresh_token or CACHE_BACKEND == CacheBackendType.POSTGRES:
        return
    name, cipher = _entry(connection_id, old_refresh_token)
    try:
        cache = get_cache_backend(operation_timeout_s=_CACHE_TIMEOUT_S)
        if grant is None:
            cache.delete(name)
        else:
            sealed = cipher.encrypt(grant.model_dump_json().encode())
            cache.set(name, sealed, ex=_TTL_S)
    except CACHE_TRANSIENT_ERRORS as error:
        logger.warning("Unsaved grant: the cache failed: %s", type(error).__name__)


def read_unsaved_grant(
    connection_id: int, old_refresh_token: str | None
) -> UnsavedGrant | None:
    if not old_refresh_token or CACHE_BACKEND == CacheBackendType.POSTGRES:
        return None
    name, cipher = _entry(connection_id, old_refresh_token)
    sealed = get_cache_backend(operation_timeout_s=_CACHE_TIMEOUT_S).get(name)
    if sealed is None:
        return None
    try:
        return UnsavedGrant.model_validate_json(cipher.decrypt(sealed))
    except (InvalidToken, ValidationError) as error:
        logger.error("Could not read an unsaved grant: %s", type(error).__name__)
        return None
