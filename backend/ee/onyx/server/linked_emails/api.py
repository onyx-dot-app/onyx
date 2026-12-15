from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ee.onyx.auth.atlassian_link import (
    AtlassianLinkResult,
    abandon_atlassian_link,
    atlassian_link_available,
    complete_atlassian_link,
    start_atlassian_link,
    unlink_atlassian,
)
from ee.onyx.db.user_linked_email import fetch_linked_email_rows
from ee.onyx.server.linked_emails.models import (
    AtlassianLinkStartResponse,
    LinkedEmailSnapshot,
    LinkedEmailsResponse,
)
from onyx.auth.permissions import require_permission
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger

logger = setup_logger()

_ACCOUNT_SETTINGS_PATH = "/app/settings/account"
_ACCESS_DENIED = "access_denied"

router = APIRouter(prefix="/user/linked-emails")


@router.get("")
def get_linked_emails(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LinkedEmailsResponse:
    return LinkedEmailsResponse(
        linked_emails=[
            LinkedEmailSnapshot(email=row.email, source=row.source)
            for row in fetch_linked_email_rows(db_session, user.id)
        ],
        atlassian_link_available=atlassian_link_available(),
    )


@router.post("/atlassian/start")
def start_atlassian_sign_in(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> AtlassianLinkStartResponse:
    return AtlassianLinkStartResponse(authorization_url=start_atlassian_link(user))


def _link_result(
    user: User,
    state: str | None,
    code: str | None,
    error: str | None,
    db_session: Session,
) -> AtlassianLinkResult:
    if state is None:
        logger.warning("Atlassian callback without a state for user %s", user.id)
        return AtlassianLinkResult.FAILED
    if error is not None or code is None:
        abandon_atlassian_link(user, state)
        if error == _ACCESS_DENIED:
            return AtlassianLinkResult.CANCELLED
        logger.warning("Atlassian ended the sign-in with error %s", error)
        return AtlassianLinkResult.FAILED
    try:
        return complete_atlassian_link(user, code, state, db_session)
    except OnyxError as link_error:
        logger.warning("Atlassian link failed: %s", link_error.detail)
        return (
            AtlassianLinkResult.CONFLICT
            if link_error.error_code == OnyxErrorCode.CONFLICT
            else AtlassianLinkResult.FAILED
        )
    except Exception:
        # The browser is mid-redirect: show the settings page, not an error body.
        logger.exception("Atlassian link failed for user %s", user.id)
        return AtlassianLinkResult.FAILED


@router.get("/atlassian/callback")
def finish_atlassian_sign_in(
    state: str | None = None,
    code: str | None = None,
    error: str | None = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> RedirectResponse:
    """Atlassian's redirect after the sign-in. Sends the browser back to the
    account settings page with the outcome."""
    result = _link_result(user, state, code, error, db_session)
    return RedirectResponse(
        f"{_ACCOUNT_SETTINGS_PATH}?message={result.value}", status_code=303
    )


@router.delete("/atlassian")
def unlink_atlassian_account(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    unlink_atlassian(user, db_session)
