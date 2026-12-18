from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.models import ChatSession, Persona, User, UserProject
from onyx.db.seeding import chat_history_seeding, scenarios
from tests.external_dependency_unit.conftest import create_test_user


@pytest.fixture
def owner(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> User:
    monkeypatch.setattr(chat_history_seeding, "LOCAL_SEEDING", True)
    return create_test_user(db_session, "scenarios", assign_default_group=False)


def test_scenarios_require_local_development(db_session: Session, owner: User) -> None:
    with (
        patch.object(chat_history_seeding, "LOCAL_SEEDING", False),
        pytest.raises(ValueError),
    ):
        scenarios.apply_scenarios(db_session, owner, {"agents"}, "populated")


def test_projects_and_agents_are_private_idempotent_and_independently_clearable(
    db_session: Session, owner: User
) -> None:
    db = db_session
    other = create_test_user(db, "scenarios-other", assign_default_group=False)
    scopes = {"projects", "agents"}
    scenarios.apply_scenarios(db, owner, scopes, "populated")
    ids = scenarios.scenario_ids(db, owner)
    chats = scenarios.scenario_chat_ids(db, owner)
    assert len(chats) == 6
    assert all(db.get_one(ChatSession, id).messages for id in chats)
    assert scenarios.scenario_counts(db, owner) == {"projects": 4, "agents": 4}
    assert scenarios.scenario_counts(db, other) == {"projects": 0, "agents": 0}
    scenarios.clear_scenarios(db, other, scopes)
    scenarios.apply_scenarios(db, owner, scopes, "populated")
    assert scenarios.scenario_ids(db, owner) == ids
    assert all(not db.get_one(Persona, int(key)).is_public for key in ids["agents"])
    db.expire_all()
    scenarios.clear_scenarios(db, owner, {"projects"})
    assert scenarios.scenario_counts(db, owner) == {"projects": 0, "agents": 4}
    assert not db.scalar(select(UserProject.id).filter_by(user_id=owner.id))
    assert all(db.get_one(ChatSession, id).deleted for id in chats)
    scenarios.clear_scenarios(db, owner, {"agents"})
    assert all(db.get_one(Persona, int(key)).deleted for key in ids["agents"])
    scenarios.clear_scenarios(db, owner, scopes)
    assert scenarios.scenario_counts(db, owner) == {"projects": 0, "agents": 0}


def test_clear_preserves_edited_projects_transcripts_and_agents(
    db_session: Session, owner: User
) -> None:
    db = db_session
    scopes = {"projects", "agents"}
    scenarios.apply_scenarios(db, owner, scopes, "degraded")
    ids = scenarios.scenario_ids(db, owner)
    chats = scenarios.scenario_chat_ids(db, owner)
    agent = db.get_one(Persona, int(ids["agents"][0]))
    agent.system_prompt = "Custom prompt"
    project = db.get_one(UserProject, int(ids["projects"][0]))
    project.instructions = "Custom instructions"
    chat = db.get_one(ChatSession, chats[2])
    chat.description = "Custom chat name"
    db.flush()
    scenarios.clear_scenarios(db, owner, scopes)
    db.expire_all()
    assert not agent.deleted
    assert project.instructions == "Custom instructions"
    assert not chat.deleted
    assert chat.project_id == int(ids["projects"][1])
    assert {project.id, chat.project_id} == set(
        db.scalars(select(UserProject.id).filter_by(user_id=owner.id))
    )


def test_status_drops_deleted_or_moved_examples(
    db_session: Session, owner: User
) -> None:
    db = db_session
    scenarios.apply_scenarios(db, owner, {"projects", "agents"}, "restricted")
    ids = scenarios.scenario_ids(db, owner)
    chat = db.get_one(ChatSession, scenarios.scenario_chat_ids(db, owner)[0])
    chat.project_id = None
    agent = db.get_one(Persona, int(ids["agents"][0]))
    assert not agent.is_listed
    agent.deleted = True
    db.flush()
    assert chat.id not in scenarios.scenario_chat_ids(db, owner)
    assert str(agent.id) not in scenarios.scenario_ids(db, owner)["agents"]
    scenarios.clear_scenarios(db, owner, {"projects", "agents"})
    assert not chat.deleted
