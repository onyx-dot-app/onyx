"""Admin routes of personal index templates.

Full admins only in v1 (MANAGE_CONNECTORS, no scoped managers): manage
rights live on pairs, and a template has no admin pair to carry them. Each
route answers 404 while the personal-index flag is off.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ee.onyx.db.personal_index_templates import (
    count_template_pairs,
    fetch_connect_group_ids,
    fetch_template_children,
    fetch_templates,
)
from ee.onyx.personal_index.connect import request_first_index
from ee.onyx.personal_index.templates import (
    create_template__no_commit,
    delete_template__no_commit,
    template_or_404,
    update_connect_settings__no_commit,
)
from ee.onyx.server.personal_index.deletion_check import send_connector_deletion_check
from ee.onyx.server.personal_index.flag import ensure_personal_index_enabled
from ee.onyx.server.personal_index.models import (
    ConnectSettingsUpdateRequest,
    TemplateChild,
    TemplateContentPair,
    TemplateCreateRequest,
    TemplateDetail,
    TemplateEditApplyRequest,
    TemplateEditApplyResponse,
    TemplateEditPlanResponse,
    TemplateEditProposal,
    TemplateSummary,
)
from onyx.auth.permissions import require_permission
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.background.indexing.attempt_restart import revoke_restarted_attempt_tasks
from onyx.configs.constants import (
    CHECK_FOR_INDEXING_EXPIRES_SECONDS,
    OnyxCeleryPriority,
    OnyxCeleryTask,
)
from onyx.connectors.edit_plan.models import EditPlanChoices
from onyx.connectors.edit_plan.template import (
    apply_template_edit,
    load_template_plan_for_user,
    plan_template_edit,
)
from onyx.db.connector_credential_pair import get_connector_credential_pair_from_id
from onyx.db.document import indexed_document_counts_by_cc_pair_id
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import CapabilityCheckTrigger, Permission
from onyx.db.models import Connector, User
from onyx.db.personal_index import get_content_pair
from onyx.redis.redis_tenant_work_gating import maybe_mark_tenant_active
from onyx.server.documents.capability_check_runs import (
    CapabilityRunEnqueueError,
    start_capability_check_run,
)
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

router = APIRouter(prefix="/manage/admin/personal-index")


def _detail(db_session: Session, template: Connector) -> TemplateDetail:
    if template.integration_id is None:
        raise RuntimeError(f"Bug: template {template.id} has no integration.")
    counts = count_template_pairs(db_session, [template.id]).get(template.id)
    content_pair = get_content_pair(db_session, template.id)
    return TemplateDetail(
        connector_id=template.id,
        name=template.name,
        source=template.source,
        integration_id=template.integration_id,
        connect_enabled=template.connect_enabled,
        connected_count=counts.connected_count if counts else 0,
        error_count=counts.error_count if counts else 0,
        has_content_pair=content_pair is not None,
        input_type=template.input_type,
        connector_specific_config=template.connector_specific_config,
        refresh_freq=template.refresh_freq,
        prune_freq=template.prune_freq,
        check_freq=template.check_freq,
        indexing_start=template.indexing_start,
        connect_public=template.connect_public,
        connect_group_ids=fetch_connect_group_ids(db_session, template.id),
        deleting_at=template.deleting_at,
        relist_freq=template.relist_freq,
        content_pair=(
            TemplateContentPair(
                cc_pair_id=content_pair.id,
                credential_id=content_pair.credential_id,
                status=content_pair.status,
                last_successful_index_time=content_pair.last_successful_index_time,
                docs_indexed=indexed_document_counts_by_cc_pair_id(
                    db_session, [content_pair]
                )[content_pair.id],
                in_repeated_error_state=content_pair.in_repeated_error_state,
            )
            if content_pair is not None
            else None
        ),
        children=[
            TemplateChild(
                cc_pair_id=child.cc_pair_id,
                user_email=child.user_email,
                status=child.status,
                last_successful_index_time=child.last_successful_index_time,
                docs_indexed=child.docs_indexed,
                in_repeated_error_state=child.in_repeated_error_state,
            )
            for child in fetch_template_children(db_session, template.id)
        ],
    )


@router.post("/templates")
def create_template(
    request: TemplateCreateRequest,
    user: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> TemplateDetail:
    """Creates a template with no user pairs. Users connect it later. With a
    content credential, the content pair starts its first index at once."""
    ensure_personal_index_enabled(user)
    template = create_template__no_commit(db_session, request, user)
    db_session.commit()
    content_pair = get_content_pair(db_session, template.id)
    if content_pair is not None:
        request_first_index(get_current_tenant_id(), db_session, content_pair.id)
    emit_audit_event(
        AuditAction.CONNECTOR_CREATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="connector",
        resource_id=template.id,
        extra={
            "source": template.source.value,
            "personal_index_template": True,
            "integration_id": request.integration_id,
            "content_credential_id": request.content_credential_id,
        },
    )
    return _detail(db_session, template)


@router.get("/templates")
def list_templates(
    user: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> list[TemplateSummary]:
    """Every template that an admin has not deleted."""
    ensure_personal_index_enabled(user)
    templates = fetch_templates(db_session)
    counts = count_template_pairs(db_session, [template.id for template in templates])
    summaries: list[TemplateSummary] = []
    for template in templates:
        if template.integration_id is None:
            raise RuntimeError(f"Bug: template {template.id} has no integration.")
        template_counts = counts.get(template.id)
        summaries.append(
            TemplateSummary(
                connector_id=template.id,
                name=template.name,
                source=template.source,
                integration_id=template.integration_id,
                connect_enabled=template.connect_enabled,
                connected_count=(
                    template_counts.connected_count if template_counts else 0
                ),
                error_count=template_counts.error_count if template_counts else 0,
                has_content_pair=get_content_pair(db_session, template.id) is not None,
            )
        )
    return summaries


@router.get("/templates/{connector_id}")
def get_template(
    connector_id: int,
    user: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> TemplateDetail:
    """The template with every user pair, DELETING ones too."""
    ensure_personal_index_enabled(user)
    return _detail(db_session, template_or_404(db_session, connector_id))


@router.patch("/templates/{connector_id}/connect-settings")
def update_connect_settings(
    connector_id: int,
    request: ConnectSettingsUpdateRequest,
    user: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> TemplateDetail:
    """Changes who may connect. Existing user pairs stay."""
    ensure_personal_index_enabled(user)
    template = update_connect_settings__no_commit(db_session, connector_id, request)
    db_session.commit()
    emit_audit_event(
        AuditAction.CONNECTOR_UPDATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="connector",
        resource_id=connector_id,
        extra=request.model_dump(mode="json", exclude_none=True),
    )
    return _detail(db_session, template)


@router.delete("/templates/{connector_id}", status_code=204)
def delete_template(
    connector_id: int,
    user: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> Response:
    """Sets every user pair to DELETING and stops new connections. The
    template row goes with its last pair; with no pairs it goes at once."""
    ensure_personal_index_enabled(user)
    tenant_id = get_current_tenant_id()
    deleted_now = delete_template__no_commit(db_session, tenant_id, connector_id)
    db_session.commit()
    if not deleted_now:
        send_connector_deletion_check(tenant_id)
    emit_audit_event(
        AuditAction.CONNECTOR_DELETE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="connector",
        resource_id=connector_id,
        extra={"personal_index_template": True},
    )
    return Response(status_code=204)


@router.post("/templates/{connector_id}/edit/plan")
def plan_template_edit_route(
    connector_id: int,
    proposal: TemplateEditProposal,
    user: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> TemplateEditPlanResponse:
    """Computes and stores the plan for moving the template to the proposed
    state. Writes nothing to the template. When the config changes, runs the
    blocking validation on up to three user pairs (about 3 s each)."""
    ensure_personal_index_enabled(user)
    stored = plan_template_edit(
        db_session,
        connector_id=connector_id,
        proposed=proposal,
        user=user,
    )
    return TemplateEditPlanResponse.from_stored(stored)


@router.get("/templates/{connector_id}/edit/plan/{plan_id}")
def get_template_edit_plan(
    connector_id: int,
    plan_id: UUID,
    user: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
) -> TemplateEditPlanResponse:
    """A stored plan of the caller's."""
    ensure_personal_index_enabled(user)
    return TemplateEditPlanResponse.from_stored(
        load_template_plan_for_user(plan_id, connector_id, user)
    )


