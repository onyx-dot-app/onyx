import hashlib
import secrets
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from urllib.parse import quote

from fastapi import Request
from passlib.hash import sha256_crypt
from pydantic import BaseModel

from onyx.auth.constants import (
    API_KEY_LENGTH,
    API_KEY_PREFIX,
    DEPRECATED_API_KEY_PREFIX,
)
from onyx.auth.utils import get_bearer_token_from_request, run_auth_lookup
from onyx.configs.app_configs import API_KEY_HASH_ROUNDS
from onyx.server.models import UserGroupInfo
from shared_configs.configs import MULTI_TENANT


class ApiKeyDescriptor(BaseModel):
    api_key_id: int
    api_key_display: str
    api_key: str | None = None  # only present on initial creation
    api_key_name: str | None = None
    groups: list[UserGroupInfo]
    # When true, the key can chat only with `allowed_persona_ids`.
    restrict_personas: bool = False
    allowed_persona_ids: list[int] = []
    can_read_chat_history: bool = True

    user_id: uuid.UUID


def generate_api_key(tenant_id: str | None = None) -> str:
    if not MULTI_TENANT or not tenant_id:
        return API_KEY_PREFIX + secrets.token_urlsafe(API_KEY_LENGTH)

    encoded_tenant = quote(tenant_id)  # URL encode the tenant ID
    return f"{API_KEY_PREFIX}{encoded_tenant}.{secrets.token_urlsafe(API_KEY_LENGTH)}"


def _deprecated_hash_api_key(api_key: str) -> str:
    return sha256_crypt.hash(api_key, salt="", rounds=API_KEY_HASH_ROUNDS)


def hash_api_key(api_key: str) -> str:
    if api_key.startswith(API_KEY_PREFIX):
        return hashlib.sha256(api_key.encode("utf-8")).hexdigest()

    if api_key.startswith(DEPRECATED_API_KEY_PREFIX):
        return _deprecated_hash_api_key(api_key)

    raise ValueError(f"Invalid API key prefix: {api_key[:3]}")


def build_displayable_api_key(api_key: str) -> str:
    api_key = api_key.removeprefix(API_KEY_PREFIX)

    return API_KEY_PREFIX + api_key[:4] + "********" + api_key[-4:]


# Legacy keys use a password hash. They must not compete with database work
# or block the event loop, even when the caller supplies a fabricated key.
_LEGACY_HASH_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="auth-hash")


def get_api_key_from_request(request: Request) -> str | None:
    return get_bearer_token_from_request(
        request, [API_KEY_PREFIX, DEPRECATED_API_KEY_PREFIX], allow_non_bearer=True
    )


async def get_hashed_api_key_from_request(request: Request) -> str | None:
    key = get_api_key_from_request(request)
    if key is None:
        return None
    if key.startswith(API_KEY_PREFIX):
        return hash_api_key(key)
    # Middleware and the route see the same immutable request headers.
    cached = request.scope.get("state", {}).get("legacy_key_digest")
    if cached is not None:
        return cached
    digest = await run_auth_lookup(_LEGACY_HASH_POOL, partial(hash_api_key, key))
    request.state.legacy_key_digest = digest
    return digest
