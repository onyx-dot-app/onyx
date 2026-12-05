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

from onyx.db.enums import IntegrationAuthMode
from onyx.db.integration import (
    list_api_apps_by_integration,
    list_external_apps_by_integration,
    list_mcp_servers_by_integration,
)
from onyx.db.integration_connection import list_connections
from onyx.db.integration_policy import list_policy_rows, list_session_granted_actions
from onyx.db.models import (
    Integration,
    IntegrationAction,
    IntegrationConnection,
    ToolHook,
    User,
)
from onyx.db.tool_hooks import list_persona_tool_hooks
from onyx.integrations.actions import integration_actions_by_id
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.connections import ConnectionProblem
from onyx.integrations.kinds.api import ApiKindHandler
from onyx.integrations.kinds.mcp_server import McpServerKindHandler
from onyx.integrations.kinds.models import ChatToolContext
from onyx.integrations.models import (
    ActionSettings,
    ApiConfig,
    EffectivePolicy,
    IntegrationConfig,
    PolicyRows,
)
from onyx.integrations.plugin_hooks import (
    TargetedPluginHook,
    integration_plugin_hooks,
    user_plugin_hooks,
)
from onyx.integrations.policy import (
    apply_tool_options,
    chat_integrations,
    resolve_action_policies,
)
from onyx.integrations.registry import get_kind_handler
from onyx.tools.argument_overrides import render_override_templates
from onyx.tools.interface import Tool
from onyx.tools.models import (
    IntegrationChatRequest,
    ResolvedArgumentOverrides,
    ToolApprovalScope,
)
from onyx.tools.tool_hooks.models import (
    AGENT_HOOK_SOURCE,
    ResolvedToolHook,
    ToolHookDefinition,
    ToolHookSource,
    ToolHookSourceKind,
)
from onyx.tools.tool_implementations.api_app.connect_tool import AppConnectTool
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
    connections: Mapping[tuple[int, UUID | None], IntegrationConnection] | None = None,
    policy_rows: PolicyRows | None = None,
    granted_actions: set[str] | None = None,
    config: IntegrationConfig | None = None,
    hooks: Mapping[str, ToolHook] | None = None,
    plugin_hooks: Mapping[str, Sequence[TargetedPluginHook]] | None = None,
) -> list[Tool]:
    """``link_settings``: the settings of the agent for the integration,
    narrowed by the tool options. ``hooks``: the agent's tool hooks for the
    integration, by action key. ``plugin_hooks``: the hooks of the user's
    plugins for the integration, by action key, in the order they run."""
    acting_user = None if user.is_anonymous else user
    policies = resolve_action_policies(
        db_session,
        integration=integration,
        actions=actions,
        action_keys=[action.key for action in actions],
        user_id=acting_user.id if acting_user else None,
        link_settings=link_settings,
        approval_mode=request.approval_mode,
        chat_session_id=request.chat_session_id,
        policy_rows=policy_rows,
        granted_actions=granted_actions,
    )
    offered = [
        action
        for action in actions
        if policies[action.key] is not EffectivePolicy.BLOCKED
    ]
    credentials = resolve_call_credentials(
        integration, acting_user, db_session, connections=connections
    )
    if isinstance(credentials, ConnectionProblem):
        logger.debug(
            "Integration %s has no credential: %s",
            integration.id,
            credentials.code.value,
        )
        if (
            acting_user is None
            or not isinstance(config, ApiConfig)
            or not config.shape.has_chat_tools
            or not offered
        ):
            return []
        # A preset, OpenAPI or GraphQL app: one tool that asks the user to connect.
        return [
            AppConnectTool(
                integration_id=integration.id,
                integration_name=integration.name,
                problem=credentials,
                shared=integration.auth_mode is IntegrationAuthMode.SHARED,
            )
        ]

    def approval_for(action_key: str) -> ToolApprovalScope | None:
        # Ask is left only in an interactive run.
        if policies.get(action_key) is EffectivePolicy.ASK:
            return ToolApprovalScope(
                integration_id=integration.id, action_id=action_key
            )
        return None

    ctx = ChatToolContext(
        user_id=acting_user.id if acting_user else None,
        user_email=acting_user.email if acting_user else None,
        chat_session_id=request.chat_session_id,
        message_id=request.message_id,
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
        templates = (
            link_settings.argument_overrides.get(action.action) if action else None
        )
        if templates:
            values, missing = render_override_templates(
                templates, request.argument_headers
            )
            tool.argument_overrides = ResolvedArgumentOverrides(
                values=values, missing_headers=missing
            )
        if action is None:
            continue

        def resolved(
            source: ToolHookSource,
            definition: ToolHookDefinition | ToolHook,
            action_key: str = action.action,
        ) -> ResolvedToolHook:
            return ResolvedToolHook(
                source=source,
                integration=integration.name,
                action=action_key,
                script=definition.script,
                sets_arguments=frozenset(definition.sets_arguments),
                headers={
                    name: request.argument_headers[name]
                    for name in definition.reads_headers
                    if name in request.argument_headers
                },
            )

        # Plugin hooks run before the agent's hook.
        chain = [
            resolved(
                ToolHookSource(
                    kind=ToolHookSourceKind.PLUGIN, plugin_name=targeted.plugin_name
                ),
                targeted.hook,
            )
            for targeted in (plugin_hooks or {}).get(action.action, ())
        ]
        hook = hooks.get(action.action) if hooks else None
        if hook is not None:
            chain.append(resolved(AGENT_HOOK_SOURCE, hook))
        if chain:
            tool.argument_hooks = tuple(chain)
    return tools


def build_integration_chat_tools(
    db_session: Session, user: User, request: IntegrationChatRequest
) -> list[Tool]:
    """The tools of each enabled integration that the turn can use. An
    integration whose credential does not resolve gives no tool, except that
    a preset, OpenAPI or GraphQL app gives one tool that asks the user to
    connect. An API integration with neither an ``api_app`` nor a preset
    gives none. A Blocked action gives no tool; an Ask action carries its
    approval scope."""
    # The tool options pick the integrations and actions. The settings of
    # the agent link still apply, so a request cannot drop a Blocked one.
    held = apply_tool_options(
        chat_integrations(
            db_session,
            user.id,
            request.persona_id,
            {
                link.integration_id: link.action_settings
                for link in request.integration_links
            },
            request.chat_session_id,
            for_everyone_only=user.is_anonymous,
        ),
        request.allowed_integrations,
        keep_required=not user.is_anonymous,
    )
    selected = {
        integration_id: agent_integration
        for integration_id, agent_integration in held.items()
        if agent_integration.integration.enabled
        and not (
            user.is_anonymous
            and agent_integration.integration.auth_mode
            is IntegrationAuthMode.INDIVIDUAL
        )
    }
    user_id = None if user.is_anonymous else user.id
    actions = integration_actions_by_id(list(selected), db_session)
    connections = list_connections(db_session, list(selected), user_id)
    policies = list_policy_rows(db_session, list(selected), user_id)
    grants = list_session_granted_actions(
        db_session, request.chat_session_id, list(selected)
    )
    api_apps = list_api_apps_by_integration(list(selected), db_session)
    apps = list_external_apps_by_integration(list(selected), db_session)
    servers = list_mcp_servers_by_integration(list(selected), db_session)
    # The task run of an agent uses the agent's hooks.
    hooks: dict[int, dict[str, ToolHook]] = {}
    for hook in list_persona_tool_hooks(db_session, request.persona_id):
        hooks.setdefault(hook.integration_id, {})[hook.action_key] = hook
    # A plugin hook runs on each integration of the turn that reaches the
    # server it names, for the default agent and for each other agent.
    plugin_hooks = integration_plugin_hooks(
        user_plugin_hooks(user_id, db_session), list(servers), db_session
    )
    tools: list[Tool] = []
    for integration_id, agent_integration in selected.items():
        integration = agent_integration.integration
        try:
            config: IntegrationConfig | None = None
            if integration_id in api_apps:
                config = ApiKindHandler.config_from_api_app(api_apps[integration_id])
            elif integration_id in apps:
                config = ApiKindHandler.config_from_external_app(apps[integration_id])
            elif integration_id in servers:
                config = McpServerKindHandler.config_from_server(
                    servers[integration_id]
                )
            tools += _integration_tools(
                db_session,
                integration,
                agent_integration.settings,
                user,
                request,
                actions=actions[integration_id],
                connections=connections,
                policy_rows=(
                    PolicyRows(admin=policies[integration_id].admin, user={})
                    if agent_integration.task_link
                    else policies[integration_id]
                ),
                granted_actions=grants[integration_id],
                config=config,
                hooks=hooks.get(integration_id),
                plugin_hooks=plugin_hooks.get(integration_id),
            )
        except Exception:
            # One broken integration does not stop the turn.
            logger.exception(
                "Could not build the chat tools of integration %s", integration_id
            )
    return tools
