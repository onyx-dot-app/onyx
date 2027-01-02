from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.db.api_key import (
    ApiKeyDescriptor,
    fetch_api_key,
    fetch_api_keys,
    insert_api_key,
    regenerate_api_key,
    remove_api_key,
    update_api_key,
)
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.api_key.models import APIKeyArgs
from onyx.server.playground import PlaygroundRestrictedFeature, restrict_in_playground
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)

router = APIRouter(
    prefix="/admin/api-key",
    dependencies=[
        Depends(
            restrict_in_playground(PlaygroundRestrictedFeature.SERVICE_ACCOUNT_KEYS)
        )
    ],
)


@router.get("")
def list_api_keys(
    _: User = Depends(require_permission(Permission.MANAGE_SERVICE_ACCOUNT_API_KEYS)),
    db_session: Session = Depends(get_session),
) -> list[ApiKeyDescriptor]:
    return fetch_api_keys(db_session)


@router.get("/{api_key_id}")
def get_api_key(
    api_key_id: int,
    _: User = Depends(require_permission(Permission.MANAGE_SERVICE_ACCOUNT_API_KEYS)),
    db_session: Session = Depends(get_session),
) -> ApiKeyDescriptor:
    api_key = fetch_api_key(db_session, api_key_id)
    if api_key is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"API key with id {api_key_id} does not exist"
        )
    return api_key


@router.post("")
def create_api_key(
    api_key_args: APIKeyArgs,
    user: User = Depends(
        require_permission(Permission.MANAGE_SERVICE_ACCOUNT_API_KEYS)
    ),
    db_session: Session = Depends(get_session),
) -> ApiKeyDescriptor:
    # Admin-equivalent by design: group_ids is deliberately uncapped, so a holder may
    # assign a key to any group, Admin included. Granting this permission grants admin.
    api_key = insert_api_key(db_session, api_key_args, user.id)
    emit_audit_event(
        AuditAction.API_KEY_CREATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="api_key",
        resource_id=api_key.api_key_id,
        extra={
            "name": api_key_args.name,
            "group_ids": list(api_key_args.group_ids),
            "restrict_personas": api_key_args.restrict_personas,
            "allowed_persona_ids": api_key_args.allowed_persona_ids,
            "can_read_chat_history": api_key_args.can_read_chat_history,
        },
    )
    return api_key


@router.post("/{api_key_id}/regenerate")
def regenerate_existing_api_key(
    api_key_id: int,
    user: User = Depends(
        require_permission(Permission.MANAGE_SERVICE_ACCOUNT_API_KEYS)
    ),
    db_session: Session = Depends(get_session),
) -> ApiKeyDescriptor:
    api_key = regenerate_api_key(db_session, api_key_id)
    emit_audit_event(
        AuditAction.API_KEY_REGENERATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="api_key",
        resource_id=api_key_id,
    )
    return api_key


@router.patch("/{api_key_id}")
def update_existing_api_key(
    api_key_id: int,
    api_key_args: APIKeyArgs,
    user: User = Depends(
        require_permission(Permission.MANAGE_SERVICE_ACCOUNT_API_KEYS)
    ),
    db_session: Session = Depends(get_session),
) -> ApiKeyDescriptor:
    api_key = update_api_key(db_session, api_key_id, api_key_args)
    emit_audit_event(
        AuditAction.API_KEY_UPDATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="api_key",
        resource_id=api_key_id,
        extra={
            "name": api_key_args.name,
            "group_ids": list(api_key_args.group_ids),
            "restrict_personas": api_key_args.restrict_personas,
            "allowed_persona_ids": api_key_args.allowed_persona_ids,
            "can_read_chat_history": api_key_args.can_read_chat_history,
        },
    )
    return api_key


@router.delete("/{api_key_id}")
def delete_api_key(
    api_key_id: int,
    user: User = Depends(
        require_permission(Permission.MANAGE_SERVICE_ACCOUNT_API_KEYS)
    ),
    db_session: Session = Depends(get_session),
) -> None:
    remove_api_key(db_session, api_key_id)
    emit_audit_event(
        AuditAction.API_KEY_DELETE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="api_key",
        resource_id=api_key_id,
    )
