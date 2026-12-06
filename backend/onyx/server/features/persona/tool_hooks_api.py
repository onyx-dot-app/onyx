"""The admin API of tool hooks: the scripts that an agent runs before the
calls of an action. Only admins read and change them; the agent editor's save
does not carry them."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import ToolHook, User
from onyx.db.persona import get_persona_by_id
from onyx.db.tool_hooks import (
    delete_tool_hook__no_commit,
    list_persona_tool_hooks,
    persona_has_integration_link,
    upsert_tool_hook__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.actions import integration_actions_by_id
from onyx.tools.tool_hooks.models import ToolHookDefinition

admin_router = APIRouter(prefix="/admin/persona")


class ToolHookSnapshot(ToolHookDefinition):
    integration_id: int
    action_key: str
    updated_at: datetime
    updated_by: UUID | None

    @classmethod
    def from_model(cls, hook: ToolHook) -> "ToolHookSnapshot":
        return cls(
            integration_id=hook.integration_id,
            action_key=hook.action_key,
            script=hook.script,
            sets_arguments=hook.sets_arguments,
            reads_headers=hook.reads_headers,
            updated_at=hook.updated_at,
            updated_by=hook.updated_by,
        )


def _require_persona(persona_id: int, db_session: Session) -> None:
    try:
        # No user: an admin reaches each agent.
        get_persona_by_id(persona_id, None, db_session)
    except ValueError:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Agent not found")


@admin_router.get("/{persona_id}/tool-hooks")
def list_tool_hooks(
    persona_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[ToolHookSnapshot]:
    _require_persona(persona_id, db_session)
    return [
        ToolHookSnapshot.from_model(hook)
        for hook in list_persona_tool_hooks(db_session, persona_id)
    ]


@admin_router.put("/{persona_id}/tool-hooks/{integration_id}/{action_key:path}")
def put_tool_hook(
    persona_id: int,
    integration_id: int,
    action_key: str,
    definition: ToolHookDefinition,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> ToolHookSnapshot:
    _require_persona(persona_id, db_session)
    if not persona_has_integration_link(db_session, persona_id, integration_id):
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, "The agent does not have this integration"
        )
    actions = integration_actions_by_id([integration_id], db_session)[integration_id]
    if action_key not in {action.key for action in actions}:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, "The integration does not have this action"
        )
    hook = upsert_tool_hook__no_commit(
        db_session,
        persona_id=persona_id,
        integration_id=integration_id,
        action_key=action_key,
        definition=definition,
        user_id=user.id,
    )
    db_session.commit()
    db_session.refresh(hook)
    return ToolHookSnapshot.from_model(hook)


@admin_router.delete("/{persona_id}/tool-hooks/{integration_id}/{action_key:path}")
def delete_tool_hook(
    persona_id: int,
    integration_id: int,
    action_key: str,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    _require_persona(persona_id, db_session)
    if not delete_tool_hook__no_commit(
        db_session,
        persona_id=persona_id,
        integration_id=integration_id,
        action_key=action_key,
    ):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Tool hook not found")
    db_session.commit()
