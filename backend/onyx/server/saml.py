import contextlib
import secrets
import string
from typing import Any
from urllib.parse import urlparse

from fastapi import Request
from fastapi_users import exceptions
from pydantic import BaseModel

from onyx.auth.schemas import UserCreate
from onyx.auth.users import get_user_manager
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.auth import get_user_db
from onyx.db.engine.async_sql_engine import get_async_session_context_manager
from onyx.db.models import User
from onyx.utils.logger import setup_logger

logger = setup_logger()

EMAIL_ATTRIBUTE_KEYS = {
    "email",
    "emailaddress",
    "mail",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/mail",
    "http://schemas.microsoft.com/identity/claims/emailaddress",
}
EMAIL_ATTRIBUTE_KEYS_LOWER = {key.lower() for key in EMAIL_ATTRIBUTE_KEYS}


async def upsert_saml_user(email: str) -> User:
    """
    Creates or updates a user account for SAML authentication.

    For new users or users with non-web-login account types:
    1. Generates a secure random password that meets validation criteria
    2. Creates the user with verified status

    SAML users never use this password directly as they authenticate via their
    Identity Provider, but we need a valid password to satisfy system requirements.
    """
    logger.debug("Attempting to upsert SAML user with email: %s", email)
    get_user_db_context = contextlib.asynccontextmanager(get_user_db)
    get_user_manager_context = contextlib.asynccontextmanager(get_user_manager)

    async with get_async_session_context_manager() as session:
        async with get_user_db_context(session) as user_db:
            async with get_user_manager_context(user_db) as user_manager:
                try:
                    user = await user_manager.get_by_email(email)
                    if not user.account_type.is_web_login():
                        raise exceptions.UserNotExists()
                    return user
                except exceptions.UserNotExists:
                    logger.info("Creating user from SAML login")

                secure_random_password = "".join(
                    [
                        secrets.choice(string.ascii_uppercase),
                        secrets.choice(string.ascii_lowercase),
                        secrets.choice(string.digits),
                        secrets.choice("!@#$%^&*()-_=+[]{}|;:,.<>?"),
                        "".join(
                            secrets.choice(
                                string.ascii_letters
                                + string.digits
                                + "!@#$%^&*()-_=+[]{}|;:,.<>?"
                            )
                            for _ in range(12)
                        ),
                    ]
                )

                user = await user_manager.create(
                    UserCreate(
                        email=email,
                        password=secure_random_password,
                        is_verified=True,
                    ),
                )

                return user


async def prepare_from_fastapi_request(request: Request) -> dict[str, Any]:
    if request.client is None:
        raise ValueError("Invalid request for SAML")

    parsed_domain = urlparse(WEB_DOMAIN)
    http_host = parsed_domain.hostname or request.client.host
    server_port = parsed_domain.port or (443 if parsed_domain.scheme == "https" else 80)

    rv: dict[str, Any] = {
        "http_host": http_host,
        "server_port": server_port,
        "script_name": request.url.path,
        "https": "on" if parsed_domain.scheme == "https" else "off",
        "post_data": {},
        "get_data": {},
    }

    if request.query_params:
        rv["get_data"] = dict(request.query_params)

    if request.method == "POST":
        form_data = await request.form()
        if "SAMLResponse" in form_data:
            SAMLResponse = form_data["SAMLResponse"]
            rv["post_data"]["SAMLResponse"] = SAMLResponse
        if "RelayState" in form_data:
            RelayState = form_data["RelayState"]
            rv["post_data"]["RelayState"] = RelayState

    return rv


class SAMLAuthorizeResponse(BaseModel):
    authorization_url: str


def _sanitize_relay_state(candidate: str | None) -> str | None:
    """Ensure the relay state is an internal path to avoid open redirects."""
    if not candidate:
        return None

    relay_state = candidate.strip()
    if not relay_state or not relay_state.startswith("/"):
        return None

    if "\\" in relay_state:
        return None

    path_portion = relay_state.split("?", 1)[0].split("#", 1)[0]
    if ":" in path_portion:
        return None

    parsed = urlparse(relay_state)
    if parsed.scheme or parsed.netloc:
        return None

    return relay_state
