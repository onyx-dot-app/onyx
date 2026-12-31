"""The access filter on agent queries: who may use and who may edit an agent,
and that the query returns one row for each agent without DISTINCT."""

from collections.abc import Callable

import pytest
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from onyx.auth.users import get_anonymous_user
from onyx.db.enums import PersonaSharePermission
from onyx.db.models import Persona, User, User__UserGroup, UserGroup
from onyx.db.persona import (
    get_minimal_persona_snapshots_for_user,
    get_minimal_persona_snapshots_paginated,
    get_persona_by_id,
    get_persona_count_for_user,
    get_raw_personas_for_user,
    is_persona_editable_by_user,
    user_can_access_persona,
)
from onyx.db.persona_sharing import (
    get_persona_access_level,
    get_user_group_ids_for_user,
)
from onyx.server.features.persona.models import MinimalPersonaSnapshot
from tests.external_dependency_unit.conftest import create_test_user
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_persona,
    create_test_user_group,
    share_persona_with_group,
    share_persona_with_user,
)

VIEWER = PersonaSharePermission.VIEWER
EDITOR = PersonaSharePermission.EDITOR


class World:
    """An agent of another user, and the user whose access a case checks."""

    def __init__(self, db_session: Session) -> None:
        self.db_session = db_session
        self.owner = create_test_user(db_session, "filter-owner")
        self.user = create_test_user(db_session, "filter-user")
        self.other = create_test_user(db_session, "filter-other")

    def agent(
        self,
        owner: User | None = None,
        is_public: bool = False,
        public_permission: PersonaSharePermission = VIEWER,
    ) -> Persona:
        return create_test_persona(
            self.db_session,
            owner or self.owner,
            is_public=is_public,
            public_permission=public_permission,
        )

    def share(
        self, agent: Persona, to: User | UserGroup, permission: PersonaSharePermission
    ) -> Persona:
        if isinstance(to, UserGroup):
            share_persona_with_group(self.db_session, agent, to, permission)
        else:
            share_persona_with_user(self.db_session, agent, to, permission)
        return agent

    def group(self, *members: User) -> UserGroup:
        return create_test_user_group(self.db_session, members=list(members))

    def managed_group(self) -> UserGroup:
        group = self.group(self.user, self.other)
        membership = self.db_session.get(User__UserGroup, (group.id, self.user.id))
        assert membership is not None
        membership.is_manager = True
        self.db_session.commit()
        return group

    def group_up_for_deletion(self) -> UserGroup:
        group = self.group(self.user)
        group.is_up_for_deletion = True
        self.db_session.commit()
        return group


def _owned_by_group(world: World, group: UserGroup) -> Persona:
    return create_test_persona(world.db_session, None, owner_group_id=group.id)


def _group_levels(
    world: World,
    member_level: PersonaSharePermission,
    second_level: PersonaSharePermission,
    in_second: bool,
) -> Persona:
    agent = world.agent()
    world.share(agent, world.group(world.user, world.other), member_level)
    second = world.group(world.other, *([world.user] if in_second else []))
    return world.share(agent, second, second_level)


def _managed(world: World, is_public: bool, with_unmanaged: bool) -> Persona:
    agent = world.agent(is_public=is_public)
    world.share(agent, world.managed_group(), VIEWER)
    if with_unmanaged:
        world.share(agent, world.group(world.other), VIEWER)
    return agent


