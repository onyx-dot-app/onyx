"""The access settings of an integration: the user's on/off choice, the
company install setting, the shares and publishing. Each function flushes
and never commits."""

from collections.abc import Collection, Mapping
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.chat.mention_models import Mention, RecordedIntegrationMention
from onyx.db.enums import Permission, PluginInstallationPolicy
from onyx.db.integration import list_integrations_by_ids
from onyx.db.integration_access import (
    UserIntegrationState,
    load_integration_shares,
    load_user_integration_states,
    replace_integration_shares__no_commit,
    set_integration_group_settings__no_commit,
    set_integration_preferences__no_commit,
)
from onyx.db.integration_policy import list_persona_link_settings
from onyx.db.models import Integration, User
from onyx.db.persona import get_persona_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.policy import (
    agent_integration_ids,
    unchosen_chat_integrations,
)
from onyx.server.features.integrations.models import (
    IntegrationGroupShare,
    IntegrationSharesView,
    IntegrationUserShare,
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


def check_user_choice(state: UserIntegrationState, enabled: bool) -> None:
    """A user cannot turn off an integration that is Required for them."""
    if not enabled and state.installation_policy == PluginInstallationPolicy.REQUIRED:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Your admin made this integration Required. You cannot turn it off.",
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
    return {
        integration.id: RecordedIntegrationMention(
            integration_id=integration.id,
            name=integration.name,
            kind=integration.kind,
        )
        for integration in list_integrations_by_ids(ids, db_session)
    }


def set_integration_enabled__no_commit(
    user: User, integration_id: int, enabled: bool, db_session: Session
) -> None:
    """Save the user's on/off choice. NOT_FOUND when the user has no
    access."""
    states = load_user_integration_states([user.id], db_session, [integration_id])
    if not states:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found.")
    check_user_choice(states[0], enabled)
    set_integration_preferences__no_commit(
        user.id, [integration_id], enabled, db_session
    )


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


def set_company_policy__no_commit(
    integration: Integration, policy: PluginInstallationPolicy, db_session: Session
) -> None:
    """Set the company install setting of a locked integration.
    NOT_AVAILABLE makes it private: only its owner and its shares keep
    access."""
    integration.installation_policy = policy
    db_session.flush()


def set_group_settings__no_commit(
    user: User,
    integration: Integration,
    settings: Mapping[int, PluginInstallationPolicy | None],
    db_session: Session,
) -> None:
    """Set the install setting of groups on a locked integration. The most
    open setting of a user's groups and the company setting wins."""
    set_integration_group_settings__no_commit(integration, settings, user, db_session)


def check_private(integration: Integration) -> None:
    """Only a private integration has shares and can be published."""
    if integration.installation_policy != PluginInstallationPolicy.NOT_AVAILABLE:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "This integration is available to the organization. Change its "
            "install setting instead.",
        )


def integration_shares_view(
    integration: Integration, db_session: Session
) -> IntegrationSharesView:
    shares = load_integration_shares(integration.id, db_session)
    return IntegrationSharesView(
        integration_id=integration.id,
        user_shares=[
            IntegrationUserShare(user_id=share.user_id, email=share.email)
            for share in shares.user_shares
        ],
        group_shares=[
            IntegrationGroupShare(group_id=share.group_id, group_name=share.group_name)
            for share in shares.group_shares
        ],
    )


def share_integration__no_commit(
    user: User,
    integration: Integration,
    user_ids: Collection[UUID],
    group_ids: Collection[int],
    db_session: Session,
) -> None:
    """Replace the shares of a locked integration that the caller checked
    the user manages. Each share lets a person use the integration. The
    Sharing setting and the group scope rules of skills apply."""
    replace_integration_shares__no_commit(
        integration, user_ids, group_ids, user, db_session
    )


def publish_integration__no_commit(
    user: User, integration: Integration, db_session: Session
) -> None:
    """Make a locked private integration Available to the organization. The
    shares stay."""
    if not has_global_permission(user, Permission.MANAGE_ACTIONS):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only an organization-wide action manager can make an integration "
            "available to the organization.",
        )
    set_company_policy__no_commit(
        integration, PluginInstallationPolicy.AVAILABLE, db_session
    )
