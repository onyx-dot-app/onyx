"""Which agents are on for a user, as SQL. Agents use the install settings of
plugins (``onyx.db.plugin_access``).

The rule, once:

- Access does not change: sharing gives it (``user_can_access_persona``). The
  install setting decides only whether an agent the user can use is on.
- Install setting for a user: the company setting is the agent's own setting
  when the agent is public, else NOT_AVAILABLE. Each of the user's
  non-default groups gives its own setting (``persona__user_group``), else
  the company setting. The most open one wins; a user in no group gets the
  company setting. An owner (the user or a member of the owner group) and a
  share (user or group) get at least AVAILABLE.
- On: REQUIRED is on. DEFAULT is on unless the user turned it off. AVAILABLE
  is on only when the user added it. An agent the user cannot use is off; the
  saved choice stays.
- Built-in agents and deleted agents have no state. An unlisted agent has one
  only for its owners.
- A pin adds the agent. Disabling an agent removes its pin.

The write functions flush and never commit.
"""

from collections.abc import Iterable, Mapping
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import ColumnElement, and_, case, delete, func, or_, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import KeyedColumnElement
from sqlalchemy.sql.selectable import Subquery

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

# An agent's access comes from sharing, so its settings stop at Available: a
# private agent is the agent form of Not available.
AGENT_INSTALLATION_POLICIES = (
    PluginInstallationPolicy.REQUIRED,
    PluginInstallationPolicy.DEFAULT,
    PluginInstallationPolicy.AVAILABLE,
)


def check_agent_installation_policy(policy: PluginInstallationPolicy) -> None:
    if policy not in AGENT_INSTALLATION_POLICIES:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "An agent cannot be Not available. Make the agent private instead.",
        )


class UserPersonaState(BaseModel):
    """One agent that one user can use, as that user gets it."""

    model_config = ConfigDict(frozen=True)

    user_id: UUID
    persona_id: int
    installation_policy: PluginInstallationPolicy
    # The user's saved choice: True added, False disabled, None never chose.
    choice: bool | None
    active: bool

    @property
    def can_toggle(self) -> bool:
        return self.installation_policy != PluginInstallationPolicy.REQUIRED


def _user_persona_pairs(
    user_filter: ColumnElement[bool], persona_ids: list[int] | None
) -> Subquery:
    """Each user (``user_filter`` on the user table) with each agent the user
    can turn on, or only those of ``persona_ids``. The one place that applies
    the install setting rule to the agents of users. Reads the group settings
    once for the filtered users, for the reason that
    ``plugin_access._user_plugin_pairs`` gives."""
    user_id: KeyedColumnElement[UUID] = User.__table__.c.id
    filtered_users = select(user_id).where(user_filter).correlate(None)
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
    grants = (
        select(
            user_id.label("user_id"),
            Persona.id.label("persona_id"),
            at_least_available(
                setting_rank_for_user(company_rank, group_rows, user_groups),
                granted,
            ).label("rank"),
        )
        .select_from(User.__table__)
        .join(Persona, true())
        .outerjoin(
            Persona__User,
            and_(
                Persona__User.persona_id == Persona.id,
                Persona__User.user_id == user_id,
            ),
        )
        .outerjoin(
            group_rows,
            and_(
                group_rows.c.user_id == user_id,
                group_rows.c.resource_id == Persona.id,
            ),
        )
        .outerjoin(user_groups, user_groups.c.user_id == user_id)
        .where(
            user_filter,
            Persona.deleted.is_(False),
            Persona.builtin_persona.is_(False),
            or_(Persona.is_listed.is_(True), is_owner),
        )
    )
    if persona_ids is not None:
        grants = grants.where(Persona.id.in_(persona_ids))
    g = grants.subquery("pair_grants")
    return (
        select(g.c.user_id, g.c.persona_id, g.c.rank)
        .where(g.c.rank > policy_rank(PluginInstallationPolicy.NOT_AVAILABLE))
        .subquery("pairs")
    )


