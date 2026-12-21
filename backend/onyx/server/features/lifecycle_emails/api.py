"""The unsubscribe link in optional lifecycle emails. It is public: the signed
token in the address says whose emails stop.

GET only shows a page with a button. Link scanners in many mail systems open
every link in an email, so a GET that unsubscribed would stop emails nobody
asked to stop. The button and the mail provider's one-click button both POST.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.email_layout.layout import render_page
from onyx.server.features.lifecycle_emails.sent_record import opt_out
from onyx.server.features.lifecycle_emails.unsubscribe import (
    UNSUBSCRIBE_PATH,
    enforce_unsubscribe_rate_limit,
    read_token,
)
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

router = APIRouter(dependencies=[Depends(enforce_unsubscribe_rate_limit)])

_BAD_LINK = "This unsubscribe link does not work. Use the link in your latest email."


@router.get(UNSUBSCRIBE_PATH, response_class=HTMLResponse)
def show_unsubscribe(token: str) -> HTMLResponse:
    if read_token(token) is None:
        return HTMLResponse(render_page("Link not valid", _BAD_LINK), status_code=404)
    return HTMLResponse(
        render_page(
            "Unsubscribe from these emails",
            "You will stop getting optional emails like this one. Emails about "
            "your account still arrive.",
            button="Unsubscribe",
        )
    )


@router.post(
    UNSUBSCRIBE_PATH,
    response_class=HTMLResponse,
    responses={200: {"content": {"text/plain": {}}}},
)
def unsubscribe(token: str, request: Request) -> Response:
    """Stops the person's optional emails. A browser gets a page; a mail
    provider's one-click request gets plain text, with no redirect."""
    parsed = read_token(token)
    if parsed is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, _BAD_LINK)
    tenant_id, user_id = parsed
    tenant = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        opt_out(user_id, datetime.now(timezone.utc))
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(tenant)
    if "text/html" in request.headers.get("accept", ""):
        return HTMLResponse(
            render_page(
                "You're unsubscribed",
                "You will not get more optional emails like this one. Emails "
                "about your account still arrive.",
            )
        )
    return PlainTextResponse("unsubscribed")
