"""The setup token that guards creation of the first admin on a single-tenant
deployment. While no user exists, password sign-up needs the token, so the
first account (which becomes admin) goes to the operator, not to whoever
reaches the sign-up page first."""

import hmac
import secrets

from fastapi import Request

from onyx.configs.app_configs import (
    BOOTSTRAP_ADMIN_EMAIL,
    DEV_MODE,
    INTEGRATION_TESTS_MODE,
    ONYX_SETUP_TOKEN,
    WEB_DOMAIN,
)
from onyx.configs.constants import KV_FIRST_ADMIN_SETUP_TOKEN_KEY
from onyx.db.encrypted_kv_store import (
    delete_encrypted_kv,
    insert_encrypted_kv_if_absent,
    load_encrypted_kv,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.key_value_store.interface import KvKeyNotFoundError, unwrap_str
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()

SETUP_TOKEN_HEADER = "X-Onyx-Setup-Token"

# Local development and the test suites register the first admin directly.
SETUP_TOKEN_REQUIRED = not MULTI_TENANT and not (DEV_MODE or INTEGRATION_TESTS_MODE)


def _stored_setup_token() -> str | None:
    try:
        return unwrap_str(load_encrypted_kv(KV_FIRST_ADMIN_SETUP_TOKEN_KEY))
    except KvKeyNotFoundError:
        return None


def _expected_setup_token() -> str | None:
    return ONYX_SETUP_TOKEN or _stored_setup_token()


def verify_first_admin_registration(request: Request | None, email: str) -> None:
    """Refuse a password sign-up on a deployment with no users unless it
    presents the setup token (and, when set, uses BOOTSTRAP_ADMIN_EMAIL)."""
    if not SETUP_TOKEN_REQUIRED:
        return
    presented = request.headers.get(SETUP_TOKEN_HEADER) if request else None
    expected = _expected_setup_token()
    if (
        not presented
        or not expected
        or not hmac.compare_digest(presented.encode(), expected.encode())
    ):
        raise OnyxError(
            OnyxErrorCode.REGISTRATION_DISABLED,
            "Creating the first admin needs the setup link from the server log "
            "or the configured ONYX_SETUP_TOKEN.",
        )
    if BOOTSTRAP_ADMIN_EMAIL and email.strip().lower() != BOOTSTRAP_ADMIN_EMAIL:
        raise OnyxError(
            OnyxErrorCode.REGISTRATION_DISABLED,
            "Only the configured bootstrap admin email can create the first admin.",
        )


def burn_setup_token() -> None:
    try:
        delete_encrypted_kv(KV_FIRST_ADMIN_SETUP_TOKEN_KEY)
    except KvKeyNotFoundError:
        pass


def announce_first_admin_setup(has_users: bool) -> None:
    """Call at api_server startup. With no users, make sure a token exists and
    log the sign-up link; once users exist, remove a leftover token."""
    if not SETUP_TOKEN_REQUIRED:
        return
    if has_users:
        burn_setup_token()
        return
    if ONYX_SETUP_TOKEN:
        logger.notice(
            "No users exist. Create the first admin at %s/auth/signup?setup_token="
            "<ONYX_SETUP_TOKEN>",
            WEB_DOMAIN,
        )
        return
    insert_encrypted_kv_if_absent(
        KV_FIRST_ADMIN_SETUP_TOKEN_KEY, {"value": secrets.token_urlsafe(32)}
    )
    token = _stored_setup_token()
    logger.notice(
        "No users exist. Create the first admin at %s/auth/signup?setup_token=%s",
        WEB_DOMAIN,
        token,
    )
