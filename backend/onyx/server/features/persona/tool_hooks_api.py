"""The API of tool hooks: the scripts that an agent runs before the calls of
an action. Only admins change and test them. A user who can edit the agent
can read them. The agent editor's save does not carry them."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, JsonValue
from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission, require_permission
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.integration_policy import list_persona_integration_links
from onyx.db.models import ToolHook, User
from onyx.db.persona import get_persona_by_id
from onyx.db.plugin_access import plugin_ids_visible_to
from onyx.db.tool_hooks import (
    delete_tool_hook__no_commit,
    list_persona_tool_hooks,
    persona_has_integration_link,
    upsert_tool_hook__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.actions import integration_actions_by_id
from onyx.integrations.plugin_hook_conflicts import check_agent_hook_save
from onyx.integrations.plugin_hooks import (
    integration_plugin_hooks,
    plugin_hooks_enabled,
    published_plugin_hooks,
)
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


class PluginToolHookSnapshot(ToolHookDefinition):
    """A hook of a published plugin for an action of the agent."""

    plugin_id: UUID
    plugin_name: str
    integration_id: int
    action_key: str


@basic_router.get("/{persona_id}/plugin-tool-hooks")
def list_plugin_tool_hooks_of_editable_agent(
    persona_id: int,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[PluginToolHookSnapshot]:
    """The hooks of published plugins for the actions of the agent's
    integrations, in the order they run. A hook runs only for a user who has
    its plugin on, and before the agent's own hook. A user who does not
    manage plugins gets only the hooks of the plugins that the user can
    see: the right to edit an agent does not show the script of a plugin."""
    try:
        get_persona_by_id(persona_id, user, db_session, is_for_edit=True)
    except ValueError:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Agent not found")
    if not plugin_hooks_enabled():
        return []
    by_action = integration_plugin_hooks(
        published_plugin_hooks(db_session),
        [
            link.integration_id
            for link in list_persona_integration_links(db_session, persona_id)
        ],
        db_session,
    )
    visible = (
        None
        if has_global_permission(user, Permission.MANAGE_PLUGINS)
        else plugin_ids_visible_to(user.id, db_session)
    )
    return [
        PluginToolHookSnapshot(
            plugin_id=targeted.plugin_id,
            plugin_name=targeted.plugin_name,
            integration_id=integration_id,
            action_key=action_key,
            script=targeted.hook.script,
            sets_arguments=targeted.hook.sets_arguments,
            reads_headers=targeted.hook.reads_headers,
        )
        for integration_id, actions in sorted(by_action.items())
        for action_key, hooks in sorted(actions.items())
        for targeted in hooks
        if visible is None or targeted.plugin_id in visible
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
    check_agent_hook_save(
        db_session,
        persona_id=persona_id,
        integration_id=integration_id,
        action_key=action_key,
        sets_arguments=definition.sets_arguments,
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
