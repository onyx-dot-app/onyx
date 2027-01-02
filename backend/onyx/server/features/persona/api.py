from typing import Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from onyx.auth.permission_projection import persona_permissions
from onyx.auth.permissions import (
    has_global_permission,
    has_permission,
    require_permission,
)
from onyx.auth.users import (
    current_chat_accessible_user,
    current_limited_user,
    scope_exempt,
)
from onyx.background.celery.tasks.beat_schedule import BEAT_EXPIRES_DEFAULT
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.configs.app_configs import DISABLE_VECTOR_DB
from onyx.configs.constants import (
    PUBLIC_API_TAGS,
    FileOrigin,
    MilestoneRecordType,
    OnyxCeleryPriority,
    OnyxCeleryTask,
)
from onyx.db.engine.sql_engine import get_session, get_session_with_current_tenant
from onyx.db.enums import Permission, PermissionAuthority, PersonaSharePermission
from onyx.db.file_record import get_filerecord_by_file_id_optional
from onyx.db.integration_access import load_user_integration_states
from onyx.db.integration_policy import (
    list_persona_integration_snapshots,
    list_persona_link_settings,
    list_persona_mcp_tools,
    list_persona_openapi_tools,
)
from onyx.db.models import User
from onyx.db.persona import (
    can_delete_persona,
    can_edit_persona,
    can_view_persona_stats,
    create_assistant_label,
    create_update_persona,
    delete_persona_label,
    fetch_persona_by_id_for_user,
    get_assistant_labels,
    get_minimal_persona_snapshots_for_user,
    get_minimal_persona_snapshots_paginated,
    get_persona_by_id,
    get_persona_count_for_user,
    get_persona_snapshots_for_user,
    get_persona_snapshots_paginated,
    get_personas_by_ids,
    is_persona_editable_by_user,
    lock_persona_for_save__no_commit,
    lock_persona_for_share__no_commit,
    mark_persona_as_deleted,
    mark_persona_as_not_deleted,
    mark_persona_user_files_for_sync,
    remove_user_from_persona_shares,
    update_persona_label,
    update_persona_public_status,
    update_persona_shared,
    update_personas_display_priority,
)
from onyx.db.persona_access import (
    check_agent_installation_policy,
    load_user_persona_states,
    set_persona_group_settings__no_commit,
    set_persona_preference__no_commit,
)
from onyx.db.persona_sharing import (
    get_persona_access_level,
    get_user_group_ids_for_user,
    persona_ownership_is_vacant,
)
from onyx.db.users import get_active_admin_count
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.serving import (
    INLINE_SAFE_IMAGE_MIME_TYPES,
    RESPONSE_POLICY_VERSION,
    resolve_inline_disposition,
)
from onyx.integrations.models import PersonaIntegrationLink
from onyx.server.documents.models import PaginatedReturn
from onyx.server.features.persona.constants import (
    ADMIN_AGENTS_RESOURCE,
    AGENTS_RESOURCE,
)
from onyx.server.features.persona.models import (
    AgentBulkActionRequest,
    AgentBulkFailure,
    AgentBulkResponse,
    AgentBulkShareRequest,
    AgentBulkSharing,
    AgentInstallationPolicyRequest,
    AgentPreferenceRequest,
    AgentUserState,
    FullPersonaSnapshot,
    MinimalPersonaSnapshot,
    PersonaGroupShareRequest,
    PersonaLabelCreate,
    PersonaLabelResponse,
    PersonaPatchRequest,
    PersonaSnapshot,
    PersonaUpsertRequest,
    PersonaUserShareRequest,
)
from onyx.server.features.tool.api import openapi_tool_snapshots
from onyx.server.features.tool.models import ToolSnapshot
from onyx.server.manage.llm.api import get_valid_model_configuration_ids_for_persona
from onyx.server.manage.llm.provider_cache import invalidate_provider_listing_cache
from onyx.server.models import DisplayPriorityRequest
from onyx.server.settings.store import load_settings
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from onyx.utils.file import sniff_mime_type
from onyx.utils.logger import setup_logger
from onyx.utils.telemetry import mt_cloud_telemetry
from onyx.utils.variable_functionality import fetch_versioned_implementation
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


def _persona_sharing_state(db_session: Session, persona_id: int) -> dict[str, Any]:
    """Who can reach the agent after a change, as saved. Events use it instead
    of the request, because helpers drop the changes a caller may not make."""
    try:
        personas = get_personas_by_ids([persona_id], db_session)
        if not personas:
            return {}
        persona = personas[0]
        return {
            "is_public": persona.is_public,
            "public_permission": persona.public_permission.value,
            "owner_user_id": str(persona.user_id) if persona.user_id else None,
            "owner_group_id": persona.owner_group_id,
            "user_shares": [
                {"user_id": str(share.user_id), "permission": share.permission.value}
                for share in persona.user_shares
            ],
            "group_shares": [
                {"group_id": share.user_group_id, "permission": share.permission.value}
                for share in persona.group_shares
            ],
        }
    except Exception:
        # The change is already saved; the audit detail must not fail it.
        logger.warning("Failed to read agent sharing state for audit", exc_info=True)
        return {}


def _emit_persona_event(
    action: AuditAction,
    user: User,
    persona_id: int,
    extra: dict[str, Any] | None = None,
) -> None:
    emit_audit_event(
        action,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="persona",
        resource_id=persona_id,
        extra=extra,
    )


