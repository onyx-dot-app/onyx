"""The API of tool hooks: the scripts that an agent runs before the calls of
an action. Only admins change and test them. A user who can edit the agent
can read them. The agent editor's save does not carry them."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, JsonValue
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
from onyx.tools.tool_hooks.models import (
    AGENT_HOOK_SOURCE,
    ResolvedToolHook,
    ToolHookDefinition,
)
from onyx.tools.tool_hooks.step import ToolHookTrial, try_tool_hook

admin_router = APIRouter(prefix="/admin/persona")
admin_test_router = APIRouter(prefix="/admin/tool-hooks")
basic_router = APIRouter(prefix="/persona")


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


@basic_router.get("/{persona_id}/tool-hooks")
def list_tool_hooks_of_editable_agent(
    persona_id: int,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[ToolHookSnapshot]:
    """For the read-only view of a user who can edit the agent."""
    try:
        get_persona_by_id(persona_id, user, db_session, is_for_edit=True)
    except ValueError:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Agent not found")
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


class ToolHookTestTool(BaseModel):
    integration: str = ""
    action: str = ""


class ToolHookTestRequest(BaseModel):
    definition: ToolHookDefinition
    # The sample input, as `hook_input()` gives it to the script.
    tool: ToolHookTestTool = ToolHookTestTool()
    arguments: dict[str, JsonValue] = {}
    headers: dict[str, str] = {}


@admin_test_router.post("/test")
def test_tool_hook(
    request: ToolHookTestRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> ToolHookTrial:
    """Run a script on a sample input with the limits of a real call. It
    stores nothing and calls no tool."""
    definition = request.definition
    return try_tool_hook(
        ResolvedToolHook(
            source=AGENT_HOOK_SOURCE,
            integration=request.tool.integration,
            action=request.tool.action,
            script=definition.script,
            sets_arguments=frozenset(definition.sets_arguments),
            # As in a chat: only the headers that the hook reads, by
            # lowercase name.
            headers={
                name.lower(): value
                for name, value in request.headers.items()
                if name.lower() in definition.reads_headers
            },
        ),
        request.arguments,
    )
