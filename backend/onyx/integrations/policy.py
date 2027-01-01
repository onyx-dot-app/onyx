"""The one policy function for integration actions. Chat tool construction,
the chat approval check and the sandbox proxy call it.

The saved values go from the least strict to the most strict: Allow, Ask,
Blocked. The approval mode of a chat decides what Ask does: in the Manual mode
each call asks, and in the Auto mode the Auto Approve Model decides each call
(chat/auto_approval.py): a safe call runs, and each other call asks.

The order, for each action:

1. The admin value: the admin row of the action, else the admin default row,
   else the default of the action, else Allow for a read-only action and Ask
   for each other one.
2. The admin value is locked when it is Blocked, or when users cannot save
   Always allow on the integration.
3. The setting of the agent or the task: Blocked blocks; Ask asks unless the
   admin blocks; Allow replaces the admin value unless locked; Inherit keeps
   the admin value.
4. The user's own setting: Blocked blocks, and Ask makes Allow stricter.
   Allow replaces Ask, unless locked.
5. "Approve for this chat" turns Ask into Allow. It never changes Blocked.
6. With no approver, Ask is Blocked. In a run without questions, Ask runs.
7. In a chat in the Auto mode, Ask is Auto, unless the Ask is the locked
   value of the admin or the link.

An action that always asks (``always_asks``) skips the user's Allow and steps
5 to 7: it asks when a person can answer, and it is Blocked in each other run.
The user's Blocked still blocks it.
"""

from collections.abc import Collection, Hashable, Mapping, Sequence
from enum import Enum
from typing import NamedTuple
from uuid import UUID

from pydantic import BaseModel, InstanceOf
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import get_chat_session_for_user, get_responding_agent_id
from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationAuthMode,
    IntegrationKind,
    LinkValue,
    PluginInstallationPolicy,
)
from onyx.db.integration import (
    get_integration_action,
    get_integration_by_id,
    list_integration_actions,
    list_integrations_by_ids,
)
from onyx.db.integration_access import load_user_integration_states
from onyx.db.integration_policy import (
    get_chat_agent_id,
    get_policy_rows,
    get_session_granted_actions,
    list_chat_task_link_settings,
    list_persona_link_settings,
)
from onyx.db.models import Integration, IntegrationAction
from onyx.db.persona import user_can_access_persona
from onyx.integrations.models import (
    ALWAYS_ASK_BUILTIN_ACTIONS,
    OTHER_REQUEST_ACTION_KEY,
    ActionSettings,
    ApprovalMode,
    EffectivePolicy,
    PolicyRows,
    default_action_policy,
)
from onyx.tools.models import ToolOptions
from onyx.tools.tool_implementations.connectors.connect_card import card_can_connect
from onyx.utils.logger import setup_logger

logger = setup_logger()

STORED_TO_EFFECTIVE: dict[IntegrationActionPolicyValue, EffectivePolicy] = {
    IntegrationActionPolicyValue.ALLOW: EffectivePolicy.ALLOW,
    IntegrationActionPolicyValue.ASK: EffectivePolicy.ASK,
    IntegrationActionPolicyValue.BLOCKED: EffectivePolicy.BLOCKED,
}


class AgentIntegration(BaseModel):
    """An integration that an agent uses for a user, with the settings of
    the agent for it."""

    integration: InstanceOf[Integration]
    installation_policy: PluginInstallationPolicy
    # The settings of the agent link. The default agent uses an integration
    # with no link; each action then inherits.
    settings: ActionSettings = ActionSettings()
    # A task link of a scheduled run: the owner's saved Always allow choices
    # do not turn its Ask into Allow.
    task_link: bool = False
    # The chat's approval mode is Auto: an action that would ask is Auto.
    chat_auto: bool = False


