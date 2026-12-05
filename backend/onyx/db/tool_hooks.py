"""Tool hooks: the scripts that an agent runs before the calls of an action."""

from collections.abc import Collection
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.db.models import (
    ChatSession,
    Integration,
    Persona,
    Persona__Integration,
    ToolHook,
)
from onyx.tools.tool_hooks.models import ToolHookDefinition


def list_persona_tool_hooks(db_session: Session, persona_id: int) -> list[ToolHook]:
    return list(
        db_session.scalars(
            select(ToolHook)
            .where(ToolHook.persona_id == persona_id)
            .order_by(ToolHook.integration_id, ToolHook.action_key)
        ).all()
    )


def chat_hooked_actions(
    db_session: Session, chat_session_id: UUID, integration_id: int
) -> set[str]:
    """The action keys of the integration that the agent of the chat has a
    hook for."""
    return set(
        db_session.scalars(
            select(ToolHook.action_key)
            .join(ChatSession, ChatSession.persona_id == ToolHook.persona_id)
            .where(
                ChatSession.id == chat_session_id,
                ToolHook.integration_id == integration_id,
            )
        ).all()
    )


def list_mcp_integration_ids(db_session: Session) -> list[int]:
    return list(
        db_session.scalars(
            select(Integration.id).where(Integration.mcp_server_id.is_not(None))
        ).all()
    )


def list_agent_hooks_of_integrations(
    db_session: Session, integration_ids: Collection[int]
) -> list[tuple[str, ToolHook]]:
    """Each tool hook of a live agent for the integrations, with the name of
    the agent."""
    if not integration_ids:
        return []
    return [
        (name, hook)
        for name, hook in db_session.execute(
            select(Persona.name, ToolHook)
            .join(Persona, Persona.id == ToolHook.persona_id)
            .where(
                ToolHook.integration_id.in_(integration_ids),
                Persona.deleted.is_(False),
            )
            .order_by(Persona.name, ToolHook.id)
        ).tuples()
    ]


def list_agent_link_settings_of_integrations(
    db_session: Session, integration_ids: Collection[int]
) -> list[tuple[str, int, dict[str, Any] | None]]:
    """The agent name, the integration id and the stored action settings of
    each link of a live agent to the integrations."""
    if not integration_ids:
        return []
    return [
        (name, integration_id, settings)
        for name, integration_id, settings in db_session.execute(
            select(
                Persona.name,
                Persona__Integration.integration_id,
                Persona__Integration.action_settings,
            )
            .join(Persona, Persona.id == Persona__Integration.persona_id)
            .where(
                Persona__Integration.integration_id.in_(integration_ids),
                Persona.deleted.is_(False),
            )
            .order_by(Persona.name, Persona.id)
        ).tuples()
    ]


def persona_has_integration_link(
    db_session: Session, persona_id: int, integration_id: int
) -> bool:
    return (
        db_session.scalar(
            select(Persona__Integration.integration_id).where(
                Persona__Integration.persona_id == persona_id,
                Persona__Integration.integration_id == integration_id,
            )
        )
        is not None
    )


def upsert_tool_hook__no_commit(
    db_session: Session,
    *,
    persona_id: int,
    integration_id: int,
    action_key: str,
    definition: ToolHookDefinition,
    user_id: UUID | None,
) -> ToolHook:
    """Store the hook of the action. The agent must have a link to the
    integration."""
    values = {
        "script": definition.script,
        "sets_arguments": definition.sets_arguments,
        "reads_headers": definition.reads_headers,
        "updated_by": user_id,
    }
    # One statement, so two saves of a new hook at the same time both succeed.
    hook_id = db_session.scalar(
        pg_insert(ToolHook)
        .values(
            persona_id=persona_id,
            integration_id=integration_id,
            action_key=action_key,
            **values,
        )
        .on_conflict_do_update(
            constraint="uq_tool_hook_persona_integration_action",
            set_={**values, "updated_at": func.now()},
        )
        .returning(ToolHook.id)
    )
    hook = db_session.get(ToolHook, hook_id, populate_existing=True)
    if hook is None:
        raise RuntimeError("Bug: the saved tool hook has no row")
    return hook


def delete_tool_hook__no_commit(
    db_session: Session, *, persona_id: int, integration_id: int, action_key: str
) -> bool:
    """Whether a hook was deleted."""
    deleted = db_session.scalars(
        delete(ToolHook)
        .where(
            ToolHook.persona_id == persona_id,
            ToolHook.integration_id == integration_id,
            ToolHook.action_key == action_key,
        )
        .returning(ToolHook.id)
    ).all()
    return bool(deleted)
