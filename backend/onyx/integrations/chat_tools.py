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

from onyx.db.enums import (
    IntegrationAuthMode,
    IntegrationKind,
    LinkValue,
    ModelRole,
)
from onyx.db.integration import (
    list_api_apps_by_integration,
    list_external_apps_by_integration,
    list_integration_actions_by_id,
    list_integrations_by_ids,
    list_mcp_servers_by_integration,
)
from onyx.db.integration_connection import list_connections
from onyx.db.integration_policy import (
    list_chat_task_link_settings,
    list_policy_rows,
    list_session_granted_actions,
)
from onyx.db.llm import fetch_role_model
from onyx.db.models import Integration, IntegrationAction, IntegrationConnection, User
from onyx.db.question_request import answered_connect_integration_ids
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.connections import ConnectionProblem
from onyx.integrations.integration_catalog import mcp_server_config
from onyx.integrations.kinds.api import ApiKindHandler
from onyx.integrations.kinds.models import ChatToolContext
from onyx.integrations.models import (
    ActionSettings,
    ApiConfig,
    ApprovalMode,
    EffectivePolicy,
    IntegrationConfig,
    PolicyRows,
)
from onyx.integrations.policy import (
    apply_tool_options,
    chat_integrations,
    resolve_action_policies,
    unchosen_chat_integrations,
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
from onyx.tools.tool_implementations.api_app.connect_tool import AppConnectTool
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
    connections: Mapping[tuple[int, UUID | None], IntegrationConnection] | None = None,
    policy_rows: PolicyRows | None = None,
    granted_actions: set[int] | None = None,
    chat_auto: bool = False,
    config: IntegrationConfig | None = None,
    connect_only: bool = False,
    has_auto_approval_model: bool,
    task_run: bool = False,
    asked_to_connect: bool = False,
) -> list[Tool]:
    """``actions``: the available actions of the integration.
    ``link_settings``: the settings of the agent for the integration,
    narrowed by the tool options. ``connect_only``: only the tool that asks
    the user to connect, and only when the user can connect from its card.
    With no Auto Approve Model, Auto acts as Ask. ``task_run``: the
    integration is a link of the task of a scheduled run, whose calls wait for
    each sign-in. ``asked_to_connect``: the user already answered a connect
    card of the chat for it, so the run does not ask again."""
    acting_user = None if user.is_anonymous else user
    policies = resolve_action_policies(
        db_session,
        integration=integration,
        actions=actions,
        # An MCP server has no actions until someone signs in. Its default
        # policy (None: no stored action) then decides whether the user is
        # asked to connect.
        action_ids=[action.id for action in actions] or [None],
        user_id=acting_user.id if acting_user else None,
        link_settings=link_settings,
        approval_mode=request.approval_mode,
        chat_session_id=request.chat_session_id,
        policy_rows=policy_rows,
        granted_actions=granted_actions,
        chat_auto=chat_auto,
    )
    if not has_auto_approval_model:
        policies = {
            key: _without_auto(policy, request.approval_mode)
            for key, policy in policies.items()
        }
    offered = [
        action
        for action in actions
        if policies[action.id] is not EffectivePolicy.BLOCKED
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
        actions_not_loaded = (
            integration.kind is IntegrationKind.MCP
            and not actions
            and policies[None] is not EffectivePolicy.BLOCKED
        )
        if (
            acting_user is None
            or (task_run and asked_to_connect)
            or not (offered or actions_not_loaded)
            or config is None
            or (isinstance(config, ApiConfig) and not config.shape.has_chat_tools)
        ):
            return []
        connect = AppConnectTool(
            integration_id=integration.id,
            integration_name=integration.name,
            problem=credentials,
            shared=integration.auth_mode is IntegrationAuthMode.SHARED,
            auth_method=integration.auth_method,
            task_run=task_run,
        )
        return [] if connect_only and not connect.user_can_connect else [connect]
    if connect_only:
        return []

    by_id = {action.id: action for action in offered}

    def approval_for(action_id: int) -> ToolApprovalScope | None:
        # Ask is left only in an interactive run. Auto is also left in a run
        # with no approver, which refuses each call that is not safe.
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


def _without_auto(policy: EffectivePolicy, mode: ApprovalMode) -> EffectivePolicy:
    """The policy when no model can decide Auto: Auto acts as Ask."""
    if policy is not EffectivePolicy.AUTO:
        return policy
    return (
        EffectivePolicy.BLOCKED
        if mode is ApprovalMode.NO_APPROVER
        else EffectivePolicy.ASK
    )


def build_integration_chat_tools(
    db_session: Session, user: User, request: IntegrationChatRequest
) -> list[Tool]:
    """The tools of each enabled integration that the turn can use. An
    integration whose credential does not resolve gives one tool that asks
    the user to connect, except a URL-pattern app, which has no chat tools.
    The default agent also gets that tool for an integration that the user
    can connect and has not turned on or off (``unchosen_chat_integrations``).
    An API integration with neither an ``api_app`` nor a preset
    gives none. A Blocked action gives no tool; an Ask or Auto action
    carries its approval scope."""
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
    # The tool options narrow these as they narrow ``held``, so the turn asks
    # the user to connect only what it can then use.
    unchosen = (
        {}
        if user.is_anonymous
        else apply_tool_options(
            unchosen_chat_integrations(
                db_session,
                user.id,
                request.persona_id,
                request.chat_session_id,
                links,
            ),
            request.allowed_integrations,
            keep_required=False,
        )
    )
    offered = selected | unchosen
    actions = list_integration_actions_by_id(list(offered), db_session)
    connections = list_connections(db_session, list(offered), user_id)
    policies = list_policy_rows(db_session, list(offered), user_id)
    grants = list_session_granted_actions(
        db_session, request.chat_session_id, list(offered)
    )
    api_apps = list_api_apps_by_integration(list(offered), db_session)
    apps = list_external_apps_by_integration(list(offered), db_session)
    servers = list_mcp_servers_by_integration(list(offered), db_session)
    available = {
        integration_id: [action for action in stored if action.available]
        for integration_id, stored in actions.items()
    }
    has_auto_approval_model = (
        fetch_role_model(db_session, ModelRole.AUTO_APPROVAL) is not None
    )
    asked = (
        answered_connect_integration_ids(db_session, request.chat_session_id)
        if request.chat_session_id is not None
        else set()
    )
    tools: list[Tool] = []
    for integration_id, agent_integration in offered.items():
        integration = agent_integration.integration
        try:
            config: IntegrationConfig | None = None
            if integration_id in api_apps:
                config = ApiKindHandler.config_from_api_app(api_apps[integration_id])
            elif integration_id in apps:
                config = ApiKindHandler.config_from_external_app(apps[integration_id])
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
                connect_only=integration_id in unchosen,
                has_auto_approval_model=has_auto_approval_model,
                task_run=agent_integration.task_link,
                asked_to_connect=integration_id in asked,
            )
            tools += integration_tools
            if integration_id in servers and (
                integration_tools or not available[integration_id]
            ):
                refresh_mcp_actions_in_background(integration_id)
        except Exception:
            logger.exception(
                "Could not build the chat tools of integration %s", integration_id
            )
    tools += _unavailable_task_integration_tools(db_session, request, selected, asked)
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


