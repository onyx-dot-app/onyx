from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.db.enums import (
    ApprovalDecidedVia,
    LinkValue,
)
from onyx.db.integration import check_integration_action_ids
from onyx.db.models import (
    ApprovalRequest,
    ChatSession,
    Integration,
    IntegrationAction,
    IntegrationActionPolicy,
    MCPServer,
    Persona__Integration,
    Persona__IntegrationAction,
    ScheduledTask,
    ScheduledTask__Integration,
    ScheduledTask__IntegrationAction,
    ScheduledTask__RemovedIntegration,
    ScheduledTaskRun,
    Tool,
)
from onyx.integrations.models import (
    ActionSettings,
    PersonaIntegrationLink,
    PersonaIntegrationSnapshot,
    PolicyRows,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()


def get_policy_rows(
    db_session: Session, integration_id: int, user_id: UUID | None
) -> PolicyRows:
    """The admin rows, and the rows of ``user_id`` when given."""
    return list_policy_rows(db_session, [integration_id], user_id)[integration_id]


def list_policy_rows(
    db_session: Session, integration_ids: Collection[int], user_id: UUID | None
) -> dict[int, PolicyRows]:
    rows = {key: PolicyRows(admin={}, user={}) for key in integration_ids}
    if not integration_ids:
        return rows
    owner = IntegrationActionPolicy.user_id.is_(None)
    if user_id is not None:
        owner = owner | (IntegrationActionPolicy.user_id == user_id)
    for integration_id, row_user_id, action_id, policy in db_session.execute(
        select(
            IntegrationActionPolicy.integration_id,
            IntegrationActionPolicy.user_id,
            IntegrationActionPolicy.action_id,
            IntegrationActionPolicy.policy,
        ).where(
            IntegrationActionPolicy.integration_id.in_(integration_ids),
            owner,
        )
    ).tuples():
        row = rows[integration_id]
        (row.admin if row_user_id is None else row.user)[action_id] = policy
    return rows


def list_session_granted_actions(
    db_session: Session,
    chat_session_id: UUID | None,
    integration_ids: Collection[int],
) -> dict[int, set[int]]:
    """The ids of the actions of each integration that "Approve for this
    chat" approved in the chat."""
    granted: dict[int, set[int]] = {key: set() for key in integration_ids}
    if chat_session_id is None or not integration_ids:
        return granted
    for integration_id, action_id in db_session.execute(
        select(
            ApprovalRequest.integration_id, ApprovalRequest.integration_action_id
        ).where(
            ApprovalRequest.chat_session_id == chat_session_id,
            ApprovalRequest.integration_id.in_(integration_ids),
            ApprovalRequest.integration_action_id.is_not(None),
            ApprovalRequest.decided_via == ApprovalDecidedVia.SESSION_GRANT,
        )
    ).tuples():
        if integration_id is not None and action_id is not None:
            granted[integration_id].add(action_id)
    return granted


def get_session_granted_actions(
    db_session: Session, chat_session_id: UUID, integration_id: int
) -> set[int]:
    """The ids of the actions of the integration that "Approve for this
    chat" approved in the chat."""
    return list_session_granted_actions(db_session, chat_session_id, [integration_id])[
        integration_id
    ]


def get_session_granted_builtin_actions(
    db_session: Session, chat_session_id: UUID
) -> set[str]:
    """The built-in actions that "Approve for this chat" approved in the
    chat."""
    return {
        action
        for action in db_session.scalars(
            select(ApprovalRequest.builtin_action).where(
                ApprovalRequest.chat_session_id == chat_session_id,
                ApprovalRequest.builtin_action.is_not(None),
                ApprovalRequest.decided_via == ApprovalDecidedVia.SESSION_GRANT,
            )
        )
        if action is not None
    }


def _link_settings(
    links: Iterable[tuple[int, LinkValue]],
    rows: Iterable[tuple[int, int, LinkValue | None, dict[str, str]]],
) -> dict[int, ActionSettings]:
    """The settings of each link, by integration id, from its default and
    its action rows (integration id, action id, setting, argument
    overrides). Settings that do not validate block each action of the link,
    so a bad row never opens an action."""
    actions: dict[int, dict[int, LinkValue]] = {}
    overrides: dict[int, dict[int, dict[str, str]]] = {}
    for integration_id, action_id, policy, arguments in rows:
        if policy is not None:
            actions.setdefault(integration_id, {})[action_id] = policy
        if arguments:
            overrides.setdefault(integration_id, {})[action_id] = arguments
    settings: dict[int, ActionSettings] = {}
    for integration_id, default in links:
        try:
            settings[integration_id] = ActionSettings(
                default=default,
                actions=actions.get(integration_id, {}),
                argument_overrides=overrides.get(integration_id, {}),
            )
        except ValidationError:
            logger.warning(
                "Invalid action settings of integration %s; blocking the link",
                integration_id,
            )
            settings[integration_id] = ActionSettings(default=LinkValue.BLOCKED)
    return settings


def list_persona_link_settings(
    db_session: Session, persona_id: int
) -> dict[int, ActionSettings]:
    """The settings of each integration link of the agent, in integration
    order."""
    return _link_settings(
        db_session.execute(
            select(
                Persona__Integration.integration_id, Persona__Integration.default_policy
            )
            .where(Persona__Integration.persona_id == persona_id)
            .order_by(Persona__Integration.integration_id)
        ).tuples(),
        db_session.execute(
            select(
                Persona__IntegrationAction.integration_id,
                Persona__IntegrationAction.integration_action_id,
                Persona__IntegrationAction.policy,
                Persona__IntegrationAction.argument_overrides,
            ).where(Persona__IntegrationAction.persona_id == persona_id)
        ).tuples(),
    )


def list_task_link_settings(
    db_session: Session, task_id: UUID
) -> dict[int, ActionSettings]:
    """The settings of each integration link of the task, in integration
    order."""
    return _link_settings(
        db_session.execute(
            select(
                ScheduledTask__Integration.integration_id,
                ScheduledTask__Integration.default_policy,
            )
            .where(ScheduledTask__Integration.scheduled_task_id == task_id)
            .order_by(ScheduledTask__Integration.integration_id)
        ).tuples(),
        db_session.execute(
            select(
                ScheduledTask__IntegrationAction.integration_id,
                ScheduledTask__IntegrationAction.integration_action_id,
                ScheduledTask__IntegrationAction.policy,
                ScheduledTask__IntegrationAction.argument_overrides,
            ).where(ScheduledTask__IntegrationAction.scheduled_task_id == task_id)
        ).tuples(),
    )


def list_task_integration_ids(
    db_session: Session, task_ids: Collection[UUID]
) -> list[tuple[UUID, int]]:
    return list(
        db_session.execute(
            select(
                ScheduledTask__Integration.scheduled_task_id,
                ScheduledTask__Integration.integration_id,
            )
            .where(ScheduledTask__Integration.scheduled_task_id.in_(task_ids))
            .order_by(ScheduledTask__Integration.integration_id)
        ).tuples()
    )


def list_removed_integrations(
    db_session: Session, task_ids: Collection[UUID]
) -> Sequence[ScheduledTask__RemovedIntegration]:
    return db_session.scalars(
        select(ScheduledTask__RemovedIntegration)
        .where(ScheduledTask__RemovedIntegration.scheduled_task_id.in_(task_ids))
        .order_by(ScheduledTask__RemovedIntegration.id)
    ).all()


def delete_removed_integration__no_commit(
    db_session: Session, task_id: UUID, removed_id: int
) -> None:
    db_session.execute(
        delete(ScheduledTask__RemovedIntegration).where(
            ScheduledTask__RemovedIntegration.id == removed_id,
            ScheduledTask__RemovedIntegration.scheduled_task_id == task_id,
        )
    )


def list_chat_task_link_settings(
    db_session: Session, chat_session_id: UUID
) -> dict[int, ActionSettings] | None:
    """The settings of the integration links of the task whose run made the
    chat, by integration id. None: no run made the chat, and the chat uses
    its agent. A run chat keeps the task's scope after the run ends, so a
    command that outlives the run never gains the agent's integrations.
    Empty once the task is deleted."""
    task = db_session.execute(
        select(ScheduledTask.id, ScheduledTask.deleted)
        .join(ScheduledTaskRun, ScheduledTaskRun.task_id == ScheduledTask.id)
        .where(ScheduledTaskRun.chat_session_id == chat_session_id)
    ).first()
    if task is None:
        return None
    if task.deleted:
        return {}
    return list_task_link_settings(db_session, task.id)


def get_chat_agent_id(db_session: Session, chat_session_id: UUID) -> int | None:
    """The chat's own agent; None for a chat without one."""
    return db_session.scalar(
        select(ChatSession.persona_id).where(ChatSession.id == chat_session_id)
    )


def _check_link_actions(
    db_session: Session, settings_by_integration: Mapping[int, ActionSettings]
) -> None:
    """Each action that a link's settings name is an action of the link's
    integration."""
    for integration_id, settings in settings_by_integration.items():
        check_integration_action_ids(
            integration_id,
            settings.actions.keys() | settings.argument_overrides.keys(),
            db_session,
        )


def _setting_rows(
    integration_id: int, settings: ActionSettings
) -> list[dict[str, Any]]:
    """The action rows of a link's settings, with no owner column: one for
    each action with a setting, also Inherit, or with argument overrides."""
    return [
        {
            "integration_id": integration_id,
            "integration_action_id": action_id,
            "policy": settings.actions.get(action_id),
            "argument_overrides": settings.argument_overrides.get(action_id, {}),
        }
        for action_id in sorted(
            settings.actions.keys() | settings.argument_overrides.keys()
        )
    ]


def replace_task_integration_links__no_commit(
    db_session: Session, task_id: UUID, links: Mapping[int, ActionSettings]
) -> None:
    """Replace the integrations of a task, each with its settings."""
    _check_link_actions(db_session, links)
    db_session.execute(
        delete(ScheduledTask__Integration).where(
            ScheduledTask__Integration.scheduled_task_id == task_id
        )
    )
    db_session.add_all(
        ScheduledTask__Integration(
            scheduled_task_id=task_id,
            integration_id=integration_id,
            default_policy=settings.default,
        )
        for integration_id, settings in links.items()
    )
    db_session.flush()
    db_session.add_all(
        ScheduledTask__IntegrationAction(scheduled_task_id=task_id, **row)
        for integration_id, settings in links.items()
        for row in _setting_rows(integration_id, settings)
    )
    db_session.flush()


def legacy_tool_integration_links(
    tools: Sequence[Tool], db_session: Session
) -> list[PersonaIntegrationLink]:
    """The integration links for old tool ids of an agent request. A custom
    tool gives its integration with no settings. MCP tools give the
    integration of their server, with each other action blocked, as the
    migration does. A tool with no integration gives nothing."""
    mcp_tool_names: dict[int, set[str]] = {}
    for tool in tools:
        if tool.mcp_server_id is not None:
            mcp_tool_names.setdefault(tool.mcp_server_id, set()).add(tool.name)
    custom_tool_ids = [tool.id for tool in tools if tool.openapi_schema is not None]
    if not custom_tool_ids and not mcp_tool_names:
        return []
    links = [
        PersonaIntegrationLink(integration_id=integration_id)
        for integration_id in db_session.scalars(
            select(Integration.id).where(Integration.tool_id.in_(custom_tool_ids))
        )
    ]
    # Tools of two servers of one integration give one link with the actions
    # of both.
    selected: dict[int, set[int]] = {
        integration_id: set()
        for integration_id in db_session.scalars(
            select(MCPServer.integration_id).where(MCPServer.id.in_(mcp_tool_names))
        )
    }
    for integration_id, action_id, server_id, key in db_session.execute(
        select(
            IntegrationAction.integration_id,
            IntegrationAction.id,
            IntegrationAction.mcp_server_id,
            IntegrationAction.key,
        ).where(IntegrationAction.mcp_server_id.in_(mcp_tool_names))
    ).tuples():
        if server_id is not None and key in mcp_tool_names[server_id]:
            selected.setdefault(integration_id, set()).add(action_id)
    links += [
        PersonaIntegrationLink(
            integration_id=integration_id,
            action_settings=ActionSettings(
                default=LinkValue.BLOCKED,
                actions=dict.fromkeys(sorted(action_ids), LinkValue.INHERIT),
            ),
        )
        for integration_id, action_ids in selected.items()
    ]
    return sorted(links, key=lambda link: link.integration_id)


def list_persona_openapi_tools(
    persona_id: int, db_session: Session
) -> list[tuple[Tool, Integration]]:
    """The OpenAPI tool row of each integration of the agent, with the
    integration. These are the old custom tool ids of the agent."""
    return [
        (tool, integration)
        for tool, integration in db_session.execute(
            select(Tool, Integration)
            .join(Integration, Integration.tool_id == Tool.id)
            .join(
                Persona__Integration,
                Persona__Integration.integration_id == Integration.id,
            )
            .where(Persona__Integration.persona_id == persona_id)
            .order_by(Tool.id)
        ).tuples()
    ]


def list_persona_mcp_tools(
    persona_id: int, db_session: Session
) -> list[tuple[int, Tool, int | None, bool]]:
    """The old MCP tool rows of each MCP integration of the agent, with the
    integration id, the action of the tool, and whether the link selects the
    tool (does not block its action). The selected rows are the old MCP tool
    ids of the agent."""
    settings = list_persona_link_settings(db_session, persona_id)
    return [
        (
            integration_id,
            tool,
            action_id,
            settings.get(integration_id, ActionSettings()).value_for(action_id)
            is not LinkValue.BLOCKED,
        )
        for integration_id, tool, action_id in db_session.execute(
            select(Persona__Integration.integration_id, Tool, IntegrationAction.id)
            .join(
                MCPServer,
                MCPServer.integration_id == Persona__Integration.integration_id,
            )
            .join(Tool, Tool.mcp_server_id == MCPServer.id)
            .outerjoin(
                IntegrationAction,
                (IntegrationAction.integration_id == MCPServer.integration_id)
                & (IntegrationAction.mcp_server_id == MCPServer.id)
                & (IntegrationAction.key == Tool.name),
            )
            .where(Persona__Integration.persona_id == persona_id)
            .order_by(Tool.id)
        ).tuples()
    ]


def write_persona_integration_links__no_commit(
    persona_id: int,
    links: Sequence[PersonaIntegrationLink],
    db_session: Session,
) -> None:
    """Make the integration links of an agent equal ``links``."""
    wanted = {link.integration_id: link.action_settings for link in links}
    _check_link_actions(db_session, wanted)
    existing = {
        row.integration_id: row
        for row in db_session.scalars(
            select(Persona__Integration).where(
                Persona__Integration.persona_id == persona_id
            )
        )
    }
    stored = list_persona_link_settings(db_session, persona_id)
    for integration_id, row in existing.items():
        if integration_id not in wanted:
            db_session.delete(row)
    db_session.flush()
    for integration_id, settings in wanted.items():
        if stored.get(integration_id) == settings:
            continue
        row = existing.get(integration_id)
        if row is None:
            db_session.add(
                Persona__Integration(
                    persona_id=persona_id,
                    integration_id=integration_id,
                    default_policy=settings.default,
                )
            )
        else:
            row.default_policy = settings.default
        db_session.execute(
            delete(Persona__IntegrationAction).where(
                Persona__IntegrationAction.persona_id == persona_id,
                Persona__IntegrationAction.integration_id == integration_id,
            )
        )
        db_session.flush()
        db_session.add_all(
            Persona__IntegrationAction(persona_id=persona_id, **row_values)
            for row_values in _setting_rows(integration_id, settings)
        )
    db_session.flush()


def list_persona_integration_snapshots(
    persona_id: int, db_session: Session
) -> list[PersonaIntegrationSnapshot]:
    settings = list_persona_link_settings(db_session, persona_id)
    return [
        PersonaIntegrationSnapshot(
            integration_id=integration_id,
            integration_name=name,
            action_settings=settings[integration_id],
        )
        for integration_id, name in db_session.execute(
            select(Persona__Integration.integration_id, Integration.name)
            .join(Integration, Integration.id == Persona__Integration.integration_id)
            .where(Persona__Integration.persona_id == persona_id)
            .order_by(Integration.name, Integration.id)
        ).tuples()
    ]
