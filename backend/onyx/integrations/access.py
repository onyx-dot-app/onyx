"""The access settings of an integration: the user's on/off choice, who gets
it (the company and group settings and the user grants), who manages it, and
what a user gets from it. A function that writes flushes and never commits."""

from collections.abc import Collection, Mapping
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission, has_permission
from onyx.chat.mention_models import Mention, RecordedIntegrationMention
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    Permission,
    PermissionAuthority,
    PluginInstallationPolicy,
)
from onyx.db.integration import (
    list_integrations_by_ids,
    list_mcp_servers_by_integration,
)
from onyx.db.integration_access import (
    UserIntegrationState,
    integrations_outside_manager_scope,
    load_user_integration_states,
    set_integration_preferences__no_commit,
)
from onyx.db.integration_connection import delete_connection__no_commit
from onyx.db.integration_policy import list_persona_link_settings
from onyx.db.models import Integration, User
from onyx.db.persona import get_persona_by_id
from onyx.db.scoped_permissions import (
    fetch_managed_group_ids,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import (
    SCOPE_INSUFFICIENT_REASON,
    SIGN_IN_EXPIRED_REASON,
    SIGN_IN_REJECTED_REASON,
    SIGN_IN_SETTINGS_CHANGED_REASON,
    ConnectionState,
    IntegrationStatus,
)
from onyx.integrations.connections import integration_status
from onyx.integrations.policy import (
    agent_integration_ids,
    unchosen_chat_integrations,
)
from onyx.server.features.integrations.models import (
    IntegrationAccess,
    IntegrationAccessScope,
    IntegrationStateReason,
    MemberIntegrationState,
)


def agent_integration_ids_for_user(
    user: User, persona_id: int, db_session: Session
) -> list[int]:
    """The integrations a chat of the agent uses for the user, the list that
    chat tool construction reads."""
    try:
        get_persona_by_id(persona_id, user, db_session, is_for_edit=False)
    except ValueError as e:
        raise OnyxError(
            OnyxErrorCode.PERSONA_NOT_FOUND,
            f"Agent with ID {persona_id} does not exist",
        ) from e
    return agent_integration_ids(
        db_session,
        user.id,
        persona_id,
        list_persona_link_settings(db_session, persona_id),
        for_everyone_only=user.is_anonymous,
    )


def mentionable_integrations(
    user: User,
    persona_id: int | None,
    picks: Collection[Collection[Mention]],
    db_session: Session,
) -> dict[int, RecordedIntegrationMention]:
    """The records that integration picks of a chat of the agent accept: the
    integrations that chat tool construction gives the user, by id. Reads
    nothing when no message picked an integration. A chat with no agent has
    none."""
    if persona_id is None or not any(
        mention.type == "integration" for mentions in picks for mention in mentions
    ):
        return {}
    ids = agent_integration_ids(
        db_session,
        user.id,
        persona_id,
        list_persona_link_settings(db_session, persona_id),
        for_everyone_only=user.is_anonymous,
    )
    servers = list_mcp_servers_by_integration(ids, db_session)
    return {
        integration.id: RecordedIntegrationMention(
            integration_id=integration.id,
            name=integration.name,
            kind=integration.kind,
            server_names=[server.name for server in servers.get(integration.id, [])],
        )
        for integration in list_integrations_by_ids(ids, db_session)
    }


def set_member_on__no_commit(
    user_id: UUID, integration: Integration, on: bool, db_session: Session
) -> None:
    """The path of a member's Connect and Disconnect (through
    ``set_member_switch__no_commit``) and of each sign-in. Connect and a
    sign-in turn the integration on for the user, also over a saved Off.
    Disconnect turns it off and deletes the user's connection of an
    individual sign-in. A member cannot disconnect a Required integration.
    NOT_FOUND when the user has no access, before a sign-in saves anything."""
    state = member_access_state(user_id, integration, db_session)
    if not on:
        refuse_off_while_required(state, integration)
        if integration.auth_mode is IntegrationAuthMode.INDIVIDUAL:
            delete_connection__no_commit(db_session, integration.id, user_id)
    set_integration_preferences__no_commit(user_id, [integration.id], on, db_session)


def member_access_state(
    user_id: UUID, integration: Integration, db_session: Session
) -> UserIntegrationState:
    """The state of a user who has access to the integration; NOT_FOUND for
    a user with no access."""
    states = load_user_integration_states([user_id], db_session, [integration.id])
    if not states:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found.")
    return states[0]


def refuse_off_while_required(
    state: UserIntegrationState, integration: Integration
) -> None:
    """A member cannot turn off an integration that an admin made Required."""
    if state.installation_policy == PluginInstallationPolicy.REQUIRED:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Your admin made {integration.name} Required. You cannot turn it off.",
        )


def set_member_switch__no_commit(
    user: User, integration: Integration, on: bool, db_session: Session
) -> None:
    """A member's Connect or Disconnect switch. An individual sign-in that is
    not connected connects through its own sign-in."""
    if on and integration.auth_mode is IntegrationAuthMode.INDIVIDUAL:
        status = integration_status(integration, user, db_session)
        if status.state is not ConnectionState.CONNECTED:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                status.reason or f"Sign in to {integration.name} to connect it.",
            )
    set_member_on__no_commit(user.id, integration, on, db_session)


def turn_on_after_connect__no_commit(
    user: User,
    integration_id: int,
    persona_id: int | None,
    chat_session_id: UUID,
    db_session: Session,
) -> None:
    """Save "on" for an integration that a chat asked the user to connect
    (one of ``unchosen_chat_integrations``: no saved choice), so the chat
    then uses it. A sign-in from the card already turned it on; this covers a
    sign-in that the user made before, which saved no choice."""
    if integration_id in unchosen_chat_integrations(
        db_session, user.id, persona_id, chat_session_id
    ):
        set_integration_preferences__no_commit(
            user.id, [integration_id], True, db_session
        )


