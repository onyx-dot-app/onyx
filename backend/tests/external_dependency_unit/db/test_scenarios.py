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


def test_reseed_repairs_missing_slots_without_adopting_edits(
    db_session: Session, owner: User
) -> None:
    db = db_session
    scopes = {"projects", "agents"}
    scenarios.apply_scenarios(db, owner, scopes, "populated")
    ids = scenarios.scenario_ids(db, owner)
    chats = scenarios.scenario_chat_ids(db, owner)
    db.delete(db.get_one(UserProject, int(ids["projects"][3])))
    db.get_one(Persona, int(ids["agents"][1])).deleted = True
    db.get_one(ChatSession, chats[0]).deleted = True
    edited = db.get_one(ChatSession, chats[1])
    edited.description = "My own title"
    moved = db.get_one(ChatSession, chats[2])
    moved.project_id = None
    db.get_one(ChatSession, chats[4]).deleted = True
    db.flush()
    scenarios.apply_scenarios(db, owner, scopes, "populated")
    repaired = scenarios.scenario_ids(db, owner)
    repaired_chats = scenarios.scenario_chat_ids(db, owner)
    assert scenarios.scenario_counts(db, owner) == {"projects": 4, "agents": 4}
    assert len(repaired_chats) == 6
    assert repaired_chats[1::2] == chats[1::2]
    assert moved.id not in repaired_chats
    assert edited.description == "My own title"
    assert {db.get_one(Persona, int(key)).name for key in repaired["agents"]} == {
        sample.agent for sample in scenarios._SCENARIOS
    }
    scenarios.apply_scenarios(db, owner, scopes, "populated")
    assert scenarios.scenario_ids(db, owner) == repaired
    assert scenarios.scenario_chat_ids(db, owner) == repaired_chats
    scenarios.clear_scenarios(db, owner, scopes)
    db.expire_all()
    assert not moved.deleted and moved.project_id is None
    assert not edited.deleted and edited.description == "My own title"
    assert db.get_one(ChatSession, repaired_chats[4]).deleted
    assert db.get(UserProject, int(ids["projects"][2])) is None


def test_clear_preserves_edits_in_original_project_snapshots(
    db_session: Session, owner: User
) -> None:
    from onyx.db.models import ChatInput, ChatMessage, ChatMessageFeedback

    db = db_session
    scenarios.apply_scenarios(db, owner, {"projects"}, "populated")
    state = scenarios._state(db, owner)
    for item in state.projects:
        chats = select(ChatSession.id).where(ChatSession.project_id == item.id)
        messages = select(ChatMessage.id).where(ChatMessage.chat_session_id.in_(chats))
        item.digest = scenarios.snapshot_rows(
            db,
            [
                (UserProject, UserProject.id == item.id),
                (ChatSession, ChatSession.project_id == item.id),
                (ChatMessage, ChatMessage.chat_session_id.in_(chats)),
                (ChatInput, ChatInput.recipient_session_id.in_(chats)),
                (
                    ChatMessageFeedback,
                    ChatMessageFeedback.chat_message_id.in_(messages),
                ),
            ],
        )
        item.chat_digests.clear()
    scenarios._save(db, owner, state)
    edited = state.projects[0]
    db.get_one(ChatSession, edited.chats[0]).description = "Personal title"
    db.flush()
    scenarios.apply_scenarios(db, owner, {"projects"}, "populated")
    kept = scenarios.clear_scenarios(db, owner, {"projects"})
    assert kept["projects"] == [str(edited.id)]