def load_user_persona_states(
    user_ids: Iterable[UUID],
    db_session: Session,
    persona_ids: Iterable[int] | None = None,
) -> list[UserPersonaState]:
    """The state of each agent each user can turn on (only those of
    ``persona_ids``, when given), in one query."""
    users = sorted(set(user_ids))
    if not users:
        return []
    personas = sorted(set(persona_ids)) if persona_ids is not None else None
    if personas is not None and not personas:
        return []
    pairs = _user_persona_pairs(User.__table__.c.id.in_(users), personas)
    choice = UserPersonaPreference.enabled
    stmt = (
        select(
            pairs.c.user_id,
            pairs.c.persona_id,
            pairs.c.rank,
            choice.label("choice"),
            enabled_under_setting(pairs.c.rank, choice).label("active"),
        )
        .outerjoin(
            UserPersonaPreference,
            and_(
                UserPersonaPreference.user_id == pairs.c.user_id,
                UserPersonaPreference.persona_id == pairs.c.persona_id,
            ),
        )
        .order_by(pairs.c.user_id, pairs.c.persona_id)
    )
    return [
        UserPersonaState(
            user_id=row.user_id,
            persona_id=row.persona_id,
            installation_policy=POLICY_OF_RANK[row.rank],
            choice=row.choice,
            active=bool(row.active),
        )
        for row in db_session.execute(stmt).all()
    ]


def get_active_persona_ids_for_user(user_id: UUID, db_session: Session) -> list[int]:
    """The agents that are on for the user: added, or Required, or On by
    default and not turned off. Each one is an agent the user can use."""
    return [
        state.persona_id
        for state in load_user_persona_states([user_id], db_session)
        if state.active
    ]


def add_personas_for_user__no_commit(
    user_id: UUID, persona_ids: Iterable[int], db_session: Session
) -> None:
    """Save the user's choice to add each agent. The caller checked that the
    user can use them."""
    _write_persona_preferences(user_id, persona_ids, True, db_session)


def set_persona_preference__no_commit(
    user_id: UUID, persona_id: int, enabled: bool, db_session: Session
) -> None:
    """Add or disable one agent for the user. Disable also removes its pin.
    Refuses an agent the user cannot turn on, and Disable of a Required
    one."""
    states = load_user_persona_states([user_id], db_session, [persona_id])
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
    _write_persona_preferences(user_id, [persona_id], enabled, db_session)
    if not enabled:
        _remove_pin(user_id, persona_id, db_session)
    db_session.flush()


def _write_persona_preferences(
    user_id: UUID, persona_ids: Iterable[int], enabled: bool, db_session: Session
) -> None:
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
    # A repeat add keeps the time of the first one.
    db_session.execute(
        stmt.on_conflict_do_update(
            index_elements=[
                UserPersonaPreference.user_id,
                UserPersonaPreference.persona_id,
            ],
            set_={
                "enabled": stmt.excluded.enabled,
                "enabled_at": case(
                    (
                        and_(
                            stmt.excluded.enabled.is_(True),
                            UserPersonaPreference.enabled.is_(False),
                        ),
                        func.now(),
                    ),
                    else_=UserPersonaPreference.enabled_at,
                ),
            },
        )
    )


def _remove_pin(user_id: UUID, persona_id: int, db_session: Session) -> None:
    """Remove the pin and renumber the others, so ``display_order`` stays
    dense."""
    remaining = list(
        db_session.scalars(
            select(User__PinnedPersona)
            .where(User__PinnedPersona.user_id == user_id)
            .order_by(User__PinnedPersona.display_order.asc())
        )
    )
    if not any(pin.persona_id == persona_id for pin in remaining):
        return
    db_session.execute(
        delete(User__PinnedPersona).where(
            User__PinnedPersona.user_id == user_id,
            User__PinnedPersona.persona_id == persona_id,
        )
    )
    order = 0
    for pin in remaining:
        if pin.persona_id == persona_id:
            continue
        pin.display_order = order
        order += 1


def set_persona_group_settings__no_commit(
    persona_id: int,
    settings: Mapping[int, PluginInstallationPolicy | None],
    db_session: Session,
) -> bool:
    """Set the install setting of each group in ``settings``. None removes
    the group's setting, so the group gets the organization setting, and
    keeps its share. A setting for a group with no share shares the agent
    with the group as a viewer, as a group setting does for a plugin that the
    group can see. Returns whether it added a share, which changes who can
    read the agent's files. The caller checked that the user can manage the
    agent."""
    for policy in settings.values():
        if policy is not None:
            check_agent_installation_policy(policy)
    assert_not_shared_with_default_group(db_session, sorted(settings))
    found = set(
        db_session.scalars(select(UserGroup.id).where(UserGroup.id.in_(settings)))
    )
    if found != set(settings):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "One or more groups do not exist.")
    rows = {
        row.user_group_id: row
        for row in db_session.scalars(
            select(Persona__UserGroup).where(
                Persona__UserGroup.persona_id == persona_id,
                Persona__UserGroup.user_group_id.in_(sorted(settings)),
            )
        )
    }
    shared = False
    for group_id, policy in sorted(settings.items()):
        row = rows.get(group_id)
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