def always_asks(kind: IntegrationKind | None, action_key: str) -> bool:
    """The action asks each time: no setting, chat grant or run mode makes it
    Allow. It asks in an interactive run and is Blocked in a run with nobody
    to ask. A request to an API app that matches no action (the request tool)
    is one of these actions, unless its policy is Blocked; an MCP tool with
    the same name is a usual action. `kind` None is a built-in action (no
    integration): one of ALWAYS_ASK_BUILTIN_ACTIONS."""
    if kind is None:
        return action_key in ALWAYS_ASK_BUILTIN_ACTIONS
    return kind is IntegrationKind.API and action_key == OTHER_REQUEST_ACTION_KEY


def action_always_asks(
    db_session: Session,
    integration_action_id: int | None,
    builtin_action: str | None,
) -> bool:
    """``always_asks`` for the built-in action, or for the integration action
    with the id. False for a deleted action."""
    if builtin_action is not None:
        return always_asks(None, builtin_action)
    if integration_action_id is None:
        return False
    action = get_integration_action(integration_action_id, db_session)
    return action is not None and always_asks(action.integration.kind, action.key)


def stored_default_policy(
    action: IntegrationAction | None,
) -> IntegrationActionPolicyValue:
    """The default of an action. A request with no stored action, and an
    action that no listing has confirmed since its server changed, ask: an
    old catalog default never makes a call less strict. An action with no
    stored default takes the read-only rule (``default_action_policy``)."""
    if action is None or action.available is False:
        return IntegrationActionPolicyValue.ASK
    return default_action_policy(action.read_only, stored=action.default_policy)


def action_default_policy(action: IntegrationAction | None) -> EffectivePolicy:
    return STORED_TO_EFFECTIVE[stored_default_policy(action)]


def admin_policy(
    admin_rows: Mapping[int | None, IntegrationActionPolicyValue],
    action: IntegrationAction | None,
) -> EffectivePolicy:
    """Step 1: the admin row of the action, else the admin default row, else
    the default of the action. ``action`` None is a request with no stored
    action."""
    stored = admin_rows.get(action.id if action is not None else None)
    if stored is None:
        stored = admin_rows.get(None)
    if stored is not None:
        return STORED_TO_EFFECTIVE[stored]
    return action_default_policy(action)


def _with_link(
    admin: EffectivePolicy, locked: bool, link: LinkValue
) -> EffectivePolicy:
    if link is LinkValue.BLOCKED:
        return EffectivePolicy.BLOCKED
    if link is LinkValue.ASK:
        return (
            EffectivePolicy.BLOCKED
            if admin is EffectivePolicy.BLOCKED
            else EffectivePolicy.ASK
        )
    if link is LinkValue.ALLOW:
        return admin if locked else EffectivePolicy.ALLOW
    return admin


def decide_action_policy(
    action: IntegrationAction | None,
    rows: PolicyRows,
    *,
    kind: IntegrationKind,
    users_can_save_always_allow: bool,
    link: ActionSettings | None,
    granted: bool,
    approval_mode: ApprovalMode,
    chat_auto: bool = False,
) -> EffectivePolicy:
    """The policy of one action from the loaded values. ``action`` is None
    for a request that names no stored action. ``link`` is the settings of the agent or
    task link of the integration; None (no link) blocks. ``chat_auto`` is the
    Auto mode of the chat: an Ask is Auto, unless the Ask is the locked value
    of the admin or the link. For an action that ``always_asks``, no setting,
    grant or mode makes it Allow or Auto, so a run with no person to answer
    does not get it."""
    if link is None:
        return EffectivePolicy.BLOCKED
    action_id = action.id if action is not None else None
    admin = admin_policy(rows.admin, action)
    locked = admin is EffectivePolicy.BLOCKED or not users_can_save_always_allow
    linked = _with_link(admin, locked, link.value_for(action_id))
    policy = linked
    user_value = rows.user.get(action_id, rows.user.get(None))
    user = STORED_TO_EFFECTIVE[user_value] if user_value is not None else None
    if user is EffectivePolicy.BLOCKED:
        return EffectivePolicy.BLOCKED
    if user is not None and user.needs_approval:
        policy = policy.stricter(user)
    if (
        action is not None
        and always_asks(kind, action.key)
        and policy is not EffectivePolicy.BLOCKED
    ):
        return (
            EffectivePolicy.ASK
            if approval_mode is ApprovalMode.INTERACTIVE
            else EffectivePolicy.BLOCKED
        )

    if policy.needs_approval and not locked and user is EffectivePolicy.ALLOW:
        policy = user
    if policy.needs_approval and granted:
        policy = EffectivePolicy.ALLOW

    if policy.needs_approval and approval_mode is ApprovalMode.RUN_WITHOUT_ASKING:
        return EffectivePolicy.ALLOW
    if policy is EffectivePolicy.ASK and approval_mode is ApprovalMode.NO_APPROVER:
        return EffectivePolicy.BLOCKED
    if (
        policy is EffectivePolicy.ASK
        and chat_auto
        and (not locked or linked is EffectivePolicy.ALLOW)
    ):
        return EffectivePolicy.AUTO
    return policy


