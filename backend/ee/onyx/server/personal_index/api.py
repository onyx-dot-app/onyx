"""Member routes of the personal index: the templates a user may connect,
connect, hide from chat, and stop indexing. Each route answers 404 while the
personal-index flag is off."""

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from ee.onyx.personal_index.connect import (
    connect_template,
    list_member_templates,
    set_hidden_from_chat,
    stop_indexing__no_commit,
)
from ee.onyx.server.personal_index.deletion_check import send_connector_deletion_check
from ee.onyx.server.personal_index.flag import ensure_personal_index_enabled
from ee.onyx.server.personal_index.models import (
    ConnectTemplateRequest,
    ConnectTemplateResponse,
    HiddenFromChatRequest,
    MemberTemplate,
)
from onyx.auth.permissions import require_permission, token_allows
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from shared_configs.contextvars import get_current_tenant_id

router = APIRouter(prefix="/personal-index")


@router.get("/templates")
def get_member_templates(
    persona_id: int | None = Query(
        None,
        description="Only templates that the agent can search and the user has "
        "not connected.",
    ),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[MemberTemplate]:
    ensure_personal_index_enabled(user)
    return list_member_templates(db_session, user, persona_id)


@router.post("/templates/{connector_id}/connect")
def connect_member_template(
    http_request: Request,
    connector_id: int,
    request: ConnectTemplateRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> ConnectTemplateResponse:
    """Connects the template with the user's own sign-in. When the user has
    no usable sign-in with the source's scopes, returns the sign-in URL; the
    template connects when the sign-in completes."""
    ensure_personal_index_enabled(user)
    response = connect_template(
        db_session,
        user,
        connector_id,
        request.return_path,
        token_may_manage=token_allows(http_request, Permission.MANAGE_ACTIONS),
    )
    if response.state == "connected":
        emit_audit_event(
            AuditAction.CC_PAIR_CREATE,
            AuditOutcome.SUCCESS,
            actor=actor_from_user(user),
            resource_type="cc_pair",
            resource_id=response.cc_pair_id,
            extra={"personal_index_template": connector_id},
        )
    return response


@router.post("/templates/{connector_id}/hidden")
def set_member_template_hidden(
    connector_id: int,
    request: HiddenFromChatRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> MemberTemplate:
    ensure_personal_index_enabled(user)
    return set_hidden_from_chat(db_session, user, connector_id, request.hidden)


@router.delete("/templates/{connector_id}/connection", status_code=204)
def stop_member_template_indexing(
    connector_id: int,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> Response:
    """Stops indexing: the user's pair and the documents only it holds are
    deleted. The user's integration sign-in stays."""
    ensure_personal_index_enabled(user)
    tenant_id = get_current_tenant_id()
    if stop_indexing__no_commit(db_session, tenant_id, user, connector_id):
        db_session.commit()
        send_connector_deletion_check(tenant_id)
        emit_audit_event(
            AuditAction.CC_PAIR_DELETE,
            AuditOutcome.SUCCESS,
            actor=actor_from_user(user),
            resource_type="connector",
            resource_id=connector_id,
            extra={"personal_index_template": True},
        )
    return Response(status_code=204)