def _kick_off_applied_template_edit(
    db_session: Session,
    *,
    tenant_id: str,
    connector_id: int,
    restarted_task_ids: list[str],
    background_check_cc_pair_ids: list[int],
) -> None:
    """Revokes the restarted attempts' tasks, wakes the indexing beat and
    starts the capability checks of the pairs apply did not validate. A
    failure only logs: the beats pick up the committed edit on their own."""
    try:
        revoke_restarted_attempt_tasks(client_app, restarted_task_ids)
        maybe_mark_tenant_active(tenant_id, caller="template_edit")
        client_app.send_task(
            OnyxCeleryTask.CHECK_FOR_INDEXING,
            kwargs={"tenant_id": tenant_id},
            priority=OnyxCeleryPriority.HIGH,
            expires=CHECK_FOR_INDEXING_EXPIRES_SECONDS,
        )
    except Exception:
        logger.exception(
            "Could not kick off the work of an applied template edit: connector=%s",
            connector_id,
        )
    for cc_pair_id in background_check_cc_pair_ids:
        cc_pair = get_connector_credential_pair_from_id(
            db_session, cc_pair_id, eager_load_connector=True
        )
        if cc_pair is None:
            continue
        try:
            start_capability_check_run(
                db_session,
                user=None,
                credential_id=cc_pair.credential_id,
                connector_id=connector_id,
                source=cc_pair.connector.source,
                trigger=CapabilityCheckTrigger.CONNECTOR_CONFIG_UPDATE,
            )
        except CapabilityRunEnqueueError:
            logger.exception(
                "Could not start the checks of user pair %s after a template edit",
                cc_pair_id,
            )