def resolve_action_policies(
    db_session: Session,
    *,
    integration: Integration,
    actions: Sequence[IntegrationAction],
    action_ids: Collection[int | None],
    user_id: UUID | None,
    link_settings: ActionSettings | None,
    approval_mode: ApprovalMode,
    chat_session_id: UUID | None,
    policy_rows: PolicyRows | None = None,
    granted_actions: Collection[int] | None = None,
    chat_auto: bool = False,
) -> dict[int | None, EffectivePolicy]:
    """The policy of each action in ``action_ids`` for one run; None is a
    request that names no stored action. ``actions`` are the stored
    actions of the integration. ``user_id`` is the acting user (None for a
    caller with no user). ``link_settings`` are the settings of the agent or
    task link of the integration: empty settings inherit each action, and
    None (no link) blocks each action."""
    if not action_ids:
        return {}
    if link_settings is None:
        return dict.fromkeys(action_ids, EffectivePolicy.BLOCKED)
    by_id = {action.id: action for action in actions}
    rows = (
        policy_rows
        if policy_rows is not None
        else get_policy_rows(db_session, integration.id, user_id)
    )
    granted = (
        granted_actions
        if granted_actions is not None
        else (
            get_session_granted_actions(db_session, chat_session_id, integration.id)
            if chat_session_id is not None
            else set()
        )
    )
    return {
        # An id with no stored row names a deleted action: Blocked, not the
        # defaults of a request that names no stored action.
        action_id: EffectivePolicy.BLOCKED
        if action_id is not None and action_id not in by_id
        else decide_action_policy(
            by_id.get(action_id) if action_id is not None else None,
            rows,
            kind=integration.kind,
            users_can_save_always_allow=integration.users_can_save_always_allow,
            link=link_settings,
            granted=action_id in granted,
            approval_mode=approval_mode,
            chat_auto=chat_auto,
        )
        for action_id in action_ids
    }


def agent_link_settings_by_integration(
    db_session: Session,
    user_id: UUID,
    persona_id: int,
    links: Mapping[int, ActionSettings],
    *,
    for_everyone_only: bool = False,
) -> dict[int, AgentIntegration]:
    """Each integration that a chat of the agent uses for the user, in
    integration order, with the settings of the agent for it. ``links`` are
    the settings of the agent links by integration id. The default agent uses
    each integration that the user turned on; a link only gives it settings.
    Another agent uses each integration of its links that the user has
    access to: the user's on/off choice does not apply. ``for_everyone_only``
    keeps only the integrations that each user has."""
    return linked_integrations(
        db_session,
        user_id,
        links,
        all_turned_on=persona_id == DEFAULT_PERSONA_ID,
        for_everyone_only=for_everyone_only,
    )


def linked_integrations(
    db_session: Session,
    user_id: UUID,
    links: Mapping[int, ActionSettings],
    *,
    all_turned_on: bool,
    for_everyone_only: bool = False,
    task_link: bool = False,
) -> dict[int, AgentIntegration]:
    """``all_turned_on``: each integration the user turned on, with the
    settings of its link. Otherwise each linked integration the user has
    access to, turned on or not."""
    states = {
        state.integration_id: state
        for state in load_user_integration_states(
            [user_id], db_session, None if all_turned_on else list(links)
        )
        if (state.turned_on or not all_turned_on)
        and (state.for_everyone or not for_everyone_only)
    }
    return {
        integration.id: AgentIntegration(
            integration=integration,
            installation_policy=states[integration.id].installation_policy,
            settings=links.get(integration.id, ActionSettings()),
            task_link=task_link,
        )
        for integration in list_integrations_by_ids(list(states), db_session)
    }


