"""The chat tools of the integrations that an agent can use.

Who can use an integration on an agent: a person who can use the agent and
has access to the integration. The user's on/off choice applies only to the
default agent, which uses each integration that the user turned on. A caller
with no user gets the integrations that each user has, and uses only an
integration with no sign-in or shared sign-in.
"""

from collections.abc import Mapping, Sequence
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.db.chat import get_saved_tool_options
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
    ModelRole,
)
from onyx.db.integration import (
    list_api_apps_by_integration,
    list_integration_actions_by_id,
    list_mcp_servers_by_integration,
)
from onyx.db.integration_connection import list_connections
from onyx.db.integration_policy import (
    list_persona_link_settings,
    list_policy_rows,
    list_session_granted_actions,
)
from onyx.db.llm import fetch_role_model
from onyx.db.models import (
    ChatSession,
    Integration,
    IntegrationAction,
    IntegrationConnection,
    User,
)
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.connections import ConnectionProblem
from onyx.integrations.integration_catalog import mcp_server_config
from onyx.integrations.keep_alive import is_idle, renew_idle_in_background
from onyx.integrations.kinds.api import ApiKindHandler
from onyx.integrations.kinds.models import ChatToolContext
from onyx.integrations.models import (
    ActionSettings,
    ChatApps,
    EffectivePolicy,
    IntegrationConfig,
    PolicyRows,
)
from onyx.integrations.policy import (
    apply_tool_options,
    card_chat_integrations,
    chat_integrations,
    resolve_action_policies,
    with_chat_auto,
)
from onyx.integrations.registry import get_kind_handler
from onyx.integrations.service import refresh_mcp_actions_in_background
from onyx.tools.argument_overrides import render_override_templates
from onyx.tools.interface import Tool
from onyx.tools.models import (
    IntegrationChatRequest,
    ResolvedArgumentOverrides,
    ToolApprovalScope,
)
from onyx.tools.tool_name import model_tool_names
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _integration_tools(
    db_session: Session,
    integration: Integration,
    link_settings: ActionSettings,
    user: User,
    request: IntegrationChatRequest,
    *,
    actions: Sequence[IntegrationAction],
    connections: Mapping[tuple[int, UUID | None], IntegrationConnection],
    policy_rows: PolicyRows | None = None,
    granted_actions: set[int] | None = None,
    chat_auto: bool = False,
    config: IntegrationConfig | None = None,
    has_auto_approval_model: bool,
) -> list[Tool]:
    """``actions``: the available actions of the integration.
    ``link_settings``: the settings of the agent for the integration,
    narrowed by the tool options. With no Auto Approve Model, Auto acts as
    Ask. An integration whose credential does not resolve gives no tool."""
    acting_user = None if user.is_anonymous else user
    policies = resolve_action_policies(
        db_session,
        integration=integration,
        actions=actions,
        action_ids=[action.id for action in actions],
        user_id=acting_user.id if acting_user else None,
        link_settings=link_settings,
        approval_mode=request.approval_mode,
        chat_session_id=request.chat_session_id,
        policy_rows=policy_rows,
        granted_actions=granted_actions,
        chat_auto=chat_auto,
    )
    if not has_auto_approval_model:
        policies = {key: _without_auto(policy) for key, policy in policies.items()}
    offered = [
        action
        for action in actions
        if policies[action.id] is not EffectivePolicy.BLOCKED
    ]
    credentials = resolve_call_credentials(
        integration,
        acting_user,
        db_session,
        # Each call renews its own token (``credentials_near_expiry``), so a
        # slow sign-in server of one app does not hold up the turn. Only a
        # client credentials app with no token yet has nothing to offer.
        refresh=(
            integration.auth_method is IntegrationAuthMethod.CLIENT_CREDENTIALS
            and (integration.id, None) not in connections
        ),
        connections=connections,
    )
    if isinstance(credentials, ConnectionProblem):
        logger.debug(
            "Integration %s has no credential: %s",
            integration.id,
            credentials.code.value,
        )
        return []

    by_id = {action.id: action for action in offered}

    def approval_for(action_id: int) -> ToolApprovalScope | None:
        # Ask and Auto are left only in an interactive run.
        action = by_id.get(action_id)
        policy = policies.get(action.id) if action is not None else None
        if action is None or policy is None or not policy.needs_approval:
            return None
        return ToolApprovalScope(
            integration_id=integration.id,
            integration_action_id=action.id,
            auto=policy is EffectivePolicy.AUTO,
            read_only=action.read_only,
        )

    ctx = ChatToolContext(
        user_id=acting_user.id if acting_user else None,
        user_email=acting_user.email if acting_user else None,
        chat_session_id=request.chat_session_id,
        message_id=request.message_id,
        session_files=request.session_files,
        credentials=credentials,
        config=config,
        additional_headers=request.additional_headers,
        mcp_headers=request.mcp_headers,
        approval_for=approval_for,
    )
    tools = get_kind_handler(integration.kind).build_chat_tools(
        integration, offered, ctx, db_session
    )
    for tool in tools:
        action = tool.integration_action
        offered_action = by_id.get(action.action_id) if action else None
        tool.read_only = offered_action is not None and offered_action.read_only is True
        templates = (
            link_settings.argument_overrides.get(action.action_id) if action else None
        )
        if templates:
            values, missing = render_override_templates(
                templates, request.argument_headers
            )
            tool.argument_overrides = ResolvedArgumentOverrides(
                values=values, missing_headers=missing
            )
    return tools


def _without_auto(policy: EffectivePolicy) -> EffectivePolicy:
    """The policy when no model can decide Auto: Auto acts as Ask."""
    return EffectivePolicy.ASK if policy is EffectivePolicy.AUTO else policy


