"""Which agents are on for a user. Agents use the plugin install settings
(``onyx.db.plugin_access``), with these differences:

- Sharing gives access (``user_can_access_persona``). The install setting
  decides only whether an agent the user can use is on.
- The company setting is the agent's own setting when the agent is public,
  else NOT_AVAILABLE. An owner (the user or a member of the owner group) and
  a share get at least AVAILABLE.
- Built-in and deleted agents have no state. An unlisted agent has one only
  for its owners.
- A pin adds the agent. Disabling an agent removes its pin.

The write functions flush and never commit.
"""

from collections.abc import Iterable, Mapping
from uuid import UUID

from sqlalchemy import and_, case, delete, func, or_, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from onyx.db.enums import PersonaSharePermission, PluginInstallationPolicy
from onyx.db.models import (
    Persona,
    Persona__User,
    Persona__UserGroup,
    User,
    User__PinnedPersona,
    User__UserGroup,
    UserGroup,
    UserPersonaPreference,
)
from onyx.db.plugin_access import (
    POLICY_OF_RANK,
    at_least_available,
    enabled_under_setting,
    group_rows_of_users,
    non_default_group_counts,
    policy_rank,
    rank_of,
    setting_rank_for_user,
)
from onyx.db.user_group import assert_not_shared_with_default_group
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.persona.models import AgentUserState


def check_agent_installation_policy(policy: PluginInstallationPolicy) -> None:
    # Access comes from sharing, so a private agent is the agent form of Not
    # available.
    if policy == PluginInstallationPolicy.NOT_AVAILABLE:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "An agent cannot be Not available. Make the agent private instead.",
        )


def load_user_persona_states(
    user_id: UUID, db_session: Session, persona_ids: Iterable[int] | None = None
) -> list[AgentUserState]:
    """Each agent the user can turn on, or only those of ``persona_ids``."""
    filtered_users = select(User.__table__.c.id).where(User.__table__.c.id == user_id)
    group_rows = group_rows_of_users(
        Persona__UserGroup,
        Persona__UserGroup.persona_id,
        filtered_users,
        permission=Persona__UserGroup.permission,
    )
    user_groups = non_default_group_counts(filtered_users)
    company_rank = case(
        (Persona.is_public.is_(True), rank_of(Persona.installation_policy)),
        else_=policy_rank(PluginInstallationPolicy.NOT_AVAILABLE),
    )
    in_owner_group = (
        select(User__UserGroup.user_group_id)
        .where(
            User__UserGroup.user_group_id == Persona.owner_group_id,
            User__UserGroup.user_id == user_id,
        )
        .correlate_except(User__UserGroup)
        .exists()
    )
    is_owner = or_(func.coalesce(Persona.user_id == user_id, False), in_owner_group)
    granted = or_(
        is_owner,
        Persona__User.persona_id.is_not(None),
        func.coalesce(group_rows.c.shared, False),
    )
    rank = at_least_available(
        setting_rank_for_user(company_rank, group_rows, user_groups), granted
    )
    # During a rolling deploy an old pod pins an agent without a preference
    # row; a pin with no row counts as an Add. No row otherwise follows the
    # setting.
    pinned = (
        select(User__PinnedPersona.persona_id)
        .where(
            User__PinnedPersona.user_id == user_id,
            User__PinnedPersona.persona_id == Persona.id,
        )
        .correlate_except(User__PinnedPersona)
        .exists()
    )
    choice = case(
        (and_(UserPersonaPreference.enabled.is_(None), pinned), true()),
        else_=UserPersonaPreference.enabled,
    )
    stmt = (
        select(
            Persona.id,
            rank,
            enabled_under_setting(rank, choice),
        )
        .select_from(Persona)
        .outerjoin(
            Persona__User,
            and_(
                Persona__User.persona_id == Persona.id,
                Persona__User.user_id == user_id,
            ),
        )
        .outerjoin(group_rows, group_rows.c.resource_id == Persona.id)
        .outerjoin(user_groups, true())
        .outerjoin(
            UserPersonaPreference,
            and_(
                UserPersonaPreference.user_id == user_id,
                UserPersonaPreference.persona_id == Persona.id,
            ),
        )
        .where(
            filtered_users.exists(),
            Persona.deleted.is_(False),
            Persona.builtin_persona.is_(False),
            or_(Persona.is_listed.is_(True), is_owner),
            rank > policy_rank(PluginInstallationPolicy.NOT_AVAILABLE),
        )
        .order_by(Persona.id)
    )
    if persona_ids is not None:
        stmt = stmt.where(Persona.id.in_(list(persona_ids)))
    return [
        AgentUserState(
            persona_id=persona_id,
            installation_policy=POLICY_OF_RANK[persona_rank],
            active=bool(active),
            can_toggle=POLICY_OF_RANK[persona_rank]
            != PluginInstallationPolicy.REQUIRED,
        )
        for persona_id, persona_rank, active in db_session.execute(stmt).all()
    ]