def agent_integration_ids(
    db_session: Session,
    user_id: UUID,
    persona_id: int,
    links: Mapping[int, ActionSettings],
    *,
    for_everyone_only: bool = False,
) -> list[int]:
    """The ids of the integrations of ``agent_link_settings_by_integration``,
    in order. Tool options name an integration by its id."""
    return sorted(
        agent_link_settings_by_integration(
            db_session,
            user_id,
            persona_id,
            links,
            for_everyone_only=for_everyone_only,
        )
    )


def _with_agent_argument_overrides(
    settings: ActionSettings, agent_settings: ActionSettings | None
) -> ActionSettings:
    """A task link with the argument overrides of the agent, so a task run
    cannot give an overridden argument back to the model."""
    if agent_settings is None or not agent_settings.argument_overrides:
        return settings
    task = settings.argument_overrides
    agent = agent_settings.argument_overrides
    return settings.model_copy(
        update={
            "argument_overrides": {
                action: {**task.get(action, {}), **agent.get(action, {})}
                for action in task.keys() | agent.keys()
            }
        }
    )


def _with_agent_blocks(
    settings: ActionSettings, agent_settings: ActionSettings | None
) -> ActionSettings:
    """A task link in which each action that the agent's own link blocks is
    Blocked. It only makes the task's settings stricter."""
    if agent_settings is None:
        return settings
    blocked = LinkValue.BLOCKED
    return settings.model_copy(
        update={
            "default": blocked
            if agent_settings.default is blocked
            else settings.default,
            "actions": {
                action: blocked
                if agent_settings.value_for(action) is blocked
                else settings.value_for(action)
                for action in settings.actions.keys() | agent_settings.actions.keys()
            },
        }
    )


def chat_integrations(
    db_session: Session,
    user_id: UUID,
    persona_id: int,
    persona_links: Mapping[int, ActionSettings],
    chat_session_id: UUID | None,
    *,
    for_everyone_only: bool = False,
) -> dict[int, AgentIntegration]:
    """The integrations a chat can use. In the chat of a scheduled run, these
    are the task's integrations with the task's settings, also after the run
    ends, for each agent of the chat. For an agent that the chat called or
    named, the actions that its own link blocks stay Blocked."""
    task_links = (
        list_chat_task_link_settings(db_session, chat_session_id)
        if chat_session_id is not None
        else None
    )
    if task_links is not None:
        called = chat_session_id is not None and persona_id != get_chat_agent_id(
            db_session, chat_session_id
        )
        return linked_integrations(
            db_session,
            user_id,
            {
                integration_id: _with_agent_argument_overrides(
                    _with_agent_blocks(settings, persona_links.get(integration_id))
                    if called
                    else settings,
                    persona_links.get(integration_id),
                )
                for integration_id, settings in task_links.items()
            },
            all_turned_on=False,
            for_everyone_only=for_everyone_only,
            task_link=True,
        )
    return agent_link_settings_by_integration(
        db_session,
        user_id,
        persona_id,
        persona_links,
        for_everyone_only=for_everyone_only,
    )


