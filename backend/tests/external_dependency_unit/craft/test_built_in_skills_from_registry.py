"""A built-in skill comes from the code registry (``BUILT_IN_SKILLS``) and has
no ``skill`` row: its id is derived, and the listings, the fetch by id and the
run-time list read the registry and its availability."""

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.models import Skill, User
from onyx.db.skill import (
    fetch_editable_skill,
    fetch_skill,
    list_runtime_skills_for_user,
    list_skills,
)
from onyx.server.settings.store import load_settings, store_settings
from onyx.skills.built_in import (
    BUILT_IN_SKILLS,
    DEEP_RESEARCH_SKILL_ID,
    BuiltInSkillDefinition,
    set_built_in_available,
)
from tests.external_dependency_unit.craft.db_helpers import make_skill

_PPTX = BUILT_IN_SKILLS["pptx"]


def _listed(user: User, db_session: Session) -> set[str]:
    return {
        skill.built_in_skill_id
        for skill in list_skills(user=user, db_session=db_session)
        if isinstance(skill, BuiltInSkillDefinition)
    }


def _gate_pptx(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        BUILT_IN_SKILLS,
        _PPTX.built_in_skill_id,
        BuiltInSkillDefinition(
            built_in_skill_id=_PPTX.built_in_skill_id,
            is_available=lambda _: False,
            unavailable_reason="dependency missing in test",
        ),
    )


def test_a_built_in_is_listed_fetched_and_run_with_no_row(
    db_session: Session, test_user: User
) -> None:
    assert db_session.scalar(select(Skill.id).where(Skill.id == _PPTX.id)) is None

    assert _PPTX.built_in_skill_id in _listed(test_user, db_session)
    assert fetch_skill(_PPTX.id, user=test_user, db_session=db_session) is _PPTX
    assert _PPTX.id in {
        skill.id
        for skill in list_runtime_skills_for_user(user=test_user, db_session=db_session)
    }


def test_every_available_built_in_is_listed(
    db_session: Session, test_user: User
) -> None:
    available = {
        built_in_skill_id
        for built_in_skill_id, definition in BUILT_IN_SKILLS.items()
        if definition.is_available(db_session)
    }

    assert available <= _listed(test_user, db_session)


def test_an_unavailable_built_in_is_not_listed_or_fetched(
    db_session: Session, test_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    _gate_pptx(monkeypatch)

    assert _PPTX.built_in_skill_id not in _listed(test_user, db_session)
    assert fetch_skill(_PPTX.id, user=test_user, db_session=db_session) is None


@pytest.fixture
def stored_settings(db_session: Session) -> Iterator[None]:  # noqa: ARG001
    stored = load_settings()
    yield
    store_settings(stored)


@pytest.mark.usefixtures("stored_settings")
def test_a_built_in_an_admin_turned_off_is_not_listed_fetched_or_run(
    db_session: Session, test_user: User
) -> None:
    set_built_in_available(_PPTX, False)

    assert not _PPTX.is_available(db_session)
    assert _PPTX.built_in_skill_id not in _listed(test_user, db_session)
    assert fetch_skill(_PPTX.id, user=test_user, db_session=db_session) is None
    assert _PPTX.id not in {
        skill.id
        for skill in list_runtime_skills_for_user(user=test_user, db_session=db_session)
    }

    set_built_in_available(_PPTX, True)

    assert _PPTX.built_in_skill_id in _listed(test_user, db_session)
    assert fetch_skill(_PPTX.id, user=test_user, db_session=db_session) is _PPTX


@pytest.mark.usefixtures("stored_settings")
def test_turning_deep_research_off_writes_its_chat_preferences_setting(
    db_session: Session,
) -> None:
    deep_research = BUILT_IN_SKILLS[DEEP_RESEARCH_SKILL_ID]

    set_built_in_available(deep_research, False)

    settings = load_settings()
    assert settings.deep_research_enabled is False
    assert DEEP_RESEARCH_SKILL_ID not in settings.turned_off_built_in_skills
    assert not deep_research.is_available(db_session)
    assert _PPTX.is_available(db_session)

    set_built_in_available(deep_research, True)

    assert deep_research.is_available(db_session)


def test_an_id_that_no_built_in_has_is_not_found(
    db_session: Session, test_user: User
) -> None:
    """The id of a row of an earlier release is such an id."""
    assert fetch_skill(uuid4(), user=test_user, db_session=db_session) is None


def test_a_built_in_is_not_editable(db_session: Session, test_user: User) -> None:
    assert fetch_editable_skill(_PPTX.id, user=test_user, db_session=db_session) is None

    custom = make_skill(
        db_session, name=f"custom-{uuid4().hex[:8]}", author_user_id=test_user.id
    )
    db_session.commit()
    editable = fetch_editable_skill(custom.id, user=test_user, db_session=db_session)
    assert editable is not None and editable.id == custom.id


def test_each_built_in_has_its_source_directory() -> None:
    for definition in BUILT_IN_SKILLS.values():
        assert isinstance(definition.source_dir, Path)
        assert definition.source_dir.is_dir()
