from enum import Enum

import requests
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ee.onyx.configs.app_configs import (
    OAUTH_ATLASSIAN_LINK_CLIENT_ID,
    OAUTH_ATLASSIAN_LINK_CLIENT_SECRET,
)
from ee.onyx.db.user_linked_email import (
    fetch_linked_email_rows,
    replace_linked_emails__no_commit,
)
from onyx.auth.oauth_token_manager import exchange_oauth_code_for_token
from onyx.cache.factory import get_cache_backend
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.connectors.confluence.utils import CONFLUENCE_OAUTH_TOKEN_URL
from onyx.db.enums import LinkedEmailSource
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.oauth.authorization_attempt import (
    AuthorizationAttemptStore,
    generate_authorization_state,
)
from onyx.oauth.protocol import OAuthFlowParams, build_authorization_url
from onyx.server.security.models import outbound_ssrf_params
from onyx.server.security.store import get_security_settings
from onyx.utils.logger import setup_logger
from onyx.utils.url import mount_ssrf_guard

logger = setup_logger()

_AUTHORIZATION_URL = "https://auth.atlassian.com/authorize"
# The User Identity API: the signed-in user's own profile, email included.
_PROFILE_URL = "https://api.atlassian.com/me"
_SCOPE = "read:me"
# Atlassian requires both on every authorization request.
_AUTHORIZATION_PARAMS = {"audience": "api.atlassian.com", "prompt": "consent"}
_REQUEST_TIMEOUT_SECONDS = 30

# Atlassian sends the browser straight to the API, which links the email and
# redirects to the account settings page.
ATLASSIAN_LINK_REDIRECT_URI = f"{WEB_DOMAIN}/api/user/linked-emails/atlassian/callback"

_FLOW_PARAMS: OAuthFlowParams | None = (
    OAuthFlowParams(
        authorization_url=_AUTHORIZATION_URL,
        token_url=CONFLUENCE_OAUTH_TOKEN_URL,
        client_id=OAUTH_ATLASSIAN_LINK_CLIENT_ID,
        client_secret=OAUTH_ATLASSIAN_LINK_CLIENT_SECRET,
    )
    if OAUTH_ATLASSIAN_LINK_CLIENT_ID and OAUTH_ATLASSIAN_LINK_CLIENT_SECRET
    else None
)


class AtlassianLinkResult(str, Enum):
    """The account settings page shows a toast for each value."""

    LINKED = "atlassian_linked"
    # The email is the user's sign-in email or is already linked by SCIM.
    ALREADY_YOURS = "atlassian_link_already_yours"
    CANCELLED = "atlassian_link_cancelled"
    CONFLICT = "atlassian_link_conflict"
    FAILED = "atlassian_link_failed"


class _AtlassianLinkAttempt(BaseModel):
    pass


class _AtlassianProfile(BaseModel):
    account_type: str
    account_status: str
    email: str
    # Not in Atlassian's documented response. Honored when present.
    email_verified: bool | None = None


_ATTEMPTS = AuthorizationAttemptStore(
    cache_backend_provider=get_cache_backend,
    namespace="atlassian-link",
    payload_type=_AtlassianLinkAttempt,
)


def atlassian_link_available() -> bool:
    return _FLOW_PARAMS is not None


def _flow_params() -> OAuthFlowParams:
    if _FLOW_PARAMS is None:
        raise OnyxError(
            OnyxErrorCode.ENV_VAR_GATED,
            "Atlassian sign-in is not set up on this deployment.",
        )
    return _FLOW_PARAMS


def start_atlassian_link(user: User) -> str:
    params = _flow_params()
    state = generate_authorization_state()
    _ATTEMPTS.store(owner_id=str(user.id), state=state, payload=_AtlassianLinkAttempt())
    return build_authorization_url(
        authorization_url=params.authorization_url,
        client_id=params.client_id,
        redirect_uri=ATLASSIAN_LINK_REDIRECT_URI,
        state=state,
        scope=_SCOPE,
        additional_params=_AUTHORIZATION_PARAMS,
    )


def abandon_atlassian_link(user: User, state: str) -> None:
    """Drop the attempt of a sign-in that Atlassian ended with an error."""
    try:
        _ATTEMPTS.consume(owner_id=str(user.id), state=state)
    except OnyxError:
        logger.info("No pending Atlassian sign-in to drop for user %s", user.id)


def _fetch_atlassian_email(access_token: str) -> str:
    policy = outbound_ssrf_params(get_security_settings().ssrf_protection_level)
    try:
        with mount_ssrf_guard(requests.Session(), policy) as session:
            response = session.get(
                _PROFILE_URL,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/json",
                },
                timeout=_REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
            response.raise_for_status()
            profile = _AtlassianProfile.model_validate(response.json())
    except (requests.RequestException, ValueError) as error:
        logger.warning("Atlassian profile request failed: %s", type(error).__name__)
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY, "Atlassian did not return your email."
        ) from error
    email = profile.email.strip()
    # Only an active Atlassian account vouches for its email.
    if (
        not email
        or profile.account_type != "atlassian"
        or profile.account_status != "active"
        or profile.email_verified is False
    ):
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "Atlassian did not return a verified email for an active account.",
        )
    return email


def complete_atlassian_link(
    user: User, code: str, state: str, db_session: Session
) -> AtlassianLinkResult:
    """Links the email of the Atlassian account the user signed in to. Raises
    CONFLICT when another account holds it."""
    _ATTEMPTS.consume(owner_id=str(user.id), state=state)
    params = _flow_params()
    try:
        tokens = exchange_oauth_code_for_token(
            params, code, ATLASSIAN_LINK_REDIRECT_URI
        )
    except (requests.RequestException, ValueError) as error:
        logger.warning("Atlassian token exchange failed: %s", type(error).__name__)
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY, "Atlassian did not complete the sign-in."
        ) from error
    email = _fetch_atlassian_email(tokens["access_token"]).lower()

    linked_emails = replace_linked_emails__no_commit(
        db_session, user.id, LinkedEmailSource.ATLASSIAN, [email]
    )
    if email != user.email.lower() and email not in linked_emails:
        db_session.rollback()
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "This Atlassian email belongs to another Onyx account.",
        )
    db_session.commit()
    linked_by_atlassian = any(
        row.email == email and row.source == LinkedEmailSource.ATLASSIAN
        for row in fetch_linked_email_rows(db_session, user.id)
    )
    return (
        AtlassianLinkResult.LINKED
        if linked_by_atlassian
        else AtlassianLinkResult.ALREADY_YOURS
    )


def unlink_atlassian(user: User, db_session: Session) -> None:
    replace_linked_emails__no_commit(
        db_session, user.id, LinkedEmailSource.ATLASSIAN, []
    )
    db_session.commit()