def card_chat_integrations(
    db_session: Session,
    user_id: UUID,
    persona_id: int | None,
    chat_session_id: UUID | None,
    links: Mapping[int, ActionSettings] | None = None,
    *,
    turned_off: bool,
) -> dict[int, AgentIntegration]:
    """The integrations that a chat of the default agent can ask the user to
    connect, though ``chat_integrations`` leaves them out: the user has access,
    the user makes the sign-in from the connect card, and the user saved no
    on/off choice, or with ``turned_off``, saved "off". The chat of a
    scheduled run and another agent have none. ``links`` are the settings of
    the agent links by integration id, as for an integration that is on."""
    if persona_id != DEFAULT_PERSONA_ID or (
        chat_session_id is not None
        and list_chat_task_link_settings(db_session, chat_session_id) is not None
    ):
        return {}
    states = {
        state.integration_id: state
        for state in load_user_integration_states([user_id], db_session)
        if not state.turned_on and state.choice is (False if turned_off else None)
    }
    return {
        integration.id: AgentIntegration(
            integration=integration,
            installation_policy=states[integration.id].installation_policy,
            settings=(links or {}).get(integration.id, ActionSettings()),
        )
        for integration in list_integrations_by_ids(list(states), db_session)
        if integration.auth_mode is IntegrationAuthMode.INDIVIDUAL
        and card_can_connect(integration.auth_method)
    }


def apply_tool_options(
    held: Mapping[int, AgentIntegration],
    allowed: Mapping[int, frozenset[int] | None] | None,
    *,
    keep_required: bool,
) -> dict[int, AgentIntegration]:
    """The integrations of ``held`` that the tool options keep. ``allowed``
    maps each kept integration to the action ids to keep (None keeps each);
    None keeps each integration. An action that the options drop is Blocked.
    With ``keep_required``, a Required integration that the options leave out
    stays with each action, since a member cannot turn it off."""
    if allowed is None:
        return dict(held)
    kept: dict[int, AgentIntegration] = {}
    for integration_id, agent_integration in held.items():
        if integration_id not in allowed:
            if (
                keep_required
                and agent_integration.installation_policy
                == PluginInstallationPolicy.REQUIRED
            ):
                kept[integration_id] = agent_integration
            continue
        actions = allowed[integration_id]
        settings = agent_integration.settings
        kept[integration_id] = (
            agent_integration
            if actions is None
            else agent_integration.model_copy(
                update={
                    # The argument overrides stay, so the options cannot
                    # give an argument back to the model.
                    "settings": settings.model_copy(
                        update={
                            "default": LinkValue.BLOCKED,
                            "actions": {
                                action_id: settings.value_for(action_id)
                                for action_id in actions
                            },
                        }
                    )
                }
            )
        )
    return kept


def with_chat_auto(
    held: Mapping[int, AgentIntegration], auto: bool
) -> dict[int, AgentIntegration]:
    """``held`` with ``auto`` for a chat in the Auto mode. The chat of an
    automation run is always in the Auto mode."""
    return {
        integration_id: agent_integration.model_copy(update={"chat_auto": auto})
        for integration_id, agent_integration in held.items()
    }


class AgentOfResponse(NamedTuple):
    """The agent that wrote saved response `response_id`: the chat's own
    response, or one of its subagents'."""

    response_id: int


class KnownAgent(NamedTuple):
    """An agent that the caller knows: the agent of a VM command or of a
    run that saves no response."""

    agent_id: int


# Whose policies a call or request takes. A lookup always names one agent.
CallAgent = AgentOfResponse | KnownAgent


def chat_session_integrations(
    db_session: Session,
    user_id: UUID,
    chat_session_id: UUID,
    agent: CallAgent,
    tool_options: ToolOptions | None = None,
) -> dict[int, AgentIntegration] | None:
    """``chat_integrations`` of one agent, `agent`: a known agent, or the
    agent that wrote a saved response of the chat or of one of its
    subagents, so a decision after a restart or on another server finds the
    same agent. Each agent has only its own integrations.
    When that agent is the chat's own agent, the chat's saved tool
    options narrow them as they narrow its tools, or `tool_options` for a turn
    that saves none (usage-only incognito).
    The saved integration choices are the chat agent's, so another agent
    keeps all of its integrations (`prepare_chat_turn` does the same); the
    chat's approval mode applies to every agent. None when the chat is not a
    chat of the user that is not deleted. Empty, so each action is Blocked,
    when no agent is found or the user can no longer use that custom agent."""
    chat_session = get_chat_session_for_user(db_session, chat_session_id, user_id)
    if chat_session is None:
        return None
    agent_id = (
        agent.agent_id
        if isinstance(agent, KnownAgent)
        else get_responding_agent_id(db_session, chat_session, agent.response_id)
    )
    if agent_id is None:
        return {}
    if agent_id != DEFAULT_PERSONA_ID and not user_can_access_persona(
        db_session, agent_id, chat_session.user
    ):
        return {}
    options = tool_options if tool_options is not None else chat_session.tool_options
    # The saved choices narrow only the chat's own agent's integrations.
    held = apply_tool_options(
        chat_integrations(
            db_session,
            user_id,
            agent_id,
            list_persona_link_settings(db_session, agent_id),
            chat_session_id,
        ),
        options.allowed_integrations()
        if options is not None and agent_id == chat_session.persona_id
        else None,
        keep_required=True,
    )
    return with_chat_auto(held, options.chat_auto() if options is not None else False)