def get_active_persona_ids_for_user(user_id: UUID, db_session: Session) -> list[int]:
    return [
        state.persona_id
        for state in load_user_persona_states(user_id, db_session)
        if state.active
    ]


def lock_user_agent_choices__no_commit(user_id: UUID, db_session: Session) -> None:
    """Serialize a user's pin writes and Add or Disable, so a reorder cannot
    restore a pin that a concurrent Disable removed."""
    db_session.execute(
        select(User.__table__.c.id)
        .where(User.__table__.c.id == user_id)
        .with_for_update()
    )


def write_persona_preferences__no_commit(
    user_id: UUID, persona_ids: Iterable[int], enabled: bool, db_session: Session
) -> None:
    """The caller checked that the user can use the agents."""
    ids = sorted(set(persona_ids))
    if not ids:
        return
    stmt = insert(UserPersonaPreference).values(
        [
            {
                "user_id": user_id,
                "persona_id": persona_id,
                "enabled": enabled,
                "enabled_at": func.now() if enabled else None,
            }
            for persona_id in ids
        ]
    )
    db_session.execute(
        stmt.on_conflict_do_update(
            index_elements=["user_id", "persona_id"],
            set_={
                "enabled": enabled,
                "enabled_at": (
                    func.now() if enabled else UserPersonaPreference.enabled_at
                ),
            },
        )
    )


def set_persona_preference__no_commit(
    user_id: UUID, persona_id: int, enabled: bool, db_session: Session
) -> None:
    lock_user_agent_choices__no_commit(user_id, db_session)
    states = load_user_persona_states(user_id, db_session, [persona_id])
    if not states:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND,
            f"Agent {persona_id} does not exist or you cannot add it.",
        )
    if not enabled and not states[0].can_toggle:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Your organization requires this agent. You cannot disable it.",
        )
    write_persona_preferences__no_commit(user_id, [persona_id], enabled, db_session)
    if not enabled:
        db_session.execute(
            delete(User__PinnedPersona).where(
                User__PinnedPersona.user_id == user_id,
                User__PinnedPersona.persona_id == persona_id,
            )
        )
    db_session.flush()


def set_persona_group_settings__no_commit(
    persona_id: int,
    settings: Mapping[int, PluginInstallationPolicy | None],
    db_session: Session,
) -> bool:
    """None removes the group's setting and keeps its share. A setting for a
    group with no share shares the agent with the group as a viewer, as a
    group setting does for a plugin the group can see. Returns whether it
    added a share, which changes who can read the agent's files."""
    for policy in settings.values():
        if policy is not None:
            check_agent_installation_policy(policy)
    assert_not_shared_with_default_group(db_session, sorted(settings))
    found = set(
        db_session.scalars(select(UserGroup.id).where(UserGroup.id.in_(settings)))
    )
    if found != set(settings):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "One or more groups do not exist.")
    shared = False
    for group_id, policy in sorted(settings.items()):
        row = db_session.get(Persona__UserGroup, (persona_id, group_id))
        if row is not None:
            row.installation_policy = policy
        elif policy is not None:
            shared = True
            db_session.add(
                Persona__UserGroup(
                    persona_id=persona_id,
                    user_group_id=group_id,
                    permission=PersonaSharePermission.VIEWER,
                    installation_policy=policy,
                )
            )
    db_session.flush()
    return shared
