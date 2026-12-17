"""Shared authentication utilities for bearer token extraction and validation."""

from collections.abc import Callable
from urllib.parse import unquote

from fastapi import Request

from onyx.auth.constants import (
    API_KEY_HEADER_ALTERNATIVE_NAME,
    API_KEY_HEADER_NAME,
    API_KEY_PREFIX,
    BEARER_PREFIX,
    DEPRECATED_API_KEY_PREFIX,
    MAX_BEARER_TOKEN_LENGTH,
    WORKSPACE_TOKEN_PREFIXES,
)


def get_hashed_bearer_token_from_request(
    request: Request,
    valid_prefixes: list[str],
    hash_fn: Callable[[str], str],
    allow_non_bearer: bool = False,
) -> str | None:
    """Generic extraction and hashing of bearer tokens from request headers.

    Args:
        request: The FastAPI request
        valid_prefixes: List of valid token prefixes (e.g., ["on_", "onyx_pat_"])
        hash_fn: Function to hash the token (e.g., hash_api_key or hash_pat)
        allow_non_bearer: If True, accept raw tokens without "Bearer " prefix

    Returns:
        Hashed token if valid format, else None
    """
    auth_header = request.headers.get(
        API_KEY_HEADER_ALTERNATIVE_NAME
    ) or request.headers.get(API_KEY_HEADER_NAME)

    if not auth_header:
        return None

    if auth_header.startswith(BEARER_PREFIX):
        token = auth_header[len(BEARER_PREFIX) :].strip()
    elif allow_non_bearer:
        token = auth_header
    else:
        return None

    if len(token) > MAX_BEARER_TOKEN_LENGTH:
        return None

    if valid_prefixes:
        valid = any(token.startswith(prefix) for prefix in valid_prefixes)
        if not valid:
            return None

    return hash_fn(token)


def workspace_token_from_auth_header(request: Request) -> str | None:
    """The API key, PAT or SCIM token in the auth header, without its prefix.

    Reads the header the way authentication does: PAT and SCIM tokens only
    after "Bearer ", API keys also raw. None when the header holds no such
    token.
    """
    auth_header = request.headers.get(
        API_KEY_HEADER_ALTERNATIVE_NAME
    ) or request.headers.get(API_KEY_HEADER_NAME)
    if not auth_header:
        return None

    if auth_header.startswith(BEARER_PREFIX):
        token = auth_header[len(BEARER_PREFIX) :].strip()
        prefixes = WORKSPACE_TOKEN_PREFIXES
    else:
        token = auth_header
        prefixes = [API_KEY_PREFIX, DEPRECATED_API_KEY_PREFIX]

    if len(token) > MAX_BEARER_TOKEN_LENGTH:
        return None

    for prefix in prefixes:
        if token.startswith(prefix):
            return token[len(prefix) :]
    return None


def extract_tenant_from_auth_header(request: Request) -> str | None:
    """Tenant ID from an API key, PAT or SCIM token in the format
    <prefix><tenant>.<random>, else None."""
    token = workspace_token_from_auth_header(request)
    if token is None:
        return None

    tenant_id, separator, _ = token.partition(".")
    return unquote(tenant_id) if separator and tenant_id else None
