"""What the group summary list costs."""

from collections.abc import Generator

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.server.user_group.api import list_user_group_summaries
from onyx.db.models import Persona__UserGroup, UserGroup
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.craft.db_helpers import make_group
from tests.external_dependency_unit.db.agent_sharing_helpers import create_test_persona


@pytest.fixture
def groups(db_session: Session) -> Generator[list[UserGroup], None, None]:
    made = [make_group(db_session) for _ in range(3)]
    db_session.commit()
    group_ids = [group.id for group in made]
    yield made
    db_session.rollback()
    db_session.execute(
        delete(Persona__UserGroup).where(
            Persona__UserGroup.user_group_id.in_(group_ids)
        )
    )
    db_session.execute(delete(UserGroup).where(UserGroup.id.in_(group_ids)))
    db_session.commit()


def test_summaries_do_not_load_the_agents_of_the_groups(
    db_session: Session,
    make_test_user: MakeTestUser,
    groups: list[UserGroup],
    executed_sql: list[str],
) -> None:
    admin = make_test_user("group_summaries_admin", is_admin=True)
    group_ids = [group.id for group in groups]

    def agent_counts() -> list[int]:
        db_session.expire_all()
        _ = admin.effective_permissions
        executed_sql.clear()
        listed = list_user_group_summaries(user=admin, db_session=db_session)
        by_id = {group.id: group.agent_count for group in listed}
        return [by_id[group_id] for group_id in group_ids]

    assert agent_counts() == [0, 0, 0]
    without_agents = len(executed_sql)

    agents = [create_test_persona(db_session, admin) for _ in range(2)]
    db_session.add_all(
        Persona__UserGroup(persona_id=agent.id, user_group_id=group_id)
        for agent in agents
        for group_id in group_ids[:2]
    )
    db_session.commit()

    assert agent_counts() == [2, 2, 0]
    assert len(executed_sql) == without_agents