# name: (build the agent, may use, may edit)
_CASES: dict[str, tuple[Callable[[World], Persona], bool, bool]] = {
    "private": (lambda w: w.agent(), False, False),
    "owner": (lambda w: w.agent(w.user), True, True),
    "owner_group": (lambda w: _owned_by_group(w, w.group(w.user)), True, True),
    "other_owner_group": (
        lambda w: _owned_by_group(w, w.group(w.other)),
        False,
        False,
    ),
    "public": (lambda w: w.agent(is_public=True), True, False),
    "public_editor": (
        lambda w: w.agent(is_public=True, public_permission=EDITOR),
        True,
        True,
    ),
    "public_permission_of_a_private_agent": (
        lambda w: w.agent(public_permission=EDITOR),
        False,
        False,
    ),
    "user_viewer": (lambda w: w.share(w.agent(), w.user, VIEWER), True, False),
    "user_editor": (lambda w: w.share(w.agent(), w.user, EDITOR), True, True),
    "user_viewer_and_other_user_editor": (
        lambda w: w.share(w.share(w.agent(), w.user, VIEWER), w.other, EDITOR),
        True,
        False,
    ),
    "group_viewer": (
        lambda w: w.share(w.agent(), w.group(w.user), VIEWER),
        True,
        False,
    ),
    "group_editor": (
        lambda w: w.share(w.agent(), w.group(w.user), EDITOR),
        True,
        True,
    ),
    "group_of_others_editor": (
        lambda w: w.share(w.agent(), w.group(w.other), EDITOR),
        False,
        False,
    ),
    # One share row must give both the membership and the level.
    "member_of_viewer_group_only": (
        lambda w: _group_levels(w, VIEWER, EDITOR, in_second=False),
        True,
        False,
    ),
    "member_of_viewer_and_editor_groups": (
        lambda w: _group_levels(w, VIEWER, EDITOR, in_second=True),
        True,
        True,
    ),
    "group_up_for_deletion": (
        lambda w: w.share(w.agent(), w.group_up_for_deletion(), EDITOR),
        True,
        True,
    ),
    "manager_of_every_group": (
        lambda w: _managed(w, is_public=False, with_unmanaged=False),
        True,
        True,
    ),
    "manager_of_one_group": (
        lambda w: _managed(w, is_public=False, with_unmanaged=True),
        True,
        False,
    ),
    "manager_of_every_group_public": (
        lambda w: _managed(w, is_public=True, with_unmanaged=False),
        True,
        False,
    ),
}


def _occurrences(
    db_session: Session, agent: Persona, user: User, get_editable: bool
) -> int:
    listed = get_raw_personas_for_user(user, db_session, get_editable=get_editable)
    return [persona.id for persona in listed].count(agent.id)


@pytest.mark.parametrize("case", _CASES)
def test_access_rules(db_session: Session, case: str) -> None:
    build, may_use, may_edit = _CASES[case]
    world = World(db_session)
    agent = build(world)

    assert _occurrences(db_session, agent, world.user, get_editable=False) == may_use
    assert _occurrences(db_session, agent, world.user, get_editable=True) == may_edit
    assert user_can_access_persona(db_session, agent.id, world.user) == may_use
    assert is_persona_editable_by_user(db_session, agent.id, world.user) == may_edit


def test_user_in_no_group(db_session: Session) -> None:
    world = World(db_session)
    loner = create_test_user(db_session, "filter-loner", assign_default_group=False)
    grouped = world.share(world.agent(), world.group(world.user), EDITOR)
    direct = world.share(world.agent(), loner, VIEWER)

    assert not user_can_access_persona(db_session, grouped.id, loner)
    assert not user_can_access_persona(db_session, grouped.id, loner, get_editable=True)
    assert user_can_access_persona(db_session, direct.id, loner)


@pytest.mark.parametrize("get_editable", [False, True])
def test_anonymous_user_sees_only_public_agents(
    db_session: Session, get_editable: bool
) -> None:
    world = World(db_session)
    anonymous = get_anonymous_user()

    def sees(agent: Persona) -> bool:
        return user_can_access_persona(
            db_session, agent.id, anonymous, get_editable=get_editable
        )

    assert sees(world.agent(is_public=True))
    assert not sees(world.agent())
    assert not sees(world.share(world.agent(), world.group(world.user), EDITOR))


def _loads_by_id(
    db_session: Session, agent: Persona, user: User, is_for_edit: bool
) -> bool:
    try:
        get_persona_by_id(agent.id, user, db_session, is_for_edit=is_for_edit)
        return True
    except ValueError:
        return False


# get_persona_by_id has its own rule: edit means owner.
@pytest.mark.parametrize(
    "case,may_use,may_edit",
    [
        ("private", False, False),
        ("owner", True, True),
        ("owner_group", True, True),
        ("public", True, False),
        ("user_editor", True, False),
        ("group_editor", True, False),
        ("group_viewer", True, False),
        ("group_of_others_editor", False, False),
    ],
)
def test_get_persona_by_id_rules(
    db_session: Session, case: str, may_use: bool, may_edit: bool
) -> None:
    world = World(db_session)
    agent = _CASES[case][0](world)

    assert _loads_by_id(db_session, agent, world.user, is_for_edit=False) == may_use
    assert _loads_by_id(db_session, agent, world.user, is_for_edit=True) == may_edit


