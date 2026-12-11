"""The access settings of an integration: the user's on/off choice, and who
gets it (the company and group settings and the user grants). Each function
flushes and never commits."""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.chat.mention_models import Mention, RecordedIntegrationMention
from onyx.db.enums import IntegrationAuthMode, Permission, PluginInstallationPolicy
from onyx.db.integration import list_integrations_by_ids
from onyx.db.integration_access import (
    load_integration_user_grants,
    load_user_integration_states,
    set_integration_group_settings__no_commit,
    set_integration_preferences__no_commit,
    set_integration_user_grants__no_commit,
)
from onyx.db.integration_connection import delete_connection__no_commit
from onyx.db.models import Integration, User
from onyx.db.persona import get_persona_by_id
from onyx.db.scoped_permissions import (
    fetch_managed_group_ids,
    users_outside_managed_groups,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.connections import integration_status
from onyx.integrations.policy import (
    agent_integration_ids,
    persona_link_settings,
    unchosen_chat_integrations,
)
from onyx.server.features.integrations.models import (
    POLICY_OF_AVAILABILITY,
    IntegrationAccessScope,
    IntegrationAvailabilityUpdate,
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
        persona_link_settings(db_session, persona_id),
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
        persona_link_settings(db_session, persona_id),
        for_everyone_only=user.is_anonymous,
    )
    return {
        integration.id: RecordedIntegrationMention(
            integration_id=integration.id,
            name=integration.name,
            kind=integration.kind,
        )
        for integration in list_integrations_by_ids(ids, db_session)
    }


def set_member_on__no_commit(
    user_id: UUID, integration: Integration, on: bool, db_session: Session
) -> None:
    """The one path that saves a user's on/off choice (a member's switch goes
    through ``set_member_switch__no_commit``). Connect turns the integration
    on for the user. Disconnect turns it off and deletes the user's
    connection of an individual sign-in. A member cannot disconnect a
    Required integration. NOT_FOUND when the user has no access."""
    states = load_user_integration_states([user_id], db_session, [integration.id])
    if not states:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found.")
    if not on:
        if states[0].installation_policy == PluginInstallationPolicy.REQUIRED:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"Your admin made {integration.name} Required. You cannot disconnect "
                "it.",
            )
        if integration.auth_mode is IntegrationAuthMode.INDIVIDUAL:
            delete_connection__no_commit(db_session, integration.id, user_id)
    set_integration_preferences__no_commit(user_id, [integration.id], on, db_session)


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
    """Save "on" for an integration that the user connected from a chat that
    asked for it as one of ``unchosen_chat_integrations``, so the chat then
    uses it. Each other integration keeps its state: a saved "off" stays, and
    a sign-in from another agent does not turn its integration on in default
    Chat."""
    if integration_id in unchosen_chat_integrations(
        db_session, user.id, persona_id, chat_session_id
    ):
        set_integration_preferences__no_commit(
            user.id, [integration_id], True, db_session, keep_saved=True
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


def set_availability__no_commit(
    user: User,
    integration: Integration,
    update: IntegrationAvailabilityUpdate,
    db_session: Session,
) -> None:
    """Set who gets a locked integration that the user manages: the company
    setting, the group settings and the user grants, within the user's
    ``availability_scope``."""
    scope = availability_scope(user, db_session)
    if scope.group_ids is not None:
        if POLICY_OF_AVAILABILITY[update.state] != integration.installation_policy:
            raise OnyxError(
                OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                "Only an organization-wide action manager can change the company "
                "setting.",
            )
        managed = set(scope.group_ids)
        if any(setting.group_id not in managed for setting in update.group_settings):
            raise OnyxError(
                OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                "You can change only the groups that you manage.",
            )
        if update.user_ids is not None and users_outside_managed_groups(
            user,
            {
                grant.user_id
                for grant in load_integration_user_grants(integration.id, db_session)
            }
            ^ set(update.user_ids),
            db_session,
        ):
            raise OnyxError(
                OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                "You can give the integration only to members of the groups "
                "that you manage.",
            )
    integration.installation_policy = POLICY_OF_AVAILABILITY[update.state]
    db_session.flush()
    if update.user_ids is not None:
        set_integration_user_grants__no_commit(integration, update.user_ids, db_session)
    if update.group_settings:
        set_integration_group_settings__no_commit(
            integration,
            {
                setting.group_id: (
                    POLICY_OF_AVAILABILITY[setting.state]
                    if setting.state is not None
                    else None
                )
                for setting in update.group_settings
            },
            db_session,
        )