def _request_user_file_sync() -> None:
    """Send the check that writes changed agent links and access of user files to the
    index. Without it, an agent does not find its files until the next beat."""
    if DISABLE_VECTOR_DB:
        return
    try:
        client_app.send_task(
            OnyxCeleryTask.CHECK_FOR_USER_FILE_PROJECT_SYNC,
            kwargs={"tenant_id": get_current_tenant_id()},
            priority=OnyxCeleryPriority.HIGH,
            expires=BEAT_EXPIRES_DEFAULT,
        )
    except Exception:
        # The change is committed, and beat sends the same check.
        logger.exception("Could not request the user file sync")


def _validate_user_knowledge_enabled(
    persona_upsert_request: PersonaUpsertRequest, action: str
) -> None:
    """Check if user knowledge is enabled when user files/projects are provided."""
    settings = load_settings()
    if not settings.user_knowledge_enabled:
        # Only user files are supported going forward; keep getattr for backward compat
        if persona_upsert_request.user_file_ids or getattr(  # ods: ignore[getattr]
            persona_upsert_request, "user_project_ids", None
        ):
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST,
                f"User Knowledge is disabled. Cannot {action} assistant with user files or projects.",
            )


def _validate_vector_db_knowledge(
    persona_upsert_request: PersonaUpsertRequest | PersonaPatchRequest,
) -> None:
    """Reject connector-sourced knowledge types when vector DB is disabled.

    document_sets, hierarchy_nodes, and attached_documents all depend on
    the vector DB for search filtering. user_files are still allowed because
    they use the FileReaderTool path instead.
    """
    if not DISABLE_VECTOR_DB:
        return

    if persona_upsert_request.document_set_ids:
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST,
            "Cannot attach document sets to an assistant when the vector database is disabled (DISABLE_VECTOR_DB is set).",
        )
    if persona_upsert_request.hierarchy_node_ids:
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST,
            "Cannot attach hierarchy nodes to an assistant when the vector database is disabled (DISABLE_VECTOR_DB is set).",
        )
    if persona_upsert_request.document_ids:
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST,
            "Cannot attach documents to an assistant when the vector database is disabled (DISABLE_VECTOR_DB is set).",
        )


admin_router = APIRouter(prefix="/admin/persona")
basic_router = APIRouter(prefix="/persona")

# NOTE: Users know this functionality as "agents", so we want to start moving
# nomenclature of these REST resources to match that.
admin_agents_router = APIRouter(prefix=ADMIN_AGENTS_RESOURCE)
agents_router = APIRouter(prefix=AGENTS_RESOURCE)


class IsListedRequest(BaseModel):
    is_listed: bool


class IsPublicRequest(BaseModel):
    is_public: bool