def test_widely_shared_agent_gives_one_row_without_distinct(
    db_session: Session, executed_sql: list[str]
) -> None:
    """A join to the share groups gives one row for each member of each group,
    times each user share: millions of rows in a large workspace. With no
    DISTINCT, such a join would return the agent more than once."""
    world = World(db_session)
    agent = world.agent()
    for _ in range(3):
        world.share(agent, world.group(world.user, world.other, world.owner), EDITOR)
    world.share(agent, world.user, EDITOR)
    world.share(agent, world.other, EDITOR)
    executed_sql.clear()

    for get_editable in (False, True):
        assert _occurrences(db_session, agent, world.user, get_editable) == 1
        assert user_can_access_persona(
            db_session, agent.id, world.user, get_editable=get_editable
        )
    assert _loads_by_id(db_session, agent, world.user, is_for_edit=False)
    # The count has its own DISTINCT, so it is not in the statements below.
    filtered = [sql for sql in executed_sql if "persona__user_group" in sql]
    assert len(filtered) == 5
    assert not [sql for sql in filtered if "DISTINCT" in sql]
    assert not [sql for sql in filtered if "JOIN user__user_group" in sql]

    assert get_persona_count_for_user(world.user, db_session) == len(
        get_raw_personas_for_user(world.user, db_session)
    )


@pytest.mark.parametrize("paginated", [False, True])
def test_agent_list_loads_user_files_in_one_statement(
    db_session: Session, executed_sql: list[str], paginated: bool
) -> None:
    owner = create_test_user(db_session, "filter-files")
    agent_ids = {create_test_persona(db_session, owner).id for _ in range(3)}
    db_session.expire_all()
    executed_sql.clear()

    if paginated:
        snapshots = get_minimal_persona_snapshots_paginated(
            owner, db_session, page_num=0, page_size=1000, get_editable=True
        )
    else:
        snapshots = get_minimal_persona_snapshots_for_user(owner, db_session)

    assert agent_ids <= {snapshot.id for snapshot in snapshots}
    assert len([sql for sql in executed_sql if "persona__user_file" in sql]) == 1


def _agent_list(
    db_session: Session, user: User, paginated: bool
) -> dict[int, MinimalPersonaSnapshot]:
    snapshots = (
        get_minimal_persona_snapshots_paginated(
            user, db_session, page_num=0, page_size=1000, get_editable=False
        )
        if paginated
        else get_minimal_persona_snapshots_for_user(
            user, db_session, get_editable=False
        )
    )
    return {snapshot.id: snapshot for snapshot in snapshots}


@pytest.mark.parametrize("paginated", [False, True])
@pytest.mark.parametrize("case", [name for name, rule in _CASES.items() if rule[1]])
def test_agent_list_reports_the_level_that_the_share_rows_give(
    db_session: Session, case: str, paginated: bool
) -> None:
    world = World(db_session)
    agent = _CASES[case][0](world)

    listed = _agent_list(db_session, world.user, paginated)[agent.id]

    group_ids = get_user_group_ids_for_user(db_session, world.user.id)
    assert listed.user_permission is not None
    assert listed.user_permission == get_persona_access_level(
        agent, world.user, group_ids
    )


@pytest.mark.parametrize("paginated", [False, True])
def test_agent_list_leaves_no_partial_share_list_on_the_agent(
    db_session: Session, paginated: bool
) -> None:
    """The list reads only the caller's shares. A later reader in the session
    must still get the rows of every other person."""
    world = World(db_session)
    agent = world.agent()
    world.share(world.share(agent, world.user, VIEWER), world.other, EDITOR)
    world.share(agent, world.group(world.user), VIEWER)
    world.share(agent, world.group(world.other), EDITOR)
    db_session.expire_all()

    _agent_list(db_session, world.user, paginated)

    assert {"user_shares", "group_shares"} <= inspect(agent).unloaded
    assert {share.user_id for share in agent.user_shares} == {
        world.user.id,
        world.other.id,
    }
    assert len(agent.group_shares) == 2


@pytest.mark.parametrize("paginated", [False, True])
def test_agent_list_shows_its_owner_what_is_shared_without_the_share_rows(
    db_session: Session, paginated: bool
) -> None:
    world = World(db_session)
    private = world.agent(world.user)
    to_user = world.share(world.agent(world.user), world.other, VIEWER)
    to_group = world.share(world.agent(world.user), world.group(world.other), VIEWER)
    owned_by_group = _owned_by_group(world, world.group(world.user))
    others = world.share(world.agent(), world.user, VIEWER)
    agents = [private, to_user, to_group, owned_by_group, others]
    ids = [agent.id for agent in agents]
    db_session.expire_all()

    listed = _agent_list(db_session, world.user, paginated)

    assert [listed[id_].is_shared for id_ in ids] == [False, True, True, True, None]
    assert all(
        {"user_shares", "group_shares"} <= inspect(agent).unloaded for agent in agents
    )