def resolve_chat_action_policies(
    db_session: Session,
    *,
    integration: Integration,
    action_ids: Collection[int | None],
    user_id: UUID,
    chat_session_id: UUID,
    agent: CallAgent,
    tool_options: ToolOptions | None = None,
) -> dict[int | None, EffectivePolicy]:
    """The current policy of each action for `agent`
    (`chat_session_integrations`), before the chat
    grants and with no run mode: an Ask stays Ask. The approval check uses it to see that an action
    is not Blocked now, and the sandbox proxy uses it for a request from the
    VM of the chat. It reads the integrations that chat tool construction
    reads, so an integration the user cannot use on the agent is Blocked."""
    held = (
        chat_session_integrations(
            db_session,
            user_id,
            chat_session_id,
            agent,
            tool_options,
        )
        or {}
    ).get(integration.id)
    return resolve_action_policies(
        db_session,
        integration=integration,
        actions=list_integration_actions(integration.id, db_session),
        action_ids=action_ids,
        user_id=None if held is not None and held.task_link else user_id,
        link_settings=held.settings if held is not None else None,
        approval_mode=ApprovalMode.INTERACTIVE,
        chat_session_id=None,
        chat_auto=held.chat_auto if held is not None else False,
    )


def current_chat_action_policies(
    db_session: Session,
    *,
    integration_id: int | None,
    action_ids: Collection[int | None],
    user_id: UUID,
    chat_session_id: UUID,
    agent: CallAgent,
    tool_options: ToolOptions | None = None,
) -> dict[int | None, EffectivePolicy] | None:
    """`resolve_chat_action_policies` for a decision on a waiting request, or
    None when the integration is gone (a deleted one leaves the request
    without one)."""
    integration = (
        None
        if integration_id is None
        else get_integration_by_id(integration_id, db_session)
    )
    if integration is None:
        return None
    return resolve_chat_action_policies(
        db_session,
        integration=integration,
        action_ids=action_ids,
        user_id=user_id,
        chat_session_id=chat_session_id,
        agent=agent,
        tool_options=tool_options,
    )


class ApprovalRecheck(str, Enum):
    """How the current policies treat a request that waits for approval."""

    UNCHANGED = "unchanged"
    # Blocked now, or the integration is gone: an approval is a rejection by
    # the policy.
    BLOCKED = "blocked"
    # An action asks now that did not ask when the request arrived, so a
    # grant for the asked actions does not cover the request.
    ASKS_MORE = "asks_more"


def recheck_approval[K: Hashable](
    policies: Mapping[K, EffectivePolicy] | None,
    action_keys: Collection[K],
    asked: Collection[K],
) -> ApprovalRecheck:
    """Recheck a waiting request of `action_keys` (action ids, or the keys of
    a proxied request), of which `asked` asked when it arrived, against the
    current policies."""
    if policies is None or any(
        policies.get(key) is EffectivePolicy.BLOCKED for key in action_keys
    ):
        return ApprovalRecheck.BLOCKED
    if any(
        (policy := policies.get(key)) is not None
        and policy.needs_approval
        and key not in asked
        for key in action_keys
    ):
        return ApprovalRecheck.ASKS_MORE
    return ApprovalRecheck.UNCHANGED
