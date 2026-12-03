"""The deep research built-in skill: its SKILL.md, and which chats list it."""

from collections.abc import Iterator
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from onyx.db.models import Base, Skill, User
from onyx.db.skill import list_chat_skills
from onyx.server.settings.models import Settings
from onyx.skills.built_in import BUILT_IN_SKILLS, CHAT_BUILT_IN_SKILL_IDS
from onyx.skills.bundle import SKILL_MD_NAME
from onyx.skills.chat import MAX_SKILL_PROMPT_BYTES
from onyx.skills.metadata import parse_skill_document

_SKILL_ID = "deep-research"
_SKILL_MD = BUILT_IN_SKILLS[_SKILL_ID].source_dir / SKILL_MD_NAME


@pytest.fixture
def db_session(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    """A database with a row for each chat built-in, for a user with no
    custom skills."""
    engine = create_engine("sqlite://")
    Base.metadata.tables[Skill.__tablename__].create(engine)
    # The other built-ins check their availability in tables this database
    # does not have.
    monkeypatch.setattr(
        "onyx.db.skill.BUILT_IN_SKILLS",
        {
            built_in_skill_id: BUILT_IN_SKILLS[built_in_skill_id]
            for built_in_skill_id in CHAT_BUILT_IN_SKILL_IDS
        },
    )
    selection = Mock()
    selection.loaded.return_value = []
    monkeypatch.setattr("onyx.db.skill._user_skill_selection", lambda *_args: selection)
    with Session(engine) as session:
        session.add_all(
            Skill(
                name=built_in_skill_id,
                description="",
                built_in_skill_id=built_in_skill_id,
            )
            for built_in_skill_id in CHAT_BUILT_IN_SKILL_IDS
        )
        session.commit()
        yield session


def _set_deep_research_enabled(
    monkeypatch: pytest.MonkeyPatch, enabled: bool | None
) -> None:
    monkeypatch.setattr(
        "onyx.skills.built_in.load_settings",
        lambda: Settings(deep_research_enabled=enabled),
    )


def _listed(
    db_session: Session, *, with_sandbox: bool, built_ins: bool = True
) -> set[str]:
    return {
        skill.name
        for skill in list_chat_skills(
            db_session,
            User(id=uuid4()),
            with_sandbox=with_sandbox,
            built_ins=built_ins,
        )
    }


def test_skill_md_parses_and_is_injected_whole() -> None:
    assert _SKILL_ID in CHAT_BUILT_IN_SKILL_IDS
    content = _SKILL_MD.read_bytes()
    document = parse_skill_document(content, directory_name=_SKILL_ID)

    assert document.metadata.name == _SKILL_ID
    assert document.metadata.description
    assert len(content) < MAX_SKILL_PROMPT_BYTES


def test_skill_is_only_instructions() -> None:
    """It declares that it needs no sandbox, so it has no file to load."""
    definition = BUILT_IN_SKILLS[_SKILL_ID]

    assert not definition.needs_sandbox
    assert [path.name for path in definition.source_dir.iterdir()] == [SKILL_MD_NAME]


@pytest.mark.parametrize("enabled", [True, None])
def test_chat_without_a_sandbox_lists_it_and_not_pptx(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, enabled: bool | None
) -> None:
    _set_deep_research_enabled(monkeypatch, enabled)

    assert _listed(db_session, with_sandbox=False) == {"onyx:deep-research"}
    assert _listed(db_session, with_sandbox=True) == {
        "onyx:deep-research",
        "onyx:pptx",
    }


def test_it_is_hidden_when_deep_research_is_turned_off(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_deep_research_enabled(monkeypatch, False)

    assert _listed(db_session, with_sandbox=False) == set()
    assert _listed(db_session, with_sandbox=True) == {"onyx:pptx"}


def test_the_deep_research_agent_lists_no_built_in(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_deep_research_enabled(monkeypatch, True)

    assert _listed(db_session, with_sandbox=False, built_ins=False) == set()
