"""The playground's "Talk to sales": an admin's lead, emailed to sales."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.playground_trial.lead import (
    SalesLeadKind,
    build_sales_lead,
    send_sales_lead,
)
from onyx.server.features.playground_trial.trial_settings import SALES_EMAIL_ENABLED
from onyx.server.middleware.rate_limiting import get_user_scoped_rate_limiters
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# Leads one admin may send in an hour: enough for a call and a few questions.
_LEADS_PER_HOUR = 5

router = APIRouter(prefix="/playground/trial")


class TalkToSalesRequest(BaseModel):
    kind: SalesLeadKind
    message: str | None = Field(default=None, max_length=2000)
    # Where the admin opened the panel, for sales, such as "caps-notice".
    source: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{0,39}$")


@router.post(
    "/talk-to-sales",
    dependencies=get_user_scoped_rate_limiters(times=_LEADS_PER_HOUR, seconds=3600),
)
def talk_to_sales(
    request: TalkToSalesRequest,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> Response:
    if not SALES_EMAIL_ENABLED:
        raise OnyxError(
            OnyxErrorCode.FEATURE_DISABLED,
            "Talk to sales by email is not set up on this deployment.",
        )
    lead = build_sales_lead(
        db_session,
        user=user,
        kind=request.kind,
        message=(request.message or "").strip() or None,
        source=request.source,
        now=datetime.now(timezone.utc),
    )
    send_sales_lead(lead)
    logger.info(
        "Sales lead sent: tenant=%s kind=%s source=%s",
        get_current_tenant_id(),
        request.kind.value,
        request.source,
    )
    return Response(status_code=204)