@router.post("/templates/{connector_id}/edit/apply")
def apply_template_edit_route(
    connector_id: int,
    request: TemplateEditApplyRequest,
    user: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> TemplateEditApplyResponse:
    """Applies a plan the caller computed, with their choices: writes the
    template once and requests the plan's steps on every live user pair.
    The plan is single use. A template that changed after planning gives 409
    EDIT_PLAN_STALE."""
    ensure_personal_index_enabled(user)
    tenant_id = get_current_tenant_id()
    stored = load_template_plan_for_user(request.plan_id, connector_id, user)
    applied = apply_template_edit(
        db_session,
        stored=stored,
        choices=EditPlanChoices(
            reconciliation=request.reconciliation,
            credential_path=request.credential_path,
            added_steps=request.added_steps,
            dropped_steps=request.dropped_steps,
        ),
        user=user,
    )
    emit_audit_event(
        AuditAction.CONNECTOR_UPDATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="connector",
        resource_id=connector_id,
        extra={
            "personal_index_template": True,
            "plan_id": str(stored.plan_id),
            "changed_settings": stored.plan.changed_settings,
            "changed_fields": [
                change.field_name for change in stored.plan.field_changes
            ],
            "steps": [step.kind.value for step in applied.steps],
            "cc_pair_count": len(applied.cc_pair_ids),
        },
    )
    _kick_off_applied_template_edit(
        db_session,
        tenant_id=tenant_id,
        connector_id=connector_id,
        restarted_task_ids=applied.restarted_task_ids,
        background_check_cc_pair_ids=applied.background_check_cc_pair_ids,
    )
    return TemplateEditApplyResponse(
        connector_id=connector_id,
        plan_id=stored.plan_id,
        steps=applied.steps,
        cc_pair_ids=applied.cc_pair_ids,
        background_check_cc_pair_ids=applied.background_check_cc_pair_ids,
        reactivated_cc_pair_ids=applied.reactivated_cc_pair_ids,
    )