def _unavailable_task_integration_tools(
    db_session: Session,
    request: IntegrationChatRequest,
    selected: Mapping[int, object],
    asked: set[int],
) -> list[Tool]:
    """In the chat of a scheduled run, a tool for each integration of the task
    that the owner cannot use now: an admin made it not available. Its call waits for the owner, as for a sign-in, so the run
    does not go on without it. A link that blocks each action, or one the
    user already answered a connect card for, gets none."""
    if request.chat_session_id is None:
        return []
    links = list_chat_task_link_settings(db_session, request.chat_session_id)
    allowed = request.allowed_integrations
    candidates = {
        integration_id: settings
        for integration_id, settings in (links or {}).items()
        if integration_id not in selected
        and integration_id not in asked
        and (allowed is None or integration_id in allowed)
    }
    actions = list_integration_actions_by_id(list(candidates), db_session)

    def usable(integration_id: int, settings: ActionSettings) -> bool:
        """Whether the link and the tool options leave an action to call. An
        integration whose actions were never loaded has the link default."""
        kept = (allowed or {}).get(integration_id)
        known = [
            action.id
            for action in actions[integration_id]
            if action.available and (kept is None or action.id in kept)
        ]
        if not any(action.available for action in actions[integration_id]):
            return settings.default is not LinkValue.BLOCKED and kept != frozenset()
        return any(
            settings.value_for(action_id) is not LinkValue.BLOCKED
            for action_id in known
        )

    missing = [
        integration_id
        for integration_id, settings in candidates.items()
        if usable(integration_id, settings)
    ]
    return [
        AppConnectTool(
            integration_id=integration.id,
            integration_name=integration.name,
            problem=ConnectionProblem(
                code=ConnectionState.NOT_SET_UP,
                reason=f"{integration.name} is not available to you.",
            ),
            shared=True,
            auth_method=None,
            task_run=True,
        )
        for integration in list_integrations_by_ids(missing, db_session)
    ]