def availability_scope(user: User, db_session: Session) -> IntegrationAccessScope:
    """What ``user`` may change of who gets an integration. An
    organization-wide action manager changes each setting. A scoped manager
    changes only the settings of the groups that it manages and the grants of
    their members."""
    if has_global_permission(user, Permission.MANAGE_ACTIONS):
        return IntegrationAccessScope(can_set_company_access=True, group_ids=None)
    return IntegrationAccessScope(
        can_set_company_access=False,
        group_ids=sorted(fetch_managed_group_ids(user, db_session)),
    )


def is_off(integration: Integration) -> bool:
    """The company setting is Off: only the granted users and groups get it."""
    return integration.installation_policy == PluginInstallationPolicy.NOT_AVAILABLE


def managed_integration_ids(
    user: User, integrations: Collection[Integration], db_session: Session
) -> set[int]:
    """The integrations that ``user`` manages. An organization-wide action
    manager manages each one. A scoped manager manages the ones that it added
    while they are Off and each of their grants and group settings is within
    the groups that it manages."""
    authority = has_permission(user, Permission.MANAGE_ACTIONS)
    if authority is PermissionAuthority.GLOBAL:
        return {integration.id for integration in integrations}
    if authority is PermissionAuthority.NONE:
        return set()
    added = [
        integration.id
        for integration in integrations
        if integration.owner_user_id == user.id and is_off(integration)
    ]
    return set(added) - integrations_outside_manager_scope(user, added, db_session)


def setup_problem(
    integration: Integration, status: IntegrationStatus
) -> IntegrationStateReason | None:
    """Why only an admin can make the integration work for anyone: its setup
    is not done, or the organization account of a shared sign-in does not
    work. ``status`` is of the organization account, or of the user."""
    if status.state is ConnectionState.NOT_SET_UP:
        return IntegrationStateReason.NOT_SET_UP
    if (
        integration.auth_mode is IntegrationAuthMode.SHARED
        and status.state is not ConnectionState.CONNECTED
    ):
        return IntegrationStateReason.ORGANIZATION_NOT_CONNECTED
    return None


_RECONNECT_REASONS = {
    SIGN_IN_EXPIRED_REASON: IntegrationStateReason.SIGN_IN_EXPIRED,
    SIGN_IN_REJECTED_REASON: IntegrationStateReason.SIGN_IN_REVOKED,
    SIGN_IN_SETTINGS_CHANGED_REASON: IntegrationStateReason.SIGN_IN_SETTINGS_CHANGED,
    SCOPE_INSUFFICIENT_REASON: IntegrationStateReason.NEEDS_MORE_ACCESS,
}


def member_state(
    state: UserIntegrationState | None,
    integration: Integration,
    status: IntegrationStatus,
) -> tuple[MemberIntegrationState, IntegrationStateReason | None, str | None]:
    """The one rule for what a user gets from an integration: the state, why
    it is not connected, and the service's own words. ``state`` is None
    when the user has no access. ``status`` is the connection status for
    the user: of the organization account when the integration has one."""
    if state is None:
        return (
            MemberIntegrationState.NOT_AVAILABLE,
            IntegrationStateReason.NO_ACCESS,
            None,
        )
    problem = setup_problem(integration, status)
    if problem is not None:
        return MemberIntegrationState.NOT_AVAILABLE, problem, None
    # Connect cannot fix it, so it shows before the user's choice.
    if (
        integration.auth_method is IntegrationAuthMethod.ONYX_LOGIN
        and status.state is not ConnectionState.CONNECTED
    ):
        return (
            MemberIntegrationState.NOT_CONNECTED,
            IntegrationStateReason.ONYX_LOGIN_UNAVAILABLE,
            status.reason,
        )
    if not state.turned_on:
        return (
            MemberIntegrationState.NOT_CONNECTED,
            IntegrationStateReason.TURNED_OFF
            if state.choice is False
            else IntegrationStateReason.NEVER_CONNECTED,
            None,
        )
    if status.state is ConnectionState.NEEDS_RECONNECT:
        return (
            MemberIntegrationState.NOT_CONNECTED,
            _RECONNECT_REASONS.get(
                status.reason or "", IntegrationStateReason.SIGN_IN_EXPIRED
            ),
            status.reason,
        )
    if status.state is not ConnectionState.CONNECTED:
        return (
            MemberIntegrationState.NOT_CONNECTED,
            IntegrationStateReason.NEVER_CONNECTED,
            None,
        )
    return MemberIntegrationState.CONNECTED, None, None


def access_views(
    integrations: Collection[Integration],
    states: Mapping[int, UserIntegrationState],
    statuses: Mapping[int, IntegrationStatus],
    managed: Collection[int],
) -> dict[int, IntegrationAccess]:
    """The access facts of each integration for the user. ``statuses`` are
    the connection statuses for the user; ``managed`` the integrations that
    the user manages."""
    views: dict[int, IntegrationAccess] = {}
    for integration in integrations:
        state = states.get(integration.id)
        member, reason, message = member_state(
            state, integration, statuses[integration.id]
        )
        views[integration.id] = IntegrationAccess(
            state=member,
            reason=reason,
            message=message,
            required=state is not None
            and state.installation_policy is PluginInstallationPolicy.REQUIRED,
            installation_policy=(
                state.installation_policy
                if state is not None
                else integration.installation_policy
            ),
            user_choice=state.choice if state is not None else None,
            user_enabled=state.turned_on if state is not None else False,
            can_manage=integration.id in managed,
        )
    return views