def chat_apps(
    db_session: Session,
    user: User,
    chat_session: ChatSession,
    agent_id: int | None = None,
) -> ChatApps:
    """The integrations that the chat can use, as `build_integration_chat_tools`
    selects them: by the agent's links (a task's links in the chat of a
    scheduled run), the user's on/off choices and the chat's saved tool
    options. The default agent also loads an integration that the user did
    not turn on or off, since a sign-in from a connect card turns it on
    (`turn_on_after_connect__no_commit`). One that the user turned off it
    does not load, but a card that the agent shows on request can connect
    it. `agent_id`: an agent that Onyx called in the chat; its links pick
    the integrations, and the chat's tool options do not apply."""
    persona_id = chat_session.persona_id if agent_id is None else agent_id
    if persona_id is None:
        return ChatApps()
    links = list_persona_link_settings(db_session, persona_id)
    saved = (
        get_saved_tool_options(db_session, chat_session.id)
        if agent_id is None
        else None
    )
    allowed = saved.allowed_integrations() if saved is not None else None

    def card(turned_off: bool) -> frozenset[int]:
        return frozenset(
            apply_tool_options(
                card_chat_integrations(
                    db_session,
                    user.id,
                    persona_id,
                    chat_session.id,
                    links,
                    turned_off=turned_off,
                ),
                allowed,
                keep_required=False,
            )
        )

    return ChatApps(
        loaded=frozenset(
            apply_tool_options(
                chat_integrations(
                    db_session, user.id, persona_id, links, chat_session.id
                ),
                allowed,
                keep_required=True,
            )
        ),
        unchosen=card(turned_off=False),
        turned_off=card(turned_off=True),
    )


def build_integration_chat_tools(
    db_session: Session, user: User, request: IntegrationChatRequest
) -> list[Tool]:
    """The tools of each enabled integration that the turn can use. An
    integration whose credential does not resolve gives none. An API integration with no ``api_app`` gives
    none. A Blocked action gives no tool; an Ask or Auto action carries its
    approval scope. The agent finds the integrations that the user has not
    connected with its connector functions (connectors/connector_tools.py)."""
    # The tool options pick the integrations and actions. The settings of
    # the agent link still apply, so a request cannot drop a Blocked one.
    links = {
        link.integration_id: link.action_settings for link in request.integration_links
    }
    held = with_chat_auto(
        apply_tool_options(
            chat_integrations(
                db_session,
                user.id,
                request.persona_id,
                links,
                request.chat_session_id,
                for_everyone_only=user.is_anonymous,
            ),
            request.allowed_integrations,
            keep_required=not user.is_anonymous,
        ),
        request.chat_auto,
    )
    selected = {
        integration_id: agent_integration
        for integration_id, agent_integration in held.items()
        if not (
            user.is_anonymous
            and agent_integration.integration.auth_mode
            is IntegrationAuthMode.INDIVIDUAL
        )
    }
    user_id = None if user.is_anonymous else user.id
    actions = list_integration_actions_by_id(list(selected), db_session)
    connections = list_connections(db_session, list(selected), user_id)
    policies = list_policy_rows(db_session, list(selected), user_id)
    grants = list_session_granted_actions(
        db_session, request.chat_session_id, list(selected)
    )
    api_apps = list_api_apps_by_integration(list(selected), db_session)
    servers = list_mcp_servers_by_integration(list(selected), db_session)
    available = {
        integration_id: [action for action in stored if action.available]
        for integration_id, stored in actions.items()
    }
    has_auto_approval_model = (
        fetch_role_model(db_session, ModelRole.AUTO_APPROVAL) is not None
    )
    tools: list[Tool] = []
    idle: list[IntegrationConnection] = []
    for integration_id, agent_integration in selected.items():
        integration = agent_integration.integration
        if integration.kind is IntegrationKind.API and integration_id not in api_apps:
            continue
        try:
            config: IntegrationConfig | None = None
            if integration_id in api_apps:
                config = ApiKindHandler.config_from_api_app(api_apps[integration_id])
            elif integration_id in servers:
                config = mcp_server_config(servers[integration_id])
            integration_tools = _integration_tools(
                db_session,
                integration,
                agent_integration.settings,
                user,
                request,
                actions=available[integration_id],
                connections=connections,
                policy_rows=(
                    PolicyRows(admin=policies[integration_id].admin, user={})
                    if agent_integration.task_link
                    else policies[integration_id]
                ),
                granted_actions=grants[integration_id],
                chat_auto=agent_integration.chat_auto,
                config=config,
                has_auto_approval_model=has_auto_approval_model,
            )
            tools += integration_tools
            individual = integration.auth_mode is IntegrationAuthMode.INDIVIDUAL
            connection = connections.get(
                (integration_id, user_id if individual else None)
            )
            if connection is not None and is_idle(connection):
                idle.append(connection)
            if integration_id in servers and (
                integration_tools or not available[integration_id]
            ):
                refresh_mcp_actions_in_background(integration_id)
        except Exception:
            logger.exception(
                "Could not build the chat tools of integration %s", integration_id
            )
    renew_idle_in_background(idle)
    give_unique_model_names(tools)
    return tools


def give_unique_model_names(tools: Sequence[Tool]) -> None:
    """Rename each integration tool of a turn whose model name another tool
    of the turn has (``model_tool_names``), as two integrations with a server
    named Gmail give."""
    named = [
        (tool, source)
        for tool in tools
        if (source := tool.model_name_source) is not None
    ]
    names = model_tool_names(
        [(namespace, name) for _, (namespace, name, _) in named],
        [identity for _, (_, _, identity) in named],
    )
    for (tool, _), name in zip(named, names, strict=True):
        if name != tool.name:
            tool.rename(name)