@admin_router.patch("/{persona_id}/listed", deprecated=True)
def patch_persona_visibility(
    persona_id: int,
    is_listed_request: IsListedRequest,
    user: User = Depends(require_permission(Permission.MANAGE_AGENTS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Released Terraform providers (0.3.0, 0.4.0) send `is_public=true` for
    an agent with `is_listed = false`, then call this route. Unlisting it makes
    it private, as migration 6f859e35489c did for each unlisted agent: no
    public access and no user or group shares. `is_listed: true` changes
    nothing, so it never makes an agent public again."""
    if is_listed_request.is_listed:
        fetch_persona_by_id_for_user(
            db_session=db_session, persona_id=persona_id, user=user, get_editable=True
        )
        return
    update_persona_shared(
        persona_id=persona_id,
        user_ids=None,
        user=user,
        db_session=db_session,
        is_public=False,
        user_shares={},
        group_shares={},
    )


@basic_router.patch("/{persona_id}/public")
def patch_user_persona_public_status(
    persona_id: int,
    is_public_request: IsPublicRequest,
    # BASIC_ACCESS + GATE 2, matching /share: update_persona_public_status enforces
    # owner / owner-group / global MANAGE_AGENTS. Requiring ADD_AGENTS here would 403 an
    # owner who can publish the same agent through /share.
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    try:
        update_persona_public_status(
            persona_id=persona_id,
            is_public=is_public_request.is_public,
            db_session=db_session,
            user=user,
        )
    except ValueError as e:
        logger.exception("Failed to update persona public status")
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, str(e))
    _request_user_file_sync()
    _emit_persona_event(
        AuditAction.PERSONA_UPDATE,
        user,
        persona_id,
        {
            "change": "public_status",
            **_persona_sharing_state(db_session, persona_id),
        },
    )


def _require_organization_agent_manager(user: User) -> None:
    if not has_global_permission(user, Permission.MANAGE_AGENTS):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only an organization-wide agent manager can set the access policy.",
        )


@admin_router.patch("/{persona_id}/installation-policy")
def patch_agent_installation_policy(
    persona_id: int,
    request: AgentInstallationPolicyRequest,
    user: User = Depends(require_permission(Permission.MANAGE_AGENTS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Set the organization setting of an agent and the settings of groups."""
    _require_organization_agent_manager(user)
    persona = fetch_persona_by_id_for_user(
        db_session=db_session, persona_id=persona_id, user=user, get_editable=True
    )
    group_settings = {
        setting.group_id: setting.installation_policy
        for setting in request.group_settings
    }
    if len(group_settings) != len(request.group_settings):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Each group can appear only one time."
        )
    if request.installation_policy is not None:
        check_agent_installation_policy(request.installation_policy)
        persona.installation_policy = request.installation_policy
    if set_persona_group_settings__no_commit(persona_id, group_settings, db_session):
        mark_persona_user_files_for_sync(persona_id, db_session)
    db_session.commit()
    _emit_persona_event(
        AuditAction.PERSONA_UPDATE,
        user,
        persona_id,
        {
            "change": "installation_policy",
            "installation_policy": persona.installation_policy.value,
            "group_settings": {
                str(group_id): policy.value if policy else None
                for group_id, policy in group_settings.items()
            },
        },
    )


@admin_agents_router.post("/bulk")
def bulk_update_agents(
    request: AgentBulkShareRequest | AgentBulkActionRequest,
    # A scoped manager reaches Admin → Agents too; each agent's own check below
    # decides what the user may share or delete.
    user: User = Depends(
        require_permission(Permission.MANAGE_AGENTS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> AgentBulkResponse:
    """Change the access of many agents, or delete them, one agent at a time.
    An agent that fails is reported and the others still change."""
    sharing = request.sharing if isinstance(request, AgentBulkShareRequest) else None
    if sharing is not None and sharing.installation_policy is not None:
        _require_organization_agent_manager(user)
        check_agent_installation_policy(sharing.installation_policy)
    succeeded: list[int] = []
    failed: list[AgentBulkFailure] = []
    for persona_id in dict.fromkeys(request.persona_ids):
        try:
            if sharing is None:
                mark_persona_as_deleted(
                    persona_id=persona_id, user=user, db_session=db_session
                )
                _emit_persona_event(AuditAction.PERSONA_DELETE, user, persona_id)
            else:
                _share_one_agent(persona_id, sharing, user, db_session)
            succeeded.append(persona_id)
        except (
            OnyxError,
            ValueError,
            PermissionError,
            IntegrityError,
            # A group share on a build without groups.
            NotImplementedError,
        ) as error:
            db_session.rollback()
            if isinstance(error, OnyxError):
                detail = error.detail
            elif isinstance(error, IntegrityError):
                # A user or group deleted after the picker loaded.
                detail = "A selected user or group no longer exists."
            else:
                detail = str(error)
            failed.append(AgentBulkFailure(persona_id=persona_id, detail=detail))
    return AgentBulkResponse(succeeded=succeeded, failed=failed)


def _share_one_agent(
    persona_id: int, sharing: AgentBulkSharing, user: User, db_session: Session
) -> None:
    # The merge below reads the shares; a share added meanwhile must stay.
    lock_persona_for_share__no_commit(persona_id, db_session)
    persona = fetch_persona_by_id_for_user(
        db_session=db_session, persona_id=persona_id, user=user, get_editable=True
    )
    if persona.builtin_persona:
        raise ValueError("Built-in agents cannot be shared.")
    # Organization access is the owner's or an organization-wide manager's
    # call: an editor's change would be dropped, so it fails instead.
    if (
        sharing.is_public is not None or sharing.public_permission is not None
    ) and not can_delete_persona(user, persona, db_session):
        raise PermissionError(
            "Only the owner or an organization-wide agent manager can change "
            "who in the organization can use this agent."
        )
    changes_shares = (
        sharing.is_public is not None
        or sharing.public_permission is not None
        or sharing.user_shares
        or sharing.group_shares
    )
    if changes_shares:
        user_shares = {
            share.user_id: share.permission
            for share in persona.user_shares
            if share.user_id is not None
        }
        user_shares |= {s.user_id: s.permission for s in sharing.user_shares}
        group_shares = {
            share.user_group_id: share.permission for share in persona.group_shares
        }
        group_shares |= {s.group_id: s.permission for s in sharing.group_shares}
        update_persona_shared(
            persona_id=persona_id,
            user_ids=None,
            user=user,
            db_session=db_session,
            is_public=sharing.is_public,
            public_permission=sharing.public_permission,
            user_shares=user_shares if sharing.user_shares else None,
            group_shares=group_shares if sharing.group_shares else None,
        )
    if sharing.installation_policy is not None:
        persona.installation_policy = sharing.installation_policy
        db_session.commit()
    _emit_persona_event(
        AuditAction.PERSONA_UPDATE,
        user,
        persona_id,
        {"change": "bulk_share", **_persona_sharing_state(db_session, persona_id)},
    )


@admin_agents_router.patch("/display-priorities")
def patch_agents_display_priorities(
    display_priority_request: DisplayPriorityRequest,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    try:
        update_personas_display_priority(
            display_priority_map=display_priority_request.display_priority_map,
            db_session=db_session,
            user=user,
            commit_db_txn=True,
        )
    except ValueError as e:
        logger.exception("Failed to update agent display priorities.")
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, str(e))


def _admin_list_get_editable(user: User, get_editable: bool) -> bool:
    """GATE 2 (read) for the admin agent lists: pin a scoped manager to the editable set.
    The non-editable branch of ``_add_user_filters`` has no scope restriction, so without
    this they'd see every listed agent in the org. Global holders keep what they asked for."""
    if has_permission(user, Permission.READ_AGENTS) is PermissionAuthority.SCOPED:
        return True
    return get_editable


@admin_router.get("", tags=PUBLIC_API_TAGS)
def list_personas_admin(
    user: User = Depends(require_permission(Permission.READ_AGENTS, allow_scope=True)),
    db_session: Session = Depends(get_session),
    include_deleted: bool = False,
    get_editable: bool = Query(False, description="If true, return editable personas"),
) -> list[PersonaSnapshot]:
    return get_persona_snapshots_for_user(
        user=user,
        db_session=db_session,
        get_editable=_admin_list_get_editable(user, get_editable),
        include_deleted=include_deleted,
    )


@admin_agents_router.get("", tags=PUBLIC_API_TAGS)
def get_agents_admin_paginated(
    page_num: int = Query(0, ge=0, description="Page number (0-indexed)."),
    page_size: int = Query(10, ge=1, le=1000, description="Items per page."),
    user: User = Depends(require_permission(Permission.READ_AGENTS, allow_scope=True)),
    db_session: Session = Depends(get_session),
    include_deleted: bool = Query(
        False, description="If true, includes deleted personas."
    ),
    get_editable: bool = Query(
        False, description="If true, only returns editable personas."
    ),
    include_default: bool = Query(
        True, description="If true, includes builtin/default personas."
    ),
) -> PaginatedReturn[PersonaSnapshot]:
    """Paginated endpoint for listing agents (formerly personas) (admin view).

    Returns items for the requested page plus total count.
    Agents are ordered by display_priority (ASC, nulls last) then by ID (ASC).
    """
    # Resolve once — the page and its total must use the same filter.
    scoped_get_editable = _admin_list_get_editable(user, get_editable)
    agents = get_persona_snapshots_paginated(
        user=user,
        db_session=db_session,
        page_num=page_num,
        page_size=page_size,
        get_editable=scoped_get_editable,
        include_default=include_default,
        include_deleted=include_deleted,
    )

    total_count = get_persona_count_for_user(
        user=user,
        db_session=db_session,
        get_editable=scoped_get_editable,
        include_default=include_default,
        include_deleted=include_deleted,
    )

    return PaginatedReturn(
        items=agents,
        total_items=total_count,
    )


@admin_router.patch("/{persona_id}/undelete", tags=PUBLIC_API_TAGS)
def undelete_persona(
    persona_id: int,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    mark_persona_as_not_deleted(
        persona_id=persona_id,
        user=user,
        db_session=db_session,
    )
    _request_user_file_sync()
    _emit_persona_event(
        AuditAction.PERSONA_UPDATE,
        user,
        persona_id,
        {"change": "undelete", **_persona_sharing_state(db_session, persona_id)},
    )


# Every allowlisted image type is identified by its first few bytes.
_AVATAR_SNIFF_BYTES = 2048


# used for assistant profile pictures
@admin_router.post("/upload-image")
def upload_file(
    file: UploadFile,
    _: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> dict[str, str]:
    # Store the type sniffed from the bytes, never the client-declared one.
    header: bytes = file.file.read(_AVATAR_SNIFF_BYTES)
    file.file.seek(0)
    file_type: str | None = sniff_mime_type(header, INLINE_SAFE_IMAGE_MIME_TYPES)
    if file_type is None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Avatar must be a PNG, JPEG, GIF, or WebP image",
        )
    file_store = get_default_file_store()
    file_id: str = file_store.save_file(
        content=file.file,
        display_name=file.filename,
        file_origin=FileOrigin.CHAT_UPLOAD,
        file_type=file_type,
    )
    return {"file_id": file_id}


"""Endpoints for all"""


@basic_router.post("", tags=PUBLIC_API_TAGS)
def create_persona(
    persona_upsert_request: PersonaUpsertRequest,
    user: User = Depends(require_permission(Permission.ADD_AGENTS, allow_scope=True)),
    db_session: Session = Depends(get_session),
) -> FullPersonaSnapshot:
    tenant_id = get_current_tenant_id()

    _validate_user_knowledge_enabled(persona_upsert_request, "create")
    _validate_vector_db_knowledge(persona_upsert_request)

    persona_snapshot = create_update_persona(
        persona_id=None,
        create_persona_request=persona_upsert_request,
        user=user,
        db_session=db_session,
    )
    _request_user_file_sync()
    _emit_persona_event(
        AuditAction.PERSONA_CREATE,
        user,
        persona_snapshot.id,
        {
            "name": persona_upsert_request.name,
            **_persona_sharing_state(db_session, persona_snapshot.id),
        },
    )
    mt_cloud_telemetry(
        tenant_id=tenant_id,
        distinct_id=str(user.id),
        event=MilestoneRecordType.CREATED_ASSISTANT,
    )

    return get_persona(persona_snapshot.id, user, db_session)


# NOTE: This endpoint cannot update persona configuration options that
# are core to the persona, such as its display priority and
# whether or not the assistant is a built-in / default assistant
@basic_router.patch("/{persona_id}", tags=PUBLIC_API_TAGS)
def update_persona(
    persona_id: int,
    persona_upsert_request: PersonaUpsertRequest,
    # Editable is the gate (get_editable fetch in create_update_persona), not ADD_AGENTS — an
    # editor-shared user should be able to edit the agent they were granted access to.
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> FullPersonaSnapshot:
    _validate_vector_db_knowledge(persona_upsert_request)
    return _save_persona(persona_id, persona_upsert_request, user, db_session)


@basic_router.patch("/{persona_id}/fields")
def patch_persona_fields(
    persona_id: int,
    request: PersonaPatchRequest,
    # Editable is the gate, as for a whole-agent save.
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> FullPersonaSnapshot:
    """Change only the fields that the request sends, in one transaction. The
    agent page's edit mode saves this way, so a save never writes back a field
    that the editor cannot read."""
    # Only the sent knowledge is checked: an agent that keeps document sets
    # can still change its other fields when the vector DB is disabled.
    _validate_vector_db_knowledge(request)
    # Only an editor takes the lock. The stored values fill the unsent
    # fields, so they are read again under the lock that the save holds; a
    # save in between cannot be written back over.
    persona = fetch_persona_by_id_for_user(
        db_session=db_session, persona_id=persona_id, user=user, get_editable=True
    )
    lock_persona_for_save__no_commit(persona_id, db_session)
    db_session.expire(persona)
    persona = fetch_persona_by_id_for_user(
        db_session=db_session, persona_id=persona_id, user=user, get_editable=True
    )
    stored = {
        "name": persona.name,
        "description": persona.description,
        "system_prompt": persona.system_prompt,
        "task_prompt": persona.task_prompt,
        "replace_base_system_prompt": persona.replace_base_system_prompt,
        "datetime_aware": persona.datetime_aware,
        "starter_messages": persona.starter_messages,
        "default_model_configuration_id": persona.default_model_configuration_id,
        "search_start_date": persona.search_start_date,
        "uploaded_image_id": persona.uploaded_image_id,
        "icon_name": persona.icon_name,
        "document_set_ids": [document_set.id for document_set in persona.document_sets],
        # Tools, integration links, sharing, labels, files, attachments and
        # delegation: None keeps them.
    }
    sent = request.model_dump(
        exclude_unset=True,
        exclude={
            "add_tool_ids",
            "remove_tool_ids",
            "set_integrations",
            "remove_integration_ids",
        },
    )
    # The tool and link changes apply to the stored values, read under the
    # lock.
    add = request.add_tool_ids or []
    remove = set(request.remove_tool_ids or [])
    if add or remove:
        built_in = [tool.id for tool in persona.tools if tool.in_code_tool_id]
        stored["tool_ids"] = [
            tool_id for tool_id in built_in if tool_id not in remove
        ] + [
            tool_id
            for tool_id in dict.fromkeys(add)
            if tool_id not in built_in and tool_id not in remove
        ]
    # New tool ids without links would replace the links of the integrations
    # that have an OpenAPI or an old MCP tool, so the stored links go with
    # them.
    if (
        "tool_ids" in stored
        or request.set_integrations is not None
        or request.remove_integration_ids is not None
    ):
        links = list_persona_link_settings(db_session, persona_id)
        for link in request.set_integrations or []:
            links[link.integration_id] = link.action_settings
        for integration_id in request.remove_integration_ids or []:
            links.pop(integration_id, None)
        stored["integrations"] = [
            PersonaIntegrationLink(
                integration_id=integration_id, action_settings=settings
            )
            for integration_id, settings in links.items()
        ]
    # The avatar is an uploaded image or an icon; a request that sends one
    # clears the other, and null for both is the default avatar.
    avatar_sent = "uploaded_image_id" in sent or "icon_name" in sent
    if avatar_sent:
        if request.uploaded_image_id is not None and request.icon_name is not None:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT, "Send an image or an icon, not both."
            )
        stored["uploaded_image_id"] = None
        stored["icon_name"] = None
    merged = PersonaUpsertRequest.model_validate(
        {**stored, **sent, "remove_image": avatar_sent}
    )
    return _save_persona(persona_id, merged, user, db_session)


def _save_persona(
    persona_id: int,
    persona_upsert_request: PersonaUpsertRequest,
    user: User,
    db_session: Session,
) -> FullPersonaSnapshot:
    _validate_user_knowledge_enabled(persona_upsert_request, "update")

    persona_snapshot = create_update_persona(
        persona_id=persona_id,
        create_persona_request=persona_upsert_request,
        user=user,
        db_session=db_session,
    )
    # The persona's default model is baked into the cached LLM provider listing
    # (see onyx/server/manage/llm/provider_cache.py), so edits must drop it.
    invalidate_provider_listing_cache()
    _request_user_file_sync()
    _emit_persona_event(
        AuditAction.PERSONA_UPDATE,
        user,
        persona_snapshot.id,
        {
            "change": "config",
            "name": persona_upsert_request.name,
            **_persona_sharing_state(db_session, persona_snapshot.id),
        },
    )
    return get_persona(persona_snapshot.id, user, db_session)


class PersonaLabelPatchRequest(BaseModel):
    label_name: str


@basic_router.get("/labels")
def get_labels(
    db: Session = Depends(get_session),
    _: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> list[PersonaLabelResponse]:
    return [
        PersonaLabelResponse.from_model(label)
        for label in get_assistant_labels(db_session=db)
    ]


@basic_router.post("/labels")
def create_label(
    label: PersonaLabelCreate,
    db: Session = Depends(get_session),
    _: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> PersonaLabelResponse:
    """Create a new assistant label"""
    try:
        label_model = create_assistant_label(name=label.name, db_session=db)
        return PersonaLabelResponse.from_model(label_model)
    except IntegrityError:
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST,
            f"Label with name '{label.name}' already exists. Please choose a different name.",
        )


@admin_router.patch("/label/{label_id}")
def patch_persona_label(
    label_id: int,
    persona_label_patch_request: PersonaLabelPatchRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    update_persona_label(
        label_id=label_id,
        label_name=persona_label_patch_request.label_name,
        db_session=db_session,
    )


@admin_router.delete("/label/{label_id}")
def delete_label(
    label_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    delete_persona_label(label_id=label_id, db_session=db_session)


class PersonaShareRequest(BaseModel):
    # Legacy id-lists: shares keep an existing row's level, new rows get VIEWER
    user_ids: list[UUID] | None = None
    group_ids: list[int] | None = None
    # Leveled shares: full replacement including permission levels
    user_shares: list[PersonaUserShareRequest] | None = None
    group_shares: list[PersonaGroupShareRequest] | None = None
    is_public: bool | None = None
    public_permission: PersonaSharePermission | None = None
    label_ids: list[int] | None = None

    @model_validator(mode="after")
    def _reject_legacy_and_leveled(self) -> "PersonaShareRequest":
        # A stale client sending both forms would silently lose the legacy list
        # (the leveled map wins downstream); reject the ambiguity at the boundary.
        if self.user_ids is not None and self.user_shares is not None:
            raise ValueError("Provide either user_ids or user_shares, not both")
        if self.group_ids is not None and self.group_shares is not None:
            raise ValueError("Provide either group_ids or group_shares, not both")
        return self


# We notify each user when a user is shared with them
@basic_router.patch("/{persona_id}/share")
def share_persona(
    persona_id: int,
    persona_share_request: PersonaShareRequest,
    # Editable is the gate (get_editable fetch in update_persona_shared), not ADD_AGENTS — an
    # editor-shared user should still manage the agent's sharing.
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    user_shares = (
        {share.user_id: share.permission for share in persona_share_request.user_shares}
        if persona_share_request.user_shares is not None
        else None
    )
    group_shares = (
        {
            share.group_id: share.permission
            for share in persona_share_request.group_shares
        }
        if persona_share_request.group_shares is not None
        else None
    )
    try:
        update_persona_shared(
            persona_id=persona_id,
            user=user,
            db_session=db_session,
            user_ids=persona_share_request.user_ids,
            group_ids=persona_share_request.group_ids,
            user_shares=user_shares,
            group_shares=group_shares,
            is_public=persona_share_request.is_public,
            public_permission=persona_share_request.public_permission,
            label_ids=persona_share_request.label_ids,
        )
    except PermissionError as e:
        logger.exception("Failed to share persona")
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, str(e))
    except NotImplementedError as e:
        logger.exception("Failed to share persona")
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))
    except ValueError as e:
        logger.exception("Failed to share persona")
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))
    _request_user_file_sync()
    _emit_persona_event(
        AuditAction.PERSONA_UPDATE,
        user,
        persona_id,
        {
            "change": "share",
            **_persona_sharing_state(db_session, persona_id),
        },
    )


class TransferPersonaOwnershipRequest(BaseModel):
    new_owner_user_id: UUID | None = None
    new_owner_group_id: int | None = None


@basic_router.post("/{persona_id}/transfer-ownership")
def transfer_persona_ownership_endpoint(
    persona_id: int,
    transfer_request: TransferPersonaOwnershipRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    versioned_transfer = fetch_versioned_implementation(
        "onyx.db.persona", "transfer_persona_ownership"
    )
    try:
        versioned_transfer(
            persona_id=persona_id,
            user=user,
            db_session=db_session,
            new_owner_user_id=transfer_request.new_owner_user_id,
            new_owner_group_id=transfer_request.new_owner_group_id,
        )
    except PermissionError as e:
        logger.exception("Failed to transfer persona ownership")
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, str(e))
    except (ValueError, NotImplementedError) as e:
        logger.exception("Failed to transfer persona ownership")
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))
    _request_user_file_sync()
    _emit_persona_event(
        AuditAction.PERSONA_UPDATE,
        user,
        persona_id,
        {
            "change": "transfer_ownership",
            **_persona_sharing_state(db_session, persona_id),
        },
    )


@basic_router.delete("/{persona_id}/share/me")
def leave_persona_shares(
    persona_id: int,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    try:
        remove_user_from_persona_shares(
            persona_id=persona_id,
            user=user,
            db_session=db_session,
        )
    except ValueError as e:
        logger.exception("Failed to remove user from persona shares")
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))
    _request_user_file_sync()


@basic_router.delete("/{persona_id}", tags=PUBLIC_API_TAGS)
def delete_persona(
    persona_id: int,
    # allow_scope admits an owner who holds ADD_AGENTS only by scope; ownership is enforced
    # below (mark_persona_as_deleted → get_persona_by_id).
    user: User = Depends(require_permission(Permission.ADD_AGENTS, allow_scope=True)),
    db_session: Session = Depends(get_session),
) -> None:
    try:
        mark_persona_as_deleted(
            persona_id=persona_id,
            user=user,
            db_session=db_session,
        )
    except ValueError as e:
        logger.exception("Failed to delete persona")
        # An agent this caller may edit but which is already a tombstone is gone,
        # not forbidden. Only checked once the delete has already failed, so the
        # happy path costs no extra query.
        try:
            persona = get_persona_by_id(
                persona_id=persona_id,
                user=user,
                db_session=db_session,
                include_deleted=True,
            )
        except ValueError:
            logger.info(
                "Agent %s is not readable by this caller even including tombstones; "
                "reporting the failed delete as an authorization error",
                persona_id,
            )
        else:
            if persona.deleted:
                raise OnyxError(
                    OnyxErrorCode.PERSONA_NOT_FOUND,
                    f"Agent with ID {persona_id} is already deleted",
                ) from e
            if persona.builtin_persona:
                # Editable by everyone and deletable by no one — mark_persona_as_deleted
                # is the only other ValueError source that reaches this branch.
                raise OnyxError(
                    OnyxErrorCode.BAD_REQUEST,
                    "Built-in agents cannot be deleted.",
                ) from e
        # A non-owner failed the ownership check; its ValueError would 400 via the global
        # handler, so surface the real authorization failure as a 403.
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "You can only delete agents you created.",
        ) from e
    _request_user_file_sync()
    _emit_persona_event(AuditAction.PERSONA_DELETE, user, persona_id)


# scope_exempt: the auth dependency below carries no require_permission marker,
# so without this a scoped PAT is rejected fail-closed. MCP clients need this
# route to resolve an agent name for a scoped search.
@basic_router.get("", dependencies=[Depends(scope_exempt)])
def list_personas(
    user: User = Depends(current_chat_accessible_user),
    db_session: Session = Depends(get_session),
    include_deleted: bool = False,
    persona_ids: list[int] = Query(None),
) -> list[MinimalPersonaSnapshot]:
    personas = get_minimal_persona_snapshots_for_user(
        user=user,
        include_deleted=include_deleted,
        db_session=db_session,
        get_editable=False,
    )

    if persona_ids:
        personas = [p for p in personas if p.id in persona_ids]

    return personas


@basic_router.get("/states")
def list_agent_states(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[AgentUserState]:
    """The agents the user can add, each with whether it is on for the
    user."""
    return load_user_persona_states(user.id, db_session)


@basic_router.put("/{persona_id}/preference")
def set_agent_preference(
    persona_id: int,
    request: AgentPreferenceRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Add or disable an agent for the user. Disable also unpins it."""
    set_persona_preference__no_commit(user.id, persona_id, request.enabled, db_session)
    db_session.commit()


@agents_router.get("", tags=PUBLIC_API_TAGS)
def get_agents_paginated(
    page_num: int = Query(0, ge=0, description="Page number (0-indexed)."),
    page_size: int = Query(10, ge=1, le=1000, description="Items per page."),
    user: User = Depends(current_chat_accessible_user),
    db_session: Session = Depends(get_session),
    include_deleted: bool = Query(
        False, description="If true, includes deleted personas."
    ),
    get_editable: bool = Query(
        False, description="If true, only returns editable personas."
    ),
    include_default: bool = Query(
        True, description="If true, includes builtin/default personas."
    ),
) -> PaginatedReturn[MinimalPersonaSnapshot]:
    """Paginated endpoint for listing agents available to the user.

    Returns items for the requested page plus total count.
    Personas are ordered by display_priority (ASC, nulls last) then by ID (ASC).

    NOTE: persona_ids filter is not supported with pagination. Use the
    non-paginated endpoint if filtering by specific IDs is needed.
    """
    agents = get_minimal_persona_snapshots_paginated(
        user=user,
        db_session=db_session,
        page_num=page_num,
        page_size=page_size,
        get_editable=get_editable,
        include_default=include_default,
        include_deleted=include_deleted,
    )

    total_count = get_persona_count_for_user(
        user=user,
        db_session=db_session,
        get_editable=get_editable,
        include_default=include_default,
        include_deleted=include_deleted,
    )

    return PaginatedReturn(
        items=agents,
        total_items=total_count,
    )


@basic_router.get("/{persona_id}", tags=PUBLIC_API_TAGS)
def get_persona(
    persona_id: int,
    user: User = Depends(current_limited_user),
    db_session: Session = Depends(get_session),
) -> FullPersonaSnapshot:
    user_group_ids: set[int] = (
        get_user_group_ids_for_user(db_session, user.id) if user is not None else set()
    )
    try:
        persona = get_persona_by_id(
            persona_id=persona_id,
            user=user,
            db_session=db_session,
            is_for_edit=False,
            user_group_ids=user_group_ids,
        )
    except ValueError as e:
        # Caller-scoped, like GET /manage/admin/document-set/{id}: someone who
        # cannot see the agent gets not-found rather than a 403 that leaks it.
        raise OnyxError(
            OnyxErrorCode.PERSONA_NOT_FOUND,
            f"Agent with ID {persona_id} does not exist",
        ) from e

    snapshot = FullPersonaSnapshot.from_model(persona)
    snapshot.integrations = list_persona_integration_snapshots(persona.id, db_session)
    # Old custom and MCP tool ids come from the integration links, so they
    # round-trip through tool_ids. A tool of an integration that the viewer
    # has no access to keeps its id and gives nothing else of the tool. Each
    # reader of the agent gets no header values: they can hold shared secrets.
    visible_integrations = (
        None
        if has_global_permission(user, Permission.MANAGE_ACTIONS)
        else {
            state.integration_id
            for state in load_user_integration_states(
                [user.id],
                db_session,
                [link.integration_id for link in snapshot.integrations],
            )
        }
    )

    def viewer_snapshot(integration_id: int, tool: ToolSnapshot) -> ToolSnapshot:
        if visible_integrations is None or integration_id in visible_integrations:
            return tool.model_copy(update={"custom_headers": None})
        return tool.model_copy(
            update={
                "description": "",
                "definition": None,
                "custom_headers": None,
                "user_id": None,
            }
        )

    custom_tools = list_persona_openapi_tools(persona.id, db_session)
    custom_snapshots = [
        viewer_snapshot(integration.id, tool_snapshot)
        for (_, integration), tool_snapshot in zip(
            custom_tools, openapi_tool_snapshots(custom_tools, db_session), strict=True
        )
    ]
    mcp_tools = [
        viewer_snapshot(
            integration_id,
            ToolSnapshot.from_model(tool, integration_id=integration_id),
        )
        for integration_id, tool, _, selected in list_persona_mcp_tools(
            persona.id, db_session
        )
        if selected
    ]
    snapshot.tools = (
        [tool for tool in snapshot.tools if tool.in_code_tool_id is not None]
        + custom_snapshots
        + mcp_tools
    )
    # Hide a pinned model this viewer cannot use. The check is viewer-relative, so
    # it changes only the response, never the stored agent.
    if persona.default_model_configuration_id:
        valid_ids = get_valid_model_configuration_ids_for_persona(
            persona, user, db_session
        )
        if persona.default_model_configuration_id not in valid_ids:
            snapshot.default_model_configuration_id = None
    if user is not None:
        snapshot.user_permission = get_persona_access_level(
            persona, user, user_group_ids
        )
        is_editable = is_persona_editable_by_user(db_session, persona.id, user)
        snapshot.permissions = persona_permissions(
            can_edit=can_edit_persona(
                user,
                persona,
                db_session,
                is_editable=is_editable,
                user_group_ids=user_group_ids,
            ),
            # share tracks the share guard (get_editable), broader than edit's scope gate
            can_share=is_editable,
            can_view_stats=can_view_persona_stats(
                user, persona, db_session, user_group_ids=user_group_ids
            ),
            can_delete=can_delete_persona(
                user, persona, db_session, user_group_ids=user_group_ids
            ),
            # delete/publish also gate on ADD_AGENTS (GATE 1); edit/share don't
            holds_add_agents=has_permission(user, Permission.ADD_AGENTS)
            is not PermissionAuthority.NONE,
            is_manage_agents_admin=has_global_permission(
                user, Permission.MANAGE_AGENTS
            ),
            is_full_admin=has_global_permission(
                user, Permission.FULL_ADMIN_PANEL_ACCESS
            ),
        )

    snapshot.admin_count = get_active_admin_count(db_session)
    snapshot.ownership_vacant = persona_ownership_is_vacant(persona)
    return snapshot


@basic_router.get("/{persona_id}/avatar")
def get_persona_avatar(
    persona_id: int,
    request: Request,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> Response:
    # Mirror `fetch_chat_file`: return 404 (not 403) for any failure so
    # callers cannot probe persona existence or avatar ownership.
    # A short session: the file store read and the response stream hold no
    # database connection.
    with get_session_with_current_tenant() as db_session:
        try:
            persona = get_persona_by_id(
                persona_id=persona_id,
                user=user,
                db_session=db_session,
                is_for_edit=False,
            )
        except ValueError:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Avatar not found")

        file_id = persona.uploaded_image_id
        if not file_id:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Avatar not found")

        # Defense-in-depth: reject file_ids that weren't produced by the
        # avatar upload endpoint, so a crafted PATCH cannot rebind a persona
        # to another user's USER_FILE / CHAT_IMAGE_GEN asset.
        file_record = get_filerecord_by_file_id_optional(file_id, db_session)
    if not file_record:
        logger.warning(
            "Persona %s references avatar file %s with no matching FileRecord; rejecting.",
            persona_id,
            file_id,
        )
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Avatar not found")
    if file_record.file_origin != FileOrigin.CHAT_UPLOAD:
        logger.warning(
            "Persona %s avatar references file %s with unexpected origin %s; rejecting.",
            persona_id,
            file_id,
            file_record.file_origin,
        )
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Avatar not found")

    etag: str = f'"{file_id}-{RESPONSE_POLICY_VERSION}"'
    cache_headers = {
        "Cache-Control": "private, max-age=31536000, immutable",
        "ETag": etag,
        "Vary": "Cookie",
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=cache_headers)

    # Older uploads kept the client-declared type, so anything that is not an
    # allowlisted image is served as an inert attachment.
    media_type, security_headers = resolve_inline_disposition(
        file_record.file_type, inline_types=INLINE_SAFE_IMAGE_MIME_TYPES
    )
    file_store = get_default_file_store()
    file_io = file_store.read_file(file_id, mode="b")
    return StreamingResponse(
        file_io,
        media_type=media_type,
        headers={**cache_headers, **security_headers},
    )
